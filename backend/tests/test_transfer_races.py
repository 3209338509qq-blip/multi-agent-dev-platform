"""Inject bad HTTP results into the external transfer verifier, without a live service."""
import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def verifier(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import verify_transfer
    return verify_transfer


@pytest.mark.parametrize("reverse,fault", [
    (False, None), (True, None),
    (False, "repeat_created"), (True, "boolean_qty"), (False, "wrong_winner"),
    (True, "lost_winner"), (False, "double_debit"), (False, "double_credit"),
    (True, "swapped_terminal_responses"), (False, "wrong_terminal_record"),
    (False, "lost_terminal"), (True, "reordered_terminal"), (True, "mutated_other_sku"),
])
def test_contention_cross_checks_each_response_with_both_ledgers(verifier, monkeypatch, reverse, fault):
    # Exercise both first-writer outcomes. Responses remain indexed by request,
    # exactly as with the real barrier and pool, independent of completion order.
    def schedule(count, submit):
        indices = range(count)
        results = [None] * count
        for i in reversed(indices) if reverse else indices:
            results[i] = submit(i)
        return results

    monkeypatch.setattr(verifier, "together", schedule)
    stock, orders = {}, {}
    terminal_calls = []

    def response(request):
        path = request.url.path
        if path == "/api/receipts":
            body = json.loads(request.content)
            warehouse = body["warehouse"]
            replay = warehouse in stock
            stock.setdefault(warehouse, body["qty"])
            return httpx.Response(200 if replay and fault != "repeat_created" else 201, json=body)
        if path == "/api/stock":
            rows = []
            for warehouse, qty in stock.items():
                held = sum(o["qty"] for o in orders.values() if o["source"] == warehouse and o["status"] == "pending")
                rows.append(dict(warehouse=warehouse, sku="X", on_hand=qty, reserved=held, available=qty - held))
            if fault == "mutated_other_sku":
                units = 2 if terminal_calls else 3
                rows.append(dict(warehouse="C0", sku="Y", on_hand=units, reserved=0, available=units))
            return httpx.Response(200, json=rows)
        if path == "/api/transfers":
            if request.method == "GET":
                rows = list(reversed(orders.values()))
                if len(rows) > 1 and fault == "lost_winner":
                    rows.pop(0)
                if terminal_calls and fault == "lost_terminal":
                    rows.pop()
                if terminal_calls and fault == "reordered_terminal":
                    rows.reverse()
                return httpx.Response(200, json=rows)
            body = json.loads(request.content)
            ref = body["ref"]
            if ref in orders:
                row = dict(orders[ref], qty=True) if fault == "boolean_qty" else orders[ref]
                return httpx.Response(200, json=row)
            if len(orders) == stock[body["source"]]:
                return httpx.Response(409, json={"detail": "可用库存不足"})
            orders[ref] = dict(body, status="pending")
            # The record count and reserved sum are correct, but the wrong order was persisted.
            if len(orders) == 2 and fault == "wrong_winner":
                orders[ref]["ref"] = "OTHER"
            return httpx.Response(201, json=dict(body, status="pending"))

        ref, action = path.split("/")[-2:]
        order = orders[ref]
        status = {"receive": "received", "cancel": "cancelled"}[action]
        if order["status"] == "pending":
            order["status"] = status
            if status == "received":
                stock[order["source"]] -= 2 if fault == "double_debit" else 1
                stock[order["target"]] = 2 if fault == "double_credit" else 1
        terminal_calls.append(action)
        accepted = status == order["status"]
        if fault == "swapped_terminal_responses" and len(terminal_calls) <= 2:
            accepted = not accepted  # The wrong writer got a conflict, with unchanged totals.
        row = dict(order, ref="OTHER") if fault == "wrong_terminal_record" else order
        return httpx.Response(200 if accepted else 409, json=row)

    with httpx.Client(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        checks = verifier.TransferChecks(client)
        if fault:
            with pytest.raises(AssertionError, match="Transfer check failed|Stock inconsistent|missing or reordered"):
                checks.contention(batches=1)
        else:
            result = checks.contention(batches=1)
            assert (result["requests"], result["accepted_competing"], result["rejected_competing"]) == (32, 5, 3)
            assert orders["C0"]["status"] == ("cancelled" if reverse else "received")


@pytest.mark.parametrize("fault", ["reserved", "duplicate_order", "duplicate_stock", "missing_stock", "float", "bool"])
def test_state_rejects_inconsistent_stock_and_order_snapshots(verifier, fault):
    pending = dict(ref="A1", source="A", target="B", sku="X", qty=1, status="pending")
    stock = dict(warehouse="A", sku="X", on_hand=3, reserved=1, available=2)
    if fault == "reserved":
        stock.update(reserved=2, available=1)  # Balances add up but disagree with outstanding holds.
    if fault == "float":
        stock["available"] = 2.0
    if fault == "bool":
        pending["qty"] = True
    responses = {
        "/api/stock": [] if fault == "missing_stock" else [stock] * (2 if fault == "duplicate_stock" else 1),
        "/api/transfers": [pending] * (2 if fault == "duplicate_order" else 1),
    }
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=responses[r.url.path]))
    with httpx.Client(base_url="http://local", transport=transport) as client:
        with pytest.raises(AssertionError, match="Stock inconsistent|Missing stock|Invalid transfer"):
            verifier.TransferChecks(client).state()
