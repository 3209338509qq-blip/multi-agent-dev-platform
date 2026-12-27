import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient

from app import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'orders.db'))
    with TestClient(app) as test_client:
        yield test_client


def receive(client, ref, sku, qty):
    resp = client.post('/api/receipts', json={'ref': ref, 'sku': sku, 'qty': qty})
    assert resp.status_code == 201
    return resp.json()


def create_order(client, ref, items):
    resp = client.post('/api/orders', json={'ref': ref, 'items': items})
    assert resp.status_code == 201
    return resp.json()


def stock_of(client, sku):
    for row in client.get('/api/stock').json():
        if row['sku'] == sku:
            return row
    return None


def dashboard(client):
    response = client.get('/api/dashboard')
    assert response.status_code == 200
    snapshot = response.json()
    for key in ('stock', 'orders', 'returns'):
        rows = client.get(f'/api/{key}')
        assert rows.status_code == 200
        assert snapshot[key] == rows.json()
    return snapshot


def test_stock_initially_empty(client):
    assert client.get('/api/stock').json() == []


def test_receipt_creates_stock_row(client):
    body = receive(client, 'R1', 'SKU1', 10)
    assert body == {'ref': 'R1', 'sku': 'SKU1', 'qty': 10}
    assert client.get('/api/stock').json() == [
        {'sku': 'SKU1', 'on_hand': 10, 'reserved': 0, 'available': 10}
    ]


def test_receipt_replay_and_conflict(client):
    receive(client, 'R1', 'SKU1', 10)
    replay = client.post('/api/receipts', json={'ref': 'R1', 'sku': 'SKU1', 'qty': 10})
    assert replay.status_code == 200
    assert replay.json() == {'ref': 'R1', 'sku': 'SKU1', 'qty': 10}
    assert stock_of(client, 'SKU1')['on_hand'] == 10
    conflict = client.post('/api/receipts', json={'ref': 'R1', 'sku': 'SKU1', 'qty': 9})
    assert conflict.status_code == 409
    assert stock_of(client, 'SKU1')['on_hand'] == 10


@pytest.mark.parametrize('bad_qty', ['5', 5.0, True, 0, 1001])
def test_receipt_rejects_bad_qty(client, bad_qty):
    resp = client.post('/api/receipts', json={'ref': 'R1', 'sku': 'SKU1', 'qty': bad_qty})
    assert resp.status_code == 422


@pytest.mark.parametrize('bad_ref', ['a1', 'A1B2C3D4E5F6G7H8I', '', 'A-1'])
def test_receipt_rejects_bad_ref(client, bad_ref):
    resp = client.post('/api/receipts', json={'ref': bad_ref, 'sku': 'SKU1', 'qty': 5})
    assert resp.status_code == 422


def test_order_validation_rules(client):
    receive(client, 'R1', 'SKU1', 10)
    assert client.post('/api/orders', json={'ref': 'O1', 'items': []}).status_code == 422
    dup = client.post(
        '/api/orders',
        json={'ref': 'O1', 'items': [{'sku': 'SKU1', 'qty': 1}, {'sku': 'SKU1', 'qty': 2}]},
    )
    assert dup.status_code == 422
    too_many = client.post(
        '/api/orders',
        json={'ref': 'O1', 'items': [{'sku': 'SKU%d' % i, 'qty': 1} for i in range(9)]},
    )
    assert too_many.status_code == 422
    bool_qty = client.post('/api/orders', json={'ref': 'O1', 'items': [{'sku': 'SKU1', 'qty': True}]})
    assert bool_qty.status_code == 422
    assert client.get('/api/orders').json() == []
    assert stock_of(client, 'SKU1')['reserved'] == 0


def test_order_reserves_available_stock(client):
    receive(client, 'R1', 'SKU1', 10)
    body = create_order(client, 'O1', [{'sku': 'SKU1', 'qty': 6}])
    assert body == {
        'ref': 'O1',
        'status': 'pending',
        'items': [{'sku': 'SKU1', 'qty': 6, 'returned': 0}],
    }
    row = stock_of(client, 'SKU1')
    assert (row['on_hand'], row['reserved'], row['available']) == (10, 6, 4)


def test_order_insufficient_rolls_back_all_items(client):
    receive(client, 'R1', 'SKU1', 10)
    resp = client.post(
        '/api/orders',
        json={'ref': 'O1', 'items': [{'sku': 'SKU1', 'qty': 6}, {'sku': 'SKU2', 'qty': 3}]},
    )
    assert resp.status_code == 409
    assert resp.json()['detail'] == '可用库存不足'
    assert stock_of(client, 'SKU1')['reserved'] == 0
    assert stock_of(client, 'SKU2') is None
    assert client.get('/api/orders').json() == []
    resp2 = client.post('/api/orders', json={'ref': 'O2', 'items': [{'sku': 'SKU1', 'qty': 11}]})
    assert resp2.status_code == 409
    assert stock_of(client, 'SKU1')['reserved'] == 0
    # 失败不占单号，O1 仍可正常使用
    retry = create_order(client, 'O1', [{'sku': 'SKU1', 'qty': 1}])
    assert retry['ref'] == 'O1'


def test_order_replay_identical_and_conflict(client):
    receive(client, 'R1', 'SKU1', 10)
    receive(client, 'R2', 'SKU2', 10)
    create_order(client, 'O1', [{'sku': 'SKU1', 'qty': 6}])
    replay = client.post('/api/orders', json={'ref': 'O1', 'items': [{'sku': 'SKU1', 'qty': 6}]})
    assert replay.status_code == 200
    assert replay.json()['status'] == 'pending'
    assert stock_of(client, 'SKU1')['reserved'] == 6
    conflict = client.post('/api/orders', json={'ref': 'O1', 'items': [{'sku': 'SKU1', 'qty': 5}]})
    assert conflict.status_code == 409
    assert stock_of(client, 'SKU1')['reserved'] == 6
    # 明细顺序不同视为不同内容
    create_order(client, 'O2', [{'sku': 'SKU1', 'qty': 1}, {'sku': 'SKU2', 'qty': 2}])
    reordered = client.post(
        '/api/orders',
        json={'ref': 'O2', 'items': [{'sku': 'SKU2', 'qty': 2}, {'sku': 'SKU1', 'qty': 1}]},
    )
    assert reordered.status_code == 409
    assert stock_of(client, 'SKU2')['reserved'] == 2


def test_ship_deducts_stock_and_conflicts(client):
    receive(client, 'R1', 'A', 10)
    receive(client, 'R2', 'B', 4)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}, {'sku': 'B', 'qty': 3}])
    ship = client.post('/api/orders/O1/ship')
    assert ship.status_code == 200
    assert ship.json()['status'] == 'shipped'
    assert (stock_of(client, 'A')['on_hand'], stock_of(client, 'A')['reserved']) == (4, 0)
    assert (stock_of(client, 'B')['on_hand'], stock_of(client, 'B')['reserved']) == (1, 0)
    again = client.post('/api/orders/O1/ship')
    assert again.status_code == 200
    assert again.json()['status'] == 'shipped'
    assert stock_of(client, 'A')['on_hand'] == 4
    cancel = client.post('/api/orders/O1/cancel')
    assert cancel.status_code == 409
    assert client.post('/api/orders/NOPE/ship').status_code == 404


def test_cancel_releases_reserved(client):
    receive(client, 'R1', 'A', 10)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}])
    cancel = client.post('/api/orders/O1/cancel')
    assert cancel.status_code == 200
    assert cancel.json()['status'] == 'cancelled'
    assert (stock_of(client, 'A')['on_hand'], stock_of(client, 'A')['reserved']) == (10, 0)
    again = client.post('/api/orders/O1/cancel')
    assert again.status_code == 200
    assert again.json()['status'] == 'cancelled'
    assert client.post('/api/orders/O1/ship').status_code == 409
    assert client.post('/api/orders/UNKNOWN/cancel').status_code == 404


def test_partial_and_full_returns(client):
    receive(client, 'R1', 'A', 10)
    receive(client, 'R2', 'B', 4)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}, {'sku': 'B', 'qty': 3}])
    assert client.post('/api/orders/O1/ship').status_code == 200
    r1 = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2})
    assert r1.status_code == 201
    assert r1.json() == {'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2}
    assert stock_of(client, 'A')['on_hand'] == 6
    assert stock_of(client, 'A')['reserved'] == 0
    orders = client.get('/api/orders').json()
    assert orders[0]['status'] == 'partial'
    assert orders[0]['items'] == [
        {'sku': 'A', 'qty': 6, 'returned': 2},
        {'sku': 'B', 'qty': 3, 'returned': 0},
    ]
    r2 = client.post('/api/returns', json={'ref': 'T2', 'order': 'O1', 'sku': 'A', 'qty': 4})
    assert r2.status_code == 201
    assert stock_of(client, 'A')['on_hand'] == 10
    assert client.get('/api/orders').json()[0]['status'] == 'partial'
    r3 = client.post('/api/returns', json={'ref': 'T3', 'order': 'O1', 'sku': 'B', 'qty': 3})
    assert r3.status_code == 201
    assert stock_of(client, 'B')['on_hand'] == 4
    final = client.get('/api/orders').json()[0]
    assert final['status'] == 'returned'
    assert final['items'] == [
        {'sku': 'A', 'qty': 6, 'returned': 6},
        {'sku': 'B', 'qty': 3, 'returned': 3},
    ]


def test_return_cannot_exceed_quantity(client):
    receive(client, 'R1', 'A', 10)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}])
    client.post('/api/orders/O1/ship')
    over = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 7})
    assert over.status_code == 409
    assert over.json()['detail'] == '超过可退数量'
    assert stock_of(client, 'A')['on_hand'] == 4
    ok = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 6})
    assert ok.status_code == 201
    assert stock_of(client, 'A')['on_hand'] == 10
    again = client.post('/api/returns', json={'ref': 'T2', 'order': 'O1', 'sku': 'A', 'qty': 1})
    assert again.status_code == 409
    assert again.json()['detail'] == '超过可退数量'
    assert stock_of(client, 'A')['on_hand'] == 10
    assert client.get('/api/orders').json()[0]['status'] == 'returned'


def test_return_requires_shipped_and_valid_order(client):
    receive(client, 'R1', 'A', 10)
    receive(client, 'R2', 'B', 5)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}])
    pending = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 1})
    assert pending.status_code == 409
    unknown = client.post('/api/returns', json={'ref': 'T1', 'order': 'NOPE', 'sku': 'A', 'qty': 1})
    assert unknown.status_code == 404
    client.post('/api/orders/O1/ship')
    wrong_sku = client.post('/api/returns', json={'ref': 'T2', 'order': 'O1', 'sku': 'B', 'qty': 1})
    assert wrong_sku.status_code == 409
    create_order(client, 'O2', [{'sku': 'B', 'qty': 2}])
    client.post('/api/orders/O2/cancel')
    cancelled = client.post('/api/returns', json={'ref': 'T3', 'order': 'O2', 'sku': 'B', 'qty': 1})
    assert cancelled.status_code == 409
    assert stock_of(client, 'B')['on_hand'] == 5


def test_return_replay_and_conflict(client):
    receive(client, 'R1', 'A', 10)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 6}])
    client.post('/api/orders/O1/ship')
    client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2})
    replay = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2})
    assert replay.status_code == 200
    assert replay.json() == {'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2}
    assert stock_of(client, 'A')['on_hand'] == 6
    conflict = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 1})
    assert conflict.status_code == 409
    assert stock_of(client, 'A')['on_hand'] == 6
    assert [row['ref'] for row in client.get('/api/returns').json()] == ['T1']


def test_return_rejects_bad_qty(client):
    resp = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': '2'})
    assert resp.status_code == 422
    resp2 = client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 2.5})
    assert resp2.status_code == 422


def test_lists_ordered_by_creation_desc(client):
    receive(client, 'R1', 'A', 10)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 2}])
    create_order(client, 'O2', [{'sku': 'A', 'qty': 3}])
    client.post('/api/orders/O1/ship')
    client.post('/api/returns', json={'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 1})
    client.post('/api/returns', json={'ref': 'T2', 'order': 'O1', 'sku': 'A', 'qty': 1})
    orders = client.get('/api/orders').json()
    assert [row['ref'] for row in orders] == ['O2', 'O1']
    assert orders[1]['status'] == 'returned'
    assert orders[0]['status'] == 'pending'
    returns = client.get('/api/returns').json()
    assert [row['ref'] for row in returns] == ['T2', 'T1']


def test_stock_row_kept_at_zero(client):
    receive(client, 'R1', 'A', 2)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 2}])
    client.post('/api/orders/O1/ship')
    assert stock_of(client, 'A') == {'sku': 'A', 'on_hand': 0, 'reserved': 0, 'available': 0}


@pytest.mark.parametrize('action', ['ship', 'cancel'])
@pytest.mark.parametrize('invalid', ['o1', 'O1-1', 'O' * 17])
def test_invalid_action_ref_cannot_change_pending_order(client, action, invalid):
    receive(client, 'R1', 'A', 1)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 1}])
    before = dashboard(client)
    assert client.post(f'/api/orders/{invalid}/{action}').status_code == 422
    assert dashboard(client) == before


@pytest.mark.parametrize(('qty', 'status'), [(1, 'partial'), (3, 'returned')])
def test_replay_after_return_preserves_other_reservations(client, qty, status):
    # 入库、订单和退货各自使用同一单号，重放时应返回各自的最新记录。
    receipt = receive(client, 'X1', 'A', 5)
    order = {'ref': 'X1', 'items': [{'sku': 'A', 'qty': 3}]}
    create_order(client, **order)
    create_order(client, 'HOLD', [{'sku': 'A', 'qty': 2}])
    assert client.post('/api/orders/X1/ship').status_code == 200
    refund = {'ref': 'X1', 'order': 'X1', 'sku': 'A', 'qty': qty}
    assert client.post('/api/returns', json=refund).status_code == 201
    before = dashboard(client)
    assert before['stock'] == [{'sku': 'A', 'on_hand': 2 + qty, 'reserved': 2, 'available': qty}]
    assert before['returns'] == [refund]
    hold, sale = before['orders']
    assert hold['ref'] == 'HOLD' and hold['status'] == 'pending'
    assert sale == {'ref': 'X1', 'status': status, 'items': [{'sku': 'A', 'qty': 3, 'returned': qty}]}
    # 同号错误重试不能覆盖原记录，之后按原请求重放仍应成功。
    for path, conflict in [
        ('receipts', {**receipt, 'qty': 6}),
        ('orders', {**order, 'items': [{'sku': 'A', 'qty': 1}]}),
        ('returns', {**refund, 'qty': 2}),
    ]:
        assert client.post(f'/api/{path}', json=conflict).status_code == 409
        assert dashboard(client) == before
    for path, body, expected in [
        ('receipts', receipt, receipt), ('orders', order, sale),
        ('returns', refund, refund), ('orders/X1/ship', None, sale),
    ]:
        response = client.post(f'/api/{path}', json=body)
        assert response.status_code == 200
        assert response.json() == expected
        assert dashboard(client) == before
    assert client.post('/api/orders/X1/cancel').status_code == 409
    assert dashboard(client) == before


def test_failed_return_can_be_retried_with_same_ref_after_shipping(client):
    receive(client, 'R1', 'A', 4)
    create_order(client, 'O1', [{'sku': 'A', 'qty': 2}])
    refund = {'ref': 'T1', 'order': 'O1', 'sku': 'A', 'qty': 1}
    pending = dashboard(client)
    assert client.post('/api/returns', json=refund).status_code == 409
    assert dashboard(client) == pending
    assert client.post('/api/orders/O1/ship').status_code == 200
    assert client.post('/api/returns', json=refund).status_code == 201
    state = dashboard(client)
    assert state['returns'] == [refund]
    assert state['stock'] == [{'sku': 'A', 'on_hand': 3, 'reserved': 0, 'available': 3}]
    assert state['orders'][0]['items'][0]['returned'] == 1



def test_dashboard_keeps_one_snapshot_during_a_concurrent_shipment(client, monkeypatch):
    """Let an independent writer commit exactly between the two dashboard reads."""
    from contextlib import closing
    import app as service

    receive(client, 'IN1', 'A', 9)
    create_order(client, 'OD1', [{'sku': 'A', 'qty': 5}])
    before = dashboard(client)
    # WAL permits the writer to finish even while the reader holds a transaction.
    with closing(service.connect()) as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    stock = service.stock

    def stock_then_ship(db):
        rows = stock(db)
        service.ship_order('OD1')
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(service, 'stock', stock_then_ship)
        assert client.get('/api/dashboard').json() == before
    after = dashboard(client)
    assert after['orders'][0]['status'] == 'shipped'
    assert after['stock'] == [{'sku': 'A', 'on_hand': 4, 'reserved': 0, 'available': 4}]


def test_order_listing_avoids_per_order_queries(client, monkeypatch):
    import app as service

    receive(client, 'IN1', 'SKU1', 30)
    for index in range(12):
        create_order(client, f'OD{index}', [{'sku': 'SKU1', 'qty': 1}])
    queries = []
    connect = service.connect

    def observed_connection():
        db = connect()
        db.set_trace_callback(queries.append)
        return db

    monkeypatch.setattr(service, 'connect', observed_connection)
    assert len(client.get('/api/orders').json()) == 12
    assert len([sql for sql in queries if sql.lstrip().upper().startswith('SELECT')]) == 1
