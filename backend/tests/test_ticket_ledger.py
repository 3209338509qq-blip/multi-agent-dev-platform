"""Audit ticket snapshots against hand-calculated examples and a small theatre."""
from copy import deepcopy
from itertools import permutations, product
from pathlib import Path

import pytest


@pytest.fixture
def validate(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from ticket_ledger import validate_desk
    return validate_desk


@pytest.fixture
def desk():
    # Newest first. The same seat can be occupied at different shows. In S,
    # a second ticket moves into the first ticket's refunded seat and enters.
    return dict(
        shows=[dict(code="T", base=17), dict(code="S", base=1000)],
        orders=[
            dict(ref="H", show="T", seats=["A1"], status="held", charged=0, refunded=0, net=0,
                 tickets=[dict(seat="A1", price=51, state="locked")]),
            dict(ref="S", show="S", seats=["A1", "C1"], status="paid", charged=6000, refunded=3000, net=3000,
                 tickets=[dict(seat="A1", price=3000, state="refunded"),
                          dict(seat="A1", price=3000, state="used")]),
        ],
        actions=[
            dict(ref="G", order="S", kind="check", seat="A1", target="", delta=0),
            dict(ref="M", order="S", kind="move", seat="C1", target="A1", delta=2000),
            dict(ref="S", order="S", kind="refund", seat="A1", target="", delta=-3000),
        ],
    )


def test_refunded_seat_can_be_reused_by_same_order_and_checked_once(validate, desk):
    original = deepcopy(desk)
    assert validate(desk) == validate(desk) == original
    assert desk == original
    # A replay must not append a second copy, even under a fresh action ID.
    for ref in ("G", "NEXT"):
        with pytest.raises(AssertionError):
            validate(dict(desk, actions=[dict(desk["actions"][0], ref=ref), *desk["actions"]]))
    desk["orders"][0].update(show="S", tickets=[dict(seat="A1", price=3000, state="locked")])
    with pytest.raises(AssertionError):
        validate(desk)


def test_final_balance_cannot_hide_a_move_before_release(validate, desk):
    # Even the net and both ticket prices agree if we swap the timestamps.
    # But the destination was still in use when the move happened.
    desk["actions"][1], desk["actions"][2] = desk["actions"][2], desk["actions"][1]
    with pytest.raises(AssertionError):
        validate(desk)


def test_exchange_and_other_order_refund_need_a_legal_interleaving(validate):
    # Seat C1 finishes occupied by order 0. Order 1 can only have taken
    # and refunded C1 before the move, regardless of when it was created.
    cases = dict(snapshots(("A1", "C1"), ("moved", "refunded")))
    assert validate(cases[1, 0]) == cases[1, 0]
    with pytest.raises(AssertionError):
        validate(cases[0, 1])


def test_upgrade_downgrade_refund_and_check_in_original_position_order(validate, desk):
    sale = desk["orders"][1]
    sale["tickets"][0].update(seat="B1", price=2000)
    desk["actions"][2:] = [
        dict(ref="R", order="S", kind="refund", seat="B1", target="", delta=-2000),
        dict(ref="D", order="S", kind="move", seat="A1", target="B1", delta=-1000),
    ]
    # The order now has a downgrade, a refund, an upgrade and a check-in.
    assert validate(desk) == desk
    sale.update(charged=4000, refunded=1000)  # Net still matches.
    with pytest.raises(AssertionError):
        validate(desk)
    sale.update(charged=6000, refunded=3000)
    sale["tickets"].reverse()
    with pytest.raises(AssertionError):
        validate(desk)


@pytest.mark.parametrize("table,index,change", [
    ("shows", 1, {"code": "S\n"}), ("shows", 0, {"base": True}), ("shows", 0, {"base": 17.0}),
    ("shows", 0, {"base": 0}), ("shows", 0, {"base": 1_000_001}),
    ("orders", 0, {"show": "MISSING"}), ("orders", 0, {"ref": "O" * 17}),
    ("orders", 0, {"seats": ["A1\n"]}), ("orders", 0, {"seats": ["A7"]}),
    ("orders", 0, {"seats": ["A1", "A1"]}), ("orders", 0, {"charged": False}),
    ("orders", 1, {"net": 3000.0}), ("orders", 1, {"seats": ["C1", "A1"]}),
    ("actions", 0, {"delta": False}), ("actions", 1, {"delta": "2000"}),
    ("actions", 0, {"kind": "refund"}), ("actions", 0, {"order": "H"}),
    ("actions", 0, {"target": "B1"}), ("actions", 1, {"target": "C1"}),
    ("actions", 2, {"seat": "A1 "}), ("actions", 2, {"order": None}),
])
def test_rejects_malformed_and_inconsistent_records(validate, desk, table, index, change):
    desk[table][index].update(change)
    with pytest.raises(AssertionError):
        validate(desk)


PRICES = {"A1": 3, "C1": 1}
OTHER = {"A1": "C1", "C1": "A1"}


def reachable(seats):
    """Explore real operations in every order, without using the verifier's bitsets."""
    visited = set()

    def visit(states, history):
        if (states, history) in visited:
            return
        visited.add((states, history))
        occupied = {OTHER[seat] if state == "moved" else seat
                    for seat, state in zip(seats, states) if state in ("locked", "valid", "used", "moved")}
        if len(states) < len(seats) and seats[len(states)] not in occupied:
            visit((*states, "locked"), history)
        for i, state in enumerate(states):
            if state == "locked":
                for new in ("released", "valid"):
                    visit((*states[:i], new, *states[i + 1:]), history)
            elif state == "valid":
                for new in ("used", "refunded", "moved"):
                    if new != "moved" or OTHER[seats[i]] not in occupied:
                        visit((*states[:i], new, *states[i + 1:]), (*history, i))
            elif state == "moved":
                visit((*states[:i], "moved_refund", *states[i + 1:]), (*history, i))

    visit((), ())
    return visited


def snapshots(seats, states):
    """Construct locally consistent tickets, including globally impossible histories."""
    orders, histories = [], []
    for i, (original, state) in enumerate(zip(seats, states)):
        seat = OTHER[original] if state.startswith("moved") else original
        status = {"locked": "held", "released": "cancelled"}.get(state, "paid")
        current = {"moved": "valid", "moved_refund": "refunded"}.get(state, state)
        ticket = dict(seat=seat, price=PRICES[seat], state=current)
        net = PRICES[seat] if current in ("valid", "used") else 0
        charged = max(PRICES[original], PRICES[seat]) if status == "paid" else 0
        orders.append(dict(ref=str(i), show="S", seats=[original], status=status, tickets=[ticket],
                           charged=charged, refunded=charged - net, net=net))
        events = []
        if seat != original:
            events.append(dict(kind="move", seat=original, target=seat, delta=PRICES[seat] - PRICES[original]))
        if current == "refunded":
            events.append(dict(kind="refund", seat=seat, target="", delta=-PRICES[seat]))
        if current == "used":
            events.append(dict(kind="check", seat=seat, target="", delta=0))
        histories.append(events)

    # Enumerate every ordering of action owners. Each owner's own actions keep
    # their relative order, but the desk omits their interleaving with locks.
    owners = [i for i, events in enumerate(histories) for _ in events]
    for history in set(permutations(owners)):
        actions = [dict(ref=f"T{j}", order=str(i), **histories[i][history[:j].count(i)])
                   for j, i in enumerate(history)]
        yield history, dict(shows=[dict(code="S", base=1)], orders=orders[::-1], actions=actions[::-1])


def test_three_orders_on_two_seats_match_exhaustive_replay(validate):
    accepted = rejected = 0
    for seats in product(PRICES, repeat=3):
        valid = reachable(seats)
        for states in product(("locked", "released", "valid", "used", "refunded", "moved", "moved_refund"), repeat=3):
            for history, desk in snapshots(seats, states):
                try:
                    checked = validate(desk)
                except AssertionError:
                    assert (states, history) not in valid, desk
                    rejected += 1
                else:
                    assert (states, history) in valid and checked == desk, desk
                    accepted += 1
    assert (accepted, rejected) == (1110, 9762)
