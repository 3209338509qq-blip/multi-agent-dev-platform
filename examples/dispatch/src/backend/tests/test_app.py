"""Exercise the dispatch contract against an isolated file-backed ledger."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app


def truck(code, capacity, cold_limit, rate):
    return dict(code=code, capacity=capacity, cold_limit=cold_limit, rate=rate)


def leg(truck, start, end):
    return dict(truck=truck, start=start, end=end)


def hold(ref, dry, cold, *legs):
    return dict(ref=ref, dry=dry, cold=cold, legs=list(legs))


def action(ref, version, kind, leg, truck="", lost_dry=0, lost_cold=0, order="O"):
    return dict(ref=ref, version=version, kind=kind, leg=leg, truck=truck, lost_dry=lost_dry,
                lost_cold=lost_cold, order=order)


A, B, C = truck("A", 10, 4, 100), truck("B", 8, 4, 140), truck("C", 8, 2, 80)
BOOKING = hold("O", 3, 2, leg("A", 1, 2), leg("B", 2, 4), leg("A", 4, 5))
SEND = action("S", 1, "send", 1)
RECEIVE = action("R", 2, "receive", 1)


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dispatch.db"))


@pytest.fixture
def client():
    with TestClient(app) as session:
        yield session


def post(client, path, body=None, status=201, detail=None):
    response = client.post("/api/" + path, json=body)
    assert response.status_code == status, response.text
    if detail is not None:
        assert response.json()["detail"] == detail
    return response.json()


def space(client, code, start, end, status=200):
    response = client.get(f"/api/trucks/{code}/space", params={"start": start, "end": end})
    assert response.status_code == status, response.text
    return response.json()


def desk(client):
    r = client.get("/api/desk")
    assert r.status_code == 200, r.text
    data = r.json()
    trucks = {t["code"]: t for t in data["trucks"]}
    versions = Counter(a["order"] for a in data["actions"])
    for o in data["orders"]:
        assert o["net"] == o["charged"] - o["refunded"] >= 0
        assert o["version"] == versions[o["ref"]] + int(o["status"] != "held")
        assert sum(s["state"] == "moving" for s in o["segments"]) <= 1
        expected = 0
        for original, s in zip(o["legs"], o["segments"], strict=True):
            assert (s["start"], s["end"]) == (original["start"], original["end"])
            assert s["fee"] == (s["end"] - s["start"]) * trucks[s["truck"]]["rate"] * (s["dry"] + 2 * s["cold"])
            if s["state"] in {"moving", "ready", "received"}:
                expected += s["fee"]
        assert o["net"] == expected
    return data


@pytest.fixture
def fleet(client):
    for vehicle in (A, B, C):
        assert post(client, "trucks", vehicle) == vehicle
    return client


@pytest.fixture
def paid(fleet):
    post(fleet, "orders", BOOKING)
    post(fleet, "orders/O/pay", status=200)
    return fleet


def test_empty_and_truck_replay(client):
    assert desk(client) == {"trucks": [], "orders": [], "actions": []}
    post(client, "trucks", A)
    post(client, "trucks", B)
    assert post(client, "trucks", A, 200) == A
    for changed in (dict(capacity=11), dict(cold_limit=3), dict(rate=1)):
        post(client, "trucks", dict(A, **changed), 409)
    assert desk(client)["trucks"] == [B, A]


@pytest.mark.parametrize("value", ["G1\n", "g1", "A ", " B", "Ａ", "G" * 17, "A-B", 1, None, ""])
def test_invalid_identifiers(client, value):
    post(client, "trucks", dict(A, code=value), 422)
    post(client, "orders", dict(BOOKING, ref=value), 422)
    post(client, "orders", hold("O", 1, 0, leg(value, 1, 2)), 422)
    for key in ("order", "ref", "truck"):
        post(client, "actions", dict(action("M", 1, "move", 1, "B"), **{key: value}), 422)
    assert not desk(client)["orders"]


@pytest.mark.parametrize("value", [True, False, None, "1", 1.0])
def test_reject_numeric_coercion(client, value):
    for key in ("cold_limit", "capacity", "rate"):
        base = truck("T", 2, 0, 1)
        post(client, "trucks", dict(base, **{key: value}), 422)
    for key in ("dry", "cold"):
        post(client, "orders", dict(BOOKING, **{key: value}), 422)
    post(client, "orders", hold("O", 1, 0, leg("A", value, 4)), 422)
    for key in ("leg", "version", "lost_dry", "lost_cold"):
        post(client, "actions", dict(RECEIVE, **{key: value}), 422)


@pytest.mark.parametrize("path,body", [("trucks", A), ("orders", BOOKING), ("actions", SEND)])
def test_required_exact_fields(client, path, body):
    for key in body:
        post(client, path, {k: v for k, v in body.items() if k != key}, 422)
    post(client, path, dict(body, extra=0), 422)
    if path == "orders":
        trip = leg("A", 1, 3)
        for key in trip:
            post(client, path, hold("O", 1, 1, {k: v for k, v in trip.items() if k != key}), 422)
        post(client, path, hold("O", 1, 1, dict(trip, extra=0)), 422)


@pytest.mark.parametrize("bad", ["a", "G1%0A", "G%20", "G" * 17, "G-1"])
def test_invalid_path_parameters(client, bad):
    assert client.get(f"/api/trucks/{bad}/space?start=1&end=2").status_code == 422
    for verb in ("pay", "cancel"):
        post(client, f"orders/{bad}/{verb}", status=422)


def test_space_query_and_missing_records(fleet):
    for left, right in (("01", 3), (1, "2.0"), ("+1", 3), (1, "2\n"), ("１", 2), (3, 3), (4, 3), (0, 1), (1, 6)):
        space(fleet, "A", left, right, 422)
    assert fleet.get("/api/trucks/A/space?end=3").status_code == 422
    space(fleet, "NONE", 1, 2, 404)
    post(fleet, "orders/O/pay", status=404)
    post(fleet, "orders/O/cancel", status=404)
    post(fleet, "actions", SEND, 404)


def test_bad_ranges_and_discontinuous_itineraries(fleet):
    for bad in (dict(capacity=0), dict(capacity=1001), dict(cold_limit=-1), dict(cold_limit=11),
                dict(rate=0), dict(rate=100001)):
        post(fleet, "trucks", dict(A, **bad), 422)
    for dry, cold in ((0, 0), (1, -1), (-1, 2), (1, 1000), (1001, 0)):
        post(fleet, "orders", hold("O", dry, cold, leg("A", 1, 2)), 422)
    for end in ("3", 3.0, 1, 6):
        post(fleet, "orders", hold("O", 1, 1, leg("A", 1, end)), 422)
    for legs in [[], [leg("A", 2, 1)], [leg("A", 0, 2)], [leg("A", 1, 2)] * 5,
                 [leg("A", 1, 3), leg("B", 4, 5)], [leg("A", 1, 3), leg("A", 2, 5)]]:
        post(fleet, "orders", hold("O", 1, 0, *legs), 422)
    assert not desk(fleet)["orders"]


def test_action_validation(paid):
    for values in (dict(kind="drop"), dict(lost_dry=1), dict(truck="B"), dict(leg=0), dict(leg=5),
                   dict(version=-1), dict(kind="move"), dict(kind="move", truck="B", lost_cold=1),
                   dict(kind="receive", truck="A"), dict(kind="receive", lost_cold=1001),
                   dict(kind="receive", lost_dry=-1)):
        post(paid, "actions", dict(SEND, **values), 422)
    assert not desk(paid)["actions"]


def test_capacity_bottlenecks_can_be_on_different_hops(fleet):
    post(fleet, "orders", hold("P", 8, 0, leg("A", 1, 2)))
    post(fleet, "orders", hold("Q", 0, 3, leg("A", 2, 4)))
    assert space(fleet, "A", 1, 2) == dict(free=2, cold_free=2)
    assert space(fleet, "A", 2, 4) == dict(free=7, cold_free=1)
    assert space(fleet, "A", 1, 5) == dict(free=2, cold_free=1)
    assert space(fleet, "A", 4, 5) == dict(free=10, cold_free=4)
    for dry, cold in [(3, 0), (0, 2)]:
        post(fleet, "orders", hold("R", dry, cold, leg("A", 1, 5)), 409, "运力不足")
    post(fleet, "orders", hold("R", 1, 1, leg("A", 1, 5)))
    assert space(fleet, "A", 1, 5) == dict(free=0, cold_free=0)


def test_four_adjacent_legs_and_largest_fares(client):
    name = "X" * 16
    post(client, "trucks", truck(name, 1000, 1000, 100000))
    body = hold(name, 0, 1000, *(leg(name, i, i + 1) for i in range(1, 5)))
    post(client, "orders", body)
    assert space(client, name, 1, 5) == dict(free=0, cold_free=0)
    assert post(client, f"orders/{name}/pay", status=200)["net"] == 800000000
    post(client, "actions", action(name, 1, "send", 1, order=name))
    assert desk(client)["actions"][0]["ref"] == name


def test_failure_on_later_leg_rolls_back_whole_hold(fleet):
    stop = leg("A", 1, 3)
    before = desk(fleet)
    for missing, code in [("Z", 404), ("C", 409)]:
        post(fleet, "orders", hold("R", 1, 3, stop, leg(missing, 3, 5)), code)
        assert desk(fleet) == before
        assert space(fleet, "A", 1, 3) == dict(free=10, cold_free=4)
    post(fleet, "orders", hold("R", 1, 2, stop, leg("C", 3, 5)))


def test_cancel_replay_and_zero_cold_limit(client):
    post(client, "trucks", truck("T", 1, 0, 1))
    post(client, "orders", hold("O", 0, 1, leg("T", 1, 5)), 409, "运力不足")
    body = hold("O", 1, 0, leg("T", 1, 5))
    locked = post(client, "orders", body)
    post(client, "actions", dict(SEND, version=0), 409, "调度顺序不符")
    cancelled = post(client, "orders/O/cancel", status=200)
    assert cancelled == dict(locked, version=1, status="cancelled",
                             segments=[dict(locked["segments"][0], state="released")])
    assert post(client, "orders/O/cancel", status=200) == post(client, "orders", body, 200) == cancelled
    post(client, "orders/O/pay", status=409)
    assert space(client, "T", 1, 5) == dict(free=1, cold_free=0)
    assert len(desk(client)["orders"]) == 1


def test_order_mutations_do_not_change_creation_order_or_original_request(paid):
    post(paid, "orders", hold("P", 1, 0, leg("A", 2, 3)))
    move = action("M", 1, "move", 2, "C")
    post(paid, "actions", move)
    post(paid, "actions", dict(SEND, version=2))
    orders = desk(paid)["orders"]
    assert [o["ref"] for o in orders] == ["P", "O"]
    assert post(paid, "orders", BOOKING, 200) == orders[1]
    revised = [BOOKING["legs"][0], leg("C", 2, 4), BOOKING["legs"][2]]
    post(paid, "orders", dict(BOOKING, legs=revised), 409)
    post(paid, "orders", dict(BOOKING, dry=2, cold=3), 409)
    assert [a["ref"] for a in desk(paid)["actions"]] == ["S", "M"]


def test_move_capacity_and_release(paid):
    post(paid, "orders", hold("P", 0, 1, leg("C", 2, 4)))
    move = action("M", 1, "move", 2, "C")
    before = desk(paid)
    post(paid, "actions", dict(move, truck="B"), 409, "调度顺序不符")
    post(paid, "actions", dict(move, truck="Z"), 404)
    post(paid, "actions", move, 409, "运力不足")
    assert desk(paid) == before
    assert space(paid, "B", 2, 4) == dict(free=3, cold_free=2)
    post(paid, "orders/P/cancel", status=200)
    assert post(paid, "actions", move) == dict(move, delta=-840)
    assert space(paid, "B", 2, 4) == dict(free=8, cold_free=4)
    assert space(paid, "C", 2, 4) == dict(free=3, cold_free=0)


def test_sequence_and_stale_writes_are_atomic(paid):
    before = desk(paid)
    post(paid, "orders/O/cancel", status=409)
    for body in [dict(SEND, leg=2), dict(SEND, leg=4), dict(RECEIVE, version=1)]:
        post(paid, "actions", body, 409, "调度顺序不符")
    post(paid, "actions", dict(SEND, version=0, leg=4), 409, "版本已变化")
    assert desk(paid) == before
    post(paid, "actions", SEND)
    post(paid, "actions", action("X", 2, "send", 2), 409, "调度顺序不符")
    post(paid, "actions", action("X", 2, "move", 1, "B"), 409, "调度顺序不符")
    post(paid, "actions", action("X", 2, "move", 2, "C"))
    post(paid, "actions", RECEIVE, 409, "版本已变化")
    post(paid, "actions", dict(RECEIVE, version=3))
    assert desk(paid)["orders"][0]["version"] == 4


def test_excess_loss_rejected_separately_and_correctable(paid):
    post(paid, "actions", SEND)
    before = desk(paid)
    for changes in (dict(lost_dry=4), dict(lost_cold=3)):
        post(paid, "actions", dict(RECEIVE, **changes), 409, "货损超量")
        assert desk(paid) == before
    assert post(paid, "actions", dict(RECEIVE, lost_cold=1))["delta"] == -760
    assert space(paid, "A", 1, 2) == dict(free=5, cold_free=2)
    assert space(paid, "A", 4, 5) == dict(free=6, cold_free=3)
    assert space(paid, "B", 2, 4) == dict(free=4, cold_free=3)
    post(paid, "actions", action("S2", 3, "send", 2))
    post(paid, "actions", action("R2", 4, "receive", 2, lost_cold=2), 409, "货损超量")


def test_complete_delivery_and_replay_after_restart(paid):
    plan = [
        (action("M1", 1, "move", 2, "C"), -840),
        (action("M2", 2, "move", 3, "B"), 280),
        (dict(SEND, version=3), 0),
        (dict(RECEIVE, version=4, lost_dry=1, lost_cold=1), -900),
        (action("S2", 5, "send", 2), 0),
        (action("R2", 6, "receive", 2, lost_cold=1), -280),
        (action("S3", 7, "send", 3), 0),
        (action("R3", 8, "receive", 3), 0),
    ]
    for body, delta in plan:
        assert post(paid, "actions", body) == dict(body, delta=delta)
        current = desk(paid)["orders"][0]
        assert current["version"] == body["version"] + 1
        if current["version"] == 5:
            assert [s["fee"] for s in current["segments"]] == [700, 640, 560]
    final = desk(paid)
    delivered = dict(BOOKING, status="delivered", version=9, charged=3640, refunded=2020, net=1620, segments=[
        dict(leg("A", 1, 2), dry=3, cold=2, fee=700, state="received"),
        dict(leg("C", 2, 4), dry=2, cold=1, fee=640, state="received"),
        dict(leg("B", 4, 5), dry=2, cold=0, fee=280, state="received"),
    ])
    assert final["orders"] == [delivered]
    with TestClient(app) as restarted:
        for body, delta in plan:
            assert post(restarted, "actions", body, 200) == dict(body, delta=delta)
        assert post(restarted, "orders/O/pay", status=200) == delivered
        assert post(restarted, "orders", BOOKING, 200) == delivered
        post(restarted, "orders/O/cancel", status=409)
        post(restarted, "actions", action("LATE", 9, "send", 1), 409, "调度顺序不符")
        assert space(restarted, "C", 2, 4) == dict(free=5, cold_free=1)
        assert desk(restarted) == final


@pytest.mark.parametrize("all_lost", [True, False])
def test_last_leg_losses_never_refund_carried_cargo(fleet, all_lost):
    post(fleet, "orders", hold("O", 2, 1, leg("A", 1, 4)))
    post(fleet, "orders/O/pay", status=200)
    post(fleet, "actions", SEND)
    result = post(fleet, "actions", dict(RECEIVE, lost_dry=2, lost_cold=int(all_lost)))
    assert result["delta"] == 0
    order = desk(fleet)["orders"][0]
    assert order["status"] == ("lost" if all_lost else "delivered")
    assert order["net"] == 1200
    assert space(fleet, "A", 1, 4) == dict(free=7, cold_free=3)


def test_total_loss_releases_only_later_capacity(paid):
    post(paid, "actions", SEND)
    lost = dict(RECEIVE, lost_cold=2, lost_dry=3)
    assert post(paid, "actions", lost) == dict(lost, delta=-2660)
    after = desk(paid)
    order = after["orders"][0]
    assert (order["status"], order["version"], order["net"]) == ("lost", 3, 700)
    assert order["segments"][1:] == [dict(l, dry=0, cold=0, fee=0, state="released") for l in BOOKING["legs"][1:]]
    assert post(paid, "orders/O/pay", status=200) == order
    assert post(paid, "actions", lost, 200) == dict(lost, delta=-2660)
    for changed in (dict(leg=2), dict(order="OTHER"), dict(version=3), dict(lost_cold=1), dict(lost_dry=1)):
        post(paid, "actions", dict(lost, **changed), 409)
    assert desk(paid) == after
    assert space(paid, "A", 1, 2) == dict(free=5, cold_free=2)
    assert space(paid, "B", 2, 4) == dict(free=8, cold_free=4)
    post(paid, "orders", hold("NEW", 6, 4, leg("A", 4, 5)))


def race(call):
    start = Barrier(8, timeout=10)

    def go(i):
        start.wait()
        return call(i)

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(go, range(8)))


@pytest.mark.parametrize("dry,cold", [(6, 0), (0, 3)])
def test_distinct_holds_compete_for_total_or_cold_capacity(fleet, dry, cold):
    results = race(lambda i: fleet.post("/api/orders", json=hold(f"H{i}", dry, cold, leg("A", 1, 5))))
    assert Counter(r.status_code for r in results) == {201: 1, 409: 7}
    assert all(r.json()["detail"] == "运力不足" for r in results if r.status_code == 409)
    assert len(desk(fleet)["orders"]) == 1


def test_pay_racing_cancel_has_one_terminal_state(fleet):
    post(fleet, "orders", BOOKING)
    results = race(lambda i: fleet.post("/api/orders/O/" + ("pay" if i % 2 else "cancel")))
    assert Counter(r.status_code for r in results) == {200: 4, 409: 4}
    terminal = desk(fleet)["orders"][0]
    assert terminal["version"] == 1 and terminal["net"] in (0, 3360)
    assert all(r.json() == terminal for r in results if r.status_code == 200)


def test_concurrent_retries_refund_only_once(paid):
    post(paid, "actions", SEND)
    receipt = dict(RECEIVE, lost_cold=1)
    results = race(lambda _: paid.post("/api/actions", json=receipt))
    assert Counter(r.status_code for r in results) == {201: 1, 200: 7}
    assert all(r.json() == dict(receipt, delta=-760) for r in results)
    after = desk(paid)
    assert len(after["actions"]) == 2
    assert after["orders"][0]["refunded"] == 760
    assert after["orders"][0]["version"] == 3
