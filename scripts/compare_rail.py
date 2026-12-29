"""Run one reproducible transaction sequence against two isolated, empty rail desks."""
import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from delivery_example import source_zip
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery
from ledger_checks import require
from live_delivery import RAIL
from rail_ledger import SEATS
from verify_rail import (
    ACTIONS, BUSY, CLOSED, ORDERS, OUT_OF_TURN, STALE, TRAINS, RailChecks, action, finish, hold, leg,
)

SEED = 20261229
RATES = {f"G{i}": rate for i, rate in enumerate((1, 11, 115, 370, 999, 2734, 999999, 1000000))}


@contextmanager
def checking(name, step, operation):
    try:
        yield
    except Exception as error:
        raise RuntimeError(f"{name} failed at write {step}, seed {SEED}, {operation}") from error


class Comparison:
    def __init__(self, delivery, example):
        self.rng = Random(SEED)
        self.targets = {"delivery": RailChecks(delivery), "example": RailChecks(example)}
        # Predict from requests, never from either server's responses.
        self.ledger = self.targets["delivery"]
        self.history = []
        self.statuses, self.effects, self.errors = Counter(), Counter(), Counter()
        self.writes = self.queries = 0

    def check_desks(self):
        for name, target in self.targets.items():
            with checking(name, self.writes, "GET /api/desk"):
                require(target.desk() == self.ledger.expected, "Unexpected ledger")

    def write(self, path, body=None, *, reject=False, detail=None, replay=None):
        self.writes += 1
        if reject or detail:
            code, result = 409, {"detail": detail} if detail else None
            if detail:
                self.errors[detail] += 1
        elif replay is not None:
            code, result = 200, replay
            self.effects["replay"] += 1
        else:
            code = 200 if body is None else 201
            result = self.ledger.remember(path, body)
            # Orders are live objects updated by remember(). Receipts stay immutable.
            self.history.append((path, body, result))
            self.effects[body["kind"] if path == ACTIONS else path.split("/")[-1]] += 1
        for name, target in self.targets.items():
            with checking(name, self.writes, f"POST {path} {body}"):
                target.post(path, body, code, result)
        self.statuses[code] += 1
        self.check_desks()

    def occupied(self, train, start, end):
        return {t["seat"] for order in self.ledger.expected["orders"] for t in order["tickets"]
                if t["train"] == train and t["state"] in ("locked", "valid", "used")
                and t["start"] < end and start < t["end"]}

    def pick(self, start, end, prefer_free):
        code = self.rng.choice(tuple(RATES))
        blocked = self.occupied(code, start, end)
        free = [s for s in SEATS if s not in blocked] if self.rng.random() < prefer_free else []
        seat = self.rng.choice(free or SEATS)
        return code, seat, seat in blocked

    def reserve(self, i):
        stations = sorted(self.rng.sample(range(1, 6), self.rng.choice((2, 2, 3, 4))))
        legs, conflict = [], False
        for start, end in zip(stations, stations[1:]):
            train, seat, blocked = self.pick(start, end, .75)
            conflict |= blocked
            legs.append(leg(train, seat, start, end))
        self.write(ORDERS, hold(f"SALE{i}", *legs), detail=BUSY if conflict else None)

    def operate(self, i, order, pos, ticket):
        kind = self.rng.choice(("change", "change", "change", "refund", "refund", "board", "board"))
        train = seat = ""
        detail = None
        if kind == "change":
            train, seat, blocked = self.pick(ticket["start"], ticket["end"], .65)
            if (train, seat) == (ticket["train"], ticket["seat"]):
                detail = CLOSED
            elif blocked:
                detail = BUSY
        elif kind == "board" and any(t["state"] == "valid" for t in order["tickets"][:pos - 1]):
            detail = OUT_OF_TURN
        version = order["version"]
        if self.rng.random() < .12:
            version -= 1
            detail = STALE
        self.write(ACTIONS, action(f"OP{i}", order["ref"], version, kind, pos, train, seat), detail=detail)

    def next_write(self, i):
        orders = self.ledger.expected["orders"]
        held = [o for o in orders if o["status"] == "held"]
        valid = [(o, j, t) for o in orders for j, t in enumerate(o["tickets"], 1) if t["state"] == "valid"]
        p = self.rng.random()
        if p < .13:
            path, body, result = self.rng.choice(self.history)
            self.write(path, body, replay=result)
        elif p < .16:
            self.write(TRAINS, {"code": "G0", "rate": 999}, reject=True)
        elif orders and p < .23:
            order = self.rng.choice(orders)
            verb = self.rng.choice(("pay", "cancel"))
            resolved = "paid" if verb == "pay" else "cancelled"
            self.write(finish(order["ref"], verb), reject=order["status"] not in ("held", resolved),
                       replay=order if order["status"] == resolved else None)
        elif held and (p < .48 or len(held) > 4):
            self.write(finish(self.rng.choice(held)["ref"], self.rng.choice(("pay", "pay", "pay", "cancel"))))
        elif valid and p < .80:
            self.operate(i, *self.rng.choice(valid))
        else:
            self.reserve(i)

    def run(self, recreations):
        self.check_desks()
        for code, rate in RATES.items():
            self.write(TRAINS, {"code": code, "rate": rate})
        for i in range(480):
            if i in recreations:
                recreations[i]()
                self.check_desks()
                print(f"Compared {self.writes} writes and {self.queries} queries, API replaced")
            self.next_write(i)
            start, end = sorted(self.rng.sample(range(1, 6), 2))
            code = self.rng.choice(tuple(RATES))
            blocked = self.occupied(code, start, end)
            for name, target in self.targets.items():
                with checking(name, self.writes, f"seats {code} [{start}, {end})"):
                    target.seats(code, start, end, blocked)
            self.queries += 1
        require(all(self.effects[k] for k in ("trains", "orders", "pay", "cancel", "change", "refund", "board", "replay"))
                and self.statuses[409], "Missing transaction coverage")
        return dict(seed=SEED, statuses=self.statuses, mutations=self.writes, actions=self.effects,
                    errors=self.errors, availability=self.queries, recreations=len(recreations))


def compare(root):
    receipt, data = read_delivery(root, "rail")
    check_browser_origin(receipt, RAIL)
    if receipt.get("browser_verified") is not True:
        raise SystemExit("Run verify-rail first")
    example = source_zip(ROOT / "examples/rail")
    with ExitStack() as stack:
        live, restart_live = stack.enter_context(deployment(root, "rail", data))
        demo, restart_demo = stack.enter_context(deployment(root, "rail", example))
        result = Comparison(live, demo).run({120: restart_demo, 240: restart_live, 360: restart_demo})
    result.update(delivery=sha256(data).hexdigest(), example=sha256(example).hexdigest())
    # Publish separately from the original model evidence, only after both stacks are gone.
    with TemporaryDirectory(dir=root) as temp:
        report = Path(temp) / "rail-comparison.json"
        report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        report.replace(root / report.name)
    print("Independent rail comparison passed:", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    compare(parser.parse_args().root.resolve(strict=True))
