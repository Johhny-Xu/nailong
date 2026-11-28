#!/usr/bin/env bash
set -euo pipefail

ARENA_ROOT="$(cd "$(dirname "$0")" && pwd)"
export ARENA_ROOT
export ARENA_VIDEO_CODEC="${ARENA_VIDEO_CODEC:-auto}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# Pick best available python3
PYTHON_BIN=""
for cand in "$ARENA_ROOT/.venv/bin/python3" "/opt/homebrew/bin/python3" "/usr/local/bin/python3" "$(command -v python3 2>/dev/null || true)"; do
  if [[ -n "$cand" && -x "$cand" ]]; then
    PYTHON_BIN="$cand"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "[ERROR] 未检测到 python3，请先运行: brew install python" >&2
  exit 1
fi

# Start Python orchestrator if not already listening on :28900
if ! curl -fsS --max-time 2 "http://127.0.0.1:28900/api/state" >/dev/null 2>&1; then
  mkdir -p "$ARENA_ROOT/logs"
  echo "[Nailong] Starting arena backend on http://127.0.0.1:28900 ..."
  nohup "$PYTHON_BIN" "$ARENA_ROOT/tournament/orchestrator.py" >"$ARENA_ROOT/logs/orchestrator_mac.log" 2>&1 &
  sleep 2
fi

# Launch Ultimate Chicken Horse with BepInEx Doorstop
if ! pgrep -f "UltimateChickenHorse" >/dev/null 2>&1; then
  if [[ -f "$ARENA_ROOT/BepInEx/plugins/AIArena.dll.new" ]]; then
    mv -f "$ARENA_ROOT/BepInEx/plugins/AIArena.dll.new" "$ARENA_ROOT/BepInEx/plugins/AIArena.dll"
  fi
  if [[ -x "$ARENA_ROOT/run_bepinex.sh" ]]; then
    echo "[Nailong] Launching Ultimate Chicken Horse via run_bepinex.sh ..."
    (cd "$ARENA_ROOT" && ./run_bepinex.sh -screen-fullscreen 0 -screen-width 1920 -screen-height 1080 >/dev/null 2>&1 &)
  else
    echo "[Nailong] Opening Steam AppID 386940 ..."
    open "steam://rungameid/386940"
  fi
fi

if [[ "${1:-}" == "dashboard" ]]; then
  open "http://127.0.0.1:28900/"
elif [[ "${1:-}" == "watch" ]]; then
  open "http://127.0.0.1:28900/watch"
fi
