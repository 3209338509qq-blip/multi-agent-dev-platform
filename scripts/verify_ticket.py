"""Verify the public theatre API and UI on the exact files delivered by the platform."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from delivery_bundle import write_bundle
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery, together
from ledger_checks import matches, require
from live_delivery import TICKET
from ticket_ledger import validate_desk

SHOWS, ORDERS, ACTIONS = "/api/shows", "/api/orders", "/api/actions"
OCCUPIED, UNAVAILABLE = {"detail": "座位已占用"}, {"detail": "票不可操作"}


def hold(ref, show, *seats):
    return dict(ref=ref, show=show, seats=list(seats))


def action(ref, order, kind, seat, target=""):
    return dict(ref=ref, order=order, kind=kind, seat=seat, target=target)


def finish(ref, verb):
    return f"{ORDERS}/{ref}/{verb}"


def expect(response, status, expected=None):
    path = response.request.url.path
    require(response.status_code == status, f"{path} expected {status}, got {response.status_code}")
    if expected is not None:
        require(matches(response.json(), expected), f"{path} expected {expected!r}")


class TicketChecks:
    """Model each accepted request, compare replies and the complete newest-first ledger."""

    def __init__(self, client):
        self.client = client
        self.passed = []
        self.expected = dict(shows=[], orders=[], actions=[])

    def desk(self):
        return validate_desk(self.client.get("/api/desk").raise_for_status().json())

    def check(self, label):
        require(self.desk() == self.expected, "Ledger mismatch: " + label)
        self.passed.append(label)

    def post(self, path, body=None, status=201, expected=None):
        response = self.client.post(path, json=body) if body is not None else self.client.post(path)
        expect(response, status, expected)

    def remember(self, path, data):
        if path == SHOWS:
            self.expected["shows"].insert(0, data)
            return data
        if path == ORDERS:
            base = next(s["base"] for s in self.expected["shows"] if s["code"] == data["show"])
            tickets = [dict(seat=s, price=base * (3 - "ABC".index(s[0])), state="locked") for s in data["seats"]]
            row = dict(data, tickets=tickets, charged=0, refunded=0, net=0, status="held")
            self.expected["orders"].insert(0, row)
            return row

        ref = data["order"] if path == ACTIONS else path.split("/")[-2]
        row = next(o for o in self.expected["orders"] if o["ref"] == ref)
        if path != ACTIONS:
            paid = path.endswith("/pay")
            row["status"] = "paid" if paid else "cancelled"
            for t in row["tickets"]:
                t["state"] = "valid" if paid else "released"
            if paid:
                row["charged"] = row["net"] = sum(t["price"] for t in row["tickets"])
            return row

        ticket = next(t for t in row["tickets"] if t["state"] == "valid" and t["seat"] == data["seat"])
        before = ticket["price"]
        if data["kind"] == "move":
            base = next(s["base"] for s in self.expected["shows"] if s["code"] == row["show"])
            ticket.update(seat=data["target"], price=base * (3 - "ABC".index(data["target"][0])))
        else:
            ticket["state"] = "refunded" if data["kind"] == "refund" else "used"
        delta = (0 if ticket["state"] == "refunded" else ticket["price"]) - before
        row["charged"] += max(delta, 0)
        row["refunded"] += max(-delta, 0)
        row["net"] = row["charged"] - row["refunded"]
        receipt = dict(data, delta=delta)
        self.expected["actions"].insert(0, receipt)
        return receipt

    def accept(self, path, data=None):
        current = self.remember(path, data)
        self.post(path, data, 201 if data is not None else 200, current)
        return current

    def invalid(self):
        self.check("empty desk")
        show = dict(code="S", base=1000)
        spec = hold("O", "S", "A1")
        act = action("M", "O", "move", "A1", "B1")
        for price in (True, False, 1.0, "1", 0, -1, 1000001, None):
            self.post(SHOWS, dict(show, base=price), 422)
            self.check(f"invalid base {price!r}")
        for value in ("", "abc", "A B", "X" * 17, "A\n", 1, None):
            for path, body, field in [(SHOWS, show, "code"), (ORDERS, spec, "show"), (ORDERS, spec, "ref"),
                                      (ACTIONS, act, "ref"), (ACTIONS, act, "order")]:
                self.post(path, {**body, field: value}, 422)
            self.check(f"identifier validation {value!r}")
        for seat in ("A0", "B7", "D1", "C01", "a1", "A1\n", " B2", "C1 ", 3, None):
            self.post(ORDERS, dict(spec, seats=["C3", seat]), 422)
            self.post(ACTIONS, dict(act, seat=seat), 422)
            self.post(ACTIONS, dict(act, target=seat), 422)
            self.check(f"seat validation {seat!r}")
        for seats in ([], ["A1", "A1"], ["B1", "B2", "B3", "B4", "B5", "B6", "C1"], "A1", None):
            self.post(ORDERS, dict(spec, seats=seats), 422)
            self.check(f"seat list validation {seats!r}")
        for change in (dict(kind="other"), dict(kind="check"), dict(kind="refund"), dict(target=""),
                       dict(target="A1"), dict(kind="move", target=None)):
            self.post(ACTIONS, dict(act, **change), 422)
            self.check(f"invalid operation {change!r}")
        for verb in ("pay", "cancel"):
            for value in ("lower", "R" * 17):
                self.post(finish(value, verb), status=422)
            self.post(finish("O", verb), status=404)
        self.post(ORDERS, spec, 404)
        self.post(ACTIONS, act, 404)
        self.check("unknown references leave no traces")

    def functional(self, recreate):
        self.invalid()
        show = dict(code="S", base=1000)
        self.accept(SHOWS, show)
        self.accept(SHOWS, dict(code="E", base=1))
        self.post(SHOWS, show, 200, show)
        self.post(SHOWS, dict(show, base=2), 409)
        self.check("same show code cannot override a price")

        pair = hold("S", "S", "A1", "C1")
        current = self.accept(ORDERS, pair)
        self.post(ORDERS, pair, 200, current)
        self.post(ORDERS, dict(pair, seats=["C1", "A1"]), 409)
        self.post(ORDERS, dict(pair, show="E"), 409)
        self.accept(ORDERS, dict(pair, ref="OTHER", show="E"))
        self.check("original order preserved and shows isolated")
        conflict = hold("X", "S", "C6", "B1", "A1")
        self.post(ORDERS, conflict, 409, OCCUPIED)
        self.check("multi-seat lock rolled back in full")
        blocked = hold("X", "S", "B1", "C6")
        cancelled = self.accept(ORDERS, blocked)
        self.check("rolled-back reference and free seats reusable")
        down = action("S", "S", "move", "A1", "B1")
        for kind in ("check", "refund"):
            self.post(ACTIONS, action("S", "S", kind, "A1"), 409, UNAVAILABLE)
        self.post(ACTIONS, down, 409, UNAVAILABLE)
        self.accept(finish("S", "pay"))
        self.post(finish("S", "pay"), status=200, expected=current)
        self.post(finish("S", "cancel"), status=409)
        self.post(ACTIONS, down, 409, OCCUPIED)
        self.post(ACTIONS, dict(down, target="C1"), 409, OCCUPIED)
        self.post(ACTIONS, dict(down, seat="B4"), 409, UNAVAILABLE)
        self.check("payment excludes cancellation, blocked exchange retains source")
        self.accept(finish("X", "cancel"))
        self.post(finish("X", "cancel"), status=200, expected=cancelled)
        self.post(finish("X", "pay"), status=409)
        self.post(ACTIONS, action("S", "X", "check", "B1"), 409, UNAVAILABLE)
        self.post(ORDERS, blocked, 200, cancelled)
        self.check("cancellation is final and replays return the released seats")

        receipt = self.accept(ACTIONS, down)
        self.post(ACTIONS, down, 200, receipt)
        self.post(ACTIONS, dict(down, target="C4"), 409)
        self.post(ACTIONS, dict(down, order="OTHER"), 409)
        self.post(ACTIONS, action("UP", "S", "check", "A1"), 409, UNAVAILABLE)
        self.check("downgrade refunds the difference once and invalidates old seat")
        self.accept(ACTIONS, action("UP", "S", "move", "C1", "A1"))
        self.accept(ORDERS, hold("NEW", "S", "C1"))
        self.post(ORDERS, pair, 200, current)
        self.post(ORDERS, dict(pair, seats=["B1", "A1"]), 409)
        self.check("upgrade and resale do not change original request identity")
        recreate()
        self.check("partially exchanged order survives API replacement")
        self.accept(ACTIONS, action("R1", "S", "refund", "B1"))
        self.accept(ACTIONS, action("G1", "S", "check", "A1"))
        self.post(ACTIONS, down, 200, receipt)
        self.post(ACTIONS, action("G1", "S", "check", "A1"), 200, dict(action("G1", "S", "check", "A1"), delta=0))
        self.post(finish("S", "pay"), status=200, expected=current)
        for seat in ("B1", "A1"):
            for kind in ("refund", "check", "move"):
                self.post(ACTIONS, action("FAIL", "S", kind, seat, "B3" if kind == "move" else ""), 409, UNAVAILABLE)
        self.post(ORDERS, hold("BLOCK", "S", "A1"), 409, OCCUPIED)
        self.accept(ORDERS, hold("BLOCK", "S", "B1"))
        require(matches(current, dict(charged=6000, refunded=3000, net=3000)), "Example arithmetic")
        self.check("terminal tickets cannot be used again, admitted seats stay occupied")

        limit = "Z" * 16
        self.accept(SHOWS, dict(code=limit, base=1_000_000))
        six = hold(limit, limit, *[f"A{i}" for i in range(6, 0, -1)])
        top = self.accept(ORDERS, six)
        self.accept(finish(limit, "pay"))
        require(top["charged"] == 18_000_000, "Six-seat maximum")
        self.check("maximum price, count and identifier length")
        self.accept(ACTIONS, action(limit, limit, "refund", "A6"))
        self.accept(ACTIONS, action("SAME", limit, "move", "A5", "A6"))
        self.check("equal-price exchange into a refunded seat in the same order")
        self.accept(ACTIONS, action("AGAIN", limit, "refund", "A6"))
        self.post(ACTIONS, action("R", limit, "refund", "A6"), 409, UNAVAILABLE)
        self.post(ORDERS, six, 200, top)
        self.check("receipt identity is independent of later use of that seat")

    def contention(self, batches=6):
        """Release eight independent clients at a time against the public gateway."""
        width, requests, waves, reads = 8, 0, 0, 0
        outcomes = Counter()
        self.expected = self.desk()

        def race(call):
            nonlocal requests, waves
            replies = together(width, call)
            requests += len(replies)
            waves += 1
            return replies

        def identical(path, data):
            replies = race(lambda _: self.client.post(path, json=data))
            require(sorted(r.status_code for r in replies) == [200] * (width - 1) + [201],
                    f"{path} created more or less than one row")
            expected = self.remember(path, data)
            for r in replies:
                expect(r, r.status_code, expected)
            return expected

        def compete(candidates):
            def send(i):
                path, data = candidates[i]
                return self.client.post(path, json=data)

            replies = race(send)
            winners = [i for i, r in enumerate(replies) if r.status_code == 201]
            require(len(winners) == 1, f"Expected one creation, got {winners}")
            win = winners[0]
            expected = self.remember(*candidates[win])
            for i, r in enumerate(replies):
                if i == win:
                    expect(r, 201, expected)
                else:
                    expect(r, 409)
            return candidates[win], expected

        for batch in range(batches):
            tag = f"RACE{batch}"
            identical(SHOWS, dict(code=tag, base=71 + batch))
            self.check(tag + " exactly one show on duplicate creation")

            choices = ["B1", "B2", "B3", "B4", "B5", "B6", "C1", "C2"]
            attempts = [(ORDERS, hold(tag + str(i), tag, seat, "A1")) for i, seat in enumerate(choices)]
            (_, original), winner = compete(attempts)
            order, seat = original["ref"], original["seats"][0]
            self.check(tag + " only one multi-seat order gets A1")
            pay = finish(order, "pay")
            self.remember(pay, None)
            for reply in race(lambda _: self.client.post(pay)):
                expect(reply, 200, winner)
            self.check(tag + " duplicate pay records the original charge once")

            claims = [(ACTIONS, action(tag + "M" + str(i), order, "move", "A1", "A2")) if i % 2
                      else (ORDERS, hold(tag + "H" + str(i), tag, "A2")) for i in range(width)]
            (won, _), _ = compete(claims)
            outcomes["exchange" if won == ACTIONS else "new_lock"] += 1
            self.check(tag + " new locks and exchanges compete for A2")

            terminal = [(ACTIONS, action(tag + "T" + str(i), order, "refund" if i % 2 else "check", seat))
                        for i in range(width)]
            (_, slip), receipt = compete(terminal)
            outcomes[slip["kind"]] += 1
            self.check(tag + " only one of refund and admission can win")
            for reply in race(lambda _: self.client.post(ACTIONS, json=slip)):
                expect(reply, 200, receipt)
            self.check(tag + " terminal replay has no further side effects")

            pending = identical(ORDERS, hold(tag, tag, "C3"))
            self.check(tag + " original seat list is idempotent")
            verbs = ["pay" if i % 2 else "cancel" for i in range(width)]
            replies = race(lambda i: self.client.post(finish(tag, verbs[i])))
            winners = {verb for verb, r in zip(verbs, replies) if r.status_code == 200}
            require(len(winners) == 1, "Pay and cancel are mutually exclusive")
            selected = winners.pop()
            outcomes[selected] += 1
            self.remember(finish(tag, selected), None)
            for verb, r in zip(verbs, replies):
                if verb == selected:
                    expect(r, 200, pending)
                else:
                    expect(r, 409)
            self.check(tag + " pay and cancel serialize consistently")

            extra = tag + "PAID"
            self.accept(ORDERS, hold(extra, tag, "C4", "C5"))
            self.accept(finish(extra, "pay"))
            same = [(ACTIONS, action(tag + "SW" + str(i), extra, "move", "C4" if i % 2 else "C5", "C6"))
                    for i in range(width)]
            compete(same)
            self.check(tag + " two valid tickets cannot move to the same seat")

            before = deepcopy(self.expected)
            refund = action(tag, extra, "refund", "C6")
            result = self.remember(ACTIONS, refund)
            mixed = race(lambda i: self.client.post(ACTIONS, json=refund) if i % 2 else self.client.get("/api/desk"))
            writes = mixed[1::2]
            require(sum(r.status_code == 201 for r in writes) == 1, "Refund must create one receipt")
            for r in writes:
                require(r.status_code in (200, 201), "Identical refund must replay")
                expect(r, r.status_code, result)
            for r in mixed[::2]:
                reads += 1
                require(validate_desk(r.raise_for_status().json()) in (before, self.expected),
                        "Reader observed a partial refund or stale seat map")
            self.check(tag + " readers see a consistent sale and journal")
            for reply in race(lambda _: self.client.post(ORDERS, json=original)):
                expect(reply, 200, winner)
            self.check(tag + " order replay after changes cannot reacquire seats")
        return dict(batches=batches, waves=waves, clients_per_wave=width, requests=requests, snapshot_reads=reads,
                    outcomes=dict(outcomes))


def verify_application(client, recreate, root):
    checks = TicketChecks(client)
    checks.functional(recreate)
    print("Ticket exchanges, admission and refunds passed", flush=True)
    subprocess.run(["node", "frontend/scripts/check-ticket.mjs", str(root), str(client.base_url)],
                   cwd=ROOT, check=True, timeout=180)
    races = checks.contention()
    recreate()
    checks.check("seat map, original requests and all movements survive second API replacement")
    print("Ticket races passed:", races, flush=True)
    return checks.passed, races


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "ticket")
    check_browser_origin(evidence, TICKET)
    with deployment(root, "ticket", data) as (client, recreate):
        checks, races = verify_application(client, recreate, root)
    digest = write_bundle(root, data, "ticket")
    evidence.update(independent_tests=len(checks), ticket_checks=checks, browser_verified=True,
                    concurrent_ticket=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks. Portable Compose ZIP: {root / 'ticket-compose.zip'}")


if __name__ == "__main__":
    main()
