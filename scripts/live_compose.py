"""Billable end-to-end test of an isolated production Compose deployment."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from tempfile import mkdtemp
from zipfile import ZipFile

import httpx

from check_compose import ROOT, UP, isolated_stack, wait_ready
from live_delivery import run_project, verify

sys.path.insert(0, str(ROOT / "backend"))
MAX_CALLS = 12
SETTINGS = """LLM_MAX_RETRIES=1
MAX_PARALLEL_TASKS=1
TASK_MAX_RETRIES=1
DEBUG_MAX_ROUNDS=2
PROJECT_TOKEN_BUDGET=100000
"""


def credentials():
    values = []
    for name in ("BASE_URL", "MODEL", "API_KEY"):
        value = os.environ.get("MADP_SMOKE_" + name, "").strip()
        if not value:
            raise SystemExit("Missing MADP_SMOKE_" + name)
        values.append(value)
    base, model, key = values
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        raise SystemExit("Invalid MADP_SMOKE_BASE_URL") from None
    if (not url.host or url.userinfo or url.query or url.fragment or
            not (url.scheme == "https" or (url.scheme == "http" and url.host in ("127.0.0.1", "localhost", "::1")))):
        raise SystemExit("Use HTTPS or a loopback HTTP model endpoint without embedded credentials")
    return base.rstrip("/") + "/chat/completions", model, key


def check_request(request, model, count):
    if (not isinstance(request, dict) or request.get("model") != model or count >= MAX_CALLS
            or set(request) - {"model", "messages", "temperature", "max_tokens"}
            or not isinstance(request.get("messages"), list) or not request["messages"]
            or type(request.get("max_tokens")) is not int or not 0 < request["max_tokens"] <= 24000):
        raise RuntimeError("Unexpected model request or live call limit reached")
    for message in request["messages"]:
        if (not isinstance(message, dict) or set(message) != {"role", "content"}
                or message["role"] not in ("system", "user", "assistant")
                or not isinstance(message["content"], str)):
            raise RuntimeError("Expected a text-only model request")


async def forward(proc, endpoint, model, key, calls):
    # Only forward the selected model to the fixed host endpoint. Never accept a
    # destination or headers from the container. No host listening socket is needed.
    async with httpx.AsyncClient(timeout=httpx.Timeout(185, connect=15), trust_env=False) as client:
        while line := await proc.stdout.readline():
            request = json.loads(line)
            check_request(request, model, len(calls))
            calls.append(0)
            started = time.monotonic()
            print(f"Model call {len(calls)}/{MAX_CALLS}", flush=True)
            try:
                resp = await client.post(endpoint, json=request, headers={"Authorization": "Bearer " + key})
                status = resp.status_code
                try:
                    body = resp.json()
                except ValueError:
                    body = {}
                    if resp.is_success:
                        status = 502
                if key in json.dumps(body, ensure_ascii=False):
                    status, body = 502, {}
                if not resp.is_success and isinstance(body, dict):
                    # Preserve quota and usage signals without forwarding provider diagnostics.
                    error = body.get("error")
                    body = {"usage": body.get("usage"), "error": {
                        name: error.get(name) for name in ("type", "code") if isinstance(error, dict)
                    }}
            except httpx.TransportError as exc:
                print("Upstream transport failure:", type(exc).__name__, flush=True)
                status, body = 502, {}
            calls[-1] = status
            print(f"Model response HTTP {status} in {time.monotonic() - started:.1f}s", flush=True)
            proc.stdin.write((json.dumps([status, body]) + "\n").encode())
            await proc.stdin.drain()
    raise RuntimeError("Model relay closed unexpectedly")


@asynccontextmanager
async def relay(command, env, upstream, calls):
    source = (ROOT / "scripts/compose_relay.py").read_text(encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        *command, "exec", "-T", "backend", "python", "-u", "-c", source,
        cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, limit=8_000_000,
    )
    try:
        token = secrets.token_urlsafe()
        proc.stdin.write((token + "\n").encode())
        await proc.stdin.drain()
        port = int(await asyncio.wait_for(proc.stdout.readline(), 15))
        async with asyncio.TaskGroup() as group:
            task = group.create_task(forward(proc, *upstream, calls))
            try:
                yield {"llm_base_url": f"http://127.0.0.1:{port}/v1",
                       "llm_api_key": token, "llm_model": upstream[1], "max_parallel_tasks": 1}
            finally:
                task.cancel()
    finally:
        if proc.returncode is None:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            proc.kill()
            await proc.wait()


def export_sources(root):
    from app.services.artifacts import allowed
    from app.services.workspace_files import create_binary

    with ZipFile(root / "delivery.zip") as archive:
        for item in archive.infolist():
            name = item.filename
            if name.startswith(("src/backend/", "src/frontend/")) and allowed(name.split("/")):
                create_binary(root / "exported", Path(name), archive.read(item))


async def develop(root, stack, upstream):
    compose, command, env = stack
    web = "http://" + compose("port", "frontend", "80").strip()
    with httpx.Client(base_url=web, trust_env=False) as probe:
        wait_ready(probe)
    calls = []
    async with httpx.AsyncClient(base_url=web, headers={"Origin": web}, trust_env=False, timeout=60) as client:
        assert (await client.get("/api/projects")).raise_for_status().json() == []
        async with relay(command, env, upstream, calls) as settings:
            response = (await client.put("/api/system/config", json=settings)).raise_for_status()
            assert response.json()["compose_mode"] and response.json()["has_api_key"]
            project, path, seq, payload = await run_project(client)
        head = compose("exec", "-T", "backend", "git", "-C", project["workspace_path"],
                       "rev-parse", "HEAD", capture=True).strip()
        evidence = await verify(client, root, path, seq, payload, head, sandbox="local")
        metrics = (await client.get(path + "/metrics")).raise_for_status().json()
        if sum(200 <= code < 300 for code in calls) < 5:
            raise RuntimeError("Expected successful model calls for all five model-driven stages")
        if (metrics["estimated_tokens"] != evidence["estimated"]
                or metrics["total_tokens"] + evidence["estimated"] != evidence["budget_used"]
                or evidence["budget_used"] <= 0):
            raise RuntimeError("Token accounting differs between run events and project metrics")
        evidence.update(model_calls=calls, reported_tokens=metrics["total_tokens"], compose=True)
        (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        export_sources(root)
        subprocess.run(["node", "frontend/scripts/check-compose.mjs", web, project["id"], project["name"]],
                       cwd=ROOT, check=True, timeout=60)


async def main():
    from app.agents.test_agent import TestAgent

    upstream = credentials()
    # The relay alone needs the key. Do not inherit it into Docker or Chromium CLIs.
    for name, value in list(os.environ.items()):
        if name == "MADP_SMOKE_API_KEY" or value.strip() == upstream[2]:
            del os.environ[name]
    await TestAgent(sandbox_backend="docker").preflight()
    subprocess.run(["node", "--input-type=module", "-e",
                    'import { chromium } from "playwright"; await (await chromium.launch()).close();'],
                   cwd=ROOT / "frontend", check=True, timeout=30)
    output = ROOT / "dist/live"
    output.mkdir(parents=True, exist_ok=True)
    root = Path(mkdtemp(dir=output, prefix="compose-"))
    print("Evidence:", root, flush=True)
    with isolated_stack(SETTINGS) as stack:
        compose, _, _ = stack
        compose(*UP, "--build")
        await asyncio.wait_for(develop(root, stack, upstream), 1800)
    subprocess.run(["node", "frontend/scripts/check-live-delivery.mjs", str(root), "--exported"],
                   cwd=ROOT, check=True, timeout=120)


if __name__ == "__main__":
    asyncio.run(main())
