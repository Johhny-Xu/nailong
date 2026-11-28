"""Action validation with actionable, field-specific feedback; no game mutations."""
import math
from dataclasses import dataclass, field


@dataclass
class Validation:
    value: object
    issues: list = field(default_factory=list)

    def __bool__(self):
        return not self.issues

    def reject(self, code, path, message):
        self.issues.append({"code": code, "field": path, "message": message})
        return self


def number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def placement(obj, names, held=None, candidates=None):
    result = Validation(dict(obj) if isinstance(obj, dict) else obj)
    if not isinstance(obj, dict):
        return result.reject("object_required", "$", "回复必须是一个 JSON 对象")
    if obj.get("action") == "skip":
        return result
    if obj.get("action") != "place":
        return result.reject("action_invalid", "action", "放置阶段 action 只能是 place 或 skip")
    candidate_id = obj.get("candidateId")
    if candidate_id is not None:
        selected = next((c for c in candidates or [] if c.get("id") == candidate_id), None)
        if not selected:
            return result.reject("candidate_unavailable", "candidateId", "候选编号不在本次 placementHints 中，请用当前编号或自行提供 piece/x/y/rot")
        for key in ("piece", "x", "y", "rot", "netId"):
            value = selected.get(key)
            if value is None:
                continue
            if key in obj and obj[key] != value:
                result.reject("candidate_mismatch", key, "候选 %s 的 %s 应为 %s；不要同时提供与候选冲突的字段" % (candidate_id, key, value))
            result.value[key] = value
    value = result.value
    if value.get("piece") not in names:
        message = ("你当前手持 %s，只能继续放它或 skip，不能换道具" % held) if held else "所选道具不在当前可选清单中；piece 只能为：%s" % "、".join(str(n) for n in names)
        result.reject("held_piece_mismatch" if held else "piece_unavailable", "piece", message)
    for key in ("x", "y"):
        if not number(value.get(key)):
            result.reject("finite_number_required", key, "%s 必须是有限的世界坐标数字，不能是字符串、布尔值、NaN 或 Infinity" % key)
    rotation = value.get("rot", 0)
    if not number(rotation) or rotation not in (0, 90, 180, 270):
        result.reject("rotation_invalid", "rot", "rot 只能是 0、90、180、270，不能使用其他角度")
    return result


def run(obj):
    result = Validation(obj)
    if not isinstance(obj, dict):
        return result.reject("object_required", "$", "回复必须是一个 JSON 对象")
    if obj.get("action") != "run":
        result.reject("action_invalid", "action", "跑图阶段 action 必须为 run")
    steps = obj.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 30:
        return result.reject("steps_length", "steps", "steps 必须是包含 1～30 步的数组")
    previous = -1
    keys = {"left", "right", "up", "down", "jump", "sprint"}
    for index, step in enumerate(steps):
        path = "steps[%s]" % index
        if not isinstance(step, dict):
            result.reject("step_object", path, "%s 必须是含 t 和按键字段的对象" % path)
            continue
        t = step.get("t")
        if not number(t) or t < 0:
            result.reject("time_invalid", path + ".t", "%s.t 必须是大于等于 0 的有限秒数" % path)
        elif t <= previous:
            result.reject("time_order", path + ".t", "%s.t=%s 必须大于上一拍 t=%s；时间必须严格递增" % (path, t, previous))
        else:
            previous = t
        for key, value in step.items():
            if key == "t":
                continue
            if key not in keys:
                result.reject("unknown_key", path + "." + key, "未知按键 %s；只支持 left/right/up/down/jump/sprint" % key)
            elif not number(value) or value not in (0, 1):
                result.reject("button_value", path + "." + key, "%s.%s 只能是数字 0 或 1" % (path, key))
    return result


VALID_SEGMENT_OPS = ("run_to", "jump_at", "wall_jump", "wait_safe", "crouch")
VALID_HAZARD_DIRS = ("right", "left", "up", "down", "any")
VALID_JUMP_POWERS = ("short", "medium", "full")

_JUMP_POWER_HOLD_SEC = {
    "short": 0.10,
    "low": 0.10,
    "medium": 0.22,
    "mid": 0.22,
    "full": 0.42,
    "high": 0.42,
    "long": 0.42,
}


def _hold_sec_from_apex_dy(apex_dy):
    dy = float(apex_dy)
    if dy <= 1.20:
        return 0.06
    if dy <= 2.15:
        return 0.06 + (dy - 1.20) / 0.95 * (0.10 - 0.06)
    if dy <= 3.55:
        return 0.10 + (dy - 2.15) / 1.40 * (0.22 - 0.10)
    if dy <= 5.10:
        return 0.22 + (dy - 3.55) / 1.55 * (0.42 - 0.22)
    return 0.44


def sanitize_segments(raw_segments, max_items=16):
    """Sanitize and clamp coordinate closed-loop route segments (segments v1 + v2)."""
    cleaned = []
    if not isinstance(raw_segments, list):
        return cleaned
    for item in raw_segments:
        if len(cleaned) >= max_items:
            break
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or item.get("action") or "").strip().lower()
        if op not in VALID_SEGMENT_OPS:
            continue
        seg = {"op": op}
        if op == "run_to":
            tx = item.get("targetX") if item.get("targetX") is not None else item.get("x")
            if not number(tx) or not (-200.0 <= float(tx) <= 200.0):
                continue
            seg["targetX"] = round(float(tx), 2)
            ty = item.get("targetY")
            if number(ty) and -200.0 <= float(ty) <= 200.0:
                seg["targetY"] = round(float(ty), 2)
            seg["sprint"] = bool(item.get("sprint", True))
            if item.get("crouch"):
                seg["crouch"] = True
        elif op == "jump_at":
            tof = item.get("takeoffX") if item.get("takeoffX") is not None else item.get("x")
            if not number(tof) or not (-200.0 <= float(tof) <= 200.0):
                continue
            seg["takeoffX"] = round(float(tof), 2)
            d_raw = item.get("dir", 1)
            if isinstance(d_raw, str):
                seg["dir"] = -1 if d_raw.strip().lower() in ("left", "-1") else 1
            elif number(d_raw) and float(d_raw) != 0:
                seg["dir"] = 1 if float(d_raw) > 0 else -1
            else:
                seg["dir"] = 1
            seg["sprint"] = bool(item.get("sprint", True))

            jp_raw = str(item.get("jumpPower") or "").strip().lower()
            norm_jp = {"short": "short", "low": "short", "medium": "medium", "mid": "medium", "full": "full", "high": "full", "long": "full"}.get(jp_raw)
            if norm_jp:
                seg["jumpPower"] = norm_jp

            jh_raw = item.get("jumpHold")
            if number(jh_raw):
                jh_clamped = round(max(0.15, min(1.0, float(jh_raw))), 3)
                seg["jumpHold"] = jh_clamped
            else:
                jh_clamped = None

            apex_raw = item.get("apexDy")
            if number(apex_raw):
                apex_clamped = round(max(1.2, min(5.1, float(apex_raw))), 2)
                seg["apexDy"] = apex_clamped
            else:
                apex_clamped = None

            hold = item.get("holdSec")
            if number(hold):
                seg["holdSec"] = round(max(0.05, min(0.50, float(hold))), 3)
            elif jh_clamped is not None:
                seg["holdSec"] = round(max(0.06, min(0.48, jh_clamped * 0.42)), 3)
            elif norm_jp:
                seg["holdSec"] = _JUMP_POWER_HOLD_SEC[norm_jp]
            elif apex_clamped is not None:
                seg["holdSec"] = round(max(0.06, min(0.48, _hold_sec_from_apex_dy(apex_clamped))), 3)
            else:
                seg["holdSec"] = 0.36

            lx, ly = item.get("landX"), item.get("landY")
            if number(lx) and -200.0 <= float(lx) <= 200.0:
                seg["landX"] = round(float(lx), 2)
            if number(ly) and -200.0 <= float(ly) <= 200.0:
                seg["landY"] = round(float(ly), 2)
        elif op == "wall_jump":
            wx, ty = item.get("wallX"), item.get("targetY")
            if not (number(wx) and number(ty) and -200.0 <= float(wx) <= 200.0 and -200.0 <= float(ty) <= 200.0):
                continue
            seg["wallX"] = round(float(wx), 2)
            seg["targetY"] = round(float(ty), 2)
            ed_raw = item.get("exitDir", 1)
            if isinstance(ed_raw, str):
                seg["exitDir"] = -1 if ed_raw.strip().lower() in ("left", "-1") else 1
            elif number(ed_raw) and float(ed_raw) != 0:
                seg["exitDir"] = 1 if float(ed_raw) > 0 else -1
            else:
                seg["exitDir"] = 1
            mk = item.get("maxKicks", 4)
            seg["maxKicks"] = max(1, min(8, int(mk) if number(mk) else 4))
        elif op == "wait_safe":
            hx = item.get("holdX") if item.get("holdX") is not None else item.get("x")
            if number(hx) and -200.0 <= float(hx) <= 200.0:
                seg["holdX"] = round(float(hx), 2)
            wx = item.get("watchX")
            if number(wx) and -200.0 <= float(wx) <= 200.0:
                seg["watchX"] = round(float(wx), 2)
            wy = item.get("watchY")
            if number(wy) and -200.0 <= float(wy) <= 200.0:
                seg["watchY"] = round(float(wy), 2)
            win = item.get("windowSec")
            if number(win):
                seg["windowSec"] = round(max(0.25, min(1.50, float(win))), 2)
            if item.get("crouch"):
                seg["crouch"] = True
            if item.get("waitForPlatform"):
                seg["waitForPlatform"] = True
            default_mw = 3.8 if ("watchX" in seg or seg.get("waitForPlatform")) else 2.2
            mw = item.get("maxWaitSec") if item.get("maxWaitSec") is not None else item.get("maxWait")
            seg["maxWaitSec"] = round(max(0.2, min(10.5, float(mw) if number(mw) else default_mw)), 2)
            hd = str(item.get("hazardDir") or "right").strip().lower()
            seg["hazardDir"] = hd if hd in VALID_HAZARD_DIRS else "right"
        elif op == "crouch":
            hx = item.get("holdX")
            if hx is None:
                hx = item.get("x") if item.get("x") is not None else item.get("targetX")
            if number(hx) and -200.0 <= float(hx) <= 200.0:
                seg["holdX"] = round(float(hx), 2)
            dur = item.get("durationSec") if item.get("durationSec") is not None else item.get("duration")
            seg["durationSec"] = round(max(0.1, min(5.0, float(dur) if number(dur) else 0.8)), 2)
            wx = item.get("watchX")
            if number(wx) and -200.0 <= float(wx) <= 200.0:
                seg["watchX"] = round(float(wx), 2)
            wy = item.get("watchY")
            if number(wy) and -200.0 <= float(wy) <= 200.0:
                seg["watchY"] = round(float(wy), 2)
            win = item.get("windowSec")
            if number(win):
                seg["windowSec"] = round(max(0.25, min(1.50, float(win))), 2)
            mw = item.get("maxWaitSec") if item.get("maxWaitSec") is not None else item.get("maxWait")
            if number(mw):
                seg["maxWaitSec"] = round(max(0.2, min(10.5, float(mw))), 2)
            hd = str(item.get("hazardDir") or "").strip().lower()
            if hd in VALID_HAZARD_DIRS:
                seg["hazardDir"] = hd
        cleaned.append(seg)
    return cleaned


def sim_run(obj):
    """Validate simultaneous co-play plan: segments, waypoints, steps, or any combination."""
    result = Validation(dict(obj) if isinstance(obj, dict) else obj)
    if not isinstance(obj, dict):
        return result.reject("object_required", "$", "回复必须是一个 JSON 对象")
    if obj.get("action") != "run":
        result.reject("action_invalid", "action", "跑图阶段 action 必须为 run")
    style = obj.get("style", "normal")
    if style is not None and (not isinstance(style, str) or style.lower() not in ("normal", "aggressive", "careful")):
        result.reject("style_invalid", "style", "style 只能是 normal、aggressive 或 careful")
    elif isinstance(style, str):
        result.value["style"] = style.lower()
    has_segments = "segments" in obj and obj.get("segments") is not None
    has_waypoints = "waypoints" in obj and obj.get("waypoints") is not None
    has_steps = "steps" in obj and obj.get("steps") is not None
    if not has_segments and not has_waypoints and not has_steps:
        return result.reject("plan_required", "$", "同场共玩跑图须提供 segments（逐段闭环指令）、waypoints（途经坐标数组）或 steps（按键时间轴）")
    if has_segments:
        raw_segs = obj.get("segments")
        if not isinstance(raw_segs, list) or not 1 <= len(raw_segs) <= 16:
            result.reject("segments_length", "segments", "segments 必须是包含 1～16 个闭环动作段对象的数组")
        else:
            cleaned_segs = sanitize_segments(raw_segs, max_items=16)
            if not cleaned_segs:
                result.reject("segments_invalid", "segments", "segments 中没有合法的 run_to/jump_at/wall_jump/wait_safe 分段")
            else:
                result.value["segments"] = cleaned_segs
    if has_waypoints:
        waypoints = obj.get("waypoints")
        if not isinstance(waypoints, list) or not 1 <= len(waypoints) <= 12:
            result.reject("waypoints_length", "waypoints", "waypoints 必须是包含 1～12 个 [x, y] 坐标的数组")
        else:
            cleaned = []
            for idx, pt in enumerate(waypoints):
                path = "waypoints[%s]" % idx
                if not isinstance(pt, (list, tuple)) or len(pt) != 2 or not (number(pt[0]) and number(pt[1])):
                    result.reject("waypoint_invalid", path, "%s 必须是两个有限世界坐标数字 [x, y]" % path)
                else:
                    cleaned.append([round(float(pt[0]), 2), round(float(pt[1]), 2)])
            result.value["waypoints"] = cleaned
    if has_steps:
        checked_steps = run({"action": "run", "steps": obj.get("steps")})
        for issue in checked_steps.issues:
            result.issues.append(issue)
    return result
