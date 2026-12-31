"""Run one isolated, billable development cycle with the production API and Docker."""
import asyncio
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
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


@dataclass(frozen=True)
class Scenario:
    name: str
    requirement: str
    minimum_tests: int
    single_run: bool = False
    browser: bool = False
    template: str = ""
    split_tests: bool = False
    token_budget: int = 100000


def template_scenario(name, minimum_tests, *, split_tests=False, token_budget=100000):
    # The production template is the only source for the acceptance contract.
    template = json.loads((ROOT / f"frontend/src/templates/{name}.json").read_text(encoding="utf-8"))
    return Scenario(template["name"], "\n".join(template["requirement"]), minimum_tests,
                    single_run=True, browser=True, template=template["label"],
                    split_tests=split_tests, token_budget=token_budget)


def observed_budget(events, payload, scenario):
    limits = [row["payload"].get("token_budget") for row in events
              if row["type"] in ("project_started", "project_completed")]
    limits.append(payload.get("token_budget"))
    if len(limits) != 3 or any(type(value) is not int or value != scenario.token_budget for value in limits):
        raise RuntimeError("Missing or inconsistent per-run token budget")
    return limits[-1]


FULFILLMENT = template_scenario("fulfillment", 12)
RENTAL = template_scenario("rental", 14)
TICKET = template_scenario("ticket", 16)
RAIL = template_scenario("rail", 18, split_tests=True)
DISPATCH = template_scenario("dispatch", 22, split_tests=True, token_budget=160000)


DISCOUNT = Scenario("折扣计算器", GOAL, 4)
INVENTORY = Scenario("小仓库 · 库存台账", """实现中文单页应用「小仓库 · 库存台账」，用于单个小仓库的入库、领用和补货提醒。
接口和 DOM id 必须完全遵守下列约定。后端 Python 3.12 FastAPI + Pydantic v2，app.py 的 app；使用标准库 sqlite3，数据库文件由环境变量 DB_PATH 指定，默认 inventory.db，自动建表，重启保留。使用参数化 SQL。
商品 JSON 包含 sku、name、minimum 和 stock。sku 是 1 到 32 位大写英文字母、数字或短横线。name 去掉首尾空白后不能为空，入库和所有接口返回的 name 都使用去掉首尾空白后的值。测试要核对创建响应和列表中的名称。
POST /api/items 接收 {sku,name,minimum}，201 返回商品，初始 stock=0，重复 SKU 返回 409。minimum 为 0 到 1000000 的严格 JSON 整数。
GET /api/items 直接返回商品数组，?low=true 仅返回 stock<=minimum 的商品。
POST /api/items/{sku}/moves 接收 {delta}，正数入库、负数领用，200 返回更新后的商品。delta 为 -1000000 至 1000000 的非零严格 JSON 整数。数量字段禁止布尔值、字符串和浮点数，非法请求 422。不存在的合法 SKU 返回 404。
变动和新增流水在同一事务中完成，使用 BEGIN IMMEDIATE 或原子条件更新，禁止超卖。库存不足返回 409，不改库存也不记流水，支持并发领用。
GET /api/items/{sku}/moves 直接返回该 SKU 的流水数组，按自增序号倒序，每条含 delta、balance（变动后库存）。未知 SKU 返回 404。
验收示例：从 0 开始依次入库 10、领用 3、入库 2，每步库存为 10、7、9。倒序流水的 (delta, balance) 必须是 [(2,9),(-3,7),(10,10)]。再领用 10 必须失败并保留这三条记录。
并发示例：首次入库 5 后，6 个请求同时各领用 1，应有 5 次成功、1 次返回 409。最后库存为 0，共 6 条流水，含最初入库的 (5,5)。请按倒序核对每条流水，不得遗漏入库或计入失败请求。
前端单文件 index.html，无外部资源，使用相对 URL。清晰精致的中文管理面板，手机不横向溢出，安全展示名称。输入框 #sku、#name、#minimum，按钮 #create 新建，列表 #items 显示商品和库存，#low 是低库存筛选复选框。文本框 #move-sku、带符号数字输入框 #delta 和 #apply 按钮提交变动，成功后刷新列表，#history 显示该 SKU 最近流水。#error 显示可见的中文错误，不能只用弹框。加载时读取列表。
用 TestClient 和独立临时数据库写至少 6 个 pytest 业务测试，覆盖重复建档、出入库、超卖回滚、临界筛选、非法输入、历史顺序。requirements.txt 包含 fastapi、pydantic>=2、uvicorn、httpx。
仅实现上述功能。后端保持紧凑，路由和模型可放 app.py，数据库逻辑可放 db.py，不需要额外分层或长篇文档。前端直接用 textContent 安全展示名称，切换筛选和变动后保持列表同步。超额领用时明确提示库存不足，持续可见至用户下一次操作，后台刷新不得清除。""", 6)


BOOKING = Scenario("有席 · 活动预约", """开发中文单页应用「有席 · 活动预约」，为多个活动场次管理限额报名、候补队列和取消递补。严格按下面的 HTTP 和页面契约，保持实现、文档和测试简洁，不需要登录或外部资源。
后端 Python 3.12，FastAPI + Pydantic v2，入口 app.py 的 app。标准库 sqlite3，DB_PATH 环境变量指定数据库文件，默认 booking.db。自动建表，重启保留。每请求独立连接，参数化 SQL，写操作在同一个 BEGIN IMMEDIATE 事务中先检查再修改，支持多进程并发，避免超订和重复报名。
POST /api/sessions 接收 {code,title,capacity}，创建场次返回 201 场次对象，重复 code 返回 409。code 为 1 到 16 位大写英文字母或数字。capacity 是 1 到 50 的严格 JSON 整数，拒绝布尔值、浮点数、字符串。title 和报名的 user 均为字符串，去掉首尾空白后不能为空，存储、比较和返回都使用去空白后的值。非法输入返回 422。
GET /api/sessions 直接返回场次数组，每个场次含 code,title,capacity,confirmed,waiting，后两项分别是已确认人数和候补人数，不计已取消。
POST /api/sessions/{code}/bookings 接收 {user}，201 返回报名对象 {id,user,status}。id 是全局自增整数。未满时 status 为 confirmed，满员为 waiting。同一场次同名用户已有未取消记录返回 409，跨场次允许，取消后可以重新报名生成新 id。
GET /api/sessions/{code}/bookings 直接返回该场次全部报名对象数组（含已取消），按 id 升序。
DELETE /api/sessions/{code}/bookings/{id} 返回 200，将记录改为 cancelled。取消已确认时，同场最早且仍在候补的一个人自动转 confirmed。取消候补不递补。重复取消返回 409，不改变任何记录。所有报名接口场次不存在、取消时 id 不存在或不属于该场次均返回 404。
示例：名额 1，甲乙丙丁依次报名，仅甲确认。取消乙后丙丁仍候补。取消甲后丙确认，丁候补。再次取消甲返回 409。甲重新报名排在丁之后。并发时仍按报名 id 先后分配名额。
前端单文件 index.html，精致中文管理面板，手机 390px 无横向溢出。相对 URL，安全使用 textContent。新建输入 #code #title #capacity 和按钮 #create，#sessions 展示场次及人数。#session 是 option 值为 code 的场次选择框，#user 输入姓名、#book 按钮报名。#bookings 逐行显示所选场次的所有报名姓名和中文状态（已确认、候补中、已取消），每条未取消记录有按钮 button[data-cancel] 属性值为该 id，点击直接取消。首次加载、切换和每次操作后同步数据。#error 显示可见中文错误，重复报名提示“请勿重复报名”，持续到下次用户操作，不用弹窗。
后端只需 app.py、requirements.txt（fastapi、pydantic>=2、uvicorn、httpx）、tests/test_app.py。用 TestClient 和每个测试独立临时数据库写至少 8 个简短独立 pytest 测试，覆盖非法输入、重复、满员、候补取消、顺序递补、重复取消、重新报名和场次隔离。""", 8, single_run=True)


TRANSFER = Scenario("衡仓 · 多仓调拨", """开发中文单页应用「衡仓 · 多仓调拨」，仓管员办理入库、调拨预留、收货和撤销。严格遵守以下契约，代码、文档和测试保持简洁。
Python 3.12 FastAPI + Pydantic v2，入口 app.py 的 app。标准库 sqlite3，数据库路径来自环境变量 DB_PATH，默认 transfer.db，自动建表，重启保留。每次请求独立连接，参数化 SQL。写入使用 BEGIN IMMEDIATE，所有幂等判断、库存校验和更新均在同一个事务内完成。多进程并发时仍不能重复扣减或超卖。
ref、warehouse、source、target、sku 均为 1 至 16 位大写英文字母或数字，source 不能等于 target。qty 为 1 至 1000 的严格 JSON 整数，拒绝布尔值、字符串和浮点数。非法输入 422。
GET /api/stock 直接返回库存数组，每个仓库与 SKU 组合仅一行 {warehouse,sku,on_hand,reserved,available}，可用量 available=在库量 on_hand-预留量 reserved，均为非负整数。初始空库，首次入库或收货才建行，即使归零也保留。
POST /api/receipts 接收并返回 {ref,warehouse,sku,qty}，入库增加在库量，新建返回 201。
POST /api/transfers 接收 {ref,source,target,sku,qty}，新建返回 201 调拨单对象（以上全部字段加 status，初始 pending）。仅增加来源仓预留量。来源无库存或可用量不足返回 409，detail 为“可用库存不足”，失败不留单、不占用 ref、不改库存。
入库和调拨的单号 ref 分开唯一。两种创建请求都必须先查重，同一接口同单号同内容重放返回 200 和原单当前状态，不再修改库存，即使已收货或撤销。相同单号不同内容 409。
POST /api/transfers/{ref}/receive 收货，从来源仓的在库量与预留量都扣减该数量，目标仓在库量增加，状态改为 received。POST /api/transfers/{ref}/cancel 撤销，仅释放预留，状态改为 cancelled。均返回 200 和更新后的调拨单。重复相同操作 200 且不再变动，已结束后执行相反操作 409，未知单号 404。两种操作并发只允许一个终态。
GET /api/transfers 直接返回全部调拨单数组，按创建先后倒序，状态变化不改变顺序。例：A 入库 10，调往 B 预留 6，A 在库 10 预留 6 可用 4，再调 5 应失败。收货后 A 在库 4 可用 4，B 在库 6 可用 6。
前端仅 index.html，无外部资源，相对 URL，安全使用 textContent。精致的中文工作台，390px 手机无横向溢出。入库输入框 #receipt-ref #warehouse #receipt-sku #receipt-qty，按钮 #add。调拨输入框 #ref #source #target #sku #qty，按钮 #reserve。#stock 逐行展示仓库、SKU、在库、预留、可用量。#transfers 逐行显示单号和中文状态（待收货、已收货、已撤销），每个待收货单有 button[data-receive] 和 button[data-cancel]，属性值是单号，点击直接收货或撤销。首次加载及每次成功后刷新两张列表，#error 保持可见的中文错误到下次操作，库存不足时显示“可用库存不足”，不用弹窗。
后端只需 app.py、requirements.txt（fastapi、pydantic>=2、uvicorn、httpx）、tests/test_app.py。用 TestClient 每个测试独立临时数据库编写至少 10 个简短独立 pytest 业务测试，覆盖非法输入、库存变化、重放、冲突、回滚、终态互斥、仓库及 SKU 隔离。""", 10, single_run=True, browser=True)


async def run_project(client, scenario=DISCOUNT, *, repair_seconds=0, prepare_workspace=None, browser=None):
    if scenario.single_run and (repair_seconds or prepare_workspace):
        raise ValueError("Scenario requires a fresh run without manual repair")
    if scenario.browser and not callable(browser):
        raise ValueError("Scenario requires a browser launch")
    spec = {"name": scenario.name, "requirement": scenario.requirement}
    if browser is not None:
        project = await browser("create", spec)
        if (project.get("status") != "planning" or project.get("config", {}).get("skill_ids")
                or any(project.get(k) != v for k, v in spec.items())):
            raise RuntimeError("Browser did not create the requested empty project")
    else:
        created = await client.post("/api/projects", json={**spec, "config": {"skill_ids": []}})
        project = created.raise_for_status().json()
    path = "/api/projects/" + project["id"]
    print("Project:", project["id"], flush=True)
    if scenario.single_run:
        files = (await client.get(path + "/artifacts")).raise_for_status().json()["files"]
        runs = (await client.get(path + "/runs")).raise_for_status().json()
        if (files != [] or runs.get("items") != []
                or type(runs.get("total")) is not int or runs["total"] != 0):
            raise RuntimeError("Expected an empty workspace and no prior runs")
    if prepare_workspace:
        prepare_workspace(project)
    if browser is not None:
        await browser("run", {"id": project["id"], "name": project["name"]})
    else:
        (await client.post(path + "/run")).raise_for_status()
    cursor = 0
    starts = 0
    repair_deadline = None
    previous = None
    loop = asyncio.get_running_loop()
    while True:
        events = (await client.get(path + "/events", params={"after_seq": cursor})).raise_for_status().json()
        for index, event in enumerate(events):
            cursor = event["seq"] + 1  # The API includes the requested sequence.
            payload = event["payload"] or {}
            print(event["seq"], event["type"], payload.get("role", ""), flush=True)
            if event["type"] == "project_started":
                starts += 1
                repair_deadline = None
            if event["type"] == "project_failed" and repair_seconds and previous is None:
                # A human can inspect and correct the workspace through the normal
                # editor. Do not rewrite a failing test or restart automatically.
                previous = {"seq": event["seq"], "run_tokens": payload["run_tokens"],
                            "estimated_tokens": payload.get("estimated_tokens", 0)}
                repair_deadline = loop.time() + repair_seconds
                print(f"Inspect and restart within {repair_seconds}s: "
                      f"{client.base_url}#/projects/{project['id']}", flush=True)
                continue
            if event["type"] in ("project_failed", "project_cancelled"):
                tasks = (await client.get(path)).json()["tasks"]
                errors = [t["error"] for t in tasks if t.get("error")]
                reason = errors or payload.get("reason") or "no task error was recorded"
                raise RuntimeError(f"{event['type']} for {project['id']}: {str(reason)[:600]}")
            if event["type"] == "project_completed":
                if scenario.single_run:
                    if starts != 1 or any(item["type"] in ("project_started", "project_failed", "project_cancelled",
                                                           "project_completed") for item in events[index + 1:]):
                        raise RuntimeError("Expected exactly one project start")
                    payload = {**payload, "fresh_run": {"initial_files": 0, "initial_runs": 0, "starts": starts}}
                if previous:
                    payload = {**payload, "previous_failure": previous}
                return project, path, event["seq"], payload
        if repair_deadline is not None and loop.time() >= repair_deadline:
            raise TimeoutError(f"Project {project['id']} was not restarted in the repair window")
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


def check_single_delivery(summary, scenario):
    tests = summary.get("tests") or {}
    if not isinstance(tests, dict):
        raise RuntimeError("Malformed business test summary")
    counts = [tests.get(k) for k in ("passed", "failed", "skipped", "total")]
    if not (all(type(x) is int and x >= 0 for x in counts)
            and sum(counts[:3]) == counts[3] and counts[0] >= scenario.minimum_tests and counts[1] == 0
            and (not scenario.template or counts[2] == 0)
            and tests.get("status") == "success" and type(tests.get("exit_code")) is int and tests["exit_code"] == 0
            and tests.get("report_valid") is True and tests.get("smoke_only") is False and tests.get("reused") is False
            and type(summary.get("iteration")) is int and summary["iteration"] == 0
            and summary.get("review_reused") is False
            and summary.get("verdict") == "APPROVE"):
        raise RuntimeError("Expected a fresh review and consistent, passing business tests")


async def download_delivery(client, path, seq, head):
    """Require both responses to describe the same verified snapshot."""
    archive_url = f"{path}/deliveries/{seq}/download"
    data = None
    for _ in range(2):
        response = (await client.get(archive_url)).raise_for_status()
        if data is not None and data != response.content:
            raise RuntimeError("Repeated download of the same commit returned different bytes")
        data = response.content
        checksum = sha256(data)
        if (response.headers.get("x-delivery-commit") != head
                or response.headers.get("content-digest") != f"sha-256=:{b64encode(checksum.digest()).decode()}:"):
            raise RuntimeError("ZIP response does not match the recorded commit and checksum")
    return data, checksum.hexdigest()


def completed_backend_stages(events, task_id, run_id):
    """Only a single successful attempt may supply the two stages, never a prior retry."""
    timeline = []
    for event in events:
        payload = event.get("payload") or {}
        if (not task_id or not run_id or event.get("task_id") != task_id
                or event.get("run_id") != run_id or payload.get("role") != "backend"):
            continue
        kind = event["type"]
        if kind in ("agent_started", "agent_stage", "agent_completed", "agent_failed"):
            timeline.append((kind, payload.get("stage") if kind == "agent_stage" else None))
    if timeline != [("agent_started", None), ("agent_stage", "implementation"),
                    ("agent_stage", "tests"), ("agent_completed", None)]:
        raise RuntimeError("Expected implementation and tests in the successful backend attempt")
    return [stage for kind, stage in timeline if kind == "agent_stage"]


async def verify(client, root, path, seq, payload, head, *, sandbox, scenario=DISCOUNT):
    runs = (await client.get(path + "/runs")).raise_for_status().json()["items"]
    successful = {r["agent_role"]: r for r in runs if r["status"] == "success"}
    if not {"test", "git"} <= successful.keys():
        raise RuntimeError("Delivery has no successful test or Git attempt")
    for role in ("pm", "architect", "backend", "frontend", "review"):
        if not successful.get(role, {}).get("model"):
            raise RuntimeError(f"No successful model invocation for {role}")
    summary = payload["delivery"]
    tests = summary["tests"]
    if scenario.single_run:
        check_single_delivery(summary, scenario)
    if not (tests["sandbox"] == sandbox and tests["report_valid"] and not tests["smoke_only"]
            and tests["passed"] >= scenario.minimum_tests and not tests["failed"] and summary["verdict"] == "APPROVE"):
        raise RuntimeError(f"Delivery did not meet acceptance criteria: {tests}")
    if head != summary["commit"]:
        raise RuntimeError("Delivery hash does not match Git HEAD")
    data, digest = await download_delivery(client, path, seq, head)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        nested_roles = ("src/frontend/backend/", "src/frontend/src/backend/",
                        "src/backend/frontend/", "src/backend/src/frontend/")
        if any(name.casefold().startswith(nested_roles) for name in archive.namelist()):
            raise RuntimeError("Delivery includes a second implementation inside the wrong role directory")
        required = ["src/backend/app.py", "src/frontend/index.html", "docs/review_report.md"]
        if scenario.browser:
            required.extend(["src/backend/requirements.txt", "src/backend/tests/test_app.py"])
        for file in required:
            if file not in archive.namelist() or not archive.read(file).strip():
                raise RuntimeError(f"Empty delivery file: {file}")
        if archive.testzip():
            raise RuntimeError("Invalid delivery ZIP")
    report = (await client.get(path + "/report")).raise_for_status().text
    if scenario.single_run and "| 项目启动次数 | 1 |" not in report.splitlines():
        raise RuntimeError("Project report does not confirm a single launch")
    label = {"docker": "Docker 容器沙箱", "local": "本地隔离虚拟环境"}[sandbox]
    if head not in report or "APPROVE" not in report or f"**执行环境**：{label}" not in report:
        raise RuntimeError("Project report does not match the verified delivery")
    (root / "report.md").write_text(report, encoding="utf-8")
    (root / "delivery.zip").write_bytes(data)
    evidence = {"project_id": path.rsplit("/", 1)[-1], "delivery": summary,
                "delivery_sha256": digest, "repeat_download_verified": True,
                "runs": [{key: r[key] for key in ("agent_role", "model", "duration_ms", "status")} for r in runs],
                "budget_used": payload["run_tokens"], "estimated": payload.get("estimated_tokens", 0)}
    previous = payload.get("previous_failure")
    if previous:
        evidence["previous_failure"] = previous
        evidence["budget_used"] += previous["run_tokens"]
        evidence["estimated"] += previous["estimated_tokens"]
    if scenario == DISCOUNT:
        evidence["independent_tests"] = await check_contract(root, data)
    if scenario.single_run:
        evidence["fresh_run"] = payload["fresh_run"]
    if scenario.split_tests:
        events = (await client.get(path + "/events")).raise_for_status().json()
        backend = successful["backend"]
        evidence["backend_stages"] = completed_backend_stages(events, backend["task_id"], backend["id"])
        if scenario is DISPATCH:
            evidence["project_token_budget"] = observed_budget(events, payload, scenario)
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
