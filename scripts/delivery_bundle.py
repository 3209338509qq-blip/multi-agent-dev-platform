"""Build reproducible, loopback-only Compose demos from verified deliveries."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import yaml

from delivery_stack import HEALTH, ROOT

SOURCES = frozenset({
    "src/backend/app.py", "src/backend/requirements.txt",
    "src/backend/tests/test_app.py", "src/frontend/index.html",
})


@dataclass(frozen=True)
class Demo:
    title: str
    port: int
    steps: tuple[str, ...]
    records: str = "库存和单据"


DEMOS = {
    "dispatch": Demo("潮汐 · 冷链联运", 18093, (
        "登记车次 A、B、C。按总容量、冷藏容量和每站基价的顺序，分别填写 10、4、100，8、4、140 和 8、2、80。金额均为分。",
        "新运单 O1，普货 3 箱、冷货 2 箱，行程填 `A,1,2;B,2,4;A,4,5`。先锁舱，再收款 3360。",
        "每次操作使用新流水号。M1 用版本 1 把第 2 段改派到 C，退 840。M2 用版本 2 把第 3 段改派到 B，补 280。",
        "S1 用版本 3 发车第 1 段。R1 用版本 4 收货第 1 段，普货和冷货各损失 1 箱，退 900。",
        "S2 用版本 5 发车第 2 段。R2 用版本 6 收货第 2 段，损失普货 0 箱、冷货 1 箱，退 280。",
        "S3 用版本 7 发车第 3 段。R3 用版本 8 无损收货，两类损失均为 0。核对已送达、版本 9、收款 3640、退款 2020、净收 1620。",
    ), records="车次、货运单与调度流水"),
    "rail": Demo("经纬 · 城际联程", 18091, (
        "创建车次 G1，基价 500；车次 G2，基价 800。所有金额单位为分，仅模拟记账。",
        "订单 O1 填 `G1,B1,1,3;G2,A2,3,4;G1,B1,4,5`。一次锁三段，收款 3100。"
        "查询 G1 从 3 到 4 站的余座，B1 仍可售。",
        "流水 C1 用版本 1 把第 2 段改到 G1 A1，退 600。流水 C2 用版本 2 把第 1 段改到 G2 B3，补 600。",
        "流水 B1 用版本 3 验第 1 段。流水 R1 用版本 4 从第 2 段退程，退 1500。"
        "核对版本 5、累计收款 3700、累计退款 2100、净收 1600。",
    ), records="车次、联程订单和办理流水"),
    "ticket": Demo("光幕 · 演出票务", 18089, (
        "创建场次 S1，基价填 1000。金额单位为分，仅模拟记账。",
        "为场次 S1 创建订单 O1，座号填 `A1,C1`，锁座后收款 4000。另开订单选 A1 应提示座位已占用。",
        "为 O1 创建流水 M1，选换座，将 A1 换到 B1，退 1000。再用 M2 把 C1 换到 A1，补 2000。",
        "用 R1 退 B1，再退 2000。用 G1 核销 A1，已入场的票不能再退。核对收款 6000，退款 3000，净收 3000。",
    ), records="场次、订单和票务流水"),
    "transfer": Demo("衡仓 · 多仓调拨", 18083, (
        "用入库单 RC1 将商品 BOOK 的 10 件库存录入仓库 A。",
        "创建调拨单 TR1，从 A 调往 B，数量 6。此时 A 的预留量为 6，可用量为 4。再调 5 件应提示可用库存不足。",
        "点击 TR1 的收货按钮，A 剩 4 件，B 有 6 件。换一个单号创建反向调拨，再撤销并核对两个仓库的可用量。",
    )),
    "fulfillment": Demo("拾单 · 订单履约", 18085, (
        "用入库单 RC1 为商品 A 入库 10 件，再用 RC2 为商品 B 入库 4 件。",
        "创建订单 OD1，填写 A 6 件，添加一行 B 3 件。提交后，A 可用 4 件，B 可用 1 件。"
        "再用 OD2 订 A 1 件和 B 2 件，应提示“可用库存不足”，两种商品的预留量都不变。",
        "对 OD1 点击发货。A 在库 4 件，B 在库 1 件。用退货单 RT1 退回 OD1 的 A 2 件，"
        "A 在库变为 6 件，订单显示“部分退货”。重复提交 RT1 不会再次入库。",
        "用 RT2 再退 A 5 件，应提示“超过可退数量”。改为退 A 4 件，再用 RT3 退 B 3 件。"
        "OD1 显示“全部退货”，A 和 B 的可用量恢复为 10 件和 4 件。",
    )),
    "rental": Demo("镜场 · 设备租赁", 18087, (
        "金额单位为分，仅模拟记账。登记设备 A（日租 1200，押金 5000）和 B（日租 300，押金 2000）。",
        "预订 R1，设备填 `A,B`（英文逗号），起日 2028-02-28，止日 2028-03-02。"
        "止日不计租金，含闰日共 3 天，报价 4500，押金 7000。领用 R1 后占用押金 7000。",
        "预订 R2，设备仍填 `A,B`，起日 2028-03-01，止日 2028-03-03，应提示“档期冲突”。"
        "将起日改为 2028-03-02，两个租期相邻，预订成功。此时领用 R2 应提示“设备未归还”。",
        "用归还单 T1 归还 R1 的 A，损坏扣款填 250，应退 4750。R1 显示“部分归还”，仍占用 2000。"
        "按原内容再提交 T1，退款不增加。",
        "用 T2 归还 R1 的 B，扣款填 0。R1 显示“已结清”，核对占用 0、扣款 250、累计已退 6750，"
        "三项合计 7000。现在可以领用 R2。",
    ), records="设备、租单和归还记录"),
}


def _runtime(digest: str, scenario: str, example: bool):
    """Share isolation, health checks and worker count with the independent deployment."""
    demo = DEMOS[scenario]
    compose = yaml.safe_load((ROOT / "docker/delivery.compose.yml").read_text(encoding="utf-8"))
    # Portable releases keep their existing project and persistent volume names.
    # The disposable verifier's ledger belongs only to its temporary project.
    del compose["volumes"]
    compose["name"] = f"madp-{scenario}-{digest[:12]}"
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
        probe[-1] = probe[-1].replace("${HEALTH_PATH:?}", HEALTH[scenario])
    api["volumes"] = ["stock:/state"]
    api["environment"]["DB_PATH"] = "/state/app.db"
    variable = scenario.upper() + "_PORT"
    web["ports"] = [f"127.0.0.1:${{{variable}:-{demo.port}}}:8080"]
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
    steps = (*demo.steps, f"用 `docker compose down` 停止服务。重新启动同一份交付时，Docker 卷会保留{demo.records}。")
    instructions = "\n".join(f"{i}. {text}" for i, text in enumerate(steps, 1))
    origin = "仓库中的改进版示例源码 ZIP" if example else "原始交付 ZIP"
    return {
        "compose.yaml": config, "nginx.conf": (ROOT / "docker/delivery.nginx.conf").read_bytes(),
        "runtime/api.Dockerfile": backend, "runtime/web.Dockerfile": frontend,
        ".dockerignore": "*\n!nginx.conf\n!src/\nsrc/**\n!src/backend/\n!src/frontend/\n!src/backend/tests/\n"
                         + "".join(f"!{name}\n" for name in sorted(SOURCES)),
        "README.md": f"""# {demo.title}

解压后在本目录运行 `docker compose up --build -d --wait`，打开 [本机工作台](http://127.0.0.1:{demo.port})。
首次构建需要联网下载镜像和依赖。若端口已占用，可在启动命令前设置 `{variable}={demo.port + 1}`，并改用该端口访问。

{instructions}

本机功能演示，无需模型密钥。样例没有生产身份验证，请只使用测试数据，勿对外开放端口。
应用文件取自{origin}，SHA-256 为 `{digest}`。构建使用平台测试环境的依赖列表。
""",
    }


def write_bundle(root: Path, delivery: bytes, scenario: str, *, example: bool = False) -> str:
    """Package verified bytes, never a mutable workspace, database or model configuration."""
    from app.services.artifacts import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES

    if not isinstance(scenario, str) or scenario not in DEMOS:
        raise ValueError("Unsupported Compose demo scenario")
    if len(delivery) > 2 * MAX_TOTAL_BYTES:
        raise ValueError("Oversized delivery ZIP")
    files = _runtime(sha256(delivery).hexdigest(), scenario, example)
    with ZipFile(BytesIO(delivery)) as source:
        members = source.infolist()
        if len(members) > MAX_FILES or sum(item.file_size for item in members) > MAX_TOTAL_BYTES:
            raise ValueError("Delivery exceeds project export limits")
        entries = [item for item in members if item.filename.startswith("src/")]
        if len(entries) != len(SOURCES) or {item.filename for item in entries} != SOURCES:
            raise ValueError(f"Expected the four {scenario} source files")
        for item in entries:
            if item.file_size > MAX_FILE_BYTES:
                raise ValueError(f"Oversized {scenario} source")
            if item.orig_filename != item.filename or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG):
                raise ValueError("Expected regular source files")
            data = source.read(item)
            if not data.strip():
                raise ValueError("Empty source file")
            files[item.filename] = data
    folder = f"{scenario}-compose"
    target = root / f"{folder}.zip"
    with NamedTemporaryFile(dir=root, delete=False) as tmp:
        staging = Path(tmp.name)
    try:
        with ZipFile(staging, "w") as output:
            for name, data in sorted(files.items()):
                entry = ZipInfo(f"{folder}/{name}")
                entry.create_system, entry.external_attr = 3, 0o100644 << 16
                output.writestr(entry, data, compress_type=ZIP_DEFLATED)
        digest = sha256(staging.read_bytes()).hexdigest()
        staging.replace(target)
        return digest
    finally:
        staging.unlink(missing_ok=True)
