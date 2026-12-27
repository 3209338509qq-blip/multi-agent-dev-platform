"""Public HTTP checks for the standalone rental desk, using a new database per test."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

# The pytest console script may otherwise resolve the platform's installed app package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "desk.db"))


@pytest.fixture
def client():
    with TestClient(app) as session:
        yield session


def desk(client):
    response = client.get("/api/desk")
    assert response.status_code == 200
    return response.json()


def post(client, path, body=None, status=201, detail=None):
    response = client.post("/api/" + path, json=body)
    assert response.status_code == status, response.text
    if detail is not None:
        assert response.json()["detail"] == detail
    return response.json()


CAM = dict(code="CAM", daily=141, deposit=709)
MIC = dict(code="MIC", daily=56, deposit=47)
KIT = dict(ref="K", codes=["MIC", "CAM"], start="2031-01-31", end="2031-02-04")
SLIP = dict(ref="P", rental="K", code="MIC", damage=7)


@pytest.fixture
def catalog(client):
    for item in (CAM, MIC):
        assert post(client, "assets", item) == item
    return client


@pytest.fixture
def issued(catalog):
    post(catalog, "rentals", KIT)
    row = post(catalog, "rentals/K/pickup", status=200)
    assert (row["status"], row["held"]) == ("active", 756)
    return catalog


def test_empty_desk(client):
    assert desk(client) == {"assets": [], "rentals": [], "returns": []}


@pytest.mark.parametrize("value", [True, False, "7", 7.0, -1, 1_000_001, None])
def test_money_requires_json_integers_in_range(issued, value):
    before = desk(issued)
    for field in ("daily", "deposit"):
        post(issued, "assets", {**CAM, "code": "NEW", field: value}, 422)
    post(issued, "returns", dict(SLIP, damage=value), 422)
    assert desk(issued) == before


def test_asset_replay_cannot_change_historical_prices(issued):
    before = desk(issued)
    for field in ("daily", "deposit"):
        post(issued, "assets", {**CAM, field: 0}, 422)
        post(issued, "assets", {**CAM, field: 1}, 409)
    assert post(issued, "assets", CAM, 200) == CAM
    assert desk(issued) == before


@pytest.mark.parametrize("code", ["cam", "CAM ", "ＣＡＭ", "C\n", "0" * 17, 42])
def test_invalid_identifier_in_body(client, code):
    post(client, "assets", dict(CAM, code=code), 422)
    post(client, "rentals", dict(KIT, codes=[code]), 422)
    post(client, "rentals", dict(KIT, ref=code), 422)
    for field in ("code", "rental", "ref"):
        post(client, "returns", {**SLIP, field: code}, 422)


@pytest.mark.parametrize("verb", ["pickup", "cancel"])
def test_path_distinguishes_invalid_ref_from_missing_rental(client, verb):
    for ref in ("k", "A%20B", "K%0A", "X" * 17):
        post(client, f"rentals/{ref}/{verb}", status=422)
    post(client, "rentals/ABC123/" + verb, status=404)
    post(client, "returns", SLIP, 404)


@pytest.mark.parametrize(("start", "end"), [
    ("2100-02-29", "2100-03-01"), ("2031-01-31", "2031-02-29"),
    ("2031-2-01", "2031-02-03"), ("2031-W05-1", "2031-02-01"),
    ("20310131", "2031-02-01"), ("2031-01-31", "2031-02-01T00:00:00"),
    (0, "1970-01-02"), ("2031-02-01", "2031-02-01"),
    ("2031-02-02", "2031-02-01"), ("2031-01-31", "2031-03-03"),
])
def test_calendar_and_interval_validation(catalog, start, end):
    post(catalog, "rentals", dict(KIT, start=start, end=end), 422)
    assert desk(catalog)["rentals"] == []


@pytest.mark.parametrize("codes", [[], ["CAM", "CAM"], list("ABCDEFG"), "CAM", None])
def test_device_list_is_distinct_and_bounded(catalog, codes):
    post(catalog, "rentals", dict(KIT, codes=codes), 422)
    assert desk(catalog)["rentals"] == []


def test_quote_for_six_devices_across_leap_day(client):
    codes = [str(i).zfill(16) for i in range(6)]
    for code in codes:
        post(client, "assets", dict(code=code, daily=1_000_000, deposit=1))
    request = dict(ref="Q" * 16, codes=codes[::-1], start="2096-02-01", end="2096-03-02")
    assert post(client, "rentals", request) == dict(
        request, fee=180_000_000, deposit=6, held=0, damage=0, refund=0, status="booked")


def test_missing_or_reserved_device_rolls_back_whole_booking(catalog):
    before = desk(catalog)
    post(catalog, "rentals", dict(KIT, codes=["MIC", "UNKNOWN"]), 404)
    assert desk(catalog) == before
    post(catalog, "rentals", dict(KIT, ref="OTHER", codes=["CAM"]))
    before = desk(catalog)
    post(catalog, "rentals", KIT, 409, "档期冲突")
    assert desk(catalog) == before
    post(catalog, "rentals", dict(KIT, codes=["MIC"]))


def test_cancellation_is_final_and_preserves_original_request(catalog):
    booked = post(catalog, "rentals", KIT)
    post(catalog, "returns", SLIP, 409)
    cancelled = dict(booked, status="cancelled")
    for _ in range(2):
        assert post(catalog, "rentals/K/cancel", status=200) == cancelled
    post(catalog, "rentals/K/pickup", status=409)
    post(catalog, "returns", SLIP, 409)
    replacement = post(catalog, "rentals", dict(KIT, ref="B"))
    assert post(catalog, "rentals", KIT, 200) == cancelled
    post(catalog, "rentals", dict(KIT, codes=KIT["codes"][::-1]), 409)
    post(catalog, "rentals", dict(KIT, end="2031-02-05"), 409)
    assert desk(catalog)["rentals"] == [replacement, cancelled]


def test_booking_dates_do_not_override_physical_custody(issued):
    # A preceding or following reservation may touch this interval at one boundary.
    for ref, start, end in (("L", "2031-01-30", KIT["start"]), ("R", KIT["end"], "2031-02-05")):
        post(issued, "rentals", dict(KIT, ref=ref, start=start, end=end))
    post(issued, "returns", SLIP)
    before = desk(issued)
    for ref in ("L", "R"):
        post(issued, f"rentals/{ref}/pickup", status=409, detail="设备未归还")
    assert desk(issued) == before
    post(issued, "returns", dict(SLIP, ref="Q", code="CAM", damage=0))
    post(issued, "rentals/L/pickup", status=200)
    post(issued, "rentals/R/pickup", status=409, detail="设备未归还")


def test_only_returned_line_is_released_and_can_be_settled_again(issued):
    assert post(issued, "returns", SLIP) == dict(SLIP, refund=40)
    post(issued, "rentals", dict(KIT, ref="NEXT"), 409, "档期冲突")
    post(issued, "rentals", dict(KIT, ref="NEXT", codes=["MIC"]))
    post(issued, "rentals/NEXT/pickup", status=200)
    post(issued, "returns", dict(SLIP, ref="X"), 409)
    post(issued, "returns", dict(SLIP, ref="X", rental="NEXT", damage=47))
    next_row, original = desk(issued)["rentals"]
    assert (next_row["status"], next_row["damage"], next_row["refund"]) == ("closed", 47, 0)
    assert original == dict(KIT, fee=788, deposit=756, held=709, damage=7, refund=40, status="partial")


def test_charge_limit_is_per_device_not_total_deposit(issued):
    post(issued, "assets", dict(MIC, code="SPARE"))
    before = desk(issued)
    post(issued, "returns", dict(SLIP, code="SPARE"), 409)
    post(issued, "returns", dict(SLIP, damage=48), 409, "扣款超过押金")
    assert desk(issued) == before
    assert post(issued, "returns", dict(SLIP, damage=47))["refund"] == 0


def test_restarts_preserve_order_and_closed_replays():
    # The same string may identify an asset, a rental and a return.
    order = dict(KIT, ref="CAM")
    first = dict(SLIP, ref="CAM", rental="CAM")
    last = dict(first, ref="LAST", code="CAM", damage=0)
    with TestClient(app) as c:
        for item in (CAM, MIC):
            post(c, "assets", item)
        post(c, "rentals", order)
        post(c, "rentals/CAM/pickup", status=200)
        post(c, "returns", first)
        partial = desk(c)
    with TestClient(app) as c:
        assert desk(c) == partial
        assert post(c, "rentals", order, 200) == partial["rentals"][0]
        post(c, "returns", last)
    with TestClient(app) as c:
        closed = dict(order, fee=788, deposit=756, held=0, damage=7, refund=749, status="closed")
        assert post(c, "rentals/CAM/pickup", status=200) == closed
        post(c, "rentals/CAM/cancel", status=409)
        assert post(c, "returns", first, 200) == dict(first, refund=40)
        post(c, "returns", dict(first, damage=0), 409)
        assert desk(c) == dict(assets=[MIC, CAM], rentals=[closed],
                               returns=[dict(last, refund=709), dict(first, refund=40)])


def simultaneous(client, path, *requests):
    barrier = Barrier(len(requests), timeout=10)

    def send(payload):
        barrier.wait()
        return client.post("/api/" + path, json=payload)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(send, requests))


def test_concurrent_same_ref_different_booking_payloads(catalog):
    orders = [dict(KIT, codes=[device]) for device in KIT["codes"]]
    replies = simultaneous(catalog, "rentals", *orders)
    statuses = [r.status_code for r in replies]
    assert sorted(statuses) == [201, 409]
    winner = statuses.index(201)
    assert replies[winner].json()["codes"] == orders[winner]["codes"]
    assert desk(catalog)["rentals"] == [replies[winner].json()]
    post(catalog, "rentals", dict(orders[1 - winner], ref="FREE"))


def test_parallel_returns_credit_each_device_once(issued):
    last = dict(SLIP, ref="LAST", code="CAM", damage=158)
    replies = simultaneous(issued, "returns", SLIP, last, SLIP, last)
    for i, receipt in enumerate([dict(SLIP, refund=40), dict(last, refund=551)]):
        assert sorted(r.status_code for r in replies[i::2]) == [200, 201]
        assert all(r.json() == receipt for r in replies[i::2])
    snapshot = desk(issued)
    assert len(snapshot["returns"]) == 2
    assert snapshot["rentals"] == [dict(KIT, fee=788, deposit=756, held=0, damage=165,
                                       refund=591, status="closed")]
