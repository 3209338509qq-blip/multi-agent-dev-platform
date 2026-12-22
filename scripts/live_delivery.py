"""Run one isolated, billable development cycle with the production API and Docker."""
import asyncio
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

import httpx

ROOT = Path(__file__).resolve().parents[1]
GOAL = """创建中文单页应用「折扣计算器」。输入原价（元，最多两位小数）和优惠百分比（0 到 100 的整数），
显示实付金额和节省金额，展示两位小数。前端使用独立 index.html，原价和优惠输入框 id 分别为 price 和 discount，
点击“计算”通过相对地址调用后端，展示错误。后端入口 app.py 的 app，FastAPI + Pydantic v2。
POST /api/discount 接受 JSON 整数 price_cents（0 至 100000000）和 discount（0 至 100），
严格校验 JSON 整数，数字字符串、布尔值和浮点数（含 1.0）均返回 422。
返回整数 pay_cents 和 saved_cents。实付按四舍五入到分，节省=原价-实付。非法输入返回 422。
无状态计算，不需要存储、登录或第三方网络。使用 TestClient 编写至少 4 个独立 pytest 用例，
覆盖 1999 分优惠 15% 实付 1699 分、半分进位、优惠 100%、非法输入。实现简洁，文档简短。"""


def configure() -> Path:
    for name in ("BASE_URL", "MODEL", "API_KEY"):
        value = os.environ.get("MADP_SMOKE_" + name, "").strip()
        if not value:
            raise SystemExit("Missing MADP_SMOKE_" + name)
        os.environ["LLM_" + name] = value
    output = ROOT / "dist" / "live"
    output.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(dir=output, prefix="delivery-"))
    os.environ.update(
        WORKSPACE_ROOT=str(root), DATABASE_URL=f"sqlite+aiosqlite:///{root}/run.db",
        SANDBOX_BACKEND="docker", REDIS_URL="", MAX_PARALLEL_TASKS="1",
        LLM_PROVIDER="openai_compatible", LLM_TIMEOUT_SECONDS="185", LLM_MAX_RETRIES="1",
        TASK_MAX_RETRIES="1", DEBUG_MAX_ROUNDS="2", PROJECT_TOKEN_BUDGET="100000",
    )
    return root


async def run(root: Path):
    """Run the normal project API in-process, without publishing a temporary HTTP endpoint."""
    sys.path.insert(0, str(ROOT / "backend"))
    from app.main import app

    logging.getLogger("httpx").setLevel(logging.WARNING)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        project, path, seq, payload = await run_project(client)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=project["workspace_path"], text=True)
        await verify(client, root, path, seq, payload, head.strip(), sandbox="docker")


async def run_project(client):
    created = await client.post("/api/projects", json={
        "name": "折扣计算器", "requirement": GOAL, "config": {"skill_ids": []},
    })
    project = created.raise_for_status().json()
    path = "/api/projects/" + project["id"]
    print("Project:", project["id"], flush=True)
    (await client.post(path + "/run")).raise_for_status()
    cursor = 0
    while True:
        events = (await client.get(path + "/events", params={"after_seq": cursor})).raise_for_status().json()
        for event in events:
            cursor = event["seq"] + 1  # The API includes the requested sequence.
            payload = event["payload"] or {}
            print(event["seq"], event["type"], payload.get("role", ""), flush=True)
            if event["type"] in ("project_failed", "project_cancelled"):
                tasks = (await client.get(path)).json()["tasks"]
                errors = [t["error"] for t in tasks if t.get("error")]
                reason = errors or payload.get("reason")
                raise RuntimeError(str(reason)[:600])
            if event["type"] == "project_completed":
                return project, path, event["seq"], payload
        await asyncio.sleep(1)


# Independent checks use the exported files, never the generator's test suite.
VALID_CASES = [(0, 0), (1999, 15), (1, 50), (125, 10), (9999, 100), (100000000, 0)]
INVALID_CASES = [
    (-1, 10), (100000001, 20), (1, -1), (1, 101), (5, 1.5),
    ("100", 5), (100, "5"), (True, 5), (100, False), (100.0, 5), (100, 5.0),
]
CONTRACT = """from fastapi.testclient import TestClient
import pytest
from app import app

client = TestClient(app)

@pytest.mark.parametrize("price,rate", VALID_CASES)
def test_pay(price, rate):
    response = client.post("/api/discount", json={"price_cents": price, "discount": rate})
    assert response.status_code == 200
    data = response.json()
    pay = (price * (100-rate) + 50) // 100
    assert type(data["pay_cents"]) is int and data["pay_cents"] == pay
    assert type(data["saved_cents"]) is int and data["saved_cents"] == price-pay

@pytest.mark.parametrize("price,rate", INVALID_CASES)
def test_invalid(price, rate):
    assert client.post("/api/discount", json={"price_cents": price, "discount": rate}).status_code == 422
"""


async def check_contract(root: Path, data: bytes) -> int:
    from app.agents import AgentContext
    from app.agents.test_agent import TestAgent
    from app.models import AgentRole, TaskStatus
    from app.services.artifacts import allowed
    from app.services.workspace_files import create_binary

    with tempfile.TemporaryDirectory(dir=root) as folder, zipfile.ZipFile(io.BytesIO(data)) as archive:
        base = Path(folder)
        for name in archive.namelist():
            if name.startswith("src/backend/") and not name.startswith("src/backend/tests/") and allowed(name.split("/")):
                create_binary(base, Path(name), archive.read(name))
        cases = f"VALID_CASES = {VALID_CASES!r}\nINVALID_CASES = {INVALID_CASES!r}\n"
        create_binary(base, Path("src/backend/tests/test_contract.py"), (cases + CONTRACT).encode())
        ctx = AgentContext("contract", "live", AgentRole.TEST, "独立接口验收", "", workspace_path=folder)
        result = await TestAgent(sandbox_backend="docker").run(ctx)
        expected = len(VALID_CASES) + len(INVALID_CASES)
        if (result.status != TaskStatus.SUCCESS or result.output_data["passed"] != expected
                or result.output_data["total"] != expected):
            (root / "contract.log").write_text((result.output_data or {}).get("output", result.error or ""))
            raise RuntimeError(f"Independent checks failed. See {root / 'contract.log'}")
        return result.output_data["passed"]


async def verify(client, root, path, seq, payload, head, *, sandbox):
    runs = (await client.get(path + "/runs")).raise_for_status().json()["items"]
    successful = {r["agent_role"]: r for r in runs if r["status"] == "success"}
    if not {"test", "git"} <= successful.keys():
        raise RuntimeError("Delivery has no successful test or Git attempt")
    for role in ("pm", "architect", "backend", "frontend", "review"):
        if not successful.get(role, {}).get("model"):
            raise RuntimeError(f"No successful model invocation for {role}")
    summary = payload["delivery"]
    tests = summary["tests"]
    if not (tests["sandbox"] == sandbox and tests["report_valid"] and not tests["smoke_only"]
            and tests["passed"] >= 4 and not tests["failed"] and summary["verdict"] == "APPROVE"):
        raise RuntimeError(f"Delivery did not meet acceptance criteria: {tests}")
    if head != summary["commit"]:
        raise RuntimeError("Delivery hash does not match Git HEAD")
    data = (await client.get(f"{path}/deliveries/{seq}/download")).raise_for_status().content
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        nested_roles = ("src/frontend/backend/", "src/frontend/src/backend/",
                        "src/backend/frontend/", "src/backend/src/frontend/")
        if any(name.casefold().startswith(nested_roles) for name in archive.namelist()):
            raise RuntimeError("Delivery includes a second implementation inside the wrong role directory")
        for file in ("src/backend/app.py", "src/frontend/index.html", "docs/review_report.md"):
            if file not in archive.namelist() or not archive.read(file).strip():
                raise RuntimeError(f"Empty delivery file: {file}")
        if archive.testzip():
            raise RuntimeError("Invalid delivery ZIP")
    report = (await client.get(path + "/report")).raise_for_status().text
    label = {"docker": "Docker 容器沙箱", "local": "本地隔离虚拟环境"}[sandbox]
    if head not in report or "APPROVE" not in report or f"**执行环境**：{label}" not in report:
        raise RuntimeError("Project report does not match the verified delivery")
    (root / "report.md").write_text(report, encoding="utf-8")
    (root / "delivery.zip").write_bytes(data)
    checked = await check_contract(root, data)
    evidence = {"independent_tests": checked, "project_id": path.rsplit("/", 1)[-1], "delivery": summary,
                "runs": [{key: r[key] for key in ("agent_role", "model", "duration_ms", "status")} for r in runs],
                "budget_used": payload["run_tokens"], "estimated": payload.get("estimated_tokens", 0)}
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
    print("Verified:", head, tests, root / "delivery.zip", flush=True)
    return evidence


async def main():
    root = configure()
    try:
        await asyncio.wait_for(run(root), 1800)
    finally:
        from app.database import engine
        await engine.dispose()
    subprocess.run(["node", str(ROOT / "frontend/scripts/check-live-delivery.mjs"), str(root)],
                   check=True, timeout=120)


if __name__ == "__main__":
    asyncio.run(main())
