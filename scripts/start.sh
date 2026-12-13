#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "============================================"
echo "  MADP v1.0.0 · 多 Agent 软件研发工作台"
echo "============================================"

for cmd in uv node npm; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "缺少依赖命令：$cmd，请先安装后重试。"
    exit 1
  fi
done

if [ ! -f "$ROOT/.env" ]; then
  cp "$ROOT/.env.example" "$ROOT/.env"
  echo "已生成默认 .env，请在其中填写 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL 以启用在线大模型。"
fi

if [ ! -d "$ROOT/backend/.venv" ]; then
  echo "首次启动：同步后端 Python 依赖..."
  (cd "$ROOT/backend" && uv sync)
fi

if [ ! -d "$ROOT/frontend/node_modules" ]; then
  echo "首次启动：安装前端依赖..."
  (cd "$ROOT/frontend" && npm install)
fi

BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"

cleanup() {
  echo ""
  echo "正在停止 MADP 服务..."
  [ -n "${BACKEND_PID:-}" ] && kill "$BACKEND_PID" 2>/dev/null || true
  [ -n "${FRONTEND_PID:-}" ] && kill "$FRONTEND_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

echo "启动后端服务 (http://127.0.0.1:${BACKEND_PORT})..."
(cd "$ROOT/backend" && uv run uvicorn app.main:app --host 127.0.0.1 --port "$BACKEND_PORT") &
BACKEND_PID=$!

for _ in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:${BACKEND_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

echo "启动前端工作台 (http://127.0.0.1:${FRONTEND_PORT})..."
(cd "$ROOT/frontend" && npx vite --host 127.0.0.1 --port "$FRONTEND_PORT") &
FRONTEND_PID=$!

sleep 1.5
URL="http://127.0.0.1:${FRONTEND_PORT}"
echo "工作台已就绪：$URL"
if command -v open >/dev/null 2>&1; then
  open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" >/dev/null 2>&1 || true
fi

wait
