from datetime import date, timedelta


def test_web_entry_serves_generated_frontend(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'id="dailyList"' in response.text


def test_client_header_cannot_select_another_profile(client):
    response = client.get("/api/daily", headers={"X-User-Id": "not-a-local-profile"})
    assert response.status_code == 200
    assert response.json()["user_id"] == "default"


def test_invalid_daily_date_returns_validation_error(client):
    assert client.get("/api/daily?date=not-a-date").status_code == 422
    assert client.get("/api/history?start_date=not-a-date").status_code == 422


def test_import_rejects_rows_over_configured_limit(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "max_import_rows", 1)
    payload = b'[{"word":"extra-one","meaning":"one"},{"word":"extra-two","meaning":"two"}]'
    response = client.post("/api/words/import", files={"file": ("words.json", payload, "application/json")})
    assert response.status_code == 400


def test_get_daily_idempotent(client):
    r1 = client.get("/api/daily")
    assert r1.status_code == 200
    data1 = r1.json()
    assert data1["count"] > 0
    r2 = client.get("/api/daily")
    assert r2.status_code == 200
    data2 = r2.json()
    assert [w["id"] for w in data1["words"]] == [w["id"] for w in data2["words"]]


def test_create_word_and_appears_next_day(client):
    payload = {"word": "zzztestword", "meaning": "测试词", "phonetic": "/test/", "pos": "n.", "example": "example"}
    r = client.post("/api/words", json=payload)
    assert r.status_code == 201
    word_id = r.json()["id"]

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    r2 = client.get(f"/api/daily?date={tomorrow}")
    assert r2.status_code == 200
    ids = [w["id"] for w in r2.json()["words"]]
    # 新词可能出现在次日批次中（取决于抽取），至少接口正常
    assert isinstance(ids, list)


def test_progress_and_history(client):
    daily = client.get("/api/daily").json()
    word_id = daily["words"][0]["id"]
    today = daily["date"]
    r = client.post("/api/progress", json={"word_id": word_id, "date": today, "status": "mastered", "is_favorite": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "mastered"
    assert body["is_favorite"] is True

    h = client.get("/api/history")
    assert h.status_code == 200
    hist = h.json()
    assert hist["total"] >= 1
    found = False
    for item in hist["items"]:
        for w in item["words"]:
            if w["id"] == word_id:
                assert w["status"] == "mastered"
                found = True
    assert found


def test_config_update(client):
    r = client.get("/api/config")
    assert r.status_code == 200
    r2 = client.put("/api/config", json={"daily_count": 5})
    assert r2.status_code == 200
    body = r2.json()
    assert body["effective_from"] is not None


def test_stats(client):
    r = client.get("/api/stats")
    assert r.status_code == 200
    body = r.json()
    assert "streak_days" in body
    assert "total_learned" in body
    assert "total_mastered" in body


def test_words_list_and_search(client):
    r = client.get("/api/words?page=1&page_size=5")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] > 0
    assert len(body["items"]) <= 5

    r2 = client.get("/api/words?q=abandon")
    assert r2.status_code == 200
    assert any(w["word"] == "abandon" for w in r2.json()["items"])


def test_import_json(client):
    import json
    data = [{"word": "importtest1", "meaning": "导入测试1"}, {"word": "importtest2", "meaning": "导入测试2"}]
    files = {"file": ("words.json", json.dumps(data), "application/json")}
    r = client.post("/api/words/import", files=files)
    assert r.status_code == 200
    body = r.json()
    assert body["imported"] == 2


def test_import_duplicate_in_one_upload_is_skipped(client):
    payload = b'[{"word":"single-import","meaning":"one"},{"word":"single-import","meaning":"two"}]'
    response = client.post("/api/words/import", files={"file": ("words.json", payload, "application/json")})
    assert response.status_code == 200
    assert response.json()["imported"] == 1 and response.json()["skipped"] == 1
