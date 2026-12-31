"""The long comparison must detect shared mistakes without a live provider or Docker."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def rail(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import compare_rail
    return compare_rail


@pytest.mark.parametrize("mistake", ["both", "example", "ledger"])
def test_shared_wrong_answers_and_stale_desks_are_not_consensus(rail, mistake):
    def client(name):
        def respond(request):
            if request.url.path == "/api/desk":
                return httpx.Response(200, json=dict(trains=[], orders=[], actions=[]))
            body = json.loads(request.content)
            if mistake in ("both", name):
                body["rate"] = True  # compares equal to 1 under plain dict equality
            return httpx.Response(201, json=body)

        return httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test")

    with client("delivery") as live, client("example") as demo:
        expected = "example" if mistake == "example" else "delivery"
        with pytest.raises(RuntimeError, match=f"{expected} failed at write 1") as error:
            rail.Comparison(live, demo).run({})
        assert isinstance(error.value.__cause__, AssertionError)
        assert ("GET /api/desk" in str(error.value)) == (mistake == "ledger")


def test_reproducible_schedule_replays_current_orders_and_original_receipts(rail, monkeypatch):
    from rail_ledger import validate_desk

    def trace():
        trial = rail.Comparison(None, None)
        traffic, restarts = [], []
        for target in trial.targets.values():
            monkeypatch.setattr(target, "post", lambda *args: traffic.append(deepcopy(args)))
            monkeypatch.setattr(target, "desk", lambda: trial.ledger.expected)
            monkeypatch.setattr(target, "seats", lambda *args: traffic.append(args))

        def restart():
            assert validate_desk(trial.ledger.expected) == trial.ledger.expected
            restarts.append(trial.writes)

        report = trial.run(dict.fromkeys((120, 240, 360), restart))
        assert restarts == [128, 248, 368]
        assert report["mutations"] == sum(report["statuses"].values()) == 488
        assert report["availability"] == 480
        assert all(report["errors"][k] for k in (rail.BUSY, rail.STALE, rail.OUT_OF_TURN))
        assert len(traffic) == 2 * (488 + 480)
        assert traffic[::2] == traffic[1::2]
        assert any(path == rail.ORDERS and status == 200 and response["version"] > 0
                   for path, _, status, response in traffic)
        receipts = {r["ref"]: r for r in trial.ledger.expected["actions"]}
        replayed = [res for path, _, status, res in traffic if path == rail.ACTIONS and status == 200]
        assert replayed and all(res == receipts[res["ref"]] for res in replayed)
        return report, traffic

    assert trace() == trace()


@pytest.mark.parametrize("stage", ["unverified", "rejection", "teardown", "success"])
def test_publish_only_after_clean_shutdown(rail, stage, tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(rail, "read_delivery", lambda *_: ({"browser_verified": stage != "unverified"}, b"raw"))
    monkeypatch.setattr(rail, "check_browser_origin", lambda *_: events.append("origin"))
    monkeypatch.setattr(rail, "source_zip", lambda *_: b"demo")

    @contextmanager
    def deploy(root, scenario, data):
        assert root == tmp_path and scenario == "rail"
        events.append(data)
        try:
            yield data, lambda: None
        finally:
            events.append(b"closed " + data)
            if data == b"demo" and stage == "teardown":
                raise RuntimeError("teardown")

    def run(self, restarts):
        assert set(restarts) == {120, 240, 360}
        if stage == "rejection":
            raise RuntimeError("rejection")
        return {"seed": rail.SEED}

    monkeypatch.setattr(rail, "deployment", deploy)
    monkeypatch.setattr(rail.Comparison, "run", run)
    report = tmp_path / "rail-comparison.json"
    original = tmp_path / "evidence.json"
    original.write_text("unchanged")
    report.symlink_to(original)
    if stage == "success":
        rail.compare(tmp_path)
        assert not report.is_symlink()
        result = json.loads(report.read_text())
        assert result["delivery"] == sha256(b"raw").hexdigest()
        assert result["example"] == sha256(b"demo").hexdigest()
    else:
        with pytest.raises(SystemExit if stage == "unverified" else RuntimeError):
            rail.compare(tmp_path)
        assert report.is_symlink()
    assert original.read_text() == "unchanged"
    assert events == ["origin"] + ([] if stage == "unverified" else [b"raw", b"demo", b"closed demo", b"closed raw"])
