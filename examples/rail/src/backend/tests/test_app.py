"""Exercise the rail desk and its storage constraints with a fresh ledger per test."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import SCHEMA, app, connection


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "rail.db"))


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


def desk(client):
    response = client.get("/api/desk")
    assert response.status_code == 200, response.text
    data = response.json()
    occupied = set()
    for order in data["orders"]:
        assert all(type(order[name]) is int for name in ("charged", "refunded", "net", "version"))
        assert len(order["tickets"]) == len(order["legs"])
        assert order["net"] == order["charged"] - order["refunded"]
        assert order["net"] == sum(t["price"] for t in order["tickets"] if t["state"] in {"valid", "used"})
        for ticket in order["tickets"]:
            if ticket["state"] in {"locked", "valid", "used"}:
                for segment in range(ticket["start"], ticket["end"]):
                    key = ticket["train"], ticket["seat"], segment
                    assert key not in occupied
                    occupied.add(key)
    return data


def seats(client, train="G1", start=1, end=5, status=200):
    response = client.get(f"/api/trains/{train}/seats", params={"start": start, "end": end})
    assert response.status_code == status, response.text
    return response.json()


def leg(train, seat, start, end):
    return dict(train=train, seat=seat, start=start, end=end)


SEATS = ["A1", "A2", "A3", "B1", "B2", "B3"]
G1 = dict(code="G1", rate=500)
G2 = dict(code="G2", rate=800)
LEGS = [leg("G1", "B1", 1, 3), leg("G2", "A2", 3, 4), leg("G1", "B1", 4, 5)]
ORDER = dict(ref="O", legs=LEGS)
CHANGE = dict(ref="C", order="O", version=1, kind="change", leg=2, train="G1", seat="A1")
BOARD = dict(ref="B", order="O", version=1, kind="board", leg=1, train="", seat="")
REFUND = dict(BOARD, ref="R", kind="refund")


def original(status, state, amount=0):
    tickets = [dict(item, price=price, state=state) for item, price in zip(LEGS, [1000, 1600, 500])]
    return dict(ORDER, status=status, version=0 if status == "held" else 1, tickets=tickets,
                charged=amount, refunded=0, net=amount)


@pytest.fixture
def trains(client):
    assert post(client, "trains", G1) == G1
    assert post(client, "trains", G2) == G2
    return client


@pytest.fixture
def held(trains):
    assert post(trains, "orders", ORDER) == original("held", "locked")
    return trains


@pytest.fixture
def paid(held):
    assert post(held, "orders/O/pay", status=200) == original("paid", "valid", 3100)
    return held


def test_new_ledger(client):
    assert desk(client) == dict(trains=[], orders=[], actions=[])


@pytest.mark.parametrize("bad", [0, 1.5, 4, 16])
def test_invalid_leg_cannot_be_written_directly(paid, bad):
    post(paid, "actions", CHANGE)
    before = desk(paid)
    with closing(connection()) as db, db:
        for query in (
            "INSERT INTO actions(ref,sale,version,kind,leg,train,seat,delta) VALUES ('X','O',2,'board',?,'','',0)",
            "INSERT INTO occupied(train,seat,station,sale,leg) VALUES ('G2','B3',1,'O',?)",
            "UPDATE actions SET leg=? WHERE ref='C'",
            "UPDATE occupied SET leg=? WHERE sale='O'",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="invalid order leg"):
                db.execute(query, (bad,))
    assert desk(paid) == before
    assert "B3" in seats(paid, "G2")


def test_opening_an_existing_ledger_adds_guards_and_preserves_sales():
    # The original tables predate the triggers. Do not run the startup hook yet.
    with closing(connection()) as db:
        db.executescript(SCHEMA)
    old = TestClient(app)
    try:
        post(old, "trains", G1)
        post(old, "trains", G2)
        post(old, "orders", ORDER)
        post(old, "orders/O/pay", status=200)
        post(old, "actions", CHANGE)
        post(old, "orders", dict(ref="S", legs=[leg("G1", "A3", 1, 3)]))
        before = desk(old)
    finally:
        old.close()
    for _ in range(2):
        with TestClient(app) as client:
            assert desk(client) == before
            assert post(client, "actions", CHANGE, status=200) == dict(CHANGE, delta=-600)
            with closing(connection()) as db, db:
                # Leg 2 exists on O but does not exist on S.
                with pytest.raises(sqlite3.IntegrityError, match="invalid order leg"):
                    db.execute("UPDATE actions SET sale='S' WHERE ref='C'")
                with pytest.raises(sqlite3.IntegrityError, match="invalid order leg"):
                    db.execute("UPDATE occupied SET leg=2 WHERE sale='S'")
            assert desk(client) == before


@pytest.mark.parametrize("bad", ["", "g1", "A B", "Z\n", "Ａ", "A" * 17, 1, None])
def test_all_identifiers_must_match_completely(client, bad):
    post(client, "trains", dict(G1, code=bad), 422)
    post(client, "orders", dict(ORDER, ref=bad), 422)
    post(client, "orders", dict(ORDER, legs=[dict(LEGS[0], train=bad)]), 422)
    for field in ("ref", "order", "train"):
        post(client, "actions", {**CHANGE, field: bad}, 422)


def test_path_validation_distinguishes_bad_codes_from_missing_records(client):
    for code in ("a", "A%20", "A%0A", "1" * 17):
        seats(client, code, status=422)
        for verb in ("pay", "cancel"):
            post(client, f"orders/{code}/{verb}", status=422)
    seats(client, "G1", status=404)
    for verb in ("pay", "cancel"):
        post(client, f"orders/O/{verb}", status=404)
    post(client, "actions", CHANGE, 404)


@pytest.mark.parametrize("value", [True, False, 1.0, "1", 3.0, "3", None])
def test_numbers_are_strict_integers(paid, value):
    post(paid, "trains", dict(code="G3", rate=value), 422)
    for field in ("start", "end"):
        post(paid, "orders", dict(ref="N", legs=[{**LEGS[0], field: value}]), 422)
    for field in ("leg", "version"):
        post(paid, "actions", {**BOARD, field: value}, 422)
    assert desk(paid)["actions"] == []


def test_all_body_fields_are_required(trains):
    for path, body in (("trains", G1), ("orders", ORDER), ("actions", BOARD)):
        for field in body:
            post(trains, path, {k: v for k, v in body.items() if k != field}, 422)
    for field in LEGS[0]:
        post(trains, "orders", dict(ORDER, legs=[{k: v for k, v in LEGS[0].items() if k != field}]), 422)


@pytest.mark.parametrize("seat", ["A0", "A4", "C1", "b2", "A01", "A2\n", " B2", 3, None])
def test_valid_seats_only(trains, seat):
    post(trains, "orders", dict(ORDER, legs=[dict(LEGS[0], seat=seat)]), 422)
    post(trains, "actions", dict(CHANGE, seat=seat), 422)


def test_station_and_query_bounds(trains):
    for start, end in ((0, 2), (1, 6), (2, 2), (5, 1)):
        seats(trains, "G1", start, end, 422)
        post(trains, "orders", dict(ORDER, legs=[leg("G1", "B1", start, end)]), 422)
    for bad in ("01", "+1", "1.0", " 1", "1\n", "１"):
        seats(trains, start=bad, status=422)
        seats(trains, end=bad.replace("1", "3").replace("１", "３"), status=422)
    for query in ("", "?start=1", "?end=4"):
        assert trains.get("/api/trains/G1/seats" + query).status_code == 422


def test_route_requires_one_to_three_continuous_legs(trains):
    long_trip = [leg("G1", "B1", i, i + 1) for i in range(1, 5)]
    for legs in ([], long_trip, LEGS[::2], LEGS[::-1], [LEGS[0], LEGS[0]], "G1,B1,1,2"):
        post(trains, "orders", dict(ORDER, legs=legs), 422)
    assert desk(trains)["orders"] == []


def test_action_shape_and_ranges(paid):
    before = desk(paid)
    for body in (dict(CHANGE, kind="move"), dict(CHANGE, leg=0), dict(BOARD, leg=4),
                 dict(BOARD, version=-1), dict(CHANGE, train=""), dict(CHANGE, seat=""),
                 dict(BOARD, train="G1"), dict(BOARD, seat="A2"),
                 dict(REFUND, seat="A1"), dict(REFUND, train="G1")):
        post(paid, "actions", body, 422)
    assert desk(paid) == before


def test_rate_limits_and_full_train(client):
    code = "0" * 16
    for rate in (0, -1, 1_000_001):
        post(client, "trains", dict(code=code, rate=rate), 422)
    post(client, "trains", dict(code=code, rate=1_000_000))
    post(client, "trains", dict(code="1", rate=1))
    for i, seat in enumerate(SEATS):
        ref = seat * 8
        post(client, "orders", dict(ref=ref, legs=[leg(code, seat, 1, 5)]))
        paid = post(client, f"orders/{ref}/pay", status=200)
        assert paid["net"] == (8_000_000 if i < 3 else 4_000_000)
        assert seats(client, code, 2, 4) == SEATS[i + 1:]
    assert seats(client, "1") == SEATS


def test_availability_checks_the_entire_half_open_interval(held):
    assert seats(held, "G1", 3, 4) == SEATS
    assert seats(held, "G2", 1, 3) == SEATS
    for start, end in ((1, 2), (2, 4), (3, 5), (1, 5)):
        assert seats(held, "G1", start, end) == [s for s in SEATS if s != "B1"]
    assert seats(held, "G2") == [s for s in SEATS if s != "A2"]
    post(held, "orders", dict(ref="N", legs=[leg("G1", "B1", 3, 4)]))
    post(held, "orders/O/cancel", status=200)
    assert seats(held, "G1", 1, 3) == seats(held, "G1", 4, 5) == SEATS
    assert "B1" not in seats(held, "G1", 3, 4)


def test_adjacent_legs_on_one_seat_can_be_released_individually(trains):
    route = dict(ORDER, legs=[leg("G1", "B1", i, i + 1) for i in range(1, 4)])
    post(trains, "orders", route)
    assert post(trains, "orders/O/pay", status=200)["net"] == 1500
    assert post(trains, "actions", dict(REFUND, leg=2))["delta"] == -1000
    assert "B1" not in seats(trains, "G1", 1, 2)
    assert seats(trains, "G1", 2, 5) == SEATS
    post(trains, "orders", dict(ref="N", legs=[leg("G1", "B1", 2, 5)]))


def test_last_leg_conflict_rolls_back_the_whole_route_and_reference(held):
    before = desk(held)
    first = [leg("G2", "B2", 1, 2), leg("G1", "A1", 2, 4)]
    post(held, "orders", dict(ref="N", legs=first + [LEGS[2]]), 409, "区间已占用")
    post(held, "orders", dict(ref="N", legs=first + [leg("NONE", "A1", 4, 5)]), 404)
    assert desk(held) == before
    assert seats(held, "G2", 1, 2) == SEATS
    assert "A1" in seats(held, "G1", 2, 4)
    post(held, "orders", dict(ref="N", legs=first))


def test_cancel_replay_does_not_release_a_new_passenger(held):
    cancelled = original("cancelled", "released")
    assert post(held, "orders/O/cancel", status=200) == cancelled
    next_order = post(held, "orders", dict(ORDER, ref="N"))
    assert post(held, "orders", ORDER, 200) == cancelled
    assert post(held, "orders/O/cancel", status=200) == cancelled
    post(held, "orders/O/pay", status=409)
    post(held, "actions", REFUND, 409, "行程不可操作")
    post(held, "orders", dict(ORDER, ref="X"), 409, "区间已占用")
    assert desk(held)["orders"] == [next_order, cancelled]


def test_same_id_in_different_collections_and_replay_by_original_request(trains):
    order = dict(ORDER, ref="G1")
    move = dict(CHANGE, ref="G1", order="G1")
    post(trains, "orders", order)
    newer = post(trains, "orders", dict(ref="N", legs=[leg("G1", "A3", 3, 4)]))
    post(trains, "orders/G1/pay", status=200)
    receipt = post(trains, "actions", move)
    before = desk(trains)
    assert before["orders"][0] == newer
    assert before["trains"] == [G2, G1]
    assert post(trains, "trains", G1, 200) == G1
    assert post(trains, "orders", order, 200) == before["orders"][1]
    assert post(trains, "actions", move, 200) == receipt
    post(trains, "trains", dict(G1, rate=501), 409)
    post(trains, "orders", dict(order, legs=[LEGS[0], leg("G1", "A1", 3, 4), LEGS[2]]), 409)
    for other in (dict(move, version=2), dict(move, seat="B2"), dict(move, order="N")):
        post(trains, "actions", other, 409)
    assert desk(trains) == before


def test_exchange_failure_keeps_old_seat_and_can_be_retried(paid):
    post(paid, "orders", dict(ref="N", legs=[leg("G1", "A1", 2, 5)]))
    before = desk(paid)
    post(paid, "actions", dict(CHANGE, train="G2", seat="A2"), 409, "行程不可操作")
    post(paid, "actions", dict(CHANGE, train="NONE"), 404)
    post(paid, "actions", CHANGE, 409, "区间已占用")
    assert desk(paid) == before
    assert "A2" not in seats(paid, "G2")
    post(paid, "orders/N/cancel", status=200)
    assert post(paid, "actions", CHANGE) == dict(CHANGE, delta=-600)
    assert "A2" in seats(paid, "G2")
    assert "A1" not in seats(paid, "G1", 3, 4)


def test_equal_price_change_still_advances_version_and_prevents_stale_writes(paid):
    move = dict(CHANGE, train="G2", seat="A3")
    assert post(paid, "actions", move) == dict(move, delta=0)
    before = desk(paid)
    for operation in (BOARD, REFUND, dict(CHANGE, ref="X"), dict(BOARD, version=3)):
        post(paid, "actions", operation, 409, "版本已变化")
    assert desk(paid) == before
    assert before["orders"][0]["net"] == 3100
    assert before["orders"][0]["version"] == 2
    assert seats(paid, "G2") == [s for s in SEATS if s != "A3"]


def test_boarding_requires_paid_existing_legs_in_order(held):
    post(held, "actions", dict(BOARD, version=0), 409, "行程不可操作")
    post(held, "orders/O/pay", status=200)
    post(held, "actions", dict(BOARD, leg=2), 409, "请按顺序验票")
    post(held, "actions", BOARD)
    for operation in (dict(BOARD, ref="X"), REFUND, dict(CHANGE, leg=1)):
        post(held, "actions", dict(operation, version=2), 409, "行程不可操作")
    assert "B1" not in seats(held, "G1", 1, 3)
    assert post(held, "actions", dict(BOARD, ref="X", leg=2, version=2))["delta"] == 0
    post(held, "orders", dict(ref="N", legs=[leg("G2", "A1", 1, 3)]))
    post(held, "orders/N/pay", status=200)
    post(held, "actions", dict(REFUND, order="N", leg=2), 409, "行程不可操作")


def test_partial_refunds_skip_already_returned_legs_and_preserve_resale(paid):
    last = dict(REFUND, leg=3)
    assert post(paid, "actions", last)["delta"] == -500
    resale = post(paid, "orders", dict(ref="N", legs=LEGS[2:]))
    post(paid, "actions", dict(BOARD, leg=3, version=2), 409, "行程不可操作")
    assert post(paid, "actions", dict(REFUND, ref="R2", version=2))["delta"] == -2600
    assert post(paid, "actions", last, 200) == dict(last, delta=-500)
    final = original("paid", "refunded", 3100)
    final.update(version=3, refunded=3100, net=0)
    assert desk(paid)["orders"] == [resale, final]
    assert seats(paid, "G2") == seats(paid, "G1", 1, 4) == SEATS
    assert "B1" not in seats(paid, "G1", 4, 5)


def test_complete_itinerary_settlement_and_receipts_survive_restarts():
    steps = [(CHANGE, -600), (dict(CHANGE, ref="D", train="G2", seat="B3", leg=1, version=2), 600),
             (dict(BOARD, version=3), 0), (dict(REFUND, leg=2, version=4), -1500)]
    with TestClient(app) as client:
        for train in (G1, G2):
            post(client, "trains", train)
        post(client, "orders", ORDER)
        post(client, "orders/O/pay", status=200)
        for body, delta in steps[:2]:
            assert post(client, "actions", body) == dict(body, delta=delta)
        halfway = desk(client)
    with TestClient(app) as client:
        assert desk(client) == halfway
        for body, delta in steps[2:]:
            assert post(client, "actions", body) == dict(body, delta=delta)
    with TestClient(app) as client:
        final = dict(ORDER, status="paid", version=5, charged=3700, refunded=2100, net=1600, tickets=[
            dict(leg("G2", "B3", 1, 3), price=1600, state="used"),
            dict(leg("G1", "A1", 3, 4), price=1000, state="refunded"),
            dict(LEGS[2], price=500, state="refunded"),
        ])
        assert post(client, "orders", ORDER, 200) == post(client, "orders/O/pay", status=200) == final
        post(client, "orders/O/cancel", status=409)
        for body, delta in steps:
            assert post(client, "actions", body, 200) == dict(body, delta=delta)
        assert desk(client) == dict(trains=[G2, G1], orders=[final],
                                    actions=[dict(body, delta=delta) for body, delta in reversed(steps)])
        assert seats(client) == SEATS
        assert seats(client, "G2") == SEATS[:-1]


def parallel(items, send):
    barrier = Barrier(len(items), timeout=10)

    def start(item):
        barrier.wait()
        return send(item)

    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return list(pool.map(start, items))


def test_concurrent_holds_with_a_shared_final_leg_have_one_winner(trains):
    bodies = [dict(ref=f"N{i}", legs=[leg("G1", seat, 1, 3), LEGS[1]]) for i, seat in enumerate(SEATS)]
    replies = parallel(bodies, lambda body: trains.post("/api/orders", json=body))
    statuses = [response.status_code for response in replies]
    assert sorted(statuses) == [201] + [409] * 5
    winner = statuses.index(201)
    assert desk(trains)["orders"] == [replies[winner].json()]
    assert seats(trains, "G1") == [seat for i, seat in enumerate(SEATS) if i != winner]
    assert "A2" not in seats(trains, "G2")


def test_concurrent_holds_can_share_the_same_seat_in_disjoint_intervals(trains):
    bodies = [dict(ref=f"N{i}", legs=[leg("G1", "A2", i, i + 1)]) for i in range(1, 5)]
    replies = parallel(bodies, lambda body: trains.post("/api/orders", json=body))
    assert all(r.status_code == 201 for r in replies)
    assert {o["ref"] for o in desk(trains)["orders"]} == {body["ref"] for body in bodies}
    for i in range(1, 5):
        assert "A2" not in seats(trains, "G1", i, i + 1)


def test_concurrent_pay_and_cancel_agree_with_the_final_ledger(held):
    verbs = ["pay", "cancel"] * 3
    replies = parallel(verbs, lambda verb: held.post("/api/orders/O/" + verb))
    final, = desk(held)["orders"]
    assert final in (original("paid", "valid", 3100), original("cancelled", "released"))
    for verb, response in zip(verbs, replies):
        if (verb == "pay") == (final["status"] == "paid"):
            assert response.status_code == 200 and response.json() == final
        else:
            assert response.status_code == 409
    assert ("B1" in seats(held)) == (final["status"] == "cancelled")


def test_competing_exchanges_only_release_the_winners_original_seat(trains):
    moves = []
    for seat in ("B1", "B2"):
        post(trains, "orders", dict(ref=seat, legs=[leg("G1", seat, 1, 3)]))
        post(trains, f"orders/{seat}/pay", status=200)
        moves.append(dict(CHANGE, ref=seat, order=seat, leg=1, train="G2"))
    replies = parallel(moves, lambda body: trains.post("/api/actions", json=body))
    assert sorted(r.status_code for r in replies) == [201, 409]
    snapshot = desk(trains)
    receipt, = snapshot["actions"]
    for move, reply in zip(moves, replies):
        original_seat = move["order"]
        if reply.status_code == 201:
            assert reply.json() == receipt == dict(move, delta=2200)
            assert original_seat in seats(trains)
        else:
            assert reply.json()["detail"] == "区间已占用"
            assert original_seat not in seats(trains)
    assert "A1" not in seats(trains, "G2")
    assert sorted(order["net"] for order in snapshot["orders"]) == [1000, 3200]


def test_concurrent_replays_and_version_race_never_publish_partial_snapshots(paid):
    before = desk(paid)
    operations = [REFUND, BOARD, None] * 3
    replies = parallel(operations, lambda body: paid.post("/api/actions", json=body) if body else desk(paid))
    after = desk(paid)
    receipt, = after["actions"]
    assert receipt in (dict(REFUND, delta=-3100), dict(BOARD, delta=0))
    assert after["orders"][0]["version"] == 2
    assert after["orders"][0]["net"] == 3100 + receipt["delta"]
    assert sorted(r.status_code for op, r in zip(operations, replies) if op) == [200, 200, 201, 409, 409, 409]
    for operation, reply in zip(operations, replies):
        if not operation:
            assert reply in (before, after)
        elif operation["ref"] == receipt["ref"]:
            assert reply.json() == receipt
        else:
            assert reply.status_code == 409 and reply.json()["detail"] == "版本已变化"
