"""Exercise a delivered inventory ZIP using a separate two-service Compose project."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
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

import httpx

from live_compose import ROOT, export_sources


@contextmanager
def deployment(root):
    # Re-extract the delivered snapshot into a fresh directory on every replay.
    with TemporaryDirectory(prefix="inventory-", dir=root) as directory:
        work = Path(directory)
        export_sources(root, work)
        index = (work / "src/frontend/index.html").read_bytes()
        if not index or not (work / "src/backend/app.py").is_file():
            raise ValueError("The delivered frontend or backend is missing")
        (work / "state").mkdir()
        # Colima may share dist/live but not the repository's docker directory.
        (work / "nginx.conf").write_bytes((ROOT / "docker/inventory.nginx.conf").read_bytes())
        empty = work / "empty.env"
        empty.touch()
        env = dict(os.environ, INVENTORY_ROOT=str(work), INVENTORY_USER=f"{os.getuid()}:{os.getgid()}")
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")), "--env-file", str(empty),
                   "-p", "madp-inventory-" + uuid4().hex[:12], "-f", "docker/inventory.compose.yml"]

        def compose(*args):
            return subprocess.run([*command, *args], cwd=ROOT, env=env, check=True, text=True,
                                  stdout=subprocess.PIPE if args[0] in ("port", "ps") else None).stdout

        up = ("up", "-d", "--wait", "--wait-timeout", "60", "--no-build")
        try:
            compose(*up)
            address = compose("port", "web", "8080").strip()
            if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", address):
                raise RuntimeError("Expected loopback-only inventory website")
            with httpx.Client(base_url="http://" + address, trust_env=False, timeout=10) as client:
                wait_ready(client, index)

                def recreate():
                    previous = compose("ps", "-q", "api").strip()
                    compose(*up, "--force-recreate", "--no-deps", "api")
                    current = compose("ps", "-q", "api").strip()
                    if not previous or not current or previous == current:
                        raise RuntimeError("Inventory API was not recreated")
                    wait_ready(client, index)

                yield client, recreate
        finally:
            compose("down", "--volumes")


def wait_ready(client, index):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if client.get("/").content == index and client.get("/api/items").is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise RuntimeError("The published inventory page or API did not match the delivery")


def withdraw_together(client, path, delta, count):
    barrier = Barrier(count, timeout=10)

    def withdraw():
        barrier.wait()
        return client.post(path, json={"delta": delta}).status_code

    with ThreadPoolExecutor(max_workers=count) as pool:
        pending = [pool.submit(withdraw) for _ in range(count)]
        return Counter(f.result() for f in pending)


def check_contention(client):
    """Check every balance in the ledger, even when the final stock looks correct."""
    totals = Counter()
    skus = [f"REEL-{i}" for i in range(10)]
    for sku in skus:
        path = f"/api/items/{sku}/moves"
        client.post("/api/items", json={"sku": sku, "name": "卷线", "minimum": 3}).raise_for_status()
        client.post(path, json={"delta": 5}).raise_for_status()
        counts = withdraw_together(client, path, -1, 16)
        if counts != {200: 5, 409: 11}:
            raise AssertionError(f"Unexpected concurrent withdrawals for {sku}: {counts}")
        totals.update(counts)
        rows = client.get(path).raise_for_status().json()
        if [(r["delta"], r["balance"]) for r in rows] != [(-1, n) for n in range(5)] + [(5, 5)]:
            raise AssertionError(f"Incorrect ledger after concurrent withdrawals for {sku}")
    remaining = {r["sku"]: r["stock"] for r in client.get("/api/items").raise_for_status().json()}
    if any(remaining.get(sku) != 0 for sku in skus):
        raise AssertionError("Incorrect final stock after concurrent withdrawals")
    return {"batches": len(skus), "accepted": totals[200], "rejected": totals[409]}


def check_inventory(client, recreate):
    """Black-box assertions against the actual HTTP API, independent of generated tests."""
    checks = []

    def check(name, condition):
        if not condition:
            raise AssertionError("Inventory check failed: " + name)
        checks.append(name)

    def post(path, body, status):
        response = client.post("/api/items" + path, json=body)
        if response.status_code != status:
            raise AssertionError(f"POST /api/items{path}: expected {status}, got {response.status_code}")
        return response.json() if response.is_success else None

    def items(query=""):
        rows = client.get("/api/items" + query).raise_for_status().json()
        if not isinstance(rows, list) or len({r["sku"] for r in rows}) != len(rows):
            raise AssertionError("Expected a list of unique inventory items")
        if any(type(r[key]) is not int for r in rows for key in ("stock", "minimum")):
            raise AssertionError("Expected integer stock and minimum")
        return {r["sku"]: r for r in rows}

    def history(sku):
        rows = client.get(f"/api/items/{sku}/moves").raise_for_status().json()
        if not isinstance(rows, list):
            raise AssertionError("Expected a list of stock movements")
        if any(type(r[key]) is not int for r in rows for key in ("delta", "balance")):
            raise AssertionError("Expected integer movement and balance")
        return [(r["delta"], r["balance"]) for r in rows]

    first = {"sku": "INK-01", "name": "蓝色墨水", "minimum": 3}
    second = {"sku": "PAPER", "name": "方格纸", "minimum": 0}
    created = post("", {**first, "name": "  蓝色墨水  "}, 201)
    check("new item and trimmed name", all(created[k] == v for k, v in {**first, "stock": 0}.items()))
    post("", {**first, "name": "重复商品"}, 409)
    check("duplicate does not overwrite", items()["INK-01"]["name"] == first["name"])
    for field, value in (("sku", "bad sku"), ("sku", "A" * 33), ("name", "  "), ("minimum", -1),
                         ("minimum", 1000001), ("minimum", False), ("minimum", "1"), ("minimum", 2.0)):
        post("", {**second, field: value}, 422)
        check(f"invalid {field}={value!r}", set(items()) == {"INK-01"})
    post("", second, 201)
    check("unknown history", client.get("/api/items/MISSING/moves").status_code == 404)
    post("/MISSING/moves", {"delta": 1}, 404)
    check("unknown movement does not create an item", "MISSING" not in items())
    path = "/INK-01/moves"
    for delta in (0, True, "1", 1.0, 1000001, -1000001):
        post(path, {"delta": delta}, 422)
        check(f"invalid delta={delta!r}", not history("INK-01"))
    check("receive stock", post(path, {"delta": 8}, 200)["stock"] == 8)
    check("filter above threshold", set(items("?low=true")) == {"PAPER"})
    check("issue stock", post(path, {"delta": -5}, 200)["stock"] == 3)
    check("inclusive threshold", set(items("?low=true")) == {"INK-01", "PAPER"})
    post(path, {"delta": -4}, 409)
    check("rollback rejected withdrawal", items()["INK-01"]["stock"] == 3)
    check("newest first and no phantom movement", history("INK-01") == [(-5, 3), (8, 8)])
    check("SKU isolation", not history("PAPER") and items()["PAPER"]["stock"] == 0)

    # Race two independent requests for the last three units through the real gateway.
    check("concurrent withdrawals", withdraw_together(client, "/api/items" + path, -3, 2) == {200: 1, 409: 1})
    check("no overselling", items()["INK-01"]["stock"] == 0)
    check("one atomic ledger entry", history("INK-01") == [(-3, 0), (-5, 3), (8, 8)])
    check("second SKU", post("/PAPER/moves", {"delta": 12}, 200)["stock"] == 12)
    before = items()
    recreate()
    check("balances after container recreation", items() == before and before["PAPER"]["stock"] == 12)
    check("ledger after container recreation", history("INK-01") == [(-3, 0), (-5, 3), (8, 8)]
          and history("PAPER") == [(12, 12)])
    check("writable after restart", post("/PAPER/moves", {"delta": -2}, 200)["stock"] == 10)
    post("", {"sku": "MASK", "name": "口罩", "minimum": 0}, 201)
    path = "/MASK/moves"
    balances = [post(path, {"delta": n}, 200)["stock"] for n in (10, -3, 2)]
    check("running balances in operation order", balances == [10, 7, 9])
    post(path, {"delta": -10}, 409)
    check("historical balances stay paired with their own movements",
          items()["MASK"]["stock"] == 9 and history("MASK") == [(2, 9), (-3, 7), (10, 10)])
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    receipt = root / "evidence.json"
    evidence = json.loads(receipt.read_text(encoding="utf-8"))
    if evidence.get("scenario") != "inventory":
        raise SystemExit("Expected an inventory delivery directory")
    digest = sha256((root / "delivery.zip").read_bytes()).hexdigest()
    if evidence.get("delivery_sha256") != digest:
        raise SystemExit("ZIP checksum differs from the verified delivery")
    with deployment(root) as (client, recreate):
        checks = check_inventory(client, recreate)
        print("Passed", len(checks), "independent inventory checks", flush=True)
        subprocess.run(["node", "frontend/scripts/check-inventory.mjs", str(root), str(client.base_url)],
                       cwd=ROOT, check=True, timeout=90)
        contention = check_contention(client)
        print("Verified concurrent withdrawals:", contention, flush=True)
    evidence.update(delivery_sha256=digest, independent_tests=len(checks), inventory_checks=checks,
                    browser_verified=True, concurrent_withdrawals=contention)
    receipt.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
