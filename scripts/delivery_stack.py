"""Deploy only the checked delivery snapshot, isolated from the development stack."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
import time
from uuid import uuid4
from zipfile import ZipFile

import httpx

from live_compose import MAX_CALLS, ROOT, export_entries
from live_delivery import DISPATCH, TICKET, check_single_delivery

HEALTH = {"inventory": "/api/items", "booking": "/api/sessions",
          "transfer": "/api/stock", "fulfillment": "/api/stock", "rental": "/api/desk", "ticket": "/api/desk",
          "rail": "/api/desk", "dispatch": "/api/desk"}


def together(count, request):
    """Release all clients at once and return responses in submission order."""
    barrier = Barrier(count, timeout=10)

    def start(index):
        barrier.wait()
        return request(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(start, range(count)))


def check_browser_origin(evidence, scenario):
    """Refuse to count a manual restart, seeded backend or fixture as a fresh delivery."""
    origin = evidence.get("fresh_run")
    if (origin != {"initial_files": 0, "initial_runs": 0, "starts": 1}
            or any(type(v) is not int for v in origin.values())
            or "previous_failure" in evidence or "starting_archive_sha256" in evidence
            or evidence.get("launch") != "chromium" or evidence.get("compose") is not True
            or evidence.get("workbench_verified") is not True):
        raise SystemExit("Expected one Chromium launch from an empty Compose workspace")
    # Earlier scenarios predate checksum-verified, byte-identical downloads.
    if (scenario is TICKET or scenario.split_tests or "repeat_download_verified" in evidence) and evidence.get("repeat_download_verified") is not True:
        raise SystemExit("Missing repeat download verification")
    used, estimated, reported = (evidence.get(name) for name in ("budget_used", "estimated", "reported_tokens"))
    if (not all(type(n) is int and n >= 0 for n in (used, estimated, reported))
            or used == 0 or used != estimated + reported):
        raise SystemExit("Inconsistent model usage in delivery evidence")
    calls = evidence.get("model_calls")
    roles = {"pm", "architect", "frontend", "backend", "review"}
    runs = evidence.get("runs")
    if not isinstance(runs, list) or not all(isinstance(row, dict) and isinstance(row.get("agent_role"), str)
                                             for row in runs):
        raise SystemExit("Invalid run history")
    successful = {row["agent_role"]: row.get("model") for row in runs if row.get("status") == "success"}
    if (not isinstance(calls, list) or len(calls) > MAX_CALLS
            or not all(type(code) is int and (code == 0 or 100 <= code < 600) for code in calls)
            or sum(200 <= code < 300 for code in calls) < len(roles)
            or not {"test", "git"} <= successful.keys()
            or not all(isinstance(successful.get(role), str) and successful[role].strip() for role in roles)):
        raise SystemExit("Missing successful model, test or Git stages")
    delivery = evidence.get("delivery", {})
    commit = delivery.get("commit") if isinstance(delivery, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        raise SystemExit("Missing verified delivery commit")
    check_single_delivery(delivery, scenario)
    if scenario.template:
        if (evidence.get("template") != scenario.template
                or evidence.get("requirement_sha256") != sha256(scenario.requirement.encode()).hexdigest()):
            raise SystemExit("Missing or changed template requirement")
        if delivery["tests"].get("sandbox") != "local":
            raise SystemExit("Expected the complete test suite inside the Compose backend")
    limit = evidence.get("project_token_budget")
    if scenario is DISPATCH and (type(limit) is not int or limit != scenario.token_budget):
        raise SystemExit("Missing or inconsistent dispatch budget")
    if scenario.split_tests and (evidence.get("backend_stages") != ["implementation", "tests"]
                             or sum(200 <= code < 300 for code in calls) < len(roles) + 1):
        raise SystemExit("Missing two-stage backend generation evidence")


def read_delivery(root, scenario):
    from app.services.artifacts import MAX_FILE_BYTES, MAX_TOTAL_BYTES

    receipt = root / "evidence.json"
    if receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > MAX_FILE_BYTES:
        raise SystemExit("Expected a regular, bounded evidence.json")
    try:
        evidence = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise SystemExit("Cannot read a valid UTF-8 JSON object from evidence.json") from None
    if not isinstance(evidence, dict):
        raise SystemExit("Expected a JSON object in evidence.json")
    if evidence.get("scenario") != scenario:
        raise SystemExit(f"Expected a {scenario} delivery directory")
    source = root / "delivery.zip"
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 2 * MAX_TOTAL_BYTES:
        raise SystemExit("Expected a regular, bounded delivery.zip")
    data = source.read_bytes()
    if evidence.get("delivery_sha256") != sha256(data).hexdigest():
        raise SystemExit("ZIP checksum differs from the verified delivery")
    return evidence, data


@contextmanager
def deployment(root, scenario, data):
    health = HEALTH[scenario]
    # Re-extract the delivered snapshot into a fresh directory on every replay.
    with TemporaryDirectory(prefix=scenario + "-", dir=root) as directory:
        work = Path(directory)
        with ZipFile(BytesIO(data)) as archive:
            export_entries(archive, work, ("src/backend/", "src/frontend/"))
        index = (work / "src/frontend/index.html").read_bytes()
        if not index or not (work / "src/backend/app.py").is_file():
            raise ValueError("The delivered frontend or backend is missing")
        # Colima may share dist/live but not the repository's docker directory.
        (work / "nginx.conf").write_bytes((ROOT / "docker/delivery.nginx.conf").read_bytes())
        empty = work / "empty.env"
        empty.touch()
        env = dict(os.environ, DELIVERY_ROOT=str(work), HEALTH_PATH=health,
                   DELIVERY_USER=f"{os.getuid()}:{os.getgid()}")
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")), "--env-file", str(empty),
                   "-p", f"madp-{scenario}-" + uuid4().hex[:12], "-f", "docker/delivery.compose.yml"]

        with gateway(command, ROOT, env, index, health) as (client, recreate, _):
            yield client, recreate


@contextmanager
def gateway(command, cwd, env, index, health, *, build=False):
    """Start only an isolated test project and verify the bytes served through its gateway."""
    def compose(*args):
        return subprocess.run([*command, *args], cwd=cwd, env=env, check=True, text=True, timeout=300 if build else 120,
                              stdout=subprocess.PIPE if args[0] in ("port", "ps") else None).stdout

    up = ("up", "-d", "--wait", "--wait-timeout", "90")
    images = ("--rmi", "local") if build else ()
    try:
        compose(*up, "--build" if build else "--no-build")
        address = compose("port", "web", "8080").strip()
        if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
            raise RuntimeError("Expected loopback-only website")
        with httpx.Client(base_url="http://" + address, trust_env=False, timeout=10) as client:
            wait_ready(client, index, health)

            def recreate():
                previous = compose("ps", "-q", "api").strip()
                compose(*up, "--no-build", "--force-recreate", "--no-deps", "api")
                current = compose("ps", "-q", "api").strip()
                if not previous or not current or previous == current:
                    raise RuntimeError("Delivered API was not recreated")
                wait_ready(client, index, health)

            yield client, recreate, compose
    finally:
        compose("down", "--volumes", *images)


def wait_ready(client, index, health):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if client.get("/").content == index and client.get(health).is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise RuntimeError("The published page or API did not match the delivery")
