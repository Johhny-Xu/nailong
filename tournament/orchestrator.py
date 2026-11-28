#!/usr/bin/env python3
"""Match runner: scripted brain by default, streaming model adapter when a key is set."""
import json
import io
import zipfile
import copy
import os
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import brain
import mind
import knowledge
import actions
import banter
import audience
import reasoning
import presentation
import replay
import random
import recording
import virtual_desktop
import placement_guidance
import visual_context
import sys
import jev_controller
import jev_gateway
import jev_skills
import coplay
import gundam_cockpit
import hw_codec
import live_social
import mcp_server
import video_editor
import voice_dubbing
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_PATH = os.path.join(ROOT, "tournament", "config.json")
DASH = os.path.join(ROOT, "tournament", "dashboard.html")
WATCH = os.path.join(ROOT, "tournament", "watch.html")

with open(CFG_PATH, "r", encoding="utf-8") as f:
    CFG = json.load(f)

GAME = CFG["gameApi"].rstrip("/")
PORT = int(CFG.get("dashboardPort", 28900))
ROUNDS = int(CFG["match"].get("rounds", 2))
ATTEMPTS = int(CFG["match"].get("attemptsPerRound", 3))

LOCK = threading.Lock()
STATE = {
    "round": 0,
    "phase": "BOOT",
    "headline": "等待游戏",
    "badge": "",
    "ticker": "",
    "overlay": None,
    "trails": [],
    "mapFrame": None,
    "events": [],
    "contestants": [],
    "running": False,
    "canStart": True,
    "statusText": "未开始",
    "lastError": "",
    "champion": "",
    "decision": None,
    "chat": [],
    "chatUsage": {"prompt": 0, "completion": 0, "calls": 0, "ms": 0},
    "roundForensics": {},
    "recentRoundsForensics": [],
}
CHAT_BUSY = threading.Lock()
CHAT_RATE = {"matchId": "", "round": 0, "count": 0, "next": 0.0}
CHAT_MEMORY = []

MEMORY = {}
KICKED = set()
FORFEIT = set()
USAGE = {}
LOG_DIR = None
TAPE = None
REPLAY_SOURCE = None
RECORDER = None
RECORD_VIDEO = False
MCP_SERVER = None
DECISION_WAIT = threading.Event()
ROUND_VIEW = {"png": None, "info": None}

INFLIGHT = {"on": False, "since": 0.0}
RECOVERY = threading.Lock()
ROUND_PLACED = []
SEEN_HEALTH = False
EXE = os.path.join(ROOT, "UltimateChickenHorse.app" if sys.platform == "darwin" else "UltimateChickenHorse.exe")
PAUSE = threading.Event()
STOP = threading.Event()
RESTART = threading.Event()
RUN_LOCK = threading.Lock()
CONTROL_PAUSE_LOCK = threading.RLock()
RUNNING = False
MATCH_THREAD = None
MATCH_MOTOR = "script"
MATCH_ALLOW_UNCERTAIN = False
MATCH_ROUNDS = ROUNDS
MATCH_ATTEMPTS = ATTEMPTS
MATCH_WIN = int(CFG["match"].get("winScore", 40))
HUD_DIRTY = threading.Event()
SHOT_LOCK = threading.Lock()
SHOT_INFO = threading.local()
SHOT_CACHE = {"at": 0, "png": None, "frame": "{}", "held": "false"}


class LiveStreamHub:
    """Shared on-demand GPU JPEG live stream broadcaster for /api/stream.mjpg."""

    def __init__(self):
        self._cond = threading.Condition()
        self._viewers = 0
        self._running = False
        self._seq = 0
        self._jpeg = None
        self._idle_since = 0.0

    def _capture_loop(self):
        while True:
            with self._cond:
                if self._viewers <= 0:
                    if time.monotonic() - self._idle_since >= 2.0:
                        self._running = False
                        return
                    self._cond.wait(timeout=0.2)
                    continue
            started = time.monotonic()
            frame = None
            try:
                url = GAME + "/screenshot?view=game&long=960&format=jpg&quality=78"
                with urllib.request.urlopen(url, timeout=3.0) as resp:
                    raw = resp.read()
                    if raw[:3] == b"\xff\xd8\xff":
                        frame = raw
                    elif raw[:8] == b"\x89PNG\r\n\x1a\n" and mcp_server._PILImage is not None:
                        with mcp_server._PILImage.open(io.BytesIO(raw)) as im:
                            buf = io.BytesIO()
                            im.convert("RGB").save(buf, format="JPEG", quality=78)
                            frame = buf.getvalue()
            except Exception:
                frame = None
            if frame:
                with self._cond:
                    self._jpeg = frame
                    self._seq += 1
                    self._cond.notify_all()
            elapsed = time.monotonic() - started
            time.sleep(max(0.01, (0.066 if frame else 0.5) - elapsed))

    def subscribe(self):
        with self._cond:
            self._viewers += 1
            if not self._running:
                self._running = True
                threading.Thread(target=self._capture_loop, daemon=True, name="live-mjpeg-hub").start()

    def unsubscribe(self):
        with self._cond:
            self._viewers = max(0, self._viewers - 1)
            if self._viewers == 0:
                self._idle_since = time.monotonic()

    def next_frame(self, last_seq, timeout=2.0):
        with self._cond:
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._seq, self._jpeg


LIVE_STREAM = LiveStreamHub()


def public_text(value):
    """Redact configured secrets at every presentation/export boundary."""
    text = str(value or "")
    for spec in list(CFG.get("contestants", [])) + [CFG.get("commentator") or {}, CFG.get("controller") or {}]:
        key = spec.get("apiKey") or ""
        if not key:
            continue
        text = text.replace(key, "••••")
        # Streaming can end in the middle of a key. Withhold that suffix too.
        for n in range(min(len(key) - 1, len(text)), 3, -1):
            if text.endswith(key[:n]):
                text = text[:-n] + "••••"
                break
    return text


def public_data(value):
    if isinstance(value, dict):
        return {k: public_data(v) for k, v in value.items() if str(k).lower() not in ("apikey", "authorization", "baseurl")}
    if isinstance(value, list):
        return [public_data(v) for v in value]
    return public_text(value) if isinstance(value, str) else value


def hud_pump():
    while True:
        HUD_DIRTY.wait(1)
        HUD_DIRTY.clear()
        push_hud()
        time.sleep(0.25)


def export_materials():
    """An allowlist keeps configuration and unrelated workspace files out."""
    with LOCK:
        snapshot = public_data(copy.deepcopy(STATE))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("赛场状态.json", json.dumps(snapshot, ensure_ascii=False, indent=2))
        if LOG_DIR:
            for name in ("summary.json", "match.jsonl", "model.jsonl", "controller.jsonl", "trails.jsonl", "placement-feedback.jsonl", "placement-audit.jsonl", "placement-vision.jsonl", "chat-evidence.jsonl", "chat.jsonl", "replay.json", "replay-audit.json", "recording-timeline.json"):
                path = os.path.join(LOG_DIR, name)
                if not os.path.isfile(path):
                    continue
                with open(path, encoding="utf-8") as source:
                    if name.endswith(".jsonl"):
                        rows = []
                        for line in source:
                            try:
                                rows.append(json.dumps(public_data(json.loads(line)), ensure_ascii=False))
                            except json.JSONDecodeError:
                                continue  # A writer may still be finishing its last line.
                        content = "\n".join(rows)
                    else:
                        content = json.dumps(public_data(json.load(source)), ensure_ascii=False, indent=2)
                archive.writestr(name, content)
            for frame in Path(LOG_DIR, "visuals").glob("*.png"):
                archive.write(frame, "AI看到的画面/" + frame.name)
            for extra_name in ("events-timeline.jsonl", "broadcast.ass", "broadcast-edit-report.json"):
                ep = os.path.join(LOG_DIR, extra_name)
                if os.path.isfile(ep):
                    archive.write(ep, extra_name)
            video = os.path.join(LOG_DIR, "playback.mp4")
            if recording.video_available(LOG_DIR):
                archive.write(video, "比赛回放.mp4", compress_type=zipfile.ZIP_STORED)
            edited = os.path.join(LOG_DIR, "broadcast_edit.mp4")
            if os.path.isfile(edited):
                archive.write(edited, "实况剪辑成片.mp4", compress_type=zipfile.ZIP_STORED)
            hl = os.path.join(LOG_DIR, "highlights.mp4")
            if os.path.isfile(hl):
                archive.write(hl, "高能集锦.mp4", compress_type=zipfile.ZIP_STORED)
        with SHOT_LOCK:
            if SHOT_CACHE["png"]:
                archive.writestr("赛场画面.png", SHOT_CACHE["png"])
        archive.writestr("素材说明.txt", "包含比分、事件、模型输出、轨迹及最近一张干净画面；若本场开启录制且已生成回放，另含比赛回放.mp4。回放只移除思考等待，保留原场动作与结算。不包含密钥和私有接口配置。")
    return buffer.getvalue()


class MatchStopped(Exception):
    pass


class RoundAdvanceUncertain(Exception):
    pass


class PlacementDrift(Exception):
    pass


def gate():
    if threading.current_thread() is not MATCH_THREAD:
        return
    while PAUSE.is_set() and not STOP.is_set():
        with LOCK:
            STATE["statusText"] = "已暂停"
            STATE["running"] = True
        time.sleep(0.2)
    if STOP.is_set():
        raise MatchStopped()


def in_match_scene(st):
    scene = st.get("scene") or ""
    return scene not in ("", "MainMenu", "TreeHouseLobby", "Init", "PreInit") and st.get("phase") in ("PLACE", "PLAY")


def play_mode():
    return coplay.play_mode(CFG)


def active_contestants():
    roster = coplay.active_roster(CFG)
    for c in roster:
        p = c["player"]
        seat_cli = coplay.seat_cli_enabled(c, CFG)
        renamed = gundam_cockpit.COCKPIT.renamed_name(p) if seat_cli else None
        if renamed:
            c["name"] = renamed
        elif coplay.is_mcp(c):
            claimed = mcp_server.BRIDGE.claimed_name(p)
            if claimed:
                c["name"] = claimed
    return roster


def sync_seat_name(player, new_name, model_label=None):
    """Synchronize a claimed MCP agent display name across STATE, active CFG, HUD, and Unity."""
    clean = public_text(str(new_name or "")).strip()[:24]
    if not clean:
        return
    with LOCK:
        for row in STATE.get("contestants") or []:
            if row.get("player") == int(player):
                row["name"] = clean
                if model_label:
                    row["model"] = public_text(model_label)
        active_idx = 0
        for seat in CFG.get("contestants") or []:
            if coplay.is_off(seat):
                continue
            active_idx += 1
            if active_idx == int(player):
                seat["name"] = clean
                break
    HUD_DIRTY.set()

    def _push_unity_name():
        try:
            url = GAME + "/name?player=%d&name=%s" % (int(player), urllib.request.quote(clean))
            with urllib.request.urlopen(url, timeout=2.5):
                pass
        except Exception:
            pass

    threading.Thread(target=_push_unity_name, daemon=True, name="sync-seat-name").start()


def reset_url():
    level = (CFG.get("match") or {}).get("level") or "FARM"
    roster = active_contestants()
    animals = ",".join((c.get("character") or "") for c in roster)
    mode = play_mode()
    if any(coplay.is_human(c) for c in roster):
        mode = "simultaneous"
    humans = ",".join(str(c["player"]) for c in roster if coplay.is_human(c))
    real_ai = any(is_real(c) or coplay.is_mcp(c) or coplay.is_jev(c) for c in roster if not coplay.is_human(c))
    win_score = max(1, int((CFG.get("match") or {}).get("winScore", MATCH_WIN)))
    params = [
        ("level", str(level)),
        ("animals", animals),
        ("playMode", mode),
        ("players", str(max(2, len(roster)))),
        ("winScore", str(win_score)),
    ]
    if humans:
        params.append(("humans", humans))
    if mode == "simultaneous" and real_ai:
        params.append(("needsPlan", "1"))
    return "/match/reset?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def log_event(text):
    text = public_text(text)
    line = time.strftime("%H:%M:%S ") + text
    with LOCK:
        STATE["events"].append(line)
        if len(STATE["events"]) > 80:
            del STATE["events"][:-80]
        STATE["ticker"] = quip(text)
    print(line, flush=True)
    HUD_DIRTY.set()


def quip(text):
    """Two short Chinese lines. A commentator key replaces this in the background."""
    line = text
    if "到旗" in text or "goal" in text:
        line = text + "\n旗子被踩到了，下一位别装没看见。"
    elif "死" in text or "dead" in text or "坑" in text:
        line = text + "\n下去了。板子还在，人没了。"
    elif "跳过" in text:
        line = text + "\n这箱空手而归。"
    elif "放下" in text:
        line = text + "\n路是自己铺的，别怪路。"
    elif "重启" in text:
        line = "游戏摔了一下，本轮接着来。\n刚放下的东西会补回去。"
    else:
        line = text
    spec = CFG.get("commentator") or {}
    if spec.get("apiKey") and spec.get("provider") != "fake":
        threading.Thread(target=_comment_async, args=(text,), daemon=True).start()
    return line[:80]


def _comment_async(text):
    try:
        spec = CFG.get("commentator") or {}
        reply = brain.complete(
            spec,
            spec.get("persona") or "用中文说两句，短，带一点损。",
            text,
            timeout=12,
        )
    except Exception:
        return
    if not reply:
        return
    reply = "\n".join(reply.splitlines()[:2])[:80]
    with LOCK:
        STATE["ticker"] = reply


def set_player(player, **kw):
    with LOCK:
        for c in STATE["contestants"]:
            if c["player"] == player:
                if "status" in kw and kw["status"] != c.get("status"):
                    kw["statusSince"] = time.time()
                if "thought" in kw:
                    kw["thought"] = public_text(kw["thought"])
                if "plan" in kw:
                    kw["plan"] = short_plan(kw["plan"])
                new_status = kw.get("status")
                if new_status in ("READING", "THINKING", "PLACING", "RUNNING"):
                    STATE["activePlayer"] = player
                c.update(kw)
                # If the previously active player just finished (READY/IDLE), hand HUD focus to any seat still THINKING/READING!
                if new_status not in (None, "READING", "THINKING", "PLACING", "RUNNING") and STATE.get("activePlayer") == player:
                    still_thinking = next(
                        (other["player"] for other in STATE["contestants"] if other.get("status") in ("THINKING", "READING")),
                        None,
                    )
                    if still_thinking is not None:
                        STATE["activePlayer"] = still_thinking
                HUD_DIRTY.set()
                return


def short_plan(value):
    """A model-authored audience caption, separate from the reasoning stream."""
    if not isinstance(value, str):
        return ""
    text = " ".join(public_text(value).split()).strip('"“”')
    if text.startswith(("{", "[", "```")):
        return ""
    return text if len(text) <= 40 else text[:39].rstrip("，、； ") + "…"


CHARACTER_LABELS = {
    "CHICKEN": "鸡", "HORSE": "马", "SHEEP": "绵羊", "RACCOON": "浣熊",
    "CHAMELEON": "变色龙", "SQUIRREL": "松鼠", "ROBOT": "兔子", "ELEPHANT": "大象",
    "MONKEY": "猴子", "SNAKE": "蛇", "HIPPO": "河马", "TURTLE": "乌龟",
    "PANDA": "熊猫", "FOX": "狐狸", "PLATYPUS": "鸭嘴兽",
}


def init_contestants():
    rows = []
    roster = active_contestants()
    sim = play_mode() == "simultaneous" or any(coplay.is_human(c) for c in roster)
    for c in roster:
        human = coplay.is_human(c)
        is_mcp_seat = coplay.is_mcp(c)
        is_jev_seat = coplay.is_jev(c)
        p_num = c.get("player") or 0
        seat_cli = coplay.seat_cli_enabled(c, CFG)
        if p_num and not seat_cli:
            gundam_cockpit.COCKPIT.clear_seat(p_num)
        prog = gundam_cockpit.COCKPIT.get_program(p_num) if (p_num and seat_cli) else None
        renamed = gundam_cockpit.COCKPIT.renamed_name(p_num) if (p_num and seat_cli) else None
        claimed = mcp_server.BRIDGE.claimed_name(p_num) if is_mcp_seat else None
        display_name = renamed or claimed or c.get("name") or ""
        model_label = (
            "真人玩家 · 键鼠/手柄" if human
            else ("CLI %s → Jev" % prog["pilotCli"][:14]) if prog and prog.get("pilotCli")
            else ("MCP · " + claimed if claimed else "外部 MCP Agent") if is_mcp_seat
            else ("纯 Jev 对照组 (LAN)" if not seat_cli else "Jev 超快决策 (LAN)") if is_jev_seat
            else (c.get("model") or "")
        )
        char_code = c.get("character", "")
        row = {
            "id": c.get("id") or "",
            "name": display_name,
            "player": p_num,
            "seat": c.get("seat") or p_num,
            "provider": c.get("provider") or "fake",
            "human": human,
            "mcp": is_mcp_seat,
            "jev": is_jev_seat,
            "cliEnabled": seat_cli,
            "model": model_label,
            "color": c.get("color") or "#ffffff",
            "status": "IDLE",
            "thought": "等待开赛，由你直接操控。" if human else (prog.get("mindGameLog") if prog and prog.get("mindGameLog") else c.get("persona", "")),
            "plan": (prog.get("mindGameLog") or "")[:40] if prog else "",
            "score": 0,
            "attempts": 0,
            "maxAttempts": 1 if sim else ATTEMPTS,
            "character": char_code,
            "characterLabel": CHARACTER_LABELS.get(char_code, char_code),
            "roundScore": 0,
            "statusSince": time.time(),
            "modelMs": 0,
        }
        if prog:
            row.update({
                "pilotCli": prog.get("pilotCli"),
                "pilotModel": prog.get("pilotModel", ""),
                "cockpitVersion": prog.get("version", 1),
                "stance": prog.get("stance", ""),
                "stanceLabel": prog.get("stanceLabel", ""),
                "targetPlayer": prog.get("targetPlayer", 0),
                "mindGameLog": prog.get("mindGameLog", ""),
            })
        rows.append(row)
    with LOCK:
        STATE["contestants"] = rows
        STATE["activePlayer"] = 0


def game(path, method="GET", body=None, timeout=30):
    if path == "/screenshotinfo" and getattr(SHOT_INFO, "frame", None):
        frame = SHOT_INFO.frame
        SHOT_INFO.frame = None
        return frame
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(GAME + path, data=data, headers=headers, method=method)
    gate()
    INFLIGHT["on"] = True
    INFLIGHT["since"] = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            frame_header = resp.headers.get("X-Arena-Frame")
    finally:
        INFLIGHT["on"] = False
    if path.startswith("/screenshot") and not path.startswith("/screenshotinfo"):
        SHOT_INFO.frame = json.loads(frame_header) if frame_header else None
        return raw
    result = json.loads(raw.decode("utf-8"))
    endpoint = path.split("?", 1)[0]
    if TAPE and threading.current_thread() is MATCH_THREAD and endpoint in ("/placement/check", "/box/select", "/place", "/skip"):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        query.pop("netId", None); query.pop("caption", None)
        facts = {k: result.get(k) for k in ("ok", "checked", "canPlace", "reasonCode", "pos") if k in result}
        TAPE.event("placement", [STATE.get("round"), endpoint, query], facts, compare=True)
    return result


def push_hud():
    with LOCK:
        phase = STATE["phase"]
        headline = STATE["headline"]
        rows = []
        players = []
        now_hud = time.time()
        for c in STATE["contestants"]:
            action = "尝试 %s/%s" % (c["attempts"], c["maxAttempts"]) if c["status"] == "RUNNING" else (c.get("thought") or "")[:36]
            rows.append("%s|%s|%s" % (c["name"], c["status"], action))
            p_entry = {k: c.get(k) for k in ("player", "name", "character", "model", "color", "status", "thought", "plan", "score", "roundScore", "attempts", "maxAttempts", "selectedPiece", "actionCaption")}
            p_entry["thinking"] = c.get("status") in ("THINKING", "READING")
            p_entry["statusAge"] = round(max(0.0, now_hud - float(c.get("statusSince") or now_hud)), 1)
            players.append(p_entry)
        presentation = public_data({k: copy.deepcopy(STATE.get(k)) for k in ("round", "matchId", "activePlayer", "statusText", "ticker", "overlay", "decision", "cue", "chat", "subphase", "stakes")})
        presentation["tickerCaption"] = public_text(audience.ticker(STATE.get("ticker")))
        if isinstance(presentation.get("cue"), dict):
            presentation["cue"]["detailCaption"] = audience.cue_detail(presentation["cue"].get("detail"))
        presentation.update(running=RUNNING, paused=PAUSE.is_set(), matchName=(CFG.get("match") or {}).get("name") or "斗蛐蛐赛场")
        presentation["elapsedSeconds"] = max(0, (time.time() if RUNNING else STATE.get("endedAt", time.time())) - STATE.get("startedAt", time.time()))
    try:
        game("/hud", method="POST", body={"phase": phase, "headline": public_text(headline), "rows": rows, "players": public_data(players), **presentation}, timeout=4)
    except Exception:
        pass


def apply_identity():
    for c in active_contestants():
        game("/name?player=%d&name=%s" % (c["player"], urllib.request.quote(c["name"])), timeout=8)
        if c.get("color"):
            game("/color?player=%d&color=%s" % (c["player"], urllib.request.quote(c["color"])), timeout=8)


def capture_map():
    try:
        game("/screenshot?view=level", timeout=15)
        info = game("/screenshotinfo", timeout=5)
    except Exception:
        return
    with LOCK:
        STATE["mapFrame"] = info


def remember_place(player, piece, x, y, rot):
    ROUND_PLACED.append({"player": player, "piece": piece, "x": x, "y": y, "rot": rot})


def replay_places():
    if not ROUND_PLACED:
        return
    for item in list(ROUND_PLACED):
        try:
            game("/place?player=%d&piece=%s&x=%s&y=%s&rot=%s" % (
                item["player"], urllib.request.quote(item["piece"]), item["x"], item["y"], item["rot"]), timeout=20)
        except Exception as ex:
            log_event("重放失败 %s" % ex)


def health_ok():
    global SEEN_HEALTH
    try:
        req = urllib.request.Request(GAME + "/health", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        if raw.get("ok"):
            SEEN_HEALTH = True
            return True
        return False
    except Exception:
        return False


STEAM_APP_ID = "386940"


def _find_steam_exe():
    """Locate Steam executable so game launches always dispatch to the user's interactive desktop."""
    if sys.platform == "darwin":
        for path in ("/Applications/Steam.app", os.path.expanduser("~/Applications/Steam.app")):
            if os.path.exists(path):
                return path
        return None
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(ROOT))), "steam.exe"),
        r"C:\Program Files (x86)\Steam\steam.exe",
        r"C:\Program Files\Steam\steam.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _kill_game_process():
    if os.name == "nt":
        subprocess.run(["taskkill", "/IM", "UltimateChickenHorse.exe", "/F"], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", "UltimateChickenHorse"], capture_output=True)


def _launch_game_visible():
    """Launch Ultimate Chicken Horse via the interactive foreground Steam client or BepInEx launcher."""
    if sys.platform == "darwin":
        bep_sh = os.path.join(ROOT, "run_bepinex.sh")
        if os.path.isfile(bep_sh):
            return subprocess.Popen(["/bin/bash", bep_sh], cwd=ROOT)
        return subprocess.Popen(["open", "steam://rungameid/" + STEAM_APP_ID], cwd=ROOT)
    steam_exe = _find_steam_exe()
    if steam_exe:
        return subprocess.Popen([steam_exe, "steam://rungameid/" + STEAM_APP_ID], cwd=os.path.dirname(steam_exe))
    env = dict(os.environ, SHIM_MCCOMPAT="0x800000001")
    return subprocess.Popen([EXE, "-force-d3d11"], cwd=ROOT, env=env)


def ensure_visible_game_window(allow_relaunch=True):
    """Ensure the game window lives on the interactive desktop ('Default'), is isolated on
    the dedicated Win11 virtual desktop ('超级鸡马') without stealing focus, and is not minimized."""
    try:
        win = game("/window", timeout=4)
    except Exception:
        return None
    if not isinstance(win, dict) or not win.get("ok"):
        return win
    desk = str(win.get("desktop") or "")
    if os.name == "nt" and allow_relaunch and desk and desk.lower() != "default" and _find_steam_exe():
        log_event("检测到游戏在隐形桌面(%s)，改由 Steam 切回主屏前台" % desk)
        _kill_game_process()
        time.sleep(2)
        _launch_game_visible()
        wait_health(90)
        try:
            win = game("/window?restore=1", timeout=4)
        except Exception:
            return None
    has_human = any(coplay.is_human(c) for c in active_contestants())
    if os.name == "nt" and win.get("hwndDec"):
        if has_human:
            # Human co-play: NEVER hide UCH on a background virtual desktop — bring it to user's active desktop!
            try:
                vd_res = virtual_desktop.ensure_game_on_current_desktop(hwnd=int(win["hwndDec"]), game_api=GAME, focus=True)
                if vd_res.get("ok") and vd_res.get("moved"):
                    log_event("检测到真人参战，已将超级鸡马切回当前主桌面以便键鼠操控")
            except Exception:
                pass
        else:
            vd_name = str(CFG.get("match", {}).get("virtualDesktop", virtual_desktop.DEFAULT_GAME_DESKTOP_NAME) or "").strip()
            if vd_name:
                try:
                    vd_res = virtual_desktop.ensure_game_on_desktop(name=vd_name, hwnd=int(win["hwndDec"]), game_api=GAME)
                    if vd_res.get("ok") and vd_res.get("moved"):
                        log_event("已将超级鸡马移至专属虚拟桌面「%s」（不抢占主桌面）" % vd_name)
                except Exception:
                    pass
    if win.get("iconic") or not win.get("visible"):
        try:
            win = game("/window?restore=1" + ("&focus=1" if has_human else ""), timeout=4)
        except Exception:
            pass
    return win


def recover(reason):
    if not RUNNING or STOP.is_set():
        return
    if not RECOVERY.acquire(blocking=False):
        return
    try:
        log_event("重启游戏：" + reason)
        _kill_game_process()
        time.sleep(3)
        _launch_game_visible()
        wait_health(120)
        ensure_visible_game_window(allow_relaunch=False)
        if not RUNNING or STOP.is_set():
            return
        game(reset_url(), timeout=20)
        push_rules()
        deadline = time.time() + 70
        while time.time() < deadline:
            st = game("/state", timeout=5)
            if in_match_scene(st):
                break
            time.sleep(1)
        apply_identity()
        for _ in range(40):
            st = game("/state", timeout=5)
            box = game("/box", timeout=5)
            if st.get("phase") == "PLACE" and box.get("open"):
                break
            if st.get("phase") == "PLAY":
                break
            time.sleep(0.25)
        replay_places()
        capture_map()
    finally:
        RECOVERY.release()


def heartbeat():
    fails = 0
    while True:
        time.sleep(2)
        # An installed spectator mod must not reopen a game the human closed.
        if not RUNNING or STOP.is_set():
            fails = 0
            continue
        if not SEEN_HEALTH:
            health_ok()
            continue
        if INFLIGHT["on"] and time.time() - INFLIGHT["since"] < 90:
            continue
        if health_ok():
            fails = 0
            continue
        fails += 1
        if fails < 3:
            continue
        fails = 0
        try:
            recover("心跳中断")
        except Exception as ex:
            log_event("重启失败 " + str(ex))


def wait_health(seconds=120):
    global SEEN_HEALTH
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            h = game("/health", timeout=3)
            if h.get("ok"):
                SEEN_HEALTH = True
                return h
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(1)
    raise RuntimeError("game API did not come up")


def script_for(spawn_x):
    shift = ((-24.0) - float(spawn_x)) / 12.8

    def t(v):
        return round(v + max(0.0, shift), 2)

    return {
        "timeout": 8,
        "speed": 1,
        "steps": [
            {"t": 0, "right": 1, "sprint": 1},
            {"t": t(0.38), "right": 1, "sprint": 1, "jump": 1},
            {"t": t(0.65), "jump": 0},
            {"t": t(1.12), "jump": 1},
            {"t": t(1.45), "jump": 0},
        ],
    }


PLACE_SYSTEM = (
    "你在玩 Ultimate Chicken Horse 的放置阶段。只回复一个 JSON 对象，不要解释。"
    "放：{\"action\":\"place\",\"piece\":\"箱子里的名字\",\"x\":-16,\"y\":-4,\"rot\":0}。"
    "不放：{\"action\":\"skip\"}。rot 只能是 0、90、180、270。没有 heldPiece 时，piece 必须来自 box。"
    "box 只列出当前尚未被领取的具体道具，别人拿走的那件不能再选；同名道具可能有多件。"
    "截图像素换算：x = left + (pixelX/width)*(right-left)，y = top - (pixelY/height)*(top-bottom)，pixelY 从画面上往下量。"
    "placementFeedback 包含之前每次失败的道具、请求坐标、实际吸附坐标、旋转和游戏确认的原因。"
    "请据此改位置或旋转，不要重复已失败的吸附位置和角度；示例坐标仅表示格式，不是推荐落点。"
    "heldPiece 非空表示仍拿着该道具，不能通过修改 piece 名字换道具，只能继续放它或 skip。"
    "takenThisRound 是本轮别人已经放下的道具与放置者；同名剩余件仍可选，但不要把别人已放的当成箱中剩余，位置参照物以最新地图为准。"
    "游戏没有给出具体原因时会明确注明未知，不要把猜测当成已知规则。"
    "box 中 effect、caution 是当前道具的代码核实说明，placement、parameters 是本机预制件数据。"
    "只需选择本箱的一件。静态平台并不一律需要支撑，以 needsContact 为准；禁止重叠，旋转后要按完整尺寸留空。"
    "placementHints 是按当前场景预检的候选落点，可直接回复 {\"action\":\"place\",\"candidateId\":\"当前候选编号\",\"plan\":\"你的战术\"}。"
    "选候选时不必重复填写 piece/x/y/rot；若填写必须与候选一致。候选只保证当前放置检查通过，不保证可到旗或能坑到别人。"
    "也允许沿用 piece/x/y/rot 自行指定位置；没有候选不代表无处可放。仍拿着道具时只使用该道具的候选。"
    "候选编号不表示优先级。比较位置与出生点、终点的相对关系；选出生点后方的候选时，要有实际绕回去的路线。"
    "搭路要留下一处自己能跳到、且能继续向终点走的落点；拆除炸弹会消失，不能当作留在场上的台阶。"
    "map.spawn 是关卡参考出生点；mapReadback 对比出生点、终点与附近外框上沿。先看缺口在哪里，别把平台垫在与自己的路线无关的位置。"
    "isTrigger=true 的地形是触发区，不能默认外框能站立；collisionTags 是原版标签。NoPlace 仅限制放置，是否能站立仍要看 Solid 等碰撞标签。"
    "先判断当前有没有可走的主线。需要搭路时补真实缺口；已有主线时可以布置干扰，但要说明作用到哪一段，不能把陷阱硬说成助跳。"
    "结合 map.spawn 与 map.goal、平台前沿和当前已放道具选位置；靠近旗子的上方并不等于能帮人接近旗子。"
    "路线可逐轮搭建，不必谎称一件道具就能打通全图；后续铺垫必须明确目前还缺哪一步。"
    "候选落点带 where 字段（相对出生点/旗子的格数方位），选与路线缺口吻合的候选。"
    "请在 JSON 中提供 plan，放在动作字段之前，用一句话说明这个道具补的是路线的哪一段："
    "用第一人称口吻说一句给观众看的打算，建议 12～28 字，最多 40 字，交代接下来一两步。"
    "例如‘先垫一块板，再借墙跳上去。’具体内容必须对应你本次选的道具和位置，不要照抄例句。"
    "讲打算，不要把尚未完成的动作说成已经成功；不用坐标、字段名、长篇分析或换行。"
)
PLACE_SYSTEM += banter.ACTION_NOTE
PLACE_SYSTEM += (
    "空间与方向必须分别核对：rot=0 是该道具的预制件默认姿态，绝不表示一律朝右。"
    "box.directions 列出每个 rot 的真实作用方向；候选 effects 已按该候选角度计算，directionLabel 是朝向，originOffset 是作用入口相对道具中心的偏移，area 是风区/火焰区的角点偏移。"
    "方向来自原版组件；没有给出的机制不得靠图标或英文名字猜。弹体 direction 只是初始射向，不保证命中。"
    "spatialContext.spawnFront 才是出生平台朝终点一侧的前沿；出生参考点与平台前沿不同，‘终点前下方’也不同于‘终点上方’。"
    "上吹风扇必须让角色能进入它上方的风区；放在旗子上方不能把旗子下方的人托上旗台。大炮必须先进入炮口，放在出生点后方就要先折返。"
    "放置输出补充 intent（bridge搭路/boost助推/trap干扰/setup后续铺垫）和 target（spawn_front出生前沿/main_route中途路线/goal_approach终点接近区/spawn_back出生后方）。"
    "用 plan 如实说位置、方向和用途；想设陷阱可以明确说干扰，不要把任何合法候选都包装成助跳。若是后续布局，说明当前尚不能直接生效。"
)
RUN_SYSTEM = (
    "你在玩 Ultimate Chicken Horse 的跑图。只回复 JSON："
    "{\"action\":\"run\",\"steps\":[{\"t\":0,\"right\":1,\"sprint\":1},{\"t\":0.4,\"jump\":1}]}。"
    "t 从出生起、严格递增、最多 30 步。键值只能是 0 或 1，没写的键保持上一拍。"
    "last.cause 是上次死因。samples 约每 0.2 秒一条 [t,x,y,vx,vy]。据此改路线，不要重犯同一种死法。"
    "截图像素换算：x = left + (pixelX/width)*(right-left)，y = top - (pixelY/height)*(top-bottom)。"
    "跳跃高度取决于按住 jump 的时长：点按(0.05s)只跳一点点，按住 0.35~0.5s 才是满跳；"
    "再次起跳必须先松开 jump 再按下，不能自动连跳；冲刺约 12.8/秒，步行约 9/秒。"
    "左右方向键也会持续保持：转向时显式将反方向键设为 0，不能同时按住 left 和 right。"
    "撞墙时按住朝墙方向并反复跳可以蹬墙上升。不要盲目连点 jump。"
    "map 是本轮建造结束后的最新地图，obstacleGuide 说明其中各类机关。不要把移动平台当静态块。"
    "spawn 是你的实际出生坐标；先检查终点高低、可落脚的台面和路线中的坑。"
    "mapReadback 列出出生点与终点附近的地形上沿：若出生点已在台面上，就从当前台面规划，不要再假设自己在谷仓底。"
    "terrain 的中心不是台面：上沿为 y+h/2、左右边界为 x±w/2。isTrigger=true 的区域不等于可站立平台，仍须留意危险标签。"
    "last.steps 是上次实际提交的按键时间轴，last.readback 是由真实轨迹计算的摘要，不是碰撞原因猜测。"
    "遇到 not moving，要看轨迹从哪一秒、什么位置停住；它不代表一直没离开出生点。"
    "重试要针对停住前的动作和落点作具体调整，不能只换一句 plan 而照抄整段时间轴。"
    "每次提交都消耗一次计分尝试，并非免费预演；成功立即结束本轮尝试。按尝试次数少、用时短排序，加分为 3/2/1/0。"
    "请在 JSON 中先提供 plan：一句给观众看的第一人称打算，建议 12～28 字，最多 40 字，交代接下来一两步。"
    "如‘先借平台上墙，再冲向旗子。’重试时可说‘刚才跳晚了，这次提前起跳。’"
    "内容要对应本次路线和真实失败反馈，不要照抄例句、不编造结果，不用坐标、字段名、长篇分析或换行。按键时间轴仍只用现有字段。"
)
RUN_SYSTEM += banter.ACTION_NOTE


def load_piece_knowledge():
    path = os.path.join(ROOT, "tournament", "piece_catalog.json")
    try:
        catalog = game("/pieces", timeout=12)
        items = catalog.get("pieces") or []
        if items:
            knowledge.install(items)
            return
    except Exception:
        pass
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as source:
            knowledge.install(json.load(source).get("pieces") or [])


def current_map(previous):
    try:
        value = game("/map", timeout=8)
        if isinstance(value, dict) and not value.get("error") and "terrain" in value:
            return value
    except Exception:
        pass
    return previous or {}


def is_real(contestant):
    if coplay.is_human(contestant) or coplay.is_off(contestant) or coplay.is_mcp(contestant) or coplay.is_jev(contestant):
        return False
    if TAPE and TAPE.playing:
        return contestant.get("player") in TAPE.data["config"].get("realPlayers", [])
    return (contestant.get("provider") or "fake") not in ("fake", "", "human", "mcp", "jev", "off") and bool(contestant.get("apiKey"))


def decision_cfg():
    block = CFG.get("decision") or {}
    return int(block.get("timeoutSec") or 45), block.get("defaultAction") or "skip_round"


def retry_max():
    return max(1, int((CFG.get("retry") or {}).get("max") or 3))


def round_budget():
    match = CFG.get("match") or {}
    return None if match.get("roundBudgetEnabled", True) is False else max(60, int(match.get("roundBudgetSec") or 480))


def think_timeout():
    match = CFG.get("match") or {}
    return None if match.get("thinkTimeoutEnabled", True) is False else max(10, min(7200, int(match.get("thinkTimeoutSec") or 50)))


def push_rules():
    """Tell the mod the configurable party-box rules (bomb guarantee)."""
    match = CFG.get("match") or {}
    streak = max(0, min(5, int(match.get("bombStreak") if match.get("bombStreak") is not None else 1)))
    count = max(1, min(4, int(match.get("bombCount") or 2)))
    try:
        game("/arena/rules?bombStreak=%d&bombCount=%d" % (streak, count), timeout=5)
    except Exception:
        pass


def slim_map(mp):
    terrain = []
    for item in (mp or {}).get("terrain") or []:
        if item.get("w", 99) > 120 or item.get("h", 99) > 80:
            continue
        trow = {k: item.get(k) for k in ("name", "x", "y", "w", "h", "rot", "type", "isTrigger", "collisionTags")}
        if item.get("occupiedBounds"):
            trow["occupiedBounds"] = item["occupiedBounds"]
        elif all(isinstance(item.get(k), (int, float)) for k in ("x", "y", "w", "h")):
            cx, cy, w, h = float(item["x"]), float(item["y"]), float(item["w"]), float(item["h"])
            trow["occupiedBounds"] = [round(cx - w * 0.5, 2), round(cy - h * 0.5, 2), round(cx + w * 0.5, 2), round(cy + h * 0.5, 2)]
        terrain.append(trow)
        if len(terrain) >= 120:
            break
    pieces = []
    for item in (mp or {}).get("pieces") or []:
        if not isinstance(item, dict):
            continue
        try:
            py_val = float(item.get("y", 0.0))
        except (TypeError, ValueError):
            py_val = 0.0
        if py_val < -40.0:
            continue
        geom_chk = item.get("geometry")
        occ_chk = geom_chk.get("occupiedBounds") if isinstance(geom_chk, dict) else None
        if isinstance(occ_chk, (list, tuple)) and len(occ_chk) == 4:
            try:
                if float(occ_chk[3]) < -40.0:
                    continue
            except (TypeError, ValueError):
                pass
        nm_str = str(item.get("name") or "").strip()
        if not nm_str:
            try:
                pw_val = float(item.get("w") or 0.0)
                ph_val = float(item.get("h") or 0.0)
            except (TypeError, ValueError):
                pw_val, ph_val = 0.0, 0.0
            if pw_val <= 0.35 and ph_val <= 0.35:
                continue
        row = {k: item.get(k) for k in ("name", "sourceName", "category", "killType", "x", "y", "w", "h", "rot", "orientation", "flipX", "flipY") if k in item or k in ("name", "x", "y", "rot")}
        if item.get("effects"):
            row["effects"] = item["effects"]
        if item.get("surface"):
            row["surface"] = item["surface"]
        if isinstance(item.get("motion"), dict) and item["motion"]:
            row["motion"] = item["motion"]
        geom = item.get("geometry")
        if isinstance(geom, dict) and geom.get("occupiedBounds"):
            g_out = {"occupiedBounds": geom["occupiedBounds"]}
            if isinstance(geom.get("solidSubBoxes"), list) and geom.get("solidSubBoxes"):
                g_out["solidSubBoxes"] = geom["solidSubBoxes"][:12]
            if isinstance(geom.get("hazardSubBoxes"), list) and geom.get("hazardSubBoxes"):
                g_out["hazardSubBoxes"] = geom["hazardSubBoxes"][:8]
            if geom.get("emptyInteriorRatio") is not None:
                g_out["emptyInteriorRatio"] = geom["emptyInteriorRatio"]
            row["geometry"] = g_out
        pieces.append(row)
    return {
        "terrain": terrain,
        "pieces": pieces,
        "goal": (mp or {}).get("goal"),
        "spawn": (mp or {}).get("spawn"),
        "spawns": (mp or {}).get("spawns"),
        "body": (mp or {}).get("body"),
        "physics": (mp or {}).get("physics"),
    }


def map_readback(mp, spawn=None):
    """Expose rectangle edges without recommending or executing a route."""
    origin = spawn or (mp or {}).get("spawn")
    goal = (mp or {}).get("goal")
    if isinstance(origin, (list, tuple)):
        origin = dict(x=origin[0], y=origin[1])
    if not origin:
        return {}
    output = {"referenceSpawn": origin, "notice": "仅为原始地图外框的几何摘要，不保证安全、可落脚或路线可达。坐标 x 向右、y 向上；terrain.w/h 是世界轴对齐外框。"}
    if goal:
        output["goalOffset"] = [round(goal["x"] - origin["x"], 2), round(goal["y"] - origin["y"], 2)]
    edges = []
    for item in (mp or {}).get("terrain") or []:
        if item.get("isTrigger") is not False or not all(isinstance(item.get(k), (int, float)) for k in ("x", "y", "w", "h")):
            continue
        if item["w"] > 40 or item["h"] > 20:
            continue
        edges.append(dict(name=item.get("name"), left=round(item["x"] - item["w"] / 2, 2), right=round(item["x"] + item["w"] / 2, 2), top=round(item["y"] + item["h"] / 2, 2), collisionTags=item.get("collisionTags")))
    def distance(edge, point):
        return max(edge["left"] - point["x"], 0, point["x"] - edge["right"]) + abs(edge["top"] - point["y"])
    output["nearSpawnEdges"] = sorted(edges, key=lambda edge: distance(edge, origin))[:3]
    if goal:
        output["nearGoalEdges"] = sorted(edges, key=lambda edge: distance(edge, goal))[:3]
    return output


def level_view(force=False):
    if ROUND_VIEW["png"] is not None and not force:
        return ROUND_VIEW
    try:
        png = game("/screenshot?view=level&long=1024", timeout=20)
        info = game("/screenshotinfo", timeout=5)
    except Exception:
        return ROUND_VIEW
    if isinstance(png, (bytes, bytearray)) and png[:8] == b"\x89PNG\r\n\x1a\n":
        ROUND_VIEW["png"] = png
        ROUND_VIEW["info"] = info if isinstance(info, dict) else {}
    return ROUND_VIEW


def remember_memory(player, line):
    bucket = MEMORY.setdefault(player, {"placed": [], "notes": [], "ranks": []})
    bucket["notes"].append(line)
    if len(bucket["notes"]) > 8:
        del bucket["notes"][:-8]


def add_usage(contestant, reply):
    row = USAGE.setdefault(contestant["id"], {"prompt": 0, "completion": 0, "calls": 0, "ms": 0})
    row["prompt"] += int(reply.get("prompt") or 0)
    row["completion"] += int(reply.get("completion") or 0)
    row["calls"] += 1
    row["ms"] += int(reply.get("ms") or 0)
    set_player(contestant["player"], tokens=row["prompt"] + row["completion"], calls=row["calls"], modelMs=row["ms"])


def log_model(name, kind, reply):
    if not LOG_DIR:
        return
    text = public_text(reply.get("text"))
    if "data:image" in text or "base64" in text:
        text = text[:200] + " …"
    path = os.path.join(LOG_DIR, "model.jsonl")
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(public_data({
            "t": time.strftime("%H:%M:%S"),
            "name": name,
            "kind": kind,
            "ok": reply.get("ok"),
            "error": reply.get("error"),
            "prompt": reply.get("prompt"),
            "completion": reply.get("completion"),
            "ms": reply.get("ms"),
            "text": text[:2000],
            "issues": reply.get("issues") or [],
            "requests": reply.get("requests", 1),
            "attemptHistory": reply.get("attemptHistory") or [],
        }), ensure_ascii=False) + "\n")


def ask_model(contestant, system, user, image, validate):
    set_player(contestant["player"], status="THINKING", thought="正在思考…", plan="", actionCaption="")
    stream = []
    def on_delta(piece):
        stream.append(piece)
        set_player(contestant["player"], thought="".join(stream)[-1600:])
    def on_retry(feedback):
        gate()
        stream.clear()
        set_player(contestant["player"], thought="正在修正动作：" + public_text(feedback["reason"])[:180], actionCaption="回复纠错中")
    kind = "place" if system == PLACE_SYSTEM else "run"
    key = [STATE.get("round"), contestant["player"], kind]
    if TAPE and TAPE.playing:
        saved = TAPE.event("model", key)
        reply = copy.deepcopy(saved["reply"])
        obj = reply.get("obj")
        if reply.get("ok") and kind == "place" and obj.get("action") == "place":
            obj.pop("candidateId", None)
            obj.pop("netId", None)
            box = game("/box", timeout=5)
            if not held_piece(box, contestant["player"]):
                slot = saved.get("slot")
                item = next((i for i in box.get("box", []) if i.get("slot") == slot and i.get("name") == obj["piece"]), None)
                if item is None:
                    raise replay.Diverged("回放选物与原箱子不一致")
                obj["netId"] = item["netId"]
        if reply.get("ok") and not validate(reply["obj"]):
            raise replay.Diverged("保存的动作未通过当前规则校验")
        replay_chat()
        set_player(contestant["player"], thought="已读取本场原始决定，准备行动。")
        gate()
        time.sleep(.7)
    else:
        wait_started = RECORDER.stamp() if RECORDER else 0
        reply = mind.think(
            contestant, system, user,
            image_png=image, timeout=think_timeout(), retries=retry_max(), validate=validate, on_delta=on_delta, on_retry=on_retry, checkpoint=gate,
        )
        if RECORDER:
            RECORDER.waited(wait_started)
        if TAPE:
            obj = reply.get("obj") or {}
            offered = json.loads(user).get("box", [])
            selected = next((i for i in offered if i.get("netId") == obj.get("netId") and obj.get("netId") is not None), None)
            if selected is None:
                selected = next((i for i in offered if i.get("name") == obj.get("piece")), {})
            TAPE.event("model", key, {"reply": reply, "slot": selected.get("slot")})
        add_usage(contestant, reply)
    log_model(contestant["name"], reply.get("kind"), reply)
    if reply.get("ok"):
        set_player(contestant["player"], plan=reply["obj"].get("plan"), actionCaption="")
        schedule_banter(contestant, "行动前", opening=reply["obj"])
    return reply


def party_context(player=None):
    with LOCK:
        roster = active_contestants()
        players = [{"player": c["player"], "name": c["name"], "human": coplay.is_human(c)} for c in roster if c["player"] not in KICKED]
        return {"players": players, "you": next((c for c in players if c["player"] == player), None),
                "recentChat": copy.deepcopy(STATE.get("chat", [])[-4:])}


def evidence_view(proposal=None, preview=None, result=None, actor=""):
    """An event-time offscreen map; never capture F8 or switch the live camera."""
    if not isinstance(ROUND_VIEW.get("png"), (bytes, bytearray)):
        return None
    try:
        png = game("/screenshot?view=level&long=1024", timeout=4)
        info = game("/screenshotinfo", timeout=3)
        return visual_context.annotate(png, info, current_map({}), proposal, preview, result, actor)
    except MatchStopped:
        raise
    except Exception:
        return None


def save_visual_evidence(kind, image, data):
    identifier = "%s-%s" % (kind, time.time_ns())
    if LOG_DIR:
        try:
            image_name = ""
            if image:
                folder = Path(LOG_DIR, "visuals"); folder.mkdir(exist_ok=True)
                image_name = "visuals/" + identifier + ".png"
                Path(LOG_DIR, image_name).write_bytes(image)
            with open(os.path.join(LOG_DIR, kind + ".jsonl"), "a", encoding="utf-8") as handle:
                handle.write(json.dumps(public_data({"id": identifier, "image": image_name, **data}), ensure_ascii=False) + "\n")
        except OSError:
            pass
    return identifier


def attempt_readback(result, steps, spawn):
    """Measured trajectory facts; no inferred hit object or replacement action."""
    samples = result.get("samples") or []
    readback = {}
    if samples:
        end = samples[-1]
        readback["endPosition"] = end[1:3]
        if spawn and len(spawn) >= 2:
            readback["displacementFromSpawn"] = [round(end[1] - spawn[0], 2), round(end[2] - spawn[1], 2)]
        readback["xRange"] = [min(row[1] for row in samples), max(row[1] for row in samples)]
        stationary = end[0]
        for row in reversed(samples):
            if abs(row[1] - end[1]) + abs(row[2] - end[2]) > .15:
                break
            stationary = row[0]
        readback["stationaryFromSeconds"] = stationary
    controls = {}
    for step in steps:
        controls.update({k: v for k, v in step.items() if k != "t"})
    readback["finalHeldKeys"] = controls
    readback["notice"] = "仅为轨迹与按键记录，未确认具体碰撞原因；所有时间均从本次尝试起点计算"
    return readback


def emit_chat(speaker, line, target, match_id, rnd, spectator=False, evidence_ref=None):
    if not line.get("text") and not line.get("emoji"):
        return False
    with LOCK:
        if spectator and speaker["player"] == STATE.get("activePlayer"):
            return False
        if not RUNNING or STOP.is_set() or PAUSE.is_set() or STATE.get("matchId") != match_id or STATE.get("round") != rnd or speaker["player"] in KICKED:
            return False
        item = public_data({"id": str(time.time_ns()), "player": speaker["player"], "name": speaker["name"],
                            "character": speaker.get("character", ""), "color": speaker.get("color", "#ffffff"),
                            "text": line["text"], "emoji": line["emoji"], "to": target, "round": rnd, "at": time.time(),
                            "source": "banter", "depth": 0})
        if evidence_ref:
            item["evidenceRef"] = evidence_ref
        STATE["chat"] = (STATE.get("chat", []) + [item])[-8:]
        if item["text"]:
            CHAT_MEMORY.append({k: item[k] for k in ("id", "player", "name", "text", "round")})
            del CHAT_MEMORY[:-24]
        if RECORDER:
            RECORDER.chat(item)
        if TAPE and not TAPE.playing:
            TAPE.chat(item)
        if LOG_DIR:
            try:
                with open(os.path.join(LOG_DIR, "chat.jsonl"), "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            except OSError:
                pass
        HUD_DIRTY.set()
        if item["text"] and (CFG.get("match") or {}).get("liveVoiceEnabled", False):
            try:
                smap = voice_dubbing.build_seat_voice_map(active_contestants())
                voice_dubbing.LIVE_PLAYER.enqueue(
                    item["text"],
                    name=speaker.get("name", ""),
                    model=speaker.get("model", ""),
                    player=speaker.get("player", 0),
                    emoji=item.get("emoji", ""),
                    seat_map=smap,
                    cfg=CFG,
                )
            except Exception:
                pass
        return True


def record_chat_usage(response, match_id):
    with LOCK:
        if STATE.get("matchId") != match_id:
            return
        usage = STATE.setdefault("chatUsage", {"prompt": 0, "completion": 0, "calls": 0, "ms": 0})
        for key in ("prompt", "completion", "ms"):
            usage[key] += int(response.get(key) or 0)
        usage["calls"] += 1


def schedule_banter(actor, event, opening=None, result=None):
    """A bounded spectator reaction, off the action thread, never the active player."""
    if not RUNNING or STOP.is_set() or PAUSE.is_set():
        return
    if TAPE and TAPE.playing:
        replay_chat()
        return
    line = banter.message(opening, public_text)
    if opening is not None and not (line["text"] or line["emoji"]):
        return
    if opening is not None:
        with LOCK:
            match_id, rnd = STATE.get("matchId"), STATE.get("round")
        target = line["to"] if line["to"] != actor["player"] else 0
        emit_chat(actor, line, target, match_id, rnd)
    if not (CFG.get("match") or {}).get("banterEnabled", False):
        return
    if opening is not None and line["emoji"] and not line["text"]:
        return
    if not CHAT_BUSY.acquire(blocking=False):
        return
    with LOCK:
        match_id, rnd = STATE.get("matchId"), STATE.get("round")
        active = STATE.get("activePlayer")
        peers = [copy.deepcopy(c) for c in CFG["contestants"] if c["player"] not in (actor["player"], active) and is_real(c) and c["player"] not in KICKED and c["player"] not in FORFEIT]
        if CHAT_RATE["matchId"] != match_id or CHAT_RATE["round"] != rnd:
            CHAT_RATE.update(matchId=match_id, round=rnd, count=0, next=0)
        if not peers or CHAT_RATE["count"] >= 6 or time.monotonic() < CHAT_RATE["next"]:
            CHAT_BUSY.release()
            return
        CHAT_RATE.update(count=CHAT_RATE["count"] + 1, next=time.monotonic() + random.uniform(22, 35))
        peer = next((c for c in peers if c["player"] == line["to"]), random.choice(peers))
        actor = copy.deepcopy(actor)
        context = {"event": event, "actor": actor["name"], "round": rnd,
                   "result": {k: (result or {}).get(k) for k in ("result", "cause", "attempt", "scores")},
                   "players": [{"player": c["player"], "name": c["name"]} for c in CFG["contestants"]],
                   "recentChat": copy.deepcopy(STATE.get("chat", [])[-4:]),
                   "recentPlans": [{"name": c["name"], "plan": c.get("plan", "")} for c in STATE.get("contestants", []) if c.get("plan")],
                   "placedThisRound": [{"by": name_of(p["player"]), "piece": knowledge.describe({"name": p["piece"]})["label"]} for p in ROUND_PLACED[-4:]],
                   "instruction": "只回应确实发生的事，可接刚才的豪言或想法；不知道是谁造成死亡时，不要指认凶手。"}
        quotes = [q for q in CHAT_MEMORY if q["player"] in (actor["player"], peer["player"])][-6:]
        context["evidence"] = visual_context.evidence(actor, event, opening, result, quotes, context["placedThisRound"])
        context["visualNotice"] = "截图来自事件时的地图；红线是本次游戏记录的轨迹。轨迹终点不代表死亡点，方向箭头不表示作用范围。"

    try:
        image = evidence_view(proposal=opening if opening and opening.get("action") == "place" else None,
                              result=result, actor=actor["name"])
    except MatchStopped:
        CHAT_BUSY.release()
        raise
    context["hasSceneImage"] = bool(image)
    evidence_ref = save_visual_evidence("chat-evidence", image, {"round": rnd, "actor": actor["player"], "event": event, "facts": context["evidence"]})
    requested_at = time.monotonic()

    def exchange():
        acquired = False
        try:
            acquired = mind.GATE.acquire(blocking=False)
            if not acquired:
                return
            if opening is None:
                first = dict(context, name=peer["name"], persona=peer.get("persona", ""), instruction="根据真实结果，向当事人短短说一句。")
                response = banter.reply(peer, first, brain.converse, image_png=image)
                record_chat_usage(response, match_id)
                line_first = banter.grounded_message(brain.parse_json_object(response.get("text") or ""), first, public_text)
                if time.monotonic() - requested_at > 15:
                    return
                if not emit_chat(peer, line_first, actor["player"], match_id, rnd, spectator=True, evidence_ref=evidence_ref):
                    return
                return  # A spectator reacts once; the active contestant keeps playing.
            else:
                speaker, target, previous = peer, actor, line
            with LOCK:
                current = RUNNING and not STOP.is_set() and not PAUSE.is_set() and STATE.get("matchId") == match_id and STATE.get("round") == rnd
            if not current:
                return
            reply_context = dict(context, name=speaker["name"], persona=speaker.get("persona", ""), other=target["name"], message=previous, instruction="只接对方这一句话，最多一句，不继续发起新对话。")
            response = banter.reply(speaker, reply_context, brain.converse, image_png=image)
            record_chat_usage(response, match_id)
            answer = banter.grounded_message(brain.parse_json_object(response.get("text") or ""), reply_context, public_text)
            if time.monotonic() - requested_at <= 15:
                emit_chat(speaker, answer, target["player"], match_id, rnd, spectator=True, evidence_ref=evidence_ref)
        except Exception as ex:
            save_visual_evidence("chat-evidence", None, {"round": rnd, "actor": actor["player"], "event": event,
                                 "replyUnavailable": ex.kind if isinstance(ex, brain.ModelError) else type(ex).__name__})
        finally:
            if acquired:
                mind.GATE.release()
            CHAT_BUSY.release()
    threading.Thread(target=exchange, daemon=True).start()


def spectator_tick():
    if not RUNNING or STOP.is_set() or PAUSE.is_set() or not (CFG.get("match") or {}).get("banterEnabled") or (TAPE and TAPE.playing):
        return
    with LOCK:
        active = STATE.get("activePlayer")
        actor = next((c for c in CFG["contestants"] if c["player"] == active), None)
        phase = STATE.get("phase")
    if actor and phase in ("PLACE", "PLAY"):
        schedule_banter(actor, "旁观等待", result={"result": "尚未出结果，不要编造成功或翻车"})


def replay_chat():
    if not TAPE or not TAPE.playing:
        return
    for item in TAPE.due_chat():
        if item.get("round") != STATE.get("round"):
            continue
        spectator_tick()
        speaker = next((c for c in CFG["contestants"] if c["player"] == item["player"]), None)
        if speaker:
            emit_chat(speaker, item, item.get("to", 0), STATE.get("matchId"), STATE.get("round"))


def round_over_budget(started):
    budget = round_budget()
    value = budget is not None and time.time() - started > budget
    return TAPE.event("budget", STATE.get("round"), value) if TAPE else value


def request_decision(contestant, reason):
    timeout, default = decision_cfg()
    item = {
        "id": "d%d" % int(time.time() * 1000),
        "player": contestant["player"],
        "name": contestant["name"],
        "reason": reason,
        "retryBudget": retry_max(),
        "options": ["retry", "skip_round", "kick"],
        "default_after_sec": timeout,
        "default_action": default,
    }
    DECISION_WAIT.clear()
    with LOCK:
        STATE["decision"] = item
        STATE["statusText"] = "等待决定：%s（%s）" % (contestant["name"], reason)
    log_event("等待决定 %s：%s" % (contestant["name"], reason))
    deadline = time.time() + timeout
    action = None
    if TAPE and TAPE.playing:
        action = TAPE.event("decision", [STATE.get("round"), contestant["player"]])
    while not action and time.time() < deadline:
        if STOP.is_set():
            raise MatchStopped()
        if DECISION_WAIT.is_set():
            action = item.get("action")
            break
        time.sleep(0.2)
    if not action:
        action = default
        log_event("%s 决定超时，默认 %s" % (contestant["name"], action))
    if TAPE and not TAPE.playing:
        TAPE.event("decision", [STATE.get("round"), contestant["player"]], action)
    with LOCK:
        STATE["decision"] = None
        item["resolved"] = action
        STATE.setdefault("decisions", []).append(item)
        rnd = STATE.get("round") or 0
        STATE["statusText"] = ("比赛中 · 第 %d 轮" % rnd) if rnd else "比赛中"
    log_event("决定 %s → %s" % (contestant["name"], action))
    if action == "kick":
        KICKED.add(contestant["player"])
        set_player(contestant["player"], status="KICKED", thought="已踢出，分数冻结")
    elif action == "skip_round":
        FORFEIT.add(contestant["player"])
        set_player(contestant["player"], status="ERROR", thought="本轮弃权：" + reason)
    return action


def valid_place(obj, names):
    return bool(actions.placement(obj, names))


def valid_run(obj):
    return bool(actions.run(obj))


def held_piece(box, player):
    return next((item.get("piece") for item in box.get("holding", []) if item.get("player") == player), None)


def placement_path(player, decision, box):
    """Bind a fresh choice to one box instance; retries keep the held piece."""
    query = {"player": player, "piece": decision["piece"], "x": decision["x"], "y": decision["y"], "rot": decision.get("rot", 0)}
    if not held_piece(box, player):
        item = next((it for it in box.get("box", []) if it.get("name") == decision["piece"] and
                     (decision.get("netId") is None or it.get("netId") == decision["netId"])), None)
        if item:
            if item.get("netId") is not None:
                query["netId"] = item["netId"]
            if item.get("slot") is not None:
                query["slot"] = item["slot"]
    return "/place?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)


_ADVICE_CACHE_LOCK = threading.Lock()
_ADVICE_INFLIGHT_LOCK = threading.Lock()
_ADVICE_CACHE = {"key": None, "at": 0.0, "result": None}
_DIRECTIONAL_HINT_KWS = (
    "crossbow", "shooter", "launcher", "cannon", "flamethrower", "lighter", "hockey",
    "blower", "fan", "spring", "saw", "spike", "barbed", "punch", "treadmill", "door", "arrow", "paper",
)


def corridor_bounds(mp):
    """Strict main corridor & real flight envelope: never behind spawn, never abyss below bridges."""
    spawn = (mp or {}).get("spawn") or {}
    goal = (mp or {}).get("goal") or {}
    if not all(isinstance(d.get(k), (int, float)) for d in (spawn, goal) for k in ("x", "y")):
        return None
    sx, sy = float(spawn["x"]), float(spawn["y"])
    gx, gy = float(goal["x"]), float(goal["y"])
    return (
        min(sx, gx) - 1.0,
        max(sx, gx) + 1.0,
        min(sy, gy) - 2.2,
        max(sy, gy) + 8.5,
    )


def in_corridor(x, y, mp):
    bounds = corridor_bounds(mp)
    if bounds is None:
        return True
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return False
    min_x, max_x, min_y, max_y = bounds
    return min_x <= fx <= max_x and min_y <= fy <= max_y


def _is_directional_item(item, desc):
    if desc.get("directions"):
        return True
    low = str((item or {}).get("name") or "").lower()
    return any(k in low for k in _DIRECTIONAL_HINT_KWS)


def _bomb_blast_half(piece_name):
    """Exact UCH BombKillzone half-extent verified via /audit/pieces (Bomb Mini=0.9->0.45, 3x3 Bomb=2.9->1.45, Bomb Mega=4.9->2.45)."""
    low = str(piece_name or "").lower()
    if "spraypaint" in low or "paint" in low:
        return 0.0
    if "mega" in low:
        return 2.45
    if "mini" in low:
        return 0.45
    return 1.45


def _bomb_hits_pieces(piece_name, bx, by, mp):
    """Return list of placed corridor pieces whose real bounds overlap the bomb's exact UCH BombKillzone box."""
    half = _bomb_blast_half(piece_name)
    if half <= 0.0:
        return []
    hits = []
    for p in ((mp or {}).get("pieces") or []):
        if not isinstance(p, dict):
            continue
        nm = str(p.get("name") or "").strip()
        if not nm:
            continue
        try:
            px, py = float(p.get("x")), float(p.get("y"))
        except (TypeError, ValueError):
            continue
        if py < -40.0:
            continue
        geom = p.get("geometry") if isinstance(p.get("geometry"), dict) else {}
        occ = geom.get("occupiedBounds")
        if isinstance(occ, (list, tuple)) and len(occ) == 4:
            try:
                l, b, r, t = float(occ[0]), float(occ[1]), float(occ[2]), float(occ[3])
            except (TypeError, ValueError):
                continue
            if t < -40.0:
                continue
            # Require real positive Box2D overlap (0.02u inset avoids zero-area tangent grazes that miss in Unity).
            eff_h = max(0.05, half - 0.02)
            overlap = (bx + eff_h >= l) and (bx - eff_h <= r) and (by + eff_h >= b) and (by - eff_h <= t)
        else:
            pw = float(p.get("w") or 1.0) * 0.5
            ph = float(p.get("h") or 1.0) * 0.5
            eff_h = max(0.05, half - 0.02)
            overlap = (abs(bx - px) <= eff_h + pw) and (abs(by - py) <= eff_h + ph)
        if overlap:
            hits.append(p)
    return hits


def _corridor_probe_candidates(player, raw_candidates, box, mp):
    """Filter engine hints strictly to main corridor and actively probe gap/bridge-top/flight-arc spots via /placement/check."""
    bounds = corridor_bounds(mp)
    if bounds is None:
        return raw_candidates, []
    min_x, max_x, min_y, max_y = bounds
    spawn = mp["spawn"]
    goal = mp["goal"]
    sx, sy = float(spawn["x"]), float(spawn["y"])
    gx, gy = float(goal["x"]), float(goal["y"])
    direction = 1.0 if gx >= sx else -1.0
    base_y = 0.5 * (sy + gy)

    kept = []
    seen_keys = set()
    by_net = {}
    rots_by_net = {}
    dropped = 0
    for c in raw_candidates or []:
        if not isinstance(c, dict):
            continue
        c_cat = gundam_cockpit.classify_piece(c.get("piece"))
        c_has_blast = c_cat == "bomb" and bool(c.get("blastTargets"))
        if not in_corridor(c.get("x"), c.get("y"), mp) and not c_has_blast:
            dropped += 1
            continue
        nid = c.get("netId")
        rot = int(c.get("rot", 0) or 0)
        if c_cat == "bomb":
            key = (nid, c.get("piece"), int(round(float(c["x"]))), int(round(float(c["y"]))), rot)
        else:
            key = (nid, c.get("piece"), int(round(float(c["x"]) / 2.5)), int(round(float(c["y"]) / 1.5)), rot)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        kept.append(c)
        by_net[nid] = by_net.get(nid, 0) + 1
        rots_by_net.setdefault(nid, set()).add(rot)

    if not isinstance(box, dict) or not box.get("open"):
        return kept, (["已过滤 %d 个主走廊外（起点背后/桥底深渊）废候选" % dropped] if dropped else [])

    # Collect existing corridor bridges and last round's real flight arc points
    bridges = []
    for p in (mp.get("pieces") or []):
        if not isinstance(p, dict):
            continue
        nm = str(p.get("name") or "")
        if gundam_cockpit.classify_piece(nm) != "bridge":
            continue
        geom = p.get("geometry") if isinstance(p.get("geometry"), dict) else {}
        occ = geom.get("occupiedBounds")
        if isinstance(occ, (list, tuple)) and len(occ) == 4:
            left, bottom, right, top = float(occ[0]), float(occ[1]), float(occ[2]), float(occ[3])
            bx = 0.5 * (left + right)
        else:
            bx = float(p.get("x", 0.0))
            by = float(p.get("y", 0.0))
            w = float(p.get("w") or 2.0)
            h = float(p.get("h") or 1.0)
            rot_m = abs(float(p.get("rot") or 0.0)) % 180.0
            ew, eh = (h, w) if 45.0 <= rot_m <= 135.0 else (w, h)
            left, right, top = bx - ew * 0.5, bx + ew * 0.5, by + eh * 0.5
        if min_x <= bx <= max_x and top >= min_y:
            bridges.append({"x": bx, "left": left, "right": right, "top": top})
    bridges.sort(key=lambda b: b["x"])

    # Compute widest gap midpoints across spawn -> bridges -> goal
    spans = [(sx - 1.5, sx + 1.5)] + [(b["left"], b["right"]) for b in bridges] + [(gx - 1.5, gx + 1.5)]
    spans.sort(key=lambda sp: sp[0])
    gap_xs = []
    for i in range(len(spans) - 1):
        gap = spans[i + 1][0] - spans[i][1]
        if gap >= 2.8:
            mid = 0.5 * (spans[i][1] + spans[i + 1][0])
            gap_xs.append((gap, mid))
            if gap >= 10.0:
                gap_xs.append((gap * 0.8, spans[i][1] + gap * 0.33))
                gap_xs.append((gap * 0.8, spans[i][1] + gap * 0.67))
    gap_xs.sort(key=lambda row: -row[0])

    # Extract last round's real survivor flight arc points inside corridor
    flight_pts = []
    with LOCK:
        trails_snap = copy.deepcopy(STATE.get("trails") or [])
    for tr in trails_snap:
        if not isinstance(tr, dict) or tr.get("dead"):
            continue
        samples = tr.get("samples") or []
        step = max(1, len(samples) // 8)
        for s in samples[::step]:
            if isinstance(s, (list, tuple)) and len(s) >= 3:
                try:
                    fx, fy = float(s[1]), float(s[2])
                    if min_x + 1.5 <= fx <= max_x - 1.5 and min_y + 1.5 <= fy <= max_y - 0.3:
                        flight_pts.append((round(fx, 1), round(fy, 1)))
                except (TypeError, ValueError):
                    pass

    # Read latest round forensics so hard blockades inject targeted bomb demolition & escape platform probes!
    forensics = gundam_cockpit.COCKPIT.last_forensics()
    block_pieces = list(forensics.get("blockingPieces") or []) if isinstance(forensics, dict) else []
    spawn_blocked = bool(forensics.get("spawnBlocked")) if isinstance(forensics, dict) else False
    goal_blocked = bool(forensics.get("goalBlocked")) if isinstance(forensics, dict) else False
    bn_zone = (forensics.get("bottleneckZone") or {}) if isinstance(forensics, dict) else {}
    bn_blocked = bool(bn_zone.get("active")) and not bool(bn_zone.get("isGap"))
    has_blockade = spawn_blocked or goal_blocked or bn_blocked

    # Tag existing bridge escape candidates during spawn blockade (bomb demolition tags are verified strictly below via real blastTargets!)
    if has_blockade:
        for cand_obj in kept:
            pcat = gundam_cockpit.classify_piece(cand_obj.get("piece"))
            cx_k, cy_k = float(cand_obj.get("x", 0.0)), float(cand_obj.get("y", 0.0))
            if pcat == "bridge" and spawn_blocked and (-1.5 <= (cx_k - sx) * direction <= 8.5) and (sy + 1.5 <= cy_k <= sy + 8.5):
                cand_obj["forensicTag"] = "escape_blockade"

    # Determine which box items need corridor probing
    items = list(box.get("box") or [])
    deadline = time.monotonic() + (3.8 if len(kept) < max(4, len(items) * 2) else 2.4)
    probed_added = 0
    for item in items:
        if time.monotonic() >= deadline:
            break
        if not isinstance(item, dict) or not item.get("name"):
            continue
        pname = item["name"]
        nid = item.get("netId")
        slot = item.get("slot")
        desc = knowledge.describe(item)
        cat = gundam_cockpit.classify_piece(pname)
        is_dir = _is_directional_item(item, desc)
        ori_mode = str((((item.get("metadata") or {}).get("placement") or {}).get("orientation")) or "").upper()
        cur_cnt = by_net.get(nid, 0)
        cur_rots = rots_by_net.get(nid, set())
        corridor_pieces = [
            p_it for p_it in ((mp or {}).get("pieces") or [])
            if isinstance(p_it, dict) and p_it.get("x") is not None and p_it.get("y") is not None and float(p_it.get("y", 0.0)) >= -40.0
        ]
        # ALWAYS probe Bombs directly onto placed traps/blockade targets — never let 20 empty-air or distant trap hints skip real blockingPieces!
        force_bomb_targets = (cat == "bomb" and bool(corridor_pieces))
        force_forensic = force_bomb_targets or (has_blockade and ((cat == "bomb" and bool(block_pieces)) or cat == "bridge"))
        target_cnt = (max(18, cur_cnt + 10) if (cat == "bomb" and has_blockade and block_pieces) else (max(14, cur_cnt + 6) if force_forensic else (10 if is_dir else 8)))
        needed_rot_cnt = 1 if ori_mode == "NONE" else (2 if ori_mode in ("FLIPX", "FLIPY") else 3)
        if not force_forensic and cur_cnt >= target_cnt and (not is_dir or len(cur_rots) >= needed_rot_cnt):
            continue

        spots = []
        forensic_spot_tags = {}
        if cat == "bridge":
            # Highest priority during blockade: escape jump pads directly above/past the blocked spawn/goal/bottleneck!
            if spawn_blocked:
                for bp in block_pieces[:4]:
                    bpx, bpy = float(bp["x"]), float(bp["y"])
                    for pt in ((bpx, bpy + 2.5), (bpx + direction * 2.5, bpy + 3.0), (bpx - direction * 1.5, bpy + 2.5)):
                        spots.append(pt)
                        forensic_spot_tags[(int(round(pt[0])), int(round(pt[1])))] = ("escape_blockade", "【起点脱困】翻越 %s@(%.1f,%.1f)" % (bp["name"], bpx, bpy))
                for dx in (1.5, 3.5, 5.5, 7.5):
                    for dy in (2.5, 4.5, 6.5, 8.0):
                        pt = (sx + direction * dx, sy + dy)
                        spots.append(pt)
                        forensic_spot_tags.setdefault((int(round(pt[0])), int(round(pt[1]))), ("escape_blockade", "【起点脱困】高空越障跳板"))
            elif goal_blocked or bn_blocked:
                anchor_x = gx - direction * 2.5 if goal_blocked else float(bn_zone.get("centerX") or base_y)
                anchor_y = gy if goal_blocked else float(bn_zone.get("centerY") if bn_zone.get("centerY") is not None else base_y)
                for dx in (-2.0, 0.0, 2.5):
                    for dy in (2.5, 4.5, 6.5):
                        pt = (anchor_x + direction * dx, anchor_y + dy)
                        spots.append(pt)
                        forensic_spot_tags[(int(round(pt[0])), int(round(pt[1])))] = ("escape_blockade", "【堵点越障】上方绕行跳板")
            # True 2D multi-elevation bridge/platform probing: low main tier + mid stepped climb + upper sky-bridge!
            for _, gx_mid in gap_xs[:6]:
                for dy in (0.0, 2.5, 4.8, -0.8, 6.5):
                    spots.append((gx_mid, base_y + dy))
            # Multi-tier lateral sweep across main corridor (both flat & high routes!)
            x_cur = min_x + 3.5
            while x_cur <= max_x - 3.5:
                spots.append((x_cur, base_y + 3.0))
                spots.append((x_cur, base_y + 5.5))
                spots.append((x_cur, base_y))
                spots.append((x_cur, base_y + 7.2))
                x_cur += 4.0
            if ori_mode == "NONE":
                rots_to_try = (0,)
            elif ori_mode in ("FLIPX", "FLIPY"):
                rots_to_try = (0, 180)
            else:
                rots_to_try = (0, 90) if not is_dir else (0, 90, 180, 270)
        elif cat == "bomb":
            # Highest priority: probe DIRECTLY onto blockingPieces + bottleneck culprits + corridor traps at exact center & +-1u offsets!
            def _add_bomb_target_spots(tx, ty, tag_label=None):
                for pt in ((tx, ty), (tx, ty + 1.0), (tx - 1.0, ty), (tx + 1.0, ty), (tx, ty - 1.0)):
                    spots.append(pt)
                    if tag_label:
                        forensic_spot_tags.setdefault((int(round(pt[0])), int(round(pt[1]))), ("demolish_blockade", tag_label))

            if has_blockade and block_pieces:
                for bp in block_pieces[:6]:
                    bpx, bpy = float(bp["x"]), float(bp["y"])
                    _add_bomb_target_spots(bpx, bpy, "【堵点爆破】直击 %s@(%.1f,%.1f)" % (bp["name"], bpx, bpy))
            for cp in (bn_zone.get("culpritPieces") or [])[:6]:
                if isinstance(cp, dict) and cp.get("x") is not None and cp.get("y") is not None:
                    cpx, cpy = float(cp["x"]), float(cp["y"])
                    _add_bomb_target_spots(cpx, cpy, "【死区爆破】直击 %s@(%.1f,%.1f)" % (cp.get("name", "机关"), cpx, cpy))
            # Prioritize traps/hazards first, then other placed pieces so bombs always have exact on-target options!
            trap_targets = [p_item for p_item in corridor_pieces if gundam_cockpit.classify_piece(p_item.get("name")) == "trap"]
            other_targets = [p_item for p_item in corridor_pieces if gundam_cockpit.classify_piece(p_item.get("name")) != "trap"]
            for p_item in list(reversed(trap_targets))[:12] + list(reversed(other_targets))[:8]:
                px_t, py_t = float(p_item["x"]), float(p_item["y"])
                geom_t = p_item.get("geometry") if isinstance(p_item.get("geometry"), dict) else {}
                occ_t = geom_t.get("occupiedBounds")
                if isinstance(occ_t, (list, tuple)) and len(occ_t) == 4:
                    try:
                        ox_c, oy_c = 0.5 * (float(occ_t[0]) + float(occ_t[2])), 0.5 * (float(occ_t[1]) + float(occ_t[3]))
                        spots.append((ox_c, oy_c))
                    except (TypeError, ValueError):
                        pass
                spots.append((px_t, py_t))
                if gundam_cockpit.classify_piece(p_item.get("name")) == "trap":
                    spots.append((px_t, py_t + 1.0))
                    spots.append((px_t - 1.0, py_t))
                    spots.append((px_t + 1.0, py_t))
            for b in bridges[:6]:
                spots.append((b["x"], b["top"] + 0.5))
            rots_to_try = (0,)
        else:
            # Traps / shooters / flamethrowers / saws: BOTH bridge-top AND high-altitude overhead (y up to base_y+7.5)!
            for b in bridges:
                for rise in (1.0, 2.8, 4.8, 6.8):
                    spots.append((b["x"], b["top"] + rise))
                spots.append((b["left"] + 0.6, b["top"] + 1.4))
                spots.append((b["right"] - 0.6, b["top"] + 3.6))
            for fx, fy in flight_pts[:10]:
                spots.append((fx, fy))
            for lead in (2.5, 5.5, 8.5):
                for dy in (1.2, 3.2, 5.4, 7.2):
                    spots.append((gx - direction * lead, gy + dy))
            x_cur = min_x + 4.0
            while x_cur <= max_x - 3.0:
                spots.append((x_cur, base_y + 3.0))
                spots.append((x_cur, base_y + 5.5))
                spots.append((x_cur, base_y + 7.2))
                spots.append((x_cur, base_y + 1.0))
                x_cur += 4.2
            if ori_mode == "NONE":
                rots_to_try = (0,)
            elif ori_mode in ("FLIPX", "FLIPY"):
                rots_to_try = (0, 180)
            else:
                rots_to_try = (0, 90, 180, 270) if is_dir else (0, 90)

        # Deduplicate & clamp probe points strictly to corridor (allow forensic demolition slightly behind spawn/goal)
        clean_spots = []
        seen_sp = set()
        for px, py in spots:
            sk = (int(round(px)), int(round(py)))
            is_demolish = (forensic_spot_tags.get(sk) or ("", ""))[0] == "demolish_blockade"
            x_pad = 3.5 if is_demolish else 0.0
            if not (min_x - x_pad <= px <= max_x + x_pad and min_y - (1.5 if is_demolish else 0.0) <= py <= max_y + (1.5 if is_demolish else 0.0)):
                continue
            if sk in seen_sp:
                continue
            seen_sp.add(sk)
            clean_spots.append((round(px, 1), round(py, 1)))

        checks_for_item = 0
        for px, py in clean_spots:
            if time.monotonic() >= deadline or by_net.get(nid, 0) >= target_cnt or checks_for_item >= 26:
                break
            for rot in rots_to_try:
                if time.monotonic() >= deadline or by_net.get(nid, 0) >= target_cnt or checks_for_item >= 26:
                    break
                checks_for_item += 1
                q = {"player": player, "piece": pname, "x": px, "y": py, "rot": rot}
                if nid is not None:
                    q["netId"] = nid
                try:
                    chk = game("/placement/check?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote), timeout=3)
                except MatchStopped:
                    raise
                except Exception:
                    break
                if not isinstance(chk, dict) or chk.get("canPlace") is not True:
                    continue
                snap = chk.get("snapped") or [px, py]
                if not isinstance(snap, (list, tuple)) or len(snap) < 2:
                    continue
                sx_pt, sy_pt = float(snap[0]), float(snap[1])
                ftag_pre = forensic_spot_tags.get((int(round(px)), int(round(py)))) or forensic_spot_tags.get((int(round(sx_pt)), int(round(sy_pt))))
                if not in_corridor(sx_pt, sy_pt, mp) and not (ftag_pre and ftag_pre[0] == "demolish_blockade"):
                    continue
                eff_rot = int(chk.get("rot", rot))
                if cat == "bomb":
                    r_key = (nid, pname, int(round(sx_pt)), int(round(sy_pt)), eff_rot)
                else:
                    r_key = (nid, pname, int(round(sx_pt / 2.5)), int(round(sy_pt / 1.5)), eff_rot)
                if r_key in seen_keys:
                    continue
                seen_keys.add(r_key)
                idx_num = by_net.get(nid, 0)
                cid = "%s_%d_p%d" % (nid if nid is not None else "held", eff_rot, idx_num)
                cand_obj = {
                    "id": cid,
                    "piece": pname,
                    "x": round(sx_pt, 3),
                    "y": round(sy_pt, 3),
                    "rot": eff_rot,
                    "checked": True,
                    "netId": nid,
                    "slot": slot,
                    "effects": chk.get("effects") or [],
                }
                if chk.get("orientation"):
                    cand_obj["orientation"] = chk["orientation"]
                if chk.get("qeHint"):
                    cand_obj["qeHint"] = chk["qeHint"]
                if chk.get("blastVerified") is True and isinstance(chk.get("blastTargets"), list):
                    cand_obj["blastVerified"] = True
                    cand_obj["blastTargets"] = list(chk.get("blastTargets") or [])[:6]
                if isinstance(chk.get("blastSize"), (list, tuple)) and len(chk["blastSize"]) == 2:
                    cand_obj["blastSize"] = list(chk["blastSize"])
                ftag_info = forensic_spot_tags.get((int(round(px)), int(round(py)))) or forensic_spot_tags.get((int(round(sx_pt)), int(round(sy_pt))))
                if ftag_info and ftag_info[0] != "demolish_blockade":
                    cand_obj["forensicTag"] = ftag_info[0]
                    cand_obj["where"] = ftag_info[1]
                kept.append(cand_obj)
                by_net[nid] = idx_num + 1
                rots_by_net.setdefault(nid, set()).add(eff_rot)
                probed_added += 1

    # Annotate every bomb candidate strictly from Unity-verified BombKillzone or exact per-bomb AABB overlap (never false promises!)
    blockade_refs = [bp for bp in list(block_pieces) if isinstance(bp, dict) and bp.get("name")]
    if not blockade_refs:
        blockade_refs = [cp for cp in list(bn_zone.get("culpritPieces") or []) if isinstance(cp, dict) and cp.get("name")]
    blockade_target_names = {str(bp["name"]).strip().lower() for bp in blockade_refs}
    supporting_floors = list(forensics.get("supportingFloors") or []) if isinstance(forensics, dict) else []

    def _matches_piece_ref(piece_obj, refs):
        pnm = str(piece_obj.get("name") or "").strip().lower()
        try:
            px, py = float(piece_obj.get("x")), float(piece_obj.get("y"))
        except (TypeError, ValueError):
            px = py = None
        for r in refs:
            rnm = str(r.get("name") or "").strip().lower()
            if not rnm or (rnm != pnm and rnm not in pnm and pnm not in rnm):
                continue
            if px is not None and py is not None and r.get("x") is not None and r.get("y") is not None:
                if abs(px - float(r["x"])) <= 2.2 and abs(py - float(r["y"])) <= 2.2:
                    return True
            else:
                return True
        return False

    def _is_supporting_bridge_piece(piece_obj):
        if _matches_piece_ref(piece_obj, supporting_floors):
            return True
        if _matches_piece_ref(piece_obj, blockade_refs):
            return False
        if gundam_cockpit.classify_piece(piece_obj.get("name")) != "bridge":
            return False
        geom = piece_obj.get("geometry") if isinstance(piece_obj.get("geometry"), dict) else {}
        occ = geom.get("occupiedBounds")
        if isinstance(occ, (list, tuple)) and len(occ) == 4:
            try:
                pw, ph = float(occ[2]) - float(occ[0]), float(occ[3]) - float(occ[1])
                return pw >= 1.9 and ph <= 1.4
            except (TypeError, ValueError):
                pass
        pw = float(piece_obj.get("w") or 2.0)
        ph = float(piece_obj.get("h") or 1.0)
        rot_m = abs(float(piece_obj.get("rot") or 0.0)) % 180.0
        if 45.0 <= rot_m <= 135.0:
            pw, ph = ph, pw
        return pw >= 1.9 and ph <= 1.4

    for cand_obj in kept:
        if gundam_cockpit.classify_piece(cand_obj.get("piece")) != "bomb":
            continue
        try:
            bx_c, by_c = float(cand_obj.get("x")), float(cand_obj.get("y"))
        except (TypeError, ValueError):
            continue
        geom_hits = _bomb_hits_pieces(cand_obj.get("piece"), bx_c, by_c, mp)
        if cand_obj.get("blastVerified") is True and isinstance(cand_obj.get("blastTargets"), list):
            target_names = [str(n) for n in cand_obj["blastTargets"] if str(n).strip()][:6]
            hit_labels = ", ".join(target_names[:3])
        else:
            target_names = [str(h.get("name")) for h in geom_hits if h.get("name")][:6]
            hit_labels = ", ".join("%s@(%.0f,%.0f)" % (h.get("name"), float(h.get("x", 0)), float(h.get("y", 0))) for h in geom_hits[:3])
        cand_obj["blastTargets"] = target_names
        cand_obj.pop("destroysBridgeOnly", None)
        if target_names:
            if geom_hits:
                hits_blockade = has_blockade and any(_matches_piece_ref(h, blockade_refs) for h in geom_hits)
                hits_floor = any(_is_supporting_bridge_piece(h) for h in geom_hits)
            else:
                hits_blockade = has_blockade and any(tn.strip().lower() in blockade_target_names for tn in target_names)
                hits_floor = any(
                    gundam_cockpit.classify_piece(tn) == "bridge" and tn.strip().lower() not in blockade_target_names
                    for tn in target_names
                )
            if hits_blockade:
                cand_obj["forensicTag"] = "demolish_blockade"
                if hits_floor:
                    cand_obj["where"] = "【堵点爆破·注意波及桥面】%s" % hit_labels
                else:
                    cand_obj["where"] = "【堵点爆破·保桥】直击 %s" % hit_labels
            elif hits_floor and (has_blockade or bool(supporting_floors)):
                # IRON RULE (Issue 3): Bombing ONLY the supporting floor bridge without destroying the true blocker is strictly warned!
                if cand_obj.get("forensicTag") == "demolish_blockade":
                    cand_obj.pop("forensicTag", None)
                cand_obj["destroysBridgeOnly"] = True
                cand_obj["where"] = "⚠仅炸毁支撑桥面(未拆堵点): %s" % hit_labels
            else:
                if cand_obj.get("forensicTag") == "demolish_blockade":
                    cand_obj.pop("forensicTag", None)
                cand_obj["where"] = "【爆破命中】%s" % hit_labels
        else:
            if cand_obj.get("forensicTag") == "demolish_blockade":
                cand_obj.pop("forensicTag", None)
            cand_obj["where"] = "空爆(未命中任何已放道具)"

    extra_notes = []
    if dropped:
        extra_notes.append("已过滤 %d 个主走廊外（起点背后/桥底深渊）废候选" % dropped)
    if probed_added:
        extra_notes.append("已实时补采 %d 个主走廊/桥顶/飞行弧线多摆向合法候选" % probed_added)
    return kept, extra_notes


def placement_advice(player):
    """Fetch engine placement hints with singleflight caching BEFORE calling Unity so
    concurrent 4-seat PLACE threads never queue 4x 5s probes and hit HTTP timeout (raw=0).
    Even if /placement/hints times out or returns sparse/empty candidates while the box has
    items, actively run _corridor_probe_candidates so models never get forced-skip empty arrays.
    """
    mp = {}
    box = {}
    cache_key = None
    try:
        mp = current_map({})
        box = game("/box", timeout=4)
        if isinstance(mp, dict) and corridor_bounds(mp) is not None and isinstance(box, dict) and box.get("open"):
            box_sig = tuple((it.get("netId"), it.get("name")) for it in (box.get("box") or []))
            held = held_piece(box, player)
            fr_round = int((gundam_cockpit.COCKPIT.last_forensics() or {}).get("round") or 0)
            cache_key = (STATE.get("round"), fr_round, len(mp.get("pieces") or []), box_sig, held or "")
            now_mono = time.monotonic()
            with _ADVICE_CACHE_LOCK:
                if _ADVICE_CACHE["key"] == cache_key and (now_mono - _ADVICE_CACHE["at"]) < 8.0 and _ADVICE_CACHE["result"] is not None:
                    return copy.deepcopy(_ADVICE_CACHE["result"])
    except MatchStopped:
        raise
    except Exception:
        cache_key = None

    with _ADVICE_INFLIGHT_LOCK:
        # Re-check cache after acquiring singleflight lock so waiting seats reuse result in 0ms!
        if cache_key is not None:
            now_mono = time.monotonic()
            with _ADVICE_CACHE_LOCK:
                if _ADVICE_CACHE["key"] == cache_key and (now_mono - _ADVICE_CACHE["at"]) < 8.0 and _ADVICE_CACHE["result"] is not None:
                    return copy.deepcopy(_ADVICE_CACHE["result"])

        advice = {"ok": False, "candidates": [], "notes": []}
        try:
            res = game("/placement/hints?player=%d" % player, timeout=16)
            if isinstance(res, dict) and res.get("ok") is True:
                advice = res
            else:
                advice["notes"] = ["落点辅助暂不可用，已尝试主走廊实时补采"]
        except MatchStopped:
            raise
        except (OSError, ValueError):
            advice["notes"] = ["落点辅助请求超时，已尝试主走廊实时补采"]

        # Refresh box/mp if initial read missed them, then ALWAYS run corridor filter + active probing when box has items
        try:
            if not isinstance(mp, dict) or corridor_bounds(mp) is None:
                mp = current_map({})
            if not isinstance(box, dict) or "open" not in box:
                box = game("/box", timeout=4)
            if isinstance(mp, dict) and corridor_bounds(mp) is not None and isinstance(box, dict) and box.get("open"):
                filtered, extra_notes = _corridor_probe_candidates(player, advice.get("candidates") or [], box, mp)
                enriched = dict(advice, ok=bool(advice.get("ok") or filtered), candidates=filtered, notes=list(advice.get("notes") or []) + extra_notes)
                if cache_key is not None and (filtered or not (box.get("box") or [])):
                    with _ADVICE_CACHE_LOCK:
                        _ADVICE_CACHE.update(key=cache_key, at=time.monotonic(), result=copy.deepcopy(enriched))
                return enriched
        except MatchStopped:
            raise
        except Exception:
            pass
        if not advice.get("candidates"):
            return {"candidates": [], "notes": list(advice.get("notes") or ["落点辅助暂不可用，仍可按地图和原版规则自行提供坐标"])}
        return advice


def dismiss_native_scoreboard():
    # Cleanup must also work after STOP, when normal match requests are gated.
    try:
        req = urllib.request.Request(GAME + "/scoreboard/hide", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception:
        pass


def show_round_result(rnd):
    with LOCK:
        overlay = copy.deepcopy(STATE["overlay"])
        players = copy.deepcopy(STATE["contestants"])
    ranks = {r["player"]: r["rank"] for r in overlay.get("ranking", [])}
    payload = {
        "id": overlay["id"], "round": rnd, "winScore": MATCH_WIN,
        "players": [{"player": p["player"], "name": p["name"], "score": p["score"],
                     "roundScore": p.get("roundScore", 0), "rank": ranks.get(p["player"], 0)} for p in players],
    }
    native = False
    try:
        status = game("/scoreboard/show", method="POST", body=payload, timeout=8)
        native = bool(status.get("ok"))
        if not native:
            log_event("原版积分榜未就绪，使用战报展示：" + str(status.get("error") or "未知原因"))
    except MatchStopped:
        dismiss_native_scoreboard()
        raise
    except Exception as ex:
        log_event("原版积分榜未能打开，使用战报展示：" + public_text(str(ex)))
    with LOCK:
        STATE["overlay"]["presentation"] = "native" if native else "fallback"
    push_hud()
    if not native:
        time.sleep(3)
        return
    try:
        deadline = time.monotonic() + 25
        while True:
            gate()
            status = game("/scoreboard", timeout=5)
            if status.get("error"):
                log_event("积分榜展示中止：" + public_text(status["error"]))
                break
            if not status.get("active"):
                break
            if time.monotonic() > deadline:
                log_event("积分榜展示超时，收起后继续比赛")
                break
            time.sleep(.2)
    finally:
        dismiss_native_scoreboard()


def advance_round():
    try:
        return game("/round/next", method="POST", body={}, timeout=15)
    except OSError as error:
        # A lost response does not mean EndPhase was not delivered. Never
        # replay a scored round merely because its transition acknowledgement was lost.
        for _ in range(20):
            gate()
            try:
                state = game("/state", timeout=3)
                if state.get("phase") == "PLACE":
                    log_event("换轮响应断开，但游戏已进入放置阶段，继续下一轮")
                    return {"ok": True, "ackRecovered": True, "phase": "PLACE"}
            except OSError:
                pass
            time.sleep(.2)
        raise RoundAdvanceUncertain("本轮已记分，但无法确认换轮结果；已停止，避免重复计分") from error


def script_place(contestant, box):
    player = contestant["player"]
    items = box.get("box") or []
    choice = None
    for it in items:
        if "Block" in it.get("name", "") and "Crumble" not in it.get("name", ""):
            choice = it
            break
    if player != 1 or choice is None:
        set_player(player, status="PLACING", thought=contestant.get("persona") or "这一箱不放，跳过。")
        game("/skip?player=%d" % player, timeout=10)
        log_event("%s 跳过这一箱" % name_of(player))
        return
    set_player(player, status="PLACING", thought="垫一块 %s 在 (-16,-4)。" % choice["name"])
    last = None
    for n in range(3):
        x = -16 - n * 2
        last = game(placement_path(player, {"piece": choice["name"], "x": x, "y": -4, "rot": 0}, box), timeout=20)
        if last.get("ok"):
            remember_place(player, choice["name"], x, -4, 0)
            log_event("%s 放下 %s @ %s" % (name_of(player), choice["name"], last.get("pos")))
            return
        set_player(player, thought="放置被拒：%s" % last.get("error", ""))
    game("/skip?player=%d" % player, timeout=10)
    log_event("%s 放置失败，改为跳过 (%s)" % (name_of(player), (last or {}).get("error", "")))


def placement_feedback(decision, result):
    error = result.get("error") or "cannot place"
    confirmation = "placement not confirmed by server" in error.lower()
    return {
        "piece": result.get("heldPiece") or decision.get("piece"),
        "requested": result.get("requested") or [decision.get("x"), decision.get("y")],
        "snapped": result.get("snapped"),
        "rotation": result.get("rotation", decision.get("rot", 0)),
        "reasonCode": result.get("reasonCode") or ("confirmation_missing" if confirmation else "placement_rejected"),
        "effectReadback": result.get("effectReadback"),
        "reason": result.get("reason") or ("请求已发送，但未收到放置确认；这不等于位置非法。请先核对游戏阶段、手持物与最新地图；炸弹可能已生效并消失" if confirmation else "游戏拒绝了放置；旧接口未提供更具体的原因，请查看原始错误并调整位置或旋转"),
        "rawError": error,
        "heldPiece": result.get("heldPiece") or (decision.get("piece") if "still in hand" in (result.get("error") or "").lower() else None),
    }


def grid_rel(x, y, ref):
    """Human-readable grid offset from a reference point, e.g. 右12上3."""
    if not ref:
        return ""
    dx, dy = x - float(ref.get("x", 0)), y - float(ref.get("y", 0))
    parts = []
    if abs(dx) >= 0.75:
        parts.append(("右" if dx > 0 else "左") + "%.0f" % abs(dx))
    if abs(dy) >= 0.75:
        parts.append(("上" if dy > 0 else "下") + "%.0f" % abs(dy))
    return "".join(parts) if parts else "旁边"


def presentation_call(path, **values):
    """Optional, additive presentation endpoints; older mods keep the original flow."""
    try:
        return game(path + ("?" + urllib.parse.urlencode(values) if values else ""), timeout=12)
    except MatchStopped:
        raise
    except (OSError, ValueError, RuntimeError):
        return {"ok": False}


def place_or_skip(contestant, box, mp, failures=None, prepared=None, prepare_only=False, presentation_active=False):
    player = contestant["player"]
    if player in KICKED or player in FORFEIT:
        game("/skip?player=%d" % player, timeout=10)
        log_event("%s %s，跳过" % (contestant["name"], "已踢出" if player in KICKED else "本轮弃权"))
        return
    if not is_real(contestant) and prepared is None and prepare_only:
        choice = next((item for item in box.get("box", []) if "Block" in item.get("name", "") and "Crumble" not in item.get("name", "")), None)
        if player == 1 and choice:
            prepared = {"action": "place", "piece": choice["name"], "netId": choice.get("netId"), "x": -16, "y": -4, "rot": 0}
        else:
            game("/skip?player=%d" % player, timeout=10)
            return
    if not is_real(contestant) and prepared is None:
        script_place(contestant, box)
        return
    failures = list(failures or [])
    visual_checked = False
    mp = current_map(mp)
    view = level_view(force=True)
    revise = 0
    while revise < 3:
        box = game("/box", timeout=5)
        items = box.get("box") or []
        held = held_piece(box, player)
        names = [held] if held else [it.get("name") for it in items]
        advice = placement_advice(player)
        candidates = [item for item in advice.get("candidates", []) if item.get("piece") in names]
        placement_guidance.decorate(candidates, mp)
        spawn = (mp or {}).get("spawn") or {}
        goal = (mp or {}).get("goal") or {}
        for item in candidates:
            try:
                cx, cy = float(item.get("x")), float(item.get("y"))
                item["where"] = "出生点" + grid_rel(cx, cy, spawn) + "；旗子" + grid_rel(cx, cy, goal)
            except (TypeError, ValueError):
                pass
        payload = {
            "persona": contestant.get("persona", ""),
            "rules": {"boxItems": 1, "attemptsPerRound": MATCH_ATTEMPTS},
            "map": slim_map(mp),
            "mapReadback": map_readback(mp),
            "spatialContext": placement_guidance.context(mp),
            "box": knowledge.offered(items),
            "heldPiece": held,
            "heldPieceGuide": knowledge.describe({"name": held}) if held else None,
            "takenThisRound": [{"piece": item.get("piece"), "by": name_of(item.get("player"))} for item in ROUND_PLACED],
            "placementHints": candidates,
            "placementHintsNotes": advice.get("notes") or [],
            "placementHintsNotice": advice.get("notice") or "候选仅为放置辅助，路线与战术由你决定",
            "obstacleGuide": knowledge.obstacles((mp or {}).get("pieces") or []),
            "screenshotinfo": view.get("info") or {},
            "memory": (MEMORY.get(player) or {}).get("notes") or [],
            "party": party_context(player),
            "output": {"plan": "给观众的一句简短打算，位置、方向与实际选择一致", "intent": "bridge / boost / trap / setup", "target": "spawn_front / main_route / goal_approach / spawn_back", "action": "place 或 skip", "candidateId": "可选：当前 placementHints.id；选择它时可省略 piece/x/y/rot",
                       "piece": "自行选位置时填 heldPiece 或所选 box.name", "x": "世界坐标数字", "y": "世界坐标数字", "rot": "0/90/180/270"},
        }
        if failures:
            payload["lastError"] = failures[-1]["rawError"]
            payload["placementFeedback"] = failures[-6:]
        if prepared is not None:
            reply = {"ok": True, "obj": prepared}
            prepared = None
        else:
            if not is_real(contestant):
                candidate = candidates[0] if candidates else None
                reply = {"ok": True, "obj": dict(candidate, action="place") if candidate else {"action": "skip"}}
            else:
                set_player(player, status="READING", thought="看地图和箱子。")
                reply = ask_model(
                    contestant, PLACE_SYSTEM,
                    json.dumps(payload, ensure_ascii=False),
                    view.get("png"),
                    lambda obj, names=names, held=held, candidates=candidates: actions.placement(obj, names, held, candidates),
                )
        if not reply.get("ok"):
            action = request_decision(contestant, reply.get("error") or reply.get("kind"))
            if action == "retry":
                capture_rules()
                continue
            game("/skip?player=%d" % player, timeout=10)
            log_event("%s 本轮不放置（%s）" % (contestant["name"], action))
            return
        decision = reply["obj"]
        if decision.get("action") == "skip":
            set_player(player, status="PLACING", thought="模型选择跳过。")
            game("/skip?player=%d" % player, timeout=10)
            log_event("%s 跳过这一箱" % contestant["name"])
            return
        piece = decision.get("piece")
        x, y, rot = decision.get("x"), decision.get("y"), int(decision.get("rot", 0))
        set_player(player, status="PLACING", thought=public_text(str(decision.get("plan") or "要放 %s @ (%s,%s)。" % (piece, x, y)))[:120])
        path = placement_path(player, decision, box)
        preview = None
        last = None
        try:
            preview = game(path.replace("/place?", "/placement/check?", 1), timeout=6)
        except MatchStopped:
            raise
        except (OSError, ValueError):
            pass
        intent_issues = placement_guidance.review(decision, preview or {}, mp)
        if intent_issues:
            last = {"ok": False, "reasonCode": "effect_intent_mismatch", "reason": "；".join(intent_issues), "error": "；".join(intent_issues),
                    "snapped": (preview or {}).get("snapped"), "stage": "intent", "heldPiece": held,
                    "effectReadback": {"location": placement_guidance.location((preview or {}).get("snapped", [x,y])[0], (preview or {}).get("snapped", [x,y])[1], mp), "effects": (preview or {}).get("effects", [])}}
        elif preview and preview.get("checked") is True and preview.get("canPlace") is False:
            last = preview.get("feedback") or {"ok": False, "reason": "当前落点未通过原版规则预检，请选另一个候选或调整位置", "reasonCode": "preview_rejected", "snapped": preview.get("snapped")}
            last["heldPiece"] = held
            last["stage"] = "preview"
        elif prepare_only:
            label = knowledge.describe({"name": piece})["label"]
            last = game(path.replace("/place?", "/box/select?", 1) + "&" + urllib.parse.urlencode({"caption": contestant["name"] + "选择 · " + label}), timeout=15)
            if last.get("ok"):
                label = knowledge.describe({"name": piece})["label"]
                set_player(player, status="IDLE", selectedPiece=label, actionCaption="已选 · " + label, thought="已选好，等待大家一起布置。")
                log_event("%s 选中了%s，等待放置" % (contestant["name"], label))
                return decision
        else:
            label = knowledge.describe({"name": piece})["label"]
            if presentation_active:
                set_player(player, status="PLACING", actionCaption="放置 · " + label)
                push_hud()
                snapped = (preview or {}).get("snapped") or [x, y]
                shown = presentation_call("/presentation/place", player=player, x=snapped[0], y=snapped[1], rot=rot,
                                          hold=300 if not visual_checked else 8, caption=contestant["name"] + " · " + label)
                if not visual_checked and shown.get("ok") and is_real(contestant) and (CFG.get("match") or {}).get("visualReviewEnabled", True):
                    visual_checked = True
                    revised = review_placement(contestant, decision, preview or {}, candidates, held, mp, revise)
                    if revised is not None:
                        if revised.get("_visualReplan"):
                            last = {"ok": False, "stage": "visual", "reasonCode": "visual_intent_mismatch", "reason": revised["reason"], "error": revised["reason"],
                                    "snapped": snapped, "heldPiece": held,
                                    "effectReadback": {"location": placement_guidance.location(snapped[0], snapped[1], mp), "effects": (preview or {}).get("effects", [])}}
                        else:
                            prepared = revised
                            continue  # The model's replacement must pass the normal engine precheck again.
            if last is None:
                try:
                    last = game(path, timeout=20)
                finally:
                    if presentation_active:
                        presentation_call("/presentation/confirm", player=player, success=0)
        if last.get("ok"):
            placement_audit = placement_guidance.audit(decision, preview, last)
            if LOG_DIR:
                with open(os.path.join(LOG_DIR, "placement-audit.jsonl"), "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(public_data({"round": STATE.get("round"), "player": player, **placement_audit}), ensure_ascii=False)+"\n")
            if placement_audit["positionMatches"] is False or placement_audit["angleMatches"] is False:
                raise PlacementDrift("实际落点或角度与预检不一致，已停止并保存放置核对记录")
            pos = last.get("pos") or [x, y]
            remember_place(player, piece, pos[0] if isinstance(pos, list) else x, pos[1] if isinstance(pos, list) else y, rot)
            MEMORY.setdefault(player, {"placed": [], "notes": [], "ranks": []})["placed"].append(piece)
            log_event("%s 放下 %s @ %s" % (contestant["name"], piece, last.get("pos")))
            facing = placement_guidance.caption(last)
            set_player(player, actionCaption="已放 · " + knowledge.describe({"name": piece})["label"] + (" " + facing if facing else ""))
            if presentation_active:
                presentation_call("/presentation/confirm", player=player, success=1, x=pos[0], y=pos[1], caption=contestant["name"] + "放的 · " + knowledge.describe({"name": piece})["label"])
            return
        failure = placement_feedback(decision, last)
        if last.get("stage") in ("preview", "intent", "visual"):
            failure.update(stage=last["stage"], heldPiece=held)
        failures.append(failure)
        label = "看图发现落点与计划不符" if failure.get("stage") == "visual" else "落点预检未通过" if failure.get("stage") == "preview" else "放置确认未到" if failure["reasonCode"] == "confirmation_missing" else "放置被拒"
        log_event("%s %s：%s（请求 %s，吸附 %s）" % (contestant["name"], label, failure["reason"], failure["requested"], failure["snapped"]))
        if LOG_DIR:
            with open(os.path.join(LOG_DIR, "placement-feedback.jsonl"), "a", encoding="utf-8") as handle:
                handle.write(json.dumps(public_data({"player": player, "round": STATE.get("round"), **failure}), ensure_ascii=False) + "\n")
        if failure["reasonCode"] == "confirmation_missing":
            state = game("/state", timeout=5)
            me = next((p for p in state.get("players", []) if p.get("num") == player), {})
            if state.get("phase") == "PLAY" or me.get("placed"):
                log_event("%s：游戏已完成本轮放置，按游戏状态继续，避免重复提交" % contestant["name"])
                return
        set_player(player, thought="放置失败：" + failure["reason"])
        if revise >= 2:
            break
        revise += 1
        view = level_view(force=True)
        mp = current_map(mp)
    action = request_decision(contestant, "放置仍被拒绝：" + (failures[-1]["reason"] if failures else "模型未能提供有效放置"))
    if action == "retry":
        capture_rules()
        return place_or_skip(contestant, box, mp, failures=failures[-6:], prepare_only=prepare_only, presentation_active=presentation_active)
    game("/skip?player=%d" % player, timeout=10)
    log_event("%s 放弃放置（%s）" % (contestant["name"], action))


def clear_placement_preview():
    # Visual cleanup must run even after STOP; no gameplay state is changed.
    try:
        req = urllib.request.Request(GAME + "/presentation/confirm?success=0", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=4):
            pass
    except OSError:
        pass


def review_placement(contestant, decision, preview, candidates, held, mp, revise):
    player = contestant["player"]
    key = [STATE.get("round"), player, revise]
    data = {"verdict": "uncertain", "reason": "视觉核对暂未完成，保留原预检方案", "replacement": None, "intentMatches": None, "replan": False}
    if TAPE and TAPE.playing:
        entries = TAPE.data.get("events", [])
        if TAPE.cursor >= len(entries) or entries[TAPE.cursor].get("kind") != "visual-review":
            return None  # Archives made before visual checks remain compatible.
        data = TAPE.event("visual-review", key)
        return data.get("replacement") or ({"_visualReplan": True, "reason": data["reason"]} if data.get("replan") else None)
    set_player(player, status="READING", actionCaption="核对落点", thought="看一眼预览，确认位置和方向。")
    push_hud()
    image = None
    acquired = False
    wait_started = RECORDER.stamp() if RECORDER else 0
    try:
        image = evidence_view(decision, preview, actor=contestant["name"])
        if image:
            at = preview.get("snapped") or [decision["x"], decision["y"]]
            payload = {"originalDecision": decision, "actualPreview": preview, "spatialContext": placement_guidance.context(mp),
                       "previewLocation": placement_guidance.location(at[0], at[1], mp),
                       "heldPiece": held, "placementHints": candidates, "placedThisRound": copy.deepcopy(ROUND_PLACED),
                       "notice": "只核对本次粉色标记的位置。其他人的道具不是自己的预览；没有把握可选 uncertain。"}
            while not acquired:
                gate()
                acquired = mind.GATE.acquire(timeout=.2)
            reply = brain.converse(banter.quick_spec(contestant), visual_context.REVIEW_SYSTEM, json.dumps(payload, ensure_ascii=False),
                                   image_png=image, timeout=30, max_tokens=1024, checkpoint=gate)
            gate()
            add_usage(contestant, reply)
            parsed = brain.parse_json_object(reply.get("text")) or {}
            verdict = parsed.get("verdict")
            if verdict in ("confirm", "adjust", "uncertain"):
                data.update(verdict=verdict, reason=public_text(str(parsed.get("reason") or ""))[:160])
                if type(parsed.get("intentMatches")) is bool:
                    data["intentMatches"] = parsed["intentMatches"]
            if verdict == "adjust" and isinstance(parsed.get("replacement"), dict):
                replacement = parsed["replacement"]
                action = dict(decision)
                for field in ("candidateId", "netId"):
                    action.pop(field, None)
                if "candidateId" in replacement:
                    for field in ("x", "y", "rot"):
                        action.pop(field, None)
                action.update({k: v for k, v in replacement.items() if k in ("candidateId", "x", "y", "rot", "plan")})
                checked = actions.placement(action, [decision["piece"]], decision["piece"], candidates)
                if checked and checked.value.get("piece") == decision["piece"]:
                    chosen = checked.value
                    for field in ("candidateId", "netId"):
                        chosen.pop(field, None)
                    chosen["plan"] = public_text(str(replacement.get("plan") or data["reason"] or decision.get("plan") or "调整落点。"))[:90]
                    if any(chosen.get(k, 0) != decision.get(k, 0) for k in ("x", "y", "rot")):
                        data["replacement"] = chosen
                    else:
                        data["verdict"] = "confirm"
                else:
                    data.update(verdict="uncertain", reason="视觉回复的调整不符合当前手持物或候选规则，保留原预检方案")
    except MatchStopped:
        raise
    except Exception:
        pass  # Optional visual interpretation never invents a valid placement.
    finally:
        if acquired:
            mind.GATE.release()
        if RECORDER:
            RECORDER.waited(wait_started)
        clear_placement_preview()
    data["replan"] = data["intentMatches"] is False and data["replacement"] is None
    save_visual_evidence("placement-vision", image, {"round": STATE.get("round"), "player": player, "decision": decision, **data})
    if TAPE:
        TAPE.event("visual-review", key, data)
    changed = data.get("replacement")
    log_event("%s 看图核对：%s%s" % (contestant["name"], "计划与预览不符，请重新选择" if data["replan"] else "调整落点，重新预检" if changed else "位置符合打算" if data["verdict"] == "confirm" else "保留原预检方案", " · " + data["reason"] if data["reason"] else ""))
    if changed:
        set_player(player, plan=changed["plan"], actionCaption="调整落点", thought=changed["plan"])
    else:
        set_player(player, status="PLACING", actionCaption="准备放置", thought=data["reason"] or "按原计划放置。")
    return changed or ({"_visualReplan": True, "reason": data["reason"]} if data["replan"] else None)


def wait_placed(player, seconds=2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        st = game("/state", timeout=5)
        if st.get("phase") == "PLAY":
            return True
        me = next((p for p in st.get("players") or [] if p.get("num") == player), None)
        if me and me.get("placed"):
            return True
        time.sleep(0.2)
    return False


def wait_idle(seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        arena = game("/arena", timeout=5)
        if not arena.get("busy"):
            return arena
        time.sleep(0.25)
    return game("/arena", timeout=5)


def name_of(player):
    for c in active_contestants():
        if c["player"] == player:
            return c["name"]
    for c in CFG["contestants"]:
        if c.get("player") == player:
            return c["name"]
    return "P%d" % player


def everyone_done(state):
    players = state.get("players") or []
    if not players:
        return False
    return all(p.get("placed") for p in players)


def note_trail(contestant, res):
    samples = res.get("samples") or []
    if len(samples) > 80:
        samples = samples[:80]
    trail = {
        "player": contestant["player"],
        "round": STATE["round"],
        "attempt": res.get("attempt"),
        "color": contestant.get("color") or "#ffffff",
        "samples": samples,
        "dead": res.get("result") == "dead",
    }
    with LOCK:
        for old in STATE["trails"]:
            old["alpha"] = 0.35
        trail["alpha"] = 1
        STATE["trails"].append(trail)
        if len(STATE["trails"]) > 8:
            del STATE["trails"][:-8]
    if LOG_DIR:
        with open(os.path.join(LOG_DIR, "trails.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(public_data(trail), ensure_ascii=False) + "\n")


def validate_jev_route(obj, goal):
    checked = actions.Validation(obj)
    if not isinstance(obj, dict) or not obj.get("waypoints"):
        return checked.reject("waypoints_required", "waypoints", "路线须提供 1～12 个身体途经点，不能返回按键脚本或空路线")
    try:
        checked.value = {**obj, **jev_controller.route_plan(obj, [goal.get("x"), goal.get("y")])}
    except jev_controller.ControlError as error:
        return checked.reject("route_invalid", "waypoints", str(error))
    return checked


def run_jev_attempt(contestant, number, mp, plan, timeout):
    """One existing scored attempt; the surrounding round still owns retries."""
    p = contestant["player"]
    key = [STATE.get("round"), p, number]
    if TAPE and TAPE.playing:
        saved = TAPE.event("controller_inputs", key)
        if saved.get("error") or not saved.get("body", {}).get("steps"):
            raise replay.Diverged("这场 Jev 尝试曾中断，无法用完整动作重建；请播放保存的录像")
        return game("/attempt", method="POST", body=saved["body"], timeout=45), saved["body"], [], None
    settings = jev_controller.Settings.from_config(CFG)
    if MATCH_ALLOW_UNCERTAIN:
        from dataclasses import replace
        settings = replace(settings, min_confidence=0)
    client = jev_controller.LocalGame(GAME)
    before = client("/control").get("session")
    def live_client(path, body=None):
        if path != "/control/start": return client(path, body)
        # Serialize session registration with the pause button. Otherwise a
        # pause could miss a session created just after its status request.
        while True:
            gate()
            with CONTROL_PAUSE_LOCK:
                if not PAUSE.is_set(): return client(path, body)
    rows = []
    def record(row):
        rows.append(row)
        if LOG_DIR:
            with open(os.path.join(LOG_DIR, "controller.jsonl"), "a", encoding="utf-8") as stream:
                stream.write(json.dumps(public_data({"round": key[0], "player": p, "attempt": number, **row}), ensure_ascii=False)+"\n")
        if row.get("kind") == "decision":
            choice = row["choice"]
            with LOCK:
                usage = STATE.setdefault("controllerUsage", {"calls": 0, "prompt": 0, "completion": 0, "ms": 0})
                usage["calls"] += 1
                usage["prompt"] += choice.get("usage", {}).get("input_tokens", 0)
                usage["completion"] += choice.get("usage", {}).get("output_tokens", 0)
                usage["ms"] += choice.get("latencyMs", 0)
            name = choice.get("action", "")
            direction = "向右" if name.startswith("right_") else "向左" if name.startswith("left_") else ""
            label = {"approach": "小步调整", "sprint": "冲刺", "brake": "收住速度", "takeoff": "起跳", "runup_jump": "助跑后跳", "hold_rising": "保持上升", "wall_press": "尝试蹬墙"}.get(name.split("_", 1)[-1], "短暂停步")
            set_player(p, actionCaption="Jev："+direction+label)
    inner = jev_controller.JevSelector(settings)
    class RecordedSelector:
        def choose_options(self, state, criteria, instructions, checkpoint):
            recorder = RECORDER
            start = recorder.stamp() if recorder else 0
            try: return inner.choose_options(state, criteria, instructions, checkpoint)
            finally:
                if recorder: recorder.waited(start, kind="control")
    error = None
    try:
        result = jev_skills.run_attempt(live_client, RecordedSelector(), settings, p, mp, plan, timeout=timeout,
                                       checkpoint=gate, record=record, refresh_map=lambda: client("/map"))
    except jev_controller.ControlError as problem:
        error = {"kind": problem.kind, "message": str(problem)}
        deadline = time.monotonic()+8
        result = None
        while time.monotonic() < deadline:
            gate()
            status = client("/control")
            if status.get("session") == before or status.get("player") != p: break
            if status.get("finished"):
                result = status.get("result")
                break
            time.sleep(.05)
        if not result or not result.get("ok"):
            if TAPE: TAPE.event("controller_inputs", key, {"body": None, "error": error})
            return None, None, rows, error
    body = {"player": p, "timeout": timeout, "speed": 1, "steps": copy.deepcopy((result.get("control") or {}).get("steps") or [])}
    if TAPE: TAPE.event("controller_inputs", key, {"body": body, "error": error})
    return result, body, rows, error


def run_round(rnd, scores):
    FORFEIT.clear()
    for contestant in CFG["contestants"]:
        set_player(contestant["player"], roundScore=0, attempts=0, selectedPiece="", actionCaption="", status="KICKED" if contestant["player"] in KICKED else "IDLE")
    with LOCK:
        STATE["round"] = rnd
        STATE["headline"] = "放置"
        STATE["statusText"] = "比赛中 · 第 %d 轮" % rnd
    log_event("第 %d 轮开始" % rnd)
    ROUND_VIEW["png"] = None
    ROUND_VIEW["info"] = None
    with LOCK:
        STATE["cue"] = None
    started = time.time()
    ready = None
    for _ in range(40):
        st = game("/state", timeout=5)
        if st.get("phase") == "PLAY":
            ready = st
            break
        box = game("/box", timeout=5)
        players = st.get("players") or []
        if st.get("phase") == "PLACE" and box.get("open") and players and "placed" in players[0]:
            ready = st
            break
        time.sleep(0.2)
    if ready is None:
        log_event("箱子还没打开，再等一轮开始条件")
        for _ in range(40):
            st = game("/state", timeout=5)
            box = game("/box", timeout=5)
            if st.get("phase") == "PLAY" or (st.get("phase") == "PLACE" and box.get("open")):
                ready = st
                break
            time.sleep(0.25)
    if ready is None:
        raise RuntimeError("box did not open")
    if TAPE and TAPE.playing:
        boxes = game("/replay/info", timeout=5)
        if not boxes.get("ok"):
            raise replay.Diverged(boxes.get("error", "回放道具箱不一致"))
    mp = {}
    try:
        mp = game("/map", timeout=8)
    except Exception:
        mp = {}
    level_view()
    staged = presentation_call("/presentation/stage", stage="selection").get("ok") is True
    with LOCK:
        STATE.update(subphase="selection" if staged else "", stakes="")
    answered = set()
    box_sig = None
    for _ in range(8):
        if round_over_budget(started):
            log_event("本轮超时，剩余选手弃权")
            break
        st = game("/state", timeout=5)
        if st.get("phase") == "PLAY":
            break
        if st.get("phase") != "PLACE":
            time.sleep(0.3)
            continue
        box = game("/box", timeout=5)
        if not box.get("open"):
            time.sleep(0.2)
            continue
        sig = (box.get("boxesLeft"), tuple((it.get("slot"), it.get("name")) for it in (box.get("box") or [])))
        if sig != box_sig:
            box_sig = sig
            answered = set()
            if staged:
                presentation_call("/presentation/stage", stage="selection")
                with LOCK:
                    STATE["subphase"] = "selection"
        pending_placements = []
        for c in CFG["contestants"]:
            if c["player"] in answered:
                continue
            st = game("/state", timeout=5)
            me = next((p for p in st.get("players", []) if p.get("num") == c["player"]), None)
            if me and me.get("placed"):
                answered.add(c["player"])
                continue
            decision = place_or_skip(c, game("/box", timeout=5), mp, prepare_only=staged)
            answered.add(c["player"])
            if staged and decision:
                pending_placements.append((c, decision))
            elif not staged:
                wait_placed(c["player"])
            if c["player"] not in KICKED and c["player"] not in FORFEIT:
                set_player(c["player"], status="IDLE")
        if staged and pending_placements:
            with LOCK:
                STATE.update(subphase="placement", headline="布置机关")
            presentation_call("/presentation/stage", stage="placement")
            log_event("大家选好了，依次布置机关")
            push_hud()
            for c, decision in pending_placements:
                place_or_skip(c, game("/box", timeout=5), current_map(mp), prepared=decision, presentation_active=True)
                wait_placed(c["player"])
                if c["player"] not in KICKED and c["player"] not in FORFEIT:
                    set_player(c["player"], status="IDLE")
            another_box = game("/box", timeout=5).get("open")
            with LOCK:
                STATE["subphase"] = "selection" if another_box else "ready"
            if another_box:
                presentation_call("/presentation/stage", stage="selection")
        time.sleep(0.3)
        st = game("/state", timeout=5)
        if st.get("phase") == "PLAY" or everyone_done(st):
            break

    deadline = time.time() + 40
    arena = {}
    while time.time() < deadline:
        arena = game("/arena", timeout=5)
        if arena.get("armed"):
            break
        time.sleep(0.5)
    if not arena.get("armed"):
        raise RuntimeError("arena did not arm")

    spawns = {s["player"]: s["x"] for s in arena.get("spawns", [])}
    spawn_points = {s["player"]: [s["x"], s["y"]] for s in arena.get("spawns", [])}
    # The placement map predates this round's additions and must not be reused.
    mp = current_map(mp)
    level_view(force=True)
    results = []
    with LOCK:
        STATE["phase"] = "PLAY"
        STATE["headline"] = "跑图 · Jev 操作实验" if MATCH_MOTOR == "jev_skills" else "跑图"
        STATE["subphase"] = ""
    for c in CFG["contestants"]:
        p = c["player"]
        if p in KICKED or p in FORFEIT:
            results.append({"player": p, "goal": False, "attempts": 0, "time": 99, "cause": "kicked" if p in KICKED else "forfeit"})
            continue
        if round_over_budget(started):
            log_event("%s 本轮超时弃权" % c["name"])
            set_player(p, status="ERROR", thought="本轮超时弃权")
            results.append({"player": p, "goal": False, "attempts": 0, "time": 99, "cause": "round timeout"})
            continue
        try:
            game("/focus?player=%d" % p, timeout=8)
        except Exception:
            pass
        game("/arena/turn?player=%d" % p, timeout=20)
        wait_idle()
        outcome = {"player": p, "goal": False, "attempts": 0, "time": 99, "cause": ""}
        history = list((MEMORY.get(p) or {}).get("notes") or [])
        last_feedback = None
        last_steps = []
        last_control_rows = []
        previous_route = None
        with LOCK:
            STATE["stakes"] = presentation.stakes(p, scores, CFG["contestants"], MATCH_WIN, rnd, MATCH_ROUNDS, goal_already=any(r.get("goal") for r in results))
        set_player(p, actionCaption="")
        for n in range(1, MATCH_ATTEMPTS + 1):
            if round_over_budget(started):
                log_event("%s 本轮超时，停止尝试" % c["name"])
                set_player(p, status="ERROR", thought="本轮超时弃权")
                outcome["cause"] = "round timeout"
                break
            set_player(p, status="READING" if is_real(c) else "RUNNING", attempts=n, thought="正在规划第 %d 次挑战。" % n)
            with LOCK:
                STATE["badge"] = "%s · 尝试 %d/%d" % (c["name"], n, MATCH_ATTEMPTS)
            body = script_for(spawns.get(p, -24))
            if is_real(c):
                route_mode = MATCH_MOTOR == "jev_skills"
                if route_mode: mp = current_map(mp)
                view = level_view(force=route_mode)
                samples = []
                if last_feedback:
                    for row in (last_feedback.get("samples") or [])[-80::2]:
                        samples.append(row)
                payload = {
                    "attempt": n,
                    "attemptsLeft": MATCH_ATTEMPTS - n,
                    "spawn": spawn_points.get(p),
                    "map": slim_map(mp),
                    "mapReadback": map_readback(mp, spawn_points.get(p)),
                    "obstacleGuide": knowledge.obstacles((mp or {}).get("pieces") or []),
                    "goal": (mp or {}).get("goal"),
                    "body": (mp or {}).get("body"),
                    "last": None if not last_feedback else {
                        "result": last_feedback.get("result"),
                        "cause": last_feedback.get("cause"),
                        "end": last_feedback.get("end"),
                        "landings": last_feedback.get("landings"),
                        "samples": samples,
                        "steps": last_steps,
                        "readback": attempt_readback(last_feedback, last_steps, spawn_points.get(p)),
                    },
                    "retryReview": presentation.retry_review(last_feedback, (mp or {}).get("goal")),
                    "placedBy": [{"by": name_of(item["player"]), "piece": knowledge.describe({"name": item["piece"]})["label"], "x": item["x"], "y": item["y"]} for item in ROUND_PLACED[-12:]],
                    "history": history[-8:],
                    "party": party_context(p),
                    "pieces": [{k: item.get(k) for k in ("name", "x", "y", "w", "h", "rot")} for item in (mp or {}).get("pieces") or []],
                    "screenshotinfo": view.get("info") or {},
                    "output": {"plan": "给观众的一句简短打算，12～28 字，与这次路线或调整一致", "action": "run", "steps": [{"t": 0, "right": 1, "sprint": 1}]},
                }
                image = view.get("png")
                if route_mode:
                    payload.pop("last", None)
                    payload.pop("pieces", None)
                    payload.update(map=mp, output={"plan": "给观众的一句简短打算", "waypoints": [["世界坐标x", "世界坐标y"]]},
                                   lastAttempt=jev_controller.attempt_feedback(last_feedback, last_control_rows, previous_route) if last_feedback else None)
                system = jev_controller.PLAN_SYSTEM + banter.ACTION_NOTE if route_mode else RUN_SYSTEM
                validator = (lambda obj: validate_jev_route(obj, mp.get("goal") or {})) if route_mode else actions.run
                reply = ask_model(c, system, json.dumps(payload, ensure_ascii=False), image, validator)
                if reply.get("ok"):
                    if route_mode: previous_route = reply["obj"]
                    else: body["steps"] = reply["obj"]["steps"]
                    set_player(p, thought=public_text(str(reply["obj"].get("plan") or "路线已提交，准备开跳。"))[:120])
                else:
                    action = request_decision(c, reply.get("error") or reply.get("kind"))
                    if action == "kick":
                        outcome["cause"] = "kicked"
                        break
                    if action != "retry":
                        outcome["cause"] = "forfeit"
                        set_player(p, status="ERROR", thought="本轮弃权")
                        break
                    capture_rules()
                    continue
            body["player"] = p
            set_player(p, status="RUNNING")
            push_hud()
            if MATCH_MOTOR == "jev_skills" and is_real(c):
                res, actual_body, last_control_rows, control_error = run_jev_attempt(c, n, mp, previous_route, body["timeout"])
                if control_error:
                    action = request_decision(c, "Jev 操作中断："+control_error["message"])
                    if action != "retry":
                        outcome["cause"] = "kicked" if action == "kick" else "forfeit"
                        if res: outcome["attempts"] = res.get("attempt", n)
                        break
                    capture_rules()
                if res is None: continue
                body = actual_body
            else:
                res = game("/attempt", method="POST", body=body, timeout=45)
            if TAPE:
                facts = replay.attempt_facts(res)
                expected = TAPE.event("attempt", [rnd, p, n], facts)
                if TAPE.playing:
                    replay.verify_attempt(expected, facts)
            improvement = presentation.progress_caption(c["name"], last_feedback, res, (mp or {}).get("goal"))
            note_trail(c, res)
            outcome["attempts"] = res.get("attempt", n)
            outcome["time"] = res.get("time", 99)
            outcome["cause"] = res.get("cause") or res.get("result")
            line = "#%s %s %s" % (res.get("attempt"), res.get("result"), res.get("cause") or "")
            history.append(line)
            remember_memory(p, line)
            last_feedback = res
            last_steps = copy.deepcopy(body["steps"])
            with LOCK:
                STATE["cue"] = {
                    "id": "%s-%s-%s-%s" % (STATE.get("matchId"), rnd, p, n),
                    "title": "到旗！" if res.get("result") == "goal" else "这次受阻" if res.get("result") == "stuck" else "挑战超时" if res.get("result") == "timeout" else "这次翻车了",
                    "detail": "%s · %s" % (c["name"], "路线走通了" if res.get("result") == "goal" else res.get("cause") or res.get("result") or "未通过"),
                }
            log_event("%s 尝试 %s → %s %s" % (c["name"], res.get("attempt"), res.get("result"), res.get("cause") or ""))
            if improvement:
                log_event(improvement)
            schedule_banter(c, "成功到旗" if res.get("result") == "goal" else "尝试失败", result=res)
            if res.get("result") == "goal":
                outcome["goal"] = True
                end = res.get("end") or []
                if len(end) >= 2:
                    presentation_call("/presentation/goal", player=p, x=end[0], y=end[1])
                set_player(p, status="SUCCESS", thought="到旗子了。")
                break
            set_player(p, status="DEAD" if res.get("result") == "dead" else "THINKING",
                       thought="上次 %s %s" % (res.get("result"), res.get("cause") or ""))
        results.append(outcome)
        if p not in KICKED:
            set_player(p, status="SUCCESS" if outcome.get("goal") else ("ERROR" if outcome.get("cause") in ("forfeit", "kicked", "round timeout") else "DEAD"))

    finishers = [r for r in results if r["goal"]]
    finishers.sort(key=lambda r: (r["attempts"], r["time"], r["player"]))
    awards = [3, 2, 1]
    for i, r in enumerate(finishers):
        pts = awards[i] if i < len(awards) else 0
        scores[r["player"]] = scores.get(r["player"], 0) + pts
        set_player(r["player"], roundScore=pts)
        if pts:
            try:
                game("/score?player=%d&points=%d" % (r["player"], pts), timeout=8)
            except Exception as ex:
                log_event("记分失败 " + str(ex))
        log_event("%s 本轮 +%d（第 %d 个到旗）" % (name_of(r["player"]), pts, i + 1))
    for c in CFG["contestants"]:
        if c["player"] in KICKED:
            set_player(c["player"], score=scores.get(c["player"], 0), status="KICKED", thought="已踢出，分数冻结", attempts=0)
        else:
            set_player(c["player"], score=scores.get(c["player"], 0))
    lines = []
    ranked = sorted(CFG["contestants"], key=lambda c: (-scores.get(c["player"], 0), c["player"]))
    for c in ranked:
        lines.append("%s  %d" % (c["name"], scores.get(c["player"], 0)))
    with LOCK:
        STATE["overlay"] = {"id": "round-%d" % rnd, "title": "第 %d 轮结算" % rnd, "lines": ["先比尝试次数，再比用时"] + lines}
        STATE["overlay"].update({"id": "%s-round-%d" % (STATE.get("matchId", ""), rnd), "commentary": STATE["ticker"], "ranking": [{"player": r["player"], "name": name_of(r["player"]), "rank": i + 1, "attempts": r["attempts"], "score": scores.get(r["player"], 0)} for i, r in enumerate(finishers)]})
        STATE["headline"] = "结算"
    if ranked:
        schedule_banter(ranked[0], "本轮结算", result={"result": "结算", "scores": dict(scores)})
    show_round_result(rnd)
    with LOCK:
        STATE["overlay"] = None
    snapped = advance_round()
    log_event("回合结算 " + json.dumps(snapped, ensure_ascii=False))
    ROUND_PLACED.clear()
    FORFEIT.clear()
    return results


def capture_rules():
    global MATCH_ROUNDS, MATCH_ATTEMPTS, MATCH_WIN, ATTEMPTS
    if not REPLAY_SOURCE:
        reload_config()
    MATCH_ROUNDS = max(1, int(CFG["match"].get("rounds", 12)))
    MATCH_ATTEMPTS = max(1, min(10, int(CFG["match"].get("attemptsPerRound", 3))))
    MATCH_WIN = max(1, int(CFG["match"].get("winScore", 40)))
    ATTEMPTS = MATCH_ATTEMPTS


def run_match(log_dir):
    global LOG_DIR, TAPE, RECORDER
    LOG_DIR = log_dir
    KICKED.clear()
    FORFEIT.clear()
    MEMORY.clear()
    USAGE.clear()
    live_social.SOCIAL.reset()
    mcp_server.BRIDGE.reset_pending()
    gundam_cockpit.COCKPIT.reset_match()
    with LOCK:
        CHAT_MEMORY.clear()
        STATE["roundForensics"] = {}
        STATE["recentRoundsForensics"] = []
    capture_rules()
    init_contestants()
    os.makedirs(log_dir, exist_ok=True)
    tape_config = copy.deepcopy(CFG)
    tape_config["controller"] = {"motor": MATCH_MOTOR, "allowUncertain": MATCH_ALLOW_UNCERTAIN}
    TAPE = replay.Tape(os.path.join(log_dir, "replay.json"), tape_config, public_data, REPLAY_SOURCE)
    TAPE.save()
    path = os.path.join(log_dir, "match.jsonl")
    roster = active_contestants()
    sim_mode = play_mode() == "simultaneous" or any(coplay.is_human(c) for c in roster)
    scores = {c["player"]: 0 for c in roster}
    try:
        log_event("等待游戏接口")
        wait_health()
        ensure_visible_game_window(allow_relaunch=True)
        load_piece_knowledge()
        recording_ready = game("/replay/config", method="POST", body={"mode": "play", "boxes": REPLAY_SOURCE["boxes"]} if REPLAY_SOURCE else {"mode": "record"}, timeout=10)
        if not recording_ready.get("ok"):
            raise RuntimeError("无法准备回放记录：" + recording_ready.get("error", "请更新游戏模组"))
        log_event("启动本地对局")
        game(reset_url(), timeout=20)
        push_rules()
        deadline = time.time() + 60
        while time.time() < deadline:
            st = game("/state", timeout=5)
            if in_match_scene(st):
                break
            time.sleep(1)
        else:
            raise RuntimeError("did not reach the level")
        apply_identity()
        if RECORD_VIDEO:
            def recording_status(note):
                with LOCK:
                    STATE["recordingStatus"] = note
            RECORDER = recording.Recorder(log_dir, game_api=GAME, on_status=recording_status)
            with LOCK:
                STATE["recordingStatus"] = "正在录制 · 1080p · 60 帧"
        capture_map()
        st = game("/state", timeout=5)
        if st.get("phase") == "PLAY":
            log_event("开局时已经在跑图，先回到放置")
            game("/round/next", method="POST", body={}, timeout=15)
            deadline = time.time() + 30
            while time.time() < deadline:
                st = game("/state", timeout=5)
                if st.get("phase") == "PLACE":
                    break
                time.sleep(0.5)
        all_results = []
        prev_sim_feedback = {}
        rnd = 1
        crashes = 0
        while rnd <= MATCH_ROUNDS:
            try:
                with LOCK:
                    STATE["phase"] = "PLACE"
                match_ended = False
                if sim_mode:
                    result, match_ended = coplay.run_simultaneous_round(sys.modules[__name__], rnd, scores, roster, prev_sim_feedback)
                else:
                    result = run_round(rnd, scores)
                round_rec = {"round": rnd, "results": result, "scores": dict(scores)}
                seg_map = {
                    str(r.get("player")): r["segmentStats"]
                    for r in (result or [])
                    if isinstance(r, dict) and isinstance(r.get("segmentStats"), dict)
                }
                if seg_map:
                    round_rec["segmentStats"] = seg_map
                all_results.append(round_rec)
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(all_results[-1], ensure_ascii=False) + "\n")
                if match_ended:
                    log_event("游戏已决出胜负，结束比赛")
                    break
                if not sim_mode:
                    deadline = time.time() + 30
                    while time.time() < deadline:
                        st = game("/state", timeout=5)
                        if st.get("phase") == "PLACE":
                            break
                        time.sleep(0.5)
                rnd += 1
                crashes = 0
                if scores and max(scores.values()) >= MATCH_WIN:
                    log_event("有人达到 %d 分，结束比赛" % MATCH_WIN)
                    break
            except (MatchStopped, RoundAdvanceUncertain, PlacementDrift, replay.Diverged):
                raise
            except Exception as ex:
                crashes += 1
                log_event("本轮中断: " + str(ex))
                if crashes > 1:
                    raise
                if not health_ok():
                    recover(str(ex))
        with LOCK:
            chat_usage = copy.deepcopy(STATE.get("chatUsage") or {})
        summary = {
            "scores": scores,
            "rounds": all_results,
            "cost": {
                "players": USAGE,
                "prompt": sum(v["prompt"] for v in USAGE.values()) + chat_usage.get("prompt", 0),
                "completion": sum(v["completion"] for v in USAGE.values()) + chat_usage.get("completion", 0),
                "ms": sum(v["ms"] for v in USAGE.values()) + chat_usage.get("ms", 0),
                "chat": chat_usage,
                "controller": copy.deepcopy(STATE.get("controllerUsage") or {}),
            },
            "decisions": list(STATE.get("decisions") or []),
        }
        with open(os.path.join(log_dir, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        if not sim_mode:
            boxes = game("/replay/info", timeout=10)
            if not boxes.get("ok"):
                raise replay.Diverged(boxes.get("error", "道具箱记录不一致"))
            TAPE.finish(summary, boxes["boxes"])
        else:
            try:
                boxes = game("/replay/info", timeout=5)
                if boxes.get("ok"):
                    TAPE.finish(summary, boxes.get("boxes") or [])
            except Exception:
                pass
        log_event("比赛结束 " + json.dumps(scores))
        coplay._sync_roster_names(sys.modules[__name__], roster)
        max_sc = max((scores.get(c["player"], 0) for c in roster), default=0)
        leaders = [c for c in roster if scores.get(c["player"], 0) == max_sc]
        champion_name = leaders[0]["name"] if (max_sc > 0 and len(leaders) == 1) else ""
        with LOCK:
            STATE["headline"] = "结束"
            STATE["phase"] = "DONE"
            STATE["badge"] = ""
            STATE["champion"] = champion_name
            STATE["championCaption"] = presentation.result_caption(scores, roster)
            STATE["statusText"] = "已结束 · " + STATE["championCaption"]
    except MatchStopped:
        log_event("比赛已停止")
        with LOCK:
            STATE["headline"] = "已停止"
            STATE["statusText"] = "已停止"
            STATE["phase"] = "DONE"
    except Exception as ex:
        log_event("比赛中断: " + str(ex))
        if TAPE and TAPE.playing:
            TAPE.audit.append({"error": public_text(str(ex)), "checked": TAPE.cursor})
            TAPE.save()
        with LOCK:
            STATE["headline"] = "中断"
            STATE["lastError"] = str(ex)
            STATE["statusText"] = "中断：" + str(ex)[:40]
        raise


def replay_available():
    return any(recording.video_available(p) and (p / "replay.json").is_file() for p in Path(ROOT, "logs").glob("match_*"))


def gpu_codec_info():
    codec_info = hw_codec.detect(recording.ffmpeg_path())
    return {"gpu": codec_info["gpu"], "decoder": codec_info["decoder"], "encoder": codec_info["encoder"]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code, body, content_type, headers=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            return

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/replays":
            self._send(200, json.dumps({"replays": replay.listing(os.path.join(ROOT, "logs"))}, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path in ("/", "/index.html"):
            with open(DASH, "r", encoding="utf-8") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
            return
        if path in ("/watch", "/mini"):
            with open(WATCH, "r", encoding="utf-8") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
            return
        if path == "/api/stream.mjpg":
            LIVE_STREAM.subscribe()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Pragma", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                last_seq = -1
                while True:
                    seq, jpeg = LIVE_STREAM.next_frame(last_seq, timeout=2.5)
                    if jpeg and seq != last_seq:
                        last_seq = seq
                        hdr = (
                            "--frame\r\n"
                            "Content-Type: image/jpeg\r\n"
                            "Content-Length: %d\r\n\r\n" % len(jpeg)
                        ).encode("ascii")
                        self.wfile.write(hdr)
                        self.wfile.write(jpeg)
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, OSError):
                return
            finally:
                LIVE_STREAM.unsubscribe()
            return
        if path == "/api/state":
            with LOCK:
                STATE["running"] = RUNNING
                STATE["canStart"] = not RUNNING
                STATE["paused"] = PAUSE.is_set()
                STATE["matchName"] = (CFG.get("match") or {}).get("name") or "斗蛐蛐冠军赛"
                STATE["playMode"] = play_mode()
                STATE["hasHuman"] = any(coplay.is_human(c) for c in active_contestants())
                STATE["mcp"] = MCP_SERVER.info() if MCP_SERVER else {"enabled": False}
                STATE["gpuCodec"] = gpu_codec_info()
                STATE["audioCapture"] = recording.audio_capture_status()
                STATE["tts"] = voice_dubbing.status(CFG)
                STATE["elapsedSeconds"] = max(0, (time.time() if RUNNING else STATE.get("endedAt", time.time())) - STATE.get("startedAt", time.time()))
                STATE["replayAvailable"] = replay_available()
                STATE["cockpits"] = gundam_cockpit.COCKPIT.snapshot()
                payload = json.dumps(public_data(STATE), ensure_ascii=False)
            self._send(200, payload, "application/json; charset=utf-8")
            return
        if path == "/api/cockpit":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            p_raw = (qs.get("player") or [""])[0]
            p_val = int(p_raw) if p_raw.isdigit() and 1 <= int(p_raw) <= 4 else None
            brief = gundam_cockpit.COCKPIT.build_tactical_brief(sys.modules[__name__], player=p_val)
            self._send(200, json.dumps(brief, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/mcp":
            info = MCP_SERVER.info() if MCP_SERVER else {"enabled": False}
            self._send(200, json.dumps(info, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/emotes":
            data = {"emotes": live_social.EMOTE_CATALOG, "items": live_social.SOCIAL.recent_items(limit=25)}
            self._send(200, json.dumps(data, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/config":
            self._send(200, json.dumps(masked_config(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/decision":
            with LOCK:
                payload = json.dumps(STATE.get("decision"), ensure_ascii=False)
            self._send(200, payload, "application/json; charset=utf-8")
            return
        if path == "/api/screenshot":
            try:
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                want_fmt = (qs.get("format") or [""])[0].lower()
                want_long = (qs.get("long") or [""])[0]
                if want_fmt in ("jpg", "jpeg") or want_long:
                    q_params = ["view=game"]
                    if want_long.isdigit():
                        q_params.append("long=" + want_long)
                    if want_fmt in ("jpg", "jpeg"):
                        q_params.append("format=jpg&quality=80")
                    with urllib.request.urlopen(GAME + "/screenshot?" + "&".join(q_params), timeout=8) as response:
                        body_bytes = response.read()
                        ctype = response.headers.get("Content-Type", "image/jpeg" if want_fmt in ("jpg", "jpeg") else "image/png")
                        self._send(200, body_bytes, ctype, {
                            "X-Arena-Frame": response.headers.get("X-Arena-Frame", "{}"),
                            "X-Arena-Held": response.headers.get("X-Arena-Held", "false"),
                        })
                    return
                with SHOT_LOCK:
                    if time.monotonic() - SHOT_CACHE["at"] >= 0.4:
                        with urllib.request.urlopen(GAME + "/screenshot?view=game&long=1280", timeout=8) as response:
                            SHOT_CACHE.update(png=response.read(), frame=response.headers.get("X-Arena-Frame", "{}"), held=response.headers.get("X-Arena-Held", "false"), at=time.monotonic())
                    png, frame, held = SHOT_CACHE["png"], SHOT_CACHE["frame"], SHOT_CACHE["held"]
                self._send(200, png, "image/png", {"X-Arena-Frame": frame, "X-Arena-Held": held})
            except Exception:
                self._send(502, b"", "image/png")
            return
        if path == "/api/export":
            self._send(200, export_materials(), "application/zip", {"Content-Disposition": 'attachment; filename="arena-materials.zip"'})
            return
        self._send(404, "{\"ok\":false}", "application/json")

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            incoming = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send(400, "{\"ok\":false}", "application/json")
            return
        if path == "/api/config":
            try:
                applied = merge_config(incoming)
            except ValueError as ex:
                self._send(400, json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False), "application/json; charset=utf-8")
                return
            self._send(200, json.dumps({"ok": True, "applied": applied}, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/match/start":
            self._send(200, json.dumps(start_match(record_video=incoming.get("recordVideo", False), motor=incoming.get("motor", "script"), allow_uncertain=incoming.get("allowUncertain", False)), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path in ("/api/match/replay", "/api/replay/watch"):
            try:
                if RUNNING:
                    raise ValueError("请等本场结束后再回放")
                name = incoming.get("id")
                if not name:
                    available = replay.listing(os.path.join(ROOT, "logs"))
                    if path == "/api/replay/watch":
                        available = [r for r in available if recording.video_available(os.path.join(ROOT, "logs", r["id"]))]
                    if not available: raise ValueError("还没有完整回放，请先录制一场比赛")
                    name = available[0]["id"]
                source = replay.load(os.path.join(ROOT, "logs"), name)
                if path == "/api/replay/watch":
                    video = os.path.join(ROOT, "logs", name, "playback.mp4")
                    if not recording.video_available(os.path.dirname(video)): raise ValueError("这场没有通过录制检查的录像，请选择其他比赛")
                    response = game("/replay/watch", method="POST", body={"path": video}, timeout=10)
                else:
                    response = start_match(source=source, record_video=incoming.get("recordVideo", False))
                self._send(200, json.dumps(response, ensure_ascii=False), "application/json; charset=utf-8")
            except (ValueError, OSError) as ex:
                self._send(400, json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/match/pause":
            self._send(200, json.dumps(pause_match(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/match/stop":
            self._send(200, json.dumps(stop_match(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/match/leave":
            self._send(200, json.dumps(leave_match(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/match/restart":
            self._send(200, json.dumps(restart_match(), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/decision":
            action = incoming.get("action")
            self._send(200, json.dumps(resolve_decision(action), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/reload":
            reload_config()
            self._send(200, "{\"ok\":true}", "application/json")
            return
        if path == "/api/test":
            self._send(200, json.dumps(test_connection(incoming.get("id")), ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/preset":
            try:
                applied = apply_preset_config(incoming.get("preset"))
                self._send(200, json.dumps({"ok": True, "applied": applied, "config": masked_config()}, ensure_ascii=False), "application/json; charset=utf-8")
            except ValueError as ex:
                self._send(400, json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/emote":
            player = int(incoming.get("player") or 1)
            res = live_social.SOCIAL.send_emote(
                sys.modules[__name__], player,
                emoji=incoming.get("emoji", ""),
                text=incoming.get("say", incoming.get("text", "")),
                to=int(incoming.get("to") or 0),
                source=incoming.get("source") or "user",
            )
            self._send(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/cockpit":
            try:
                p = int(incoming.get("player") or 0)
            except (TypeError, ValueError):
                p = 0
            res = gundam_cockpit.COCKPIT.set_program(sys.modules[__name__], p, incoming)
            if res.get("ok") and (incoming.get("emoji") or str(incoming.get("say") or "").strip()):
                live_social.SOCIAL.send_emote(
                    sys.modules[__name__], p,
                    emoji=str(incoming.get("emoji") or ""),
                    text=str(incoming.get("say") or ""),
                    to=int(incoming.get("targetPlayer") or 0),
                    source="cockpit_cli",
                )
            self._send(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False), "application/json; charset=utf-8")
            return
        if path == "/api/video/edit":
            dub_val = incoming.get("dubVoices", "auto")
            res = edit_match_recording(
                incoming.get("id") or incoming.get("matchId"),
                highlights=bool(incoming.get("highlights", False)),
                title=str(incoming.get("title") or ""),
                bgm=incoming.get("bgm") or None,
                dub_voices=dub_val,
            )
            self._send(200 if res.get("ok") else 400, json.dumps(res, ensure_ascii=False), "application/json; charset=utf-8")
            return
        self._send(404, "{\"ok\":false}", "application/json")


def masked_config():
    data = json.loads(json.dumps(CFG))
    for c in data.get("contestants", []):
        c["apiKey"] = mask_key(c.get("apiKey") or "")
    commentator = data.get("commentator") or {}
    if "apiKey" in commentator:
        commentator["apiKey"] = mask_key(commentator.get("apiKey") or "")
    controller = data.get("controller") or {}
    if "apiKey" in controller:
        controller["apiKey"] = mask_key(controller.get("apiKey") or "")
    tts_cfg = data.get("tts") or {}
    if "apiKey" in tts_cfg:
        tts_cfg["apiKey"] = mask_key(tts_cfg.get("apiKey") or "")
    return data


def mask_key(key):
    if not key:
        return ""
    if len(key) <= 4:
        return "••••"
    return "••••" + key[-4:]


def merge_config(incoming):
    if isinstance(incoming.get("match"), dict) and "banterEnabled" in incoming["match"] and type(incoming["match"]["banterEnabled"]) is not bool:
        raise ValueError("额外互聊开关必须为开启或关闭")
    match_changes = incoming.get("match") or {}
    for name in ("roundBudgetEnabled", "thinkTimeoutEnabled", "visualReviewEnabled", "emoteResponsesEnabled", "liveSpeechEnabled", "liveVoiceEnabled", "cliPlacementEnabled"):
        if name in match_changes and type(match_changes[name]) is not bool:
            raise ValueError("开关必须为开启或关闭")
    for name, minimum in (("roundBudgetSec", 60), ("thinkTimeoutSec", 10)):
        if name in match_changes and (type(match_changes[name]) is not int or not minimum <= match_changes[name] <= 7200):
            raise ValueError("时间上限必须为 %d 到 7200 秒的整数" % minimum)
    if "playMode" in match_changes and match_changes["playMode"] not in coplay.VALID_PLAY_MODES:
        raise ValueError("比赛赛制必须为 simultaneous 或 turn_based")
    global CFG
    # Validate before touching in-memory config or writing the file.
    for row in incoming.get("contestants") or []:
        if "provider" in row and row["provider"] not in coplay.VALID_PROVIDERS:
            raise ValueError("未知的选手类型：" + str(row["provider"]))
        for bkey in ("cliEnabled", "cliPlacement"):
            if bkey in row and type(row[bkey]) is not bool:
                raise ValueError("%s 必须为布尔值" % bkey)
        reasoning.validate_changes(row)
    projected_contestants = [dict(c) for c in CFG.get("contestants") or [] if c.get("id")]
    if "contestants" in incoming:
        proj_by_id = {c["id"]: c for c in projected_contestants}
        for row in incoming.get("contestants") or []:
            cid = row.get("id")
            if cid and cid in proj_by_id:
                proj_by_id[cid].update({k: v for k, v in row.items() if k != "apiKey"})
        active_proj = [c for c in projected_contestants if not coplay.is_off(c)]
        if len(projected_contestants) >= 2 and len(active_proj) < 2:
            raise ValueError("至少需要保留 2 位上场选手")
        projected_mode = match_changes.get("playMode", (CFG.get("match") or {}).get("playMode", "turn_based"))
        if any(coplay.is_human(c) for c in active_proj) and projected_mode == "turn_based" and "playMode" in match_changes:
            raise ValueError("轮流回合模式不支持真人玩家，请切换为同场共玩")
    existing = [dict(c) for c in CFG.get("contestants") or [] if c.get("id")]
    by_id = {c["id"]: c for c in existing}
    order = [c["id"] for c in existing]
    for row in incoming.get("contestants") or []:
        cid = row.get("id")
        if not cid:
            continue
        merged = dict(by_id.get(cid, {}))
        merged["id"] = cid
        for field in ("name", "provider", "model", "color", "persona", "character", "baseUrl", "thinking", "reasoning_effort", "cliEnabled", "cliPlacement"):
            if field in row:
                merged[field] = row[field]
        if "apiKey" in row:
            key = row.get("apiKey") or ""
            if not str(key).startswith("•"):
                merged["apiKey"] = key
        if cid not in by_id:
            order.append(cid)
        by_id[cid] = merged
    if "contestants" in incoming:
        CFG["contestants"] = [by_id[i] for i in order]
    match = incoming.get("match")
    if isinstance(match, dict):
        CFG.setdefault("match", {})
        for field in ("rounds", "attemptsPerRound", "winScore", "level", "playMode", "roundBudgetSec", "thinkTimeoutSec", "roundBudgetEnabled", "thinkTimeoutEnabled", "bombStreak", "bombCount", "banterEnabled", "visualReviewEnabled", "emoteResponsesEnabled", "liveSpeechEnabled", "liveVoiceEnabled", "cliPlacementEnabled"):
            if field in match:
                CFG["match"][field] = match[field]
    if any(coplay.is_human(c) for c in active_contestants()):
        CFG.setdefault("match", {})["playMode"] = "simultaneous"
    decision = incoming.get("decision")
    if isinstance(decision, dict):
        CFG.setdefault("decision", {})
        if "timeoutSec" in decision:
            CFG["decision"]["timeoutSec"] = decision["timeoutSec"]
        if decision.get("defaultAction") in ("retry", "skip_round", "kick"):
            CFG["decision"]["defaultAction"] = decision["defaultAction"]
    retry = incoming.get("retry")
    if isinstance(retry, dict) and "max" in retry:
        CFG.setdefault("retry", {})
        CFG["retry"]["max"] = retry["max"]
    commentator = incoming.get("commentator")
    if isinstance(commentator, dict):
        CFG.setdefault("commentator", {})
        for field, value in commentator.items():
            if field == "apiKey" and str(value).startswith("•"):
                continue
            CFG["commentator"][field] = value
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(CFG, f, ensure_ascii=False, indent=2)
        f.write("\n")
    reload_config()
    return "next" if RUNNING else "now"


def apply_preset_config(preset):
    updated = coplay.apply_preset(CFG, preset)
    return merge_config({"match": updated["match"], "contestants": updated["contestants"]})


def edit_match_recording(match_id=None, highlights=False, title="", bgm=None, dub_voices=False):
    logs_root = Path(ROOT, "logs")
    target = None
    if match_id:
        candidate = (logs_root / str(match_id)).resolve()
        if not str(candidate).startswith(str(logs_root.resolve())):
            return {"ok": False, "error": "非法比赛目录路径"}
        if candidate.is_dir():
            target = candidate
    else:
        dirs = sorted(logs_root.glob("match_*"), key=lambda p: p.name, reverse=True)
        target = next((d for d in dirs if (d / "source.mkv").is_file() or (d / "playback.mp4").is_file()), None)
    if target is None:
        return {"ok": False, "error": "没有找到可剪辑的录制比赛目录，请先录制一场比赛"}
    try:
        return video_editor.edit_match_video(target, make_highlights=highlights, bgm_path=bgm, title=title, dub_voices=dub_voices, cfg=CFG)
    except Exception as ex:
        return {"ok": False, "error": public_text(str(ex))}


def reload_config():
    global CFG, ROUNDS, ATTEMPTS, MATCH_WIN, GAME, PORT
    with open(CFG_PATH, "r", encoding="utf-8") as f:
        CFG = json.load(f)
    ROUNDS = int(CFG["match"].get("rounds", ROUNDS))
    ATTEMPTS = int(CFG["match"].get("attemptsPerRound", ATTEMPTS))
    MATCH_WIN = max(1, int(CFG["match"].get("winScore", MATCH_WIN)))
    if not RUNNING:
        init_contestants()


def test_connection(contestant_id):
    spec = None
    for c in CFG["contestants"]:
        if c.get("id") == contestant_id:
            spec = c
            break
    if spec is None:
        return {"ok": False, "error": "unknown contestant"}
    if coplay.is_human(spec):
        return {"ok": True, "provider": "human", "ms": 0}
    if coplay.is_mcp(spec):
        return {"ok": True, "provider": "mcp", "ms": 0}
    if coplay.is_jev(spec):
        return jev_gateway.health(jev_gateway.gateway_url(spec, CFG), timeout=4.0)
    if coplay.is_off(spec):
        return {"ok": True, "provider": "off", "ms": 0}
    if (spec.get("provider") or "fake") in ("fake", "") or not spec.get("apiKey"):
        return {"ok": True, "provider": "fake", "ms": 0}
    started = time.time()
    try:
        text = brain.complete(spec, "只回复 OK", "ping", timeout=45, max_tokens=2048)
    except Exception as ex:
        return {"ok": False, "error": str(ex), "ms": int((time.time() - started) * 1000)}
    ms = int((time.time() - started) * 1000)
    return {"ok": bool(text), "provider": spec.get("provider"), "ms": ms, "error": "" if text else "空回复"}


def resolve_decision(action):
    with LOCK:
        item = STATE.get("decision")
        if not item:
            return {"ok": False, "error": "没有待决定"}
        if action not in item.get("options", []):
            return {"ok": False, "error": "无效动作"}
        item["action"] = action
    DECISION_WAIT.set()
    return {"ok": True, "action": action}


def start_match(source=None, record_video=False, motor="script", allow_uncertain=False):
    global RUNNING, MATCH_THREAD, REPLAY_SOURCE, TAPE, RECORD_VIDEO, MATCH_MOTOR, MATCH_ALLOW_UNCERTAIN
    with RUN_LOCK:
        if RUNNING:
            return {"ok": False, "error": "比赛进行中"}
        if not source and len(active_contestants()) < 2:
            return {"ok": False, "error": "至少需要 2 位上场选手，请检查席位配置"}
        if source:
            controller = source.get("config", {}).get("controller") or {}
            motor = controller.get("motor", "script")
            allow_uncertain = controller.get("allowUncertain", False)
        if motor not in ("script", "jev_skills") or type(allow_uncertain) is not bool:
            return {"ok": False, "error": "操作模式无效：请选择原脚本或 Jev 实验"}
        if motor == "jev_skills" and not source:
            try:
                with open(CFG_PATH, encoding="utf-8") as stream: check_config = json.load(stream)
                settings = jev_controller.Settings.from_config(check_config)
                if not settings.api_key: return {"ok": False, "error": "尚未配置 Jev Key"}
                if not jev_controller.LocalGame(GAME)("/control").get("pauseSupported"):
                    return {"ok": False, "error": "游戏模组尚不支持 Jev 暂停，请更新 DLL 后重启游戏"}
            except (OSError, ValueError, jev_controller.ControlError):
                return {"ok": False, "error": "Jev 实验未能准备就绪，请检查游戏接口和控制配置"}
        RUNNING = True
        MATCH_MOTOR, MATCH_ALLOW_UNCERTAIN = motor, allow_uncertain
        TAPE = None
        REPLAY_SOURCE = source
        RECORD_VIDEO = bool(record_video)
    voice_dubbing.LIVE_PLAYER.reset_match_counter()
    STOP.clear()
    PAUSE.clear()
    RESTART.clear()
    with LOCK:
        STATE["running"] = True
        STATE["canStart"] = False
        STATE["lastError"] = ""
        STATE["statusText"] = "正在开始"
        STATE["controllerMode"] = "参赛模型规划 · Jev 操作（实验）" if MATCH_MOTOR == "jev_skills" else "原脚本"
        STATE["controllerUsage"] = {"calls": 0, "prompt": 0, "completion": 0, "ms": 0}
        STATE["champion"] = ""
        STATE["championCaption"] = ""
        STATE["recordingStatus"] = "准备录制" if RECORD_VIDEO else "未开启录制"
        STATE.update(startedAt=time.time(), matchId=str(time.time_ns()), round=0, overlay=None, trails=[], events=[], chat=[], chatUsage={"prompt": 0, "completion": 0, "calls": 0, "ms": 0}, ticker="", badge="", phase="BOOT")
    threading.Thread(target=_match_main, daemon=True).start()
    return {"ok": True}


def _match_main():
    global RUNNING, MATCH_THREAD, CFG, RECORDER
    MATCH_THREAD = threading.current_thread()
    try:
        if REPLAY_SOURCE:
            reload_config()
            original = copy.deepcopy(CFG)
            public = REPLAY_SOURCE["config"]
            CFG["match"] = copy.deepcopy(public["match"])
            CFG["contestants"] = [dict(next((c for c in original["contestants"] if c["id"] == row["id"]), {}), **row) for row in public["contestants"]]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        run_match(os.path.join(ROOT, "logs", "match_" + stamp))
    finally:
        completed = STATE.get("headline") == "结束"
        stopped_early = (STOP.is_set() or not completed) and not RESTART.is_set()
        if RECORDER:
            if completed:
                push_hud()
                time.sleep(4)
            recorder = RECORDER; RECORDER = None
            recorder.live_dubbed = voice_dubbing.LIVE_PLAYER.played_count > 0
            try:
                with LOCK:
                    STATE["recordingStatus"] = "正在封存原始 60fps 素材…"
                if hasattr(recorder, "stop_capture") and hasattr(recorder, "encode_playback"):
                    meta = recorder.stop_capture(completed)
                    if completed:
                        with LOCK:
                            STATE["recordingStatus"] = "素材已保存，后台 GPU 正在生成 60fps 回放…"
                        def _bg_encode(rec_obj=recorder, rec_meta=meta):
                            try:
                                rec_obj.encode_playback(rec_meta)
                                with LOCK:
                                    STATE["recordingStatus"] = "回放已保存"
                            except Exception as bg_ex:
                                with LOCK:
                                    STATE["recordingStatus"] = "回放生成失败：" + public_text(str(bg_ex))[:150]
                        threading.Thread(target=_bg_encode, name="recording-encode-bg", daemon=True).start()
                    else:
                        with LOCK:
                            STATE["recordingStatus"] = "已保留中断前的原始录像"
                else:
                    recorder.finish(completed)
                    with LOCK:
                        STATE["recordingStatus"] = "回放已保存" if completed else "已保留中断前的原始录像"
            except Exception as ex:
                with LOCK:
                    STATE["recordingStatus"] = "回放生成失败：" + public_text(str(ex))[:150]
        try:
            req = urllib.request.Request(GAME + "/replay/config", data=b'{"mode":"off"}', headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception:
            pass
        if stopped_early:
            # Never leave zombie BotControllers + frozen 999s PartyBox timer in a stopped match:
            # cleanly end the mod session, restore UCH's native placement timer, and return to MainMenu.
            try:
                req = urllib.request.Request(GAME + "/arena/session/end?menu=1", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=8):
                    pass
            except Exception:
                pass
        if REPLAY_SOURCE:
            reload_config()
        MATCH_THREAD = None
        with RUN_LOCK:
            RUNNING = False
        with LOCK:
            STATE["running"] = False
            STATE["canStart"] = True
            STATE["endedAt"] = time.time()
            if stopped_early:
                STATE["statusText"] = "比赛已停止，按 F8 开始新对局"
        if RESTART.is_set():
            RESTART.clear()
            start_match(motor=MATCH_MOTOR, allow_uncertain=MATCH_ALLOW_UNCERTAIN, record_video=RECORD_VIDEO)


def pause_match():
    with CONTROL_PAUSE_LOCK:
        return _pause_match()


def _pause_match():
    if not RUNNING:
        return {"ok": False, "error": "没有正在进行的比赛"}
    if PAUSE.is_set():
        if MATCH_MOTOR == "jev_skills":
            try: pause_jev_control(False)
            except (OSError, jev_controller.ControlError): return {"ok": False, "error": "Jev 操作恢复失败，请重试或停止比赛"}
        PAUSE.clear()
        with LOCK:
            STATE["statusText"] = "比赛中"
        return {"ok": True, "paused": False}
    PAUSE.set()
    if MATCH_MOTOR == "jev_skills":
        try: pause_jev_control(True)
        except (OSError, jev_controller.ControlError):
            PAUSE.clear()
            return {"ok": False, "error": "Jev 操作暂停失败，请重试或停止比赛"}
    return {"ok": True, "paused": True}


def pause_jev_control(paused):
    client = jev_controller.LocalGame(GAME)
    status = client("/control")
    if status.get("session") and not status.get("finished"):
        client("/control/pause?session="+urllib.parse.quote(status["session"])+"&paused="+str(paused).lower(), {})


def stop_match():
    RESTART.clear()
    STOP.set()
    PAUSE.clear()
    return {"ok": True, "status": "stopping" if RUNNING else "idle"}


def restart_match():
    if RUNNING:
        RESTART.set()
        STOP.set()
        PAUSE.clear()
        return {"ok": True, "status": "restarting"}
    return start_match(motor=MATCH_MOTOR, allow_uncertain=MATCH_ALLOW_UNCERTAIN, record_video=RECORD_VIDEO)


def leave_match():
    stop_match()
    # STOP gates all subsequent match-thread game calls. Release an in-flight
    # attempt at the game as well, so leaving need not wait for its time limit.
    try:
        req = urllib.request.Request(GAME + "/arena/leave", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=12) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        if result.get("ok"): return result
    except (OSError, ValueError):
        pass
    # Scene teardown can close the reply after the native leave succeeded.
    # Verify the requested postcondition; never resend the transition blindly.
    deadline = time.monotonic()+5
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(GAME+"/health", timeout=2) as response: health=json.load(response)
            if health.get("scene") == "MainMenu":
                with urllib.request.urlopen(GAME+"/hud/info", timeout=2) as response: hud=json.load(response)
                if hud.get("sessionActive") is False and hud.get("timeScale") == 1 and hud.get("placementTimer") is True:
                    return {"ok": True, "scene": "MainMenu", "verified": True}
        except (OSError, ValueError):
            pass
        time.sleep(.15)
    return {"ok": False, "error": "未能确认已退出 AI 赛场，请在游戏内重试"}


def serve():
    # 单实例保护：已有编排器应答时直接退出，避免两个实例同时驱动游戏。
    # 用 HTTP 探测而不是独占绑定，这样上一实例刚被杀（端口处于 TIME_WAIT）也能立刻重启。
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % PORT, timeout=1.5) as resp:
            if resp.status == 200:
                print("端口 %d 已有编排器在运行，本实例退出。" % PORT, flush=True)
                os._exit(1)
    except Exception:
        pass
    class ReusableDashboardServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                return
            super().handle_error(request, client_address)

    httpd = ReusableDashboardServer(("127.0.0.1", PORT), Handler)
    httpd.serve_forever()


def start_mcp_service():
    global MCP_SERVER
    cfg = CFG.get("mcp") or {}
    if cfg.get("enabled", True) is False:
        return None
    host = cfg.get("host") or "0.0.0.0"
    port = int(cfg.get("port") or 28901)
    token = str(cfg.get("token") or "")
    try:
        srv = mcp_server.MCPServer(sys.modules[__name__], host=host, port=port, token=token)
        info = srv.start()
        MCP_SERVER = srv
        print("mcp server listening on %s (local: %s)" % (info["mcpUrl"], info["localUrl"]), flush=True)
        return info
    except Exception as ex:
        print("mcp server failed to start: %s" % ex, flush=True)
        return None


def main():
    init_contestants()
    threading.Thread(target=serve, daemon=True).start()
    start_mcp_service()
    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=hud_pump, daemon=True).start()
    print("dashboard http://127.0.0.1:%d/  waiting for start" % PORT, flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
