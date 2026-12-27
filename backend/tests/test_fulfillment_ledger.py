"""Offline fault injection for the independent fulfillment checks."""
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest


@pytest.fixture
def verifier(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import verify_fulfillment
    return verify_fulfillment


def balance(sku, hand, held):
    return dict(sku=sku, on_hand=hand, reserved=held, available=hand - held)


@pytest.fixture
def ledger():
    return dict(
        stock=[balance("A", 8, 4), balance("B", 2, 2), balance("Z", 0, 0)],
        orders=[
            dict(ref="SALE", status="partial", items=[
                dict(sku="A", qty=2, returned=2), dict(sku="B", qty=3, returned=0)]),
            dict(ref="OPEN", status="pending", items=[
                dict(sku="B", qty=2, returned=0), dict(sku="A", qty=3, returned=0)]),
            dict(ref="HOLD", status="pending", items=[dict(sku="A", qty=1, returned=0)]),
        ],
        returns=[dict(ref=ref, order="SALE", sku="A", qty=1) for ref in ("R2", "R1")],
    )


def test_partial_return_and_unrelated_reservations(verifier, ledger):
    # A has been returned in full, but the other line on the same order has not.
    state = verifier.validate_state(**ledger)
    assert state.stock == {"A": (8, 4), "B": (2, 2), "Z": (0, 0)}
    assert state.orders == ledger["orders"] and state.returns == ledger["returns"]
    sale = ledger["orders"][0]
    assert verifier.matches(dict(sale, extra=True), sale)
    assert not verifier.matches(dict(sale, items=sale["items"][::-1]), sale)
    assert not verifier.matches(dict(sale, items=sale["items"][:1]), sale)
    for invalid in (False, 0.0, "0", None):
        altered = dict(sale, items=[sale["items"][0], dict(sale["items"][1], returned=invalid)])
        assert not verifier.matches(altered, sale)


@pytest.mark.parametrize("path,value", [
    (("stock", 0, "on_hand"), 8.0),
    (("stock", 2, "reserved"), False),
    (("stock", 1, "available"), False),
    (("stock", 1, "available"), 1),
    (("stock", 0), balance("A", 3, 4)),  # Oversold, even though the balance equation holds.
    (("stock", 0), balance("A", 8, 3)),  # Valid in isolation but ignores HOLD.
    (("stock", 2, "sku"), "A"),
    (("stock", 2, "sku"), "bad"),
    (("stock", 2, "sku"), "X" * 17),
    (("orders", 2, "ref"), "OPEN"),
    (("orders", 2, "ref"), "HOLD\n"),
    (("orders", 0, "items"), []),
    (("orders", 0, "items", 1, "sku"), "A"),
    (("orders", 0, "items", 1, "sku"), "UNKNOWN"),
    (("orders", 0, "items", 1, "qty"), 1001),
    (("orders", 0, "items", 1, "qty"), 0),
    (("orders", 0, "items", 1, "returned"), -1),
    (("orders", 2, "items", 0, "qty"), True),
    (("orders", 0, "items", 1, "returned"), 0.0),
    (("orders", 0, "items", 0, "qty"), 1),  # Both ledgers report two returns for one unit.
    (("orders", 0, "status"), "returned"),
    (("orders", 0, "status"), "cancelled"),
    (("orders", 0, "status"), "shipped"),
    (("orders", 0, "status"), "pending"),
    (("orders", 2, "status"), "partial"),
    (("returns", 0, "ref"), "R1"),
    (("returns", 0, "ref"), "R 2"),
    (("returns", 0, "order"), "HOLD"),
    (("returns", 0, "order"), "UNKNOWN"),
    (("returns", 0, "qty"), 1.0),
    (("returns", 0, "qty"), True),
    (("returns", 0, "qty"), "1"),
    (("returns", 0, "sku"), "B"),
])
def test_bad_ledger_rejected(verifier, ledger, path, value):
    parent = ledger
    for part in path[:-1]:
        parent = parent[part]
    parent[path[-1]] = value
    with pytest.raises(AssertionError):
        verifier.validate_state(**ledger)


def test_extraneous_return_for_a_real_but_unordered_sku(verifier, ledger):
    ledger["returns"].append(dict(ref="EXTRA", order="SALE", sku="Z", qty=1))
    with pytest.raises(AssertionError, match="unrelated SKU"):
        verifier.validate_state(**ledger)


@pytest.mark.parametrize("incorrect_total", [4, 6, 16])
def test_distinct_receipts_accumulate_and_replays_are_noops(verifier, incorrect_total):
    # Last write wins, the second receipt is lost, or the first receipt is applied twice.
    receipts = []

    def post(path, body, code, expected=None):
        if path == verifier.RECEIPTS and code in (200, 201):
            receipts.append((code, body["ref"], body["sku"], body["qty"]))

    checks = verifier.FulfillmentChecks(None)
    checks.post = post
    checks.state = lambda: verifier.State({"A": (incorrect_total, 0)} if receipts else {}, [], [])
    with pytest.raises(AssertionError, match="distinct receipts accumulate"):
        checks.functional(lambda: pytest.fail("Faulty balance should stop the check before restart"))
    assert receipts == [(201, "A1", "A", 6), (201, "A2", "A", 4), (200, "A1", "A", 6)]


@pytest.mark.parametrize("outcome,fault,error", [
    ("shipped", None, None), ("cancelled", None, None),
    ("shipped", "wrong_winning_order", "four complete baskets"),
    ("shipped", "reordered_items", "four complete baskets"),
    ("cancelled", "missing_terminal", "lost or reordered terminal order"),
    ("shipped", "reordered_terminal", "lost or reordered terminal order"),
    ("shipped", "wrong_terminal_reply", "ship and cancel"),
    ("cancelled", "unrelated_order", "ship and cancel"),
    ("shipped", "unrelated_stock", "exactly two units refunded"),
    ("cancelled", "wrong_return_ref", "exactly two units refunded"),
    ("shipped", "repeated_return_created", "duplicate /api/returns"),
    ("cancelled", "double_credit", "final return replay"),
])
def test_contention_validates_every_ledger_and_response(verifier, monkeypatch, outcome, fault, error):
    # Six observed snapshots, independent of request submission order. Avoid
    # reimplementing the fulfillment service or actually spawning any threads.
    tag, a, b = "RACE0", "RACE0A", "RACE0B"
    old = verifier.current(verifier.order("EXISTING", ("Z", 1)), "cancelled")
    first = verifier.current(verifier.order(tag, (a, 2), (b, 1)))
    lines = [(a, 2), (b, 1)]
    winners = [verifier.current(verifier.order(tag + "O" + str(i), *(lines if i % 2 else lines[::-1])))
               for i in (5, 2, 7, 0)]
    target = winners[0]
    finished = dict(first, status=outcome)
    hand = (10, 4) if outcome == "shipped" else (12, 5)
    returned = [dict(ref=tag + "T" + str(i), order=target["ref"], sku=a, qty=1) for i in (6, 1)]
    last = dict(ref=tag, order=target["ref"], sku=b, qty=1)
    partial = verifier.current(target, "partial", **{a: 2})
    full = verifier.current(target, "returned", **{a: 2, b: 1})
    tail = [*winners[1:], finished, old]
    stages = [
        verifier.State({"Z": (3, 0)}, [old], []),
        verifier.State({"Z": (3, 0), a: (12, 2), b: (5, 1)}, [first, old], []),
        verifier.State({"Z": (3, 0), a: (12, 10), b: (5, 5)}, [*winners, first, old], []),
        verifier.State({"Z": (3, 0), a: (hand[0], 8), b: (hand[1], 4)}, [target, *tail], []),
        verifier.State({"Z": (3, 0), a: (hand[0], 6), b: (hand[1] - 1, 3)}, [partial, *tail], [*returned]),
        verifier.State({"Z": (3, 0), a: (hand[0], 6), b: (hand[1], 3)}, [full, *tail], [last, *returned]),
    ]
    if fault == "wrong_winning_order":
        stages[2].orders[0] = dict(target, ref="WRONG")
    if fault == "reordered_items":
        stages[2].orders[0] = dict(target, items=target["items"][::-1])
    if fault == "missing_terminal":
        stages[3].orders = winners[:]
    if fault == "reordered_terminal":
        stages[3].orders[4:] = [old, finished]
    if fault == "unrelated_order":
        stages[3].orders[-1] = dict(old, status="shipped")
    if fault == "unrelated_stock":
        stages[4].stock["Z"] = (4, 0)
    if fault == "wrong_return_ref":
        stages[4].returns[0] = dict(returned[0], ref="WRONG")
    if fault == "double_credit":
        stages[5].stock[b] = (hand[1] + 1, 3)

    seen = set()

    def submit(path, json=None):
        if json is None:
            if path == f"/api/orders/{target['ref']}/ship":
                return httpx.Response(200, json=dict(target, status="shipped"))
            success = path.endswith("/ship") == (outcome == "shipped")
            if fault == "wrong_terminal_reply":
                success = not success
            return httpx.Response(200 if success else 409, json=finished)
        if path == "/api/orders" and json["ref"] != tag:
            if json["ref"] not in {row["ref"] for row in winners}:
                return httpx.Response(409, json={"detail": "可用库存不足"})
        if path == "/api/returns" and json["ref"] != tag:
            if json["ref"] not in {row["ref"] for row in returned}:
                return httpx.Response(409, json={"detail": "超过可退数量"})
        key = (path, json["ref"])
        status = 200 if key in seen else 201
        seen.add(key)
        if fault == "repeated_return_created" and path == "/api/returns":
            status = 201
        return httpx.Response(status, json=verifier.current(json) if path == "/api/orders" else json)

    monkeypatch.setattr(verifier, "together", lambda count, send: [send(i) for i in range(count)])
    checks = verifier.FulfillmentChecks(Mock(post=submit))
    # Each snapshot is internally consistent. Only the relationship with the
    # corresponding requests or the previous snapshot exposes these faults.
    snapshots = [verifier.validate_state([balance(sku, *counts) for sku, counts in stage.stock.items()],
                                         stage.orders, stage.returns) for stage in stages]
    monkeypatch.setattr(checks, "state", Mock(side_effect=snapshots))
    if fault:
        with pytest.raises(AssertionError, match=error):
            checks.contention(batches=1)
    else:
        result = checks.contention(batches=1)
        assert result == {"batches": 1, "requests": 48, "orders_accepted": 4, "orders_rejected": 4,
                          "returns_accepted": 2, "returns_rejected": 6, "terminal_states": {outcome: 1}}
