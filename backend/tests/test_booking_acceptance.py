"""No model calls or deployments. Check the acceptance harness also catches false positives."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import httpx
import pytest


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))


@pytest.mark.parametrize("problem", [None, "files", "runs", "hidden_runs", "missing_total", "no_start", "restart", "failed"])
async def test_booking_requires_an_empty_project_and_one_start(problem):
    from live_delivery import BOOKING, run_project

    runs = []

    def response(request):
        path = request.url.path
        if path == "/api/projects":
            assert json.loads(request.content)["config"] == {"skill_ids": []}
            return httpx.Response(201, json={"id": "new"})
        if path.endswith("/artifacts"):
            return httpx.Response(200, json={"files": ["old"] if problem == "files" else []})
        if path.endswith("/runs"):
            runs_page = {"items": [{}] if problem == "runs" else []}
            if problem != "missing_total":
                runs_page["total"] = 1 if problem in ("runs", "hidden_runs") else 0
            return httpx.Response(200, json=runs_page)
        if path.endswith("/run"):
            runs.append(path)
            return httpx.Response(202)
        if path.endswith("/events"):
            starts = {"no_start": 0, "restart": 2}.get(problem, 1)
            events = ["project_created"] + ["project_started"] * starts
            events.append("project_failed" if problem == "failed" else "project_completed")
            return httpx.Response(200, json=[{"seq": n, "type": kind, "payload": None} for n, kind in enumerate(events, 1)])
        assert path == "/api/projects/new"
        return httpx.Response(200, json={"tasks": []})

    async with httpx.AsyncClient(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        for options in ({"prepare_workspace": lambda _: pytest.fail("seeded")}, {"repair_seconds": 10}):
            with pytest.raises(ValueError, match="fresh"):
                await run_project(client, BOOKING, **options)
        if problem:
            with pytest.raises(RuntimeError, match="empty|exactly one|project_failed"):
                await run_project(client, BOOKING)
        else:
            *_, payload = await run_project(client, BOOKING)
            assert payload["fresh_run"] == {"initial_files": 0, "initial_runs": 0, "starts": 1}
    assert len(runs) == (0 if problem in ("files", "runs", "hidden_runs", "missing_total") else 1)


@pytest.mark.parametrize("change", [
    {"scenario": "inventory"}, {"delivery_sha256": None}, {"previous_failure": {}},
    {"starting_archive_sha256": "abc"}, {"fresh_run": {"initial_files": 0, "initial_runs": 0, "starts": 2}},
])
def test_replay_rejects_wrong_or_continued_delivery(tmp_path, monkeypatch, change):
    import verify_booking

    (tmp_path / "delivery.zip").write_bytes(b"snapshot")
    receipt = tmp_path / "evidence.json"
    original = json.dumps({
        "scenario": "booking", "delivery_sha256": sha256(b"snapshot").hexdigest(),
        "fresh_run": {"initial_files": 0, "initial_runs": 0, "starts": 1}, **change,
    })
    receipt.write_text(original)
    monkeypatch.setattr(sys, "argv", ["verify_booking", str(tmp_path)])
    monkeypatch.setattr(verify_booking, "deployment", lambda *args: pytest.fail("invalid deployment"))
    with pytest.raises(SystemExit, match="delivery|checksum|fresh"):
        verify_booking.main()
    assert receipt.read_text() == original


@pytest.mark.parametrize("fault", [
    None, "oversold", "duplicate", "double_cancel", "wrong_receipt", "wrong_promotion", "counts",
])
def test_booking_contention_checks_individual_decisions_and_fifo(monkeypatch, fault):
    import verify_booking

    # Deterministic response order for fault injection. Real checks use a barrier and two API workers.
    monkeypatch.setattr(verify_booking, "together", lambda n, fn: [fn(i) for i in range(n)])
    ledger = []
    final = False
    deletes = 0

    def response(request):
        nonlocal final, deletes
        if request.url.path == "/api/sessions":
            if request.method == "POST":
                return httpx.Response(201, json={})
            return httpx.Response(200, json=[{"code": "RACE0", "capacity": 3, "confirmed": 3,
                                             "waiting": 9 if fault == "counts" else 8}])
        if request.method == "POST":
            if len(ledger) >= 13:
                return httpx.Response(201 if fault == "duplicate" else 409)
            user = json.loads(request.content)["user"]
            status = "confirmed" if len(ledger) < (4 if fault == "oversold" else 3) else "waiting"
            ledger.append({"id": len(ledger) + 1, "user": user, "status": status})
            return httpx.Response(201, json=ledger[-1])
        if request.method == "DELETE":
            final = True
            deletes += 1
            entry = ledger[int(request.url.path.split("/")[-1]) - 1]
            if entry["status"] == "cancelled":
                extra = fault == "double_cancel" or (fault == "wrong_receipt" and deletes == 3)
                return httpx.Response(200 if extra else 409)
            entry["status"] = "cancelled"
            next(row for row in ledger if row["status"] == "waiting")["status"] = "confirmed"
            return httpx.Response(409 if fault == "wrong_receipt" and deletes == 2 else 200)
        if final and fault == "wrong_promotion":
            ledger[4]["status"], ledger[5]["status"] = "waiting", "confirmed"
        return httpx.Response(200, json=ledger)

    with httpx.Client(base_url="http://local", transport=httpx.MockTransport(response)) as client:
        checks = verify_booking.BookingChecks(client)
        if fault:
            with pytest.raises(AssertionError, match="Booking check failed"):
                checks.contention(batches=1)
        else:
            assert checks.contention(batches=1)["signups"] == 12
            assert len(checks.passed) == 5
