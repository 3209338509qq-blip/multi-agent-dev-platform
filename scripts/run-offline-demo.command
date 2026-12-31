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
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ ! -x "$platform_python" || ! -x "$words_python" || ! -f "$runtime/ready" ||
      "$root/backend/uv.lock" -nt "$runtime/ready" || "$words_backend/requirements.txt" -nt "$runtime/ready" ]]; then
  command -v uv >/dev/null || { echo '首次准备需要 uv 和 Python 3.12。'; exit 1; }
  echo '正在准备 Python 运行环境…'
  UV_PROJECT_ENVIRONMENT="$runtime/platform" uv sync --frozen --project "$root/backend"
  uv venv --allow-existing --python 3.12 "$runtime/words"
  uv pip install --python "$words_python" -r "$words_backend/requirements.txt"
  touch "$runtime/ready"
fi
if [[ ! -f "$root/frontend/dist/index.html" || "$root/frontend/package-lock.json" -nt "$root/frontend/dist/index.html" ]] ||
    [[ -n "$(find "$root/frontend/src" -type f -newer "$root/frontend/dist/index.html" -print -quit)" ]]; then
  command -v npm >/dev/null || { echo '首次构建需要 Node.js 和 npm。'; exit 1; }
  (
    cd "$root/frontend"
    if [[ ! -x node_modules/.bin/vite || package-lock.json -nt node_modules/.package-lock.json ]]; then npm ci; fi
    npm run build
  )
fi
[[ "${1:-}" != "--prepare" ]] || exit 0

demo_ready() {
  local options=(--noproxy 127.0.0.1 --max-time 2 -fsS)
  curl "${options[@]}" "$platform_url/demo-health" 2>/dev/null | grep -q "madp-offline-demo" &&
    curl "${options[@]}" "$words_url/health" 2>/dev/null | grep -q "madp-dailywords"
}

open_platform() {
  if [[ "${MADP_NO_OPEN:-0}" != 1 ]] && command -v open >/dev/null; then
    open "$platform_url" || printf '请在浏览器打开 %s\n' "$platform_url"
  fi
}

if demo_ready; then
  printf '演示已在运行：%s\n' "$platform_url"
  open_platform
  exit 0
fi

mkdir -p "$data"
data="$(cd -- "$data" && pwd -P)"
# Keep a shared lock on this data directory while both servers belong to this launcher.
exec 9>"$data/.launcher.lock"
if ! "$platform_python" -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null; then
  echo '演示正在启动或停止，请稍候再双击。'
  exit 1
fi

# Check before starting Uvicorn, whose lifespan opens and updates the demo database before binding.
"$platform_python" - "$platform_port" "$words_port" <<'PYTHON'
import socket
import sys

ports = sys.argv[1:]
if not all(port.isascii() and port.isdigit() and 1 <= int(port) <= 65535 for port in ports):
    raise SystemExit("演示端口必须是 1 到 65535 的整数。")
if len({int(port) for port in ports}) != len(ports):
    raise SystemExit("平台和词汇应用需要不同的端口。")
for port in ports:
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", int(port)))
        except OSError:
            raise SystemExit(f"演示端口 {port} 已被占用，请关闭占用该端口的窗口后再启动。") from None
PYTHON

# Neither service needs the caller's API keys, GitHub tokens or regular .env.
runtime_env=(env -i PATH="$PATH" HOME="$HOME" LANG="${LANG:-en_US.UTF-8}"
  TMPDIR="${TMPDIR:-/tmp}" PYTHONDONTWRITEBYTECODE=1 UV_OFFLINE=1)
"${runtime_env[@]}" MADP_OFFLINE_DEMO=1 DATABASE_URL="sqlite+aiosqlite:///$data/platform.db" \
  WORKSPACE_ROOT="$data/workspace" MADP_DEMO_WORDS_PORT="$words_port" \
  MADP_WORDS_PYTHON="$words_python" "$platform_python" -m uvicorn offline_demo:app \
  --app-dir "$root/scripts" --host 127.0.0.1 --port "$platform_port" >"$data/平台日志.txt" 2>&1 &
platform_pid="$!"
(
  cd "$data"
  exec "${runtime_env[@]}" DATABASE_URL="sqlite:///$data/dailywords.db" "$words_python" -m uvicorn app.main:app \
    --app-dir "$words_backend" --host 127.0.0.1 --port "$words_port"
) >"$data/单词应用日志.txt" 2>&1 &
words_pid="$!"

check_children() {
  if ! kill -0 "$platform_pid" 2>/dev/null; then
    printf '平台服务已退出，诊断日志：%s/平台日志.txt\n' "$data"
    return 1
  fi
  if ! kill -0 "$words_pid" 2>/dev/null; then
    printf '词汇服务已退出，诊断日志：%s/单词应用日志.txt\n' "$data"
    return 1
  fi
}

for ((attempt = 0; attempt < 50; attempt++)); do
  check_children || exit 1
  if demo_ready; then
    check_children || exit 1
    printf '\n多 Agent 研发平台  %s\n六级单词学习助手  %s\n\n保持本窗口开启，按 Control+C 停止。\n' "$platform_url" "$words_url"
    open_platform
    while check_children; do sleep 0.35; done
    exit 1
  fi
  sleep 0.2
done
echo "启动超时，请查看 $data 中的日志。"
exit 1
