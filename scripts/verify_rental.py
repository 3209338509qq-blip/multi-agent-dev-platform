"""Exercise a delivered equipment desk only through its public Compose gateway."""
import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess

from delivery_bundle import write_bundle
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery, together
from ledger_checks import matches, require
from live_delivery import RENTAL
from rental_ledger import validate_desk

ASSETS, RENTALS, RETURNS = "/api/assets", "/api/rentals", "/api/returns"
DESK = "/api/desk"
EMPTY = {"assets": [], "rentals": [], "returns": []}


def asset(code, daily=1200, deposit=5000):
    return dict(code=code, daily=daily, deposit=deposit)


def reserve(ref, *codes, start="2028-02-28", end="2028-03-02"):
    return dict(ref=ref, codes=list(codes), start=start, end=end)


def booking(spec, fee, deposit, status="booked", *, held=0, damage=0, refund=0):
    return dict(spec, fee=fee, deposit=deposit, status=status, held=held, damage=damage, refund=refund)


def give_back(ref, rental, code, damage=0):
    return dict(ref=ref, rental=rental, code=code, damage=damage)


def action(ref, verb):
    return f"{RENTALS}/{ref}/{verb}"


def expect(response, code, body=None):
    path = response.request.url.path
    require(response.status_code == code, f"POST {path} expected {code}, got {response.status_code}")
    if body is not None:
        require(matches(response.json(), body), f"POST {path} response differs from {body!r}")


class RentalChecks:
    def __init__(self, client):
        self.client = client
        self.passed = []

    def desk(self):
        response = self.client.get(DESK)
        require(response.status_code == 200, f"GET {DESK} returned {response.status_code}")
        return validate_desk(response.json())

    def check(self, label, condition):
        require(condition, label)
        self.passed.append(label)

    def post(self, path, body=None, code=201, expected=None):
        response = self.client.post(path, json=body) if body is not None else self.client.post(path)
        expect(response, code, expected)

    def invalid(self):
        a = asset("A")
        first = reserve("R", "A")
        receipt = give_back("T", "R", "A")
        self.check("empty database", self.desk() == EMPTY)
        for value in (True, False, 1.0, "1", -1, 1000001, None):
            self.post(ASSETS, dict(a, daily=value), 422)
            self.post(ASSETS, dict(a, deposit=value), 422)
            self.post(RETURNS, dict(receipt, damage=value), 422)
            self.check(f"amounts reject {value!r}", self.desk() == EMPTY)
        self.post(ASSETS, dict(a, daily=0), 422)
        self.post(ASSETS, dict(a, deposit=0), 422)
        for invalid in ("", "lower", "A B", "X" * 17, "A\n"):
            self.post(ASSETS, dict(a, code=invalid), 422)
            self.post(RENTALS, dict(first, ref=invalid), 422)
            self.post(RENTALS, reserve("R", invalid), 422)
            self.post(RETURNS, dict(receipt, rental=invalid), 422)
            self.post(RETURNS, dict(receipt, ref=invalid), 422)
            self.post(RETURNS, dict(receipt, code=invalid), 422)
            self.check(f"invalid identifier {invalid!r}", self.desk() == EMPTY)
        for codes in ([], ["A", "A"], list("ABCDEFG")):
            self.post(RENTALS, dict(first, codes=codes), 422)
            self.check(f"invalid device list {codes!r}", self.desk() == EMPTY)
        for start, end in (("2027-02-29", "2027-03-02"), ("2028-02-28", "2028-02-30"),
                           ("20280228", "2028-03-02"), ("2028-01-01", "2028-01-01"),
                           ("2028-02-28", "2028-02-27"), ("2028-01-01", "2028-02-01"),
                           (0, "1970-01-02"), ("2028-02-28", "2028-03-01T00:00:00")):
            self.post(RENTALS, dict(first, start=start, end=end), 422)
            self.check(f"invalid interval {start!r} to {end!r}", self.desk() == EMPTY)
        for verb in ("pickup", "cancel"):
            self.post(action("lower", verb), code=422)
            self.post(action("X" * 17, verb), code=422)
            self.post(action("MISSING", verb), code=404)
        self.post(RETURNS, receipt, 404)
        self.check("missing rentals have no effect", self.desk() == EMPTY)

    def functional(self, recreate):
        self.invalid()
        a, b, c = asset("A"), asset("B", 300, 2000), asset("C", 1, 1)
        first = reserve("A", "B", "A")
        booked = booking(first, 4500, 7000)
        refund = give_back("A", "A", "A", 250)
        self.post(ASSETS, a, 201, a)
        self.post(RENTALS, first, 404)
        self.post(ASSETS, a, 200, a)
        self.post(ASSETS, dict(a, daily=1), 409)
        self.post(ASSETS, dict(a, deposit=1), 409)
        self.check("missing asset and changed price roll back", self.desk() == dict(EMPTY, assets=[a]))
        for item in (b, c):
            self.post(ASSETS, item, 201, item)
        self.post(RENTALS, first, 201, booked)
        self.post(RENTALS, first, 200, booked)
        self.post(RENTALS, dict(first, codes=["A", "B"]), 409)
        self.post(RENTALS, dict(first, start="2028-02-27"), 409)
        self.post(RENTALS, dict(first, end="2028-03-03"), 409)
        self.post(RETURNS, refund, 409)
        base = dict(EMPTY, assets=[c, b, a], rentals=[booked])
        self.check("leap-day quote, code order and replay before pickup", self.desk() == base)

        for start, end in (("2028-02-27", "2028-02-29"), ("2028-03-01", "2028-03-03"),
                           ("2028-02-29", "2028-03-01"), ("2028-02-27", "2028-03-03")):
            self.post(RENTALS, reserve("N", "C", "A", start=start, end=end), 409, {"detail": "档期冲突"})
            self.check(f"whole booking rolled back for {start} to {end}", self.desk() == base)
        middle = reserve("N", "C")
        second = booking(middle, 3, 1)
        self.post(RENTALS, middle, 201, second)
        adjacent = reserve("NEXT", "A", "B", start="2028-03-02", end="2028-03-03")
        later = booking(adjacent, 1500, 7000)
        self.post(RENTALS, adjacent, 201, later)
        issued = dict(booked, status="active", held=7000)
        self.post(action("A", "pickup"), code=200, expected=issued)
        self.post(action("A", "pickup"), code=200, expected=issued)
        self.post(action("A", "cancel"), code=409)
        self.post(action("NEXT", "pickup"), code=409, expected={"detail": "设备未归还"})
        self.post(RETURNS, dict(refund, code="C"), 409)
        self.post(RETURNS, dict(refund, damage=5001), 409, {"detail": "扣款超过押金"})
        self.check("adjacent reservations allowed but possession is exclusive",
                   self.desk() == dict(base, rentals=[later, second, issued]))
        self.post(RETURNS, refund, 201, dict(refund, refund=4750))
        partial = dict(issued, status="partial", held=2000, damage=250, refund=4750)
        self.post(RENTALS, first, 200, partial)
        self.post(RETURNS, dict(refund, damage=0), 409)
        self.post(RETURNS, dict(refund, code="B"), 409)
        self.post(RETURNS, dict(refund, ref="OTHER"), 409)
        self.post(action("NEXT", "pickup"), code=409, expected={"detail": "设备未归还"})
        self.post(RENTALS, reserve("REUSE", "A", "B"), 409, {"detail": "档期冲突"})
        reuse = reserve("REUSE", "A")
        released = booking(reuse, 3600, 5000)
        self.post(RENTALS, reuse, 201, released)
        midway = dict(base, rentals=[released, later, second, partial], returns=[dict(refund, refund=4750)])
        self.check("one device released, other device still held", self.desk() == midway)
        recreate()
        self.check("partially settled rental survives API replacement", self.desk() == midway)
        self.post(RETURNS, refund, 200, dict(refund, refund=4750))
        cancelled = dict(released, status="cancelled")
        for _ in range(2):
            self.post(action("REUSE", "cancel"), code=200, expected=cancelled)
        self.post(action("REUSE", "pickup"), code=409)
        self.post(RETURNS, give_back("X", "REUSE", "A"), 409)
        rebook = reserve("X", "A")
        new = dict(released, ref="X")
        self.post(RENTALS, rebook, 201, new)
        self.check("cancel is final and frees the entire interval",
                   self.desk() == dict(midway, rentals=[new, cancelled, later, second, partial]))
        last = give_back("OTHER", "A", "B")
        self.post(RETURNS, last, 201, dict(last, refund=2000))
        closed = dict(partial, status="closed", held=0, refund=6750)
        self.post(action("A", "pickup"), code=200, expected=closed)
        self.post(RENTALS, first, 200, closed)
        self.post(RETURNS, refund, 200, dict(refund, refund=4750))
        self.post(action("A", "cancel"), code=409)
        self.post(RETURNS, dict(last, ref="EXTRA"), 409)
        active = dict(later, status="active", held=7000)
        self.post(action("NEXT", "pickup"), code=200, expected=active)
        self.post(RETURNS, dict(refund, rental="NEXT"), 409)
        final = dict(base, rentals=[new, cancelled, active, second, closed],
                     returns=[dict(last, refund=2000), *midway["returns"]])
        self.check("final settlement, unchanged creation order and pickup of the next rental", self.desk() == final)
        self.boundaries(final)

    def boundaries(self, before):
        devices = [asset(str(i).zfill(16), 1000000, 1000000) for i in range(6)]
        for item in devices:
            self.post(ASSETS, item, 201, item)
        maximum = reserve("M" * 16, *(a["code"] for a in devices), start="2029-12-20", end="2030-01-19")
        quote = booking(maximum, 180000000, 6000000)
        self.post(RENTALS, maximum, 201, quote)
        self.post(action(maximum["ref"], "pickup"), code=200, expected=dict(quote, status="active", held=6000000))
        receipt = give_back("D" * 16, maximum["ref"], devices[0]["code"], 1000000)
        self.post(RETURNS, receipt, 201, dict(receipt, refund=0))
        current = dict(quote, status="partial", damage=1000000, held=5000000)
        self.check("six devices, 30 days across years and full damage withholding",
                   self.desk() == dict(assets=[*reversed(devices), *before["assets"]],
                                       rentals=[current, *before["rentals"]],
                                       returns=[dict(receipt, refund=0), *before["returns"]]))

    def contention(self, batches=5):
        """Use independent device sets, preserving every previous row on each round."""
        terminal = Counter()
        requests = 0
        width = 8

        def race(call):
            nonlocal requests
            results = together(width, call)
            requests += len(results)
            return results

        def identical(path, spec, expected):
            responses = race(lambda _: self.client.post(path, json=spec))
            require(sorted(r.status_code for r in responses) == [200] * (width - 1) + [201],
                    f"{path} did not create exactly one record")
            for r in responses:
                expect(r, r.status_code, expected)

        def competing(replies, success):
            winners = [i for i, r in enumerate(replies) if r.status_code == success]
            require(len(winners) == 1, f"Expected a single winner, got {winners}")
            return winners[0]

        for n in range(batches):
            before = self.desk()
            tag = f"RACE{n}"
            a, b, c = (asset(tag + letter) for letter in "ABC")
            self.post(ASSETS, a, 201, a)
            self.post(ASSETS, b, 201, b)
            identical(ASSETS, c, c)
            now = dict(before, assets=[c, b, a, *before["assets"]])
            self.check(tag + " concurrent device registration", self.desk() == now)

            # Contend on a single common device, reversing line order across requests.
            specs = [reserve(tag + str(i), *([a["code"], b["code"]] if i % 2 else [b["code"], a["code"]]))
                     for i in range(width)]
            replies = race(lambda i: self.client.post(RENTALS, json=specs[i]))
            win = competing(replies, 201)
            chosen = specs[win]
            ref = chosen["ref"]
            pending = booking(chosen, 7200, 10000)
            for i, response in enumerate(replies):
                if i == win:
                    expect(response, 201, pending)
                else:
                    expect(response, 409, {"detail": "档期冲突"})
            now = dict(now, rentals=[pending, *before["rentals"]])
            self.check(tag + " one booking wins the interval", self.desk() == now)

            # Use an unrelated device to race mutually exclusive terminal actions.
            probe = reserve(tag, c["code"])
            booked = booking(probe, 3600, 5000)
            identical(RENTALS, probe, booked)
            verbs = ["pickup", "cancel"] * (width // 2)
            replies = race(lambda i: self.client.post(action(tag, verbs[i])))
            result = self.desk()
            status = result["rentals"][0]["status"]
            require(status in ("active", "cancelled"), "Missing terminal action")
            terminal[status] += 1
            verb = "pickup" if status == "active" else "cancel"
            changed = dict(booked, status=status, held=5000 if status == "active" else 0)
            for name, response in zip(verbs, replies):
                if name == verb:
                    expect(response, 200, changed)
                else:
                    expect(response, 409)
            now = dict(now, rentals=[changed, *now["rentals"]])
            self.check(tag + " pickup versus cancellation", result == now)

            following = reserve(tag + "NEXT", b["code"], a["code"], start="2028-03-02", end="2028-03-05")
            other = booking(following, 7200, 10000)
            self.post(RENTALS, following, 201, other)
            candidates = [pending, other]
            replies = race(lambda i: self.client.post(action(candidates[i % 2]["ref"], "pickup")))
            winner = {i % 2 for i, r in enumerate(replies) if r.status_code == 200}
            require(len(winner) == 1, "Two customers cannot hold the same equipment")
            issued = winner.pop()
            current = candidates[issued] = dict(candidates[issued], status="active", held=10000)
            for i, response in enumerate(replies):
                if i % 2 == issued:
                    expect(response, 200, current)
                else:
                    expect(response, 409, {"detail": "设备未归还"})
            schedule = [candidates[1], changed, candidates[0], *before["rentals"]]
            now = dict(now, rentals=schedule)
            self.check(tag + " possession across adjacent dates", self.desk() == now)

            ref = current["ref"]
            slips = [give_back(tag + "T" + str(i), ref, a["code"], 13 + i) for i in range(width)]
            replies = race(lambda i: self.client.post(RETURNS, json=slips[i]))
            win = competing(replies, 201)
            damage = slips[win]["damage"]
            first = dict(slips[win], refund=5000 - damage)
            for i, response in enumerate(replies):
                expect(response, 201 if i == win else 409, first if i == win else None)
            partial = dict(current, held=5000, damage=damage, refund=5000 - damage, status="partial")
            rows = [partial if r["ref"] == ref else r for r in schedule]
            now = dict(now, rentals=rows, returns=[first, *now["returns"]])
            self.check(tag + " one settlement per device", self.desk() == now)

            last = give_back(tag, ref, b["code"], 275)
            returned = dict(last, refund=4725)
            closed = dict(partial, held=0, damage=damage + 275, refund=9725 - damage, status="closed")
            rows = [closed if r["ref"] == ref else r for r in rows]
            end = dict(now, rentals=rows, returns=[returned, *now["returns"]])
            # Half the clients read a snapshot concurrently with the final credit.
            mixed = race(lambda i: self.client.post(RETURNS, json=last) if i % 2 else self.client.get(DESK))
            writes = mixed[1::2]
            win = competing(writes, 201)
            for i, response in enumerate(writes):
                expect(response, 201 if i == win else 200, returned)
            for response in mixed[::2]:
                require(validate_desk(response.raise_for_status().json()) in (now, end),
                        "Read mixed values from different points in a transaction")
            self.check(tag + " consistent snapshots during final credit", self.desk() == end)
            replay = following if issued else chosen
            for response in race(lambda _: self.client.post(RENTALS, json=replay)):
                expect(response, 200, closed)
            self.check(tag + " replay after settlement cannot reopen a rental", self.desk() == end)

        return {"batches": batches, "clients_per_wave": width, "requests": requests,
                "bookings_accepted": batches, "bookings_rejected": batches * (width - 1),
                "settlements_accepted": batches, "settlements_rejected": batches * (width - 1),
                "snapshot_reads": batches * (width // 2), "action_winners": dict(terminal)}


def verify_application(client, recreate, root):
    checks = RentalChecks(client)
    checks.functional(recreate)
    print("Rental scheduling and deposit checks passed", flush=True)
    subprocess.run(["node", "frontend/scripts/check-rental.mjs", str(root), str(client.base_url)],
                   cwd=ROOT, check=True, timeout=150)
    races = checks.contention()
    snapshot = checks.desk()
    recreate()
    checks.check("entire ledger survives the second API replacement", checks.desk() == snapshot)
    print("Rental races passed:", races, flush=True)
    return checks.passed, races


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "rental")
    check_browser_origin(evidence, RENTAL)
    with deployment(root, "rental", data) as (client, recreate):
        checks, races = verify_application(client, recreate, root)
    digest = write_bundle(root, data, "rental")
    evidence.update(independent_tests=len(checks), rental_checks=checks, browser_verified=True,
                    concurrent_rental=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks. Portable Compose ZIP: {root / 'rental-compose.zip'}")


if __name__ == "__main__":
    main()
