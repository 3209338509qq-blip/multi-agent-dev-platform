"""Replay the same seeded requests in two isolated freight applications and compare each to the independent ledger."""
import argparse
from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from delivery_example import source_zip
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery
from dispatch_ledger import capacities, space, validate_desk
from ledger_checks import require
from live_delivery import DISPATCH
from verify_dispatch import (
    ACTIONS, BUSY, LOSS, ORDERS, SEQUENCE, STALE, TRUCKS, DispatchChecks,
    action, desk, expect, hold, leg, settle, truck,
)

SEED = 20261231
FLEET = [truck(f"V{i}", 18 + i % 5, i + 1, rate)
         for i, rate in enumerate([1, 5, 27, 120, 1000, 2897, 5555, 13452, 99999, 100000])]


class Comparison:
    def __init__(self, delivery, example):
        self.rng = Random(SEED)
        self.targets = {"delivery": DispatchChecks(delivery), "example": DispatchChecks(example)}
        self.model = DispatchChecks(None)
        self.history = []
        self.statuses, self.effects, self.errors = Counter(), Counter(), Counter()
        self.writes = self.queries = 0

    def checkpoint(self):
        expected = validate_desk(self.model.expected)
        for name, target in self.targets.items():
            require(desk(target.client) == expected, f"{name} lost state after write {self.writes}")

    def write(self, path, body=None, *, error=None, replay=None, duplicate=False):
        self.writes += 1
        if error or duplicate:
            code = 409
            expected = dict(detail=error) if error else None
            self.errors[error or "同号冲突"] += 1
        elif replay is not None:
            code, expected = 200, replay
            self.effects["replay"] += 1
        else:
            code = 200 if body is None else 201
            expected = self.model.predict(path, body)
            self.effects[body["kind"] if path == ACTIONS else path.split("/")[-1]] += 1
            # The same order request must return its latest state. An action
            # returns its original signed difference, even after later changes.
            self.history.append((path, body, expected))
        self.statuses[code] += 1
        for name, target in self.targets.items():
            try:
                target.post(path, body, code, expected)
                expect(target.client.get("/api/desk"), 200, self.model.expected)
            except Exception as exc:
                raise RuntimeError(f"{name} at write {self.writes}, seed {SEED}: {path} {body}") from exc

    def reserve(self, i, lanes):
        dry, cold = self.rng.randrange(4), self.rng.randrange(3)
        if not dry + cold:
            dry = 1
        stations = sorted(self.rng.sample(range(1, 6), self.rng.choice([2, 3, 4, 5])))
        route, blocked = [], False
        for start, end in zip(stations, stations[1:]):
            good = [code for code in lanes if fits(lanes, code, start, end, dry, cold)]
            code = self.rng.choice(good if good and self.rng.random() < .8 else list(lanes))
            blocked |= code not in good
            route.append(leg(code, start, end))
        self.write(ORDERS, hold(f"O{i}", dry, cold, *route), error=BUSY if blocked else None)

    def operate(self, i, sale, lanes):
        segments = sale["segments"]
        pos = next(j for j, s in enumerate(segments) if s["state"] != "received")
        current = segments[pos]
        version = sale["version"]
        choice = self.rng.random()
        target, dry, cold, error = "", 0, 0, None
        ready = [j for j, s in enumerate(segments) if s["state"] == "ready"]
        if choice < .09:
            kind, version, error = "send", version - 1, STALE
        elif choice < .17:
            kind = "receive" if current["state"] == "ready" else "send"
            error = SEQUENCE
        elif ready and choice < .47:
            kind, pos = "move", self.rng.choice(ready)
            current = segments[pos]
            target = self.rng.choice([code for code in lanes if code != current["truck"]])
            if not fits(lanes, target, current["start"], current["end"], current["dry"], current["cold"]):
                error = BUSY
        elif current["state"] == "moving":
            kind = "receive"
            if choice > .92:
                dry, error = current["dry"] + 1, LOSS
            else:
                dry = self.rng.randint(0, current["dry"])
                cold = self.rng.randint(0, current["cold"])
        else:
            kind = "send"
        self.write(ACTIONS, action(f"R{i}", sale["ref"], version, kind, pos + 1, target, dry, cold), error=error)

    def next_write(self, i):
        orders = self.model.expected["orders"]
        held = [o for o in orders if o["status"] == "held"]
        paid = [o for o in orders if o["status"] == "paid"]
        choice = self.rng.random()
        if choice < .11:
            path, body, expected = self.rng.choice(self.history)
            self.write(path, body, replay=expected)
        elif choice < .14:
            self.write(TRUCKS, dict(self.rng.choice(FLEET), capacity=30), duplicate=True)
        elif held and (choice < .35 or len(held) > 5):
            self.write(settle(self.rng.choice(held)["ref"], self.rng.choice(["pay", "pay", "pay", "cancel"])))
        elif paid and (choice < .80 or len(paid) > 8):
            self.operate(i, self.rng.choice(paid), capacities(self.model.expected))
        else:
            self.reserve(i, capacities(self.model.expected))

    def run(self, recreations):
        self.checkpoint()
        for vehicle in FLEET:
            self.write(TRUCKS, vehicle)
        for i in range(600):
            if i in recreations:
                recreations[i]()
                self.checkpoint()
                print(f"Compared {self.writes} writes and {self.queries} queries, replaced one API", flush=True)
            self.next_write(i)
            start, end = sorted(self.rng.sample(range(1, 6), 2))
            code = self.rng.choice(FLEET)["code"]
            expected = space(capacities(self.model.expected), code, start, end)
            for name, target in self.targets.items():
                try:
                    expect(target.client.get(f"{TRUCKS}/{code}/space?start={start}&end={end}"), 200, expected)
                except Exception as exc:
                    raise RuntimeError(f"{name} query after write {self.writes}, seed {SEED}") from exc
            self.queries += 1
        self.checkpoint()
        states = Counter(o["status"] for o in self.model.expected["orders"])
        require(all(self.effects[k] for k in ("trucks", "orders", "pay", "cancel", "move", "send", "receive", "replay"))
                and all(self.errors[k] for k in (BUSY, STALE, SEQUENCE, LOSS, "同号冲突"))
                and all(states[k] for k in ("lost", "delivered", "cancelled")), "Missing comparison coverage")
        return dict(seed=SEED, requests=self.writes, availability=self.queries, statuses=self.statuses,
                    effects=self.effects, rejected=self.errors, final_states=states, recreations=len(recreations))


def fits(lanes, code, start, end, dry, cold):
    capacity = space(lanes, code, start, end)
    return capacity["free"] >= dry + cold and capacity["cold_free"] >= cold


def compare(root):
    receipt, data = read_delivery(root, "dispatch")
    check_browser_origin(receipt, DISPATCH)
    if receipt.get("browser_verified") is not True:
        raise SystemExit("Run verify-dispatch first")
    example = source_zip(ROOT / "examples/dispatch")
    with ExitStack() as stack:
        delivery, restart_live = stack.enter_context(deployment(root, "dispatch", data))
        demo, restart_demo = stack.enter_context(deployment(root, "dispatch", example))
        summary = Comparison(delivery, demo).run({120: restart_live, 240: restart_demo, 360: restart_live, 480: restart_demo})
    summary.update(delivery=sha256(data).hexdigest(), example=sha256(example).hexdigest())
    with TemporaryDirectory(dir=root) as temp:
        result = Path(temp) / "dispatch-comparison.json"
        result.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result.replace(root / result.name)
    print("Independent dispatch comparison passed:", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    compare(parser.parse_args().root.resolve(strict=True))
