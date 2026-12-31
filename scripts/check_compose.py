"""Run a full delivery on disposable Compose volumes, without using the user's model or workspace."""
from base64 import b64encode
import gzip
from hashlib import sha256
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import shlex
import subprocess
from tempfile import TemporaryDirectory
import time
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx


ROOT = Path(__file__).resolve().parents[1]
NAME = "双倍计算器"
MODEL = "compose-fixture"
UP = ("up", "-d", "--wait", "--wait-timeout", "120")


def wait_ready(client, broken=None):
    checks = {"database": "ok", "redis": "ok"}
    if broken:
        checks[broken] = "error"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            response = client.get("/health/ready")
            if (response.status_code == (503 if broken else 200)
                    and response.json()["checks"] == checks):
                assert client.get("/health").json()["service"] == "multi-agent-dev-platform"
                return
        except (httpx.TransportError, ValueError):
            pass  # Host port forwarding and Docker DNS can lag container health.
        time.sleep(0.5)
    raise RuntimeError(f"Expected readiness checks: {checks}")


def run_project(client, *, split=False):
    response = client.put("/api/system/config", json={
        "llm_base_url": "http://127.0.0.1:8765/v1", "llm_model": MODEL,
        "llm_api_key": "fixture-key", "debug_max_rounds": 0,
    }).raise_for_status()
    assert response.json()["compose_mode"] and "fixture-key" not in response.text
    assert response.json()["backend_split_tests"] is split
    # Put a literal search hit well beyond the directory preview. Both the UI
    # and PostgreSQL checks use this same project after service recovery.
    project = client.post("/api/projects", json={
        "name": "分阶段计算" if split else NAME,
        "requirement": "返回一个数字的两倍，包含测试和页面。\n" + ("" if split else "📚单据" * 400 + "Sku%_/交付凭证"),
    }).raise_for_status().json()
    path = "/api/projects/" + project["id"]
    version = {"expected_updated_at": project["updated_at"]}
    client.patch(path, params=version, json={"description": "验收"}).raise_for_status()
    assert client.patch(path, params=version, json={"description": "过期"}).status_code == 409
    client.post(path + "/run").raise_for_status()
    deadline = time.monotonic() + 180
    cursor = 0
    while time.monotonic() < deadline:
        events = client.get(path + "/events", params={"after_seq": cursor}).raise_for_status().json()
        for event in events:
            cursor = event["seq"] + 1
            if event["type"] == "project_completed":
                return path, event
            if event["type"] in ("project_failed", "project_cancelled"):
                tasks = client.get(path).raise_for_status().json()["tasks"]
                raise RuntimeError([task["error"] for task in tasks if task["error"]] or event["payload"])
        time.sleep(0.5)
    raise TimeoutError("No terminal delivery event")


def verify_delivery(client, path, event, *, split=False):
    config = client.get("/api/system/config").raise_for_status().json()
    assert config["llm_model"] == MODEL and config["has_api_key"]
    delivery = event["payload"]["delivery"]
    tests = delivery["tests"]
    assert tests["report_valid"] and not tests["smoke_only"] and tests["passed"] == 1
    assert delivery["verdict"] == "APPROVE" and delivery["commit"]
    runs = client.get(path + "/runs").raise_for_status().json()["items"]
    assert {run["agent_role"] for run in runs if run["status"] == "success"} == {
        "pm", "architect", "backend", "frontend", "test", "review", "git",
    }
    metrics = client.get(path + "/metrics").raise_for_status().json()
    assert metrics["total_tokens"] == sum(run["total_tokens"] for run in runs) == 5 * 36
    local = sum(run["estimated_tokens"] for run in runs)
    assert metrics["estimated_tokens"] == event["payload"]["estimated_tokens"] == local
    assert event["payload"]["run_tokens"] == metrics["total_tokens"] + local
    events = client.get(path + "/events").raise_for_status().json()
    attempts = {e["run_id"]: e["payload"] for e in events if e["type"] == "agent_completed"}
    assert all(attempts[r["id"]]["attempt_estimated_tokens"] == r["estimated_tokens"] for r in runs)
    stages = [e for e in events if e["type"] == "agent_stage"]
    assert [e["payload"]["stage"] for e in stages] == (["implementation", "tests"] if split else [])
    if split:
        backend, = [run for run in runs if run["agent_role"] == "backend"]
        assert all(e["task_id"] == backend["task_id"] and e["run_id"] == backend["id"] for e in stages)
        assert backend["total_tokens"] == 36 and backend["estimated_tokens"] == local > 0
    else:
        assert local == 0
    report = client.get(path + "/report").raise_for_status()
    assert "text/markdown" in report.headers["content-type"] and delivery["commit"] in report.text
    full = client.get(path).raise_for_status()
    light = client.get(path, params={"include_inputs": False}).raise_for_status()
    detail = full.json()
    for task in detail["tasks"]:
        task["input_data"] = None
    assert light.json() == detail and len(light.content) < len(full.content)
    assert light.headers["cache-control"] == "no-store"
    # Stable Python sort keeps the API's start-time and ID tie-break order.
    expected = sorted(runs, key=lambda run: run["duration_ms"], reverse=True)
    paged = []
    for offset in range(0, len(runs), 3):
        batch = client.get(path + "/runs", params={"sort": "duration", "limit": 3, "offset": offset})
        paged.extend(batch.raise_for_status().json()["items"])
    assert [run["id"] for run in paged] == [run["id"] for run in expected]
    url = f"{path}/deliveries/{event['seq']}/download"
    data = client.get(url).raise_for_status()
    assert data.headers["x-delivery-commit"] == delivery["commit"]
    assert data.headers["content-digest"] == f"sha-256=:{b64encode(sha256(data.content).digest()).decode()}:"
    assert client.get(url).raise_for_status().content == data.content
    with ZipFile(io.BytesIO(data.content)) as archive:
        assert archive.testzip() is None
        assert b"double(n)" in archive.read("src/backend/app.py" if split else "src/backend/calc.py")
        assert b"Double" in archive.read("src/frontend/index.html")
    print("Verified project, settings, report, metrics and delivery ZIP", delivery["commit"])
    return {"project_id": path.split("/")[-1], "delivery": delivery, "fresh_run": {"starts": 1},
            "delivery_sha256": sha256(data.content).hexdigest()}


def check_historical_usage(compose, client, path):
    project = UUID(path.rsplit("/", 1)[-1]).hex
    compose("exec", "-T", "postgres", "psql", "-U", "madp", "-d", "madp", "-v", "ON_ERROR_STOP=1", "-c", f"""
        UPDATE events SET payload = jsonb_set(payload::jsonb, '{{total_tokens}}', '2147483648')::json
            WHERE id = (SELECT min(id) FROM events WHERE project_id = '{project}' AND type = 'agent_completed');
        UPDATE events SET payload = jsonb_set(payload::jsonb, '{{estimated_tokens}}', '"invalid"')::json
            WHERE project_id = '{project}' AND type = 'project_completed';
    """)
    metrics = client.get(path + "/metrics").raise_for_status().json()
    assert metrics["total_tokens"] == 2**31 + 4 * 36
    assert metrics["estimated_tokens"] == 0
    assert f"{metrics['total_tokens']:,}" in client.get(path + "/report").raise_for_status().text
    print("PostgreSQL large and malformed historical counters verified")


def check_stage_search(compose, client, path):
    # Exercise real PostgreSQL enum comparisons at the end of the disposable
    # fixture's lifetime, without relying on timing the short scripted model calls.
    project = UUID(path.rsplit("/", 1)[-1]).hex

    def seed(statements):
        compose("exec", "-T", "postgres", "psql", "-U", "madp", "-d", "madp",
                "-v", "ON_ERROR_STOP=1", "-c", statements)

    def search(category, stage):
        return client.post("/api/projects/search", json={
            "category": category, "stage": stage, "query": NAME, "limit": 1,
        }).raise_for_status().json()

    seed(f"""
        UPDATE projects SET status = 'TESTING' WHERE id = '{project}';
        UPDATE tasks SET status = 'RETRYING' WHERE project_id = '{project}' AND agent_role = 'TEST';
    """)
    row, = search("active", "test")["items"]
    assert path.endswith("/" + row["id"]) and row["stages"] == [{"status": "retrying", "role": "test", "count": 1}]
    assert search("active", "review")["matched"] == 0
    seed(f"""
        UPDATE projects SET status = 'FAILED' WHERE id = '{project}';
        UPDATE tasks SET status = 'FAILED' WHERE project_id = '{project}' AND agent_role = 'TEST';
        UPDATE tasks SET status = 'BLOCKED' WHERE project_id = '{project}' AND agent_role IN ('REVIEW', 'GIT');
    """)
    row, = search("failed", "test")["items"]
    assert row["blocked_tasks"] == 2 and row["stages"] == [{"status": "failed", "role": "test", "count": 1}]
    assert search("failed", "git")["matched"] == 0
    print("PostgreSQL active, failed and blocked task filters verified")
    query = {"query": "SKU%_/", "include_match": True}
    row, = client.post("/api/projects/search", json=query).raise_for_status().json()["items"]
    assert row["match_excerpt"] == "📚单据" * 8 + "Sku%_/交付凭证"
    assert len(row["requirement"]) == 160
    assert not client.post("/api/projects/search", json={**query, "scope": "name"}).raise_for_status().json()["items"]
    print("PostgreSQL literal Unicode requirement excerpts verified")


def check_retry_guards(client):
    """Use only the disposable stack, before any model endpoint is started."""
    key = {"Idempotency-Key": uuid4().hex}
    payload = {"name": "提交回执", "requirement": "请勿重复创建"}
    first = client.post("/api/projects", json=payload, headers=key).raise_for_status().json()
    second = client.post("/api/projects", json=payload, headers=key).raise_for_status().json()
    assert first == second
    conflict = client.post("/api/projects", json={**payload, "name": "修改"}, headers=key)
    assert conflict.status_code == 409
    assert len(client.get("/api/projects").raise_for_status().json()) == 1
    path = "/api/projects/" + first["id"]
    old = {"expected_updated_at": first["updated_at"]}
    current = client.patch(path, params=old, json={"name": "新版"}).raise_for_status().json()
    assert client.post(path + "/cancel", params=old).status_code == 409
    client.delete(path, params={"expected_updated_at": current["updated_at"]}).raise_for_status()
    assert not client.get("/api/projects").raise_for_status().json()

    url = "/api/system/config"
    initial = client.get(url).raise_for_status().json()
    saved = client.put(url, json={
        "llm_base_url": "https://example.invalid/v1", "llm_model": "test",
        "llm_api_key": "temporary-fixture", "expected_revision": initial["revision"],
    }).raise_for_status()
    assert saved.json()["has_api_key"] and "temporary-fixture" not in saved.text
    assert client.delete(url + "/api-key", params={"expected_revision": initial["revision"]}).status_code == 409
    cleared = client.delete(url + "/api-key", params={"expected_revision": saved.json()["revision"]})
    assert not cleared.raise_for_status().json()["has_api_key"]
    print("PostgreSQL create replay, stale cancellation and settings revision guards verified")


def check_static_assets(client):
    page = client.get("/").raise_for_status()
    assert "frame-ancestors 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "SAMEORIGIN"
    assert page.headers["referrer-policy"] == "same-origin"
    assert page.headers["x-content-type-options"] == "nosniff"
    html = page.text
    paths = re.findall(r'(?:href|src)="(/assets/[^"]+\.(?:js|css))"', html)
    assert {Path(p).suffix for p in paths} == {".css", ".js"}
    raw = compressed = 0
    for path in paths:
        plain = client.get(path, headers={"Accept-Encoding": "identity"}).raise_for_status().content
        if len(plain) < 1024:
            continue
        with client.stream("GET", path, headers={"Accept-Encoding": "gzip"}) as response:
            response.raise_for_status()
            assert response.headers.get("content-encoding") == "gzip"
            assert "accept-encoding" in response.headers["vary"].lower()
            assert "immutable" in response.headers["cache-control"]
            body = b"".join(response.iter_raw())
        assert gzip.decompress(body) == plain
        raw += len(plain)
        compressed += len(body)
    assert 0 < compressed < raw
    print(f"Verified identical static JS/CSS assets: {raw} -> {compressed} bytes")


def check_stack(compose):
    compose(*UP, "--build")
    web = "http://" + compose("port", "frontend", "80").strip()
    api = "http://" + compose("port", "backend", "8000").strip()
    with httpx.Client(base_url=api, trust_env=False) as backend:
        wait_ready(backend)
    with httpx.Client(base_url=web, headers={"Origin": web}, trust_env=False, timeout=15) as client:
        wait_ready(client)
        assert client.get("/assets/missing.js").status_code == 404
        check_static_assets(client)
        assert client.get("/api/projects").json() == []
        check_retry_guards(client)
        fixture = (ROOT / "scripts/compose_fixture.py").read_text(encoding="utf-8")
        compose("exec", "-T", "-d", "backend", "python", "-c", fixture)
        path, event = run_project(client)
        original = verify_delivery(client, path, event)
        for service, check in (("redis", "redis"), ("postgres", "database")):
            compose("stop", service)
            wait_ready(client, broken=check)
            compose(*UP, "--no-build", service)
            wait_ready(client)
            print(service, "outage and recovery verified")
        compose(*UP, "--no-deps", "--no-build", "--force-recreate", "backend")
        wait_ready(client)
        assert verify_delivery(client, path, event) == original, "Delivery changed after backend replacement"
        with TemporaryDirectory() as proof:
            (Path(proof) / "evidence.json").write_text(json.dumps(original), encoding="utf-8")
            subprocess.run(["node", "frontend/scripts/check-compose.mjs", web, original["project_id"], NAME,
                            "double", proof], check=True, cwd=ROOT, timeout=60)
        subprocess.run(["node", "frontend/scripts/check-compose-recovery.mjs", web, path.split("/")[-1], NAME],
                       check=True, cwd=ROOT, timeout=90)
        check_historical_usage(compose, client, path)
        check_stage_search(compose, client, path)
        # The browser enabled split generation. Confirm it survives a backend
        # replacement, then use it for a real test run in the same stack.
        compose(*UP, "--no-deps", "--no-build", "--force-recreate", "backend")
        wait_ready(client)
        compose("exec", "-T", "-d", "backend", "python", "-c", fixture)
        split_path, split_event = run_project(client, split=True)
        verify_delivery(client, split_path, split_event, split=True)
        print("Split generation, usage and replay verified after settings reload")


@contextmanager
def isolated_stack(settings=""):
    if not __debug__:
        raise RuntimeError("Do not disable assertions for acceptance tests")
    project = "madp-check-" + uuid4().hex[:12]
    with TemporaryDirectory() as directory:
        override = Path(directory) / "override.yml"
        override.write_text("services:\n  backend:\n    volumes:\n      - test-workspace:/workspace\n"
                            "volumes:\n  test-workspace:\n", encoding="utf-8")
        bootstrap = Path(directory) / "acceptance.env"
        bootstrap.write_text(settings, encoding="utf-8")
        env = dict(os.environ, MADP_COMPOSE_ENV=str(bootstrap), MADP_WEB_PORT="0", MADP_BACKEND_PORT="0")
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")), "--project-name", project,
                   "--env-file", str(bootstrap), "-f", "docker-compose.yml", "-f", str(override)]

        def compose(*args, capture=False):
            # --wait-timeout only covers health checks, not the Docker daemon,
            # image build, port lookup, exec or final removal of the stack.
            timeout = 600 if "--build" in args else 180 if args[0] == "up" else 120
            return subprocess.run([*command, *args], cwd=ROOT, env=env, check=True, text=True,
                                  timeout=timeout,
                                  stdout=subprocess.PIPE if capture or args[0] == "port" else None).stdout

        try:
            yield compose, command, env
        finally:
            compose("down", "--volumes", "--rmi", "local")


if __name__ == "__main__":
    with isolated_stack() as (compose, _, _):
        check_stack(compose)
