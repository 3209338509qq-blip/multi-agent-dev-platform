"""Billable end-to-end test of an isolated production Compose deployment."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from tempfile import mkdtemp
from zipfile import ZipFile

import httpx

from check_compose import ROOT, UP, isolated_stack, wait_ready
from live_delivery import BOOKING, DISCOUNT, DISPATCH, FULFILLMENT, INVENTORY, RAIL, RENTAL, TICKET, TRANSFER, run_project, verify

SCENARIOS = {"discount": DISCOUNT, "inventory": INVENTORY, "booking": BOOKING, "transfer": TRANSFER,
             "fulfillment": FULFILLMENT, "rental": RENTAL, "ticket": TICKET, "rail": RAIL, "dispatch": DISPATCH}

sys.path.insert(0, str(ROOT / "backend"))
MAX_CALLS = 12
MODEL_RETRIES = 1
SETTINGS = f"""LLM_MAX_RETRIES={MODEL_RETRIES}
MAX_PARALLEL_TASKS=1
TASK_MAX_RETRIES=1
DEBUG_MAX_ROUNDS=2
"""


def model_timeout():
    try:
        seconds = int(os.getenv("MADP_SMOKE_TIMEOUT_SECONDS", "185"))
        if 30 <= seconds <= 1800:
            return seconds
    except ValueError:
        pass
    raise SystemExit("MADP_SMOKE_TIMEOUT_SECONDS must be an integer between 30 and 1800")


def development_timeout(seconds, single_run):
    # Give slower local providers a larger per-call allowance without raising
    # the two-hour deadline or changing the project budget and call limit.
    return min(7200, max(1800, 6 * seconds)) if single_run else 1800


def live_settings(seconds, *, split_tests=False, token_budget=100000):
    # A slow provider can spend the entire read timeout before a retry starts.
    # Split generation makes two sequential requests in one agent attempt.
    # Allow each its own transport retry, within the existing project deadline.
    response = seconds + 15
    requests = (2 if split_tests else 1) * (1 + MODEL_RETRIES)
    agent = min(development_timeout(seconds, True), max(1800, requests * response + 30))
    return (SETTINGS + f"LLM_TIMEOUT_SECONDS={response}\nAGENT_TIMEOUT_SECONDS={agent}\n"
            f"BACKEND_SPLIT_TESTS={int(split_tests)}\nPROJECT_TOKEN_BUDGET={token_budget}\n")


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


def _public_choice(choice):
    # Preserve signals used by OpenAICompatProvider without private reasoning,
    # tracking identifiers, tool arguments or the provider's refusal text.
    public = {}
    reason = choice.get("finish_reason")
    if reason in ("stop", "length", "max_tokens", "content_filter", "safety", "refusal", "tool_calls", "function_call"):
        public["finish_reason"] = reason
    if isinstance(choice.get("text"), str):
        public["text"] = choice["text"]
    message = choice.get("message")
    if not isinstance(message, dict):
        return public
    clean = {k: True for k in ("reasoning_content", "tool_calls", "function_call", "refusal") if message.get(k)}
    if "content" in message:
        content = message["content"]
        if isinstance(content, list):
            parts = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "refusal":
                    parts.append({"type": "refusal"})
                elif block.get("type") in ("text", "output_text"):
                    text = block.get("text")
                    parts.append({"type": block["type"], "text": text if isinstance(text, str) else None})
            content = parts
        # Keep malformed content invalid, without forwarding the object.
        clean["content"] = content if content is None or isinstance(content, (list, str)) else {}
    public["message"] = clean
    return public


def _public_reply(body, success):
    """Forward text and billing/retry signals, never upstream diagnostics."""
    if not isinstance(body, dict):
        return {}
    usage = body.get("usage")
    result = {}
    if isinstance(usage, dict):
        tokens = {}
        for name in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"):
            value = usage.get(name)
            if success and isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
                value = int(value)
            if type(value) is int and 0 <= value <= 2_147_483_647:
                tokens[name] = value
        if tokens:
            result["usage"] = tokens
    error = body.get("error")
    if error:
        known = ("insufficient_quota", "insufficient_balance", "billing_hard_limit_reached",
                 "rate_limit_exceeded", "server_error", "overloaded_error")
        codes = {k: error[k] for k in ("type", "code") if isinstance(error, dict) and error.get(k) in known}
        result["error"] = codes or {"type": "unknown"}
    elif success:
        choices = body.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            result["choices"] = [_public_choice(choices[0])]
    return result


async def forward(proc, endpoint, model, key, calls):
    # Only forward the selected model to the fixed host endpoint. Never accept a
    # destination or headers from the container. No host listening socket is needed.
    seconds = model_timeout()
    async with httpx.AsyncClient(timeout=httpx.Timeout(seconds, connect=15), trust_env=False) as client:
        while line := await proc.stdout.readline():
            request = json.loads(line)
            check_request(request, model, len(calls))
            calls.append(0)
            started = time.monotonic()
            print(f"Model call {len(calls)}/{MAX_CALLS}", flush=True)
            try:
                # httpx's read timeout is per chunk. Bound the complete exchange too.
                async with asyncio.timeout(seconds):
                    resp = await client.post(endpoint, json=request, headers={"Authorization": "Bearer " + key})
                status = resp.status_code
                try:
                    body = resp.json()
                except (ValueError, RecursionError):
                    body = {}
                    if resp.is_success:
                        status = 502
                if key in json.dumps(body, ensure_ascii=False):
                    status, body = 502, {}
                else:
                    body = _public_reply(body, resp.is_success)
            except (TimeoutError, httpx.TimeoutException):
                print("Upstream model request timed out", flush=True)
                status, body = 504, {}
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


def export_sources(root, destination=None):
    with ZipFile(root / "delivery.zip") as archive:
        export_entries(archive, destination or root / "exported", ("src/backend/", "src/frontend/"))


def export_entries(archive, destination, prefixes):
    from app.services.artifacts import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, allowed
    from app.services.workspace_files import create_binary

    entries = archive.infolist()
    if len(entries) > MAX_FILES or sum(entry.file_size for entry in entries) > MAX_TOTAL_BYTES:
        raise ValueError("Delivery exceeds project export limits")
    for item in entries:
        name = item.filename
        if name.startswith(prefixes) and allowed(name.split("/")):
            if item.file_size > MAX_FILE_BYTES or name.count("/") > 32:
                raise ValueError("Invalid source entry in delivery")
            create_binary(destination, Path(name), archive.read(item))


def previous_backend(directory, root):
    """Stage only the failed inventory project's public backend, never its settings or Git data."""
    from app.services.artifacts import MAX_TOTAL_BYTES

    directory = directory.resolve(strict=True)
    if (directory.parent != ROOT / "dist/live" or not directory.name.startswith("compose-inventory-")
            or not (directory / "failure.json").is_file()):
        raise ValueError("Expected a failed inventory run under dist/live")
    source = directory / "unfinished.zip"
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 2 * MAX_TOTAL_BYTES:
        raise ValueError("Expected a regular, bounded unfinished.zip")
    data = source.read_bytes()
    with ZipFile(BytesIO(data)) as archive:
        export_entries(archive, root / "starting", ("src/backend/",))
    if not (root / "starting/src/backend/app.py").is_file():
        raise ValueError("The failed run did not produce src/backend/app.py")
    return sha256(data).hexdigest()


def copy_backend(compose, root, project):
    project_id = project["id"]
    path = "/workspace/projects/" + project_id
    if not re.fullmatch("[0-9a-f]{32}", project_id) or project["workspace_path"] != path:
        raise ValueError("Unexpected Compose workspace")
    compose("exec", "-T", "backend", "mkdir", path + "/src")
    compose("cp", str(root / "starting/src/backend"), "backend:" + path + "/src/")


@asynccontextmanager
async def preserve_failure(client, root, calls):
    try:
        yield
    except (Exception, asyncio.CancelledError):
        # wait_for cancels the development task on timeout. The disposable
        # volumes are still available here, but disappear when the stack exits.
        try:
            await asyncio.wait_for(save_diagnostics(client, root, calls), timeout=15)
        except Exception as exc:
            print("Could not collect project diagnostics:", type(exc).__name__, flush=True)
        raise


async def develop(root, stack, upstream, scenario, repair_seconds=0, starting_sha=None):
    compose, command, env = stack
    web = "http://" + compose("port", "frontend", "80").strip()
    with httpx.Client(base_url=web, trust_env=False) as probe:
        wait_ready(probe)
    calls = []

    async def browser(action, payload):
        # Separate cold loads also verify the newly created project survives a reload.
        result = await asyncio.to_thread(
            subprocess.run, ["node", "frontend/scripts/start-delivery.mjs", web, str(root), action, scenario.template],
            cwd=ROOT, input=json.dumps(payload), text=True, stdout=subprocess.PIPE, check=True, timeout=60)
        return json.loads(result.stdout)

    async with httpx.AsyncClient(base_url=web, headers={"Origin": web}, trust_env=False, timeout=60) as client:
        if (await client.get("/api/projects")).raise_for_status().json() != []:
            raise RuntimeError("Expected an empty Compose database")
        async with preserve_failure(client, root, calls):
            async with relay(command, env, upstream, calls) as settings:
                response = (await client.put("/api/system/config", json=settings)).raise_for_status()
                applied = response.json()
                if (not isinstance(applied, dict) or applied.get("compose_mode") is not True
                        or applied.get("has_api_key") is not True
                        or any(not settings.get(key) or applied.get(key) != settings[key]
                               for key in ("llm_model", "llm_base_url"))):
                    raise RuntimeError("Expected the selected authenticated model inside Compose")
                if scenario.split_tests and applied.get("backend_split_tests") is not True:
                    raise RuntimeError("Expected two-stage backend generation inside Compose")
                limit = applied.get("project_token_budget")
                if scenario is DISPATCH and (type(limit) is not int or limit != scenario.token_budget):
                    raise RuntimeError("Unexpected dispatch project budget inside Compose")
                prepare = (lambda project: copy_backend(compose, root, project)) if starting_sha else None
                project, path, seq, payload = await run_project(
                    client, scenario, repair_seconds=repair_seconds, prepare_workspace=prepare,
                    browser=browser if scenario.browser else None)
            head = compose("exec", "-T", "backend", "git", "-C", project["workspace_path"],
                           "rev-parse", "HEAD", capture=True).strip()
            evidence = await verify(client, root, path, seq, payload, head, sandbox="local", scenario=scenario)
            metrics = (await client.get(path + "/metrics")).raise_for_status().json()
            if sum(200 <= code < 300 for code in calls) < (6 if scenario.split_tests else 5):
                raise RuntimeError("Expected successful model calls for all model-driven stages")
            if (metrics["estimated_tokens"] != evidence["estimated"]
                    or metrics["total_tokens"] + evidence["estimated"] != evidence["budget_used"]
                    or evidence["budget_used"] <= 0):
                raise RuntimeError("Token accounting differs between run events and project metrics")
            evidence.update(model_calls=calls, reported_tokens=metrics["total_tokens"], compose=True,
                            scenario=next(name for name, spec in SCENARIOS.items() if spec == scenario))
            if scenario.browser:
                evidence["launch"] = "chromium"
            if scenario.template:
                evidence["template"] = scenario.template
                evidence["requirement_sha256"] = sha256(project["requirement"].encode()).hexdigest()
            if starting_sha:
                evidence["starting_archive_sha256"] = starting_sha
            export_sources(root)
            subprocess.run(["node", "frontend/scripts/check-compose.mjs", web, project["id"], project["name"],
                            evidence["scenario"], str(root)],
                           cwd=ROOT, check=True, timeout=60)
            evidence["workbench_verified"] = True
            (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


async def save_diagnostics(client, root, calls):
    """Keep failure evidence from this isolated stack before its volumes disappear."""
    try:
        projects = (await client.get("/api/projects")).raise_for_status().json()
        if len(projects) == 1:
            path = "/api/projects/" + projects[0]["id"]
            tasks = (await client.get(path + "/tasks")).raise_for_status().json()
            summary = [{"role": task["agent_role"], "status": task["status"], "error": task.get("error")}
                       for task in tasks]
            report = {"model_calls": calls, "tasks": summary}
            try:
                attempts = (await client.get(path + "/runs", timeout=3)).raise_for_status().json()["items"]
                report["failed_attempts"] = [
                    {"role": run["agent_role"], "status": run["status"], "error": run.get("error")}
                    for run in attempts if run["status"] in ("failed", "timeout")
                ]
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                pass  # A missing history must not prevent saving the task summary or sources.
            # Capture counters before teardown, including failed attempts. Never
            # persist the raw metrics response, which also carries run details.
            try:
                metrics = (await client.get(path + "/metrics", timeout=2)).raise_for_status().json()
                reported, estimated = metrics["total_tokens"], metrics["estimated_tokens"]
                if all(type(value) is int and value >= 0 for value in (reported, estimated)):
                    report["observed_usage"] = {"reported_tokens": reported, "estimated_tokens": estimated}
            except (httpx.HTTPError, KeyError, ValueError, TypeError):
                pass
            (root / "failure.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            data = (await client.get(path + "/artifacts/download")).raise_for_status()
            if data.headers.get("content-type") == "application/zip":
                (root / "unfinished.zip").write_bytes(data.content)
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
        print("Could not save all diagnostics:", type(exc).__name__)


async def main():
    from app.agents.test_agent import TestAgent

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="discount")
    parser.add_argument("--resume-backend", type=Path, help="Reuse backend source from a failed inventory run")
    parser.add_argument("--repair-seconds", type=int, default=os.getenv("MADP_SMOKE_REPAIR_SECONDS", "0"),
                        help="Wait once for a manual repair and restart after a failed project (0–300s)")
    args = parser.parse_args()
    if args.resume_backend and args.scenario != "inventory":
        parser.error("--resume-backend requires --scenario inventory")
    if not 0 <= args.repair_seconds <= 300:
        parser.error("--repair-seconds must be between 0 and 300")
    scenario = SCENARIOS[args.scenario]
    if scenario.single_run and args.repair_seconds:
        parser.error(f"{args.scenario} requires a single run without manual repair")
    upstream = credentials()
    seconds = model_timeout()
    settings = live_settings(seconds, split_tests=scenario.split_tests, token_budget=scenario.token_budget)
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
    root = Path(mkdtemp(dir=output, prefix=f"compose-{args.scenario}-"))
    print("Evidence:", root, flush=True)
    starting_sha = previous_backend(args.resume_backend, root) if args.resume_backend else None
    with isolated_stack(settings) as stack:
        compose, _, _ = stack
        compose(*UP, "--build")
        timeout = development_timeout(seconds, scenario.single_run)
        await asyncio.wait_for(develop(root, stack, upstream, scenario, args.repair_seconds, starting_sha), timeout)
    if scenario != DISCOUNT:
        # The verifier owns its Compose stack. Bound each operation there so
        # timeouts unwind its context manager and still remove the containers.
        subprocess.run([sys.executable, f"scripts/verify_{args.scenario}.py", str(root)],
                       cwd=ROOT, check=True)
        return
    subprocess.run(["node", "frontend/scripts/check-live-delivery.mjs", str(root), "--exported"],
                   cwd=ROOT, check=True, timeout=120)


if __name__ == "__main__":
    asyncio.run(main())
