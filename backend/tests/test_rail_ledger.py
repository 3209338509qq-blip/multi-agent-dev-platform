"""Independent examples and explicit event schedules for the rail desk."""
from copy import deepcopy
from itertools import permutations, product
import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def validate(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from rail_ledger import validate_desk
    return validate_desk


def segment(train, seat, start, end):
    return dict(train=train, seat=seat, start=start, end=end)


@pytest.fixture
def desk():
    # The template's example, with the last two legs refunded separately.
    # The train, order and first receipt deliberately share an identifier.
    return dict(
        trains=[dict(code="G2", rate=800), dict(code="G1", rate=500)],
        orders=[dict(
            ref="G1", status="paid", version=6, charged=3700, refunded=2100, net=1600,
            legs=[segment("G1", "B1", 1, 3), segment("G2", "A2", 3, 4), segment("G1", "B1", 4, 5)],
            tickets=[dict(segment("G2", "B3", 1, 3), price=1600, state="used"),
                     dict(segment("G1", "A1", 3, 4), price=1000, state="refunded"),
                     dict(segment("G1", "B1", 4, 5), price=500, state="refunded")],
        )],
        actions=[
            dict(ref="R2", order="G1", version=5, kind="refund", leg=2, train="", seat="", delta=-1000),
            dict(ref="R3", order="G1", version=4, kind="refund", leg=3, train="", seat="", delta=-500),
            dict(ref="B", order="G1", version=3, kind="board", leg=1, train="", seat="", delta=0),
            dict(ref="C", order="G1", version=2, kind="change", leg=1, train="G2", seat="B3", delta=600),
            dict(ref="G1", order="G1", version=1, kind="change", leg=2, train="G1", seat="A1", delta=-600),
        ],
    )


@pytest.mark.parametrize("loss", [None, "availability", "lock"])
def test_recreated_api_must_serve_and_enforce_the_same_seats(monkeypatch, desk, loss):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from verify_rail import BUSY, ORDERS, SEATS, RailChecks

    queries = set()

    def respond(request):
        path = request.url.path
        if path == "/api/desk":
            return httpx.Response(200, json=desk)
        if path == ORDERS:
            assert json.loads(request.content)["legs"] == [segment("G2", "B3", 2, 3)]
            return httpx.Response(201 if loss == "lock" else 409, json={"detail": BUSY})
        train = path.split("/")[-2]
        start, end = (int(request.url.params[key]) for key in ("start", "end"))
        queries.add((train, start, end))
        free = list(SEATS)
        # The used first ticket blocks B3 up to station 3. Its original seat,
        # as well as the two refunded legs on G1, must be available.
        if train == "G2" and start < 3 and not (loss == "availability" and (start, end) == (2, 5)):
            free.remove("B3")
        return httpx.Response(200, json=free)

    with httpx.Client(base_url="http://rail.test", transport=httpx.MockTransport(respond)) as client:
        checks = RailChecks(client)
        checks.expected = desk
        checks.check("unchanged ledger")
        if loss:
            with pytest.raises(AssertionError, match="expected"):
                checks.check_allocations("broken restart")
            assert checks.passed == ["unchanged ledger"]
        else:
            checks.check_allocations("restart")
            assert len(queries) == 20 and checks.passed[-1] == "restart"


def test_refund_only_remaining_valid_legs_and_reject_second_credit(validate, desk):
    original = deepcopy(desk)
    assert validate(desk) == validate(desk) == original
    assert desk == original
    sale = desk["orders"][0]
    # Re-credit the last leg in the earlier leg's receipt.
    sale.update(refunded=2600, net=1100)
    desk["actions"][0]["delta"] = -1500
    with pytest.raises(AssertionError):
        validate(desk)
    # Also reject a second explicit refund, even as a zero-value receipt
    # with a fresh ID, the next version and an otherwise correct balance.
    sale.update(version=7, refunded=2100, net=1600)
    desk["actions"][0]["delta"] = -1000
    desk["actions"].insert(0, dict(desk["actions"][1], ref="R4", version=6, delta=0))
    with pytest.raises(AssertionError):
        validate(desk)


def test_single_refund_releases_the_entire_suffix_but_used_ticket_still_blocks(validate, desk):
    desk["actions"][:2] = [dict(desk["actions"][0], version=4, delta=-1500)]
    desk["orders"][0]["version"] = 5
    # Reuse both refunded seats and the original first leg in one new lock.
    legs = [segment("G1", "B1", 1, 3), segment("G1", "A1", 3, 4), segment("G1", "B1", 4, 5)]
    tickets = [dict(leg, price=price, state="locked") for leg, price in zip(legs, [1000, 1000, 500])]
    desk["orders"].insert(0, dict(ref="H", status="held", version=0, charged=0, refunded=0, net=0,
                                  legs=legs, tickets=tickets))
    assert validate(desk) == desk
    legs[0].update(train="G2", seat="B3")
    tickets[0].update(train="G2", seat="B3", price=1600)
    with pytest.raises(AssertionError):
        validate(desk)


def test_adjacent_legs_same_resource_at_maximum_fare(validate):
    code = "X" * 16
    legs = [segment(code, "A3", 1, 3), segment(code, "A3", 3, 5)]
    tickets = [dict(leg, price=4_000_000, state="valid") for leg in legs]
    sale = dict(ref=code, legs=legs, tickets=tickets, status="paid", version=1,
                charged=8_000_000, refunded=0, net=8_000_000)
    snapshot = dict(trains=[dict(code=code, rate=1_000_000)], orders=[sale], actions=[])
    assert validate(snapshot) == snapshot


def test_later_boarding_before_first_leg_is_invalid_even_if_both_now_used(validate, desk):
    desk["actions"][:2] = [
        dict(desk["actions"][1], version=5),
        dict(desk["actions"][2], ref="B2", version=4, leg=2),
    ]
    desk["orders"][0]["tickets"][1]["state"] = "used"
    desk["orders"][0].update(refunded=1100, net=2600)
    assert validate(desk) == desk
    desk["actions"][1]["leg"], desk["actions"][2]["leg"] = 1, 2
    with pytest.raises(AssertionError):
        validate(desk)


def test_snapshot_cannot_reorder_independent_changes_or_forge_equal_gross_flows(validate, desk):
    sale = desk["orders"][0]
    sale.update(charged=3100, refunded=1500)  # Both net and current ticket prices still agree.
    with pytest.raises(AssertionError):
        validate(desk)
    sale.update(charged=3700, refunded=2100)
    desk["actions"][-2:] = reversed(desk["actions"][-2:])
    with pytest.raises(AssertionError):
        validate(desk)
    # Swapping both the operations and their versions is a valid alternative history.
    desk["actions"][-2]["version"], desk["actions"][-1]["version"] = 2, 1
    assert validate(desk) == desk


def test_change_back_to_original_train_and_refuse_another_identical_change(validate):
    leg = segment("G", "B2", 1, 5)
    sale = dict(ref="X", status="paid", version=3, charged=12, refunded=8, net=4, legs=[leg],
                tickets=[dict(leg, price=4, state="valid")])
    to_h = dict(ref="1", order="X", version=1, kind="change", leg=1, train="H", seat="B2", delta=8)
    to_g = dict(to_h, ref="2", version=2, train="G", delta=-8)
    snapshot = dict(trains=[dict(code="H", rate=3), dict(code="G", rate=1)],
                    orders=[sale], actions=[to_g, to_h])
    assert validate(snapshot) == snapshot
    sale["version"] = 4
    snapshot["actions"].insert(0, dict(to_g, ref="3", version=3, delta=0))
    with pytest.raises(AssertionError):
        validate(snapshot)


def test_history_must_allow_a_move_between_two_locks_and_wait_for_its_owner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from ledger_checks import feasible_history

    # The only successful schedule locks A, locks and cancels B, moves
    # A to B, then locks A again. Taking either queue greedily fails.
    a, b = 0b0011, 0b1100
    move = (1, b, a | b)
    assert feasible_history([(a, False), (b, True), (a, False)], [move])
    assert not feasible_history([(a, False), (a, False), (b, True)], [move])
    # A finishes free. Only the first order could have refunded
    # before the second order was created.
    holds = [(a, False), (a, False)]
    assert feasible_history(holds, [(1, 0, a), (2, 0, a)])
    assert not feasible_history(holds, [(2, 0, a), (1, 0, a)])


@pytest.mark.parametrize("path,change", [
    (("trains", 0), {"rate": 0}), (("trains", 0), {"rate": 1_000_001}),
    (("trains", 1), {"rate": 500.0}), (("trains", 0), {"code": "G1"}),
    (("orders", 0), {"legs": []}), (("orders", 0), {"version": 6.0}),
    (("orders", 0), {"net": "1600"}), (("orders", 0), {"status": "cancelled"}),
    (("orders", 0, "legs", 0), {"start": True}), (("orders", 0, "legs", 0), {"end": 3.0}),
    (("orders", 0, "legs", 0), {"train": []}), (("orders", 0, "legs", 0), {"seat": "B1\n"}),
    (("orders", 0, "legs", 1), {"start": 2}), (("orders", 0, "legs", 2), {"end": 6}),
    (("orders", 0, "tickets", 1), {"price": 0}), (("orders", 0, "tickets", 0), {"state": "valid"}),
    (("actions", 0), {"ref": "R3"}), (("actions", 0), {"ref": "A" * 17}),
    (("actions", 0), {"ref": "R2\n"}), (("actions", 0), {"order": {}}),
    (("actions", 0), {"leg": 0}), (("actions", 0), {"leg": 4}),
    (("actions", 0), {"seat": "B3"}), (("actions", 0), {"version": 4}),
    (("actions", 2), {"delta": False}), (("actions", 2), {"leg": True}),
    (("actions", 3), {"train": "G3"}), (("actions", 3), {"seat": "B4"}),
    (("actions", 4), {"version": True}), (("actions", 4), {"train": "G2", "seat": "A2"}),
])
def test_rejects_malformed_or_inconsistent_fields(validate, desk, path, change):
    row = desk
    for key in path:
        row = row[key]
    row.update(change)
    with pytest.raises(AssertionError):
        validate(desk)


def schedules(cancelled):
    # Uppercase means lock, lowercase means operate. X and Z are paid
    # immediately. Y is either held throughout or explicitly cancelled.
    for events in permutations("XYZxz" + ("y" if cancelled else "")):
        if tuple(e for e in events if e.isupper()) != ("X", "Y", "Z"):
            continue
        if all(events.index(e.upper()) < events.index(e) for e in events if e.islower()):
            yield events


def possible_receipts(events, initial, final):
    """Try every physical schedule with interval comparisons, including cancellation time."""
    possible = set()
    for schedule in events:
        active = {}
        for event in schedule:
            owner = event.upper()
            request = initial[owner] if event.isupper() else final[owner]
            if request is None:
                del active[owner]
                continue
            seat, start, end = request
            if any(other != owner and seat == taken and start < right and left < end
                   for other, (taken, left, right) in active.items()):
                break
            active[owner] = request
        else:
            possible.add(tuple(e.upper() for e in schedule if e in "xz"))
    return possible


def test_interval_histories_match_exhaustive_schedules(validate):
    accepted = rejected = 0
    for cancelled in (False, True):
        events = list(schedules(cancelled))
        for seats, middle, last, first_op, last_op in product(
            product(("B1", "B2"), repeat=3), [(1, 2), (2, 4), (3, 5)], [(1, 3), (2, 4), (3, 4)],
            ("board", "refund", "change"), ("board", "refund", "change"),
        ):
            initial = dict(X=(seats[0], 1, 3), Y=(seats[1], *middle), Z=(seats[2], *last))
            final, orders, receipts = dict(Y=None), [], {}
            for ref, op in (("X", first_op), ("Y", None), ("Z", last_op)):
                seat, start, end = initial[ref]
                leg = segment("G", seat, start, end)
                price = end - start
                if op:
                    target = ("B2" if seat == "B1" else "B1") if op == "change" else ""
                    status, version, charged = "paid", 2, price
                    state = {"board": "used", "refund": "refunded", "change": "valid"}[op]
                    receipts[ref] = dict(order=ref, ref=ref, leg=1, version=1, kind=op, seat=target,
                                         train="G" if target else "", delta=-price if op == "refund" else 0)
                    seat = target or seat
                    final[ref] = None if op == "refund" else (seat, start, end)
                else:
                    status, version, charged = ("cancelled" if cancelled else "held"), int(cancelled), 0
                    state = "released" if cancelled else "locked"
                ticket = dict(leg, seat=seat, price=price, state=state)
                refund = price if op == "refund" else 0
                orders.append(dict(ref=ref, status=status, legs=[leg], tickets=[ticket], version=version,
                                   charged=charged, refunded=refund, net=charged - refund))
            legal = possible_receipts(events, initial, final)
            for history in permutations("XZ"):
                snapshot = dict(trains=[dict(code="G", rate=1)], orders=orders[::-1],
                                actions=[receipts[ref] for ref in reversed(history)])
                if history in legal:
                    assert validate(snapshot) == snapshot
                    accepted += 1
                else:
                    with pytest.raises(AssertionError, match="Impossible interleaving"):
                        validate(snapshot)
                    rejected += 1
    assert (accepted, rejected) == (934, 1658)
