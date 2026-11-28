"""Gundam Cockpit: System-2 CLI Strategist -> System-1 Jev ~300ms Tactical Engine.

Allows up to 4 independent external CLIs (e.g. OpenCode/Claude, MiMo, DeepSeek,
Codex, Gemini, OpenMausBot) to inspect live battlefield mind-game intelligence
and dynamically author/hot-swap structured Strategy Programs for each Jev seat
without blocking the ~300ms real-time match loop.
"""
import copy
import json
import threading
import time
import urllib.request

import knowledge

STANCES = (
    "build_tricky_path",
    "sabotage_leader",
    "break_too_easy",
    "rush_solo",
    "trap_chokepoint",
    "demolish_blockade",
    "survival_counter",
)
STANCE_LABELS = {
    "build_tricky_path": "修窄路抢独过",
    "sabotage_leader": "截杀领跑者",
    "break_too_easy": "破局下死手",
    "rush_solo": "独过冲暴击",
    "trap_chokepoint": "封锁咽喉道",
    "demolish_blockade": "定点炸路障",
    "survival_counter": "稳健反制流",
}
CORE_GAME_RULE = (
    "【核心博弈铁律：保己过、卡他人、防全过、忌全死】"
    "1) 必须保证自己能通过：若地图未打通或全员摔死(Falling/World)，绝对禁止拿炸弹炸毁唯一通路，必须优先补木板/楼梯/弹簧/平台搭路（优先造窄跳点或高难度路径，保证自己能过而对手难跟）；"
    "2) 绝不能让所有人轻松通过（全员过关=0分白跑）：一旦有可走通路或上轮全员过关，必须在保证自己仍能过的前提下精准布设电锯/弩箭/尖刺/黑洞卡死对手；"
    "3) 既不能全员团灭也不能全员过关，最高目标是自己稳过并淘汰对手抢独过+9暴击分！"
)
ZONE_BIASES = ("any", "goal_approach", "mid_chokepoint", "spawn_front", "high_route")
ROUTE_BIASES = ("piece_bridge", "direct", "high_arc", "low_safe", "avoid_death")
RUN_STYLES = ("normal", "aggressive", "careful")

_TRAP_KEYWORDS = (
    "spike", "saw", "barb", "wire", "crossbow", "black", "flame", "fire", "hockey",
    "wrecking", "arrow", "punch", "plant", "laser", "cannon", "thwomp", "bee", "hive",
    "boxing", "glove", "spinning death", "blade", "projectile", "puck", "launcher", "tennis",
    "swinging", "axe", "hydrant", "shooter", "ice", "honey",
    "pendulum", "treadmill",
)
_BRIDGE_KEYWORDS = (
    "block", "girder", "stair", "hay", "wood", "plank", "platform", "crate",
    "coin", "spring", "fan", "blower", "teleporter", "scaffold", "mover", "longdistancemove",
    "dancingmover", "moving", "beam", "steel", "seesaw", "teeter", "ferris",
    "elevator", "ramp", "ledge", "barrel", "bridge", "spinning tire", "smoothrotate",
    "trap door", "paperairplane", "paper airplane",
)
_BOMB_KEYWORDS = ("bomb",)
# True falling/pit causes ONLY — "not moving", "stuck", "timeout" are blockade/stall causes, NOT missing-bridge falls!
_TRUE_FALLING_CAUSES = ("falling", "world", "pit", "void")
_STUCK_CAUSES = ("not moving", "stuck", "timeout", "")
_FALLING_CAUSES = _TRUE_FALLING_CAUSES


def classify_piece(name):
    low = str(name or "").lower()
    if "spraypaint" in low or "paint" in low:
        return "other"
    if any(k in low for k in _BOMB_KEYWORDS):
        return "bomb"
    # Ground-truth explicit overrides verified via /audit/pieces (103 playable prefabs):
    # - "(Glue 1/2/3)" suffix marks attachable sockets on SAFE moving platforms (Ferris Wheel, Floating/Horizontal Moving Platform, etc.), NOT traps!
    # - "Seesaw" contains "saw"; "PaperAirplaneShooter" is U=PLATFORM (rideable planes); "Trap Door" is U=PLATFORM;
    #   "Spinning Tire" & "SmoothRotate" are U=MOVINGPLATFORM; "UpBlower" is lift helper;
    #   "PunchingBlock" is U=TRAP (must NOT match "block"); "One Way Door"/"Automatic Door" are vertical gates ("other").
    if any(k in low for k in ("one way door", "oneway", "automatic door")):
        return "other"
    if "punching" in low:
        return "trap"
    if "fire hydrant" in low or "hydrant" in low:
        return "trap"
    if "seesaw" in low or "trap door" in low or "paperairplane" in low or "paper airplane" in low:
        return "bridge"
    if "spinning tire" in low or "smoothrotate" in low or "ferris" in low or "blower" in low:
        return "bridge"
    if any(k in low for k in ("floating platform", "horizontal moving platform", "longdistancemove", "diagonalmover", "dancingmover")):
        return "bridge"
    if any(k in low for k in _TRAP_KEYWORDS):
        return "trap"
    if any(k in low for k in _BRIDGE_KEYWORDS):
        return "bridge"
    return "other"


class CockpitRegistry:
    """Thread-safe store of live Gundam Strategy Programs & battlefield analysis."""

    def __init__(self):
        self._lock = threading.Lock()
        self._programs = {}  # player (1..4) -> current program dict
        self._seat_names = {}  # player (1..4) -> renamed display name persisted across match starts
        self._history = {}   # player -> list of compact past program snapshots
        self._last_analysis = {}  # latest round mind-game diagnostics
        self._round_history = []  # last 10 rounds diagnostics
        self._last_forensics = {}  # latest round detailed failure forensics & hard blockade diagnosis
        self._forensics_history = []  # last 10 rounds compact forensic trends

    def reset_match(self):
        """Reset per-match round diagnostics while keeping registered CLI pilots and renamed seats."""
        with self._lock:
            self._last_analysis = {}
            self._round_history.clear()
            self._last_forensics = {}
            self._forensics_history.clear()

    def reset_all(self):
        with self._lock:
            self._programs.clear()
            self._seat_names.clear()
            self._history.clear()
            self._last_analysis = {}
            self._round_history.clear()
            self._last_forensics = {}
            self._forensics_history.clear()

    def clear_seat(self, player):
        """Remove any cached CLI program and renamed display name for a pure-Jev seat."""
        p = int(player)
        with self._lock:
            self._programs.pop(p, None)
            self._seat_names.pop(p, None)
            self._history.pop(p, None)

    def renamed_name(self, player):
        with self._lock:
            return self._seat_names.get(int(player))

    def get_program(self, player):
        with self._lock:
            prog = self._programs.get(int(player))
            return copy.deepcopy(prog) if prog else None

    def snapshot(self):
        with self._lock:
            return {
                str(p): copy.deepcopy(prog)
                for p, prog in sorted(self._programs.items())
            }

    def last_analysis(self):
        with self._lock:
            return copy.deepcopy(self._last_analysis)

    def last_forensics(self):
        with self._lock:
            return copy.deepcopy(self._last_forensics)

    def recent_forensics(self, limit=5):
        with self._lock:
            return copy.deepcopy(self._forensics_history[-max(1, int(limit)):])

    def record_round_analysis(self, rnd, results, scores, roster, placed_pieces=None, mp=None, sim_players=None):
        """Analyze round outcome + per-seat trajectory forensics & hard blockade diagnosis."""
        goal_rows = [r for r in (results or []) if r.get("goal")]
        dead_rows = [r for r in (results or []) if not r.get("goal")]
        total = len(results or [])
        name_by_p = {c["player"]: c["name"] for c in (roster or [])}

        # Map geometry & placed pieces
        mp_dict = mp if isinstance(mp, dict) else {}
        spawn_raw = mp_dict.get("spawn") if isinstance(mp_dict.get("spawn"), dict) else {}
        goal_raw = mp_dict.get("goal") if isinstance(mp_dict.get("goal"), dict) else {}
        has_map_coords = (
            isinstance(spawn_raw.get("x"), (int, float))
            and isinstance(spawn_raw.get("y"), (int, float))
            and isinstance(goal_raw.get("x"), (int, float))
            and isinstance(goal_raw.get("y"), (int, float))
        )
        sx = float(spawn_raw.get("x", -29.0)) if has_map_coords else None
        sy = float(spawn_raw.get("y", -9.0)) if has_map_coords else None
        gx = float(goal_raw.get("x", 18.6)) if has_map_coords else None
        gy = float(goal_raw.get("y", -9.7)) if has_map_coords else None
        direction = (1.0 if gx >= sx else -1.0) if has_map_coords else 1.0
        span_x = max(1.0, abs(gx - sx)) if has_map_coords else 1.0

        map_pieces = []
        for p_item in (mp_dict.get("pieces") or []):
            if not isinstance(p_item, dict):
                continue
            try:
                px = float(p_item.get("x"))
                py = float(p_item.get("y"))
            except (TypeError, ValueError):
                continue
            if py < -40.0:
                continue
            nm = str(p_item.get("name") or p_item.get("piece") or "")
            if not nm:
                continue
            rot_val = int(p_item.get("rot") or 0)
            geom = p_item.get("geometry") if isinstance(p_item.get("geometry"), dict) else {}
            occ = geom.get("occupiedBounds")
            solid_subs = []
            for sb in (geom.get("solidSubBoxes") or []):
                if isinstance(sb, (list, tuple)) and len(sb) == 4:
                    try:
                        solid_subs.append([float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])])
                    except (TypeError, ValueError):
                        pass
            if not solid_subs and isinstance(geom.get("colliders"), list):
                for col in geom.get("colliders") or []:
                    if isinstance(col, dict) and not col.get("trigger") and isinstance(col.get("bounds"), (list, tuple)) and len(col["bounds"]) == 4:
                        try:
                            solid_subs.append([float(col["bounds"][0]), float(col["bounds"][1]), float(col["bounds"][2]), float(col["bounds"][3])])
                        except (TypeError, ValueError):
                            pass
            if isinstance(occ, (list, tuple)) and len(occ) == 4:
                try:
                    pl, pb, pr, pt_b = float(occ[0]), float(occ[1]), float(occ[2]), float(occ[3])
                    pw, ph = max(0.2, pr - pl), max(0.2, pt_b - pb)
                except (TypeError, ValueError):
                    pw = float(p_item.get("w") or 2.0)
                    ph = float(p_item.get("h") or 1.0)
                    if 45 <= abs(rot_val) % 180 <= 135:
                        pw, ph = ph, pw
                    pl, pb, pr, pt_b = px - pw * 0.5, py - ph * 0.5, px + pw * 0.5, py + ph * 0.5
            else:
                # Infer standard UCH dimensions when w/h omitted (e.g. Stairs 4x4, L-Girder 4x4, 6-Block 6x1)
                low_nm = nm.lower()
                default_w, default_h = 2.0, 1.0
                if "stair" in low_nm or "girder" in low_nm:
                    default_w, default_h = 4.0, 4.0
                elif "hay" in low_nm:
                    default_w, default_h = 3.0, 3.0
                elif "barrel" in low_nm:
                    default_w, default_h = 2.0, 2.0
                elif "6-block" in low_nm:
                    default_w, default_h = 6.0, 1.0
                elif "5-block" in low_nm:
                    default_w, default_h = 5.0, 1.0
                elif "4-block" in low_nm:
                    default_w, default_h = 4.0, 1.0
                elif "triple" in low_nm or "treadmill" in low_nm:
                    default_w, default_h = 3.0, 1.0
                elif "double" in low_nm or "trap door" in low_nm:
                    default_w, default_h = 2.0, 1.0
                elif low_nm == "block":
                    default_w, default_h = 1.0, 1.0
                pw = float(p_item.get("w") or default_w)
                ph = float(p_item.get("h") or default_h)
                if 45 <= abs(rot_val) % 180 <= 135:
                    pw, ph = ph, pw
                pl, pb, pr, pt_b = px - pw * 0.5, py - ph * 0.5, px + pw * 0.5, py + ph * 0.5
            if not solid_subs:
                solid_subs = [[pl, pb, pr, pt_b]]
            map_pieces.append({
                "name": nm,
                "label": knowledge.describe({"name": nm})["label"],
                "category": classify_piece(nm),
                "unityCategory": str(p_item.get("category") or ""),
                "killType": str(p_item.get("killType") or ""),
                "x": round(px, 2),
                "y": round(py, 2),
                "rot": rot_val,
                "w": round(pw, 2),
                "h": round(ph, 2),
                "left": round(pl, 2),
                "bottom": round(pb, 2),
                "right": round(pr, 2),
                "top": round(pt_b, 2),
                "solidSubBoxes": solid_subs,
            })

        def _is_supporting_floor(p_obj, ref_x, ref_y):
            """True when p_obj is a horizontal walkable floor bridge sitting directly underneath stuck players' feet."""
            if not p_obj or ref_x is None or ref_y is None:
                return False
            low_p = p_obj["name"].lower()
            is_flat_bridge = (
                (p_obj["category"] == "bridge" or "treadmill" in low_p)
                and p_obj["w"] >= 1.9
                and p_obj["h"] <= 1.35
            )
            if not is_flat_bridge:
                return False
            # Player standing on floor has feet at floor.top, center ~0.4..0.6u above floor.top
            feet_aligned = (ref_y - 2.0) <= p_obj["top"] <= (ref_y + 0.45)
            horiz_under = (p_obj["left"] - 1.5) <= ref_x <= (p_obj["right"] + 1.5)
            return feet_aligned and horiz_under

        def _pinch_clearance_between(floor_p, other_p):
            """Return minimal vertical clearance (other_bottom - floor_top) if other_p pinches passage above floor_p, else None."""
            if not floor_p or not other_p or other_p is floor_p:
                return None
            if other_p["category"] == "bomb":
                return None
            fl, fr, ft = floor_p["left"], floor_p["right"], floor_p["top"]
            best_cl = None
            for sb in (other_p.get("solidSubBoxes") or [[other_p["left"], other_p["bottom"], other_p["right"], other_p["top"]]]):
                sl, sbot, sr, stop = sb[0], sb[1], sb[2], sb[3]
                if sr <= fl - 0.6 or sl >= fr + 0.6:
                    continue
                if stop <= ft + 0.25:
                    continue
                cl = sbot - ft
                if -0.45 <= cl < 1.75:
                    if best_cl is None or cl < best_cl:
                        best_cl = cl
            return round(best_cl, 2) if best_cl is not None else None

        def _detect_pinch_and_floors(ref_x, ref_y):
            """Separate supporting floor bridges from true overhead/forward pinch blockers near (ref_x, ref_y)."""
            floors = [p for p in map_pieces if _is_supporting_floor(p, ref_x, ref_y)]
            floor_ids = {id(f) for f in floors}
            pinch_hits = []
            for f in floors:
                for q in map_pieces:
                    if id(q) in floor_ids:
                        continue
                    cl = _pinch_clearance_between(f, q)
                    if cl is not None:
                        dist = ((q["x"] - ref_x) ** 2 + (q["y"] - (ref_y + 1.5)) ** 2) ** 0.5
                        pinch_hits.append((cl, dist, q, f))
            pinch_hits.sort(key=lambda row: (row[0], row[1]))
            return floors, pinch_hits

        samples_by_p = {}
        seg_stats_by_p = {}
        for srow in (sim_players or []):
            if isinstance(srow, dict) and srow.get("player") is not None:
                sp_num = int(srow["player"])
                samples_by_p[sp_num] = srow.get("samples") or []
                if isinstance(srow.get("segmentStats"), dict):
                    seg_stats_by_p[sp_num] = copy.deepcopy(srow["segmentStats"])

        def _piece_ref(p_obj):
            if not p_obj:
                return None
            return {
                "name": p_obj["name"],
                "label": p_obj["label"],
                "x": p_obj["x"],
                "y": p_obj["y"],
                "rot": p_obj["rot"],
            }

        def _find_killer_or_blocker(outcome, cause_low, ref_x, ref_y):
            if not map_pieces or ref_x is None or ref_y is None:
                return None
            if outcome == "trap_killed" and cause_low:
                if cause_low not in ("trap", "hit", "dead"):
                    matched = [
                        p for p in map_pieces
                        if (cause_low in p["name"].lower() or p["name"].lower() in cause_low)
                        and ((p["x"] - ref_x) ** 2 + (p["y"] - ref_y) ** 2) ** 0.5 <= 7.5
                    ]
                    if matched:
                        matched.sort(key=lambda p: (p["x"] - ref_x) ** 2 + (p["y"] - ref_y) ** 2)
                        return _piece_ref(matched[0])
                traps = [p for p in map_pieces if p["category"] == "trap"]
                if traps:
                    traps.sort(key=lambda p: (p["x"] - ref_x) ** 2 + (p["y"] - ref_y) ** 2)
                    if ((traps[0]["x"] - ref_x) ** 2 + (traps[0]["y"] - ref_y) ** 2) ** 0.5 <= 7.0:
                        return _piece_ref(traps[0])
            if outcome in ("spawn_trapped", "stuck_timeout"):
                floors, pinch_hits = _detect_pinch_and_floors(ref_x, ref_y)
                if pinch_hits:
                    return _piece_ref(pinch_hits[0][2])
                floor_ids = {id(f) for f in floors}
                near = [
                    p for p in map_pieces
                    if id(p) not in floor_ids
                    and -3.0 <= (p["x"] - ref_x) * direction <= 5.5
                    and (ref_y - 1.5) <= p["top"] <= (ref_y + 7.0)
                ]
                if near:
                    # Prefer pieces blocking body/head height directly ahead or overhead
                    near.sort(key=lambda p: (
                        0 if (p["top"] > ref_y + 0.35 and p["bottom"] < ref_y + 2.2) else 1,
                        (p["x"] - (ref_x + 1.0 * direction)) ** 2 + (p["y"] - (ref_y + 1.2)) ** 2,
                    ))
                    return _piece_ref(near[0])
            closest = min(map_pieces, key=lambda p: (p["x"] - ref_x) ** 2 + (p["y"] - ref_y) ** 2)
            if ((closest["x"] - ref_x) ** 2 + (closest["y"] - ref_y) ** 2) ** 0.5 <= 5.5:
                return _piece_ref(closest)
            return None

        # 1) Per-seat trajectory forensics
        player_forensics = []
        for row in (results or []):
            p_num = int(row.get("player") or 0)
            goal_ok = bool(row.get("goal"))
            cause = str(row.get("cause") or ("goal" if goal_ok else "dead"))
            cause_low = cause.strip().lower()
            end_pos = row.get("end")
            end_x = end_y = None
            if isinstance(end_pos, (list, tuple)) and len(end_pos) >= 2:
                try:
                    end_x = round(float(end_pos[0]), 2)
                    end_y = round(float(end_pos[1]), 2)
                except (TypeError, ValueError):
                    end_x = end_y = None

            raw_samples = row.get("samples") if isinstance(row.get("samples"), list) else samples_by_p.get(p_num, [])
            pts = []
            for s in raw_samples or []:
                if isinstance(s, (list, tuple)) and len(s) >= 3:
                    try:
                        pts.append((float(s[1]), float(s[2])))
                    except (TypeError, ValueError):
                        pass
            if end_x is not None and end_y is not None:
                if not pts or abs(pts[-1][0] - end_x) + abs(pts[-1][1] - end_y) > 0.05:
                    pts.append((end_x, end_y))

            start_x = round(pts[0][0], 2) if pts else (round(sx, 2) if has_map_coords else end_x)
            if pts:
                if direction >= 0:
                    best_pt = max(pts, key=lambda pt: pt[0])
                else:
                    best_pt = min(pts, key=lambda pt: pt[0])
                max_x = round(best_pt[0], 2)
                max_y = round(max(pt[1] for pt in pts), 2)
            else:
                max_x = end_x
                max_y = end_y

            progress_x = None
            progress_pct = None
            if has_map_coords and max_x is not None:
                progress_x = round(max(0.0, (max_x - sx) * direction), 2)
                progress_pct = round(min(100.0, max(0.0, progress_x / span_x * 100.0)), 1)

            # Classify per-seat outcome accurately
            if goal_ok:
                outcome = "goal"
            else:
                is_true_fall = cause_low in _TRUE_FALLING_CAUSES
                is_stuck = cause_low in _STUCK_CAUSES
                # Any explicit UCH kill cause (e.g. Thwomp, BarbedWire, Trap, HockeyShooter, Beehive)
                # MUST stay trap_killed even if the dead ragdoll subsequently falls into the abyss!
                is_explicit_kill = bool(cause_low) and (not is_true_fall) and (not is_stuck) and (cause_low not in ("dead", "missing", "unknown"))
                near_spawn_stall = (
                    has_map_coords
                    and progress_x is not None
                    and progress_x < 5.5
                    and (is_stuck or (end_y is not None and end_y > min(sy, gy) - 10.0 and not is_true_fall and not is_explicit_kill))
                )
                deep_abyss = has_map_coords and end_y is not None and end_y < min(sy, gy) - 12.0
                if near_spawn_stall:
                    outcome = "spawn_trapped"
                elif is_explicit_kill:
                    outcome = "trap_killed"
                elif is_true_fall or (deep_abyss and not any(k in cause_low for k in _TRAP_KEYWORDS)):
                    outcome = "fell_gap"
                elif is_stuck:
                    outcome = "stuck_timeout"
                else:
                    outcome = "trap_killed"

            # Stuck / failure reference point (use pre-fall point for fell_gap if available)
            ref_x, ref_y = end_x, end_y
            if outcome == "fell_gap" and pts and has_map_coords:
                above = [pt for pt in pts if pt[1] >= min(sy, gy) - 4.0]
                if above:
                    ref_x, ref_y = round(above[-1][0], 2), round(above[-1][1], 2)
            elif outcome in ("spawn_trapped", "stuck_timeout") and max_x is not None:
                ref_x = max_x
                ref_y = end_y if end_y is not None else max_y

            stuck_zone = [round(ref_x, 1), round(ref_y, 1)] if (not goal_ok and ref_x is not None and ref_y is not None) else None
            killer_or_blocker = None if goal_ok else _find_killer_or_blocker(outcome, cause_low, ref_x, ref_y)

            seg_st = seg_stats_by_p.get(p_num) or (
                copy.deepcopy(row.get("segmentStats")) if isinstance(row.get("segmentStats"), dict) else None
            ) or {
                "enabled": False,
                "total": 0,
                "reached": 0,
                "completed": False,
                "fallbackTriggered": False,
                "fallbackReason": "",
                "resyncs": 0,
                "lastOp": "",
            }
            seg_stats_by_p[p_num] = seg_st

            player_forensics.append({
                "player": p_num,
                "name": name_by_p.get(p_num, "P%s" % p_num),
                "goal": goal_ok,
                "rank": int(row.get("rank") or 0),
                "outcome": outcome,
                "cause": cause,
                "time": round(float(row.get("time") or 0.0), 2),
                "startX": start_x,
                "maxX": max_x,
                "maxY": max_y,
                "progressX": progress_x,
                "progressPct": progress_pct,
                "endX": end_x,
                "endY": end_y,
                "stuckZone": stuck_zone,
                "killerOrBlocker": killer_or_blocker,
                "segmentStats": seg_st,
            })

        # 2) Automatic hard blockade diagnosis: spawnBlocked, goalBlocked, bottleneckZone
        spawn_blocked = False
        goal_blocked = False
        blocking_pieces = []
        supporting_floors = []
        seen_bp = set()
        seen_sf = set()

        def _add_blocking(p_obj, zone, reason, clearance=None):
            key = (p_obj["name"], p_obj["x"], p_obj["y"], p_obj["rot"])
            if key in seen_bp:
                return
            seen_bp.add(key)
            entry = {
                "name": p_obj["name"],
                "label": p_obj["label"],
                "category": p_obj["category"],
                "x": p_obj["x"],
                "y": p_obj["y"],
                "rot": p_obj["rot"],
                "zone": zone,
                "reason": reason,
            }
            if clearance is not None:
                entry["clearance"] = clearance
            blocking_pieces.append(entry)

        def _add_supporting_floor(p_obj):
            key = (p_obj["name"], p_obj["x"], p_obj["y"], p_obj["rot"])
            if key in seen_sf:
                return
            seen_sf.add(key)
            supporting_floors.append({
                "name": p_obj["name"],
                "label": p_obj["label"],
                "x": p_obj["x"],
                "y": p_obj["y"],
                "rot": p_obj["rot"],
                "top": p_obj["top"],
                "left": p_obj["left"],
                "right": p_obj["right"],
            })

        non_goal_pf = [pf for pf in player_forensics if not pf["goal"]]
        stalled_near_spawn = [
            pf for pf in non_goal_pf
            if pf["progressX"] is not None and pf["progressX"] < 5.5
        ]
        trapped_at_spawn = [
            pf for pf in stalled_near_spawn
            if pf["outcome"] in ("spawn_trapped", "stuck_timeout")
        ]
        # Spawn blocked: >=3 players stuck/failed within 5.5u of spawn, OR >=2 spawn_trapped & 0 goals
        if has_map_coords and total >= 2:
            if len(stalled_near_spawn) >= min(3, total) and len(trapped_at_spawn) >= 2:
                spawn_blocked = True
            elif len(trapped_at_spawn) >= 2 and len(goal_rows) == 0:
                spawn_blocked = True

        if spawn_blocked and has_map_coords:
            sp_floors, sp_pinch = _detect_pinch_and_floors(sx + 1.5 * direction, sy)
            sp_floor_ids = {id(f) for f in sp_floors}
            for f_obj in sp_floors:
                _add_supporting_floor(f_obj)
            for cl_val, _, q_obj, _ in sp_pinch[:4]:
                _add_blocking(q_obj, "spawn", "pinch_blocker", clearance=cl_val)
            spawn_near = [
                p for p in map_pieces
                if -4.5 <= (p["x"] - sx) * direction <= 8.5
                and (sy - 4.0) <= p["y"] <= (sy + 9.5)
                and id(p) not in sp_floor_ids
            ]
            spawn_near.sort(key=lambda p: ((p["x"] - (sx + 2.0 * direction)) ** 2 + (p["y"] - (sy + 2.0)) ** 2))
            for p_obj in spawn_near[:8]:
                _add_blocking(p_obj, "spawn", "blocks_spawn_exit")

        # Goal blocked: >=2 players reached near goal (within 6.5u) yet died/stuck AND 0 goals (or >=3 victims) + pieces near goal
        if has_map_coords and total >= 2 and not spawn_blocked:
            near_goal_fail = [
                pf for pf in non_goal_pf
                if pf["maxX"] is not None and abs(pf["maxX"] - gx) <= 6.5
            ]
            goal_near_pieces = [
                p for p in map_pieces
                if abs(p["x"] - gx) <= 6.5 and (gy - 4.0) <= p["y"] <= (gy + 8.5)
            ]
            if goal_near_pieces and (
                (len(near_goal_fail) >= 2 and len(goal_rows) == 0)
                or len(near_goal_fail) >= min(3, total)
            ):
                goal_blocked = True
                goal_near_pieces.sort(key=lambda p: ((p["x"] - gx) ** 2 + (p["y"] - gy) ** 2))
                for p_obj in goal_near_pieces[:6]:
                    _add_blocking(p_obj, "goal", "blocks_goal_entry")

        # Bottleneck zone: densest 5.5-unit X band containing >=3 non-goal players (or >=2 if total==2)
        bottleneck_zone = {
            "active": False,
            "xRange": None,
            "centerX": None,
            "centerY": None,
            "victimCount": 0,
            "dominantOutcome": "",
            "culpritPieces": [],
            "isGap": False,
        }
        fail_pts = []
        for pf in non_goal_pf:
            sz = pf.get("stuckZone")
            if sz and len(sz) >= 2:
                fail_pts.append((sz[0], sz[1], pf["outcome"]))
            elif pf["maxX"] is not None:
                fail_pts.append((pf["maxX"], pf["endY"] if pf["endY"] is not None else (sy if has_map_coords else 0.0), pf["outcome"]))

        min_cluster = min(3, max(2, total)) if total >= 2 else 1
        if len(fail_pts) >= min_cluster:
            best_cluster = []
            for anchor_x, _, _ in fail_pts:
                cl = [pt for pt in fail_pts if anchor_x - 0.5 <= pt[0] <= anchor_x + 5.0]
                if len(cl) > len(best_cluster):
                    best_cluster = cl
            if len(best_cluster) >= min_cluster:
                xs = [pt[0] for pt in best_cluster]
                ys = [pt[1] for pt in best_cluster]
                cx = round(sum(xs) / len(xs), 2)
                cy = round(sum(ys) / len(ys), 2)
                outcome_counts = {}
                for _, _, oc in best_cluster:
                    outcome_counts[oc] = outcome_counts.get(oc, 0) + 1
                dom_outcome = max(outcome_counts, key=lambda k: outcome_counts[k])
                culprits = []
                trap_killed_total = sum(1 for pf in player_forensics if pf["outcome"] == "trap_killed")
                # When dominantOutcome is fell_gap and ZERO players were killed by any trap, treat as an unbridged gap!
                is_gap_bn = dom_outcome == "fell_gap" and (
                    trap_killed_total == 0
                    or not any(p["category"] == "trap" for p in map_pieces if abs(p["x"] - cx) <= 3.5)
                )
                if map_pieces:
                    is_stuck_bn = dom_outcome in ("stuck_timeout", "spawn_trapped")
                    floors_bn, pinch_hits_bn = _detect_pinch_and_floors(cx, cy) if is_stuck_bn else ([], [])
                    floor_ids_bn = {id(f) for f in floors_bn}
                    for f_obj in floors_bn:
                        _add_supporting_floor(f_obj)
                    pinch_ids_bn = set()
                    pinch_cl_map = {}
                    for cl_val, _, q_obj, _ in pinch_hits_bn:
                        pinch_ids_bn.add(id(q_obj))
                        pinch_cl_map[id(q_obj)] = cl_val
                    near_bn = [
                        p for p in map_pieces
                        if abs(p["x"] - cx) <= 5.5
                        and (not has_map_coords or (min(sy, gy) - 4.0 <= p["y"] <= max(sy, gy) + 9.5))
                        and (not is_stuck_bn or id(p) not in floor_ids_bn)
                    ]
                    if is_stuck_bn:
                        # IRON RULE: Overhead/forward pinch blockers rank #1; supporting horizontal floors are NEVER blamed!
                        near_bn.sort(key=lambda p: (
                            0 if id(p) in pinch_ids_bn else (1 if (p["top"] > cy + 0.35 and p["bottom"] < cy + 2.5) else (2 if p["category"] == "trap" else 3)),
                            pinch_cl_map.get(id(p), 9.9),
                            (p["x"] - cx) ** 2 + (p["y"] - (cy + 1.2)) ** 2,
                        ))
                    else:
                        near_bn.sort(key=lambda p: (0 if p["category"] == "trap" else 1, (p["x"] - cx) ** 2 + (p["y"] - cy) ** 2))
                    culprits = [_piece_ref(p) for p in near_bn[:6]]
                    if not spawn_blocked and not goal_blocked and not is_gap_bn:
                        for p_obj in near_bn[:6]:
                            if dom_outcome == "fell_gap" and p_obj["category"] == "bridge":
                                continue
                            if id(p_obj) in pinch_ids_bn:
                                _add_blocking(p_obj, "bottleneck", "pinch_blocker", clearance=pinch_cl_map.get(id(p_obj)))
                            else:
                                _add_blocking(p_obj, "bottleneck", "blocks_bottleneck")
                bottleneck_zone = {
                    "active": True,
                    "xRange": [round(min(xs), 2), round(max(xs), 2)],
                    "centerX": cx,
                    "centerY": cy,
                    "victimCount": len(best_cluster),
                    "dominantOutcome": dom_outcome,
                    "culpritPieces": culprits,
                    "isGap": is_gap_bn,
                }

        # Multi-round streak tracking
        with self._lock:
            prev_fr = copy.deepcopy(self._last_forensics) if self._last_forensics else {}
        is_zero_round = total > 0 and (len(goal_rows) == 0 or len(goal_rows) == total)
        consecutive_zero = (int(prev_fr.get("consecutiveZeroRounds") or 0) + 1) if is_zero_round else 0
        hard_blocked = spawn_blocked or goal_blocked or (
            bottleneck_zone["active"] and not bottleneck_zone["isGap"] and len(goal_rows) == 0
        )
        blocked_since = (int(prev_fr.get("blockedSinceRound") or 0) or int(rnd)) if hard_blocked else 0

        # 3) Accurate outcomeType & tacticalHint (never misclassify spawn_trapped / stuck as wipeout_no_bridge!)
        wipeout_reason = ""
        severity = "normal"
        recommended_action = "normal"
        alert = ""
        bp_desc = ", ".join(
            "%s@(%.1f,%.1f,rot=%d)" % (b["name"], b["x"], b["y"], b["rot"])
            for b in blocking_pieces[:5]
        ) or "起点附近阻挡道具"

        if total > 0 and len(goal_rows) == total:
            outcome_type = "too_easy_zero_pts"
            severity = "warning"
            recommended_action = "trap_chokepoint"
            tactical_hint = (
                "【全员过关 0 分警报】上轮所有人都轻松通过触发「太简单 0 分」！"
                "遵循铁律【保己过、卡他人、防全过】：必须在确保自己依然能通过的前提下，在咽喉跳点或终点前布置致命陷阱制造淘汰！"
            )
            alert = tactical_hint
        elif spawn_blocked:
            outcome_type = "spawn_blocked"
            wipeout_reason = "spawn_physically_blocked"
            severity = "critical"
            recommended_action = "demolish_spawn_blockade"
            avg_max_x = round(sum(pf["maxX"] for pf in stalled_near_spawn if pf["maxX"] is not None) / max(1, len(stalled_near_spawn)), 1)
            alert = (
                "【最高级硬堵点警报·连续%d轮0分】自第%d轮起出生点被彻底封死！%d/%d名选手最远推进不足5.5格（平均maxX=%.1f，出生点x=%.1f）。"
                "堵路元凶：%s。"
                "有炸弹必须立刻轰炸上述堵点坐标清障；无炸弹必须在堵点正上方/起点脱困处搭越障跳板，严禁往远处放无关机关！"
                % (consecutive_zero, blocked_since, len(stalled_near_spawn), total, avg_max_x, sx, bp_desc)
            )
            tactical_hint = alert
        elif goal_blocked:
            outcome_type = "goal_blocked"
            wipeout_reason = "goal_physically_blocked"
            severity = "critical"
            recommended_action = "demolish_goal_blockade"
            alert = (
                "【终点封堵警报·连续%d轮0分】自第%d轮起终点区域被彻底堵死！堵路道具：%s。"
                "有炸弹优先定点爆破终点堵点，无炸弹在终点上方搭高空越障入口！"
                % (consecutive_zero, blocked_since, bp_desc)
            )
            tactical_hint = alert
        elif total > 0 and len(goal_rows) == 0:
            true_falling = sum(1 for pf in player_forensics if pf["outcome"] == "fell_gap")
            stuck_cnt = sum(1 for pf in player_forensics if pf["outcome"] in ("spawn_trapped", "stuck_timeout"))
            trap_cnt = sum(1 for pf in player_forensics if pf["outcome"] == "trap_killed")
            map_trap_cnt = sum(1 for p in map_pieces if p["category"] == "trap")
            map_bridge_cnt = sum(1 for p in map_pieces if p["category"] == "bridge")
            mid_or_late_cnt = sum(
                1 for pf in player_forensics
                if pf["progressPct"] is not None and pf["progressPct"] >= 45.0
            )
            late_trap_victim = any(
                pf["outcome"] == "trap_killed" and pf["progressPct"] is not None and pf["progressPct"] >= 55.0
                for pf in player_forensics
            )
            is_trap_hell = (
                (trap_cnt * 2 >= len(dead_rows))
                or (
                    trap_cnt >= 1
                    and (
                        late_trap_victim
                        or (mid_or_late_cnt >= 2 and map_trap_cnt >= 3)
                        or (map_bridge_cnt >= 4 and map_trap_cnt >= 4)
                        or (bottleneck_zone["active"] and not bottleneck_zone["isGap"])
                    )
                )
            )
            if stuck_cnt >= 2 or (stuck_cnt >= 1 and bottleneck_zone["active"] and not bottleneck_zone["isGap"] and trap_cnt == 0):
                outcome_type = "bottleneck_blocked"
                wipeout_reason = "mid_corridor_blocked"
                severity = "critical"
                recommended_action = "demolish_bottleneck"
                sf_warn = ""
                if supporting_floors:
                    sf_desc = ", ".join("%s@(%.1f,%.1f)" % (sf["name"], sf["x"], sf["y"]) for sf in supporting_floors[:3])
                    sf_warn = "【严禁误炸脚下承重桥：%s！】" % sf_desc
                alert = (
                    "【卡死堵点警报·连续%d轮0分】上轮全员在 x≈%.1f 区域卡死超时（%d人卡死，非缺桥坠崖）！真堵点元凶：%s。%s"
                    "有炸弹必须直击上方/前方真堵点清障，无炸弹在堵点上方搭跳板越障！"
                    % (consecutive_zero, bottleneck_zone["centerX"] or 0.0, stuck_cnt, bp_desc, sf_warn)
                )
                tactical_hint = alert
            elif is_trap_hell:
                outcome_type = "wipeout_trap_hell"
                wipeout_reason = "traps_too_dense"
                severity = "warning" if consecutive_zero < 2 else "critical"
                recommended_action = "demolish_bottleneck"
                tactical_hint = (
                    "【陷阱过密团灭】上轮全员死于机关或被密集陷阱逼入绝境，既没让自己过也没让他人过！"
                    "优先拿炸弹定点拆掉卡死自己路线的致命陷阱，或另搭侧路绕过致命热点，抢独过 +8 暴击分！"
                )
                if bottleneck_zone["active"]:
                    alert = "【致命陷阱死区·连续%d轮0分】%d/%d名选手在 x≈%.1f 被机关团灭（%s），优先炸毁核心陷阱或高空绕行！" % (
                        consecutive_zero, bottleneck_zone["victimCount"], total, bottleneck_zone["centerX"], bp_desc
                    )
            elif true_falling * 2 >= len(dead_rows):
                outcome_type = "wipeout_no_bridge"
                wipeout_reason = "falling_no_path"
                severity = "warning" if consecutive_zero < 2 else "critical"
                recommended_action = "build_bridge"
                tactical_hint = (
                    "【缺路摔死警报·严禁炸桥！】上轮全员摔死(Falling/World)，道路尚未打通！"
                    "绝对不要拿炸弹炸毁现有跳板！必须优先放木板/楼梯/弹簧/平台搭通自己能过的路线（把落脚点设窄或偏高，自己能过但别人容易掉下去）！"
                )
                if bottleneck_zone["active"]:
                    alert = "【断层坠崖警报·连续%d轮0分】%d/%d名选手在 x≈%.1f 处坠崖，必须优先在 x≈%.1f 附近补桥/跳板！" % (
                        consecutive_zero, bottleneck_zone["victimCount"], total, bottleneck_zone["centerX"], bottleneck_zone["centerX"]
                    )
            else:
                outcome_type = "wipeout_trap_hell"
                wipeout_reason = "traps_too_dense"
                severity = "warning" if consecutive_zero < 2 else "critical"
                recommended_action = "demolish_bottleneck"
                tactical_hint = (
                    "【陷阱过密团灭】上轮全员死于机关，既没让自己过也没让他人过！"
                    "优先拿炸弹定点拆掉卡死自己路线的致命陷阱，或另搭侧路绕过致命热点，抢独过 +8 暴击分！"
                )
                if bottleneck_zone["active"]:
                    alert = "【致命陷阱死区·连续%d轮0分】%d/%d名选手在 x≈%.1f 被机关团灭（%s），优先炸毁核心陷阱或高空绕行！" % (
                        consecutive_zero, bottleneck_zone["victimCount"], total, bottleneck_zone["centerX"], bp_desc
                    )
        elif len(goal_rows) == 1:
            outcome_type = "solo_win"
            tactical_hint = "上轮出现独过暴击！保持自己可通的同时，重点封锁上轮赢家的惯用路线并针对领跑者！"
        else:
            outcome_type = "contested"
            tactical_hint = "局势胶着：遵循【保己过、卡他人】，针对领跑者路线布陷阱，同时给自己留好稳过路线。"

        death_hotspots = []
        for row in dead_rows:
            end_pos = row.get("end")
            clean_pos = None
            if isinstance(end_pos, (list, tuple)) and len(end_pos) >= 2:
                try:
                    clean_pos = [round(float(end_pos[0]), 2), round(float(end_pos[1]), 2)]
                except (TypeError, ValueError):
                    clean_pos = None
            pf_match = next((pf for pf in player_forensics if pf["player"] == int(row.get("player") or 0)), None)
            death_hotspots.append({
                "player": row.get("player"),
                "name": name_by_p.get(row.get("player"), "P%s" % row.get("player")),
                "cause": row.get("cause") or "dead",
                "outcome": pf_match["outcome"] if pf_match else "dead",
                "maxX": pf_match["maxX"] if pf_match else None,
                "progressX": pf_match["progressX"] if pf_match else None,
                "time": row.get("time"),
                "pos": clean_pos,
            })

        winners = sorted(
            [
                {
                    "player": row.get("player"),
                    "name": name_by_p.get(row.get("player"), "P%s" % row.get("player")),
                    "rank": row.get("rank") or 1,
                    "time": row.get("time"),
                }
                for row in goal_rows
            ],
            key=lambda x: (x["rank"], x.get("time") or 99),
        )

        forensics = {
            "round": int(rnd),
            "outcomeType": outcome_type,
            "severity": severity,
            "consecutiveZeroRounds": consecutive_zero,
            "blockedSinceRound": blocked_since,
            "spawnBlocked": spawn_blocked,
            "goalBlocked": goal_blocked,
            "alert": alert,
            "recommendedAction": recommended_action,
            "spawn": [round(sx, 2), round(sy, 2)] if has_map_coords else None,
            "goal": [round(gx, 2), round(gy, 2)] if has_map_coords else None,
            "blockingPieces": blocking_pieces,
            "supportingFloors": supporting_floors,
            "bottleneckZone": bottleneck_zone,
            "segmentStats": {str(k): v for k, v in sorted(seg_stats_by_p.items())},
            "players": player_forensics,
        }

        valid_max_xs = [pf["maxX"] for pf in player_forensics if pf["maxX"] is not None]
        valid_prog_xs = [pf["progressX"] for pf in player_forensics if pf["progressX"] is not None]
        compact_forensics = {
            "round": int(rnd),
            "outcomeType": outcome_type,
            "goalCount": len(goal_rows),
            "spawnBlocked": spawn_blocked,
            "goalBlocked": goal_blocked,
            "consecutiveZeroRounds": consecutive_zero,
            "avgMaxX": round(sum(valid_max_xs) / len(valid_max_xs), 1) if valid_max_xs else None,
            "avgProgressX": round(sum(valid_prog_xs) / len(valid_prog_xs), 1) if valid_prog_xs else None,
            "bottleneckX": bottleneck_zone["centerX"] if bottleneck_zone["active"] else None,
            "blockingPieces": ["%s@(%.1f,%.1f)" % (b["name"], b["x"], b["y"]) for b in blocking_pieces[:5]],
            "segmentSummary": {
                str(pf["player"]): {
                    "enabled": bool((pf.get("segmentStats") or {}).get("enabled")),
                    "reached": int((pf.get("segmentStats") or {}).get("reached") or 0),
                    "total": int((pf.get("segmentStats") or {}).get("total") or 0),
                    "fallback": bool((pf.get("segmentStats") or {}).get("fallbackTriggered")),
                    "reason": str((pf.get("segmentStats") or {}).get("fallbackReason") or ""),
                }
                for pf in player_forensics
            },
            "playerSummaries": [
                {
                    "player": pf["player"],
                    "name": pf["name"],
                    "outcome": pf["outcome"],
                    "maxX": pf["maxX"],
                    "progressX": pf["progressX"],
                    "cause": pf["cause"],
                }
                for pf in player_forensics
            ],
        }

        analysis = {
            "round": int(rnd),
            "outcomeType": outcome_type,
            "wipeoutReason": wipeout_reason,
            "tacticalHint": tactical_hint,
            "goalCount": len(goal_rows),
            "deathCount": len(dead_rows),
            "winners": winners,
            "deathHotspots": death_hotspots,
            "placedThisRound": copy.deepcopy(placed_pieces or [])[-8:],
            "scoresAfter": copy.deepcopy(scores or {}),
            "forensics": forensics,
            "at": time.time(),
        }
        with self._lock:
            self._last_analysis = analysis
            self._round_history.append(analysis)
            del self._round_history[:-10]
            self._last_forensics = forensics
            self._forensics_history.append(compact_forensics)
            del self._forensics_history[:-10]
        return analysis

    def set_program(self, arena, player, data):
        """Validate and hot-load a CLI pilot's Gundam Strategy Program for seat `player`."""
        p = int(player)
        if not 1 <= p <= 4:
            return {"ok": False, "error": "player 必须是 1~4 的整数"}

        roster = arena.active_contestants()
        seat = next((c for c in roster if c["player"] == p), None)
        if seat is None:
            return {"ok": False, "error": "未找到活跃席位 %d" % p}
        if seat.get("cliEnabled") is False or seat.get("cliPlacement") is False:
            return {"ok": False, "error": "席位 P%d 已设为纯 Jev 对照组，禁止写入 CLI 策略" % p}

        stance = str(data.get("stance") or "trap_chokepoint").strip()
        if stance not in STANCES:
            return {"ok": False, "error": "stance 无效（%s）；可选：%s" % (stance, ", ".join(STANCES))}

        zone_bias = str(data.get("zoneBias") or "any").strip()
        if zone_bias not in ZONE_BIASES:
            return {"ok": False, "error": "zoneBias 无效（%s）；可选：%s" % (zone_bias, ", ".join(ZONE_BIASES))}

        run_style = str(data.get("runStyle") or "normal").strip()
        if run_style not in RUN_STYLES:
            return {"ok": False, "error": "runStyle 无效（%s）；可选：%s" % (run_style, ", ".join(RUN_STYLES))}

        route_bias = str(data.get("routeBias") or "direct").strip()
        if route_bias not in ROUTE_BIASES:
            return {"ok": False, "error": "routeBias 无效（%s）；可选：%s" % (route_bias, ", ".join(ROUTE_BIASES))}

        target_player = int(data.get("targetPlayer") or 0)
        if not 0 <= target_player <= 4 or target_player == p:
            target_player = 0

        def _clean_list(val):
            if not isinstance(val, list):
                return []
            out = []
            for item in val[:10]:
                s = arena.public_text(str(item or "")).strip()[:32]
                if s and s not in out:
                    out.append(s)
            return out

        def _clean_coords(val, limit=6):
            if not isinstance(val, list):
                return []
            out = []
            for pt in val[:limit]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    try:
                        fx, fy = float(pt[0]), float(pt[1])
                        if -200.0 <= fx <= 200.0 and -200.0 <= fy <= 200.0:
                            out.append([round(fx, 2), round(fy, 2)])
                    except (TypeError, ValueError):
                        pass
            return out

        run_cmd = data.get("runPlanForJev") if isinstance(data.get("runPlanForJev"), dict) else {}
        if run_cmd.get("routeBias") in ROUTE_BIASES and not data.get("routeBias"):
            route_bias = str(run_cmd["routeBias"])
        if run_cmd.get("runStyle") in RUN_STYLES and not data.get("runStyle"):
            run_style = str(run_cmd["runStyle"])
        key_landings = _clean_coords(data.get("keyLandings") if data.get("keyLandings") is not None else run_cmd.get("keyLandings"), limit=6)
        avoid_coords = _clean_coords(data.get("avoidCoords") if data.get("avoidCoords") is not None else run_cmd.get("avoidCoords"), limit=6)
        raw_segments = data.get("segments") if data.get("segments") is not None else run_cmd.get("segments")
        clean_segments = []
        if isinstance(raw_segments, list):
            try:
                import actions
                clean_segments = actions.sanitize_segments(raw_segments)
            except Exception:
                clean_segments = []

        pilot_cli = arena.public_text(str(data.get("pilotCli") or seat.get("name") or ("CLI-P%d" % p))).strip()[:28]
        pilot_model = arena.public_text(str(data.get("pilotModel") or "")).strip()[:40]
        placement_doc = arena.public_text(str(data.get("placementDoctrine") or "")).strip()[:160]
        placement_reason = arena.public_text(str(data.get("placementReason") or "")).strip()[:120]
        route_doc = arena.public_text(str(data.get("routeDoctrine") or run_cmd.get("routeDoctrine") or "")).strip()[:140]
        banter_doc = arena.public_text(str(data.get("banterDoctrine") or "")).strip()[:120]
        mind_log = arena.public_text(str(data.get("mindGameLog") or placement_doc or STANCE_LABELS[stance])).strip()[:90]

        with arena.LOCK:
            rnd = int(arena.STATE.get("round") or 0)

        with self._lock:
            prev = self._programs.get(p)
            ver = (int(prev.get("version") or 0) + 1) if prev else 1
            program = {
                "player": p,
                "seatName": seat.get("name") or ("P%d" % p),
                "pilotCli": pilot_cli,
                "pilotModel": pilot_model,
                "version": ver,
                "stance": stance,
                "stanceLabel": STANCE_LABELS[stance],
                "targetPlayer": target_player,
                "placementDoctrine": placement_doc,
                "placementReason": placement_reason,
                "preferredPieces": _clean_list(data.get("preferredPieces")),
                "avoidPieces": _clean_list(data.get("avoidPieces")),
                "zoneBias": zone_bias,
                "routeDoctrine": route_doc,
                "runStyle": run_style,
                "routeBias": route_bias,
                "keyLandings": key_landings,
                "avoidCoords": avoid_coords,
                "segments": clean_segments,
                "banterDoctrine": banter_doc,
                "mindGameLog": mind_log,
                "round": rnd,
                "updatedAt": time.time(),
            }
            self._programs[p] = program
            hist = self._history.setdefault(p, [])
            hist.append({
                "version": ver,
                "round": rnd,
                "pilotCli": pilot_cli,
                "stance": stance,
                "stanceLabel": STANCE_LABELS[stance],
                "targetPlayer": target_player,
                "mindGameLog": mind_log,
                "at": program["updatedAt"],
            })
            del hist[:-8]

        # Optionally update seat display name and persist across match starts
        if data.get("renameSeat"):
            new_seat_name = pilot_cli[:20]
            with self._lock:
                self._seat_names[p] = new_seat_name
                if p in self._programs:
                    self._programs[p]["seatName"] = new_seat_name
            if hasattr(arena, "sync_seat_name"):
                arena.sync_seat_name(p, new_seat_name, model_label="CLI %s → Jev" % pilot_cli[:14])
            seat = dict(seat, name=new_seat_name)

        target_tag = ("→P%d" % target_player) if target_player else ""
        badge = "%s v%d · %s%s" % (pilot_cli[:14], ver, STANCE_LABELS[stance], target_tag)
        arena.set_player(
            p,
            pilotCli=pilot_cli,
            pilotModel=pilot_model,
            cockpitVersion=ver,
            stance=stance,
            stanceLabel=STANCE_LABELS[stance],
            targetPlayer=target_player,
            mindGameLog=mind_log,
            plan=mind_log[:40],
            thought="[%s] %s" % (badge, mind_log),
            actionCaption=badge[:26],
        )
        with arena.LOCK:
            arena.STATE["cockpits"] = self.snapshot()
        arena.HUD_DIRTY.set()
        arena.log_event("[高达驾驶舱] P%d %s（%s v%d · %s%s）：%s" % (
            p, seat.get("name"), pilot_cli, ver, STANCE_LABELS[stance], target_tag, mind_log))

        if arena.RECORDER:
            arena.RECORDER.event(
                "cockpit",
                player=p,
                name=seat.get("name"),
                color=seat.get("color", "#ffffff"),
                pilotCli=pilot_cli,
                version=ver,
                stance=stance,
                stanceLabel=STANCE_LABELS[stance],
                targetPlayer=target_player,
                mindGameLog=mind_log,
            )

        # If this seat is an N5095 MCP seat, best-effort forward tactical steering to N5095 uch-jev-arena!
        if (seat.get("provider") or "").lower() == "mcp":
            self._forward_steer_to_n5095(arena, p, program)

        return {"ok": True, "program": copy.deepcopy(program)}

    def _forward_steer_to_n5095(self, arena, player, program):
        gw = str(((arena.CFG or {}).get("jev") or {}).get("baseUrl") or "").strip().rstrip("/")
        if not gw:
            return
        persona_map = {
            "sabotage_leader": "trickster",
            "break_too_easy": "chaos",
            "trap_chokepoint": "trickster",
            "rush_solo": "speedrunner",
            "demolish_blockade": "chaos",
            "survival_counter": "survivor",
        }
        strategy_text = " | ".join(x for x in (
            program.get("placementDoctrine"),
            program.get("routeDoctrine"),
            program.get("banterDoctrine"),
        ) if x)[:300]

        def _send():
            payload = {
                "jsonrpc": "2.0",
                "id": int(time.time() * 1000) % 1000000,
                "method": "tools/call",
                "params": {
                    "name": "steer_player",
                    "arguments": {
                        "seat": int(player),
                        "persona": persona_map.get(program.get("stance"), "trickster"),
                        "strategy": strategy_text,
                        "target_player": int(program.get("targetPlayer") or 0),
                        "cockpit": copy.deepcopy(program),
                    },
                },
            }
            req = urllib.request.Request(
                gw + "/mcp",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "Host": "127.0.0.1:9385",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=2.5):
                    pass
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True, name="steer-n5095-p%d" % player).start()

    def build_tactical_brief(self, arena, player=None):
        """Construct complete battlefield intelligence for a CLI Gundam Pilot."""
        with arena.LOCK:
            st = copy.deepcopy(arena.STATE)
        contestants = st.get("contestants") or []
        match_cfg = (arena.CFG or {}).get("match") or {}
        win_score = int(match_cfg.get("winScore") or 40)
        max_rounds = int(match_cfg.get("rounds") or 12)

        sorted_rows = sorted(contestants, key=lambda c: (-int(c.get("score") or 0), int(c.get("player") or 0)))
        top_score = int(sorted_rows[0].get("score") or 0) if sorted_rows else 0
        standings = []
        for rank, c in enumerate(sorted_rows, 1):
            sc = int(c.get("score") or 0)
            standings.append({
                "rank": rank,
                "player": c.get("player"),
                "name": c.get("name"),
                "character": c.get("character"),
                "characterLabel": c.get("characterLabel") or c.get("character"),
                "provider": c.get("provider"),
                "score": sc,
                "roundScore": int(c.get("roundScore") or 0),
                "gapToLeader": top_score - sc,
                "isLeader": sc > 0 and sc == top_score,
                "isMatchPoint": sc >= max(5, win_score - 8),
                "status": c.get("status"),
            })

        mp = {}
        try:
            mp = arena.current_map({})
        except Exception:
            mp = {}

        placed_summary = []
        for item in (mp.get("pieces") or [])[-16:]:
            placed_summary.append({
                "piece": item.get("name"),
                "label": knowledge.describe({"name": item.get("name")})["label"],
                "category": classify_piece(item.get("name")),
                "x": item.get("x"),
                "y": item.get("y"),
                "rot": item.get("rot"),
            })

        cockpits = self.snapshot()
        with self._lock:
            last_an = copy.deepcopy(self._last_analysis)
            hist_tail = copy.deepcopy(self._round_history[-3:])
            last_fr = copy.deepcopy(self._last_forensics)
            recent_fr = copy.deepcopy(self._forensics_history[-5:])

        brief = {
            "running": bool(st.get("running")),
            "matchId": st.get("matchId") or "",
            "round": int(st.get("round") or 0),
            "maxRounds": max_rounds,
            "winScore": win_score,
            "level": match_cfg.get("level") or "ROOFTOPS",
            "phase": st.get("phase") or "BOOT",
            "headline": st.get("headline") or "",
            "coreGameRule": CORE_GAME_RULE,
            "standings": standings,
            "leaderPlayer": standings[0]["player"] if (standings and standings[0]["score"] > 0) else 0,
            "spawn": mp.get("spawn"),
            "goal": mp.get("goal"),
            "placedPieces": placed_summary,
            "lastRoundAnalysis": last_an,
            "roundForensics": last_fr,
            "recentRoundsForensics": recent_fr,
            "recentRounds": hist_tail,
            "recentChat": (st.get("chat") or [])[-6:],
            "cockpits": {
                k: {
                    "pilotCli": v.get("pilotCli"),
                    "version": v.get("version"),
                    "stance": v.get("stance"),
                    "stanceLabel": v.get("stanceLabel"),
                    "targetPlayer": v.get("targetPlayer"),
                    "mindGameLog": v.get("mindGameLog"),
                }
                for k, v in cockpits.items()
            },
            "validStances": STANCES,
            "validZoneBiases": ZONE_BIASES,
            "validRouteBiases": ROUTE_BIASES,
            "validRunStyles": RUN_STYLES,
        }
        if player is not None:
            brief["you"] = next((r for r in standings if r["player"] == int(player)), None)
            brief["yourProgram"] = self.get_program(int(player))
        return brief


def rank_candidates_for_program(usable, mp, program=None, last_analysis=None, limit=14, forensics=None):
    """Prioritize engine-validated candidates so CLIs & Jev always see the best tactical options."""
    if not usable:
        return []
    prog = program or {}
    stance = prog.get("stance") or ""
    zone = prog.get("zoneBias") or "any"
    pref = [str(x).lower() for x in (prog.get("preferredPieces") or [])]
    avoid = [str(x).lower() for x in (prog.get("avoidPieces") or [])]
    outcome = (last_analysis or {}).get("outcomeType") or ""
    fr = forensics if isinstance(forensics, dict) and forensics else ((last_analysis or {}).get("forensics") or {})
    if not outcome and isinstance(fr, dict):
        outcome = fr.get("outcomeType") or ""

    spawn = (mp or {}).get("spawn") or {"x": -20.0, "y": -5.0}
    goal = (mp or {}).get("goal") or {"x": 15.0, "y": 5.0}
    sx, sy = float(spawn.get("x", -20.0)), float(spawn.get("y", -5.0))
    gx, gy = float(goal.get("x", 15.0)), float(goal.get("y", 5.0))
    span_x = max(1.0, abs(gx - sx))
    direction = 1.0 if gx >= sx else -1.0

    spawn_blocked = bool(fr.get("spawnBlocked")) or outcome == "spawn_blocked"
    goal_blocked = bool(fr.get("goalBlocked")) or outcome == "goal_blocked"
    bn = fr.get("bottleneckZone") if isinstance(fr.get("bottleneckZone"), dict) else {}
    bn_blocked = (bool(bn.get("active")) and not bool(bn.get("isGap"))) or outcome == "bottleneck_blocked"
    hard_blockade = spawn_blocked or goal_blocked or bn_blocked
    block_pieces = fr.get("blockingPieces") or []
    consec_zero = int(fr.get("consecutiveZeroRounds") or 0)
    block_anchor = None
    if spawn_blocked:
        block_anchor = (sx + 2.0 * direction, sy + 2.0)
    elif goal_blocked:
        block_anchor = (gx - 1.5 * direction, gy + 1.5)
    elif bn_blocked and bn.get("centerX") is not None:
        block_anchor = (float(bn["centerX"]), float(bn.get("centerY") if bn.get("centerY") is not None else sy))

    need_bridge_urgently = (outcome == "wipeout_no_bridge" or stance == "build_tricky_path") and not hard_blockade
    want_traps = (stance in ("sabotage_leader", "break_too_easy", "trap_chokepoint") or outcome == "too_easy_zero_pts") and not need_bridge_urgently and not hard_blockade
    want_bomb = hard_blockade or ((stance == "demolish_blockade" or outcome == "wipeout_trap_hell") and outcome != "wipeout_no_bridge")
    want_bridge = hard_blockade or need_bridge_urgently or stance in ("rush_solo", "survival_counter") or outcome == "wipeout_trap_hell"

    scored = []
    for idx, cand in enumerate(usable):
        piece = str(cand.get("piece") or "")
        low = piece.lower()
        cat = classify_piece(piece)
        cx, cy = float(cand.get("x", 0.0)), float(cand.get("y", 0.0))
        progress = (cx - sx) / (gx - sx) if abs(gx - sx) > 0.5 else 0.5
        ftag = str(cand.get("forensicTag") or "")
        s = 0.0

        # Highest priority: hard physical blockade demolition / escape overrides stale doctrines!
        blast_targets = cand.get("blastTargets")
        has_blast_info = isinstance(blast_targets, list)
        is_whiff_bomb = (cat == "bomb") and has_blast_info and (len(blast_targets) == 0)
        destroys_bridge_only = bool(cand.get("destroysBridgeOnly"))
        if hard_blockade:
            if cat == "bomb":
                if destroys_bridge_only:
                    # NEVER bait models into bombing the supporting floor bridge without clearing the true blocker!
                    s -= 18.0
                elif is_whiff_bomb:
                    s -= 6.0
                elif has_blast_info and blast_targets:
                    bp_names = {str(bp.get("name") or "").strip().lower() for bp in block_pieces if isinstance(bp, dict) and bp.get("name")}
                    if ftag == "demolish_blockade" or any(str(t).strip().lower() in bp_names for t in blast_targets):
                        s += 18.0
                        if block_pieces:
                            dists = [
                                ((cx - float(bp.get("x", 0.0))) ** 2 + (cy - float(bp.get("y", 0.0))) ** 2) ** 0.5
                                for bp in block_pieces
                                if isinstance(bp, dict) and bp.get("x") is not None and bp.get("y") is not None
                            ]
                            if dists:
                                s += max(0.0, 2.5 - min(dists) * 0.5)
                    else:
                        s += 5.0
                else:
                    near_bp = any(
                        ((cx - float(bp.get("x", 0.0))) ** 2 + (cy - float(bp.get("y", 0.0))) ** 2) ** 0.5 <= 1.5
                        for bp in block_pieces
                        if isinstance(bp, dict) and bp.get("x") is not None and bp.get("y") is not None
                    )
                    if ftag == "demolish_blockade" or near_bp:
                        s += 14.0
                    else:
                        s += 1.5
            elif cat == "bridge":
                is_escape = ftag == "escape_blockade"
                if not is_escape and spawn_blocked:
                    is_escape = (-1.5 <= (cx - sx) * direction <= 9.0) and (sy + 1.0 <= cy <= sy + 8.5)
                elif not is_escape and block_anchor is not None:
                    is_escape = abs(cx - block_anchor[0]) <= 5.5 and cy >= block_anchor[1]
                if is_escape:
                    s += 9.5
            elif block_anchor is not None:
                dist_bn = ((cx - block_anchor[0]) ** 2 + (cy - block_anchor[1]) ** 2) ** 0.5
                if dist_bn > 11.0 and (spawn_blocked or consec_zero >= 2):
                    s -= 5.5
        elif destroys_bridge_only:
            s -= 14.0
        elif is_whiff_bomb:
            s -= 4.0
        elif cat == "bomb" and has_blast_info and blast_targets and want_bomb:
            s += 4.0

        # Explicit CLI preferences & avoidances (bomb preference overridden during falling gap wipeout; avoidPieces overridden during hard blockade!)
        if any(k == cat or k in low for k in pref):
            if not (outcome == "wipeout_no_bridge" and cat == "bomb"):
                s += 5.5
        if any(k == cat or k in low for k in avoid):
            if not (outcome == "wipeout_no_bridge" and cat == "bridge") and not (hard_blockade and cat == "bomb"):
                s -= 4.5

        # Stance & round-outcome strategic weighting (Golden Rule: passable for self, hard for rivals!)
        if outcome == "wipeout_no_bridge":
            if cat == "bridge":
                s += 7.0
            elif cat == "bomb":
                s -= 7.5
            elif cat == "trap":
                s -= 2.0
        else:
            if want_traps and cat == "trap":
                s += 5.0
            if want_bomb and cat == "bomb":
                s += 5.0
            if want_bridge and cat == "bridge":
                s += 3.5
            if outcome == "too_easy_zero_pts" and cat == "bridge":
                s -= 4.0  # Don't make an already-too-easy map even easier!

        # Zone bias alignment
        if zone == "goal_approach" and 0.62 <= progress <= 1.05:
            s += 3.5
        elif zone == "mid_chokepoint" and 0.30 <= progress <= 0.75:
            s += 3.5
        elif zone == "spawn_front" and 0.05 <= progress <= 0.40:
            s += 3.5
        elif zone == "high_route" and cy >= max(sy, gy) - 1.5:
            s += 3.0
        elif 0.12 <= progress <= 0.92:
            s += 1.5

        # Keep pieces reasonably within play corridor
        corridor_y = sy + (gy - sy) * max(0.0, min(1.0, progress))
        if abs(cy - corridor_y) <= max(5.0, span_x * 0.30):
            s += 1.0

        scored.append((s, idx, cand))

    scored.sort(key=lambda row: (-row[0], row[1]))

    # Keep diversity by capping duplicate piece names so Jev compares distinct tactical pieces
    chosen = []
    per_piece = {}
    for _, _, cand in scored:
        pname = str(cand.get("piece") or "")
        cnt = per_piece.get(pname, 0)
        if cnt >= 4 and len(chosen) < limit:
            continue
        per_piece[pname] = cnt + 1
        chosen.append(cand)
        if len(chosen) >= limit:
            break
    if len(chosen) < min(limit, len(usable)):
        seen = {id(c) for c in chosen}
        for _, _, cand in scored:
            if id(cand) not in seen:
                chosen.append(cand)
                if len(chosen) >= limit:
                    break
    return chosen


COCKPIT = CockpitRegistry()
