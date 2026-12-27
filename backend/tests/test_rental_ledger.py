"""Independent desk snapshots and fault injection for the rental verifier."""
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def validate(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    from rental_ledger import validate_desk
    return validate_desk


@pytest.fixture
def desk():
    # Newest first. The first CAM contract spans leap day. Its CAM was
    # returned and reissued for the same dates, but the MIC is still out.
    return dict(
        assets=[dict(code="TRI", daily=1, deposit=1), dict(code="MIC", daily=13, deposit=83),
                dict(code="CAM", daily=219, deposit=1001)],
        rentals=[
            dict(ref="NEXT", start="2028-03-02", end="2028-03-03", codes=["MIC"], status="booked",
                 fee=13, deposit=83, held=0, damage=0, refund=0),
            dict(ref="REUSE", start="2028-02-29", end="2028-03-01", codes=["CAM"], status="active",
                 fee=219, deposit=1001, held=1001, damage=0, refund=0),
            dict(ref="CAM", start="2028-02-28", end="2028-03-02", codes=["MIC", "CAM"], status="partial",
                 fee=696, deposit=1084, held=83, damage=1, refund=1000),
            dict(ref="VOID", start="2028-02-29", end="2028-03-01", codes=["MIC"], status="cancelled",
                 fee=13, deposit=83, held=0, damage=0, refund=0),
            dict(ref="OLD", start="2028-02-29", end="2028-03-01", codes=["CAM"], status="closed",
                 fee=219, deposit=1001, held=0, damage=1001, refund=0),
        ],
        returns=[
            dict(ref="CAM", rental="CAM", code="CAM", damage=1, refund=1000),
            dict(ref="FULL", rental="OLD", code="CAM", damage=1001, refund=0),
        ],
    )


def test_released_devices_can_be_rebooked_and_adjacent_periods_are_allowed(validate, desk):
    before = deepcopy(desk)
    assert validate(desk) == before
    assert desk == before
    # Finish returning the first contract, leaving the newer camera rental open.
    desk["returns"].insert(0, dict(ref="LAST", rental="CAM", code="MIC", damage=0, refund=83))
    desk["rentals"][2].update(status="closed", held=0, refund=1083)
    desk["rentals"][0].update(status="active", held=83)
    validate(desk)


def test_rescheduling_requires_release_before_any_return_of_the_new_rental(validate, desk):
    desk["returns"].reverse()
    with pytest.raises(AssertionError, match="precedes possible booking"):
        validate(desk)
    # Even returning an unrelated device from that same booking requires
    # the original booking to have been possible for every device.
    desk["returns"].insert(0, dict(ref="MIC1", rental="CAM", code="MIC", damage=0, refund=83))
    desk["rentals"][2].update(status="closed", held=0, refund=1083)
    desk["returns"][1], desk["returns"][2] = desk["returns"][2], desk["returns"][1]
    validate(desk)
    desk["returns"] = [desk["returns"][1], desk["returns"][2], desk["returns"][0]]
    with pytest.raises(AssertionError, match="precedes possible booking"):
        validate(desk)


def test_returns_may_be_out_of_order_for_disjoint_bookings(validate, desk):
    desk["rentals"][-1].update(start="2028-02-27", end="2028-02-28")
    desk["returns"].reverse()
    validate(desk)


@pytest.mark.parametrize("order,possible", [
    ("AB", False), ("BA", True), ("ABC", False), ("ACB", True), ("BAC", True),
])
def test_custody_of_the_whole_order_at_its_first_return(validate, desk, order, possible):
    # CAM holds MIC at A until C. The adjacent NEXT may be picked up and
    # returned before A or after C, even when it was booked second.
    receipts = {
        "A": desk["returns"][0],
        "B": dict(ref="T2", rental="NEXT", code="MIC", damage=0, refund=83),
        "C": dict(ref="T3", rental="CAM", code="MIC", damage=0, refund=83),
    }
    desk["returns"] = [receipts[k] for k in reversed(order)] + [desk["returns"][-1]]
    desk["rentals"][0].update(status="closed", refund=83)
    if "C" in order:
        desk["rentals"][2].update(status="closed", held=0, refund=1083)
    # REUSE requires A before booking, so exclude it to isolate custody.
    del desk["rentals"][1]
    if possible:
        validate(desk)
    else:
        with pytest.raises(AssertionError, match="Overlapping possession"):
            validate(desk)


def test_nonoverlapping_dates_still_require_the_previous_physical_return(validate, desk):
    desk["rentals"][0].update(status="active", held=83)
    with pytest.raises(AssertionError, match="possession"):
        validate(desk)


@pytest.mark.parametrize("status", ["booked", "cancelled", "closed"])
def test_newer_contract_cannot_overlap_a_mic_that_was_never_released(validate, desk, status):
    # Even a subsequently cancelled or settled booking first had to be possible.
    desk["rentals"][0].update(start="2028-03-01", end="2028-03-02", status=status)
    if status == "closed":
        desk["rentals"][0]["refund"] = 83
        desk["returns"].insert(0, dict(ref="NEW", rental="NEXT", code="MIC", damage=0, refund=83))
    with pytest.raises(AssertionError, match="Overlapping bookings"):
        validate(desk)


@pytest.mark.parametrize("start,end,fee", [
    ("20280228", "2028-03-02", 696), ("2028-02-28", "2028-03-02T00:00:00", 696),
    ("2027-02-29", "2027-03-03", 464), (0, "1970-01-02", 232),
    ("2028-03-02", "2028-03-02", 0), ("2028-03-02", "2028-03-01", -232),
    ("2028-01-31", "2028-03-02", 7192),
])
def test_invalid_calendar_or_duration_rejected_even_if_quote_agrees(validate, desk, start, end, fee):
    desk["rentals"][2].update(start=start, end=end, fee=fee)
    with pytest.raises(AssertionError):
        validate(desk)


def test_six_devices_and_thirty_days_are_inclusive_limits(validate):
    codes = [str(i).zfill(16) for i in range(7)]
    rental = dict(ref="Z" * 16, start="2029-12-20", end="2030-01-19", codes=codes[:6],
                  status="booked", fee=180_000_000, deposit=6_000_000, held=0, damage=0, refund=0)
    desk = dict(assets=[dict(code=code, daily=1_000_000, deposit=1_000_000) for code in codes],
                rentals=[rental], returns=[])
    validate(desk)
    rental.update(codes=codes, fee=210_000_000, deposit=7_000_000)
    with pytest.raises(AssertionError):
        validate(desk)


@pytest.mark.parametrize("change", [
    dict(held=1001, refund=82), dict(damage=2, refund=999), dict(deposit=1085, held=84),
    dict(fee=232), dict(fee=696.0), dict(deposit=1084.0), dict(held="83"),
    dict(damage=True), dict(refund=1000.0), dict(status="closed"), dict(status="active"),
])
def test_recompute_each_total_instead_of_trusting_the_balance_equation(validate, desk, change):
    desk["rentals"][2].update(change)
    with pytest.raises(AssertionError):
        validate(desk)


@pytest.mark.parametrize("damage,refund", [(-1, 1002), (1002, -1), (True, 1000), (1.0, 1000),
                                           ("1", 1000), (1, 1000.0), (1, 999)])
def test_return_must_fit_the_individual_deposit_and_use_integer_cents(validate, desk, damage, refund):
    # Updating both sides defeats a verifier that merely compares the two records.
    desk["returns"][0].update(damage=damage, refund=refund)
    desk["rentals"][2].update(damage=damage, refund=refund)
    with pytest.raises(AssertionError):
        validate(desk)


@pytest.mark.parametrize("table,index,change", [
    ("assets", 0, dict(daily=True)), ("assets", 0, dict(daily=0)), ("assets", 0, dict(deposit=1.0)),
    ("assets", 0, dict(deposit=1_000_001)), ("assets", 0, dict(code="CAM")),
    ("assets", 0, dict(code="ＴＲＩ")), ("assets", 0, dict(code="TRI\n")),
    ("rentals", 0, dict(ref="CAM")), ("rentals", 0, dict(ref="bad")), ("rentals", 0, dict(ref="")),
    ("rentals", 0, dict(held=False)), ("rentals", 0, dict(status="partial")),
    ("rentals", 0, dict(codes=[])), ("rentals", 0, dict(codes=["UNKNOWN"])),
    ("rentals", 0, dict(codes=["MIC", "MIC"], fee=26, deposit=166)),
    ("returns", 0, dict(ref="FULL")), ("returns", 0, dict(ref="A" * 17)),
    ("returns", 0, dict(code="UNKNOWN")), ("returns", 0, dict(rental="MISSING")),
])
def test_malformed_or_unrelated_records_rejected(validate, desk, table, index, change):
    desk[table][index].update(change)
    with pytest.raises(AssertionError):
        validate(desk)


def test_second_receipt_for_same_device_on_same_contract_rejected(validate, desk):
    desk["returns"].insert(0, dict(desk["returns"][0], ref="DUPLICATE"))
    with pytest.raises(AssertionError, match="Duplicate"):
        validate(desk)


def test_unordered_device_cannot_be_returned_even_when_balances_still_match(validate, desk):
    # Replace a valid receipt with one for a different device of identical value.
    desk["assets"][0].update(daily=219, deposit=1001)
    desk["returns"][0]["code"] = "TRI"
    with pytest.raises(AssertionError, match="unrelated device"):
        validate(desk)


def test_missing_ledger_is_distinct_from_empty_ledger(validate):
    empty = dict(assets=[], rentals=[], returns=[])
    assert validate(empty) == empty
    for missing in empty:
        with pytest.raises(AssertionError):
            validate({key: values for key, values in empty.items() if key != missing})
