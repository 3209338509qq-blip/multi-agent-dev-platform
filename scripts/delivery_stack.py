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

from live_compose import ROOT, export_entries

HEALTH = {"inventory": "/api/items", "booking": "/api/sessions", "transfer": "/api/stock"}


def together(count, request):
    """Release all clients at once and return responses in submission order."""
    barrier = Barrier(count, timeout=10)

    def start(index):
        barrier.wait()
        return request(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(start, range(count)))


def read_delivery(root, scenario):
    from app.services.artifacts import MAX_TOTAL_BYTES

    receipt = root / "evidence.json"
    if receipt.is_symlink() or not receipt.is_file():
        raise SystemExit("Expected a regular evidence.json")
    evidence = json.loads(receipt.read_text(encoding="utf-8"))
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
        (work / "state").mkdir()
        # Colima may share dist/live but not the repository's docker directory.
        (work / "nginx.conf").write_bytes((ROOT / "docker/delivery.nginx.conf").read_bytes())
        empty = work / "empty.env"
        empty.touch()
        env = dict(os.environ, DELIVERY_ROOT=str(work), HEALTH_PATH=health,
                   DELIVERY_USER=f"{os.getuid()}:{os.getgid()}")
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")), "--env-file", str(empty),
                   "-p", f"madp-{scenario}-" + uuid4().hex[:12], "-f", "docker/delivery.compose.yml"]

        def compose(*args):
            return subprocess.run([*command, *args], cwd=ROOT, env=env, check=True, text=True, timeout=120,
                                  stdout=subprocess.PIPE if args[0] in ("port", "ps") else None).stdout

        up = ("up", "-d", "--wait", "--wait-timeout", "60", "--no-build")
        try:
            compose(*up)
            address = compose("port", "web", "8080").strip()
            if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
                raise RuntimeError("Expected loopback-only website")
            with httpx.Client(base_url="http://" + address, trust_env=False, timeout=10) as client:
                wait_ready(client, index, health)

                def recreate():
                    previous = compose("ps", "-q", "api").strip()
                    compose(*up, "--force-recreate", "--no-deps", "api")
                    current = compose("ps", "-q", "api").strip()
                    if not previous or not current or previous == current:
                        raise RuntimeError("Delivered API was not recreated")
                    wait_ready(client, index, health)

                yield client, recreate
        finally:
            compose("down", "--volumes")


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
