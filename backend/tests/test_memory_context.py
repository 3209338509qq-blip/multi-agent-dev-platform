import json

from app.services.memory import MemoryService


def test_attempt_reads_three_scopes_once_and_keeps_recent_history(tmp_path, monkeypatch):
    memory = MemoryService(str(tmp_path))
    memory.update_project_memory("p", {"name": "test", "pm_output": {"tasks": []}})
    memory.set_task_memory("p", "t", "file", "index.html")
    for i in range(8):
        memory.append_agent_memory("p", "frontend", {"number": i})
    calls = []
    original = memory._load

    def read(pid):
        calls.append(pid)
        return original(pid)

    monkeypatch.setattr(memory, "_load", read)
    snapshot = memory.context("p", "t", "frontend")
    assert calls == ["p"]
    assert snapshot["project_memory"]["name"] == "test"
    assert snapshot["task_memory"] == {"file": "index.html"}
    assert [item["number"] for item in snapshot["agent_memory"]] == list(range(3, 8))
    assert memory.context("p", "other", "backend")["agent_memory"] == []


def test_malformed_scope_does_not_discard_valid_ones(tmp_path):
    memory = MemoryService(str(tmp_path))
    path = tmp_path / "projects/p/.agent/memory.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"tasks": [], "agents": {"pm": None}, "project": {"name": "demo"}}))
    memory.append_agent_memory("p", "pm", {"status": "success"})
    assert memory.context("p", "t", "pm") == {
        "project_memory": {"name": "demo"}, "task_memory": {}, "agent_memory": [{"status": "success"}],
    }
