"""三层记忆服务（线程安全 + 原子写 JSON 持久化）。

Project Memory: 项目背景、技术决策、验收标准
Task Memory:     任务输入/输出/状态历史
Agent Memory:    各角色历史操作摘要
"""
from __future__ import annotations
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger("madp.memory")
_LOCK = threading.RLock()


class MemoryService:
    def __init__(self, workspace_root: str) -> None:
        self._workspace_root = Path(workspace_root)

    def _memory_path(self, project_id: str) -> Path:
        return self._workspace_root / "projects" / project_id / ".agent" / "memory.json"

    def _load(self, project_id: str) -> dict[str, Any]:
        path = self._memory_path(project_id)
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                logger.warning("corrupt memory file: %s", path)
        return {"project": {}, "tasks": {}, "agents": {}}

    def _save(self, project_id: str, data: dict[str, Any]) -> None:
        path = self._memory_path(project_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".memory-", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def get_project_memory(self, project_id: str) -> dict[str, Any]:
        with _LOCK:
            return self._load(project_id).get("project", {})

    def set_project_memory(self, project_id: str, key: str, value: Any) -> None:
        with _LOCK:
            data = self._load(project_id)
            data.setdefault("project", {})[key] = value
            self._save(project_id, data)

    def get_task_memory(self, project_id: str, task_id: str) -> dict[str, Any]:
        with _LOCK:
            return self._load(project_id).get("tasks", {}).get(task_id, {})

    def set_task_memory(self, project_id: str, task_id: str, key: str, value: Any) -> None:
        with _LOCK:
            data = self._load(project_id)
            data.setdefault("tasks", {}).setdefault(task_id, {})[key] = value
            self._save(project_id, data)

    def get_agent_memory(self, project_id: str, role: str, limit: int = 5) -> list[dict[str, Any]]:
        with _LOCK:
            entries = self._load(project_id).get("agents", {}).get(role, [])
            return entries[-limit:]

    def append_agent_memory(self, project_id: str, role: str, entry: dict[str, Any]) -> None:
        with _LOCK:
            data = self._load(project_id)
            data.setdefault("agents", {}).setdefault(role, []).append(entry)
            self._save(project_id, data)
