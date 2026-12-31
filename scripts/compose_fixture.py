"""Loopback-only OpenAI-compatible responses for the isolated Compose test."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


DEPENDENCIES = {
    "architect": [], "backend": ["architect"], "frontend": ["architect"],
    "test": ["backend", "frontend"], "review": ["test"], "git": ["review"],
}
RESPONSES = {
    "PM Agent": {
        "project_name": "双倍计算器", "requirements": [{"id": "FR-1", "description": "返回两倍"}],
        "acceptance_criteria": ["输入 3 得到 6"],
        "tasks": [{"role": role, "title": role, "description": role, "depends_on": deps}
                  for role, deps in DEPENDENCIES.items()],
    },
    "Architect Agent": {
        "tech_stack": {"backend": "Python", "frontend": "HTML"},
        "api_design": [], "database_schema": [], "architecture_doc": "# Double\nPure function.",
    },
    "Backend Agent": {
        "files": [
            {"path": "calc.py", "content": "def double(n):\n    return n * 2\n"},
            {"path": "tests/test_calc.py", "content":
                "from calc import double\n\ndef test_double():\n    assert double(3) == 6\n"},
            {"path": "requirements.txt", "content": "# No runtime dependencies\n"},
        ],
        "summary": "Double",
    },
    "负责两阶段交付的第一阶段": {
        "files": [
            {"path": "app.py", "content": "def double(n):\n    return n * 2\n"},
            {"path": "requirements.txt", "content": "# No runtime dependencies\n"},
        ],
    },
    "负责两阶段交付的第二阶段": {
        "files": [{"path": "tests/test_app.py", "content":
                   "from app import double\n\ndef test_double():\n    assert double(3) == 6\n"}],
    },
    "Frontend Agent": {
        "files": [{"path": "index.html", "content": "<!doctype html><title>Double</title><p>3 × 2 = 6</p>"}],
        "summary": "Example",
    },
    "Review Agent": {"verdict": "APPROVE", "issues": [], "summary": "OK", "report": "# Approved"},
}


class Fixture(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer fixture-key":
            return self.send_error(403)
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = request["messages"][0]["content"]
        output = next((value for role, value in RESPONSES.items() if role in prompt), None)
        if output is None:
            return self.send_error(400)
        message = {"role": "assistant", "content": json.dumps(output, ensure_ascii=False)}
        response = {"model": request["model"], "choices": [{"message": message, "finish_reason": "stop"}]}
        # Mix a reported call and an unreported call within one backend attempt.
        if "负责两阶段交付的第二阶段" not in prompt:
            response["usage"] = {"prompt_tokens": 17, "completion_tokens": 19, "total_tokens": 36}
        data = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8765), Fixture).serve_forever()
