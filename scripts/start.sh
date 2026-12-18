#!/usr/bin/env bash
# One supervisor for "make start", the macOS launcher, and development mode.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
backend_url="http://127.0.0.1:$BACKEND_PORT"
frontend_url="http://127.0.0.1:$FRONTEND_PORT"
backend_pid=""
frontend_pid=""

for cmd in uv node npm curl; do
  command -v "$cmd" >/dev/null || { echo "缺少命令 $cmd，请先安装。"; exit 1; }
done

(cd backend && uv sync --frozen --inexact)
if [[ ! -x frontend/node_modules/.bin/vite || frontend/package-lock.json -nt frontend/node_modules/.package-lock.json ]]; then
  (cd frontend && npm ci)
fi

echo "MADP 多 Agent 研发工作台"
[[ -f .env ]] || echo "可在工作台右上角配置模型，保存后会自动生成 .env。"

# Check both ports before FastAPI opens the database and recovers interrupted runs.
backend/.venv/bin/python - "$BACKEND_PORT" "$FRONTEND_PORT" <<'PY'
import socket
import sys
ports = sys.argv[1:]
if not all(p.isascii() and p.isdecimal() and 1 <= int(p) <= 65535 for p in ports):
    raise SystemExit("端口必须为 1 到 65535 的整数")
if int(ports[0]) == int(ports[1]):
    raise SystemExit("前端与后端需要使用不同端口")
for port in ports:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", int(port)))
        except OSError:
            raise SystemExit(f"端口 {port} 已被占用，请检查已启动的服务或修改 BACKEND_PORT / FRONTEND_PORT") from None
PY

cleanup() {
  local pid
  for pid in "$frontend_pid" "$backend_pid"; do
    if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  done
  wait 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

backend_args=(app.main:app --host 127.0.0.1 --port "$BACKEND_PORT")
if [[ "${MADP_RELOAD:-0}" == 1 ]]; then backend_args+=(--reload --reload-dir app); fi
(cd backend && exec .venv/bin/python -m uvicorn "${backend_args[@]}") &
backend_pid=$!
(cd frontend && exec node_modules/.bin/vite --host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort) &
frontend_pid=$!

check_services() {
  kill -0 "$backend_pid" 2>/dev/null || { echo "后端服务已退出"; exit 1; }
  kill -0 "$frontend_pid" 2>/dev/null || { echo "前端服务已退出"; exit 1; }
}
for ((attempt=0; attempt<80; attempt++)); do
  check_services
  if curl --noproxy '*' -fsS --max-time 2 "$backend_url/health" 2>/dev/null | grep -q multi-agent-dev-platform &&
     curl --noproxy '*' -fsS --max-time 2 "$frontend_url/" >/dev/null 2>&1; then
    check_services
    echo "工作台已就绪 $frontend_url  ·  API 文档 $backend_url/docs"
    if [[ "${MADP_NO_OPEN:-0}" != 1 ]]; then
      if [[ "$(uname)" == Darwin ]]; then open "$frontend_url" || true
      elif command -v xdg-open >/dev/null; then xdg-open "$frontend_url" >/dev/null 2>&1 || true
      fi
    fi
    while true; do check_services; sleep 0.5; done
  fi
  sleep 0.25
done
echo "启动超时，请检查上方服务日志。"
exit 1
