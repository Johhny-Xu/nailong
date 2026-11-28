"""Native client for the Jev System-1 multi-head decision gateway.

Calls POST {baseUrl}/v1/jev/decide (default http://127.0.0.1:9385, override via
ARENA_JEV_GATEWAY_URL) with low-latency decision failover.
"""
import json
import math
import os
import random
import time
import urllib.error
import urllib.request

import gundam_cockpit
import knowledge

DEFAULT_JEV_GATEWAY_URL = os.environ.get("ARENA_JEV_GATEWAY_URL", "http://127.0.0.1:9385")

_EMOTE_REACT_QUIPS = {
    "lol": ["哈哈哈笑死我了", "这波太抽象了哈哈", "笑什么笑，马上反超"],
    "playingcool": ["基本操作，别太羡慕", "看好了，这把秀给你看", "稳得很"],
    "scared": ["卧槽这也太险了！", "大佬轻点放机关！", "吓我一跳"],
    "dying": ["寄了寄了，下把报仇", "怎么又踩中了啊", "心态小崩"],
    "respect": ["这波确实强，瑞思拜", "大佬牛逼！", "服了服了"],
    "call": ["来啦来啦，开冲！", "收到，全员起飞", "准备好了"],
    "happy": ["这把氛围拉满！", "冲呀开心起飞", "拿下拿下"],
    "noproblem": ["小问题，轻松拿捏", "没毛病，看我表演", "稳住能赢"],
    "sad": ["差一点点好可惜", "别急，下轮翻盘", "泪目了"],
    "sorry": ["不好意思误伤了", "哈哈真不是故意的", "下轮给你垫块板"],
    "thanks": ["谢啦兄弟！", "借过借过感谢垫板", "好人一生平安"],
    "thinking": ["让我算算怎么阴一手", "思考一下最优路线", "这里有点东西"],
}


def gateway_url(spec=None, cfg=None):
    url = ""
    if isinstance(spec, dict):
        url = str(spec.get("baseUrl") or "").strip()
    if not url and isinstance(cfg, dict):
        url = str((cfg.get("jev") or {}).get("baseUrl") or cfg.get("jevGatewayUrl") or "").strip()
    return (url or DEFAULT_JEV_GATEWAY_URL).rstrip("/")


def health(base_url=None, timeout=3.0):
    url = (base_url or DEFAULT_JEV_GATEWAY_URL).rstrip("/") + "/health"
    started = time.monotonic()
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ms = int((time.monotonic() - started) * 1000)
        return {"ok": bool(data.get("ok", True)), "provider": "jev", "ms": ms, "info": data}
    except Exception as ex:
        ms = int((time.monotonic() - started) * 1000)
        return {"ok": False, "provider": "jev", "ms": ms, "error": str(ex)}


def decide(base_url, state, questions, timeout=4.5):
    url = (base_url or DEFAULT_JEV_GATEWAY_URL).rstrip("/") + "/v1/jev/decide"
    payload = {"state": state, "questions": questions}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json"}, method="POST")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("ok") is False:
        return None
    data["_wallMs"] = int((time.monotonic() - started) * 1000)
    return data


def _pick_answer(resp, key, default=None):
    answers = (resp or {}).get("answers") or {}
    ans = answers.get(key) or {}
    return ans.get("choice", default)


def choose_placement(contestant, candidates, box_items, mp, rnd, claimed_net_ids=None, cfg=None, program=None, brief=None):
    """Single-request multi-head Jev decision for PLACE, steered by CLI Gundam Strategy Program."""
    claimed = set(claimed_net_ids or ())
    available_by_net = {it.get("netId"): it for it in (box_items or []) if it.get("netId") not in claimed}
    available_names = {it.get("name") for it in available_by_net.values()}
    usable = []
    for cand in candidates or []:
        net_id = cand.get("netId")
        if net_id is not None and net_id in available_by_net:
            usable.append(cand)
        elif net_id is None and cand.get("piece") in available_names:
            it = next((x for x in available_by_net.values() if x.get("name") == cand.get("piece")), None)
            if it:
                usable.append(dict(cand, netId=it.get("netId"), slot=it.get("slot")))
    if not usable:
        return None

    last_analysis = (brief or {}).get("lastRoundAnalysis") or {}
    forensics = (brief or {}).get("roundForensics") or last_analysis.get("forensics") or {}
    shortlist = gundam_cockpit.rank_candidates_for_program(usable, mp, program=program, last_analysis=last_analysis, limit=14, forensics=forensics)
    by_id = {}
    criteria = {}
    for idx, cand in enumerate(shortlist, 1):
        cid = str(cand.get("id") or ("c%d" % idx))
        if cid in by_id:
            cid = "c%d" % idx
        by_id[cid] = cand
        piece = str(cand.get("piece") or "")
        label = knowledge.describe({"name": piece})["label"]
        cat = gundam_cockpit.classify_piece(piece)
        cx = float(cand.get("x", 0.0))
        cy = float(cand.get("y", 0.0))
        rot = int(cand.get("rot", 0))
        where = str(cand.get("where") or "")
        dir_tag = _format_candidate_orientation(cand)
        desc = "[%s] %s(%s) @(%.1f,%.1f) %s" % (cat, piece, label, cx, cy, dir_tag)
        if where:
            desc += " " + where[:24]
        criteria[cid] = desc
    criteria["SKIP"] = "Skip placing a piece this round (only if every option helps opponents)"

    spawn = (mp or {}).get("spawn") or {"x": -20.0, "y": -5.0}
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    outcome = last_analysis.get("outcomeType") or ""
    standings = (brief or {}).get("standings") or []
    leader_p = (brief or {}).get("leaderPlayer") or 0

    state = {
        "phase": "PLACE",
        "round": int(rnd),
        "player": contestant.get("player", 1),
        "name": contestant.get("name", "Jev"),
        "persona": str(contestant.get("persona") or "competitive mind-game strategist")[:90],
        "spawn": [round(float(spawn.get("x", -20.0)), 1), round(float(spawn.get("y", -5.0)), 1)],
        "goal": [round(float(goal.get("x", 15.0)), 1), round(float(goal.get("y", 5.0)), 1)],
        "placedCount": len((mp or {}).get("pieces") or []),
        "lastRoundOutcome": outcome,
        "leaderPlayer": leader_p,
        "scores": {r.get("player"): r.get("score") for r in standings} if standings else {},
    }
    if isinstance(forensics, dict) and forensics.get("round"):
        state["roundForensics"] = {
            "round": forensics.get("round"),
            "outcomeType": forensics.get("outcomeType"),
            "spawnBlocked": bool(forensics.get("spawnBlocked")),
            "goalBlocked": bool(forensics.get("goalBlocked")),
            "consecutiveZeroRounds": int(forensics.get("consecutiveZeroRounds") or 0),
            "blockingPieces": (forensics.get("blockingPieces") or [])[:4],
            "alert": str(forensics.get("alert") or "")[:200],
        }
    pilot_inst = ""
    if program:
        state["pilotDoctrine"] = {
            "pilotCli": program.get("pilotCli"),
            "version": program.get("version"),
            "stance": program.get("stance"),
            "targetPlayer": program.get("targetPlayer"),
            "placementDoctrine": program.get("placementDoctrine"),
            "preferredPieces": program.get("preferredPieces"),
            "avoidPieces": program.get("avoidPieces"),
            "zoneBias": program.get("zoneBias"),
        }
        pilot_inst = (
            " STRICTLY FOLLOW YOUR CLI PILOT'S DOCTRINE: stance=%s, zoneBias=%s, target=P%s, rule='%s'."
            % (program.get("stance"), program.get("zoneBias"), program.get("targetPlayer") or 0, program.get("placementDoctrine") or "")
        )
    outcome_inst = ""
    if forensics.get("spawnBlocked") or outcome == "spawn_blocked":
        outcome_inst = (
            " CRITICAL HARD BLOCKADE: Spawn exit is PHYSICALLY BLOCKED! Players cannot leave spawn! "
            "IF a [bomb] targeting the blocking pieces is available, PICK IT IMMEDIATELY to clear spawn; "
            "otherwise pick a [bridge] escape pad directly above spawn! DO NOT place unrelated far-away traps!"
        )
    elif forensics.get("goalBlocked") or outcome in ("goal_blocked", "bottleneck_blocked"):
        outcome_inst = (
            " CRITICAL BLOCKADE: Everyone got physically stuck/blocked (0 pts)! "
            "Prefer a [bomb] directly on the blocking pieces OR a [bridge] bypass directly over the blockade!"
        )
    elif outcome == "too_easy_zero_pts":
        outcome_inst = (
            " CRITICAL: Last round EVERYONE finished (Too Easy = 0 points)! "
            "Follow Golden Rule (YOU pass, rivals fail): prioritize a deadly [trap] near the choke/goal to eliminate rivals while keeping a tricky route YOU can clear!"
        )
    elif outcome == "wipeout_no_bridge":
        outcome_inst = (
            " CRITICAL: Last round EVERYONE FELL INTO THE GAP (Falling/World) — the map is UNBEATABLE! "
            "DO NOT pick [bomb] (never destroy the only platforms)! MUST pick a [bridge]/platform/spring across the gap so YOU can reach the flag!"
        )
    elif outcome == "wipeout_trap_hell":
        outcome_inst = (
            " CRITICAL: Last round EVERYONE DIED TO TRAPS! Neither you nor rivals could pass (0 pts)! "
            "Pick [bomb] to clear the deadliest choke trap OR [bridge] to open a bypass route YOU can clear for a solo +9 win!"
        )

    questions = {
        "placement": {
            "type": "choice",
            "instructions": (
                "GOLDEN RULE of Ultimate Chicken Horse: Make sure YOU can still reach the goal while blocking/trapping opponents — "
                "NEVER make the map impossible for everyone (0 pts) and NEVER leave it too easy for everyone (0 pts)!"
                + pilot_inst
                + outcome_inst
                + " Never waste a turn on SKIP if a useful bridge, trap, or bomb serves the Golden Rule."
            ),
            "criteria": criteria,
        },
        "emoji": {
            "type": "choice",
            "instructions": "Pick a party emote matching your strategic move or psychological taunt, or none.",
            "criteria": {
                "none": "Stay silent",
                "thinking": "Mastermind plotting",
                "playingcool": "Confident smug play",
                "lol": "Evil trap laugh / taunt",
                "happy": "Cheerful build",
                "scared": "Chaotic deadly map",
            },
        },
    }

    resp = decide(gateway_url(contestant, cfg), state, questions, timeout=4.5)
    if not resp:
        return None
    choice = _pick_answer(resp, "placement")
    emoji = _pick_answer(resp, "emoji", "none")
    if emoji == "none":
        emoji = ""
    ms = int(resp.get("latency_ms") or resp.get("_wallMs") or 0)
    provider_model = str(resp.get("provider_model") or resp.get("model") or "jev")
    tag = "[%s v%d·%s] " % (program.get("pilotCli", "CLI")[:12], program.get("version", 1), program.get("stanceLabel", "")) if program else ""

    if choice == "SKIP":
        return {"action": "skip", "emoji": emoji, "plan": tag + "策略性跳过本箱，保存局势。", "latencyMs": ms, "providerModel": provider_model}
    chosen = by_id.get(choice)
    if not chosen:
        return None
    label = knowledge.describe({"name": chosen["piece"]})["label"]
    return {
        "action": "place",
        "piece": chosen["piece"],
        "netId": chosen.get("netId"),
        "slot": chosen.get("slot"),
        "x": chosen["x"],
        "y": chosen["y"],
        "rot": int(chosen.get("rot", 0)),
        "emoji": emoji,
        "plan": "%sJev(%dms) 部署 %s！" % (tag, ms, label),
        "latencyMs": ms,
        "providerModel": provider_model,
    }


_HAZARD_KEYWORDS = (
    "spike", "saw", "barbed", "barb", "arrow", "crossbow", "cannon", "bomb", "blackhole",
    "black hole", "fire", "flame", "pendulum", "wrecker", "wrecking", "hockey", "laser",
    "honey", "mine", "punch", "boxing", "plant", "treadmill", "ice", "fan",
    "thwomp", "anvil", "beehive", "bee", "swinging", "axe", "spinning death",
    "ball launcher", "tennis", "hydrant",
    "刺", "锯", "箭", "炮", "炸", "火", "黑洞", "锤", "冰", "激光",
)
_HELPER_KEYWORDS = (
    "wood", "plank", "platform", "stair", "step", "hay", "bale", "block",
    "box", "girder", "steel", "metal", "ledge", "bridge", "spring", "trampoline",
    "trap door", "crate", "moving", "crumble", "scaffold", "mover",
    "longdistancemove", "dancingmover", "beam", "seesaw", "teeter", "ferris",
    "elevator", "ramp", "barrel", "spinning tire", "smoothrotate", "paperairplane",
    "blower", "fan", "teleporter",
    "板", "梯", "台", "箱", "砖", "草", "弹", "桥",
)


def _xy(obj):
    if isinstance(obj, (list, tuple)) and len(obj) >= 2:
        try:
            return float(obj[0]), float(obj[1])
        except (TypeError, ValueError):
            return None
    if isinstance(obj, dict):
        x = obj.get("x", obj.get("cx"))
        y = obj.get("y", obj.get("cy"))
        if x is not None and y is not None:
            try:
                return float(x), float(y)
            except (TypeError, ValueError):
                return None
    return None


def _piece_top_and_center(item):
    """Return (cx, cy, eff_w, eff_h, top_y) accounting for occupiedBounds and 90/270 deg rotation."""
    geom = item.get("geometry") if isinstance(item.get("geometry"), dict) else {}
    occ = geom.get("occupiedBounds")
    if isinstance(occ, (list, tuple)) and len(occ) == 4:
        try:
            left, bottom, right, top = float(occ[0]), float(occ[1]), float(occ[2]), float(occ[3])
            if right > left and top > bottom:
                return (left + right) * 0.5, (bottom + top) * 0.5, right - left, top - bottom, top
        except (TypeError, ValueError):
            pass
    pt = _xy(item)
    px, py = pt if pt is not None else (0.0, 0.0)
    w = float(item.get("w", item.get("width", 2.0)) or 2.0)
    h = float(item.get("h", item.get("height", 1.0)) or 1.0)
    try:
        rot = float(item.get("rot", 0.0) or 0.0)
    except (TypeError, ValueError):
        rot = 0.0
    rot_mod = abs(rot) % 180.0
    if 45.0 <= rot_mod <= 135.0:
        eff_w, eff_h = h, w
    else:
        eff_w, eff_h = w, h
    return px, py, eff_w, eff_h, py + eff_h * 0.5


def _dir_label_from_vec(dx, dy):
    if abs(dx) < 1e-4 and abs(dy) < 1e-4:
        return "未知"
    ang = math.degrees(math.atan2(dy, dx))
    names = ("右", "右上", "上", "左上", "左", "左下", "下", "右下")
    return names[(int(round(ang / 45.0)) + 8) % 8]


def _infer_piece_effects(item):
    """Return normalized directional effects [{kind, dx, dy, label, length}] for a placed or candidate piece.

    Uses Unity `PieceDirections` `effects` when available, and accurately falls back
    to native UCH `OrientMode` (ROTATE / FLIPX / FLIPXANDY) + `rot` / `flipX` / `flipY`
    so Jev always understands which way every piece faces (Q/E orientation aware!).
    """
    raw_fx = item.get("effects")
    out = []
    if isinstance(raw_fx, list):
        for ef in raw_fx:
            if not isinstance(ef, dict):
                continue
            kind = str(ef.get("kind") or "")
            dvec = ef.get("direction")
            dx, dy = 0.0, 0.0
            if isinstance(dvec, (list, tuple)) and len(dvec) >= 2:
                try:
                    dx, dy = float(dvec[0]), float(dvec[1])
                except (TypeError, ValueError):
                    dx, dy = 0.0, 0.0
            lbl = str(ef.get("directionLabel") or "")
            if (not lbl or lbl == "未知") and (abs(dx) > 1e-4 or abs(dy) > 1e-4):
                lbl = _dir_label_from_vec(dx, dy)
            length = 0.0
            try:
                length = float(ef.get("length") or 0.0)
            except (TypeError, ValueError):
                length = 0.0
            if kind:
                out.append({"kind": kind, "dx": round(dx, 3), "dy": round(dy, 3), "label": lbl or "未知", "length": length})
    if out and not all(e["label"] == "未知" for e in out):
        return out

    name = str(item.get("name") or item.get("piece") or item.get("sourceName") or "").lower()
    try:
        rot = int(round(float(item.get("rot", 0) or 0) / 90.0)) % 4 * 90
    except (TypeError, ValueError):
        rot = 0
    flip_x = bool(item.get("flipX")) or (rot == 180 and str(item.get("orientation") or "").upper() == "FLIPX")
    flip_y = bool(item.get("flipY"))

    def _rot_vec(vx, vy, deg):
        rad = math.radians(deg)
        c, s = math.cos(rad), math.sin(rad)
        return round(vx * c - vy * s, 3), round(vx * s + vy * c, 3)

    # FLIPX pieces (Q/E toggles horizontal mirror, NOT 90/180 upside-down rotation!)
    if any(k in name for k in ("hockey", "paperairplane", "paper airplane")):
        dx = -1.0 if (flip_x or rot != 0) else 1.0
        return [{"kind": "projectile", "dx": dx, "dy": 0.0, "label": _dir_label_from_vec(dx, 0.0), "length": 15.0}]
    if "ball launcher" in name or "balllauncher" in name:
        dx = -0.707 if (flip_x or rot != 0) else 0.707
        return [{"kind": "projectile", "dx": dx, "dy": 0.707, "label": _dir_label_from_vec(dx, 0.707), "length": 13.0}]
    if "treadmill" in name:
        dx = -1.0 if (flip_x or rot != 0) else 1.0
        return [{"kind": "conveyor", "dx": dx, "dy": 0.0, "label": _dir_label_from_vec(dx, 0.0), "length": 3.0}]
    if "stair" in name:
        dx = -0.707 if (flip_x or rot != 0) else 0.707
        return [{"kind": "slope", "dx": dx, "dy": 0.707, "label": _dir_label_from_vec(dx, 0.707), "length": 3.0}]
    if "cannon" in name:
        quad = {0: (0.707, 0.707), 90: (-0.707, 0.707), 180: (-0.707, -0.707), 270: (0.707, -0.707)}
        if flip_x or flip_y:
            dx = -0.707 if flip_x else 0.707
            dy = -0.707 if flip_y else 0.707
        else:
            dx, dy = quad.get(rot, (0.707, 0.707))
        return [{"kind": "transport", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 12.0}]

    # ROTATE pieces whose default (rot=0) faces UP (0, +1) -> 90=左, 180=下, 270=右
    if any(k in name for k in ("crossbow", "arrow")):
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "projectile", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 14.0}]
    if any(k in name for k in ("spring", "trampoline")):
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "spring", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 6.0}]
    if any(k in name for k in ("blower", "fan")):
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "wind", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 10.0}]
    if any(k in name for k in ("flame", "lighter")):
        # UCH Flamethrower shoots 45° diagonally: rot=0 UP-LEFT, rot=90 DOWN-LEFT, rot=180 DOWN-RIGHT, rot=270 UP-RIGHT
        dx, dy = _rot_vec(-0.707, 0.707, rot)
        return [{"kind": "flame", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 5.0}]
    if "hydrant" in name:
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "lift", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 3.5}]
    if any(k in name for k in ("one way", "oneway")):
        # Ground-truth verified in Unity + Stage 2 physics lab: One Way Door rot=0 opens going LEFT (-1,0), rot=180 opens going RIGHT (+1,0)!
        dx, dy = _rot_vec(-1.0, 0.0, rot)
        return [{"kind": "oneway", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 2.0}]
    if "automatic door" in name:
        dx, dy = _rot_vec(1.0, 0.0, rot)
        return [{"kind": "oneway", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 2.0}]
    if "linear saw" in name:
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "saw_rail", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 6.0}]
    if "thwomp" in name:
        dx, dy = _rot_vec(0.0, -1.0, rot)
        return [{"kind": "drop", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 8.0}]
    if "punchingplant" in name or "punching plant" in name:
        dx, dy = _rot_vec(1.0, 0.0, rot)
        return [{"kind": "punch", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 3.0}]
    if "punchingblock" in name or "punching block" in name:
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "punch", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 4.0}]
    if any(k in name for k in ("barbed", "spike")):
        dx, dy = _rot_vec(0.0, 1.0, rot)
        return [{"kind": "hazard_face", "dx": dx, "dy": dy, "label": _dir_label_from_vec(dx, dy), "length": 1.6}]
    return out


def _format_candidate_orientation(cand):
    rot = int(cand.get("rot", 0) or 0)
    fx = _infer_piece_effects(cand)
    qe = str(cand.get("qeHint") or "")
    if fx:
        lbl = "+".join("%s:%s" % (e["kind"], e["label"]) for e in fx[:2])
        return "rot=%d(%s%s)" % (rot, lbl, ("·" + qe) if qe else "")
    return "rot=%d%s" % (rot, ("(" + qe + ")") if qe else "")


def _extract_map_geometry(mp, spawn=None, goal=None):
    inner = mp.get("map") if isinstance(mp, dict) and isinstance(mp.get("map"), dict) else (mp or {})
    sp = _xy(spawn) or _xy(inner.get("spawn")) or (-20.0, -5.0)
    gl = _xy(goal) or _xy(inner.get("goal")) or (15.0, 5.0)
    direction = 1.0 if (gl[0] - sp[0]) >= 0 else -1.0

    terrains = []
    for t in inner.get("terrain") or []:
        if not isinstance(t, dict):
            continue
        tname = str(t.get("name") or "")
        tags = str(t.get("collisionTags") or "")
        if t.get("isTrigger") or "NoPlace" in tname or "BlockConstruction" in tname or tags == "Hazard":
            continue
        if all(k in t for k in ("left", "right", "bottom", "top")):
            try:
                x1, x2, y1, y2 = float(t["left"]), float(t["right"]), float(t["bottom"]), float(t["top"])
                w, h = abs(x2 - x1), abs(y2 - y1)
                if w < 0.5 and h > 1.0:
                    continue
                terrains.append({"x": (x1 + x2) * 0.5, "y": (y1 + y2) * 0.5, "w": w, "h": h, "top": max(y1, y2)})
                continue
            except (TypeError, ValueError):
                pass
        pt = _xy(t)
        if pt is None:
            continue
        w = float(t.get("w", t.get("width", 2.0)) or 2.0)
        h = float(t.get("h", t.get("height", 1.0)) or 1.0)
        if w < 0.5 and h > 1.0:
            continue
        terrains.append({"x": pt[0], "y": pt[1], "w": w, "h": h, "top": pt[1] + h * 0.5})

    hazards = []
    helpers = []
    directional = []
    for p in inner.get("pieces") or []:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or p.get("piece") or p.get("type") or "piece")
        cx, cy, eff_w, eff_h, top_y = _piece_top_and_center(p)
        fx = _infer_piece_effects(p)
        dir_summary = "+".join("%s:%s" % (e["kind"], e["label"]) for e in fx[:2]) if fx else ""
        geom_raw = p.get("geometry") if isinstance(p.get("geometry"), dict) else {}
        solid_subs = []
        for sb in (geom_raw.get("solidSubBoxes") or []):
            if isinstance(sb, (list, tuple)) and len(sb) == 4:
                try:
                    solid_subs.append([float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])])
                except (TypeError, ValueError):
                    pass
        if not solid_subs and isinstance(geom_raw.get("colliders"), list):
            for col in geom_raw.get("colliders") or []:
                if isinstance(col, dict) and not col.get("trigger") and isinstance(col.get("bounds"), (list, tuple)) and len(col["bounds"]) == 4:
                    try:
                        solid_subs.append([float(col["bounds"][0]), float(col["bounds"][1]), float(col["bounds"][2]), float(col["bounds"][3])])
                    except (TypeError, ValueError):
                        pass
        if not solid_subs:
            solid_subs = [[round(cx - eff_w * 0.5, 2), round(cy - eff_h * 0.5, 2), round(cx + eff_w * 0.5, 2), round(top_y, 2)]]
        entry = {
            "name": name,
            "x": round(cx, 2),
            "y": round(cy, 2),
            "w": round(eff_w, 2),
            "h": round(eff_h, 2),
            "top": round(top_y, 2),
            "bottom": round(top_y - eff_h, 2),
            "solidSubBoxes": solid_subs,
            "rot": int(round(float(p.get("rot", 0) or 0))),
            "orientation": str(p.get("orientation") or ""),
            "flipX": bool(p.get("flipX")),
            "effects": fx,
            "dir": dir_summary,
        }
        if fx:
            directional.append(entry)
        low = name.lower()
        kill_type = str(p.get("killType") or "").lower()
        cat = str(p.get("category") or "").lower()
        # Ground-truth classification: safe platforms & moving platforms (including "(Glue 1/2/3)" variants!) NEVER classified as lethal traps!
        if "treadmill" in low:
            helpers.append(entry)
            if fx and fx[0]["dx"] * direction < -0.3:
                hazards.append(entry)
        elif any(k in low for k in ("spring", "trampoline")):
            if fx and fx[0]["dx"] * direction < -0.5:
                hazards.append(entry)
            else:
                helpers.append(entry)
        elif any(k in low for k in ("blower", "fan")):
            if fx and (fx[0]["dy"] > 0.45 or fx[0]["dx"] * direction > 0.45):
                helpers.append(entry)
            else:
                hazards.append(entry)
        elif any(k in low for k in ("one way", "oneway", "automatic door")):
            if fx and fx[0]["dx"] * direction < -0.4:
                hazards.append(entry)
        elif any(k in low for k in ("seesaw", "spinning tire", "smoothrotate", "ferris", "trap door", "paperairplane", "paper airplane")):
            helpers.append(entry)
        elif any(k in low for k in ("floating platform", "horizontal moving platform", "longdistancemove", "diagonalmover", "dancingmover")):
            helpers.append(entry)
        elif "punching" in low or any(k in low for k in _HAZARD_KEYWORDS) or cat == "trap" or (kill_type and kill_type not in ("platform", "none", "floatingplatform")):
            hazards.append(entry)
        elif any(k in low for k in _HELPER_KEYWORDS) or cat in ("platform", "bridge", "movingplatform"):
            helpers.append(entry)

    return {
        "spawn": [round(sp[0], 2), round(sp[1], 2)],
        "goal": [round(gl[0], 2), round(gl[1], 2)],
        "terrains": terrains,
        "hazards": hazards,
        "helpers": helpers,
        "directional": directional,
    }


def _build_piece_bridge_waypoints(geom, program=None):
    """Build a physics-reachable, hazard-avoiding bridge chain honoring CLI keyLandings & avoidCoords.

    Strictly filters out behind-spawn, past-goal, and abyss-under-bridge junk boards
    (keeping only top_y in [min(spawn.y, goal.y)-2.5, max(spawn.y, goal.y)+6.5]).
    """
    import heapq

    sx, sy = geom["spawn"]
    gx, gy = geom["goal"]
    direction = 1.0 if (gx - sx) >= 0 else -1.0
    min_x, max_x = min(sx, gx), max(sx, gx)
    min_y, max_y = min(sy, gy), max(sy, gy)

    prog = program or {}
    cli_landings = []
    for pt in (prog.get("keyLandings") or []):
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
                lx, ly = float(pt[0]), float(pt[1])
                if min_x - 1.5 <= lx <= max_x + 1.5 and min_y - 3.5 <= ly <= max_y + 6.5:
                    cli_landings.append((lx, ly))
            except (TypeError, ValueError):
                pass
    cli_avoids = []
    for pt in (prog.get("avoidCoords") or []):
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
                cli_avoids.append((float(pt[0]), float(pt[1])))
            except (TypeError, ValueError):
                pass

    hazards = geom["hazards"]
    sticky_hazards = [
        h for h in hazards
        if any(k in str(h.get("name", "")).lower() for k in ("honey", "glue", "ice", "treadmill"))
    ]

    def _hazard_penalty(px, py):
        risk = 0.0
        y_boost = 0.0
        for ax, ay in cli_avoids:
            d = math.hypot(px - ax, py - ay)
            if d < 2.2:
                risk += 18.0
                y_boost = max(y_boost, 2.4)
            elif d < 3.5:
                risk += 5.0
        for h in hazards:
            hx, hy = float(h["x"]), float(h["y"])
            hw = max(1.0, float(h.get("w", 1.5)) * 0.5)
            hh = max(1.0, float(h.get("h", 1.5)) * 0.5)
            hlow = str(h.get("name", "")).lower()
            is_sticky = any(k in hlow for k in ("honey", "glue"))
            fx_list = h.get("effects") or []
            matched_directional = False
            for ef in fx_list:
                ek = ef.get("kind")
                edx, edy = float(ef.get("dx", 0.0)), float(ef.get("dy", 0.0))
                elen = max(2.0, float(ef.get("length", 6.0)))
                rel_x, rel_y = px - hx, py - hy
                along = rel_x * edx + rel_y * edy
                perp = abs(rel_x * (-edy) + rel_y * edx)
                if ek == "projectile":
                    # Directional beam: lethal along firing ray in front of muzzle; behind shooter is safe!
                    matched_directional = True
                    beam_len = min(15.0, max(10.0, elen))
                    if -0.3 <= along <= beam_len and perp <= 1.35:
                        risk += 15.0 if along <= 9.0 else 9.0
                        y_boost = max(y_boost, 2.3 if abs(edx) > 0.5 else 0.8)
                    elif abs(rel_x) <= hw + 0.4 and abs(rel_y) <= hh + 0.4:
                        risk += 6.0
                elif ek in ("flame", "punch", "drop"):
                    matched_directional = True
                    cone_len = min(8.0, max(3.5, elen))
                    if -0.2 <= along <= cone_len and perp <= 1.45:
                        risk += 15.0
                        y_boost = max(y_boost, 2.4 if edy >= -0.3 else 0.6)
                elif ek == "wind":
                    matched_directional = True
                    if 0.0 <= along <= min(10.0, elen) and perp <= 2.0:
                        if edx * direction < -0.4 or edy < -0.4:
                            risk += 11.0
                            y_boost = max(y_boost, 2.2)
                elif ek == "hazard_face":
                    matched_directional = True
                    if -0.3 <= along <= 2.2 and perp <= max(hw, hh) + 0.8:
                        risk += 16.0
                        if edy > 0.5:
                            y_boost = max(y_boost, (hy + hh + 1.6) - py)
                elif ek == "oneway":
                    matched_directional = True
                    if edx * direction < -0.4 and abs(rel_x) <= hw + 1.3 and abs(rel_y) <= hh + 1.2:
                        risk += 14.0
                        y_boost = max(y_boost, (hy + hh + 1.8) - py)
                elif ek == "spring":
                    matched_directional = True
                    if edx * direction < -0.45 and abs(rel_x) <= hw + 1.4 and abs(rel_y) <= hh + 1.2:
                        risk += 14.0
                        y_boost = max(y_boost, 2.4)
                elif ek == "conveyor":
                    matched_directional = True
                    if edx * direction < -0.3 and abs(rel_x) <= hw + 0.9 and abs(rel_y) <= hh + 1.2:
                        risk += 5.5
            if not matched_directional and abs(px - hx) <= hw + 1.2 and abs(py - hy) <= hh + 1.6:
                risk += 12.0 if is_sticky else 16.0
                y_boost = max(y_boost, (hy + hh + 1.4) - py)
        return risk, max(0.0, min(3.2, y_boost))

    # Precompute all solid sub-boxes for pinch-clearance detection (< 1.65u overhead squeeze under Stairs / L-Girder / ceilings!)
    all_solid_boxes = []
    for h_obj in geom["helpers"] + geom["hazards"]:
        for sb in (h_obj.get("solidSubBoxes") or []):
            if isinstance(sb, (list, tuple)) and len(sb) == 4:
                all_solid_boxes.append((id(h_obj), sb[0], sb[1], sb[2], sb[3]))

    def _pinch_info_for_surface(owner_id, x_left, x_right, top_y):
        """Return (is_pinched, pinch_blocker_top, pinch_min_x, pinch_max_x) if solid overhead squeezes clearance < 1.65u."""
        best_top = None
        p_min_x = x_right
        p_max_x = x_left
        pinched = False
        for oid, sl, sbot, sr, stop in all_solid_boxes:
            if oid == owner_id:
                continue
            if sr <= x_left + 0.15 or sl >= x_right - 0.15:
                continue
            if stop <= top_y + 0.25:
                continue
            cl = sbot - top_y
            if -0.35 <= cl < 1.65:
                pinched = True
                if best_top is None or stop > best_top:
                    best_top = stop
                p_min_x = min(p_min_x, sl)
                p_max_x = max(p_max_x, sr)
        return pinched, best_top, p_min_x, p_max_x

    # Each node: (x, stand_y, half_w, prio_bonus, tag, boost_x, boost_y, pinch_ceil_top)
    nodes = [(sx, sy, 1.5, 0.0, "spawn", 0.0, 0.0, None)]

    for h in geom["helpers"]:
        px = float(h["x"])
        top_y = float(h.get("top", h["y"] + float(h.get("h", 1.0)) * 0.5))
        hw = max(0.5, float(h.get("w", 2.0)) * 0.5)
        # Filter out behind-spawn, past-goal, and abyss-under-bridge junk pieces!
        if not (min_x + 0.8 <= px <= max_x - 0.8):
            continue
        if top_y < min_y - 2.5 or top_y > max_y + 9.0:
            continue
        stand_y = top_y + 0.65
        base_risk, boost = _hazard_penalty(px, stand_y)
        bonus = 0.0
        bx, by = 0.0, 0.0
        for ef in (h.get("effects") or []):
            ek = ef.get("kind")
            edx, edy = float(ef.get("dx", 0.0)), float(ef.get("dy", 0.0))
            if ek == "spring":
                if edy > 0.45:
                    by = max(by, 4.0)
                    bx = max(bx, 3.0)
                    bonus -= 1.8
                elif edx * direction > 0.45:
                    bx = max(bx, 4.5)
                    bonus -= 1.8
            elif ek == "wind":
                if edy > 0.45:
                    by = max(by, 4.5)
                    bx = max(bx, 2.5)
                    bonus -= 1.5
                elif edx * direction > 0.45:
                    bx = max(bx, 3.5)
                    bonus -= 1.0
            elif ek == "slope":
                # Stairs ascending toward goal help smoothly; reversed stairs have a steep wall on entry side
                if edx * direction > 0.35:
                    bonus -= 1.2
                    by = max(by, 1.2)
                elif edx * direction < -0.35:
                    base_risk += 3.5
            elif ek == "conveyor":
                if edx * direction > 0.35:
                    bx = max(bx, 2.5)
                    bonus -= 1.2
        for lx, ly in cli_landings:
            if math.hypot(px - lx, top_y - ly) <= 3.2:
                bonus -= 2.5
                break

        # Detect overhead pinch (<1.65u vertical clearance!) so Dijkstra NEVER routes blindly through a dead-end squeeze!
        is_pinched, pinch_top, p_min_x, p_max_x = _pinch_info_for_surface(id(h), px - hw, px + hw, top_y)
        if is_pinched:
            # Add an unpinched entry-side takeoff ledge just outside the pinch zone so bot can jump UP onto the blocker top!
            entry_x = (p_min_x - 0.8) if direction > 0 else (p_max_x + 0.8)
            entry_x = max(px - hw + 0.3, min(px + hw - 0.3, entry_x))
            erisk, _ = _hazard_penalty(entry_x, stand_y)
            nodes.append((entry_x, stand_y, 0.7, bonus + erisk + 1.0, "pinch_launch:" + h["name"], bx, by, pinch_top))
            # Heavily penalize the pinched center itself & record pinch_top to forbid flat forward transit under it
            nodes.append((px, stand_y, hw, bonus + base_risk + 35.0, "pinched_bridge:" + h["name"], bx, by, pinch_top))
        else:
            if base_risk > 8.0 and hw >= 1.8:
                for side in (-1.0, 1.0):
                    ex = px + side * max(1.0, hw - 0.4)
                    erisk, eboost = _hazard_penalty(ex, stand_y)
                    if erisk < base_risk:
                        nodes.append((ex, stand_y + eboost, 0.6, bonus + erisk * 0.5, "bridge_edge:" + h["name"], bx, by, None))
            nodes.append((px, stand_y + (boost if base_risk > 8.0 else 0.0), hw, bonus + base_risk, "bridge:" + h["name"], bx, by, None))

    for t in geom["terrains"]:
        px = float(t["x"])
        top_y = float(t["top"])
        hw = max(0.5, float(t.get("w", 2.0)) * 0.5)
        if not (min_x + 1.0 <= px <= max_x - 1.0):
            continue
        if top_y < min_y - 2.5 or top_y > max_y + 9.0:
            continue
        stand_y = top_y + 0.65
        trisk, tboost = _hazard_penalty(px, stand_y)
        bonus = 1.5
        for lx, ly in cli_landings:
            if math.hypot(px - lx, top_y - ly) <= 3.2:
                bonus -= 2.5
                break
        nodes.append((px, stand_y + (tboost if trisk > 8.0 else 0.0), hw, bonus + trisk, "terrain", 0.0, 0.0, None))

    # Do NOT inject unverified mid-air cli_landings as phantom graph nodes: keyLandings softly bias real
    # platform/terrain nodes above so Dijkstra waypoints never degrade below P4's clean reachable bridge chain!

    nodes.append((gx, gy, 1.5, 0.0, "goal", 0.0, 0.0, None))
    if len(nodes) <= 2:
        return []

    nodes.sort(key=lambda n: (n[0] * direction, n[3]))
    start_idx = next(i for i, n in enumerate(nodes) if n[4] == "spawn")
    goal_idx = next(i for i, n in enumerate(nodes) if n[4] == "goal")

    n_cnt = len(nodes)
    dist = [1e9] * n_cnt
    prev = [-1] * n_cnt
    dist[start_idx] = 0.0
    pq = [(0.0, start_idx)]

    while pq:
        cost_u, u = heapq.heappop(pq)
        if cost_u > dist[u]:
            continue
        if u == goal_idx:
            break
        ux, uy, uhw, _, utag, ubx, uby, u_pinch_top = nodes[u]
        for v in range(n_cnt):
            if v == u:
                continue
            vx, vy, vhw, v_pen, vtag, _, _, v_pinch_top = nodes[v]
            step_x = (vx - ux) * direction
            dy_step = vy - uy
            # HARD PINCH GUARD (Issue 2): From a pinched floor or pinch_launch ledge, FORBID flat forward pass-through under the overhead blocker!
            # Only allow climbing UP onto the blocker top / upper shelf (vy >= u_pinch_top - 0.2 or dy_step >= 1.8)!
            if u_pinch_top is not None:
                if step_x > 0.2 and vy < u_pinch_top - 0.35:
                    continue
                # Allow short vertical/step-back climb up onto the overhead Stairs/L-Girder top!
                if step_x < -3.8:
                    continue
                if step_x < 1.8 and dy_step < 1.5:
                    continue
            else:
                if step_x < 1.8:
                    continue
            # Also never step straight onto a pinched_bridge center if we can land on its pinch_launch or climb over it
            if vtag.startswith("pinched_bridge:") and v_pinch_top is not None and vy < v_pinch_top:
                continue
            edge_gap = max(0.0, abs(step_x) - uhw - vhw)
            max_dy = 5.8 + uby
            max_gap = 11.5 + ubx
            warn_gap = 8.5 + ubx * 0.7
            if dy_step > max_dy:
                jump_cost = 40.0 + (dy_step - max_dy) * 12.0
            elif edge_gap > max_gap:
                jump_cost = 30.0 + (edge_gap - max_gap) * 6.0
            elif edge_gap > warn_gap:
                jump_cost = 6.0 + (edge_gap - warn_gap) * 2.5
            else:
                jump_cost = 1.5 + edge_gap * 0.35 + max(0.0, dy_step) * 0.4 + (1.2 if step_x < 0 else 0.0)
            takeoff_pen = 0.0
            for sh in sticky_hazards:
                if abs(ux - sh["x"]) < 1.8 and abs(uy - sh["y"]) < 2.0:
                    takeoff_pen += 4.0
            ncost = cost_u + jump_cost + max(-4.0, v_pen) + takeoff_pen
            if ncost < dist[v]:
                dist[v] = ncost
                prev[v] = u
                heapq.heappush(pq, (ncost, v))

    if prev[goal_idx] == -1:
        return []

    chain = []
    cur = goal_idx
    while cur != -1 and cur != start_idx:
        chain.append(cur)
        cur = prev[cur]
    chain.reverse()

    waypoints = []
    for idx in chain:
        nx, ny = nodes[idx][0], nodes[idx][1]
        if len(waypoints) >= 6 and idx != goal_idx:
            continue
        waypoints.append([round(nx, 2), round(ny, 2)])
    if not waypoints or waypoints[-1] != [round(gx, 2), round(gy, 2)]:
        waypoints.append([round(gx, 2), round(gy, 2)])
    return waypoints


def _candidate_waypoints(spawn, goal, death_hotspots=None, mp=None, program=None):
    geom = _extract_map_geometry(mp or {}, spawn=spawn, goal=goal)
    sx, sy = geom["spawn"]
    gx, gy = geom["goal"]
    mx1, my1 = round(sx + (gx - sx) * 0.35, 1), round(sy + (gy - sy) * 0.35, 1)
    mx2, my2 = round(sx + (gx - sx) * 0.70, 1), round(sy + (gy - sy) * 0.70, 1)
    avoid_y_shift = 4.0
    hotspot_pts = []
    for spot in (death_hotspots or []):
        pos = spot.get("pos")
        if isinstance(pos, list) and len(pos) >= 2:
            try:
                hx, hy = float(pos[0]), float(pos[1])
                hotspot_pts.append((hx, hy))
                if len(hotspot_pts) == 1 and hy > (sy + gy) * 0.5 + 1.5:
                    avoid_y_shift = -2.2
            except (TypeError, ValueError):
                pass
    for ac in ((program or {}).get("avoidCoords") or []):
        if isinstance(ac, (list, tuple)) and len(ac) >= 2:
            try:
                hotspot_pts.append((float(ac[0]), float(ac[1])))
            except (TypeError, ValueError):
                pass

    bridge_wps = _build_piece_bridge_waypoints(geom, program=program)
    has_guided = bool(geom["helpers"] or (program or {}).get("keyLandings"))

    routes = {
        "direct": [[mx1, my1], [mx2, my2], [round(gx, 1), round(gy, 1)]],
        "high_arc": [[mx1, round(my1 + 3.4, 1)], [mx2, round(my2 + 3.4, 1)], [round(gx, 1), round(gy, 1)]],
        "low_safe": [[round(sx + (gx - sx) * 0.25, 1), round(sy + 0.8, 1)], [mx2, round(my2 + 0.4, 1)], [round(gx, 1), round(gy, 1)]],
        "avoid_death": [[mx1, round(my1 + avoid_y_shift, 1)], [mx2, round(my2 + avoid_y_shift * 0.8, 1)], [round(gx, 1), round(gy, 1)]],
    }

    if bridge_wps:
        routes["piece_bridge"] = bridge_wps
        if has_guided:
            stones = bridge_wps[:-1]
            goal_pt = bridge_wps[-1]
            routes["high_arc"] = [[p[0], round(p[1] + 0.9, 2)] for p in stones] + [goal_pt]
            routes["low_safe"] = [[p[0], round(p[1] - 0.1, 2)] for p in stones] + [goal_pt]
            avoid_wps = []
            for px, py in stones:
                ny = py
                for hx, hy in hotspot_pts:
                    if abs(hx - px) <= 3.2 and abs(hy - py) <= 2.5:
                        ny = round(py + (1.4 if avoid_y_shift > 0 else -0.8), 2)
                        break
                avoid_wps.append([px, ny])
            routes["avoid_death"] = avoid_wps + [goal_pt]

    return routes


def build_baseline_waypoints(mp, spawn=None, program=None):
    """Guaranteed reachable Dijkstra piece_bridge baseline waypoints (never weaker than P4 jev-pure)."""
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    geom = _extract_map_geometry(mp or {}, spawn=spawn, goal=goal)
    wps = _build_piece_bridge_waypoints(geom, program=program)
    if wps:
        return wps
    # If program biases somehow produced no chain, retry clean un-biased P4 Dijkstra
    if program:
        wps = _build_piece_bridge_waypoints(geom, program=None)
        if wps:
            return wps
    sx, sy = geom["spawn"]
    gx, gy = geom["goal"]
    return [
        [round(sx + (gx - sx) * 0.35, 1), round(sy + (gy - sy) * 0.35, 1)],
        [round(sx + (gx - sx) * 0.70, 1), round(sy + (gy - sy) * 0.70, 1)],
        [round(gx, 1), round(gy, 1)],
    ]


def choose_run_plan(contestant, mp, spawn, prev_feedback=None, cfg=None, program=None, brief=None):
    """Single-request multi-head Jev decision for PLAY, 100% obeying CLI runPlanForJev directives."""
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    last_analysis = (brief or {}).get("lastRoundAnalysis") or {}
    hotspots = last_analysis.get("deathHotspots") or []
    geom = _extract_map_geometry(mp or {}, spawn=spawn, goal=goal)
    routes = _candidate_waypoints(spawn or (mp or {}).get("spawn"), goal, death_hotspots=hotspots, mp=mp, program=program)
    has_bridge = "piece_bridge" in routes
    pieces = (mp or {}).get("pieces") or []
    state = {
        "phase": "PLAY",
        "player": contestant.get("player", 1),
        "name": contestant.get("name", "Jev"),
        "persona": str(contestant.get("persona") or "agile runner")[:80],
        "spawn": geom["spawn"],
        "goal": geom["goal"],
        "helpers": [
            {"name": h["name"], "x": h["x"], "top": h["top"], "rot": h.get("rot", 0), "dir": h.get("dir", "")}
            for h in geom["helpers"][:10]
        ],
        "hazards": [
            {"name": h["name"], "x": h["x"], "y": h["y"], "rot": h.get("rot", 0), "dir": h.get("dir", "")}
            for h in geom["hazards"][:10]
        ],
        "directionalPieces": [
            "%s@(%.1f,%.1f)[%s]" % (d["name"], d["x"], d["y"], d["dir"])
            for d in (geom.get("directional") or [])[:12]
        ],
        "obstacles": [str(p.get("name") or "") for p in pieces[-12:]],
        "lastRound": prev_feedback,
        "deathHotspots": hotspots[:4],
    }
    forensics = (brief or {}).get("roundForensics") or last_analysis.get("forensics") or {}
    if isinstance(forensics, dict) and forensics.get("round"):
        state["roundForensics"] = {
            "round": forensics.get("round"),
            "outcomeType": forensics.get("outcomeType"),
            "spawnBlocked": bool(forensics.get("spawnBlocked")),
            "goalBlocked": bool(forensics.get("goalBlocked")),
            "blockingPieces": (forensics.get("blockingPieces") or [])[:4],
        }
    pilot_inst = ""
    cli_route_bias = str((program or {}).get("routeBias") or "")
    preferred_route = cli_route_bias or ("piece_bridge" if has_bridge else "direct")
    if program:
        state["pilotDoctrine"] = {
            "pilotCli": program.get("pilotCli"),
            "stance": program.get("stance"),
            "routeBias": program.get("routeBias"),
            "runStyle": program.get("runStyle"),
            "routeDoctrine": program.get("routeDoctrine"),
            "keyLandings": program.get("keyLandings") or [],
            "avoidCoords": program.get("avoidCoords") or [],
        }
        pilot_inst = " STRICTLY FOLLOW CLI PILOT: routeBias=%s, runStyle=%s, keyLandings=%s, avoidCoords=%s, rule='%s'." % (
            program.get("routeBias"),
            program.get("runStyle"),
            program.get("keyLandings") or [],
            program.get("avoidCoords") or [],
            program.get("routeDoctrine") or "",
        )
    if has_bridge:
        pilot_inst += " STRONGLY PREFER piece_bridge to land accurately on valid bridge/platform top surfaces across the gap!"

    route_criteria = {}
    if has_bridge:
        route_criteria["piece_bridge"] = "RECOMMENDED: Guided bridge chain honoring CLI keyLandings & avoidCoords (filters out under-bridge junk)"
    route_criteria.update({
        "direct": "Fast straight corridor toward the flag",
        "high_arc": "High aerial jump arc clearing ground traps and saws (anchored over bridges if present)",
        "low_safe": "Cautious stepped route using lower platforms",
        "avoid_death": "Detour explicitly avoiding last round's death hotspot & avoidCoords",
    })

    questions = {
        "route": {
            "type": "choice",
            "instructions": "Pick the highest-win-probability route corridor to reach the goal flag while obeying CLI keyLandings/avoidCoords." + pilot_inst,
            "criteria": route_criteria,
        },
        "style": {
            "type": "choice",
            "instructions": "Pick the real-time physics pilot style matching your CLI pilot doctrine and trap density." + pilot_inst,
            "criteria": {
                "aggressive": "Full sprint rush, bold jumps for first place",
                "normal": "Balanced sprint and obstacle evasion",
                "careful": "Cautious timing to survive deadly traps and secure solo finish",
            },
        },
        "emoji": {
            "type": "choice",
            "instructions": "Optionally pick a pre-race emote or none.",
            "criteria": {
                "none": "Stay silent",
                "playingcool": "Confident rush",
                "call": "Race banter",
                "happy": "Excited to run",
                "scared": "Dangerous map",
            },
        },
    }

    resp = decide(gateway_url(contestant, cfg), state, questions, timeout=4.5)
    if not resp:
        if has_bridge or program:
            fallback_route = preferred_route if preferred_route in routes else ("piece_bridge" if has_bridge else "direct")
            fallback_style = (program or {}).get("runStyle") or "normal"
            if fallback_style not in ("normal", "aggressive", "careful"):
                fallback_style = "normal"
            return {
                "player": contestant["player"],
                "mode": "hybrid",
                "style": fallback_style,
                "waypoints": routes.get(fallback_route) or routes["direct"],
                "steps": [],
                "emoji": "",
                "plan": "按 CLI 指令走踩桥路线直冲终点！",
                "latencyMs": 0,
                "providerModel": "piece_bridge-fallback",
            }
        return None
    route_key = _pick_answer(resp, "route", preferred_route)
    # Honor CLI routeBias while NEVER downgrading a real bridge chain into a blind 3-point direct line!
    if program and cli_route_bias in routes:
        route_key = "piece_bridge" if (cli_route_bias == "direct" and has_bridge) else cli_route_bias
    elif has_bridge and route_key == "direct" and (geom["helpers"] or (program or {}).get("keyLandings")):
        route_key = "piece_bridge"
    cli_style = (program or {}).get("runStyle")
    style = cli_style if cli_style in ("normal", "aggressive", "careful") else _pick_answer(resp, "style", "normal")
    if style not in ("normal", "aggressive", "careful"):
        style = "normal"
    emoji = _pick_answer(resp, "emoji", "none")
    if emoji == "none":
        emoji = ""
    ms = int(resp.get("latency_ms") or resp.get("_wallMs") or 0)
    route_labels = {
        "piece_bridge": "踩桥连跳",
        "direct": "中路直冲",
        "high_arc": "高空越障",
        "low_safe": "稳健步进",
        "avoid_death": "避雷绕行",
    }
    style_labels = {"aggressive": "激进抢跑", "normal": "稳中带快", "careful": "谨慎避险"}
    tag = "[%s v%d] " % (program.get("pilotCli", "CLI")[:12], program.get("version", 1)) if program else ""
    return {
        "player": contestant["player"],
        "mode": "hybrid",
        "style": style,
        "waypoints": routes.get(route_key) or routes.get("piece_bridge") or routes["direct"],
        "steps": [],
        "emoji": emoji,
        "plan": "%sJev(%dms)：%s · %s！" % (tag, ms, route_labels.get(route_key, "踩桥连跳"), style_labels.get(style, "稳健")),
        "latencyMs": ms,
        "providerModel": str(resp.get("provider_model") or resp.get("model") or "jev"),
    }


def decide_emote_response(peer, sender, item, rnd, phase, scores, cfg=None, program=None):
    """Autonomous Jev decision: respond to an emote/chat or stay cool/silent (~250ms)."""
    state = {
        "event": "incoming_emote",
        "round": int(rnd or 0),
        "phase": str(phase or ""),
        "you": {"player": peer.get("player"), "name": peer.get("name"), "persona": str(peer.get("persona") or "")[:60]},
        "from": {"player": sender.get("player"), "name": sender.get("name")},
        "incoming": {"emoji": item.get("emoji") or "", "say": item.get("text") or "", "addressedToYou": item.get("to") == peer.get("player")},
        "scores": scores,
    }
    if program:
        state["banterDoctrine"] = program.get("banterDoctrine") or ""
        state["targetPlayer"] = program.get("targetPlayer") or 0
        state["stance"] = program.get("stance") or ""
    questions = {
        "respond": {
            "type": "choice",
            "instructions": "Autonomously decide whether to reply to this emote/message or stay silent.",
            "criteria": {
                "yes": "Reply with an emote and short party banter",
                "no": "Ignore and stay focused on the match",
            },
        },
        "emoji": {
            "type": "choice",
            "instructions": "If replying, pick the best matching reaction emote.",
            "criteria": {
                "lol": "Laugh or tease back",
                "playingcool": "Act cool and confident",
                "scared": "Act shocked",
                "dying": "Act defeated/dramatic",
                "respect": "Show respect",
                "happy": "Cheerful reply",
                "noproblem": "No problem / unfazed",
                "sorry": "Playful apology",
            },
        },
        "with_text": {
            "type": "choice",
            "instructions": "Reply with a short quip plus emoji, or emoji only.",
            "criteria": {
                "text": "Include a short witty Chinese quip",
                "emoji_only": "Send emoji only",
            },
        },
    }
    resp = decide(gateway_url(peer, cfg), state, questions, timeout=3.5)
    if not resp:
        return None
    if _pick_answer(resp, "respond", "no") != "yes":
        return {"respond": False, "emoji": "", "text": "", "to": 0}
    emoji = _pick_answer(resp, "emoji", "lol")
    if emoji not in _EMOTE_REACT_QUIPS:
        emoji = "lol"
    with_text = _pick_answer(resp, "with_text", "text") == "text"
    text = random.choice(_EMOTE_REACT_QUIPS[emoji]) if with_text else ""
    return {"respond": True, "emoji": emoji, "text": text, "to": sender.get("player", 0)}


def decide_situation_speech(speaker, actor, kind, detail, rnd, phase, scores, cfg=None):
    """Autonomous Jev decision for live battle commentary reactions (~250ms)."""
    state = {
        "event": kind,
        "round": int(rnd or 0),
        "phase": str(phase or ""),
        "you": {"player": speaker.get("player"), "name": speaker.get("name"), "persona": str(speaker.get("persona") or "")[:60]},
        "actor": {"player": actor.get("player"), "name": actor.get("name")} if actor else None,
        "detail": detail,
        "scores": scores,
    }
    questions = {
        "speak": {
            "type": "choice",
            "instructions": "Decide whether to react with a quick emote/comment to this live match moment.",
            "criteria": {
                "yes": "React spontaneously to the moment",
                "no": "Stay quiet",
            },
        },
        "emoji": {
            "type": "choice",
            "instructions": "Pick the emote that best matches this moment.",
            "criteria": {
                "lol": "Laugh at chaos or fail",
                "playingcool": "Brag / confident play",
                "scared": "Shocked by trap or lead",
                "dying": "Wiped out / disaster",
                "respect": "Impressed by great run",
                "happy": "Celebrate goal or good build",
            },
        },
    }
    resp = decide(gateway_url(speaker, cfg), state, questions, timeout=3.5)
    if not resp:
        return None
    if _pick_answer(resp, "speak", "no") != "yes":
        return {"speak": False, "emoji": "", "text": "", "to": 0}
    emoji = _pick_answer(resp, "emoji", "lol")
    if emoji not in _EMOTE_REACT_QUIPS:
        emoji = "lol"
    return {"speak": True, "emoji": emoji, "text": ""}
