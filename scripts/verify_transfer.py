"""Replay a one-shot transfer delivery over HTTP, independently of its source and tests."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess

from delivery_stack import ROOT, deployment, read_delivery, together
from live_compose import MAX_CALLS
from live_delivery import TRANSFER, check_single_delivery
from transfer_bundle import write_bundle

RECEIPTS, MOVES = "/api/receipts", "/api/transfers"
PENDING, RECEIVED, CANCELLED = "pending", "received", "cancelled"
TERMINALS = {"receive": RECEIVED, "cancel": CANCELLED}
MOVE_FIELDS = ("ref", "source", "target", "sku", "qty", "status")


def check_origin(evidence):
    """Refuse to count a manual restart, seeded backend or fixture as a fresh delivery."""
    origin = evidence.get("fresh_run")
    if (origin != {"initial_files": 0, "initial_runs": 0, "starts": 1}
            or any(type(v) is not int for v in origin.values())
            or "previous_failure" in evidence or "starting_archive_sha256" in evidence
            or evidence.get("launch") != "chromium" or evidence.get("compose") is not True
            or evidence.get("workbench_verified") is not True):
        raise SystemExit("Expected one Chromium launch from an empty Compose workspace")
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
    check_single_delivery(delivery, TRANSFER)


def matches(row, expected):
    # JSON booleans and floats must not compare equal to integer quantities.
    return isinstance(row, dict) and all(
        type(row.get(k)) is type(v) and row[k] == v for k, v in expected.items())


class TransferChecks:
    def __init__(self, client):
        self.client = client
        self.passed = []

    def check(self, name, condition):
        if not condition:
            raise AssertionError("Transfer check failed: " + name)
        self.passed.append(name)

    def post(self, path, data, status, expected=None):
        response = self.client.post(path, json=data)
        if response.status_code != status:
            raise AssertionError(f"POST {path}: expected {status}, got {response.status_code}")
        if expected is not None and not matches(response.json(), expected):
            raise AssertionError(f"POST {path} returned an incorrect record")

    def state(self):
        """Check both ledgers together, including all unrelated warehouses and SKUs."""
        rows = self.client.get("/api/stock").raise_for_status().json()
        moves = self.client.get(MOVES).raise_for_status().json()
        if not isinstance(rows, list) or not isinstance(moves, list):
            raise AssertionError("Expected two arrays")
        reserved = Counter()
        orders = {}
        for row in moves:
            order = {field: row[field] for field in MOVE_FIELDS}
            ref = order["ref"]
            if (ref in orders or type(order["qty"]) is not int or order["qty"] <= 0
                    or order["status"] not in (PENDING, RECEIVED, CANCELLED)):
                raise AssertionError(f"Invalid transfer {ref}")
            orders[ref] = order
            if order["status"] == PENDING:
                reserved[(order["source"], order["sku"])] += order["qty"]
        stock = {}
        for row in rows:
            key = row["warehouse"], row["sku"]
            qty, held, free = row["on_hand"], row["reserved"], row["available"]
            if (key in stock or any(type(v) is not int or v < 0 for v in (qty, held, free))
                    or free + held != qty or held != reserved.pop(key, 0)):
                raise AssertionError(f"Stock inconsistent with pending orders at {key}")
            stock[key] = (qty, held)
        if reserved:
            raise AssertionError("Missing stock for pending transfers")
        return stock, list(orders.values())

    def functional(self, recreate):
        receipt = dict(ref="R1", warehouse="A", sku="X", qty=10)
        first = dict(ref="R1", source="A", target="B", sku="X", qty=6)
        second = dict(first, ref="A2", qty=5)
        pending = dict(first, status=PENDING)
        a, b, y = ("A", "X"), ("B", "X"), ("A", "Y")
        self.check("initial empty database", self.state() == ({}, []))
        for path, spec in ((RECEIPTS, receipt), (MOVES, first)):
            for field in spec:
                invalid = (0, 1001, -1, 1.0, True, "1") if field == "qty" else ("", "a", "A!", "X" * 17, 1)
                for value in invalid:
                    self.post(path, {**spec, field: value}, 422)
                self.check(f"reject invalid {field} on {path} without writes", self.state() == ({}, []))
        self.post(MOVES, dict(first, target="A"), 422)
        self.post(MOVES, first, 409, {"detail": "可用库存不足"})
        for action in TERMINALS:
            self.post(f"{MOVES}/MISSING/{action}", None, 404)
        self.check("unknown order, same warehouse and absent stock", self.state() == ({}, []))

        self.post(RECEIPTS, receipt, 201, receipt)
        self.post(RECEIPTS, receipt, 200, receipt)
        for changed in ({"warehouse": "C"}, {"sku": "Y"}, {"qty": 8}):
            self.post(RECEIPTS, {**receipt, **changed}, 409)
        self.check("receipt replay and collisions", self.state() == ({a: (10, 0)}, []))
        self.post(MOVES, first, 201, pending)
        self.post(MOVES, first, 200, pending)
        for changed in ({"source": "C"}, {"target": "C"}, {"sku": "Y"}, {"qty": 1}):
            self.post(MOVES, {**first, **changed}, 409)
        self.post(MOVES, second, 409, {"detail": "可用库存不足"})
        self.check("separate reference namespaces, reserve only once and refuse excess",
                   self.state() == ({a: (10, 6)}, [pending]))
        other = dict(receipt, sku="Y", qty=1000, ref="9" * 16)
        self.post(RECEIPTS, other, 201, other)
        recreate()
        self.check("pending reservation survives container recreation",
                   self.state() == ({a: (10, 6), y: (1000, 0)}, [pending]))
        self.post(RECEIPTS, receipt, 200, receipt)
        self.post(MOVES, first, 200, pending)
        received = dict(first, status=RECEIVED)
        for _ in range(2):
            self.post(MOVES + "/R1/receive", None, 200, received)
        self.post(MOVES + "/R1/cancel", None, 409)
        self.post(MOVES, first, 200, received)
        balances = {a: (4, 0), b: (6, 0), y: (1000, 0)}
        self.check("receive once, reject reversal and isolate SKUs", self.state() == (balances, [received]))

        # Reuse the reference rejected for insufficient stock. Reserve from B back to A.
        second = dict(second, source="B", target="A")
        self.post(MOVES, second, 201, dict(second, status=PENDING))
        third = dict(first, ref="Z3", sku="Y", qty=1000)
        self.post(MOVES, third, 201, dict(third, status=PENDING))
        cancelled = dict(second, status=CANCELLED)
        for _ in range(2):
            self.post(MOVES + "/A2/cancel", None, 200, cancelled)
        self.post(MOVES + "/A2/receive", None, 409)
        self.post(MOVES, second, 200, cancelled)
        self.check("cancel once, reverse creation order unaffected by changes",
                   self.state() == ({**balances, y: (1000, 1000)}, [dict(third, status=PENDING), cancelled, received]))
        self.post(MOVES + "/Z3/receive", None, 200, dict(third, status=RECEIVED))
        self.check("zero rows retained and target SKU created",
                   self.state() == ({**balances, y: (0, 0), ("B", "Y"): (1000, 0)},
                                    [dict(third, status=RECEIVED), cancelled, received]))
        outbound = dict(first, ref="HOLD", qty=2)
        inbound = dict(second, ref="BACK", qty=3)
        self.post(MOVES, outbound, 201, dict(outbound, status=PENDING))
        self.post(MOVES, inbound, 201, dict(inbound, status=PENDING))
        self.post(MOVES + "/BACK/receive", None, 200, dict(inbound, status=RECEIVED))
        self.post(RECEIPTS, receipt, 200, receipt)
        final = {a: (7, 2), b: (3, 0), y: (0, 0), ("B", "Y"): (1000, 0)}
        orders = [dict(inbound, status=RECEIVED), dict(outbound, status=PENDING),
                  dict(third, status=RECEIVED), cancelled, received]
        self.check("inbound preserves existing reservations", self.state() == (final, orders))
        top_up = dict(receipt, ref="TOPUP", qty=3)
        self.post(RECEIPTS, top_up, 201, top_up)
        self.post(RECEIPTS, top_up, 200, top_up)
        self.check("new receipts increment existing stock exactly once",
                   self.state() == ({**final, a: (10, 2)}, orders))

    def contention(self, batches=5):
        for n in range(batches):
            prefix = f"C{n}"
            before, old = self.state()
            source, target = (prefix, "X"), (prefix + "B", "X")
            data = dict(ref=prefix, warehouse=prefix, sku="X", qty=6)
            order = dict(ref=prefix, sku="X", source=prefix, target=target[0], qty=1)
            pending = dict(order, status=PENDING)
            for path, body, expected in ((RECEIPTS, data, data), (MOVES, order, pending)):
                replies = together(8, lambda _: self.client.post(path, json=body))
                self.check(f"{prefix} duplicate requests {path}",
                           sorted(r.status_code for r in replies) == [200] * 7 + [201]
                           and all(matches(r.json(), expected) for r in replies))
            self.check(prefix + " duplicate effects applied once",
                       self.state() == ({**before, source: (6, 1)}, [pending, *old]))

            contenders = [dict(order, ref=f"{prefix}R{i}") for i in range(8)]
            replies = together(8, lambda i: self.client.post(MOVES, json=contenders[i]))
            accepted = {spec["ref"]: dict(spec, status=PENDING) for spec, r in zip(contenders, replies)
                        if r.status_code == 201}
            stock, rows = self.state()
            self.check(prefix + " five available, exactly five unique winners",
                       sorted(r.status_code for r in replies) == [201] * 5 + [409] * 3
                       and all(matches(r.json(), accepted[spec["ref"]] if r.status_code == 201 else
                                       {"detail": "可用库存不足"}) for spec, r in zip(contenders, replies))
                       and {r["ref"]: r for r in rows[:5]} == accepted and rows[5:] == [pending, *old]
                       and stock == {**before, source: (6, 6)})

            actions = ["receive", "cancel"] * 4
            replies = together(8, lambda i: self.client.post(f"{MOVES}/{prefix}/{actions[i]}"))
            final, ledger = self.state()
            if len(ledger) != len(rows) or ledger[5]["ref"] != prefix:
                raise AssertionError(f"{prefix} missing or reordered transfer after terminal action")
            outcome = ledger[5]["status"]
            expected = {**before, source: (6, 5)}
            if outcome == RECEIVED:
                expected.update({source: (5, 5), target: (1, 0)})
            rows[5] = dict(order, status=outcome)
            self.check(prefix + " receive vs cancel, one terminal state and no double debit",
                       outcome in TERMINALS.values() and ledger == rows and final == expected
                       and all(r.status_code == 200 and matches(r.json(), rows[5]) if TERMINALS[action] == outcome
                               else r.status_code == 409 for action, r in zip(actions, replies)))
        return {"batches": batches, "requests": batches * 32, "accepted_competing": batches * 5,
                "rejected_competing": batches * 3}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "transfer")
    check_origin(evidence)
    with deployment(root, "transfer", data) as (client, recreate):
        checks = TransferChecks(client)
        checks.functional(recreate)
        print("Transfer business checks passed", flush=True)
        subprocess.run(["node", "frontend/scripts/check-transfer.mjs", str(root), str(client.base_url)],
                       cwd=ROOT, check=True, timeout=120)
        races = checks.contention()
        snapshot = checks.state()
        recreate()
        checks.check("all balances and orders survive a second restart", checks.state() == snapshot)
        print("Transfer races passed:", races, flush=True)
    digest = write_bundle(root, data)
    evidence.update(independent_tests=len(checks.passed), transfer_checks=checks.passed,
                    browser_verified=True, concurrent_transfers=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks.passed)} checks. Portable Compose ZIP: {root / 'transfer-compose.zip'}")


if __name__ == "__main__":
    main()
