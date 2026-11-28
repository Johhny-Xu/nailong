#!/usr/bin/env bash
set -euo pipefail

# One-click macOS installer for Nailong (Ultimate Chicken Horse AI Arena).
# Usage:
#   ./install_mac.sh                          # Auto-detect Steam UCH install
#   ./install_mac.sh "/path/to/Ultimate Chicken Horse"
#   ./install_mac.sh --dry-run                # Verify package layout without copying

DRY_RUN=0
TARGET_DIR=""
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    *) TARGET_DIR="$arg" ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# Support running either from an extracted macOS release zip or from repo/scripts/
if [[ -d "$SCRIPT_DIR/BepInEx" && -d "$SCRIPT_DIR/tournament" ]]; then
  PKG_ROOT="$SCRIPT_DIR"
elif [[ -d "$SCRIPT_DIR/../BepInEx" && -d "$SCRIPT_DIR/../tournament" ]]; then
  PKG_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
else
  echo "[ERROR] Cannot locate BepInEx/ and tournament/ next to install_mac.sh." >&2
  exit 1
fi

if [[ -z "$TARGET_DIR" ]]; then
  CANDIDATES=(
    "$HOME/Library/Application Support/Steam/steamapps/common/Ultimate Chicken Horse"
    "/Applications/Ultimate Chicken Horse"
  )
  for c in "${CANDIDATES[@]}"; do
    if [[ -d "$c/UltimateChickenHorse.app" ]]; then
      TARGET_DIR="$c"
      break
    fi
  done
fi

echo "=== Nailong · Ultimate Chicken Horse AI Arena (macOS) ==="
echo "Package root : $PKG_ROOT"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[DRY-RUN] Checking required macOS payload files..."
  for req in \
    "BepInEx/plugins/AIArena.dll" \
    "BepInEx/core/BepInEx.dll" \
    "tournament/orchestrator.py" \
    "tournament/config.json"; do
    if [[ ! -f "$PKG_ROOT/$req" ]]; then
      echo "[ERROR] Missing required file: $req" >&2
      exit 1
    fi
  done
  echo "[DRY-RUN] All required payload files verified OK!"
  exit 0
fi

if [[ -z "$TARGET_DIR" || ! -d "$TARGET_DIR/UltimateChickenHorse.app" ]]; then
  echo "[ERROR] Could not find UltimateChickenHorse.app automatically." >&2
  echo "Please pass your Steam game folder explicitly:" >&2
  echo "  ./install_mac.sh \"\$HOME/Library/Application Support/Steam/steamapps/common/Ultimate Chicken Horse\"" >&2
  exit 1
fi

echo "Game folder  : $TARGET_DIR"

# Copy BepInEx + AIArena plugin + Doorstop macOS loader + tournament backend + launchers
mkdir -p "$TARGET_DIR/BepInEx" "$TARGET_DIR/tournament"
cp -R "$PKG_ROOT/BepInEx/." "$TARGET_DIR/BepInEx/"
cp -R "$PKG_ROOT/tournament/." "$TARGET_DIR/tournament/"

for f in libdoorstop.dylib doorstop_version .doorstop_version run_bepinex.sh doorstop_config.ini start_arena_mac.sh start_arena_mac.command; do
  if [[ -f "$PKG_ROOT/$f" ]]; then
    cp -f "$PKG_ROOT/$f" "$TARGET_DIR/$f"
  elif [[ -f "$PKG_ROOT/scripts/$f" ]]; then
    cp -f "$PKG_ROOT/scripts/$f" "$TARGET_DIR/$f"
  fi
done

# Ensure run_bepinex.sh targets UltimateChickenHorse.app
if [[ -f "$TARGET_DIR/run_bepinex.sh" ]]; then
  sed -i '' 's|^executable_name=.*|executable_name="UltimateChickenHorse.app"|' "$TARGET_DIR/run_bepinex.sh" 2>/dev/null || \
  sed -i 's|^executable_name=.*|executable_name="UltimateChickenHorse.app"|' "$TARGET_DIR/run_bepinex.sh"
  chmod +x "$TARGET_DIR/run_bepinex.sh"
fi

for shf in "$TARGET_DIR/start_arena_mac.sh" "$TARGET_DIR/start_arena_mac.command"; do
  [[ -f "$shf" ]] && chmod +x "$shf"
done

# Clear macOS Gatekeeper quarantine flag so Doorstop dylib loads cleanly
if command -v xattr >/dev/null 2>&1; then
  xattr -dr com.apple.quarantine "$TARGET_DIR/BepInEx" "$TARGET_DIR/libdoorstop.dylib" "$TARGET_DIR/run_bepinex.sh" "$TARGET_DIR/start_arena_mac.command" 2>/dev/null || true
fi

# Check Python 3 & FFmpeg availability
echo ""
if command -v python3 >/dev/null 2>&1; then
  echo "[OK] python3: $(python3 --version)"
else
  echo "[WARN] python3 not found! Install via: brew install python"
fi
if command -v ffmpeg >/dev/null 2>&1 || [[ -x /opt/homebrew/bin/ffmpeg ]] || [[ -x /usr/local/bin/ffmpeg ]]; then
  echo "[OK] ffmpeg detected (supports Apple VideoToolbox hardware recording)"
else
  echo "[TIP] Optional for 1080p60 recording: brew install ffmpeg"
fi

echo ""
echo "=========================================================="
echo "安装完成！启动方式（任选其一）："
echo "  方式 A（推荐）：双击游戏目录下的 start_arena_mac.command"
echo "  方式 B（Steam）：在 Steam -> 超级鸡马 -> 属性 -> 启动选项 填写："
echo "      ./run_bepinex.sh %command%"
echo "  Apple Silicon (M1/M2/M3/M4) 提示：如首次运行提示安装 Rosetta 2，执行："
echo "      softwareupdate --install-rosetta --agree-to-license"
echo "=========================================================="
