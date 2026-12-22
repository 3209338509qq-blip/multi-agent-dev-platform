"""Container end of the single-worker live test. Only the host has the upstream key."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import sys


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != self.server.auth:
            return self.send_error(403)
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 2_000_000:
            return self.send_error(413)
        request = json.loads(self.rfile.read(size))
        print(json.dumps(request), flush=True)
        status, body = json.loads(sys.stdin.readline())
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.auth = "Bearer " + sys.stdin.readline().strip()
        print(server.server_port, flush=True)
        server.serve_forever()
