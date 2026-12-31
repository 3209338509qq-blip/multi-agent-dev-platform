"""Verify a fresh intercity delivery over its public gateway, without importing generated code."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from delivery_bundle import write_bundle
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery, together
from ledger_checks import matches, require
from live_delivery import RAIL
from rail_ledger import FIELDS, SEATS, validate_desk

TRAINS, ORDERS, ACTIONS = "/api/trains", "/api/orders", "/api/actions"
BUSY = "区间已占用"
CLOSED = "行程不可操作"
STALE = "版本已变化"
OUT_OF_TURN = "请按顺序验票"


def leg(train, seat, start, end):
    return dict(train=train, seat=seat, start=start, end=end)


def hold(ref, *legs):
    return dict(ref=ref, legs=list(legs))


def action(ref, order, version, kind, pos, train="", seat=""):
    return dict(ref=ref, order=order, version=version, kind=kind, leg=pos, train=train, seat=seat)


def finish(ref, verb):
    return f"{ORDERS}/{ref}/{verb}"


def expect(response, status, expected=None):
    path = response.request.url.path
    require(response.status_code == status, f"{path} expected {status}, got {response.status_code}")
    if expected is not None:
        require(matches(response.json(), expected), f"{path} expected {expected!r}")


class RailChecks:
    def __init__(self, client):
        self.client = client
        self.expected = dict(trains=[], orders=[], actions=[])
        self.passed = []

    def desk(self):
        response = self.client.get("/api/desk")
        expect(response, 200)
        return validate_desk(response.json())

    def check(self, name):
        require(self.desk() == self.expected, "Unexpected desk after " + name)
        self.passed.append(name)

    def seats(self, code, start, end, blocked=(), status=200):
        result = self.client.get(f"{TRAINS}/{code}/seats", params=dict(start=start, end=end))
        expected = [s for s in SEATS if s not in blocked] if status == 200 else None
        expect(result, status, expected)

    def check_allocations(self, name):
        """Test the live availability index independently of the order history."""
        occupied = {row["code"]: [] for row in self.expected["trains"]}
        for sale in self.expected["orders"]:
            for ticket in sale["tickets"]:
                if ticket["state"] in ("locked", "valid", "used"):
                    occupied[ticket["train"]].append(ticket)
        for code, tickets in occupied.items():
            for start in range(1, 5):
                for end in range(start + 1, 6):
                    blocked = {t["seat"] for t in tickets if start < t["end"] and t["start"] < end}
                    self.seats(code, start, end, blocked)
        # A read-only projection may still be correct after the actual lock
        # records disappear. Try a fresh write on the paid/used first leg.
        self.reject(ORDERS, hold("AFTERRESTART", leg("G2", "B3", 2, 3)), BUSY)
        self.check(name)

    def post(self, path, body=None, status=201, expected=None):
        response = self.client.post(path, json=body) if body is not None else self.client.post(path)
        expect(response, status, expected)

    def reject(self, path, data, message):
        self.post(path, data, 409, dict(detail=message))

    def remember(self, path, data):
        """Predict each accepted write before comparing all of its public fields."""
        def fare(t):
            rate = next(r["rate"] for r in self.expected["trains"] if r["code"] == t["train"])
            return rate * (t["end"] - t["start"]) * (1 if t["seat"].startswith("B") else 2)

        if path == TRAINS:
            self.expected["trains"].insert(0, data)
            return data
        if path == ORDERS:
            tickets = [dict(t, price=fare(t), state="locked") for t in data["legs"]]
            sale = dict(data, tickets=tickets, status="held", version=0, charged=0, refunded=0, net=0)
            self.expected["orders"].insert(0, sale)
            return sale

        ref = data["order"] if path == ACTIONS else path.split("/")[-2]
        sale = next(o for o in self.expected["orders"] if o["ref"] == ref)
        tickets = sale["tickets"]
        sale["version"] += 1
        if path != ACTIONS:
            paid = path.endswith("/pay")
            sale["status"] = "paid" if paid else "cancelled"
            for t in tickets:
                t["state"] = "valid" if paid else "released"
            if paid:
                sale["charged"] = sale["net"] = sum(t["price"] for t in tickets)
            return sale

        pos = data["leg"] - 1
        ticket = tickets[pos]
        if data["kind"] == "change":
            ticket.update(train=data["train"], seat=data["seat"])
            ticket["price"] = fare(ticket)
        elif data["kind"] == "board":
            ticket["state"] = "used"
        else:
            for t in tickets[pos:]:
                if t["state"] == "valid":
                    t["state"] = "refunded"
        # Derive the difference from what is still usable or has been used.
        net = sum(t["price"] for t in tickets if t["state"] in ("valid", "used"))
        delta = net - sale["net"]
        sale["net"] = net
        sale["charged"] += max(delta, 0)
        sale["refunded"] += max(-delta, 0)
        receipt = dict(data, delta=delta)
        self.expected["actions"].insert(0, receipt)
        return receipt

    def accept(self, path, data=None):
        expected = self.remember(path, data)
        self.post(path, data, 201 if data is not None else 200, expected)
        return expected

    def invalid(self):
        self.check("empty public desk")
        train = dict(code="T1", rate=100)
        trip = leg("T1", "A1", 1, 3)
        change = action("C", "O", 1, "change", 1, "T1", "A1")
        for rate in (True, False, 1.0, "1", 0, -1, 1000001, None):
            self.post(TRAINS, dict(train, rate=rate), 422)
            self.check(f"invalid rate {rate!r}")
        for code in ("", "a", "A B", "X" * 17, "A\n", "Ａ", 1, None):
            self.post(TRAINS, dict(train, code=code), 422)
            self.post(ORDERS, hold(code, trip), 422)
            self.post(ORDERS, hold("O", dict(trip, train=code)), 422)
            for key in ("ref", "train", "order"):
                self.post(ACTIONS, {**change, key: code}, 422)
            self.check(f"invalid identifier {code!r}")
        for seat in ("", "a1", "C1", "A4", "B0", "B01", "A1\n", " A1", 1, None):
            self.post(ORDERS, hold("O", dict(trip, seat=seat)), 422)
            self.post(ACTIONS, dict(change, seat=seat), 422)
            self.check(f"invalid seat {seat!r}")
        for bad in (True, False, "1", 1.0, None, -1):
            for key in ("version", "leg"):
                self.post(ACTIONS, {**change, key: bad}, 422)
            for key in ("start", "end"):
                self.post(ORDERS, hold("O", {**trip, key: bad}), 422)
            self.check(f"strict integers {bad!r}")
        # A permissive parser would still reject end=1 after coercion because
        # start=1. Use an otherwise valid interval to test each field's type.
        for end in ("3", 3.0):
            self.post(ORDERS, hold("O", dict(trip, end=end)), 422)
        self.check("strict end station type even when the coerced interval would be valid")
        for start, end in [(1, 1), (0, 2), (4, 3), (1, 6), (2, 0)]:
            self.post(ORDERS, hold("O", dict(trip, start=start, end=end)), 422)
        for legs in ([], [trip, trip], [trip, dict(trip, start=4, end=5)],
                     [leg("T1", "B2", i, i + 1) for i in range(1, 5)]):
            self.post(ORDERS, hold("O", *legs), 422)
        self.check("empty, reversed, overlapping, disconnected and overlong itineraries")
        for key in trip:
            self.post(ORDERS, hold("O", {k: v for k, v in trip.items() if k != key}), 422)
        for path, obj in [(TRAINS, train), (ORDERS, hold("O", trip)), (ACTIONS, change),
                          (ACTIONS, action("B", "O", 1, "board", 1)),
                          (ACTIONS, action("R", "O", 1, "refund", 1))]:
            for key in obj:
                self.post(path, {k: v for k, v in obj.items() if k != key}, 422)
        for bad in (dict(leg=0), dict(leg=4), dict(kind="swap"), dict(kind="board"),
                    dict(kind="refund", train=""), dict(kind="board", seat=""), dict(train="", seat="")):
            self.post(ACTIONS, dict(change, **bad), 422)
        self.check("required fields, leg bounds and action-specific targets")
        for code in ("a", "X" * 17, "T1%0A"):
            self.seats(code, 1, 5, status=422)
            for verb in ("pay", "cancel"):
                self.post(finish(code, verb), status=422)
        self.seats("T1", 1, 5, status=404)
        self.post(ORDERS, hold("O", trip), 404)
        self.post(ACTIONS, change, 404)
        for verb in ("pay", "cancel"):
            self.post(finish("O", verb), status=404)
        self.check("malformed paths and unknown resources")

    def functional(self, recreate):
        self.invalid()
        train = self.accept(TRAINS, dict(code="G1", rate=500))
        self.accept(TRAINS, dict(code="G2", rate=800))
        self.post(TRAINS, train, 200, train)
        self.post(TRAINS, dict(train, rate=501), 409)
        self.seats("G1", 1, 5)
        self.check("train replay, duplicate code, ordered empty seats")
        for start, end in [("01", 3), (1, "03"), ("+1", 5), (" 1", 2), ("1.0", 2), ("１", 5),
                           (1, "5\n"), (0, 2), (1, 6), (4, 3), (2, 2)]:
            self.seats("G1", start, end, status=422)
            self.check(f"invalid seat query {start!r} to {end!r}")
        original = hold("G1", leg("G1", "B1", 1, 3), leg("G2", "A2", 3, 4), leg("G1", "B1", 4, 5))
        sale = self.accept(ORDERS, original)
        self.post(ORDERS, original, 200, sale)
        self.post(ORDERS, hold("G1", leg("G2", "A3", 1, 2)), 409)
        self.reject(ACTIONS, action("G1", "G1", 0, "board", 1), CLOSED)
        self.check("one atomic reservation, immutable request and held ticket")
        for start in range(1, 5):
            for end in range(start + 1, 6):
                self.seats("G1", start, end, [] if (start, end) == (3, 4) else ["B1"])
                self.seats("G2", start, end, ["A2"] if start <= 3 < end else [])
            self.check(f"every interval from station {start} across trains")
        loose = leg("G2", "B2", 1, 3)
        self.reject(ORDERS, hold("X", loose, leg("G1", "B1", 3, 5)), BUSY)
        self.post(ORDERS, hold("X", loose, leg("MISS", "A2", 3, 4)), 404)
        self.seats("G2", 1, 3)
        self.check("failed second leg leaves no lock, reference or charge")
        extra = hold("X", loose, leg("G1", "B1", 3, 4))
        cancelled = self.accept(ORDERS, extra)
        self.seats("G1", 3, 4, ["B1"])
        self.check("adjacent order on the same seat")
        self.accept(finish("X", "cancel"))
        self.post(finish("X", "cancel"), status=200, expected=cancelled)
        self.post(finish("X", "pay"), status=409)
        self.post(ORDERS, extra, 200, cancelled)
        self.seats("G1", 3, 4)
        self.seats("G2", 1, 3)
        self.check("cancel, replay, reverse action and exact intervals released")

        pay = finish("G1", "pay")
        self.accept(pay)
        self.post(pay, status=200, expected=sale)
        self.post(finish("G1", "cancel"), status=409)
        require(sale["net"] == 3100, "Initial journey price")
        self.check("pay 3100 once")
        self.reject(ACTIONS, action("G1", "G1", 0, "change", 2, "G1", "A1"), STALE)
        self.reject(ACTIONS, action("G1", "G1", 1, "change", 2, "G2", "A2"), CLOSED)
        self.reject(ACTIONS, action("G1", "G1", 1, "board", 3), OUT_OF_TURN)
        self.post(ACTIONS, action("G1", "G1", 1, "change", 2, "MISS", "A1"), 404)
        self.check("wrong version, unchanged target, skipped boarding and unknown train")
        block = hold("BLOCK", leg("G1", "A1", 2, 5))
        self.accept(ORDERS, block)
        edit = action("G1", "G1", 1, "change", 2, "G1", "A1")
        self.reject(ACTIONS, edit, BUSY)
        self.seats("G2", 3, 4, ["A2"])
        self.check("failed change retains original allocation and version")
        self.accept(finish("BLOCK", "cancel"))
        receipt = self.accept(ACTIONS, edit)
        require(receipt["delta"] == -600, "Expected 600 back")
        self.seats("G2", 3, 4)
        self.seats("G1", 3, 4, ["A1"])
        self.check("retry with freed target and refund 600")
        self.accept(ACTIONS, action("UP", "G1", 2, "change", 1, "G2", "B3"))
        self.seats("G1", 1, 3)
        self.seats("G2", 1, 3, ["B3"])
        self.check("change first leg and add 600")
        recreate()
        self.check_allocations("sale, seats and receipts survive first API replacement")
        self.post(ACTIONS, edit, 200, receipt)
        for change in (dict(leg=1), dict(version=3), dict(train="G2"), dict(seat="A3"), dict(order="X")):
            self.post(ACTIONS, dict(edit, **change), 409)
        changed = [{key: ticket[key] for key in FIELDS} for ticket in sale["tickets"]]
        self.post(ORDERS, hold("G1", *changed), 409)
        self.post(ORDERS, original, 200, sale)
        self.post(pay, status=200, expected=sale)
        self.reject(ACTIONS, action("R", "G1", 2, "refund", 2), STALE)
        self.check("replay precedes version check, returns original receipt and current order")
        board = action("CHECK", "G1", 3, "board", 1)
        boarded = self.accept(ACTIONS, board)
        self.post(ACTIONS, dict(board, kind="refund"), 409)
        self.post(ACTIONS, board, 200, boarded)
        self.reject(ACTIONS, action("R", "G1", 4, "refund", 1), CLOSED)
        self.reject(ORDERS, hold("LATE", leg("G2", "B3", 2, 3)), BUSY)
        self.check("used seats stay allocated")
        back = action("R", "G1", 4, "refund", 2)
        refund = self.accept(ACTIONS, back)
        require(refund["delta"] == -1500 and matches(sale, dict(version=5, charged=3700, refunded=2100, net=1600)),
                "Worked example arithmetic")
        self.post(ACTIONS, back, 200, refund)
        self.reject(ACTIONS, action("LATE", "G1", 5, "board", 2), CLOSED)
        self.seats("G1", 1, 5)
        self.seats("G2", 1, 5, ["B3"])
        self.check("refund suffix once and reconcile 3700 minus 2100")
        limit = "Z" * 16
        self.accept(TRAINS, dict(code=limit, rate=1_000_000))
        self.accept(TRAINS, dict(code="MIN", rate=1))
        self.accept(ORDERS, hold(limit, leg(limit, "A1", 1, 2), leg(limit, "A1", 2, 4), leg(limit, "A1", 4, 5)))
        top = self.accept(finish(limit, "pay"))
        require(top["charged"] == 8_000_000, "Maximum possible price")
        self.check("maximum amount with all adjacent legs on a single seat")
        self.accept(ACTIONS, action(limit, limit, 1, "change", 2, limit, "A2"))
        self.seats(limit, 1, 2, ["A1"])
        self.seats(limit, 2, 4, ["A2"])
        self.seats(limit, 4, 5, ["A1"])
        self.check("equal-price change releases only the selected interval")
        self.accept(ACTIONS, action("TAIL", limit, 2, "refund", 3))
        self.accept(ACTIONS, action("REST", limit, 3, "refund", 1))
        self.seats(limit, 1, 5)
        self.check("overlapping suffixes never refund twice")
        for seat in SEATS:
            self.accept(ORDERS, hold("FULL" + seat, leg("MIN", seat, 2, 3)))
        self.seats("MIN", 1, 2)
        self.seats("MIN", 1, 3, SEATS)
        self.seats("MIN", 3, 5)
        self.accept(finish("FULLA1", "pay"))
        self.reject(ACTIONS, action("VOID", "FULLA1", 1, "board", 2), CLOSED)
        self.check("sold-out subinterval, neighbouring availability and nonexistent leg")


    def contention(self, batches=8):
        """Exercise both sides of the gateway with simultaneous reads and writes."""
        width, waves, reads = 8, 0, 0
        outcomes = Counter()
        self.expected = self.desk()

        def race(send):
            nonlocal waves
            waves += 1
            return together(width, send)

        def one_creation(replies, path, data):
            require(Counter(r.status_code for r in replies) == {201: 1, 200: len(replies) - 1},
                    f"{path} expected a single creation and idempotent replays")
            result = self.remember(path, data)
            for reply in replies:
                expect(reply, reply.status_code, result)
            return result

        def repeat(path, data):
            return one_creation(race(lambda _: self.client.post(path, json=data)), path, data)

        def compete(requests, conflict):
            replies = race(lambda i: self.client.post(requests[i][0], json=requests[i][1]))
            winners = [i for i, r in enumerate(replies) if r.status_code == 201]
            require(len(winners) == 1, "Expected exactly one winner")
            winner = winners[0]
            result = self.remember(*requests[winner])
            for i, reply in enumerate(replies):
                if i == winner:
                    expect(reply, 201, result)
                else:
                    expect(reply, 409, dict(detail=conflict))
            return requests[winner], result

        for batch in range(batches):
            tag = f"RACE{batch}"
            repeat(TRAINS, dict(code=tag, rate=71 + batch))
            self.check(tag + " concurrent train replay")

            # All eight writes must succeed. Their relative commit order is
            # unknown, but no earlier order may move or change.
            adjacent = [hold(tag + "P" + str(i), leg(tag, seat, i % 4 + 1, i % 4 + 2))
                        for i, seat in enumerate(["A3"] * 4 + ["B3"] * 4)]
            replies = race(lambda i: self.client.post(ORDERS, json=adjacent[i]))
            created = {}
            for reply, data in zip(replies, adjacent):
                row = self.remember(ORDERS, data)
                expect(reply, 201, row)
                created[row["ref"]] = row
            ordered = [o["ref"] for o in self.desk()["orders"][:width]]
            require(set(ordered) == created.keys(), "Lost an adjacent lock")
            self.expected["orders"][:width] = [created[key] for key in ordered]
            self.seats(tag, 1, 5, ["A3", "B3"])
            self.check(tag + " independent adjacent intervals can all commit")

            attempts = [(ORDERS, hold(tag + str(i), leg(tag, "B1" if i % 2 else "B2", 1, 3),
                                     leg(tag, "A1", 3, 5))) for i in range(width)]
            (_, original), sale = compete(attempts, BUSY)
            ref = sale["ref"]
            self.seats(tag, 1, 3, ["A3", "B3", original["legs"][0]["seat"]])
            self.check(tag + " conflicting second leg rolls back each losing first leg")
            pay = finish(ref, "pay")
            self.remember(pay, None)
            for reply in race(lambda _: self.client.post(pay)):
                expect(reply, 200, sale)
            self.check(tag + " concurrent collection charges once")

            claims = [(ACTIONS, action(tag + "M" + str(i), ref, 1, "change", 2, tag, "A2"))
                      if i == 0 else (ORDERS, hold(tag + "H" + str(i), leg(tag, "A2", 4, 5))) for i in range(width)]
            (won, _), _ = compete(claims, BUSY)
            outcomes["exchange" if won == ACTIONS else "lock"] += 1
            self.check(tag + " exchange competes with new partial locks")
            version = sale["version"]
            choices = [action(tag + "V" + str(i), ref, version, "board" if i % 2 else "refund", 1)
                       for i in range(width)]
            (_, slip), receipt = compete([(ACTIONS, data) for data in choices], STALE)
            outcomes[slip["kind"]] += 1
            self.check(tag + " only one settlement at a given version")
            for reply in race(lambda _: self.client.post(ACTIONS, json=slip)):
                expect(reply, 200, receipt)
            self.check(tag + " same stale receipt returns its original delta")
            for reply in race(lambda _: self.client.post(ORDERS, json=original)):
                expect(reply, 200, sale)
            self.check(tag + " original request does not reset the current order")

            pending = repeat(ORDERS, hold(tag, leg(tag, "A1", 1, 2)))
            self.check(tag + " each order is created exactly once")
            verbs = ["pay", "cancel"] * (width // 2)
            replies = race(lambda i: self.client.post(finish(tag, verbs[i])))
            winners = {verb for verb, r in zip(verbs, replies) if r.status_code == 200}
            require(len(winners) == 1, "Collection and cancellation must be mutually exclusive")
            selected = winners.pop()
            self.remember(finish(tag, selected), None)
            outcomes[selected] += 1
            for verb, reply in zip(verbs, replies):
                if verb == selected:
                    expect(reply, 200, pending)
                else:
                    expect(reply, 409)
            self.check(tag + " concurrent pay or cancellation")

            extra = tag + "LONG"
            self.accept(ORDERS, hold(extra, leg(tag, "A2", 1, 2), leg(tag, "A2", 2, 3), leg(tag, "B2", 3, 5)))
            self.accept(finish(extra, "pay"))
            repeat(ACTIONS, action(tag, extra, 1, "change", 3, tag, "B1"))
            second = sale["tickets"][1]
            self.seats(tag, 3, 4, ["A3", "B3", "B1"] + ([second["seat"]] if second["state"] == "valid" else []))
            self.check(tag + " concurrent exchange releases only its own interval")

            before = deepcopy(self.expected)
            refund = action(tag + "R", extra, 2, "refund", 2)
            mixed = race(lambda i: self.client.post(ACTIONS, json=refund) if i % 2 else self.client.get("/api/desk"))
            one_creation(mixed[1::2], ACTIONS, refund)
            for reply in mixed[::2]:
                reads += 1
                expect(reply, 200)
                require(validate_desk(reply.json()) in (before, self.expected), "Reader observed a partial refund")
            self.seats(tag, 2, 3, ["A3", "B3"] + ([original["legs"][0]["seat"]] if slip["kind"] == "board" else []))
            self.check(tag + " readers see a whole ledger during partial refunds")
        return dict(batches=batches, waves=waves, clients_per_wave=width, requests=waves * width,
                    snapshot_reads=reads, outcomes=dict(outcomes))


def verify_application(client, recreate, root):
    checks = RailChecks(client)
    checks.functional(recreate)
    print("Rail availability, versioning, boarding and refunds passed", flush=True)
    subprocess.run(["node", "frontend/scripts/check-rail.mjs", str(root), str(client.base_url)],
                   cwd=ROOT, check=True, timeout=180)
    races = checks.contention()
    recreate()
    checks.check_allocations("all allocations, original requests and receipts survive second API replacement")
    print("Rail races passed:", races, flush=True)
    return checks.passed, races


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "rail")
    check_browser_origin(evidence, RAIL)
    with deployment(root, "rail", data) as (client, recreate):
        checks, races = verify_application(client, recreate, root)
    digest = write_bundle(root, data, "rail")
    evidence.update(independent_tests=len(checks), rail_checks=checks, browser_verified=True,
                    concurrent_rail=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks. Portable Compose ZIP: {root / 'rail-compose.zip'}")


if __name__ == "__main__":
    main()
