"""Exercise the theatre desk through its HTTP contract on a new ledger per test."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import app


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "desk.db"))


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
    assert response.status_code == 200
    data = response.json()
    for row in data["orders"]:
        assert row["net"] == row["charged"] - row["refunded"]
        assert row["net"] == sum(t["price"] for t in row["tickets"] if t["state"] in {"valid", "used"})
    return data


SHOW = dict(code="S", base=1000)
ORDER = dict(ref="O", show="S", seats=["A1", "C1"])
MOVE = dict(ref="M", order="O", kind="move", seat="A1", target="B1")
REFUND = dict(ref="R", order="O", kind="refund", seat="A1", target="")
CHECK = dict(REFUND, ref="G", kind="check")


def ticket(seat, price, state):
    return dict(seat=seat, price=price, state=state)


@pytest.fixture
def held(client):
    assert post(client, "shows", SHOW) == SHOW
    assert post(client, "orders", ORDER) == dict(
        ORDER, status="held", charged=0, refunded=0, net=0,
        tickets=[ticket("A1", 3000, "locked"), ticket("C1", 1000, "locked")])
    return client


@pytest.fixture
def paid(held):
    assert post(held, "orders/O/pay", status=200) == dict(
        ORDER, status="paid", charged=4000, refunded=0, net=4000,
        tickets=[ticket("A1", 3000, "valid"), ticket("C1", 1000, "valid")])
    return held


def test_empty_desk(client):
    assert desk(client) == dict(shows=[], orders=[], actions=[])


@pytest.mark.parametrize("operation", [MOVE, CHECK, dict(REFUND, ref="R2")])
def test_stale_window_cannot_act_on_another_ticket_after_seat_reuse(paid, operation):
    post(paid, "actions", REFUND)
    post(paid, "actions", dict(MOVE, ref="SW", seat="C1", target="A1"))
    before = desk(paid)
    old = {"X-Original-Seat": "A1"}
    stale = paid.post("/api/actions", json=operation, headers=old)
    assert stale.status_code == 409
    assert "重新选择" in stale.json()["detail"]
    assert desk(paid) == before
    # An exact replay still returns the immutable receipt, even from an old tab.
    assert paid.post("/api/actions", json=REFUND, headers=old).status_code == 200
    assert desk(paid) == before
    assert paid.post("/api/actions", json=operation, headers={"X-Original-Seat": "C1"}).status_code == 201


@pytest.mark.parametrize("base", [0, -1, 1_000_001, "1000", 1000.0, True, False, None])
def test_base_requires_an_integer_in_range(client, base):
    post(client, "shows", dict(SHOW, base=base), 422)
    assert not desk(client)["shows"]


@pytest.mark.parametrize("value", ["", "lower", "A B", "A\n", "Ａ", "X" * 17, 3, None])
def test_identifiers_require_full_matches(client, value):
    post(client, "shows", dict(SHOW, code=value), 422)
    for path, payload, field in (("orders", ORDER, "ref"), ("orders", ORDER, "show"),
                                 ("actions", MOVE, "ref"), ("actions", MOVE, "order")):
        post(client, path, {**payload, field: value}, 422)


@pytest.mark.parametrize("verb", ["pay", "cancel"])
def test_path_distinguishes_invalid_and_missing_orders(client, verb):
    for ref in ("bad", "A%20", "A%0A", "0" * 17):
        post(client, f"orders/{ref}/{verb}", status=422)
    post(client, f"orders/O/{verb}", status=404)


@pytest.mark.parametrize("seat", ["A0", "B7", "D1", "a1", "C01", "A1\n", " B1", "C6 ", 6, None])
def test_seat_validation_applies_to_every_input(client, seat):
    post(client, "orders", dict(ORDER, seats=[seat]), 422)
    post(client, "actions", dict(MOVE, seat=seat), 422)
    post(client, "actions", dict(MOVE, target=seat), 422)


@pytest.mark.parametrize("seats", [[], ["C2", "C2"], ["A1", "A2", "A3", "A4", "A5", "A6", "B1"], "B2", None])
def test_seat_selection_bounds(client, seats):
    post(client, "orders", dict(ORDER, seats=seats), 422)


def test_kind_and_target_are_validated_before_settlement(paid):
    before = desk(paid)
    for action in (dict(MOVE, kind="sell"), dict(MOVE, target=""), dict(MOVE, target="A1"),
                   dict(REFUND, target="C1"), dict(CHECK, target="C1"), dict(CHECK, target=None),
                   {k: v for k, v in CHECK.items() if k != "target"}):
        post(paid, "actions", action, 422)
    assert desk(paid) == before


def test_full_house_in_three_orders_at_maximum_price(client):
    show = dict(code="S" * 16, base=1_000_000)
    post(client, "shows", show)
    for row, price in (("A", 3_000_000), ("B", 2_000_000), ("C", 1_000_000)):
        seats = [row + str(i) for i in range(6, 0, -1)]
        order = dict(ref=row * 16, show=show["code"], seats=seats)
        post(client, "orders", order)
        assert post(client, "orders/" + order["ref"] + "/pay", status=200) == dict(
            order, status="paid", charged=6 * price, refunded=0, net=6 * price,
            tickets=[ticket(s, price, "valid") for s in seats])
    assert sum(row["net"] for row in desk(client)["orders"]) == 36_000_000


def test_unknown_show_order_and_failed_ref_can_be_retried(client):
    post(client, "orders", ORDER, 404)
    post(client, "actions", CHECK, 404)
    post(client, "shows", SHOW)
    post(client, "orders", ORDER)
    post(client, "actions", CHECK, 409, "票不可操作")
    post(client, "orders/O/pay", status=200)
    assert post(client, "actions", CHECK) == dict(CHECK, delta=0)


def test_same_seat_in_different_shows_and_conflicting_idempotency_keys(paid):
    second = dict(code="2", base=1)
    assert post(paid, "shows", second) == second
    assert post(paid, "shows", SHOW, 200) == SHOW
    post(paid, "shows", dict(SHOW, base=1), 409)
    post(paid, "orders", dict(ORDER, show="2"), 409)
    post(paid, "orders", dict(ORDER, seats=ORDER["seats"][::-1]), 409)
    post(paid, "orders", dict(ORDER, ref="NEW", show="2"))
    assert post(paid, "orders/NEW/pay", status=200)["net"] == 4
    post(paid, "actions", CHECK)
    post(paid, "actions", dict(CHECK, order="NEW"), 409)
    assert post(paid, "actions", dict(CHECK, ref="G2", order="NEW"))["delta"] == 0
    assert desk(paid)["shows"] == [second, SHOW]


def test_multi_seat_conflict_rolls_back_all_seats_and_order_ref(held):
    before = desk(held)
    post(held, "orders", dict(ORDER, ref="NEXT", seats=["B2", "A2", "C1"]), 409, "座位已占用")
    assert desk(held) == before
    post(held, "orders", dict(ORDER, ref="NEXT", seats=["B2", "A2"]))


def test_cancel_is_final_and_replaying_after_resale_does_not_release_new_owner(held):
    cancelled = dict(ORDER, status="cancelled", charged=0, refunded=0, net=0,
                     tickets=[ticket("A1", 3000, "released"), ticket("C1", 1000, "released")])
    assert post(held, "orders/O/cancel", status=200) == cancelled
    replacement = post(held, "orders", dict(ORDER, ref="NEW"))
    assert post(held, "orders/O/cancel", status=200) == cancelled
    assert post(held, "orders", ORDER, 200) == cancelled
    post(held, "orders/O/pay", status=409)
    post(held, "actions", REFUND, 409, "票不可操作")
    post(held, "orders", dict(ORDER, ref="THIRD"), 409, "座位已占用")
    assert desk(held)["orders"] == [replacement, cancelled]


def test_conflicting_exchange_keeps_old_seat_and_charges_nothing(paid):
    post(paid, "orders", dict(ORDER, ref="OTHER", seats=["B1"]))
    before = desk(paid)
    for target in ("C1", "B1"):
        post(paid, "actions", dict(MOVE, target=target), 409, "座位已占用")
    post(paid, "actions", dict(CHECK, seat="B1"), 409, "票不可操作")
    assert desk(paid) == before
    post(paid, "orders/OTHER/cancel", status=200)
    assert post(paid, "actions", MOVE) == dict(MOVE, delta=-1000)
    post(paid, "orders", dict(ORDER, ref="NEW", seats=["A1"]))


def test_price_changes_and_gate_state_survive_restarts():
    order = dict(ORDER, ref="S")
    moves = [(dict(MOVE, order="S", ref="S"), -1000), (dict(MOVE, order="S", ref="N", seat="C1", target="A1"), 2000),
             (dict(REFUND, order="S", seat="B1"), -2000), (dict(CHECK, order="S"), 0)]
    with TestClient(app) as c:
        post(c, "shows", SHOW)
        post(c, "orders", order)
        post(c, "orders/S/pay", status=200)
        for body, delta in moves[:2]:
            assert post(c, "actions", body) == dict(body, delta=delta)
        halfway = desk(c)
    with TestClient(app) as c:
        assert desk(c) == halfway
        for body, delta in moves[2:]:
            assert post(c, "actions", body) == dict(body, delta=delta)
    with TestClient(app) as c:
        final = dict(order, status="paid", charged=6000, refunded=3000, net=3000,
                     tickets=[ticket("B1", 2000, "refunded"), ticket("A1", 3000, "used")])
        assert post(c, "orders", order, 200) == final
        assert post(c, "orders/S/pay", status=200) == final
        post(c, "orders/S/cancel", status=409)
        for body, delta in moves:
            assert post(c, "actions", body, 200) == dict(body, delta=delta)
        assert desk(c) == dict(shows=[SHOW], orders=[final],
                               actions=[dict(body, delta=delta) for body, delta in reversed(moves)])


def test_refunded_seat_reused_by_another_ticket_in_same_order(paid):
    assert post(paid, "actions", REFUND)["delta"] == -3000
    post(paid, "actions", dict(REFUND, ref="AGAIN"), 409, "票不可操作")
    exchange = dict(MOVE, seat="C1", target="A1")
    assert post(paid, "actions", exchange)["delta"] == 2000
    # Replaying the first refund must not act on the second ticket now occupying A1.
    assert post(paid, "actions", REFUND, 200)["delta"] == -3000
    assert post(paid, "actions", CHECK)["delta"] == 0
    post(paid, "actions", dict(MOVE, ref="M2"), 409, "票不可操作")
    post(paid, "actions", dict(REFUND, ref="R2"), 409, "票不可操作")
    post(paid, "actions", dict(CHECK, ref="G2"), 409, "票不可操作")
    post(paid, "orders", dict(ORDER, ref="NEW", seats=["A1"]), 409, "座位已占用")
    assert desk(paid)["orders"] == [dict(
        ORDER, status="paid", charged=6000, refunded=3000, net=3000,
        tickets=[ticket("A1", 3000, "refunded"), ticket("A1", 3000, "used")])]


def test_same_price_move_and_full_refund_release_every_seat(paid):
    assert post(paid, "actions", dict(MOVE, target="A2"))["delta"] == 0
    post(paid, "actions", dict(MOVE, target="B2"), 409)
    post(paid, "actions", dict(REFUND, seat="A2"))
    post(paid, "actions", dict(REFUND, ref="LAST", seat="C1"))
    assert desk(paid)["orders"][0] == dict(
        ORDER, status="paid", charged=4000, refunded=4000, net=0,
        tickets=[ticket("A2", 3000, "refunded"), ticket("C1", 1000, "refunded")])
    post(paid, "orders", dict(ORDER, ref="REUSE", seats=["A1", "C1", "A2"]))


def simultaneous(count, send):
    barrier = Barrier(count, timeout=10)

    def start(index):
        barrier.wait()
        return send(index)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(start, range(count)))


def test_six_competing_parties_only_one_obtains_the_shared_seat(client):
    post(client, "shows", SHOW)
    bodies = [dict(ORDER, ref=f"O{i}", seats=[f"B{i}", "C1"]) for i in range(1, 7)]
    replies = simultaneous(6, lambda i: client.post("/api/orders", json=bodies[i]))
    statuses = [r.status_code for r in replies]
    assert sorted(statuses) == [201] + [409] * 5
    winner = statuses.index(201)
    assert desk(client)["orders"] == [replies[winner].json()]
    free = [body["seats"][0] for i, body in enumerate(bodies) if i != winner]
    post(client, "orders", dict(ORDER, seats=free))


def test_parallel_payment_and_cancellation_agree_with_terminal_state(held):
    verbs = ["pay", "cancel"] * 3
    replies = simultaneous(6, lambda i: held.post("/api/orders/O/" + verbs[i]))
    final, = desk(held)["orders"]
    assert final["status"] in {"paid", "cancelled"}
    for verb, response in zip(verbs, replies):
        if (verb == "pay") == (final["status"] == "paid"):
            assert response.status_code == 200 and response.json() == final
        else:
            assert response.status_code == 409


def test_parallel_refund_and_admission_replay_with_consistent_snapshots(paid):
    before = desk(paid)
    bodies = [REFUND, CHECK, None] * 3
    replies = simultaneous(9, lambda i: paid.post("/api/actions", json=bodies[i]) if bodies[i] else desk(paid))
    after = desk(paid)
    receipt, = after["actions"]
    assert receipt in (dict(REFUND, delta=-3000), dict(CHECK, delta=0))
    assert after["orders"][0]["net"] == 4000 + receipt["delta"]
    assert sorted(r.status_code for body, r in zip(bodies, replies) if body) == [200, 200, 201, 409, 409, 409]
    for body, reply in zip(bodies, replies):
        if not body:
            assert reply in (before, after)
        elif body["ref"] == receipt["ref"]:
            assert reply.json() == receipt
        else:
            assert reply.status_code == 409
