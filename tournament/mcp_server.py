"""LAN-accessible Model Context Protocol (MCP) server & external Agent bridge.

Supports:
  - Streamable HTTP MCP transport (POST/GET/DELETE /mcp)
  - Legacy SSE MCP transport (GET /sse + POST /messages?sessionId=...)
  - LAN discovery & health endpoints (GET /health, GET /info)
  - Optional Bearer token authentication (config.json["mcp"]["token"])
  - 13 gameplay/social/control tools + 4 read-only MCP resources
"""
import base64
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import math
import os
import queue
import socket
import threading
import time
import urllib.parse
import uuid

try:
    from PIL import Image as _PILImage
except Exception:
    _PILImage = None

import actions
import banter
import coplay
import gundam_cockpit
import knowledge
import live_social
import recording
import video_editor
import voice_dubbing

PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "uch-ai-arena-mcp", "version": "1.3.2"}
EMOTE_CODES = [item["code"] for item in live_social.EMOTE_CATALOG]
LIVE_INPUT_KEYS = ["left", "right", "up", "down", "jump", "sprint", "stop"]
MATCH_COMMANDS = ["start", "pause", "stop", "restart", "preset", "edit_video"]
MATCH_PRESETS = ["human_ai", "multi_ai", "turn_based", "multi_mcp", "jev_arena", "gundam_arena"]
RUN_STYLES = ["normal", "aggressive", "careful"]


class ResourceNotFoundError(Exception):
    """Raised when a requested MCP resource URI does not exist."""


class InvalidParamsError(Exception):
    """Raised when JSON-RPC method-level params are malformed."""


def detect_lan_ips():
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips or ["127.0.0.1"]


class AgentBridge:
    """Thread-safe bridge coordinating external MCP Agents with the live match loop."""

    def __init__(self):
        self._lock = threading.Lock()
        self._claims = {}  # player -> {"agentName": str, "claimedAt": float}
        self._session_seats = {}  # session_id -> player
        self._pending = {}  # player -> {"kind": "place"|"run", "context": dict, "event": Event, "decision": None, "deadline": float}

    def reset_pending(self):
        with self._lock:
            for item in self._pending.values():
                item["event"].set()
            self._pending.clear()

    def reset_all(self):
        with self._lock:
            for item in self._pending.values():
                item["event"].set()
            self._pending.clear()
            self._claims.clear()
            self._session_seats.clear()

    def session_player(self, session_id):
        if not session_id:
            return None
        with self._lock:
            return self._session_seats.get(str(session_id))

    def release_session(self, session_id):
        if not session_id:
            return
        with self._lock:
            self._session_seats.pop(str(session_id), None)

    def resolve_box_player(self, arena, session_id=None):
        """Resolve default player for get_box: session-claimed seat -> claimed/first MCP seat -> 1."""
        roster = arena.active_contestants()
        active_nums = {c["player"] for c in roster}
        with self._lock:
            if session_id and str(session_id) in self._session_seats:
                p = self._session_seats[str(session_id)]
                if not active_nums or p in active_nums:
                    return p
            mcp_seats = [c["player"] for c in roster if (c.get("provider") or "").lower() == "mcp"]
            if mcp_seats:
                for p in mcp_seats:
                    if p in self._claims:
                        return p
                return mcp_seats[0]
        return 1

    def claim_seat(self, arena, agent_name, player=None, session_id=None):
        roster = arena.active_contestants()
        mcp_seats = [c for c in roster if (c.get("provider") or "").lower() == "mcp"]
        if not mcp_seats:
            return {"ok": False, "error": "当前阵容没有设置为「外部 MCP Agent (mcp)」的席位；请先在设置中将某个席位改为 mcp"}
        with self._lock:
            target = None
            if player is not None:
                target = next((c for c in mcp_seats if c["player"] == int(player)), None)
                if target is None:
                    return {"ok": False, "error": "席位 %s 不是 MCP 席位；可用 MCP 席位：%s" % (player, [c["player"] for c in mcp_seats])}
            else:
                target = next((c for c in mcp_seats if c["player"] not in self._claims), mcp_seats[0])
            clean_name = arena.public_text(str(agent_name or target["name"]))[:24] or target["name"]
            self._claims[target["player"]] = {"agentName": clean_name, "claimedAt": time.time()}
            if session_id:
                self._session_seats[str(session_id)] = target["player"]
        if hasattr(arena, "sync_seat_name"):
            arena.sync_seat_name(target["player"], clean_name, model_label="MCP · " + clean_name)
        arena.set_player(target["player"], name=clean_name, model="MCP · " + clean_name, thought="外部 MCP Agent（%s）已接入就绪。" % clean_name, actionCaption="MCP · " + clean_name)
        res = {
            "ok": True,
            "player": target["player"],
            "seatName": clean_name,
            "agentName": clean_name,
            "mcpSeats": [
                {
                    "player": c["player"],
                    "name": self._claims.get(c["player"], {}).get("agentName") or c["name"],
                    "claimedBy": self._claims.get(c["player"], {}).get("agentName"),
                }
                for c in mcp_seats
            ],
        }
        if session_id:
            res["sessionId"] = str(session_id)
        return res

    def claimed_name(self, player):
        with self._lock:
            entry = self._claims.get(int(player))
            return entry.get("agentName") if isinstance(entry, dict) else None

    def claims_snapshot(self):
        with self._lock:
            return copy.deepcopy(self._claims)

    def pending_snapshot(self, player=None):
        now = time.time()
        with self._lock:
            if player is not None:
                item = self._pending.get(int(player))
                if not item:
                    return None
                return {
                    "player": int(player),
                    "kind": item["kind"],
                    "remainingSec": round(max(0.0, item["deadline"] - now), 1),
                    "context": copy.deepcopy(item["context"]),
                }
            return {
                str(p): {
                    "player": p,
                    "kind": item["kind"],
                    "remainingSec": round(max(0.0, item["deadline"] - now), 1),
                }
                for p, item in self._pending.items()
            }

    def wait_for_decision(self, arena, player, kind, context, timeout_sec=60.0):
        """Called by orchestrator/coplay when an MCP seat needs a 'place' or 'run' decision."""
        ev = threading.Event()
        deadline = time.time() + max(5.0, float(timeout_sec))
        entry = {"kind": kind, "context": copy.deepcopy(context), "event": ev, "decision": None, "deadline": deadline}
        with self._lock:
            self._pending[int(player)] = entry
        try:
            while time.time() < deadline:
                if arena.STOP.is_set():
                    raise arena.MatchStopped()
                if ev.wait(timeout=0.25):
                    with self._lock:
                        return copy.deepcopy(entry["decision"])
            return None
        finally:
            with self._lock:
                if self._pending.get(int(player)) is entry:
                    del self._pending[int(player)]

    def submit_decision(self, player, kind, decision):
        with self._lock:
            entry = self._pending.get(int(player))
            if not entry or entry["kind"] != kind:
                return False, "当前席位 %s 不在等待 %s 决策" % (player, kind)
            entry["decision"] = copy.deepcopy(decision)
            entry["event"].set()
            return True, "ok"


BRIDGE = AgentBridge()

_EMOJI_PROP = {
    "type": "string",
    "enum": EMOTE_CODES,
    "description": "表情编号（12 选 1）：lol/playingcool/scared/dying/respect/call/happy/noproblem/sad/sorry/thanks/thinking",
}

_STEP_ITEM_SCHEMA = {
    "type": "object",
    "description": "单拍按键状态，t 为触发时刻（秒，严格递增），各按键 0=松开、1=按下",
    "properties": {
        "t": {"type": "number", "minimum": 0, "description": "触发时间（秒，须严格递增）"},
        "left": {"type": "integer", "enum": [0, 1], "description": "左移（0/1）"},
        "right": {"type": "integer", "enum": [0, 1], "description": "右移（0/1）"},
        "up": {"type": "integer", "enum": [0, 1], "description": "上键（0/1）"},
        "down": {"type": "integer", "enum": [0, 1], "description": "下键（0/1）"},
        "jump": {"type": "integer", "enum": [0, 1], "description": "跳跃（0/1）"},
        "sprint": {"type": "integer", "enum": [0, 1], "description": "冲刺（0/1）"},
    },
    "required": ["t"],
    "additionalProperties": False,
}

TOOLS_SPEC = [
    {
        "name": "get_match_state",
        "description": "读取当前《超级鸡马》AI 赛场的实时状态（阶段、轮次、比分、全部选手状态、以及是否有 MCP 席位正在等待放置或跑图决策）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "可选：查看指定席位(1-4)的待办决策详情"},
            },
        },
    },
    {
        "name": "get_map",
        "description": "获取当前关卡的地形块、已放置机关、出生点、终点旗子坐标及机关说明。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_box",
        "description": "获取当前道具箱剩余道具、已手持道具，以及指定席位通过引擎预检的合法候选落点 placementHints。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 4,
                    "description": "可选：选手编号 1-4；省略时优先自动回退到当前 Mcp-Session-Id 已 claim_seat 的席位，其次取首个 MCP 席位，最后默认为 1",
                },
            },
        },
    },
    {
        "name": "get_screenshot",
        "description": "截取当前游戏画面及世界坐标到像素的映射信息。默认等比缩放到 maxWidth=1024 并对 game 视角启用 JPEG(q=82) 压缩（单次通常 80~180 KB），同步更新 screenshotinfo 的 width/height。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string", "enum": ["level", "game"], "default": "level", "description": "截图视角：level（俯视网格全图）或 game（游戏实景）"},
                "maxWidth": {"type": "integer", "minimum": 256, "maximum": 1920, "default": 1024, "description": "最大输出宽度像素（默认 1024，等比缩放）"},
                "format": {"type": "string", "enum": ["auto", "jpeg", "png"], "default": "auto", "description": "图像格式：auto 对 game 默认 JPEG(q=82)，对超过 200KB 的 level 自动转 JPEG；也可强制指定 jpeg 或 png"},
                "quality": {"type": "integer", "minimum": 40, "maximum": 95, "default": 82, "description": "JPEG 质量（40~95，默认 82）"},
            },
        },
    },
    {
        "name": "get_chat_and_emotes",
        "description": "获取场上最近的聊天和表情互动记录，可用于观察其他 AI 或真人发送的表情并自主决定是否回应。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sinceId": {"type": "string", "description": "可选：仅返回此消息 ID 之后的新互动"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 15, "description": "返回条数上限（1~100，默认 15）"},
            },
        },
    },
    {
        "name": "claim_seat",
        "description": "将当前外部 Agent 绑定到一个「外部 MCP Agent (mcp)」席位，并与当前 Mcp-Session-Id 关联，便于在游戏和看板中展示名字及后续自动识别席位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agentName": {"type": "string", "minLength": 1, "maxLength": 24, "description": "Agent 显示名称"},
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "可选：指定席位编号 1-4；不填则自动分配首个空闲 MCP 席位"},
            },
            "required": ["agentName"],
        },
    },
    {
        "name": "place_piece",
        "description": "在放置阶段（PLACE）提交选物与放置坐标。支持直接传 candidateId 或手填 piece/x/y/rot，还可顺带发一句 say 和 emoji 表情。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "选手编号 1-4"},
                "candidateId": {"type": "string", "description": "可选：来自 get_box 的合法候选编号"},
                "piece": {"type": "string", "description": "道具名称"},
                "x": {"type": "number", "description": "世界坐标 X"},
                "y": {"type": "number", "description": "世界坐标 Y"},
                "rot": {"type": "integer", "enum": [0, 90, 180, 270], "default": 0, "description": "旋转角度（0/90/180/270）"},
                "plan": {"type": "string", "description": "给观众的一句简短打算"},
                "say": {"type": "string", "description": "可选：顺便说的一句聊天"},
                "emoji": dict(_EMOJI_PROP),
                "to": {"type": "integer", "minimum": 0, "maximum": 4, "default": 0, "description": "可选：指向某位玩家(1-4)，0 表示面向全场"},
            },
            "required": ["player"],
        },
    },
    {
        "name": "skip_placement",
        "description": "在放置阶段选择跳过本箱不放置。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "选手编号 1-4"},
                "say": {"type": "string", "description": "可选：附带一句简短发言"},
                "emoji": dict(_EMOJI_PROP),
            },
            "required": ["player"],
        },
    },
    {
        "name": "submit_run_plan",
        "description": "在跑图阶段（PLAY）提交本轮路线计划：推荐提供 segments（坐标闭环动作段 run_to/jump_at/wall_jump/wait_safe）和/或 waypoints（[[x,y],...] 路点 + style），也支持 steps 按键时间轴；可同时附带 plan/say/emoji。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "选手编号 1-4"},
                "segments": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string", "enum": ["run_to", "jump_at", "wall_jump", "wait_safe", "crouch"]},
                            "targetX": {"type": "number"},
                            "targetY": {"type": "number"},
                            "takeoffX": {"type": "number"},
                            "dir": {"type": "integer", "enum": [-1, 1]},
                            "sprint": {"type": "boolean"},
                            "crouch": {"type": "boolean"},
                            "holdSec": {"type": "number", "minimum": 0.05, "maximum": 0.50},
                            "jumpPower": {"type": "string", "enum": ["short", "medium", "full"]},
                            "jumpHold": {"type": "number", "minimum": 0.15, "maximum": 1.0},
                            "apexDy": {"type": "number", "minimum": 1.2, "maximum": 5.1},
                            "landX": {"type": "number"},
                            "landY": {"type": "number"},
                            "wallX": {"type": "number"},
                            "exitDir": {"type": "integer", "enum": [-1, 1]},
                            "maxKicks": {"type": "integer", "minimum": 1, "maximum": 8},
                            "holdX": {"type": "number"},
                            "watchX": {"type": "number"},
                            "watchY": {"type": "number"},
                            "windowSec": {"type": "number", "minimum": 0.25, "maximum": 1.50},
                            "waitForPlatform": {"type": "boolean"},
                            "durationSec": {"type": "number", "minimum": 0.1, "maximum": 5.0},
                            "maxWaitSec": {"type": "number", "minimum": 0.2, "maximum": 10.5},
                            "hazardDir": {"type": "string", "enum": ["right", "left", "up", "down", "any"]},
                        },
                        "required": ["op"],
                    },
                    "description": "推荐：1~16 个坐标闭环动作段（run_to/jump_at/wall_jump/wait_safe/crouch，支持 crouch 下蹲、jumpPower/jumpHold 可控大小跳、landX 空中闭环控落点与 watchX/windowSec 旋转相位等待），由 C# 60fps 实时执行",
                },
                "waypoints": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                    "description": "1~12 个世界坐标途经点 [[x,y],...]",
                },
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 30,
                    "items": _STEP_ITEM_SCHEMA,
                    "description": "可选：经典按键时间轴（1~30 步，每步含递增时间 t 与按键 0/1）",
                },
                "style": {"type": "string", "enum": RUN_STYLES, "default": "normal", "description": "跑图风格：normal/aggressive/careful"},
                "plan": {"type": "string", "description": "给观众的一句简短策略说明"},
                "say": {"type": "string", "description": "可选：顺便说的一句聊天"},
                "emoji": dict(_EMOJI_PROP),
                "to": {"type": "integer", "minimum": 0, "maximum": 4, "default": 0, "description": "可选：指向某位玩家(1-4)，0 表示面向全场"},
            },
            "required": ["player"],
        },
    },
    {
        "name": "send_live_input",
        "description": "实时直接向游戏角色发送按键（适合高频实时控制的外部 Agent）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "选手编号 1-4"},
                "key": {"type": "string", "enum": LIVE_INPUT_KEYS, "description": "按键名"},
                "pressed": {"type": "boolean", "default": True, "description": "true=按下，false=松开"},
            },
            "required": ["player", "key"],
        },
    },
    {
        "name": "send_emote",
        "description": "在游戏过程中随时发送表情和/或一句实时战况发言！所有其他 AI 看到后会自主决定是否回应你。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "发消息的选手编号 1-4"},
                "emoji": dict(_EMOJI_PROP),
                "say": {"type": "string", "description": "可选：不超过28字的口语短话"},
                "to": {"type": "integer", "minimum": 0, "maximum": 4, "description": "可选：指向某位玩家的编号(1-4)，0 表示面向全场", "default": 0},
            },
            "required": ["player"],
        },
    },
    {
        "name": "respond_to_emote",
        "description": "针对场上某条表情/发言，显式决定是否回应（respond=true 发送回复，respond=false 选择高冷无视）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "选手编号 1-4"},
                "messageId": {"type": "string", "description": "对方消息 ID（来自 get_chat_and_emotes）"},
                "respond": {"type": "boolean", "description": "是否回应（true=回复，false=无视）"},
                "emoji": dict(_EMOJI_PROP),
                "say": {"type": "string", "description": "可选：回复短话"},
            },
            "required": ["player", "respond"],
        },
    },
    {
        "name": "match_control",
        "description": "控制赛场启停、切换预设（human_ai/multi_ai/turn_based/multi_mcp/jev_arena/gundam_arena）、开启录制或触发实况视频自动剪辑。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "enum": MATCH_COMMANDS, "description": "控制指令"},
                "preset": {"type": "string", "enum": MATCH_PRESETS, "description": "command=preset 时指定预设"},
                "recordVideo": {"type": "boolean", "default": False, "description": "command=start 时是否同步录制视频"},
                "matchId": {"type": "string", "description": "edit_video 时可选指定 logs/ 下的比赛目录名，留空自动选最新一场"},
                "highlights": {"type": "boolean", "default": False, "description": "edit_video 时是否同时导出高光集锦"},
                "dubVoices": {"type": "boolean", "description": "edit_video 时可选强制开启(true)或关闭(false) MiMo-V2.5-TTS 角色配音（大肥鱼/豆包/MiniMax/哈吉米）；省略时自动决策"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "get_tactical_brief",
        "description": "【开高达驾驶舱】读取完整博弈态势情报：实时积分榜、领跑者与赛点威胁、上轮诊断（全员过关0分/团灭/独过/死亡热点坐标）、场上已放机关、最新嘲讽与四台高达当前策略版本。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "可选：指定自己驾驶的席位(1-4)"},
            },
        },
    },
    {
        "name": "program_jev_pilot",
        "description": "【开高达驾驶舱】由外部 CLI 驾驶员编写并热更新某席位 Jev 高达的作战策略脚本（遵循核心铁律：在保证自己能通过的前提下尽可能不让他人通过，既不让全员团灭也不让全员通过），Jev 机体立即以 ~300ms 严格执行并在看板/实况字幕展示你的博弈心法。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "player": {"type": "integer", "minimum": 1, "maximum": 4, "description": "驾驶的席位编号 1-4"},
                "pilotCli": {"type": "string", "minLength": 1, "maxLength": 28, "description": "驾驶员 CLI 名称，如 opencode-claude / mimo-cli / openmausbot"},
                "pilotModel": {"type": "string", "maxLength": 40, "description": "可选：驾驶员背后模型名"},
                "stance": {"type": "string", "enum": list(gundam_cockpit.STANCES), "description": "作战立场：build_tricky_path/sabotage_leader/break_too_easy/rush_solo/trap_chokepoint/demolish_blockade/survival_counter"},
                "targetPlayer": {"type": "integer", "minimum": 0, "maximum": 4, "default": 0, "description": "重点针对的对手编号(1-4)，0 表示面向全场"},
                "placementDoctrine": {"type": "string", "description": "放置阶段战术原则（例如：抢电锯/黑洞封死终点前，绝不帮领跑者垫板）"},
                "preferredPieces": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "优先道具关键词或类别（如 ['trap','Saw','Crossbow','BlackHole','Bomb']）"},
                "avoidPieces": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "避免道具关键词或类别（如 ['bridge','WoodPlank']）"},
                "zoneBias": {"type": "string", "enum": list(gundam_cockpit.ZONE_BIASES), "default": "any", "description": "放置落点区域偏好"},
                "routeDoctrine": {"type": "string", "description": "跑图阶段战术原则"},
                "runStyle": {"type": "string", "enum": list(gundam_cockpit.RUN_STYLES), "default": "normal", "description": "Jev 跑图风格"},
                "routeBias": {"type": "string", "enum": list(gundam_cockpit.ROUTE_BIASES), "default": "direct", "description": "Jev 路线走廊偏好"},
                "keyLandings": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}, "maxItems": 6, "description": "可选：CLI 指定的按顺序必踩关键桥面坐标 [[x,y],...]"},
                "avoidCoords": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}, "maxItems": 6, "description": "可选：CLI 指定的必须避开/高跳越过的陷阱坐标 [[x,y],...]"},
                "placementReason": {"type": "string", "description": "可选：本轮放置空间决策说明"},
                "banterDoctrine": {"type": "string", "description": "心理战/垃圾话策略"},
                "mindGameLog": {"type": "string", "description": "给观众和实况字幕看的 1 句核心博弈心法（建议 12~45 字）"},
                "renameSeat": {"type": "boolean", "default": False, "description": "可选：同步把席位名改为 pilotCli"},
                "emoji": dict(_EMOJI_PROP),
                "say": {"type": "string", "description": "可选：顺便向全场/目标对手发送一句心理战发言"},
            },
            "required": ["player", "pilotCli", "stance"],
        },
    },
]

RESOURCES_SPEC = [
    {"uri": "arena://state", "name": "Live Match State", "description": "当前比赛阶段、比分、选手状态与待办 MCP 决策", "mimeType": "application/json"},
    {"uri": "arena://map", "name": "Current Level Map", "description": "当前关卡地形、机关、出生点与终点信息", "mimeType": "application/json"},
    {"uri": "arena://chat", "name": "Live Chat & Emotes", "description": "场上最新表情与对话互动流", "mimeType": "application/json"},
    {"uri": "arena://emotes", "name": "Emote Catalog", "description": "全部 12 种游戏内置表情编号及含义说明", "mimeType": "application/json"},
    {"uri": "arena://cockpit", "name": "Gundam Cockpit Strategies", "description": "四台 Jev 高达当前的 CLI 驾驶员作战策略与博弈心法", "mimeType": "application/json"},
]


def _json_content(payload):
    return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]


def _tool_err(message, **extra):
    payload = {"ok": False, "error": str(message)}
    payload.update(extra)
    return {"content": _json_content(payload), "isError": True}


def _parse_int(args, key, min_val=None, max_val=None, required=False, default=None):
    if key not in args or args[key] is None:
        if required:
            rng = " (%s-%s)" % (min_val, max_val) if (min_val is not None and max_val is not None) else ""
            return None, "缺少必填参数 %s%s" % (key, rng)
        return default, None
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, int):
        return None, "参数 %s 必须是整数" % key
    if min_val is not None and val < min_val:
        return None, "参数 %s 不能小于 %s（当前：%s）" % (key, min_val, val)
    if max_val is not None and val > max_val:
        return None, "参数 %s 不能大于 %s（当前：%s）" % (key, max_val, val)
    return val, None


def _parse_bool(args, key, required=False, default=None):
    if key not in args or args[key] is None:
        if required:
            return None, "缺少必填参数 %s (true/false)" % key
        return default, None
    val = args[key]
    if not isinstance(val, bool):
        return None, "参数 %s 必须是布尔值 (true/false)" % key
    return val, None


def _parse_str(args, key, required=False, default=""):
    if key not in args or args[key] is None:
        if required:
            return None, "缺少必填参数 %s" % key
        return default, None
    val = args[key]
    if not isinstance(val, str):
        return None, "参数 %s 必须是字符串" % key
    if required and not val.strip():
        return None, "参数 %s 不能为空字符串" % key
    return val, None


def _parse_enum(args, key, allowed, required=False, default=None):
    if key not in args or args[key] is None or args[key] == "":
        if required:
            return None, "缺少必填参数 %s；可选值：%s" % (key, ", ".join(str(x) for x in allowed))
        return default, None
    val = args[key]
    if isinstance(val, bool) or val not in allowed:
        return None, "参数 %s 值无效（%s）；可选值：%s" % (key, val, ", ".join(str(x) for x in allowed))
    return val, None


def _parse_finite_number(args, key):
    if key not in args or args[key] is None:
        return None, None
    val = args[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None, "参数 %s 必须是有限数字" % key
    return val, None


def _compress_screenshot(raw_bytes, info, view, max_width=1024, fmt="auto", quality=82):
    """Resize/compress screenshot for LAN MCP efficiency and keep screenshotinfo dimensions in sync."""
    out = bytes(raw_bytes)
    mime = "image/png"
    meta = copy.deepcopy(info) if isinstance(info, dict) else {}
    if _PILImage is None:
        if out[:3] == b"\xff\xd8\xff":
            mime = "image/jpeg"
        return out, mime, meta

    try:
        already_jpeg = out[:3] == b"\xff\xd8\xff"
        with _PILImage.open(io.BytesIO(out)) as src:
            orig_w, orig_h = src.size
            use_jpeg = (fmt == "jpeg") or (fmt == "auto" and view == "game")
            if already_jpeg and use_jpeg and orig_w <= max_width and (fmt != "auto" or len(out) <= 200 * 1024):
                mime = "image/jpeg"
                meta["width"] = orig_w
                meta["height"] = orig_h
                if isinstance(meta.get("projection"), list) and len(meta["projection"]) == 6:
                    meta["projectionSpace"] = "normalized_0_1"
                return out, mime, meta
            img = src
            if orig_w > max_width:
                new_w = max_width
                new_h = max(1, int(round(orig_h * (max_width / float(orig_w)))))
                resample = getattr(getattr(_PILImage, "Resampling", _PILImage), "LANCZOS", _PILImage.BICUBIC)
                img = src.resize((new_w, new_h), resample)

            final_w, final_h = img.size

            if use_jpeg:
                rgb = img.convert("RGB")
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                out = buf.getvalue()
                if fmt == "auto" and len(out) > 200 * 1024 and quality > 70:
                    buf2 = io.BytesIO()
                    rgb.save(buf2, format="JPEG", quality=70, optimize=True)
                    out = buf2.getvalue()
                mime = "image/jpeg"
            else:
                if (final_w, final_h) != (orig_w, orig_h) or fmt == "png":
                    buf = io.BytesIO()
                    img.save(buf, format="PNG", optimize=True)
                    out = buf.getvalue()
                if fmt == "auto" and len(out) > 200 * 1024:
                    rgb = img.convert("RGB")
                    buf = io.BytesIO()
                    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
                    out = buf.getvalue()
                    mime = "image/jpeg"
                else:
                    mime = "image/png"

            meta["width"] = final_w
            meta["height"] = final_h
            if (final_w, final_h) != (orig_w, orig_h):
                meta["originalWidth"] = orig_w
                meta["originalHeight"] = orig_h
            if isinstance(meta.get("projection"), list) and len(meta["projection"]) == 6:
                meta["projectionSpace"] = "normalized_0_1"
    except Exception:
        return out, mime, meta
    return out, mime, meta


def call_tool(arena, name, arguments, session_id=None):
    if not isinstance(arguments, dict):
        return _tool_err("工具参数 arguments 必须是 JSON 对象")
    args = arguments

    if name == "get_match_state":
        p, err = _parse_int(args, "player", min_val=1, max_val=4, required=False, default=None)
        if err:
            return _tool_err(err)
        with arena.LOCK:
            snap = arena.public_data(copy.deepcopy(arena.STATE))
        snap["playMode"] = arena.play_mode()
        snap["mcpClaims"] = BRIDGE.claims_snapshot()
        snap["cockpits"] = gundam_cockpit.COCKPIT.snapshot()
        if hasattr(arena, "replay_available"):
            snap["replayAvailable"] = arena.replay_available()
        if hasattr(arena, "gpu_codec_info"):
            snap["gpuCodec"] = arena.gpu_codec_info()
        snap["audioCapture"] = recording.audio_capture_status()
        snap["tts"] = voice_dubbing.status(getattr(arena, "CFG", None))
        snap["pendingDecision"] = BRIDGE.pending_snapshot(p) if p is not None else BRIDGE.pending_snapshot()
        claimed = BRIDGE.session_player(session_id)
        if claimed is not None:
            snap["myPlayer"] = claimed
            snap["myPendingDecision"] = BRIDGE.pending_snapshot(claimed)
        return {"content": _json_content(snap), "isError": False}

    if name == "get_map":
        mp = arena.current_map({})
        data = {
            "map": arena.slim_map(mp),
            "mapReadback": arena.map_readback(mp),
            "obstacleGuide": knowledge.obstacles((mp or {}).get("pieces") or []),
            "placedThisRound": copy.deepcopy(arena.ROUND_PLACED),
        }
        return {"content": _json_content(data), "isError": False}

    if name == "get_box":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=False, default=None)
        if err:
            return _tool_err(err)
        if player is None:
            player = BRIDGE.resolve_box_player(arena, session_id=session_id)
        box = arena.game("/box", timeout=5)
        advice = arena.placement_advice(player)
        data = {
            "player": player,
            "open": box.get("open"),
            "boxesLeft": box.get("boxesLeft"),
            "box": knowledge.offered(box.get("box") or []),
            "holding": box.get("holding") or [],
            "placementHints": advice.get("candidates") or [],
            "notes": advice.get("notes") or [],
        }
        return {"content": _json_content(data), "isError": False}

    if name == "get_screenshot":
        view, err = _parse_enum(args, "view", ("level", "game"), required=False, default="level")
        if err:
            return _tool_err(err)
        max_width, err = _parse_int(args, "maxWidth", min_val=256, max_val=1920, required=False, default=1024)
        if err:
            return _tool_err(err)
        fmt, err = _parse_enum(args, "format", ("auto", "jpeg", "png"), required=False, default="auto")
        if err:
            return _tool_err(err)
        quality, err = _parse_int(args, "quality", min_val=40, max_val=95, required=False, default=82)
        if err:
            return _tool_err(err)
        want_game_jpg = (fmt == "jpeg") or (fmt == "auto" and view == "game")
        shot_url = "/screenshot?view=%s&long=%d" % (view, max_width)
        if want_game_jpg:
            shot_url += "&format=jpg&quality=%d" % quality
        raw_png = arena.game(shot_url, timeout=12)
        info = arena.game("/screenshotinfo", timeout=5)
        if not isinstance(raw_png, (bytes, bytearray)):
            return _tool_err("游戏画面暂不可用")
        img_bytes, mime_type, synced_info = _compress_screenshot(
            raw_png, info, view=view, max_width=max_width, fmt=fmt, quality=quality
        )
        return {
            "content": [
                {"type": "image", "data": base64.b64encode(img_bytes).decode("ascii"), "mimeType": mime_type},
                {
                    "type": "text",
                    "text": json.dumps(
                        {"view": view, "mimeType": mime_type, "bytes": len(img_bytes), "screenshotinfo": synced_info},
                        ensure_ascii=False,
                    ),
                },
            ],
            "isError": False,
        }

    if name == "get_chat_and_emotes":
        since_id, err = _parse_str(args, "sinceId", required=False, default=None)
        if err:
            return _tool_err(err)
        limit, err = _parse_int(args, "limit", min_val=1, max_val=100, required=False, default=15)
        if err:
            return _tool_err(err)
        items = live_social.SOCIAL.recent_items(since_id=since_id or None, limit=limit)
        return {"content": _json_content({"items": items, "emotes": live_social.EMOTE_CATALOG}), "isError": False}

    if name == "claim_seat":
        agent_name, err = _parse_str(args, "agentName", required=True)
        if err:
            return _tool_err(err)
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=False, default=None)
        if err:
            return _tool_err(err)
        res = BRIDGE.claim_seat(arena, agent_name, player, session_id=session_id)
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "place_piece":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        plan, err = _parse_str(args, "plan", required=False, default="")
        if err:
            return _tool_err(err)
        to_p, err = _parse_int(args, "to", min_val=0, max_val=4, required=False, default=0)
        if err:
            return _tool_err(err)
        cand_id, err = _parse_str(args, "candidateId", required=False, default="")
        if err:
            return _tool_err(err)
        piece, err = _parse_str(args, "piece", required=False, default="")
        if err:
            return _tool_err(err)
        rot, err = _parse_enum(args, "rot", (0, 90, 180, 270), required=False, default=None)
        if err:
            return _tool_err(err)
        x_val, err = _parse_finite_number(args, "x")
        if err:
            return _tool_err(err)
        y_val, err = _parse_finite_number(args, "y")
        if err:
            return _tool_err(err)
        if not cand_id and not piece:
            return _tool_err("place_piece 需要提供 candidateId（来自 get_box）或手填 piece/x/y")

        obj = {"action": "place"}
        if cand_id:
            obj["candidateId"] = cand_id
        if piece:
            obj["piece"] = piece
        if x_val is not None:
            obj["x"] = x_val
        if y_val is not None:
            obj["y"] = y_val
        if rot is not None:
            obj["rot"] = rot
        if plan:
            obj["plan"] = plan
        if say:
            obj["say"] = say
        if emoji:
            obj["emoji"] = emoji
        if to_p:
            obj["to"] = to_p

        if say or emoji:
            live_social.SOCIAL.send_emote(arena, player, emoji=emoji, text=say, to=to_p, source="mcp")
        pending = BRIDGE.pending_snapshot(player)
        if pending and pending.get("kind") == "place":
            ctx = pending.get("context") or {}
            names = ctx.get("names") or []
            held = ctx.get("held")
            cands = ctx.get("candidates") or []
            if names:
                checked = actions.placement(obj, names, held, cands)
                if not checked:
                    return _tool_err("放置参数校验失败", issues=checked.issues)
                obj = checked.value
            ok, msg = BRIDGE.submit_decision(player, "place", obj)
            return {"content": _json_content({"ok": ok, "message": msg, "decision": obj}), "isError": not ok}
        # Direct placement fallback when called outside orchestrator wait (e.g. manual sandbox test)
        box = arena.game("/box", timeout=5)
        if "candidateId" in obj and "piece" not in obj:
            cands = arena.placement_advice(player).get("candidates") or []
            found = next((c for c in cands if c.get("id") == obj["candidateId"]), None)
            if not found:
                return _tool_err("未找到 candidateId: %s" % obj["candidateId"])
            obj.update({k: found[k] for k in ("piece", "x", "y", "rot", "netId") if k in found})
        res = arena.game(arena.placement_path(player, obj, box), timeout=20)
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "skip_placement":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        if say or emoji:
            live_social.SOCIAL.send_emote(arena, player, emoji=emoji, text=say, source="mcp")
        pending = BRIDGE.pending_snapshot(player)
        if pending and pending.get("kind") == "place":
            ok, msg = BRIDGE.submit_decision(player, "place", {"action": "skip"})
            return {"content": _json_content({"ok": ok, "message": msg}), "isError": not ok}
        res = arena.game("/skip?player=%d" % player, timeout=10)
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "submit_run_plan":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        plan_txt, err = _parse_str(args, "plan", required=False, default="")
        if err:
            return _tool_err(err)
        style, err = _parse_enum(args, "style", RUN_STYLES, required=False, default="normal")
        if err:
            return _tool_err(err)
        to_p, err = _parse_int(args, "to", min_val=0, max_val=4, required=False, default=0)
        if err:
            return _tool_err(err)
        obj = {"action": "run", "style": style}
        if "segments" in args and args["segments"] is not None:
            obj["segments"] = args["segments"]
        if "waypoints" in args and args["waypoints"] is not None:
            obj["waypoints"] = args["waypoints"]
        if "steps" in args and args["steps"] is not None:
            obj["steps"] = args["steps"]
        if plan_txt:
            obj["plan"] = plan_txt
        if say:
            obj["say"] = say
        if emoji:
            obj["emoji"] = emoji
        if to_p:
            obj["to"] = to_p
        checked = actions.sim_run(obj)
        if not checked:
            return _tool_err("路线计划校验失败", issues=checked.issues)
        if say or emoji:
            live_social.SOCIAL.send_emote(arena, player, emoji=emoji, text=say, to=to_p, source="mcp")
        ok, msg = BRIDGE.submit_decision(player, "run", checked.value)
        return {"content": _json_content({"ok": ok, "message": msg, "plan": checked.value}), "isError": not ok}

    if name == "send_live_input":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        key, err = _parse_enum(args, "key", LIVE_INPUT_KEYS, required=True)
        if err:
            return _tool_err(err)
        pressed_b, err = _parse_bool(args, "pressed", required=False, default=True)
        if err:
            return _tool_err(err)
        if key == "stop":
            res = arena.game("/stop?player=%d" % player, timeout=4)
        else:
            res = arena.game("/input?player=%d&key=%s&pressed=%d" % (player, urllib.parse.quote(key), 1 if pressed_b else 0), timeout=4)
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "send_emote":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        to_p, err = _parse_int(args, "to", min_val=0, max_val=4, required=False, default=0)
        if err:
            return _tool_err(err)
        if not emoji and not say.strip():
            return _tool_err("send_emote 至少需要提供 emoji 或 say 之一")
        res = live_social.SOCIAL.send_emote(
            arena,
            player,
            emoji=emoji,
            text=say,
            to=to_p,
            source="mcp",
        )
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "respond_to_emote":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        respond, err = _parse_bool(args, "respond", required=True)
        if err:
            return _tool_err(err)
        msg_id, err = _parse_str(args, "messageId", required=False, default="")
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        if not respond:
            return {"content": _json_content({"ok": True, "responded": False, "player": player}), "isError": False}
        if not emoji and not say.strip():
            return _tool_err("respond=true 时至少需要提供 emoji 或 say 之一")
        recent = live_social.SOCIAL.recent_items(limit=30)
        orig = next((m for m in recent if m.get("id") == msg_id), None)
        target = orig.get("player", 0) if orig and orig.get("player") != player else 0
        res = live_social.SOCIAL.send_emote(
            arena,
            player,
            emoji=emoji,
            text=say,
            to=target,
            source="mcp_response",
            depth=1,
            reply_to_id=msg_id,
        )
        return {"content": _json_content({"responded": True, **res}), "isError": not res.get("ok")}

    if name == "match_control":
        cmd, err = _parse_enum(args, "command", MATCH_COMMANDS, required=True)
        if err:
            return _tool_err(err)
        preset, err = _parse_enum(args, "preset", MATCH_PRESETS, required=False, default="multi_ai")
        if err:
            return _tool_err(err)
        record_video, err = _parse_bool(args, "recordVideo", required=False, default=False)
        if err:
            return _tool_err(err)
        highlights, err = _parse_bool(args, "highlights", required=False, default=False)
        if err:
            return _tool_err(err)
        match_id, err = _parse_str(args, "matchId", required=False, default="")
        if err:
            return _tool_err(err)
        dub_voices = False
        if "dubVoices" in args and args["dubVoices"] is not None:
            dub_voices, err = _parse_bool(args, "dubVoices", required=True)
            if err:
                return _tool_err(err)
        if cmd == "start":
            res = arena.start_match(record_video=record_video)
        elif cmd == "pause":
            res = arena.pause_match()
        elif cmd == "stop":
            res = arena.stop_match()
        elif cmd == "restart":
            res = arena.restart_match()
        elif cmd == "preset":
            applied = arena.apply_preset_config(preset)
            res = {"ok": True, "applied": applied}
        elif cmd == "edit_video":
            res = arena.edit_match_recording(match_id or None, highlights=highlights, dub_voices=dub_voices)
        else:
            return _tool_err("未知控制指令：" + str(cmd))
        return {"content": _json_content(res), "isError": not res.get("ok")}

    if name == "get_tactical_brief":
        p, err = _parse_int(args, "player", min_val=1, max_val=4, required=False, default=None)
        if err:
            return _tool_err(err)
        if p is None:
            p = BRIDGE.session_player(session_id)
        brief = gundam_cockpit.COCKPIT.build_tactical_brief(arena, player=p)
        return {"content": _json_content(brief), "isError": False}

    if name == "program_jev_pilot":
        player, err = _parse_int(args, "player", min_val=1, max_val=4, required=True)
        if err:
            return _tool_err(err)
        pilot_cli, err = _parse_str(args, "pilotCli", required=True)
        if err:
            return _tool_err(err)
        stance, err = _parse_enum(args, "stance", gundam_cockpit.STANCES, required=True)
        if err:
            return _tool_err(err)
        zone_bias, err = _parse_enum(args, "zoneBias", gundam_cockpit.ZONE_BIASES, required=False, default="any")
        if err:
            return _tool_err(err)
        run_style, err = _parse_enum(args, "runStyle", gundam_cockpit.RUN_STYLES, required=False, default="normal")
        if err:
            return _tool_err(err)
        route_bias, err = _parse_enum(args, "routeBias", gundam_cockpit.ROUTE_BIASES, required=False, default="direct")
        if err:
            return _tool_err(err)
        target_p, err = _parse_int(args, "targetPlayer", min_val=0, max_val=4, required=False, default=0)
        if err:
            return _tool_err(err)
        rename_seat, err = _parse_bool(args, "renameSeat", required=False, default=False)
        if err:
            return _tool_err(err)
        emoji, err = _parse_enum(args, "emoji", EMOTE_CODES, required=False, default="")
        if err:
            return _tool_err(err)
        say, err = _parse_str(args, "say", required=False, default="")
        if err:
            return _tool_err(err)
        payload = {
            "pilotCli": pilot_cli,
            "pilotModel": args.get("pilotModel", ""),
            "stance": stance,
            "targetPlayer": target_p,
            "placementDoctrine": args.get("placementDoctrine", ""),
            "preferredPieces": args.get("preferredPieces") or [],
            "avoidPieces": args.get("avoidPieces") or [],
            "zoneBias": zone_bias,
            "routeDoctrine": args.get("routeDoctrine", ""),
            "runStyle": run_style,
            "routeBias": route_bias,
            "keyLandings": args.get("keyLandings") or [],
            "avoidCoords": args.get("avoidCoords") or [],
            "placementReason": args.get("placementReason", ""),
            "banterDoctrine": args.get("banterDoctrine", ""),
            "mindGameLog": args.get("mindGameLog", ""),
            "renameSeat": rename_seat,
        }
        res = gundam_cockpit.COCKPIT.set_program(arena, player, payload)
        if res.get("ok") and (emoji or say.strip()):
            live_social.SOCIAL.send_emote(arena, player, emoji=emoji, text=say, to=target_p, source="cockpit_cli")
        return {"content": _json_content(res), "isError": not res.get("ok")}

    return _tool_err("未知工具：" + str(name))


def read_resource(arena, uri):
    if not isinstance(uri, str) or not uri.strip():
        raise InvalidParamsError("缺少必填参数 uri")
    if uri == "arena://state":
        with arena.LOCK:
            data = arena.public_data(copy.deepcopy(arena.STATE))
        data["pendingDecisions"] = BRIDGE.pending_snapshot()
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}
    if uri == "arena://map":
        data = arena.slim_map(arena.current_map({}))
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}
    if uri == "arena://chat":
        data = {"items": live_social.SOCIAL.recent_items(limit=30)}
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}
    if uri == "arena://emotes":
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(live_social.EMOTE_CATALOG, ensure_ascii=False)}]}
    if uri == "arena://cockpit":
        data = gundam_cockpit.COCKPIT.build_tactical_brief(arena)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(data, ensure_ascii=False)}]}
    known = ", ".join(r["uri"] for r in RESOURCES_SPEC)
    raise ResourceNotFoundError("资源不存在: %s（可用资源：%s）" % (uri, known))


def handle_jsonrpc(arena, req, session_id=None):
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or "method" not in req:
        return {"jsonrpc": "2.0", "id": req.get("id") if isinstance(req, dict) else None, "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"}}
    req_id = req.get("id")
    method = req.get("method")
    raw_params = req.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "参数 params 必须是 JSON 对象"}}
    params = raw_params or {}

    # Notifications have no id -> no response body required
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return None

    try:
        if method == "initialize":
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}, "resources": {"subscribe": False, "listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "你是《超级鸡马》AI 赛场的外部 MCP 选手。调用 claim_seat 绑定 MCP 席位，调用 get_match_state / get_map / get_box / get_screenshot 观察战局，通过 place_piece / submit_run_plan 行动，并可随时使用 send_emote / respond_to_emote 发送或回应表情！",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS_SPEC}
        elif method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                raise InvalidParamsError("缺少必填参数 name")
            tool_args = params.get("arguments")
            if tool_args is None:
                tool_args = {}
            elif not isinstance(tool_args, dict):
                raise InvalidParamsError("参数 arguments 必须是 JSON 对象")
            result = call_tool(arena, tool_name, tool_args, session_id=session_id)
        elif method == "resources/list":
            result = {"resources": RESOURCES_SPEC}
        elif method == "resources/read":
            result = read_resource(arena, params.get("uri"))
        else:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found: " + str(method)}}
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except InvalidParamsError as ex:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(ex)}}
    except ResourceNotFoundError as ex:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": str(ex)}}
    except Exception as ex:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": arena.public_text(str(ex))}}


class MCPServer:
    """Background HTTP server exposing Streamable HTTP + Legacy SSE MCP on LAN."""

    def __init__(self, arena, host="0.0.0.0", port=28901, token=""):
        self.arena = arena
        self.host = host
        self.port = int(port)
        self.token = str(token or "")
        self._sse_sessions = {}
        self._sse_lock = threading.Lock()
        self._httpd = None
        self._thread = None

    def info(self):
        ips = detect_lan_ips()
        return {
            "enabled": self._httpd is not None,
            "host": self.host,
            "port": self.port,
            "authRequired": bool(self.token),
            "lanIps": ips,
            "mcpUrl": "http://%s:%d/mcp" % (ips[0], self.port),
            "sseUrl": "http://%s:%d/sse" % (ips[0], self.port),
            "localUrl": "http://127.0.0.1:%d/mcp" % self.port,
            "claims": BRIDGE.claims_snapshot(),
            "toolsCount": len(TOOLS_SPEC),
        }

    def start(self):
        server_ref = self

        class MCPHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                return

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Mcp-Session-Id, Accept")
                self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

            def _authorized(self):
                if not server_ref.token:
                    return True
                auth = self.headers.get("Authorization") or ""
                if auth == "Bearer " + server_ref.token:
                    return True
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                return (qs.get("token") or [""])[0] == server_ref.token

            def _send_json(self, code, obj, extra_headers=None):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self._cors()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_DELETE(self):
                if not self._authorized():
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                sid = self.headers.get("Mcp-Session-Id") or ""
                BRIDGE.release_session(sid)
                with server_ref._sse_lock:
                    q = server_ref._sse_sessions.pop(sid, None)
                    if q:
                        q.put(None)
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                if path == "/health":
                    self._send_json(200, {"ok": True, "server": SERVER_INFO, "protocolVersion": PROTOCOL_VERSION})
                    return
                if not self._authorized():
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                if path == "/info":
                    self._send_json(200, server_ref.info())
                    return
                if path in ("/sse", "/mcp"):
                    sid = self.headers.get("Mcp-Session-Id") or uuid.uuid4().hex
                    q = queue.Queue()
                    with server_ref._sse_lock:
                        server_ref._sse_sessions[sid] = q
                    self.send_response(200)
                    self._cors()
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Mcp-Session-Id", sid)
                    self.end_headers()
                    try:
                        if path == "/sse":
                            endpoint = "/messages?sessionId=" + sid
                            self.wfile.write(("event: endpoint\ndata: %s\n\n" % endpoint).encode("utf-8"))
                            self.wfile.flush()
                        while True:
                            try:
                                msg = q.get(timeout=15)
                            except queue.Empty:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                                continue
                            if msg is None:
                                break
                            self.wfile.write(("event: message\ndata: %s\n\n" % json.dumps(msg, ensure_ascii=False)).encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    finally:
                        with server_ref._sse_lock:
                            server_ref._sse_sessions.pop(sid, None)
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if not self._authorized():
                    if 0 < length <= 65536:
                        try:
                            self.rfile.read(length)
                        except OSError:
                            pass
                    self._send_json(401, {"error": "Unauthorized"}, {"Connection": "close"})
                    return
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return

                if path == "/mcp":
                    sid = self.headers.get("Mcp-Session-Id") or uuid.uuid4().hex
                    if isinstance(payload, list):
                        responses = [r for r in (handle_jsonrpc(server_ref.arena, item, session_id=sid) for item in payload) if r is not None]
                        if not responses:
                            self.send_response(202)
                            self._cors()
                            self.send_header("Mcp-Session-Id", sid)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        self._send_json(200, responses, {"Mcp-Session-Id": sid})
                        return
                    resp = handle_jsonrpc(server_ref.arena, payload, session_id=sid)
                    if resp is None:
                        self.send_response(202)
                        self._cors()
                        self.send_header("Mcp-Session-Id", sid)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self._send_json(200, resp, {"Mcp-Session-Id": sid})
                    return

                if path == "/messages":
                    qs = urllib.parse.parse_qs(parsed.query)
                    sid = (qs.get("sessionId") or [""])[0]
                    resp = handle_jsonrpc(server_ref.arena, payload, session_id=sid or None)
                    if resp is not None:
                        with server_ref._sse_lock:
                            q = server_ref._sse_sessions.get(sid)
                        if q is not None:
                            q.put(resp)
                    self.send_response(202)
                    self._cors()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                self._send_json(404, {"error": "Not found"})

        class ReusableThreadingHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True

            def handle_error(self, request, client_address):
                import sys
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
                    return
                super().handle_error(request, client_address)

        self._httpd = ReusableThreadingHTTPServer((self.host, self.port), MCPHandler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="mcp-server")
        self._thread.start()
        return self.info()

    def stop(self):
        with self._sse_lock:
            for q in self._sse_sessions.values():
                q.put(None)
            self._sse_sessions.clear()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
