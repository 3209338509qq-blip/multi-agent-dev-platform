"""Build a portable local Compose demo from the checked transfer ZIP only."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import yaml

from delivery_stack import HEALTH, ROOT

SOURCES = {
    "src/backend/app.py", "src/backend/requirements.txt",
    "src/backend/tests/test_app.py", "src/frontend/index.html",
}
PORT = 18083


def _runtime(digest):
    """Share isolation, health checks and worker count with the independent deployment."""
    compose = yaml.safe_load((ROOT / "docker/delivery.compose.yml").read_text(encoding="utf-8"))
    compose["name"] = "madp-transfer-" + digest[:12]
    compose["volumes"] = {"stock": {}}
    services = compose["services"]
    api, web = services["api"], services["web"]
    nginx = web["image"]
    for name, service in services.items():
        del service["image"], service["volumes"]
        service.pop("pull_policy", None)
        service["user"] = "10001:10001"
        service["build"] = {"context": ".", "dockerfile": f"runtime/{name}.Dockerfile"}
        probe = service["healthcheck"]["test"]
        probe[-1] = probe[-1].replace("${HEALTH_PATH:?}", HEALTH["transfer"])
    api["volumes"] = ["stock:/state"]
    web["ports"] = [f"127.0.0.1:${{TRANSFER_PORT:-{PORT}}}:8080"]
    config = yaml.safe_dump(compose, sort_keys=False, width=120)
    if ":?}" in config:
        raise ValueError("Unresolved Compose configuration")
    # Never run model-generated install commands. Use the same dependency list as the sandbox.
    backend = (ROOT / "docker/test.Dockerfile").read_text(encoding="utf-8").rstrip() + """
RUN mkdir -p /state && chown 10001:10001 /state
COPY --chown=10001:10001 src/backend/ /work/
USER 10001:10001
"""
    frontend = f"""FROM {nginx}
COPY --chown=10001:10001 nginx.conf /etc/nginx/nginx.conf
COPY --chown=10001:10001 src/frontend/ /site/
USER 10001:10001
"""
    return {
        "compose.yaml": config, "nginx.conf": (ROOT / "docker/delivery.nginx.conf").read_bytes(),
        "runtime/api.Dockerfile": backend, "runtime/web.Dockerfile": frontend,
        ".dockerignore": "*\n!nginx.conf\n!src/\nsrc/**\n!src/backend/\n!src/frontend/\n!src/backend/tests/\n"
                         + "".join(f"!{name}\n" for name in sorted(SOURCES)),
        "README.md": f"""# 衡仓 · 多仓调拨

解压后在本目录运行 `docker compose up --build -d --wait`，打开 [本机工作台](http://127.0.0.1:{PORT})。
首次构建需要联网下载镜像和依赖。若端口已占用，可在启动命令前设置 `TRANSFER_PORT=18084`，并改用该端口访问。

1. 用入库单 RC1 将商品 BOOK 的 10 件库存录入仓库 A。
2. 创建调拨单 TR1，从 A 调往 B，数量 6。此时 A 的预留量为 6，可用量为 4。再调 5 件应提示可用库存不足。
3. 点击 TR1 的收货按钮，A 剩 4 件，B 有 6 件。换一个单号创建反向调拨，再撤销并核对两个仓库的可用量。
4. 用 `docker compose down` 停止服务。重新启动同一份交付时，Docker 卷会保留库存和单据。

本机功能演示，无需模型密钥。样例没有生产身份验证，请只使用测试数据，勿对外开放端口。
应用文件取自原始交付 ZIP，SHA-256 为 `{digest}`。构建使用平台测试环境的依赖列表。
""",
    }


def write_bundle(root: Path, delivery: bytes) -> str:
    """Package verified bytes, never a mutable workspace, database or model configuration."""
    from app.services.artifacts import MAX_FILE_BYTES

    files = _runtime(sha256(delivery).hexdigest())
    with ZipFile(BytesIO(delivery)) as source:
        entries = [item for item in source.infolist() if item.filename.startswith("src/")]
        if len(entries) != len(SOURCES) or {item.filename for item in entries} != SOURCES:
            raise ValueError("Expected the four transfer source files")
        for item in entries:
            if item.file_size > MAX_FILE_BYTES:
                raise ValueError("Oversized transfer source")
            files[item.filename] = source.read(item)
    target = root / "transfer-compose.zip"
    with NamedTemporaryFile(dir=root, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with ZipFile(staging, "w") as output:
            for name, data in sorted(files.items()):
                entry = ZipInfo("transfer-compose/" + name)
                entry.create_system, entry.external_attr = 3, 0o100644 << 16
                output.writestr(entry, data, compress_type=ZIP_DEFLATED)
        digest = sha256(staging.read_bytes()).hexdigest()
        staging.replace(target)
        return digest
    finally:
        staging.unlink(missing_ok=True)
