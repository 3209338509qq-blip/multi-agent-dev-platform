"""Exercise a fresh order application via its public gateway, without using its own tests."""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess

from delivery_bundle import write_bundle
from delivery_stack import ROOT, check_browser_origin, deployment, read_delivery, together
from live_delivery import FULFILLMENT

STOCK, ORDERS, RECEIPTS, RETURNS = "/api/stock", "/api/orders", "/api/receipts", "/api/returns"


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def matches(actual, expected):
    """Check contract fields, preserving array order and distinguishing bool, float and int."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return all(k in actual and matches(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(matches(x, y) for x, y in zip(actual, expected))
    return actual == expected


def by(rows, key):
    require(isinstance(rows, list), f"Expected a list indexed by {key}")
    index = {}
    for row in rows:
        identifier = row.get(key) if isinstance(row, dict) else None
        require(isinstance(identifier, str) and re.fullmatch(r"[A-Z0-9]{1,16}", identifier)
                and identifier not in index, f"Invalid or duplicate {key}")
        index[identifier] = row
    return index


@dataclass
class State:
    stock: dict
    orders: list
    returns: list


def validate_state(stock, orders, returns):
    """Reconcile all three ledgers, including unrelated orders created through the UI."""
    balances = {}
    for sku, row in by(stock, "sku").items():
        hand, held = row.get("on_hand"), row.get("reserved")
        require(type(hand) is int and type(held) is int and 0 <= held <= hand and
                matches(row.get("available"), hand - held), f"Invalid balance for {sku}")
        balances[sku] = hand, held
    order_index = by(orders, "ref")
    refunds = Counter()
    for row in by(returns, "ref").values():
        ref, sku, qty = row.get("order"), row.get("sku"), row.get("qty")
        require(isinstance(ref, str) and ref in order_index and isinstance(sku, str)
                and type(qty) is int and 1 <= qty <= 1000, "Invalid return entry")
        refunds[ref, sku] += qty
    reservations = Counter()
    for ref, order in order_index.items():
        status = order.get("status")
        lines = by(order.get("items"), "sku")
        require(1 <= len(lines) <= 8, f"Invalid item count for {ref}")
        total = returned = 0
        for sku, line in lines.items():
            qty, done = line.get("qty"), line.get("returned")
            require(sku in balances and type(qty) is int and type(done) is int and
                    0 <= done <= qty <= 1000 and qty > 0 and done == refunds.pop((ref, sku), 0),
                    f"Order and return ledger disagree for {ref}/{sku}")
            if status == "pending":
                reservations[sku] += qty
            total += qty
            returned += done
        valid = (status == ("returned" if total == returned else "partial")) if returned else (
            status in ("pending", "cancelled", "shipped"))
        require(valid, f"Incorrect order status for {ref}")
    require(not refunds, "Return references an unrelated SKU")
    require(all(held == reservations[sku] for sku, (_, held) in balances.items()),
            "Reserved stock does not equal pending orders")
    return State(balances, orders, returns)


def order(ref, *items):
    return {"ref": ref, "items": [{"sku": sku, "qty": qty} for sku, qty in items]}


def current(spec, status="pending", **returned):
    return dict(spec, status=status,
                items=[dict(line, returned=returned.get(line["sku"], 0)) for line in spec["items"]])


class FulfillmentChecks:
    def __init__(self, client):
        self.client = client
        self.passed = []

    def check(self, name, ok):
        require(ok, name)
        self.passed.append(name)

    def state(self):
        return validate_state(*(self.client.get(path).raise_for_status().json() for path in (STOCK, ORDERS, RETURNS)))

    def post(self, path, body, code, expected=None):
        response = self.client.post(path, json=body) if body is not None else self.client.post(path)
        require(response.status_code == code, f"POST {path} expected {code}, got {response.status_code}")
        if expected is not None:
            require(matches(response.json(), expected), f"POST {path} returned unexpected fields")

    def functional(self, recreate):
        a, b = {"ref": "A1", "sku": "A", "qty": 6}, {"ref": "B1", "sku": "B", "qty": 4}
        cart = order("A1", ("A", 6), ("B", 3))
        refund = {"ref": "A1", "order": "A1", "sku": "A", "qty": 2}
        ship = ORDERS + "/A1/ship"
        cancel = ORDERS + "/A1/cancel"
        self.check("empty application", self.state() == State({}, [], []))
        for value in (True, 1.0, "2", 0, -1, 1001, None):
            self.post(RECEIPTS, dict(a, qty=value), 422)
            self.post(ORDERS, order("X", ("A", value)), 422)
            self.post(RETURNS, dict(refund, qty=value), 422)
            self.check(f"strict qty {value!r}", self.state() == State({}, [], []))
        for invalid in ("", "bad", "A B", "X"*17, "A\n"):
            self.post(RECEIPTS, dict(a, ref=invalid), 422)
            self.post(ORDERS, order("X", (invalid, 1)), 422)
            self.post(RETURNS, dict(refund, order=invalid), 422)
            self.check(f"strict identifiers {invalid!r}", self.state() == State({}, [], []))
        for items in ([], [("A", 1), ("A", 1)], [(str(i), 1) for i in range(9)]):
            self.post(ORDERS, order("A1", *items), 422)
            self.check(f"invalid cart length {len(items)} or duplicate", self.state() == State({}, [], []))
        for action in ("ship", "cancel"):
            self.post(ORDERS + "/UNKNOWN/" + action, None, 404)
        self.post(RETURNS, refund, 404)
        self.post(RECEIPTS, a, 201, a)
        extra = dict(a, ref="A2", qty=4)
        self.post(RECEIPTS, extra, 201, extra)
        self.post(RECEIPTS, a, 200, a)
        self.check("distinct receipts accumulate; old replay does not", self.state() == State({"A": (10, 0)}, [], []))
        self.post(RECEIPTS, dict(a, qty=1), 409)
        self.post(ORDERS, cart, 409, {"detail": "可用库存不足"})
        self.check("missing second SKU rolls back first", self.state() == State({"A": (10, 0)}, [], []))
        self.post(RECEIPTS, b, 201, b)
        self.post(ORDERS, order("A1", ("A", 6), ("B", 5)), 409, {"detail": "可用库存不足"})
        self.check("shortage leaves no reservation or order",
                   self.state() == State({"A": (10, 0), "B": (4, 0)}, [], []))
        pending = current(cart)
        self.post(ORDERS, cart, 201, pending)
        self.post(ORDERS, cart, 200, pending)
        self.post(ORDERS, order("A1", ("B", 3), ("A", 6)), 409)
        self.post(ORDERS, order("A1", ("A", 5), ("B", 3)), 409)
        self.post(RETURNS, refund, 409)
        other = order("KEEP", ("B", 1), ("A", 4))
        self.post(ORDERS, other, 201, current(other))
        self.post(ORDERS, order("NO", ("B", 1)), 409, {"detail": "可用库存不足"})
        reserved = State({"A": (10, 10), "B": (4, 4)}, [current(other), pending], [])
        self.check("shared stock fully reserved by two orders", self.state() == reserved)
        recreate()
        self.check("pending reservations persist across API rebuild", self.state() == reserved)

        shipped, cancelled = current(cart, "shipped"), current(other, "cancelled")
        self.post(ship, None, 200, shipped)
        self.post(ship, None, 200, shipped)
        self.post(cancel, None, 409)
        self.post(ORDERS, cart, 200, shipped)
        self.check("ship precisely one order without reordering",
                   self.state() == State({"A": (4, 4), "B": (1, 1)}, [current(other), shipped], []))
        for _ in range(2):
            self.post(ORDERS + "/KEEP/cancel", None, 200, cancelled)
        self.post(ORDERS + "/KEEP/ship", None, 409)
        self.post(RETURNS, dict(refund, order="KEEP"), 409)
        self.post(RETURNS, dict(refund, sku="Z"), 409)
        self.post(ORDERS, other, 200, cancelled)
        self.check("cancel only releases reserved quantities",
                   self.state() == State({"A": (4, 0), "B": (1, 0)}, [cancelled, shipped], []))
        self.post(RETURNS, refund, 201, refund)
        self.post(RETURNS, refund, 200, refund)
        self.post(RETURNS, dict(refund, qty=1), 409)
        self.post(RETURNS, dict(refund, ref="R2", qty=5), 409, {"detail": "超过可退数量"})
        partial = current(cart, "partial", A=2)
        self.post(ship, None, 200, partial)
        self.post(ORDERS, cart, 200, partial)
        self.check("duplicate and excessive returns leave partial balance unchanged",
                   self.state() == State({"A": (6, 0), "B": (1, 0)}, [cancelled, partial], [refund]))
        second, last = dict(refund, ref="R2", qty=4), dict(refund, ref="R3", sku="B", qty=3)
        self.post(RETURNS, second, 201, second)
        self.check("one line fully returned is still partial",
                   self.state() == State({"A": (10, 0), "B": (1, 0)},
                                         [cancelled, current(cart, "partial", A=6)], [second, refund]))
        self.post(RETURNS, last, 201, last)
        self.post(RETURNS, last, 200, last)
        self.post(RECEIPTS, a, 200, a)
        self.post(RETURNS, dict(last, ref="R4"), 409, {"detail": "超过可退数量"})
        self.post(cancel, None, 409)
        full = current(cart, "returned", A=6, B=3)
        self.post(ship, None, 200, full)
        self.post(ORDERS, cart, 200, full)
        self.check("full return restores exact stock and history",
                   self.state() == State({"A": (10, 0), "B": (4, 0)}, [cancelled, full], [last, second, refund]))
        skus = ["Z" * 15 + str(i) for i in range(8)]
        large = order("L" * 16, *((sku, 1000) for sku in skus))
        before = self.state()
        for sku in skus:
            doc = {"ref": sku, "sku": sku, "qty": 1000}
            self.post(RECEIPTS, doc, 201, doc)
        self.post(ORDERS, large, 201, current(large))
        final = current(large, "shipped")
        self.post(ORDERS + "/" + large["ref"] + "/ship", None, 200, final)
        self.check("eight lines at upper bounds retain zero balances",
                   self.state() == State({**before.stock, **dict.fromkeys(skus, (0, 0))},
                                         [final, *before.orders], before.returns))

    def contention(self, batches=5):
        """Race replay, overlapping baskets, ship vs cancel, and two kinds of return."""
        requests = 0
        outcomes = Counter()

        def race(submit):
            nonlocal requests
            replies = together(8, submit)
            requests += len(replies)
            return replies

        def repeat(path, body, response):
            replies = race(lambda _: self.client.post(path, json=body))
            self.check(f"{tag} duplicate {path}", sorted(r.status_code for r in replies) == [200]*7 + [201]
                       and all(matches(r.json(), response) for r in replies))

        for batch in range(batches):
            tag = f"RACE{batch}"
            a, b = tag + "A", tag + "B"
            before = self.state()
            receipt = {"ref": tag, "sku": a, "qty": 12}
            repeat(RECEIPTS, receipt, receipt)
            self.post(RECEIPTS, {"ref": tag + "B", "sku": b, "qty": 5}, 201)
            first = order(tag, (a, 2), (b, 1))
            repeat(ORDERS, first, current(first))
            self.check(tag + " replay applies each line once",
                       self.state() == State({**before.stock, a: (12, 2), b: (5, 1)},
                                             [current(first), *before.orders], before.returns))
            # Distinct baskets list the same two products in opposite orders.
            # Four should win. No losing transaction may leave the first SKU held.
            lines = [(a, 2), (b, 1)]
            attempts = [order(tag + "O" + str(i), *(lines if i % 2 else lines[::-1])) for i in range(8)]
            replies = race(lambda i: self.client.post(ORDERS, json=attempts[i]))
            accepted = {spec["ref"]: current(spec) for spec, r in zip(attempts, replies) if r.status_code == 201}
            state = self.state()
            self.check(tag + " four complete baskets, four rejections",
                       sorted(r.status_code for r in replies) == [201]*4 + [409]*4
                       and all(matches(r.json(), current(spec) if r.status_code == 201 else
                                       {"detail": "可用库存不足"}) for spec, r in zip(attempts, replies))
                       and by(state.orders[:4], "ref") == accepted
                       and state.orders[4:] == [current(first), *before.orders]
                       and state.stock == {**before.stock, a: (12, 10), b: (5, 5)}
                       and state.returns == before.returns)

            actions = ["ship", "cancel"] * 4
            replies = race(lambda i: self.client.post(f"{ORDERS}/{tag}/{actions[i]}"))
            final = self.state()
            require(len(final.orders) == len(state.orders) and final.orders[4]["ref"] == tag,
                    f"{tag} lost or reordered terminal order")
            winner = final.orders[4]["status"]
            shipped = winner == "shipped"
            action = "ship" if shipped else "cancel"
            expected = current(first, winner)
            stock = {**before.stock, a: (10 if shipped else 12, 8), b: (4 if shipped else 5, 4)}
            self.check(tag + " ship and cancel are mutually exclusive",
                       winner in ("shipped", "cancelled") and
                       all(r.status_code == 200 and matches(r.json(), expected) if name == action else
                           r.status_code == 409 for name, r in zip(actions, replies))
                       and final == State(stock, [*state.orders[:4], expected, *before.orders], before.returns))
            outcomes[winner] += 1

            target = final.orders[0]
            ref = target["ref"]
            spec = next(item for item in attempts if item["ref"] == ref)
            self.post(f"{ORDERS}/{ref}/ship", None, 200, current(spec, "shipped"))
            documents = [{"ref": tag + "T" + str(i), "order": ref, "sku": a, "qty": 1} for i in range(8)]
            replies = race(lambda i: self.client.post(RETURNS, json=documents[i]))
            approved = {doc["ref"]: doc for doc, r in zip(documents, replies) if r.status_code == 201}
            partial = self.state()
            expected = current(spec, "partial", **{a: 2})
            self.check(tag + " exactly two units refunded; second SKU remains shipped",
                       sorted(r.status_code for r in replies) == [201]*2 + [409]*6
                       and all(matches(r.json(), doc if r.status_code == 201 else {"detail": "超过可退数量"})
                               for doc, r in zip(documents, replies))
                       and partial.orders == [expected, *final.orders[1:]]
                       and by(partial.returns[:2], "ref") == approved and partial.returns[2:] == before.returns
                       and partial.stock == {**stock, a: (stock[a][0], 6), b: (stock[b][0] - 1, 3)})
            last = {"ref": tag, "order": ref, "sku": b, "qty": 1}
            repeat(RETURNS, last, last)
            full = current(spec, "returned", **{a: 2, b: 1})
            self.check(tag + " final return replay only credits once",
                       self.state() == State({**stock, a: (stock[a][0], 6), b: (stock[b][0], 3)},
                                             [full, *final.orders[1:]], [last, *partial.returns]))
        return {"batches": batches, "requests": requests, "orders_accepted": batches * 4,
                "orders_rejected": batches * 4, "returns_accepted": batches * 2,
                "returns_rejected": batches * 6, "terminal_states": dict(outcomes)}


def verify_application(client, recreate, root):
    checks = FulfillmentChecks(client)
    checks.functional(recreate)
    print("Fulfillment business checks passed", flush=True)
    subprocess.run(["node", "frontend/scripts/check-fulfillment.mjs", str(root), str(client.base_url)],
                   cwd=ROOT, check=True, timeout=150)
    races = checks.contention()
    snapshot = checks.state()
    recreate()
    checks.check("stock, all orders and returns survive the second API rebuild", checks.state() == snapshot)
    print("Fulfillment races passed:", races, flush=True)
    return checks.passed, races


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    root = parser.parse_args().root.resolve(strict=True)
    evidence, data = read_delivery(root, "fulfillment")
    check_browser_origin(evidence, FULFILLMENT)
    with deployment(root, "fulfillment", data) as (client, recreate):
        checks, races = verify_application(client, recreate, root)
    digest = write_bundle(root, data, "fulfillment")
    evidence.update(independent_tests=len(checks), fulfillment_checks=checks, browser_verified=True,
                    concurrent_fulfillment=races, portable_sha256=digest)
    (root / "evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks. Portable Compose ZIP: {root / 'fulfillment-compose.zip'}")


if __name__ == "__main__":
    main()
