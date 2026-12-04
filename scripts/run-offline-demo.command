#!/bin/bash
set -euo pipefail

root="$(cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$root"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
data="${MADP_DEMO_DATA:-$root/.demo-data}"
platform_port="${MADP_DEMO_PLATFORM_PORT:-8188}"
words_port="${MADP_DEMO_WORDS_PORT:-8189}"
runtime="$root/.demo-runtime"
platform_python="$runtime/platform/bin/python"
words_python="$runtime/words/bin/python"
words_backend="$root/examples/dailywords/backend"
platform_url="http://127.0.0.1:$platform_port"
words_url="http://127.0.0.1:$words_port"
platform_pid=""
words_pid=""

cleanup() {
  for pid in "$platform_pid" "$words_pid"; do
    if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi
  done
  for pid in "$platform_pid" "$words_pid"; do
    if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ ! -x "$platform_python" || ! -x "$words_python" || ! -f "$runtime/ready" ]]; then
  command -v uv >/dev/null || { echo '首次准备需要 uv 和 Python 3.12。'; exit 1; }
  echo '正在准备 Python 运行环境…'
  UV_PROJECT_ENVIRONMENT="$runtime/platform" uv sync --frozen --project "$root/backend"
  uv venv --allow-existing --python 3.12 "$runtime/words"
  uv pip install --python "$words_python" -r "$words_backend/requirements.txt"
  touch "$runtime/ready"
fi
if [[ ! -f "$root/frontend/dist/index.html" ]]; then
  command -v npm >/dev/null || { echo '首次构建需要 Node.js 和 npm。'; exit 1; }
  (cd "$root/frontend" && npm ci && npm run build)
fi
[[ "${1:-}" != "--prepare" ]] || exit 0

if curl -fsS "$platform_url/demo-health" 2>/dev/null | grep -q "madp-offline-demo" && curl -fsS "$words_url/" >/dev/null 2>&1; then
  echo "演示已在运行：$platform_url"
  if [[ "${MADP_NO_OPEN:-0}" != 1 ]] && command -v open >/dev/null; then open "$platform_url"; fi
  exit 0
fi

mkdir -p "$data"
data="$(cd -- "$data" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
DATABASE_URL="sqlite+aiosqlite:///$data/platform.db" WORKSPACE_ROOT="$data/workspace" \
  MADP_WORDS_PYTHON="$words_python" "$platform_python" -m uvicorn offline_demo:app \
  --app-dir "$root/scripts" --host 127.0.0.1 --port "$platform_port" >"$data/平台日志.txt" 2>&1 &
platform_pid="$!"
DATABASE_URL="sqlite:///$data/dailywords.db" "$words_python" -m uvicorn app.main:app \
  --app-dir "$words_backend" --host 127.0.0.1 --port "$words_port" >"$data/单词应用日志.txt" 2>&1 &
words_pid="$!"

for ((attempt = 0; attempt < 50; attempt++)); do
  for pid in "$platform_pid" "$words_pid"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "启动失败，请查看 $data 中的日志。"
      exit 1
    fi
  done
  if curl -fsS "$platform_url/demo-health" 2>/dev/null | grep -q "madp-offline-demo" && curl -fsS "$words_url/" >/dev/null 2>&1; then
    printf '\n多 Agent 研发平台  %s\n六级单词学习助手  %s\n\n保持本窗口开启，按 Control+C 停止。\n' "$platform_url" "$words_url"
    if [[ "${MADP_NO_OPEN:-0}" != 1 ]] && command -v open >/dev/null; then open "$platform_url"; fi
    wait
    exit 0
  fi
  sleep 0.2
done
echo "启动超时，请查看 $data 中的日志。"
exit 1
