"""Independent freight acceptance. No model, application code or Docker is needed."""
from copy import deepcopy
import json
from pathlib import Path
import re

import pytest


@pytest.fixture
def freight(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import verify_dispatch
    return verify_dispatch


@pytest.fixture
def desk(freight):
    check = freight.DispatchChecks(None)
    for item in [freight.truck("A", 10), freight.truck("B", 8, 4, 140), freight.truck("C", 8, 2, 80)]:
        check.predict(freight.TRUCKS, item)
    check.predict(freight.ORDERS, freight.hold("O1", 3, 2, freight.leg("A", 1, 2),
                                              freight.leg("B", 2, 4), freight.leg("A", 4, 5)))
    check.predict(freight.settle("O1"), None)
    for i, (kind, leg, target, dry, cold) in enumerate([
        ("move", 2, "C", 0, 0), ("move", 3, "B", 0, 0), ("send", 1, "", 0, 0),
        ("receive", 1, "", 1, 1), ("send", 2, "", 0, 0), ("receive", 2, "", 0, 1),
        ("send", 3, "", 0, 0), ("receive", 3, "", 0, 0),
    ], 1):
        check.predict(freight.ACTIONS, freight.action(f"R{i}", "O1", i, kind, leg, target, dry, cold))
    return check.expected


def test_template_walkthrough_uses_the_right_leg_version_and_delta_for_every_request(desk):
    path = Path(__file__).resolve().parents[2] / "frontend/src/templates/dispatch.json"
    brief = "\n".join(json.loads(path.read_text())["requirement"])
    rows = re.findall(r"(\d+),(move|send|receive),(\d+),(-?\d+)", brief)
    assert [(int(v), kind, int(leg), int(delta)) for v, kind, leg, delta in rows] == [
        (a["version"], a["kind"], a["leg"], a["delta"]) for a in reversed(desk["actions"])
    ]


def test_final_totals_and_original_route_are_independent(freight, desk):
    actual = freight.validate_desk(deepcopy(desk))
    row = actual["orders"][0]
    assert [row[k] for k in ("version", "charged", "refunded", "net", "status")] == [9, 3640, 2020, 1620, "delivered"]
    assert [s["truck"] for s in row["legs"]] == ["A", "B", "A"]
    assert [s["truck"] for s in row["segments"]] == ["A", "C", "B"]
    assert [s["fee"] for s in row["segments"]] == [700, 640, 280]
    assert [a["delta"] for a in reversed(actual["actions"])] == [-840, 280, 0, -900, 0, -280, 0, 0]
    lanes = freight.capacities(actual)
    assert freight.space(lanes, "B", 4, 5) == dict(free=6, cold_free=4)
    assert freight.space(lanes, "C", 2, 4) == dict(free=5, cold_free=1)


@pytest.mark.parametrize("name,field,value", [
    ("trucks", "code", "C\n"), ("trucks", "cold_limit", True), ("trucks", "capacity", 8.0),
    ("orders", "net", 1620.0), ("orders", "version", 8), ("orders", "charged", 3641),
    ("orders", "refunded", 2021), ("orders", "status", "lost"), ("orders", "cold", "2"),
    ("actions", "version", 7), ("actions", "leg", True), ("actions", "order", "NO"),
    ("actions", "kind", "send"), ("actions", "lost_dry", 3), ("actions", "lost_cold", False),
    ("actions", "truck", "A"), ("actions", "delta", 0.0), ("actions", "ref", "R1"),
    ("segments", "state", "released"), ("segments", "dry", 2), ("segments", "fee", 701),
    ("legs", "start", 2), ("legs", "truck", "X"), ("legs", "end", 3),
])
def test_reject_mutated_fields(freight, desk, name, field, value):
    (desk if name in desk else desk["orders"][0])[name][0][field] = value
    with pytest.raises(AssertionError):
        freight.validate_desk(desk)


def test_reject_missing_or_reordered_receipts(freight, desk):
    for rows in [desk["actions"][1:], desk["actions"][::-1], [*desk["actions"], desk["actions"][0]]]:
        with pytest.raises(AssertionError):
            freight.validate_desk(dict(desk, actions=rows))


@pytest.mark.parametrize("cold,capacity", [(0, 1), (1, 4)])
def test_replay_must_not_temporarily_overbook_then_hide_it_with_a_move(freight, cold, capacity):
    check = freight.DispatchChecks(None)
    for code in "AB":
        check.predict(freight.TRUCKS, freight.truck(code, capacity, 1))
    for ref in ("OLD", "NEW"):
        check.predict(freight.ORDERS, freight.hold(ref, 1 - cold, cold, freight.leg("A", 1, 4)))
        check.predict(freight.settle(ref), None)
    check.predict(freight.ACTIONS, freight.action("MOVE", "NEW", 1, "move", 1, "B"))
    with pytest.raises(AssertionError, match="No legal order"):
        freight.validate_desk(check.expected)
    # If the order that moved was booked first, its move could have made room.
    check.expected["orders"].reverse()
    assert freight.validate_desk(check.expected) == check.expected


def test_cancelled_order_still_needed_a_free_slot_when_it_was_created(freight):
    check = freight.DispatchChecks(None)
    check.predict(freight.TRUCKS, freight.truck("A", 1, 0))
    for ref in ("OLD", "NEW"):
        check.predict(freight.ORDERS, freight.hold(ref, 1, 0, freight.leg("A", 1, 4)))
    check.predict(freight.settle("NEW", "cancel"), None)
    with pytest.raises(AssertionError, match="No legal order"):
        freight.validate_desk(check.expected)
    check.expected["orders"].reverse()
    assert freight.validate_desk(check.expected) == check.expected
