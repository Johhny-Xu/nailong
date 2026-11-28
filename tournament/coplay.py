"""Simultaneous co-play orchestration for multi-AI and human+AI matches."""
import concurrent.futures
import copy
import json
import os
import random
import threading
import time
import urllib.parse

import actions
import banter
import cli_pilots
import gundam_cockpit
import jev_gateway
import knowledge
import live_social
import mcp_server
import placement_guidance

VALID_PROVIDERS = ("fake", "human", "mcp", "jev", "off", "openai", "anthropic", "compatible")
VALID_PLAY_MODES = ("simultaneous", "turn_based")

SIM_RUN_SYSTEM = (
    "你在玩 Ultimate Chicken Horse 的【多人同场共玩模式】！"
    "所有玩家（可能包含真人玩家与其他 AI）将同时起跑、互相碰撞、同屏抢旗。"
    "每轮每人只有一次机会，按原版派对规则实时计分（首达、过关、陷阱、全员过关不加分等）。"
    "请结合最新地图、刚放下的机关和截图，规划一条从出生点到终点的路线。只回复一个 JSON 对象，不要解释。"
    "推荐格式（路点导航，最抗碰撞）："
    "{\"plan\":\"给观众的一句简短打算（12~28字）\",\"action\":\"run\",\"waypoints\":[[x1,y1],[x2,y2]],\"style\":\"normal\"}。"
    "waypoints 为 1～10 个按顺序经过的世界坐标点，内置实时物理驾驶会沿途避障、自动蹬墙跳并冲向旗子；"
    "style 可选 normal（稳健冲刺）、aggressive（激进快冲）、careful（谨慎避险）。"
    "也兼容提供 steps 按键时间轴（与原版格式一致，跑完未到旗会自动由实时驾驶接力）。"
    "map.terrain 的中心不是台面，上沿为 y+h/2；不要编造结果，plan 只讲打算不用坐标或字段名。"
)
SIM_RUN_SYSTEM += banter.ACTION_NOTE


def is_human(contestant):
    return (contestant.get("provider") or "").lower() == "human"


def is_off(contestant):
    return (contestant.get("provider") or "").lower() == "off"


def is_mcp(contestant):
    return (contestant.get("provider") or "").lower() == "mcp"


def is_jev(contestant):
    return (contestant.get("provider") or "").lower() == "jev"


def cli_placement_enabled(cfg=None):
    """True when real LLM CLIs decide PLACE item+coords & PLAY directives (Jev runs PLAY only)."""
    if os.environ.get("ARENA_DISABLE_CLI_PLACEMENT") == "1":
        return False
    return bool(((cfg or {}).get("match") or {}).get("cliPlacementEnabled", True))


def seat_cli_enabled(contestant, cfg=None):
    """True when a specific seat uses LLM CLI placement/replanning (can be disabled per-seat for pure-Jev control)."""
    if not cli_placement_enabled(cfg):
        return False
    if isinstance(contestant, dict):
        if contestant.get("cliEnabled") is False or contestant.get("cliPlacement") is False:
            return False
    return True


def play_mode(cfg):
    mode = ((cfg or {}).get("match") or {}).get("playMode") or "turn_based"
    return mode if mode in VALID_PLAY_MODES else "turn_based"


def active_roster(cfg):
    """Return active (non-off) seats mapped to sequential game player numbers 1..N."""
    raw = [c for c in (cfg or {}).get("contestants") or [] if not is_off(c)]
    roster = []
    for index, seat in enumerate(raw, 1):
        entry = dict(seat)
        entry["seat"] = seat.get("player") or index
        entry["player"] = index
        roster.append(entry)
    return roster


def style_for(contestant):
    persona = str(contestant.get("persona") or "").lower()
    if any(word in persona for word in ("冲", "快", "激进", "莽", "aggressive", "rush")):
        return "aggressive"
    if any(word in persona for word in ("稳", "慢", "小心", "跟", "谨慎", "careful")):
        return "careful"
    idx = int(contestant.get("player") or 1)
    return ("normal", "careful", "aggressive", "normal")[(idx - 1) % 4]


def apply_preset(cfg, preset):
    """Mutate a copy of cfg for one-click Human+AI, Multi-AI, Multi-MCP, Jev Arena, Gundam Arena, or Turn-Based setups."""
    if preset not in ("human_ai", "multi_ai", "turn_based", "multi_mcp", "jev_arena", "gundam_arena"):
        raise ValueError("未知预设方案：" + str(preset))
    updated = copy.deepcopy(cfg)
    updated.setdefault("match", {})
    contestants = updated.get("contestants") or []
    defaults = ("deepseek", "GLM", "kimi", "doubao")
    if preset == "human_ai":
        updated["match"]["playMode"] = "simultaneous"
        if contestants:
            first = contestants[0]
            first["provider"] = "human"
            if not first.get("name") or first["name"].lower() in ("deepseek", "glm", "kimi", "doubao"):
                first["name"] = "玩家1"
            first["model"] = "键鼠 / 手柄"
        for i, seat in enumerate(contestants[1:], 1):
            if is_human(seat) or is_off(seat):
                seat["provider"] = "fake"
                seat["model"] = "smart-bot"
                if not seat.get("name") or seat["name"] in ("玩家1", "我"):
                    seat["name"] = defaults[i] if i < len(defaults) else ("AI-%d" % (i + 1))
    elif preset == "multi_mcp":
        updated["match"]["playMode"] = "simultaneous"
        mcp_names = ("jev-trickster", "manusbot", "jev-speedrunner", "jev-chaos")
        for i, seat in enumerate(contestants):
            seat["provider"] = "mcp"
            seat["model"] = "mcp-external"
            if not seat.get("name") or seat["name"] in ("玩家1", "我", "deepseek", "GLM", "kimi", "doubao"):
                seat["name"] = mcp_names[i] if i < len(mcp_names) else ("mcp-%d" % (i + 1))
    elif preset == "gundam_arena":
        updated["match"]["playMode"] = "simultaneous"
        updated["match"]["level"] = "ROOFTOPS"
        updated["match"]["rounds"] = 12
        updated["match"]["winScore"] = 40
        updated["match"]["cliPlacementEnabled"] = True
        gw = jev_gateway.gateway_url(None, updated)
        gundam_names = ("AGY-Hydrogen", "CodeBuddy-DeepSeek", "Doubao-CLI", "MiniMax-MCode")
        for i, seat in enumerate(contestants):
            if i == 1:
                seat["provider"] = "mcp"
                seat["model"] = "mcp-external"
            else:
                seat["provider"] = "jev"
                seat["model"] = "jev-latest"
                seat["baseUrl"] = gw
            seat["name"] = gundam_names[i] if i < len(gundam_names) else ("CLI-高达-%d" % (i + 1))
    elif preset == "jev_arena":
        updated["match"]["playMode"] = "simultaneous"
        gw = jev_gateway.gateway_url(None, updated)
        for i, seat in enumerate(contestants):
            if is_mcp(seat):
                continue
            seat["provider"] = "jev"
            seat["model"] = "jev-latest"
            seat["baseUrl"] = gw
            if not seat.get("name") or seat["name"] in ("玩家1", "我"):
                seat["name"] = defaults[i] if i < len(defaults) else ("Jev-%d" % (i + 1))
    elif preset == "multi_ai":
        updated["match"]["playMode"] = "simultaneous"
        for i, seat in enumerate(contestants):
            if is_human(seat) or is_off(seat):
                seat["provider"] = "fake"
                seat["model"] = "smart-bot"
                if not seat.get("name") or seat["name"] in ("玩家1", "我"):
                    seat["name"] = defaults[i] if i < len(defaults) else ("AI-%d" % (i + 1))
    else:
        updated["match"]["playMode"] = "turn_based"
        for i, seat in enumerate(contestants):
            if is_human(seat) or is_off(seat):
                seat["provider"] = "fake"
                seat["model"] = "script-v1"
                if not seat.get("name") or seat["name"] in ("玩家1", "我"):
                    seat["name"] = defaults[i] if i < len(defaults) else ("AI-%d" % (i + 1))
    return updated


_PLATFORM_HINTS = (
    "block", "girder", "stair", "hay", "wood", "platform", "bridge", "plank",
    "moving", "crumble", "scaffold", "mover", "longdistancemove", "dancingmover",
    "beam", "steel", "seesaw", "teeter", "ferris", "elevator", "ramp", "ledge",
    "barrel", "trap door", "spinning tire", "smoothrotate", "paperairplane",
)
_BRIDGE_SUPPORT_HINTS = (
    "block", "girder", "stair", "hay", "wood", "platform", "bridge", "plank",
    "moving", "spring", "fan", "blower", "teleporter", "scaffold", "mover",
    "longdistancemove", "dancingmover", "beam", "steel", "seesaw", "teeter",
    "ferris", "elevator", "ramp", "ledge", "barrel", "trap door", "spinning tire",
    "smoothrotate", "paperairplane",
)
_DESTRUCTIVE_HINTS = ("bomb", "blackhole", "black hole", "black_hole", "拆除炸弹", "炸弹", "黑洞")


def _is_bomb_piece(name):
    low = str(name or "").lower()
    if "spraypaint" in low or "paint" in low:
        return False
    return "bomb" in low or "炸弹" in low


def _is_destructive_piece(name):
    low = str(name or "").lower()
    if "spraypaint" in low or "paint" in low:
        return False
    return any(k in low for k in _DESTRUCTIVE_HINTS)


def _is_bridge_piece(name):
    low = str(name or "").lower()
    if any(k in low for k in ("punching", "one way door", "automatic door", "ice", "honey", "barbed", "spike", "saw")):
        if "seesaw" not in low:
            return False
    return any(k in low for k in _BRIDGE_SUPPORT_HINTS)


def _mid_bridge_count(mp):
    """Count existing bridge/platform pieces spanning the critical mid-gap between spawn and goal."""
    spawn = (mp or {}).get("spawn") or {"x": -20.0, "y": -5.0}
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    sx, gx = float(spawn.get("x", -20.0)), float(goal.get("x", 15.0))
    lo_x = min(sx, gx) + abs(gx - sx) * 0.15
    hi_x = max(sx, gx) - abs(gx - sx) * 0.15
    count = 0
    for p in (mp or {}).get("pieces") or []:
        nm = str(p.get("name") or p.get("piece") or p.get("type") or "")
        if _is_destructive_piece(nm):
            continue
        if any(k in nm.lower() for k in _PLATFORM_HINTS):
            try:
                px = float(p.get("x", 0.0))
            except (TypeError, ValueError):
                continue
            if lo_x <= px <= hi_x:
                count += 1
    return count


def _should_forbid_destructive(mp, program=None, last_analysis=None, rnd=1, forensics=None):
    """Return True when picking/detonating Bomb or BlackHole would destroy the only bridge."""
    an = last_analysis if isinstance(last_analysis, dict) else {}
    prog = program if isinstance(program, dict) else {}
    fr = forensics if isinstance(forensics, dict) and forensics else (an.get("forensics") if isinstance(an.get("forensics"), dict) else {})
    # Never forbid demolition when a physical blockade is trapping players!
    if (
        fr.get("spawnBlocked")
        or fr.get("goalBlocked")
        or an.get("outcomeType") in ("spawn_blocked", "goal_blocked", "bottleneck_blocked")
        or fr.get("outcomeType") in ("spawn_blocked", "goal_blocked", "bottleneck_blocked")
    ):
        return False
    if an.get("outcomeType") == "wipeout_no_bridge":
        return True
    if prog.get("stance") == "build_tricky_path":
        return True
    avoid_blob = " ".join(str(x).lower() for x in (prog.get("avoidPieces") or []))
    if any(k in avoid_blob for k in ("bomb", "blackhole", "black_hole", "炸弹", "黑洞")):
        return True
    # Early rounds or bridge-starved mid-gap: protect the lifeline unless explicitly in trap-hell demolition
    if an.get("outcomeType") != "wipeout_trap_hell" and (_mid_bridge_count(mp) < 2 or rnd <= 1):
        return True
    return False


def _bomb_endangers_bridge(x, y, mp):
    """Check if placing a Bomb at (x, y) threatens any bridge/platform or the critical mid-corridor."""
    try:
        bx, by = float(x), float(y)
    except (TypeError, ValueError):
        return True
    spawn = (mp or {}).get("spawn") or {"x": -29.0, "y": -9.0}
    goal = (mp or {}).get("goal") or {"x": 18.6, "y": -9.7}
    sx, sy = float(spawn.get("x", -29.0)), float(spawn.get("y", -9.0))
    gx, gy = float(goal.get("x", 18.6)), float(goal.get("y", -9.7))
    span = max(8.0, abs(gx - sx))
    # Critical mid-gap corridor (e.g. x in [-14, +4] on ROOFTOPS)
    mid_lo = min(-14.0, min(sx, gx) + span * 0.25)
    mid_hi = max(4.0, max(sx, gx) - span * 0.25)
    if mid_lo <= bx <= mid_hi and abs(by - (sy + gy) * 0.5) <= 8.0:
        return True
    # Within blast radius (5.0 units) of any existing platform/bridge piece
    for p in (mp or {}).get("pieces") or []:
        nm = str(p.get("name") or p.get("piece") or p.get("type") or "")
        if any(k in nm.lower() for k in _PLATFORM_HINTS):
            try:
                px, py = float(p.get("x", 0.0)), float(p.get("y", 0.0))
            except (TypeError, ValueError):
                continue
            if ((bx - px) ** 2 + (by - py) ** 2) ** 0.5 <= 5.0:
                return True
    return False


def _safe_bomb_discard_candidates(mp):
    """Generate harmless empty-edge coordinates far from mid-corridor bridges so forced bombs detonate safely."""
    spawn = (mp or {}).get("spawn") or {"x": -29.0, "y": -9.0}
    goal = (mp or {}).get("goal") or {"x": 18.6, "y": -9.7}
    sx, sy = float(spawn.get("x", -29.0)), float(spawn.get("y", -9.0))
    gx, gy = float(goal.get("x", 18.6)), float(goal.get("y", -9.7))
    spots = [
        (round(sx - 6.0, 1), round(sy + 7.0, 1)),
        (round(gx + 6.0, 1), round(gy + 7.0, 1)),
        (round(sx - 5.0, 1), round(sy + 10.0, 1)),
        (round(gx + 5.0, 1), round(gy + 10.0, 1)),
        (round((sx + gx) * 0.5, 1), round(max(sy, gy) + 12.0, 1)),
    ]
    return [pos for pos in spots if not _bomb_endangers_bridge(pos[0], pos[1], mp)]


def _in_corridor(x, y, mp):
    """Strict main corridor & real flight envelope: never behind spawn, never abyss below bridges."""
    spawn = (mp or {}).get("spawn") or {}
    goal = (mp or {}).get("goal") or {}
    if not all(isinstance(d.get(k), (int, float)) for d in (spawn, goal) for k in ("x", "y")):
        return True
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return False
    sx, sy = float(spawn["x"]), float(spawn["y"])
    gx, gy = float(goal["x"]), float(goal["y"])
    return (min(sx, gx) - 1.0 <= fx <= max(sx, gx) + 1.0) and (min(sy, gy) - 2.2 <= fy <= max(sy, gy) + 8.5)


_SPAWN_EXIT_BLOCKER_HINTS = (
    "one way", "oneway", "door", "solid wall", "wall", "l-girder", "l girder",
    "girder", "scaffold", "crate", "hay", "thwomp", "beehive", "barbed", "spike",
)
_ATTACHABLE_PIECE_HINTS = ("honey", "glue", "spike", "barbed", "coin")


def _is_attachable_piece(name):
    low = str(name or "").lower()
    return any(k in low for k in _ATTACHABLE_PIECE_HINTS)


def _is_bad_local_fallback_candidate(cand, mp, forensics=None):
    """Reject blatantly self-sabotaging local fallback spots (box-conflict / timeout fallback only):
    1) Low Flamethrower shooting downward / diagonally down into floor/abyss (rot=90/180 or dy < -0.2);
    2) Blocking pieces placed tightly inside spawn exit x in [spawn.x - 1, spawn.x + 6] at player height.
    """
    if not isinstance(cand, dict):
        return True
    piece = str(cand.get("piece") or "")
    low = piece.lower()
    try:
        cx, cy = float(cand.get("x")), float(cand.get("y"))
    except (TypeError, ValueError):
        return True
    rot = int(cand.get("rot", 0) or 0) % 360

    spawn = (mp or {}).get("spawn") or {}
    goal = (mp or {}).get("goal") or {}
    has_coords = all(isinstance(d.get(k), (int, float)) for d in (spawn, goal) for k in ("x", "y"))
    if not has_coords:
        return False
    sx, sy = float(spawn["x"]), float(spawn["y"])
    gx, gy = float(goal["x"]), float(goal["y"])
    direction = 1.0 if gx >= sx else -1.0
    floor_y = min(sy, gy)

    # 1) Low downward/diagonal-down Flamethrower (rot=90 down-left, rot=180 down-right) wastes fire into floor/abyss
    if "flamethrower" in low or "lighter" in low:
        shoots_down = rot in (90, 180)
        for eff in (cand.get("effects") or []):
            if isinstance(eff, dict) and isinstance(eff.get("direction"), (list, tuple)) and len(eff["direction"]) >= 2:
                try:
                    if float(eff["direction"][1]) < -0.2:
                        shoots_down = True
                    elif float(eff["direction"][1]) > 0.2:
                        shoots_down = False
                except (TypeError, ValueError):
                    pass
        if shoots_down and cy <= floor_y + 2.5:
            return True

    # 2) Spawn exit choke blockers: x in [spawn.x - 1, spawn.x + 6] (towards goal) at spawn elevation
    rel_x = (cx - sx) * direction
    if -1.0 <= rel_x <= 6.0 and cy <= sy + 4.5:
        fr = forensics if isinstance(forensics, dict) else {}
        if fr.get("spawnBlocked") and cand.get("forensicTag") == "escape_blockade" and cy >= sy + 2.5:
            return False
        if any(k in low for k in _SPAWN_EXIT_BLOCKER_HINTS):
            return True
        if "block" in low and rot in (90, 270):
            return True
    return False


def choose_local_candidate(contestant, candidates, box_items, mp, claimed_net_ids=None, rnd=1, program=None, last_analysis=None, forensics=None):
    """Pick a smart, engine-validated placement candidate for a local AI on any map.

    Respects Gundam Cockpit directives (`build_tricky_path`, `avoidPieces`),
    corridor bounds (never behind spawn or under bridges), anti-self-sabotage
    fallback guards (no low downward Flamethrower, no spawn-exit blockers), and
    `wipeout_no_bridge` protection so box-collision fallbacks never accidentally
    grab a Bomb/BlackHole and blow up the only mid-gap bridge.
    """
    claimed = set(claimed_net_ids or ())
    available_by_net = {item.get("netId"): item for item in (box_items or []) if item.get("netId") not in claimed}
    available_names = {item.get("name") for item in available_by_net.values()}
    usable = []
    for cand in candidates or []:
        net_id = cand.get("netId")
        if net_id is not None and net_id in available_by_net:
            usable.append(cand)
        elif net_id is None and cand.get("piece") in available_names:
            item = next((it for it in available_by_net.values() if it.get("name") == cand.get("piece")), None)
            if item:
                enriched = dict(cand, netId=item.get("netId"), slot=item.get("slot"))
                usable.append(enriched)
    if not usable:
        return None

    fr = forensics if isinstance(forensics, dict) else ((last_analysis or {}).get("forensics") if isinstance(last_analysis, dict) else None)
    forbid_destructive = _should_forbid_destructive(mp, program=program, last_analysis=last_analysis, rnd=rnd, forensics=fr)
    # Keep forced-bomb discard available if box ONLY contains bombs, otherwise strictly enforce corridor bounds!
    corridor_usable = [c for c in usable if _in_corridor(c.get("x"), c.get("y"), mp)]
    if corridor_usable:
        usable = corridor_usable
    elif not (forbid_destructive and all(_is_destructive_piece(c.get("piece")) for c in usable)):
        # All remaining candidates are behind spawn or under bridges -> refuse junk placement
        return None

    # Strictly filter out low downward Flamethrowers and spawn-exit blockers in local fallback!
    usable = [c for c in usable if not _is_bad_local_fallback_candidate(c, mp, forensics=fr)]
    if not usable:
        return None
    if forbid_destructive:
        non_destructive = [c for c in usable if not _is_destructive_piece(c.get("piece"))]
        if non_destructive:
            usable = non_destructive
        else:
            # Box ONLY has bombs/blackholes left: filter out any bomb spot that endangers bridges
            safe_only = [c for c in usable if not (_is_bomb_piece(c.get("piece")) and _bomb_endangers_bridge(c.get("x"), c.get("y"), mp))]
            if safe_only:
                usable = safe_only
            else:
                # Force harmless edge discard if only bombs remain and every suggested spot threatens a bridge
                first_bomb = next((c for c in usable if _is_bomb_piece(c.get("piece"))), None)
                discard_spots = _safe_bomb_discard_candidates(mp)
                if first_bomb and discard_spots:
                    dx, dy = discard_spots[0]
                    return {
                        "action": "place",
                        "piece": first_bomb["piece"],
                        "netId": first_bomb.get("netId"),
                        "slot": first_bomb.get("slot"),
                        "x": dx,
                        "y": dy,
                        "rot": 0,
                        "plan": "缺桥禁炸：把多余拆除炸弹丢到空旷边缘安全空爆！",
                    }
                return None

    spawn = (mp or {}).get("spawn") or {"x": -20.0, "y": -5.0}
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    sx, sy = float(spawn.get("x", -20.0)), float(spawn.get("y", -5.0))
    gx, gy = float(goal.get("x", 15.0)), float(goal.get("y", 5.0))
    span_x = max(1.0, abs(gx - sx))
    want_bridge = forbid_destructive or rnd <= 2 or (contestant.get("player", 1) % 2 == 1)
    pref_kws = [str(k).lower() for k in ((program or {}).get("preferredPieces") or [])]
    avoid_kws = [str(k).lower() for k in ((program or {}).get("avoidPieces") or [])]

    scored = []
    for cand in usable:
        piece = str(cand.get("piece") or "")
        low = piece.lower()
        cx, cy = float(cand.get("x", 0.0)), float(cand.get("y", 0.0))
        score = 0.0
        # Prefer placements between spawn and goal rather than far behind spawn.
        min_x, max_x = min(sx, gx), max(sx, gx)
        if min_x - 1.5 <= cx <= max_x + 1.5:
            score += 3.0
        dist_spawn = abs(cx - sx) + abs(cy - sy)
        if dist_spawn < 2.2:
            score -= 2.5
        progress = (cx - sx) / (gx - sx) if abs(gx - sx) > 0.5 else 0.5
        if 0.15 <= progress <= 0.85:
            score += 2.0
        is_platform = any(k in low for k in _PLATFORM_HINTS)
        is_trap = any(k in low for k in ("spike", "saw", "barb", "crossbow", "black", "flame", "hockey", "wrecking", "arrow", "punch", "plant", "spring", "fan"))
        is_bomb = _is_bomb_piece(piece)
        if want_bridge and (_is_bridge_piece(piece) or is_platform):
            score += 5.5 if forbid_destructive else 2.5
        elif not want_bridge and is_trap:
            score += 2.2
        if is_bomb:
            if forbid_destructive:
                score -= 12.0
            elif (last_analysis or {}).get("outcomeType") == "wipeout_trap_hell":
                score += 3.5
            elif rnd >= 3:
                score += 0.4
        if any(k in low for k in pref_kws):
            score += 2.8
        if any(k in low for k in avoid_kws):
            score -= 5.0
        # Small deterministic-yet-varied spread so AIs don't all target the same tile.
        score += random.uniform(0.0, 1.2)
        # Keep elevation reasonably close to the spawn-goal corridor.
        corridor_y = sy + (gy - sy) * max(0.0, min(1.0, progress))
        if abs(cy - corridor_y) <= max(4.0, span_x * 0.25):
            score += 1.2
        scored.append((score, cand))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    top_pool = [c for _, c in scored[:min(2 if forbid_destructive else 3, len(scored))]]
    chosen = random.choice(top_pool)
    return {
        "action": "place",
        "piece": chosen["piece"],
        "netId": chosen.get("netId"),
        "slot": chosen.get("slot"),
        "x": chosen["x"],
        "y": chosen["y"],
        "rot": int(chosen.get("rot", 0)),
        "plan": "我把 %s 放到合适的位置！" % knowledge.describe({"name": chosen["piece"]})["label"],
    }


def _check_stop(arena):
    if arena.STOP.is_set():
        raise arena.MatchStopped()
    while arena.PAUSE.is_set() and not arena.STOP.is_set():
        with arena.LOCK:
            arena.STATE["statusText"] = "已暂停"
        time.sleep(0.2)
    if arena.STOP.is_set():
        raise arena.MatchStopped()


def _record_fast_latency(arena, contestant, ms):
    """Accumulate decision latency & call count into USAGE and player card state (for MCP / Jev)."""
    cid = contestant.get("id") or ("p%s" % contestant.get("player"))
    row = arena.USAGE.setdefault(cid, {"prompt": 0, "completion": 0, "calls": 0, "ms": 0})
    row["calls"] += 1
    row["ms"] += max(0, int(ms or 0))
    arena.set_player(contestant["player"], calls=row["calls"], modelMs=row["ms"])
    return row["ms"]


def _decide_ai_placement(arena, contestant, box, mp, claimed_net_ids, rnd):
    """Produce a placement decision for one AI without mutating game state yet."""
    player = contestant["player"]
    if is_mcp(contestant):
        items = [it for it in (box.get("box") or []) if it.get("netId") not in claimed_net_ids]
        if not items:
            return {"action": "skip"}
        names = [it.get("name") for it in items]
        advice = arena.placement_advice(player)
        candidates = [c for c in advice.get("candidates", []) if c.get("piece") in names and c.get("netId") not in claimed_net_ids]
        timeout_sec = float((arena.CFG.get("mcp") or {}).get("agentTimeoutSec") or 90)
        mcp_cap = "CLI 战术思考" if seat_cli_enabled(contestant, arena.CFG) else "等待 MCP 指令"
        arena.set_player(player, status="THINKING", thought="%s 正在思考道具选择与过关策略…" % contestant["name"], actionCaption=mcp_cap)
        t0 = time.monotonic()
        decision = mcp_server.BRIDGE.wait_for_decision(
            arena, player, "place",
            {
                "round": rnd,
                "names": names,
                "held": None,
                "box": knowledge.offered(items),
                "candidates": candidates,
                "placementHints": candidates,
                "roundForensics": gundam_cockpit.COCKPIT.last_forensics(),
                "recentRoundsForensics": gundam_cockpit.COCKPIT.recent_forensics(5),
            },
            timeout_sec=timeout_sec,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if decision:
            _record_fast_latency(arena, contestant, elapsed_ms)
            return decision
        arena.log_event("%s（MCP）选物等待超时，改用备选落点" % contestant["name"])
        prog = gundam_cockpit.COCKPIT.get_program(player) if seat_cli_enabled(contestant, arena.CFG) else None
        last_an = gundam_cockpit.COCKPIT.last_analysis()
        return choose_local_candidate(contestant, candidates, items, mp, claimed_net_ids, rnd, program=prog, last_analysis=last_an) or {"action": "skip"}
    if is_jev(contestant):
        items = [it for it in (box.get("box") or []) if it.get("netId") not in claimed_net_ids]
        if not items:
            return {"action": "skip"}
        advice = arena.placement_advice(player)
        candidates = list(advice.get("candidates") or [])
        spawn = (mp or {}).get("spawn") or {}
        goal = (mp or {}).get("goal") or {}
        for item in candidates:
            if not item.get("where"):
                try:
                    cx, cy = float(item.get("x")), float(item.get("y"))
                    item["where"] = "出生点" + arena.grid_rel(cx, cy, spawn) + "；旗子" + arena.grid_rel(cx, cy, goal)
                except (TypeError, ValueError, AttributeError):
                    pass
        use_cli = seat_cli_enabled(contestant, arena.CFG)
        prog = gundam_cockpit.COCKPIT.get_program(player) if use_cli else None
        brief = gundam_cockpit.COCKPIT.build_tactical_brief(arena, player)
        last_an = gundam_cockpit.COCKPIT.last_analysis()
        if use_cli:
            pilot_label = (prog.get("pilotCli") if prog else None) or contestant.get("name") or ("P%d" % player)
            arena.set_player(player, status="THINKING", thought="%s 正在思考道具选择与过关策略…" % pilot_label, actionCaption="CLI 战术思考")
            cli_timeout = max(85.0, float((arena.CFG.get("mcp") or {}).get("agentTimeoutSec") or 90))
            chosen_cli = cli_pilots.decide_cli_placement(
                arena, contestant, candidates, items, mp, rnd,
                claimed_net_ids=claimed_net_ids, cfg=arena.CFG, brief=brief, timeout=cli_timeout,
            )
            if chosen_cli:
                ms = int(chosen_cli.get("latencyMs") or 0)
                _record_fast_latency(arena, contestant, ms)
                arena.set_player(player, status="PLACING", thought=chosen_cli.get("plan") or "CLI 已选定道具与策略！", actionCaption="CLI %.1fs" % (ms / 1000.0))
                return chosen_cli
            arena.log_event("%s（CLI）放置思考超时/异常，改用紧急兜底落点" % contestant["name"])
            fallback = choose_local_candidate(contestant, candidates, items, mp, claimed_net_ids, rnd, program=prog, last_analysis=last_an)
            if fallback:
                arena.set_player(player, status="PLACING", thought=fallback["plan"], actionCaption="CLI 兜底")
                return fallback
            return {"action": "skip"}
        pure_jev = contestant.get("cliEnabled") is False or contestant.get("cliPlacement") is False
        arena.set_player(
            player,
            status="THINKING",
            thought="纯 Jev 对照组原生多头瞬决中…" if pure_jev else "Jev 高达执行驾驶员策略中…",
            actionCaption="纯 Jev 瞬决" if pure_jev else "Jev 瞬决",
        )
        chosen = jev_gateway.choose_placement(contestant, candidates, items, mp, rnd, claimed_net_ids, cfg=arena.CFG, program=prog, brief=brief)
        if chosen:
            if chosen.get("emoji"):
                live_social.SOCIAL.send_emote(arena, player, emoji=chosen["emoji"], source="jev_place")
            ms = int(chosen.get("latencyMs") or 0)
            _record_fast_latency(arena, contestant, ms)
            arena.set_player(
                player,
                status="PLACING",
                thought=chosen.get("plan") or ("纯 Jev 已选定落点！" if pure_jev else "Jev 已选定落点！"),
                actionCaption=("纯 Jev %dms" % ms) if pure_jev else ("Jev %dms" % ms),
            )
            return chosen
        arena.log_event("%s（%s）网关暂不可达，改用本地候选落点" % (contestant["name"], "纯 Jev" if pure_jev else "Jev"))
        fallback = choose_local_candidate(contestant, candidates, items, mp, claimed_net_ids, rnd, program=prog, last_analysis=last_an)
        if fallback:
            arena.set_player(player, status="PLACING", thought=fallback["plan"], actionCaption="纯 Jev 兜底" if pure_jev else "本地兜底")
            return fallback
        return {"action": "skip"}
    if not arena.is_real(contestant):
        advice = arena.placement_advice(player)
        candidates = advice.get("candidates") or []
        prog = gundam_cockpit.COCKPIT.get_program(player)
        last_an = gundam_cockpit.COCKPIT.last_analysis()
        chosen = choose_local_candidate(contestant, candidates, box.get("box") or [], mp, claimed_net_ids, rnd, program=prog, last_analysis=last_an)
        if chosen:
            arena.set_player(player, status="PLACING", thought=chosen["plan"], actionCaption="准备选物")
            return chosen
        return {"action": "skip"}

    items = [it for it in (box.get("box") or []) if it.get("netId") not in claimed_net_ids]
    if not items:
        return {"action": "skip"}
    names = [it.get("name") for it in items]
    advice = arena.placement_advice(player)
    candidates = [c for c in advice.get("candidates", []) if c.get("piece") in names and c.get("netId") not in claimed_net_ids]
    placement_guidance.decorate(candidates, mp)
    spawn = (mp or {}).get("spawn") or {}
    goal = (mp or {}).get("goal") or {}
    for item in candidates:
        try:
            cx, cy = float(item.get("x")), float(item.get("y"))
            item["where"] = "出生点" + arena.grid_rel(cx, cy, spawn) + "；旗子" + arena.grid_rel(cx, cy, goal)
        except (TypeError, ValueError):
            pass
    view = arena.level_view()
    payload = {
        "persona": contestant.get("persona", ""),
        "mode": "simultaneous_coplay",
        "rules": {"boxItems": 1, "coplay": True},
        "map": arena.slim_map(mp),
        "mapReadback": arena.map_readback(mp),
        "spatialContext": placement_guidance.context(mp),
        "box": knowledge.offered(items),
        "heldPiece": None,
        "takenThisRound": [{"piece": item.get("piece"), "by": arena.name_of(item.get("player"))} for item in arena.ROUND_PLACED],
        "placementHints": candidates,
        "placementHintsNotes": advice.get("notes") or [],
        "obstacleGuide": knowledge.obstacles((mp or {}).get("pieces") or []),
        "screenshotinfo": view.get("info") or {},
        "memory": (arena.MEMORY.get(player) or {}).get("notes") or [],
        "party": arena.party_context(player),
        "output": {
            "plan": "给观众的一句简短打算",
            "intent": "bridge / boost / trap / setup",
            "target": "spawn_front / main_route / goal_approach / spawn_back",
            "action": "place 或 skip",
            "candidateId": "可选：placementHints.id",
            "piece": "自行选位置时填 box.name",
            "x": "世界坐标数字",
            "y": "世界坐标数字",
            "rot": "0/90/180/270",
        },
    }
    arena.set_player(player, status="READING", thought="正在挑选道具…", actionCaption="挑选道具中")
    reply = arena.ask_model(
        contestant,
        arena.PLACE_SYSTEM,
        json.dumps(payload, ensure_ascii=False),
        view.get("png"),
        lambda obj, names=names, candidates=candidates: actions.placement(obj, names, None, candidates),
    )
    if reply.get("ok"):
        return reply["obj"]
    # Fallback cleanly to a local valid candidate so one slow/failed model doesn't deadlock co-play.
    arena.log_event("%s 选物思考失败（%s），改用备选道具" % (contestant["name"], reply.get("error") or reply.get("kind")))
    prog = gundam_cockpit.COCKPIT.get_program(player)
    last_an = gundam_cockpit.COCKPIT.last_analysis()
    return choose_local_candidate(contestant, candidates, items, mp, claimed_net_ids, rnd, program=prog, last_analysis=last_an) or {"action": "skip"}


def _pick_from_box_locked(arena, contestant, decision, mp, claimed_net_ids, rnd, box_lock):
    """Claim one piece from the party box under a lock; if taken, re-pick safely from remaining items."""
    player = contestant["player"]
    prog = gundam_cockpit.COCKPIT.get_program(player) if seat_cli_enabled(contestant, arena.CFG) else None
    last_an = gundam_cockpit.COCKPIT.last_analysis()
    forbid_destructive = _should_forbid_destructive(mp, program=prog, last_analysis=last_an, rnd=rnd, forensics=gundam_cockpit.COCKPIT.last_forensics())
    with box_lock:
        if decision.get("action") == "skip":
            arena.game("/skip?player=%d" % player, timeout=10)
            arena.set_player(player, status="READY", thought="这一箱先跳过。", actionCaption="已跳过")
            arena.log_event("%s 跳过这一箱" % contestant["name"])
            return None

        box = arena.game("/box", timeout=5)
        held = arena.held_piece(box, player)
        if held:
            decision = dict(decision, piece=held)
            return decision

        if not box.get("open"):
            return None

        # Check if chosen item is still available; otherwise pick another remaining item safely.
        chosen = dict(decision)
        items = box.get("box") or []
        available = [it for it in items if it.get("netId") not in claimed_net_ids]
        match = next(
            (it for it in available if (chosen.get("netId") is not None and it.get("netId") == chosen.get("netId"))
             or (chosen.get("netId") is None and it.get("name") == chosen.get("piece"))),
            None,
        )
        if match is None:
            advice = arena.placement_advice(player)
            safe_avail = [it for it in available if not _is_destructive_piece(it.get("name"))] if forbid_destructive else available
            fallback = choose_local_candidate(
                contestant, advice.get("candidates") or [], safe_avail or available, mp, claimed_net_ids, rnd,
                program=prog, last_analysis=last_an,
            )
            if not fallback or (forbid_destructive and _is_destructive_piece(fallback.get("piece")) and safe_avail):
                # Never fall back to a bomb/blackhole when non-destructive items remain, or skip safely when only bombs exist
                arena.game("/skip?player=%d" % player, timeout=10)
                arena.set_player(player, status="READY", thought="想要的被抢走，剩余仅破坏件，跳过保桥！", actionCaption="禁炸跳过")
                arena.log_event("%s 抢箱撞车且剩余仅破坏件，主动跳过保桥" % contestant["name"])
                return None
            chosen = fallback
            match = next((it for it in available if it.get("netId") == chosen.get("netId")), None)
            if match is None and safe_avail:
                match = safe_avail[0]

        if match is not None:
            chosen["piece"] = match.get("name") or chosen.get("piece")
            chosen["netId"] = match.get("netId")
            chosen["slot"] = match.get("slot")

        label = knowledge.describe({"name": chosen["piece"]})["label"]
        query = {"player": player, "piece": chosen["piece"], "caption": contestant["name"] + "选择 · " + label}
        if chosen.get("netId") is not None:
            query["netId"] = chosen["netId"]
        if chosen.get("slot") is not None:
            query["slot"] = chosen["slot"]
        res = arena.game("/box/select?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote), timeout=15)
        if res.get("ok"):
            if chosen.get("netId") is not None:
                claimed_net_ids.add(chosen["netId"])
            arena.set_player(player, status="PLACING", selectedPiece=label, actionCaption="已抢 · " + label,
                             thought=arena.public_text(str(chosen.get("plan") or ("拿到 " + label + "，准备放置。")))[:120])
            arena.log_event("%s 从箱子里拿了 %s" % (contestant["name"], label))
            return chosen

        # Selection failed (e.g. human or another AI grabbed it right before us) — retry once with safe remaining items.
        box2 = arena.game("/box", timeout=5)
        avail2 = [it for it in (box2.get("box") or []) if it.get("netId") not in claimed_net_ids]
        safe_avail2 = [it for it in avail2 if not _is_destructive_piece(it.get("name"))] if forbid_destructive else avail2
        if safe_avail2:
            advice2 = arena.placement_advice(player)
            alt = choose_local_candidate(
                contestant, advice2.get("candidates") or [], safe_avail2, mp, claimed_net_ids, rnd,
                program=prog, last_analysis=last_an,
            )
            if alt and not (forbid_destructive and _is_destructive_piece(alt.get("piece"))):
                q2 = {"player": player, "piece": alt["piece"], "caption": contestant["name"] + "改选"}
                if alt.get("netId") is not None:
                    q2["netId"] = alt["netId"]
                if alt.get("slot") is not None:
                    q2["slot"] = alt["slot"]
                r2 = arena.game("/box/select?" + urllib.parse.urlencode(q2, quote_via=urllib.parse.quote), timeout=15)
                if r2.get("ok"):
                    if alt.get("netId") is not None:
                        claimed_net_ids.add(alt["netId"])
                    lbl2 = knowledge.describe({"name": alt["piece"]})["label"]
                    arena.set_player(player, status="PLACING", selectedPiece=lbl2, actionCaption="已抢 · " + lbl2)
                    arena.log_event("%s 改拿了 %s" % (contestant["name"], lbl2))
                    return alt

        arena.game("/skip?player=%d" % player, timeout=10)
        arena.set_player(player, status="READY", thought="没抢到合适道具，本箱跳过保桥。", actionCaption="已跳过")
        return None


def _place_held_piece(arena, contestant, decision, mp):
    """Place an AI's held piece onto the live map, protecting bridges from accidental bombs."""
    player = contestant["player"]
    piece = decision.get("piece")
    box = arena.game("/box", timeout=5)
    held = arena.held_piece(box, player)
    if held:
        piece = held
        decision = dict(decision, piece=held)
    elif not piece:
        return

    prog = gundam_cockpit.COCKPIT.get_program(player) if seat_cli_enabled(contestant, arena.CFG) else None
    last_an = gundam_cockpit.COCKPIT.last_analysis()
    last_fr = gundam_cockpit.COCKPIT.last_forensics()
    live_mp = mp
    try:
        fresh = arena.current_map({})
        if isinstance(fresh, dict) and fresh.get("pieces") is not None:
            live_mp = fresh
    except Exception:
        pass
    # Allow intentional strategic Bomb placements chosen directly by a CLI / MCP agent!
    # Only enforce empty-edge protection when a local fallback accidentally ended up holding a Bomb.
    is_intentional_cli_bomb = _is_bomb_piece(piece) and (
        decision.get("source") == "cli_llm" or is_mcp(contestant)
    )
    forbid_bomb_bridge = (not is_intentional_cli_bomb) and _is_bomb_piece(piece) and _should_forbid_destructive(
        live_mp, program=prog, last_analysis=last_an, rnd=int(arena.STATE.get("round") or 1), forensics=last_fr
    )

    attempts = []
    if forbid_bomb_bridge:
        # Force bomb away from bridges / mid-corridor so it harmlessly detonates at an empty edge
        if not _bomb_endangers_bridge(decision.get("x"), decision.get("y"), live_mp):
            attempts.append(decision)
        for dx, dy in _safe_bomb_discard_candidates(live_mp):
            attempts.append({"piece": piece, "x": dx, "y": dy, "rot": 0})
        arena.log_event("%s 手持拆除炸弹触发缺桥保护，改投空旷边缘安全空爆" % contestant["name"])
    else:
        # Avoid exact same-tile stacking with another player's piece placed moments earlier in the same round
        # (unless intentional Bomb or attachable like Spikes/Honey).
        same_tile_clash = False
        if not _is_bomb_piece(piece) and not _is_attachable_piece(piece):
            try:
                dx0, dy0 = float(decision.get("x")), float(decision.get("y"))
                for rp in (arena.ROUND_PLACED or []):
                    if rp.get("player") == player or _is_bomb_piece(rp.get("piece")):
                        continue
                    if abs(dx0 - float(rp.get("x", 999.0))) < 0.55 and abs(dy0 - float(rp.get("y", 999.0))) < 0.55:
                        same_tile_clash = True
                        break
            except (TypeError, ValueError):
                same_tile_clash = False
        if same_tile_clash:
            try:
                dx0, dy0 = float(decision["x"]), float(decision["y"])
                drot = int(decision.get("rot", 0))
                for ox, oy in ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0), (2.0, 0.0), (-2.0, 0.0)):
                    nx, ny = round(dx0 + ox, 2), round(dy0 + oy, 2)
                    if _in_corridor(nx, ny, live_mp) and not _is_bad_local_fallback_candidate(
                        {"piece": piece, "x": nx, "y": ny, "rot": drot}, live_mp, forensics=last_fr
                    ):
                        attempts.append({"piece": piece, "x": nx, "y": ny, "rot": drot})
            except (TypeError, ValueError):
                pass
            attempts.append(decision)
        else:
            attempts.append(decision)

    # Prepare fallback candidates in case human or another AI just took the exact tile.
    try:
        advice = arena.placement_advice(player)
        for cand in advice.get("candidates") or []:
            if cand.get("piece") == piece:
                if forbid_bomb_bridge and _bomb_endangers_bridge(cand.get("x"), cand.get("y"), live_mp):
                    continue
                if not forbid_bomb_bridge and not _in_corridor(cand.get("x"), cand.get("y"), live_mp):
                    continue
                if not forbid_bomb_bridge and _is_bad_local_fallback_candidate(cand, live_mp, forensics=last_fr):
                    continue
                attempts.append({
                    "piece": piece,
                    "x": cand.get("x"),
                    "y": cand.get("y"),
                    "rot": int(cand.get("rot", 0)),
                })
                if len(attempts) >= 8:
                    break
    except Exception:
        pass

    for choice in attempts:
        _check_stop(arena)
        st = arena.game("/state", timeout=5)
        if st.get("phase") == "PLAY":
            return
        me = next((p for p in st.get("players") or [] if p.get("num") == player), None)
        if me and me.get("placed"):
            return
        query = {
            "player": player,
            "piece": choice["piece"],
            "x": choice["x"],
            "y": choice["y"],
            "rot": int(choice.get("rot", 0)),
        }
        res = arena.game("/place?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote), timeout=20)
        if res.get("ok"):
            pos = res.get("pos") or [choice["x"], choice["y"]]
            px = pos[0] if isinstance(pos, list) and len(pos) >= 2 else choice["x"]
            py = pos[1] if isinstance(pos, list) and len(pos) >= 2 else choice["y"]
            arena.remember_place(player, piece, px, py, int(choice.get("rot", 0)))
            arena.MEMORY.setdefault(player, {"placed": [], "notes": [], "ranks": []})["placed"].append(piece)
            label = knowledge.describe({"name": piece})["label"]
            arena.set_player(player, status="READY", actionCaption="已放 · " + label, thought="已放好 %s，准备开跑！" % label)
            arena.log_event("%s 放下 %s @ %s" % (contestant["name"], piece, res.get("pos")))
            if arena.RECORDER:
                arena.RECORDER.event("place", player=player, name=contestant["name"], color=contestant.get("color", "#ffffff"), piece=label, pos=[px, py])
            low = str(piece or "").lower()
            ev_kind = "trap_placed" if any(k in low for k in ("spike", "saw", "barb", "crossbow", "black", "flame", "hockey", "wrecking", "arrow", "punch", "plant", "bomb")) else "bridge_placed"
            live_social.SOCIAL.on_battle_event(arena, ev_kind, actor_player=player, detail={"piece": label, "x": px, "y": py})
            return

    arena.game("/skip?player=%d" % player, timeout=10)
    arena.set_player(player, status="READY", thought="没找到空位，先跳过。", actionCaption="已跳过")
    arena.log_event("%s 未找到可放置空位，跳过" % contestant["name"])


def _plan_sim_run_for_ai(arena, contestant, mp, view, spawn_points, prev_feedback, rnd=1):
    """Build simultaneous run plan for one AI after ALL pieces have been placed on the map."""
    p = contestant["player"]
    default_style = style_for(contestant)
    if is_mcp(contestant):
        timeout_sec = max(85.0, float((arena.CFG.get("mcp") or {}).get("agentTimeoutSec") or 90))
        mcp_rcap = "CLI 重规划" if seat_cli_enabled(contestant, arena.CFG) else "MCP 重规划"
        arena.set_player(p, status="THINKING", thought="%s 正在观察全图新道具，重新规划过关路线…" % contestant["name"], actionCaption=mcp_rcap)
        t0 = time.monotonic()
        decision = mcp_server.BRIDGE.wait_for_decision(
            arena, p, "run",
            {
                "round": int(rnd),
                "spawn": spawn_points.get(p),
                "goal": (mp or {}).get("goal"),
                "lastRound": prev_feedback.get(p),
                "roundForensics": gundam_cockpit.COCKPIT.last_forensics(),
                "recentRoundsForensics": gundam_cockpit.COCKPIT.recent_forensics(5),
                "placedThisRound": [
                    {"player": it.get("player"), "piece": it.get("piece"), "x": it.get("x"), "y": it.get("y"), "rot": it.get("rot", 0)}
                    for it in (arena.ROUND_PLACED or [])[-8:]
                ],
            },
            timeout_sec=timeout_sec,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        if decision:
            _record_fast_latency(arena, contestant, elapsed_ms)
            mcp_segs = actions.sanitize_segments(decision.get("segments")) if seat_cli_enabled(contestant, arena.CFG) else []
            mcp_wps = list(decision.get("waypoints") or [])
            if len(mcp_wps) < 2:
                # Fly-by-Wire floor guarantee: MCP seats NEVER fall back with empty waypoints!
                mcp_wps = jev_gateway.build_baseline_waypoints(mp, spawn=spawn_points.get(p))
            cap = ("MCP %.1fs·%d段" % (elapsed_ms / 1000.0, len(mcp_segs))) if mcp_segs else ("MCP %.1fs" % (elapsed_ms / 1000.0) if elapsed_ms >= 1500 else ("MCP %dms" % elapsed_ms))
            arena.set_player(p, status="READY", thought=arena.public_text(str(decision.get("plan") or "MCP 重规划路线已提交！"))[:120], actionCaption=cap)
            return {
                "player": p,
                "mode": "hybrid",
                "style": decision.get("style") or default_style,
                "waypoints": mcp_wps,
                "steps": decision.get("steps") or [],
                "segments": mcp_segs,
            }
        arena.log_event("%s（MCP）路线重规划超时，由实时驾驶接管" % contestant["name"])
        fallback_wps = jev_gateway.build_baseline_waypoints(mp, spawn=spawn_points.get(p))
        return {"player": p, "mode": "pilot", "style": default_style, "waypoints": fallback_wps, "steps": [], "segments": []}
    if is_jev(contestant):
        use_cli = seat_cli_enabled(contestant, arena.CFG)
        prog = gundam_cockpit.COCKPIT.get_program(p) if use_cli else None
        brief = gundam_cockpit.COCKPIT.build_tactical_brief(arena, p)
        cli_replan = None
        cli_segments = []
        if use_cli:
            pilot_label = (prog.get("pilotCli") if prog else None) or contestant.get("name") or ("P%d" % p)
            arena.set_player(p, status="THINKING", thought="%s 正在观察全图新道具，重新规划过关路线…" % pilot_label, actionCaption="CLI 重规划")
            replan_timeout = max(85.0, float((arena.CFG.get("mcp") or {}).get("agentTimeoutSec") or 95) - 5.0)
            cli_replan = cli_pilots.decide_cli_run_plan(
                arena, contestant, mp, rnd,
                spawn_pos=spawn_points.get(p),
                prev_feedback=prev_feedback.get(p),
                cfg=arena.CFG,
                brief=brief,
                placed_this_round=arena.ROUND_PLACED,
                timeout=replan_timeout,
            )
            if cli_replan and cli_replan.get("ok"):
                prog = gundam_cockpit.COCKPIT.get_program(p) or cli_replan.get("program") or prog
                cli_segments = actions.sanitize_segments(cli_replan.get("segments"))
                arena.log_event(
                    "%s（CLI 重规划 %.1fs）路线=%s/%s seg=%d | %s"
                    % (
                        contestant["name"],
                        float(cli_replan.get("latencyMs") or 0) / 1000.0,
                        (prog or {}).get("routeBias", "piece_bridge"),
                        (prog or {}).get("runStyle", "normal"),
                        len(cli_segments),
                        cli_replan.get("plan", ""),
                    )
                )
        pure_jev = (not use_cli) and (contestant.get("cliEnabled") is False or contestant.get("cliPlacement") is False)
        # Strictly enforce segments=[] for P4 pure-Jev control group!
        active_segments = cli_segments if use_cli else []
        arena.set_player(
            p,
            status="THINKING",
            thought="纯 Jev 对照组原生路线计算中…" if pure_jev else ("CLI %d段闭环路线已生成，补充兜底路点…" % len(active_segments) if active_segments else "Jev 高达按最新全图与朝向生成路线…"),
            actionCaption="纯 Jev 路线" if pure_jev else ("CLI %d段" % len(active_segments) if active_segments else "Jev 路线"),
        )
        plan = jev_gateway.choose_run_plan(contestant, mp, spawn_points.get(p), prev_feedback.get(p), cfg=arena.CFG, program=prog, brief=brief)
        if plan or active_segments:
            if plan and plan.get("emoji"):
                live_social.SOCIAL.send_emote(arena, p, emoji=plan["emoji"], source="jev_run")
            ms = int((plan or {}).get("latencyMs") or 0)
            _record_fast_latency(arena, contestant, ms)
            if cli_replan and cli_replan.get("ok"):
                cli_s = float(cli_replan.get("latencyMs") or 0) / 1000.0
                cap = ("CLI %.1fs·%d段" % (cli_s, len(active_segments))) if active_segments else ("CLI %.1fs→Jev" % cli_s)
                thought_txt = cli_replan.get("plan") or (plan or {}).get("plan") or "重规划完成！"
            elif pure_jev:
                cap = "纯 Jev %dms" % ms
                thought_txt = (plan or {}).get("plan") or "纯 Jev 原生路线已就绪！"
            else:
                cap = "Jev %dms" % ms
                thought_txt = (plan or {}).get("plan") or "Jev 路线已就绪！"
            arena.set_player(p, status="READY", thought=thought_txt[:120], actionCaption=cap)
            plan_wps = list((plan or {}).get("waypoints") or [])
            if len(plan_wps) < 2:
                plan_wps = jev_gateway.build_baseline_waypoints(mp, spawn=spawn_points.get(p), program=prog)
            return {
                "player": p,
                "mode": "hybrid",
                "style": (prog or {}).get("runStyle") if active_segments and (prog or {}).get("runStyle") in ("normal", "aggressive", "careful") else ((plan or {}).get("style") or default_style),
                "waypoints": plan_wps,
                "steps": [],
                "segments": active_segments,
            }
        arena.log_event("%s（%s）路线网关暂不可达，切换实时驾驶" % (contestant["name"], "纯 Jev" if pure_jev else "Jev"))
        fallback_wps = jev_gateway.build_baseline_waypoints(mp, spawn=spawn_points.get(p))
        return {"player": p, "mode": "pilot", "style": default_style, "waypoints": fallback_wps, "steps": [], "segments": []}
    if not arena.is_real(contestant):
        return {"player": p, "mode": "pilot", "style": default_style, "waypoints": [], "steps": []}

    payload = {
        "mode": "simultaneous_coplay",
        "persona": contestant.get("persona", ""),
        "spawn": spawn_points.get(p),
        "goal": (mp or {}).get("goal"),
        "body": (mp or {}).get("body"),
        "map": arena.slim_map(mp),
        "mapReadback": arena.map_readback(mp, spawn_points.get(p)),
        "obstacleGuide": knowledge.obstacles((mp or {}).get("pieces") or []),
        "placedBy": [
            {"by": arena.name_of(item["player"]), "piece": knowledge.describe({"name": item["piece"]})["label"], "x": item["x"], "y": item["y"]}
            for item in arena.ROUND_PLACED[-12:]
        ],
        "lastRound": prev_feedback.get(p),
        "history": ((arena.MEMORY.get(p) or {}).get("notes") or [])[-6:],
        "party": arena.party_context(p),
        "screenshotinfo": view.get("info") or {},
        "output": {
            "plan": "给观众的一句简短打算（12~28字）",
            "action": "run",
            "waypoints": [["世界坐标x", "世界坐标y"]],
            "style": "normal / aggressive / careful",
        },
    }
    arena.set_player(p, status="THINKING", thought="正在规划同场跑图路线…", actionCaption="规划路线中")
    reply = arena.ask_model(
        contestant,
        SIM_RUN_SYSTEM,
        json.dumps(payload, ensure_ascii=False),
        view.get("png"),
        actions.sim_run,
    )
    if reply.get("ok"):
        obj = reply["obj"]
        arena.set_player(p, status="READY", thought=arena.public_text(str(obj.get("plan") or "路线已就绪，准备起跑！"))[:120], actionCaption="路线已就绪")
        return {
            "player": p,
            "mode": "hybrid",
            "style": obj.get("style") or default_style,
            "waypoints": obj.get("waypoints") or [],
            "steps": obj.get("steps") or [],
        }

    arena.log_event("%s 路线规划失败（%s），本轮由实时驾驶托管" % (contestant["name"], reply.get("error") or reply.get("kind")))
    arena.set_player(p, status="READY", thought="改用实时应变驾驶直接开冲！", actionCaption="实时驾驶")
    return {"player": p, "mode": "pilot", "style": default_style, "waypoints": [], "steps": []}


def _update_waiting_banner(arena, rnd, action_label, pending_contestants, push_sim_banner=False):
    """Update HUD statusText, activePlayer, and optional Unity simBanner so viewers always see who is still thinking."""
    names = [str(c.get("name") or ("P%s" % c.get("player"))) for c in (pending_contestants or [])]
    if names:
        who = "、".join(names)
        status_msg = "第 %d 轮 · 等待%s: %s" % (int(rnd), action_label, who)
        banner_msg = "等待%s: %s" % (action_label, who)
        first_p = int(pending_contestants[0].get("player") or 0)
    else:
        status_msg = "第 %d 轮 · 全员%s已就绪！" % (int(rnd), action_label)
        banner_msg = "全员%s完成，准备就绪！" % action_label
        first_p = 0
    with arena.LOCK:
        arena.STATE["statusText"] = status_msg
        if first_p > 0:
            arena.STATE["activePlayer"] = first_p
        if hasattr(arena, "HUD_DIRTY") and arena.HUD_DIRTY is not None:
            arena.HUD_DIRTY.set()
    if hasattr(arena, "push_hud"):
        try:
            arena.push_hud()
        except Exception:
            pass
    if push_sim_banner:
        try:
            arena.game("/arena/sim/config", method="POST", body={"banner": banner_msg}, timeout=3)
        except Exception:
            pass


def _sync_roster_names(arena, roster):
    """Refresh mutable roster entries with any live claim_seat / renameSeat updates."""
    for c in roster or ():
        live = arena.name_of(c["player"])
        if live:
            c["name"] = live


def _extract_end_pos(row):
    end = row.get("end")
    if isinstance(end, (list, tuple)) and len(end) >= 2:
        try:
            return [round(float(end[0]), 2), round(float(end[1]), 2)]
        except (TypeError, ValueError):
            pass
    samples = row.get("samples") or []
    if samples and isinstance(samples[-1], (list, tuple)) and len(samples[-1]) >= 3:
        try:
            return [round(float(samples[-1][1]), 2), round(float(samples[-1][2]), 2)]
        except (TypeError, ValueError):
            pass
    return None


def run_simultaneous_round(arena, rnd, scores, roster, prev_feedback=None):
    """Run one full simultaneous co-play round (PLACE together -> PLAY together -> native score sync)."""
    prev_feedback = prev_feedback if prev_feedback is not None else {}
    _sync_roster_names(arena, roster)
    arena.FORFEIT.clear()
    humans = [c for c in roster if is_human(c)]
    ais = [c for c in roster if not is_human(c) and c["player"] not in arena.KICKED]
    real_ais = [c for c in ais if arena.is_real(c) or is_mcp(c) or is_jev(c)]

    for c in roster:
        if is_human(c):
            arena.set_player(c["player"], roundScore=0, attempts=1, maxAttempts=1, selectedPiece="",
                             actionCaption="等待你选道具", status="HUMAN_PLACING", thought="轮到你从箱子选道具并放到地图上！")
        else:
            arena.set_player(c["player"], roundScore=0, attempts=1, maxAttempts=1, selectedPiece="",
                             actionCaption="", status="KICKED" if c["player"] in arena.KICKED else "IDLE")

    with arena.LOCK:
        arena.STATE["round"] = rnd
        arena.STATE["phase"] = "PLACE"
        arena.STATE["subphase"] = "coplay_place"
        arena.STATE["headline"] = "同场放置" if humans else "多 AI 同场放置"
        arena.STATE["statusText"] = "第 %d 轮 · 大家一起选道具并放置" % rnd
        arena.STATE["activePlayer"] = humans[0]["player"] if humans else 0
        arena.STATE["cue"] = None
    if hasattr(arena, "push_hud"):
        arena.push_hud()

    arena.log_event("第 %d 轮开始（同场共玩 · %d 人上场）" % (rnd, len(roster)))
    if arena.RECORDER:
        arena.RECORDER.event("round_start", round=rnd, label="第 %d 轮 · %s" % (rnd, "人机同场共玩" if humans else "多 AI 同场混战"))
    arena.ROUND_VIEW["png"] = None
    arena.ROUND_VIEW["info"] = None
    started = time.time()

    # Wait for PLACE + box open (or PLAY/SUDDENDEATH/END directly)
    ready = None
    for _ in range(125):
        _check_stop(arena)
        st = arena.game("/state", timeout=5)
        scene = st.get("scene") or ""
        ph = st.get("phase")
        if ph == "PLAY":
            ready = st
            break
        if ph == "END" or scene in ("TreeHouseLobby", "MainMenu"):
            return [], True
        if ph == "SUDDENDEATH":
            arena.log_event("进入平分加赛（Sudden Death），等待决出胜负")
            ready = st
            break
        box = arena.game("/box", timeout=5)
        if ph == "PLACE" and box.get("open"):
            ready = st
            break
        time.sleep(0.2)
    if ready is None:
        raise RuntimeError("box did not open")
    if ready.get("phase") == "SUDDENDEATH":
        sd_deadline = time.time() + 70
        while time.time() < sd_deadline:
            _check_stop(arena)
            st_sd = arena.game("/state", timeout=5)
            if st_sd.get("phase") in ("END", "NONE") or (st_sd.get("scene") or "") in ("TreeHouseLobby", "MainMenu"):
                return [], True
            if st_sd.get("phase") == "PLACE":
                break
            time.sleep(0.4)
        else:
            return [], True

    mp = arena.current_map({})
    arena.level_view()
    box_lock = threading.Lock()
    answered_box_sig = None

    # ---- PLACE phase loop (supports single & double party boxes) ----
    for _ in range(1200):
        _check_stop(arena)
        if arena.round_over_budget(started):
            arena.log_event("本轮放置超时，未放完的 AI 自动跳过")
            for c in ais:
                try:
                    arena.game("/skip?player=%d" % c["player"], timeout=5)
                except Exception:
                    pass
            break
        st = arena.game("/state", timeout=5)
        phase = st.get("phase")
        if phase == "PLAY":
            break
        if phase == "END":
            return [], True
        if phase != "PLACE":
            time.sleep(0.25)
            continue

        box = arena.game("/box", timeout=5)
        if box.get("open") and (box.get("box") or []):
            sig = (box.get("boxesLeft"), tuple((it.get("slot"), it.get("name")) for it in (box.get("box") or [])))
            if sig != answered_box_sig:
                answered_box_sig = sig
                mp = arena.current_map(mp)
                arena.level_view(force=True)
                claimed_net_ids = set()
                unplaced_ais = []
                for c in ais:
                    me = next((p for p in (st.get("players") or []) if p.get("num") == c["player"]), None)
                    if not (me and me.get("placed")):
                        unplaced_ais.append(c)

                picked_by_ai = []
                if unplaced_ais:
                    decisions = {}
                    wait_started = arena.RECORDER.stamp() if arena.RECORDER else 0
                    try:
                        if len(unplaced_ais) > 1 and any(arena.is_real(c) or is_mcp(c) or is_jev(c) for c in unplaced_ais):
                            pending_place = list(unplaced_ais)
                            _update_waiting_banner(arena, rnd, "选道具", pending_place, push_sim_banner=False)
                            with concurrent.futures.ThreadPoolExecutor(max_workers=len(unplaced_ais)) as pool:
                                futs = {
                                    pool.submit(_decide_ai_placement, arena, c, copy.deepcopy(box), mp, set(claimed_net_ids), rnd): c
                                    for c in unplaced_ais
                                }
                                for fut in concurrent.futures.as_completed(futs):
                                    c = futs[fut]
                                    try:
                                        decisions[c["player"]] = fut.result()
                                    except arena.MatchStopped:
                                        raise
                                    except Exception as ex:
                                        arena.log_event("%s 选物出错：%s" % (c["name"], ex))
                                        decisions[c["player"]] = {"action": "skip"}
                                    finally:
                                        pending_place = [x for x in pending_place if x["player"] != c["player"]]
                                        _update_waiting_banner(arena, rnd, "选道具", pending_place, push_sim_banner=False)
                        else:
                            for c in unplaced_ais:
                                decisions[c["player"]] = _decide_ai_placement(arena, c, box, mp, claimed_net_ids, rnd)
                    finally:
                        if arena.RECORDER:
                            arena.RECORDER.waited(wait_started)

                    for c in unplaced_ais:
                        _check_stop(arena)
                        _sync_roster_names(arena, roster)
                        picked = _pick_from_box_locked(arena, c, decisions.get(c["player"]) or {"action": "skip"}, mp, claimed_net_ids, rnd, box_lock)
                        if picked:
                            picked_by_ai.append((c, picked))

                # Wait for human player(s) to pick from the box so the box closes naturally.
                if humans and picked_by_ai:
                    for h in humans:
                        arena.set_player(h["player"], status="HUMAN_PLACING", actionCaption="等你挑道具", thought="AI 已选好，轮到你从箱子挑道具！")
                    with arena.LOCK:
                        arena.STATE["activePlayer"] = humans[0]["player"]
                        arena.STATE["statusText"] = "第 %d 轮 · AI 已选好，等你从箱子挑道具…" % rnd
                    if hasattr(arena, "push_hud"):
                        arena.push_hud()
                    for _w in range(600):
                        _check_stop(arena)
                        st_wait = arena.game("/state", timeout=5)
                        if st_wait.get("phase") == "PLAY":
                            break
                        b_wait = arena.game("/box", timeout=5)
                        if not b_wait.get("open"):
                            break
                        time.sleep(0.25)

                # Now place all AIs' held pieces onto the map while human places theirs.
                if picked_by_ai:
                    with arena.LOCK:
                        arena.STATE["statusText"] = "第 %d 轮 · 正在同场布置机关…" % rnd
                    if hasattr(arena, "push_hud"):
                        arena.push_hud()
                    for c, picked in picked_by_ai:
                        _check_stop(arena)
                        _place_held_piece(arena, c, picked, arena.current_map(mp))

                if humans:
                    for h in humans:
                        arena.set_player(h["player"], status="HUMAN_PLACING", actionCaption="等你放道具", thought="AI 已摆好，等你放下道具开跑！")
                    with arena.LOCK:
                        arena.STATE["activePlayer"] = humans[0]["player"]
                        arena.STATE["statusText"] = "第 %d 轮 · AI 已摆好，等你放下道具开跑！" % rnd
                    if hasattr(arena, "push_hud"):
                        arena.push_hud()
        else:
            if arena.everyone_done(st):
                time.sleep(0.25)
            else:
                time.sleep(0.25)

    # ---- PLAY phase: simultaneous race ----
    try:
        arena.game("/arena/sim/config", method="POST", body={"needsPlan": bool(real_ais)}, timeout=5)
    except Exception:
        pass

    with arena.LOCK:
        arena.STATE["phase"] = "PLAY"
        arena.STATE["subphase"] = "coplay_play"
        arena.STATE["headline"] = "同场竞速！" if humans else "多 AI 同屏混战！"
        arena.STATE["statusText"] = "第 %d 轮 · 准备起跑" % rnd

    sim = {}
    deadline = time.time() + 40
    while time.time() < deadline:
        _check_stop(arena)
        sim = arena.game("/arena/sim/status", timeout=5)
        if sim.get("waitingForPlan") or sim.get("running") or sim.get("finished"):
            break
        st_check = arena.game("/state", timeout=5)
        if st_check.get("phase") == "END":
            return [], True
        time.sleep(0.2)

    # Let any final placement / bomb blast settle before reading the finalized map for post-place re-planning.
    if any(_is_bomb_piece(it.get("piece")) for it in (arena.ROUND_PLACED or [])):
        time.sleep(0.35)
    mp = arena.current_map(mp)
    view = arena.level_view(force=True)
    spawn_points = {s["player"]: [s["x"], s["y"]] for s in (sim.get("spawns") or [])}

    # Post-placement re-planning pass: all 4 seats inspect the finalized map (with all new pieces + orientations) in parallel while world is paused.
    if sim.get("waitingForPlan"):
        cli_count = sum(1 for c in real_ais if seat_cli_enabled(c, arena.CFG))
        replan_msg = (
            "第 %d 轮 · 全图道具落定，%d 家 CLI 重新规划过关路线…" % (rnd, cli_count)
            if cli_count > 0
            else "第 %d 轮 · %d 位 AI 正在并行规划路线…" % (rnd, len(real_ais))
        )
        with arena.LOCK:
            arena.STATE["statusText"] = replan_msg
        try:
            arena.game("/arena/sim/config", method="POST",
                       body={"banner": "全图道具已摆好，AI 正在重新规划路线…" if cli_placement_enabled(arena.CFG) else ("AI 选手并行规划路线中（共 %d 位）…" % len(real_ais))}, timeout=5)
        except Exception:
            pass
        plans = []
        wait_started = arena.RECORDER.stamp() if arena.RECORDER else None
        try:
            if ais:
                pending_replan = list(ais)
                _update_waiting_banner(arena, rnd, "重规划", pending_replan, push_sim_banner=True)
                with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(ais))) as pool:
                    futs = {
                        pool.submit(_plan_sim_run_for_ai, arena, c, mp, view, spawn_points, prev_feedback, rnd): c
                        for c in ais
                    }
                    for fut in concurrent.futures.as_completed(futs):
                        c = futs[fut]
                        try:
                            plans.append(fut.result())
                        except arena.MatchStopped:
                            raise
                        except Exception as ex:
                            arena.log_event("%s 规划异常：%s，切换实时驾驶" % (c["name"], ex))
                            plans.append({"player": c["player"], "mode": "pilot", "style": style_for(c), "waypoints": [], "steps": []})
                        finally:
                            pending_replan = [x for x in pending_replan if x["player"] != c["player"]]
                            _update_waiting_banner(arena, rnd, "重规划", pending_replan, push_sim_banner=True)
        finally:
            if arena.RECORDER and wait_started is not None:
                arena.RECORDER.waited(wait_started)
        arena.game("/arena/sim/start", method="POST", body={"plans": plans, "countdown": 1.0 if humans else 0.0}, timeout=10)
    elif ais:
        # Even if started immediately (local AIs only), submit style presets cleanly.
        local_plans = [{"player": c["player"], "mode": "pilot", "style": style_for(c), "waypoints": [], "steps": []} for c in ais]
        try:
            arena.game("/arena/sim/start", method="POST", body={"plans": local_plans, "countdown": 0.0}, timeout=5)
        except Exception:
            pass

    for c in roster:
        if is_human(c):
            arena.set_player(c["player"], status="HUMAN_RUNNING", actionCaption="玩家操盘中", thought="冲向终点！")
        elif c["player"] not in arena.KICKED:
            arena.set_player(c["player"], status="RUNNING", actionCaption="同场竞速中")
    with arena.LOCK:
        arena.STATE["activePlayer"] = humans[0]["player"] if humans else 0
        arena.STATE["statusText"] = "第 %d 轮 · 全员同场跑图中！" % rnd
    arena.push_hud()
    live_social.SOCIAL.on_battle_event(arena, "race_start", actor_player=0, detail={"round": rnd, "players": len(roster)}, scores=scores, roster=roster)

    reported = set()
    mid_lead_announced = False
    goal_pos = (mp or {}).get("goal") or {}
    goal_x = float(goal_pos.get("x", 15.0)) if isinstance(goal_pos, dict) else 15.0
    race_deadline = time.time() + 90
    while time.time() < race_deadline:
        _check_stop(arena)
        sim = arena.game("/arena/sim/status", timeout=5)
        st = arena.game("/state", timeout=5)
        if not mid_lead_announced and float(sim.get("elapsed") or 0) >= 1.5:
            alive_rows = [r for r in (sim.get("players") or []) if not r.get("done") and isinstance(r.get("pos"), list) and len(r["pos"]) >= 2]
            if len(alive_rows) >= 2:
                alive_rows.sort(key=lambda r: abs(goal_x - float(r["pos"][0])))
                leader = alive_rows[0]
                runner_up = alive_rows[1]
                if abs(goal_x - float(runner_up["pos"][0])) - abs(goal_x - float(leader["pos"][0])) >= 4.0:
                    mid_lead_announced = True
                    live_social.SOCIAL.on_battle_event(arena, "race_mid_lead", actor_player=leader.get("player", 0),
                                                       detail={"leadGap": round(abs(goal_x - float(runner_up["pos"][0])) - abs(goal_x - float(leader["pos"][0])), 1)},
                                                       scores=scores, roster=roster)
        for row in sim.get("players") or []:
            p = row.get("player")
            if not row.get("done") or p in reported:
                continue
            reported.add(p)
            _sync_roster_names(arena, roster)
            who = next((c for c in roster if c["player"] == p), None)
            name = who["name"] if who else arena.name_of(p)
            color = who.get("color", "#ffffff") if who else "#ffffff"
            if row.get("goal"):
                rank = int(row.get("rank") or 1)
                t_val = float(row.get("time") or 0)
                arena.set_player(p, status="SUCCESS", actionCaption="第 %d 个到旗！" % rank, thought="冲过终点了！")
                arena.log_event("%s 第 %d 个到达终点（%.2f 秒）" % (name, rank, t_val))
                if arena.RECORDER:
                    arena.RECORDER.event("goal", player=p, name=name, color=color, rank=rank, time=t_val)
                if rank == 1:
                    live_social.SOCIAL.on_battle_event(arena, "first_goal", actor_player=p, detail={"rank": 1, "time": t_val}, scores=scores, roster=roster)
                if who and not is_human(who):
                    arena.schedule_banter(who, "同场成功到旗", result=row)
            else:
                cause = row.get("cause") or "dead"
                t_val = float(row.get("time") or 0)
                arena.set_player(p, status="DEAD", actionCaption="本轮阵亡", thought="阵亡：%s" % cause)
                arena.log_event("%s 本轮阵亡（%s）" % (name, cause))
                if arena.RECORDER:
                    arena.RECORDER.event("death", player=p, name=name, color=color, cause=cause, time=t_val)
                live_social.SOCIAL.on_battle_event(
                    arena, "fast_death" if t_val > 0 and t_val <= 2.3 else "player_dead",
                    actor_player=p, detail={"cause": cause, "time": t_val}, scores=scores, roster=roster,
                )
                if who and not is_human(who):
                    arena.schedule_banter(who, "同场阵亡", result=row)
        if sim.get("finished") or st.get("phase") not in ("PLAY",):
            break
        time.sleep(0.25)

    # Fetch finalized round telemetry & trails
    sim_res = {}
    try:
        sim_res = arena.game("/arena/sim/result", timeout=5)
    except Exception:
        sim_res = {}

    _sync_roster_names(arena, roster)
    results = []
    for row in sim_res.get("players") or []:
        p = row.get("player")
        end_pos = _extract_end_pos(row)
        seg_stats = copy.deepcopy(row["segmentStats"]) if isinstance(row.get("segmentStats"), dict) else None
        who = next((c for c in roster if c["player"] == p), None)
        if who:
            arena.note_trail(who, {"attempt": 1, "result": row.get("result"), "samples": row.get("samples") or []})
            note = "同场第 %d 轮 %s %s" % (rnd, row.get("result"), row.get("cause") or "")
            arena.remember_memory(p, note)
            fb_entry = {
                "round": rnd,
                "result": row.get("result"),
                "cause": row.get("cause"),
                "time": row.get("time"),
                "end": end_pos,
            }
            if seg_stats is not None:
                fb_entry["segmentStats"] = seg_stats
            prev_feedback[p] = fb_entry
        res_entry = {
            "player": p,
            "human": bool(row.get("human")),
            "goal": bool(row.get("goal")),
            "rank": int(row.get("rank") or 0),
            "attempts": 1,
            "time": float(row.get("time") or 99),
            "cause": row.get("cause") or row.get("result") or "",
            "end": end_pos,
        }
        if seg_stats is not None:
            res_entry["segmentStats"] = seg_stats
        results.append(res_entry)

    # Wait for UCH's native scoreboard to finish awarding points and transition to PLACE, SUDDENDEATH, or END.
    match_ended = False
    settle_deadline = time.time() + 35
    latest_state = {}
    while time.time() < settle_deadline:
        _check_stop(arena)
        latest_state = arena.game("/state", timeout=5)
        ph = latest_state.get("phase")
        sc = latest_state.get("scene") or ""
        if ph in ("PLACE", "END", "SUDDENDEATH") or sc in ("TreeHouseLobby", "MainMenu"):
            match_ended = (ph == "END") or sc in ("TreeHouseLobby", "MainMenu")
            break
        time.sleep(0.35)

    # Sync native scores from UCH GameState.PlayerScores (0-indexed by networkNumber - 1)
    _sync_roster_names(arena, roster)
    native_scores = latest_state.get("scores") or []
    for c in roster:
        p = c["player"]
        old_val = int(scores.get(p, 0))
        if p - 1 < len(native_scores):
            new_val = int(native_scores[p - 1])
        else:
            new_val = old_val
        delta = max(0, new_val - old_val)
        scores[p] = new_val
        arena.set_player(p, score=new_val, roundScore=delta)
        if delta > 0:
            arena.log_event("%s 本轮 +%d 分（累计 %d 分）" % (c["name"], delta, new_val))

    goal_players = [r for r in results if r.get("goal")]
    if results:
        if len(goal_players) == 0:
            live_social.SOCIAL.on_battle_event(arena, "all_dead", actor_player=0, detail={"round": rnd}, scores=scores, roster=roster)
        elif len(goal_players) == len(results):
            live_social.SOCIAL.on_battle_event(arena, "all_win", actor_player=0, detail={"round": rnd}, scores=scores, roster=roster)
        elif len(goal_players) == 1:
            live_social.SOCIAL.on_battle_event(arena, "solo_goal", actor_player=goal_players[0]["player"], detail={"round": rnd}, scores=scores, roster=roster)
    win_target = int((arena.CFG.get("match") or {}).get("winScore", 40))
    leader_p = max(scores, key=lambda k: scores[k]) if scores else 0
    if leader_p and scores.get(leader_p, 0) >= max(1, win_target - 8) and scores.get(leader_p, 0) < win_target:
        live_social.SOCIAL.on_battle_event(arena, "match_point", actor_player=leader_p, detail={"score": scores[leader_p], "winScore": win_target}, scores=scores, roster=roster)

    # Record structured mind-game diagnostics & full failure forensics so CLI Pilots can unblock & counter-program next round!
    analysis = gundam_cockpit.COCKPIT.record_round_analysis(
        rnd, results, scores, roster, arena.ROUND_PLACED,
        mp=mp, sim_players=sim_res.get("players") or [],
    )
    forensics = (analysis or {}).get("forensics") or gundam_cockpit.COCKPIT.last_forensics()
    with arena.LOCK:
        arena.STATE["roundForensics"] = copy.deepcopy(forensics)
        arena.STATE["recentRoundsForensics"] = gundam_cockpit.COCKPIT.recent_forensics(5)
    if forensics.get("alert"):
        arena.log_event("[尸检诊断] " + str(forensics["alert"])[:180])

    arena.ROUND_PLACED.clear()
    arena.FORFEIT.clear()
    return results, match_ended
