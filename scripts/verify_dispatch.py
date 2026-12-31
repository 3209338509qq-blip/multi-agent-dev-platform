"""Verify a freight delivery over HTTP, using independent pricing and capacity projections."""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import subprocess

from delivery_bundle import write_bundle
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery, together
from dispatch_ledger import apply, booking, capacities, space, validate_desk
from ledger_checks import matches, require
from live_delivery import DISPATCH

TRUCKS, ORDERS, ACTIONS = "/api/trucks", "/api/orders", "/api/actions"
BUSY, SEQUENCE, STALE, LOSS = "运力不足", "调度顺序不符", "版本已变化", "货损超量"


def truck(code, capacity=8, cold_limit=4, rate=100):
    return dict(code=code, capacity=capacity, cold_limit=cold_limit, rate=rate)


def leg(code, start, end):
    return dict(truck=code, start=start, end=end)


def hold(ref, dry, cold, *legs):
    return dict(ref=ref, dry=dry, cold=cold, legs=list(legs))


def action(ref, order, version, kind, pos, target="", dry=0, cold=0):
    return dict(ref=ref, order=order, version=version, kind=kind, leg=pos, truck=target,
                lost_dry=dry, lost_cold=cold)


def settle(ref, verb="pay"):
    return f"{ORDERS}/{ref}/{verb}"


def expect(response, status, body=None):
    path = response.request.url.path
    require(response.status_code == status, f"{path} expected {status}, got {response.status_code}")
    if body is not None:
        require(matches(response.json(), body), f"{path} did not return {body!r}")


def desk(client):
    response = client.get("/api/desk")
    expect(response, 200)
    return validate_desk(response.json())


class DispatchChecks:
    def __init__(self, client):
        self.client = client
        self.trucks = {}
        self.orders = {}
        self.expected = dict(trucks=[], orders=[], actions=[])
        self.passed = []

    def check(self, label):
        require(desk(self.client) == self.expected, "Unexpected ledger after " + label)
        self.passed.append(label)

    def predict(self, path, body):
        if path == TRUCKS:
            self.trucks[body["code"]] = body
            self.expected["trucks"].insert(0, body)
            return body
        if path == ACTIONS:
            signed = apply(self.trucks, self.orders[body["order"]], body)
            self.expected["actions"].insert(0, signed)
            return signed
        if path == ORDERS:
            sale = booking(self.trucks, body)
            self.orders[body["ref"]] = sale
            self.expected["orders"].insert(0, sale)
            return sale
        ref, verb = path.split("/")[-2:]
        sale = self.orders[ref]
        sale.update(booking(self.trucks, sale, "paid" if verb == "pay" else "cancelled"))
        return sale

    def post(self, path, body, status, expected=None):
        response = self.client.post(path, json=body) if body is not None else self.client.post(path)
        expect(response, status, expected)

    def accept(self, path, body=None):
        expected = self.predict(path, body)
        self.post(path, body, 201 if body else 200, expected)
        self.check(path + " " + (expected.get("ref") or expected["code"]))
        return expected

    def reject(self, path, body, detail):
        self.post(path, body, 409, {"detail": detail})

    def allocations(self, label):
        lanes = capacities(self.expected)
        for code in lanes:
            for start in range(1, 5):
                for end in range(start + 1, 6):
                    result = self.client.get(f"{TRUCKS}/{code}/space", params=dict(start=start, end=end))
                    expect(result, 200, space(lanes, code, start, end))
        self.check(label)

    def browser(self, root):
        plan = []

        def write(label, path, body=None, error=None):
            if not error:
                self.predict(path, body)
            plan.append(dict(width=width, label=label, path=path, body=body, error=error,
                             desk=deepcopy(self.expected)))

        def query(label, code, start, end):
            result = space(capacities(self.expected), code, start, end)
            plan.append(dict(width=width, label=label, query=leg(code, start, end), result=result,
                             desk=deepcopy(self.expected)))

        for width, prefix in [(1280, ""), (390, "N")]:
            a, b, c = (prefix + s for s in "ABC")
            ref, extra, doomed = (prefix + n for n in ("O1", "O2", "O3"))
            for item in [truck(a, 10), truck(b, 8, 4, 140), truck(c, 8, 2, 80)]:
                write("登记车次 " + item["code"], TRUCKS, item)
            query("空车可配载量", a, 1, 5)
            write("三段联运锁舱", ORDERS, hold(ref, 3, 2, leg(a, 1, 2), leg(b, 2, 4), leg(a, 4, 5)))
            query("首尾段锁定运力", a, 1, 5)
            write("末段冷藏不足，整单回滚", ORDERS, hold(extra, 0, 3, leg(b, 1, 2), leg(a, 2, 5)), BUSY)
            query("首段仍有全部余量", b, 1, 2)
            write("复用失败的运单号", ORDERS, hold(extra, 3, 0, leg(b, 1, 2)))
            write("取消并释放", settle(extra, "cancel"))
            write("收款 3360 分", settle(ref))

            def record(label, suffix, kind, pos, target="", dry=0, cold=0, *, order=ref, version=None, error=None):
                current = self.orders[order]["version"] if version is None else version
                write(label, ACTIONS, action(prefix + suffix, order, current, kind, pos, target, dry, cold), error)

            record("改派第 2 段，退 840 分", "M1", "move", 2, c)
            record("拦截旧版本", "M2", "move", 3, b, version=1, error=STALE)
            record("改派第 3 段，补 280 分", "M2", "move", 3, b)
            query("改派后释放原车次", a, 4, 5)
            record("拒绝越段发车", "S1", "send", 2, error=SEQUENCE)
            record("首段发车", "S1", "send", 1)
            record("拒绝超量报损", "R1", "receive", 1, cold=3, error=LOSS)
            record("普货和冷货各损一箱，退 900 分", "R1", "receive", 1, dry=1, cold=1)
            query("短驳冷藏释放一箱", c, 2, 4)
            record("第 2 段发车", "S2", "send", 2)
            record("再次货损，退 280 分", "R2", "receive", 2, cold=1)
            record("末段发车", "S3", "send", 3)
            record("送达，净收 1620 分", "R3", "receive", 3)
            query("已使用的运力保留", b, 4, 5)
            write("另一单短途联运", ORDERS, hold(doomed, 1, 0, leg(a, 2, 4), leg(b, 4, 5)))
            write("收款 340 分", settle(doomed))
            record("发车待签收", "S4", "send", 1, order=doomed)
            record("全损，仅退未执行段 140 分", "R4", "receive", 1, dry=1, order=doomed)
            query("全损释放后续运力", b, 4, 5)
        subprocess.run(["node", "frontend/scripts/check-dispatch.mjs", str(root), str(self.client.base_url)],
                       cwd=ROOT, input=json.dumps(plan, ensure_ascii=False), text=True, check=True, timeout=240)
        self.passed.extend(f'{s["width"]}px {s["label"]}' for s in plan)
        self.check("browser and independent ledger agree")

    def invalid(self):
        route = leg("X", 1, 3)
        order = hold("BAD", 1, 1, route)
        move = action("R", "BAD", 1, "move", 1, "Y")
        for path, payload in ((TRUCKS, truck("BAD")), (ORDERS, order), (ACTIONS, move),
                              (ACTIONS, action("R", "BAD", 1, "receive", 1))):
            for key in payload:
                self.post(path, {k: v for k, v in payload.items() if k != key}, 422)
            self.post(path, dict(payload, extra=1), 422)
        for key in route:
            self.post(ORDERS, dict(order, legs=[{k: v for k, v in route.items() if k != key}]), 422)
        self.check("required fields and unknown fields")
        for value in [True, False, 1.0, "1", None, -1]:
            for key in ("capacity", "cold_limit", "rate"):
                self.post(TRUCKS, dict(truck("BAD", 8, 0), **{key: value}), 422)
            for key in ("dry", "cold"):
                self.post(ORDERS, dict(order, **{key: value}), 422)
            for key in ("version", "leg", "lost_dry", "lost_cold"):
                request = action("R", "BAD", 1, "receive", 1)
                self.post(ACTIONS, dict(request, **{key: value}), 422)
            self.post(ORDERS, dict(order, legs=[dict(route, start=value)]), 422)
            self.check(f"strict non-negative integers {value!r}")
        for value in (3.0, "3", True, 6):
            self.post(ORDERS, dict(order, legs=[dict(route, end=value)]), 422)
        for patch in [dict(capacity=0), dict(capacity=1001), dict(cold_limit=9), dict(rate=0), dict(rate=100001)]:
            self.post(TRUCKS, dict(truck("BAD"), **patch), 422)
        for patch in [dict(dry=0, cold=0), dict(dry=1000), dict(legs=[]), dict(legs=[route] * 2),
                      dict(legs="X,1,2;Y,2,3"), dict(legs=["X,1,3"]), dict(legs=[["X", 1, 3]]),
                      dict(legs=[route, leg("Y", 4, 5)]), dict(legs=[leg("X", 2, 2)]),
                      dict(legs=[leg("X", 0, 2)]), dict(legs=[dict(route, extra="x")])]:
            self.post(ORDERS, dict(order, **patch), 422)
        for patch in [dict(kind="load"), dict(leg=0), dict(leg=5), dict(lost_cold=1), dict(truck=""),
                      dict(kind="send"), dict(kind="receive"), dict(kind="receive", truck="", lost_dry=1001)]:
            self.post(ACTIONS, dict(move, **patch), 422)
        self.check("vehicle, shipment, interval, loss and action ranges")
        for bad in ("", "x", "A_", " A", "A\n", "A" * 17, 7, None):
            self.post(TRUCKS, truck(bad), 422)
            self.post(ORDERS, dict(order, ref=bad), 422)
            self.post(ORDERS, dict(order, legs=[leg(bad, 1, 2)]), 422)
            for key in ("ref", "order", "truck"):
                self.post(ACTIONS, dict(move, **{key: bad}), 422)
            self.check(f"strict identifiers {bad!r}")
        for bad in ("abc", "X%0A", "X_", "A" * 17):
            self.post(settle(bad), None, 422)
            expect(self.client.get(f"{TRUCKS}/{bad}/space?start=1&end=3"), 422)
        for args in ("start=01&end=3", "start=1&end=3.0", "start=1&end=6", "start=2&end=2", "end=3"):
            expect(self.client.get(f"{TRUCKS}/X/space?{args}"), 422)
        expect(self.client.get(f"{TRUCKS}/MISSING/space?start=1&end=3"), 404)
        self.post(ORDERS, dict(order, legs=[leg("MISSING", 1, 2)]), 404)
        self.post(settle("MISSING"), None, 404)
        self.post(ACTIONS, move, 404)
        self.check("path and query validation, missing resources and no partial writes")

    def functional(self, recreate):
        for vehicle in (truck("X", 6, 2), truck("Y", 4, 1, 150), truck("Z", 10, 5, 75)):
            self.accept(TRUCKS, vehicle)
            self.post(TRUCKS, vehicle, 200, vehicle)
            for key in ("capacity", "cold_limit", "rate"):
                self.post(TRUCKS, dict(vehicle, **{key: vehicle[key] + 1}), 409)
        self.invalid()
        self.accept(TRUCKS, truck("L" * 16, 1000, 1000, 100000))
        self.accept(ORDERS, hold("S" * 16, 0, 1000, *(leg("L" * 16, i, i + 1) for i in range(1, 5))))
        self.accept(settle("S" * 16))
        self.accept(TRUCKS, truck("D", 2, 0, 1))
        self.reject(ORDERS, hold("D", 0, 1, leg("D", 1, 5)), BUSY)
        self.accept(ORDERS, hold("D", 2, 0, leg("D", 1, 5)))
        self.accept(settle("D", "cancel"))
        self.post(settle("D", "cancel"), None, 200, self.orders["D"])
        self.post(settle("D"), None, 409)
        self.accept(ORDERS, hold("FINAL", 1, 0, leg("D", 1, 5)))
        final = self.accept(settle("FINAL"))
        self.accept(ACTIONS, action("END1", "FINAL", 1, "send", 1))
        self.accept(ACTIONS, action("END2", "FINAL", 2, "receive", 1, dry=1))
        self.post(settle("FINAL"), None, 200, final)
        self.check("total loss at destination retains the travelled charge and closes the order")
        self.accept(TRUCKS, truck("DUAL", 10, 4))
        self.accept(ORDERS, hold("DRY", 8, 0, leg("DUAL", 1, 2)))
        self.accept(ORDERS, hold("COLD", 0, 3, leg("DUAL", 2, 4)))
        expect(self.client.get(f"{TRUCKS}/DUAL/space?start=1&end=5"), 200, dict(free=2, cold_free=1))
        self.check("independent bottlenecks on different sections")

        # A bottleneck can be a cold compartment even with empty ordinary slots.
        base = hold("X", 1, 2, leg("X", 1, 2), leg("Z", 2, 4), leg("X", 4, 5))
        sale = self.accept(ORDERS, base)
        self.reject(ACTIONS, action("X", "X", 0, "send", 1), SEQUENCE)
        self.reject(ORDERS, hold("F", 0, 1, leg("Y", 1, 3), leg("X", 3, 5)), BUSY)
        self.reject(ORDERS, hold("F", 4, 0, leg("X", 1, 2)), BUSY)
        self.allocations("two types of bottleneck, last-leg rejection rolls back first leg")
        self.accept(ORDERS, hold("F", 3, 1, leg("Y", 1, 3)))
        self.accept(ORDERS, hold("MID", 4, 2, leg("X", 2, 4)))
        self.accept(settle("X"))
        self.post(settle("X", "cancel"), None, 409)
        self.reject(ACTIONS, action("X", "X", 1, "send", 2), SEQUENCE)
        self.reject(ACTIONS, action("X", "X", 1, "receive", 1), SEQUENCE)
        self.reject(ACTIONS, action("X", "X", 1, "move", 1, "X"), SEQUENCE)
        self.reject(ACTIONS, action("X", "X", 1, "move", 1, "Y"), BUSY)
        self.reject(ACTIONS, action("X", "X", 1, "move", 2, "X"), BUSY)
        self.post(ACTIONS, action("X", "X", 1, "move", 2, "MISSING"), 404)
        self.accept(settle("MID", "cancel"))
        change = action("X", "X", 1, "move", 2, "X")
        receipt = self.accept(ACTIONS, change)
        self.accept(ACTIONS, action("S", "X", 2, "send", 1))
        self.reject(ACTIONS, action("R", "X", 3, "send", 2), SEQUENCE)
        self.reject(ACTIONS, action("R", "X", 3, "move", 1, "Z"), SEQUENCE)
        self.reject(ACTIONS, action("R", "X", 3, "receive", 1, dry=2), LOSS)
        self.reject(ACTIONS, action("R", "X", 3, "receive", 1, cold=3), LOSS)
        self.accept(ACTIONS, action("R", "X", 3, "receive", 1, cold=1))
        self.allocations("received cargo retained, partial loss releases only subsequent capacity")
        recreate()
        self.allocations("first API replacement preserves all ten intervals per truck")
        self.post(ORDERS, base, 200, sale)
        self.post(ORDERS, dict(base, dry=2), 409)
        self.post(ORDERS, dict(base, legs=[leg("X", 1, 5)]), 409)
        self.post(ACTIONS, change, 200, receipt)
        for patch in [dict(leg=3), dict(version=4), dict(truck="Z"), dict(order="MID")]:
            self.post(ACTIONS, dict(change, **patch), 409)
        self.reject(ORDERS, hold("TAKEN", 0, 1, leg("X", 1, 2)), BUSY)
        self.accept(ORDERS, hold("TAKEN", 0, 1, leg("X", 2, 4)))
        self.reject(ACTIONS, action("J", "X", 3, "send", 2), STALE)
        self.accept(ACTIONS, action("J", "X", 4, "send", 2))
        loss = action("K", "X", 5, "receive", 2, dry=1, cold=1)
        lost = self.accept(ACTIONS, loss)
        self.post(ACTIONS, loss, 200, lost)
        self.post(ACTIONS, dict(loss, lost_dry=0), 409)
        self.post(settle("X"), None, 200, sale)
        self.reject(ACTIONS, action("J2", "X", 6, "send", 3), SEQUENCE)
        self.accept(ORDERS, hold("REUSE", 4, 2, leg("X", 4, 5)))
        self.allocations("full loss releases final leg, closed orders cannot be restarted")

    def contention(self, batches=8, width=8):
        """Run conflicting writers on independent routes, allowing either valid serial outcome."""
        outcomes, waves = Counter(), 0

        def race(call):
            nonlocal waves
            waves += 1
            return together(width, call)

        def unique(attempts, detail=None):
            replies = race(lambda i: self.client.post(attempts[i][0], json=attempts[i][1]))
            successes = [i for i, reply in enumerate(replies) if reply.status_code == 201]
            require(len(successes) == 1, f"Expected one successful allocation or receipt, got {successes}")
            winner = successes[0]
            path, body = attempts[winner]
            expected = self.predict(path, body)
            for i, response in enumerate(replies):
                if i == winner:
                    expect(response, 201, expected)
                else:
                    expect(response, 409, {"detail": detail} if detail else None)
            return path, body, expected

        def repeated(path, body, readers=False):
            before = deepcopy(self.expected)
            replies = race(lambda i: self.client.get("/api/desk") if readers and i % 2
                           else self.client.post(path, json=body))
            expected = self.predict(path, body)
            created = 0
            for i, reply in enumerate(replies):
                if readers and i % 2:
                    expect(reply, 200)
                    require(validate_desk(reply.json()) in (before, self.expected), "Concurrent reader saw a torn desk")
                elif reply.status_code == 201:
                    expect(reply, 201, expected)
                    created += 1
                else:
                    expect(reply, 200, expected)
            require(created == 1, "A retried operation must be created exactly once")
            return expected

        for n in range(batches):
            key = "W" + str(n)
            a, b, c = (key + s for s in "ABC")
            for vehicle in [truck(a, 8, 2, 110), truck(b, 6, 4, 140), truck(c, 4, 1, 90)]:
                self.accept(TRUCKS, vehicle)
            # The first leg alone fits twice. The last leg's cold limit only fits once.
            attempts = [(ORDERS, hold(key + str(i), 1, 2, leg(b, 1, 2), leg(a, 2, 4), leg(b, 4, 5)))
                        for i in range(width)]
            _, original, sale = unique(attempts, BUSY)
            ref = sale["ref"]
            self.check(key + " cold limit prevents all competing locks")
            for reply in race(lambda _: self.client.post(ORDERS, json=original)):
                expect(reply, 200, sale)
            self.predict(settle(ref), None)
            for reply in race(lambda _: self.client.post(settle(ref))):
                expect(reply, 200, sale)
            self.check(key + " retries preserve the order and collect its price only once")
            _, send, sent = unique([(ACTIONS, action(key + "S" + str(i), ref, 1, "send", 1))
                                    for i in range(width)], STALE)
            self.check(key + " only one departure updates a given version")
            partial = action(key + "R", ref, 2, "receive", 1, dry=1, cold=1)
            receipt = repeated(ACTIONS, partial, readers=True)
            self.check(key + " one partial-loss credit and consistent concurrent readers")
            for reply in race(lambda _: self.client.post(ACTIONS, json=send)):
                expect(reply, 200, sent)
            for reply in race(lambda _: self.client.post(ORDERS, json=original)):
                expect(reply, 200, sale)
            self.check(key + " stale action replays its receipt but order replays latest status")

            # One refrigerated slot on C. A move and new bookings must share the same lock.
            possible = [(ACTIONS, action(key + "M", ref, 3, "move", 2, c))]
            possible += [(ORDERS, hold(key + "C" + str(i), 1, 1, leg(c, 2, 3))) for i in range(1, width)]
            path, _, _ = unique(possible, BUSY)
            outcomes["move" if path == ACTIONS else "new_order"] += 1
            self.check(key + " reassignment competes with new locks on a shorter interval")
            repeated(ACTIONS, action(key + "D", ref, sale["version"], "send", 2))
            repeated(ACTIONS, action(key + "L", ref, sale["version"], "receive", 2, cold=1), readers=True)
            self.check(key + " full loss releases future cargo and credits only future charges")
            for response in race(lambda _: self.client.post(ACTIONS, json=partial)):
                expect(response, 200, receipt)
            self.check(key + " a receipt can be retried even after full loss")
            # Two different requests with one key compete. One original must survive.
            options = [(ORDERS, hold(key, 1 + i, 0, leg(a, 1, 2))) for i in range(width)]
            _, chosen, order = unique(options)
            self.check(key + " the same order number cannot acquire two different routes or loads")
            verbs = ["pay" if i % 2 else "cancel" for i in range(width)]
            responses = race(lambda i: self.client.post(settle(key, verbs[i])))
            success = {verb for verb, response in zip(verbs, responses) if response.status_code == 200}
            require(len(success) == 1, "Collection and cancellation must be mutually exclusive")
            verb = success.pop()
            self.predict(settle(key, verb), None)
            for requested, response in zip(verbs, responses):
                if requested == verb:
                    expect(response, 200, order)
                else:
                    expect(response, 409)
            outcomes[verb] += 1
            self.post(ORDERS, chosen, 200, order)
            self.check(key + " collection and cancellation are mutually exclusive")
            self.reject(ORDERS, hold(key + "RE", 4, 0, leg(b, 1, 2)), BUSY)
            repeated(ORDERS, hold(key + "RE", 6, 0, leg(b, 4, 5)))
            self.check(key + " used capacity retained and released capacity can be filled exactly once")

        return dict(batches=batches, clients=width, waves=waves, requests=waves * width, outcomes=dict(outcomes))


def verify_application(client, recreate, root):
    checks = DispatchChecks(client)
    checks.check("empty desk before the first browser visit")
    checks.browser(root)
    print("Browser dispatches and independent route/fee calculations passed", flush=True)
    checks.functional(recreate)
    print("Dispatch ledger, strict inputs, capacity and loss recovery passed", flush=True)
    races = checks.contention()
    recreate()
    checks.allocations("second API replacement preserves all receipts and every remaining route")
    checks.post(ACTIONS, action("K", "X", 5, "receive", 2, dry=1, cold=1), 200,
                next(item for item in checks.expected["actions"] if item["ref"] == "K"))
    checks.reject(ORDERS, hold("CLASH", 1, 0, leg("X", 4, 5)), BUSY)
    checks.check("restart preserves idempotence and used capacity")
    print("Dispatch races passed:", races, flush=True)
    return checks.passed, races


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "dispatch")
    check_browser_origin(evidence, DISPATCH)
    with deployment(root, "dispatch", data) as (client, recreate):
        checks, races = verify_application(client, recreate, root)
    digest = write_bundle(root, data, "dispatch")
    evidence.update(independent_tests=len(checks), dispatch_checks=checks, browser_verified=True,
                    concurrent_dispatch=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks. Portable Compose ZIP: {root / 'dispatch-compose.zip'}")


if __name__ == "__main__":
    main()
