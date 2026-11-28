"""Measured spatial descriptions and narrow intent checks, never replacement actions."""
import math


INTENTS = {"bridge", "boost", "trap", "setup"}
TARGETS = {"spawn_front", "main_route", "goal_approach", "spawn_back"}


def context(mp):
    spawn, goal = mp.get("spawn") or {}, mp.get("goal") or {}
    if not all(k in spawn and k in goal for k in ("x", "y")):
        return {}
    forward = 1 if goal["x"] >= spawn["x"] else -1
    surfaces = []
    for row in mp.get("terrain") or []:
        if row.get("isTrigger") is not False or "Solid" not in str(row.get("collisionTags")):
            continue
        if not all(type(row.get(k)) in (int, float) for k in ("x", "y", "w", "h")):
            continue
        edge = {"left": row["x"]-row["w"]/2, "right": row["x"]+row["w"]/2, "top": row["y"]+row["h"]/2}
        if edge["left"] <= spawn["x"] <= edge["right"] and abs(edge["top"]-spawn["y"]) < 1.5:
            surfaces.append(edge)
    platform = min(surfaces, key=lambda e: abs(e["top"]-spawn["y"])) if surfaces else None
    front = {"x": platform["right"] if forward > 0 else platform["left"], "y": platform["top"]} if platform else dict(spawn)
    return {"spawnReference": spawn, "spawnPlatform": platform, "spawnFront": front, "goal": goal,
            "forward": "右" if forward > 0 else "左", "forwardSign": forward,
            "notice": "出生参考点、出生平台前沿和终点是不同位置。终点前下方是接近终点的一侧且高度更低，不是旗子上方；这里的区域只作几何说明，不保证路线可达。"}


def location(x, y, mp):
    c = context(mp)
    if not c: return {}
    spawn, goal, sign = c["spawnReference"], c["goal"], c["forwardSign"]
    progress = (x-spawn["x"]) / (goal["x"]-spawn["x"]) if abs(goal["x"]-spawn["x"]) > .01 else 0
    side = "出生点后方" if progress < -.05 else "终点后方" if progress > 1.05 else "出生段" if progress < .25 else "终点接近段" if progress > .75 else "路线中段"
    return {"region": side, "routeProgress": round(progress, 2),
            "fromSpawn": [round(x-spawn["x"], 2), round(y-spawn["y"], 2)],
            "fromSpawnFront": [round(x-c["spawnFront"]["x"], 2), round(y-c["spawnFront"]["y"], 2)],
            "fromGoal": [round(x-goal["x"], 2), round(y-goal["y"], 2)],
            "goalSide": "终点上方" if y > goal["y"]+.75 else "终点下方" if y < goal["y"]-.75 else "与终点近似同高"}


def effects_for(piece, rotation):
    return next((row.get("effects", []) for row in piece.get("directions", []) if row.get("rot") == rotation), [])


def ray_hits(origin, axis, rect):
    start, end = 0, float("inf")
    for i, bounds in enumerate(((rect[0], rect[1]), (rect[2], rect[3]))):
        if abs(axis[i]) < 1e-6:
            if not bounds[0] <= origin[i] <= bounds[1]: return False
            continue
        a, b = sorted((bounds[0]-origin[i], bounds[1]-origin[i]))
        a /= axis[i]; b /= axis[i]
        if a > b: a, b = b, a
        start, end = max(start, a), min(end, b)
        if end < start: return False
    return True


def target_rect(mp, target):
    c = context(mp)
    if not c: return None
    spawn, goal, front, sign = c["spawnReference"], c["goal"], c["spawnFront"], c["forwardSign"]
    if target == "goal_approach":
        xs = [goal["x"]-sign*4, goal["x"]+sign]
        return [min(xs), max(xs), goal["y"]-5, goal["y"]+3]
    if target == "spawn_front": return [front["x"]-2, front["x"]+2, front["y"]-3, front["y"]+4]
    if target == "spawn_back":
        xs = [spawn["x"]-sign*10, spawn["x"]-sign]
        return [min(xs), max(xs), spawn["y"]-4, spawn["y"]+8]
    if target == "main_route":
        return [min(front["x"], goal["x"])-1, max(front["x"], goal["x"])+1, min(spawn["y"],goal["y"])-10, max(spawn["y"],goal["y"])+10]
    return None


def decorate(candidates, mp):
    for row in candidates:
        row["location"] = location(row["x"], row["y"], mp)
        notes = []
        if row["location"].get("region") == "出生点后方":
            notes.append("这个落点在出生点后方；运送类要先折返进入，陷阱要确认射向和高度能覆盖实际路线。")
        for effect in row.get("effects", []):
            if effect.get("kind") == "wind" and effect.get("direction", [0, 0])[1] > .5 and row["location"].get("fromGoal", [0, 0])[1] > 1:
                notes.append("风扇在旗子上方且向上吹，不能直接把旗子下方的人托上旗台。若另有用途，请明确说明。")
        row["spatialNotes"] = notes
    return candidates


def review(decision, preview, mp):
    """Reject only an explicit, measurable mismatch; unknown mechanics stay unknown."""
    issues = []
    intent, target = decision.get("intent"), decision.get("target")
    if intent is not None and intent not in INTENTS:
        issues.append("intent 只能是 bridge（搭路）、boost（助推）、trap（干扰）或 setup（后续铺垫）")
    if target is not None and target not in TARGETS:
        issues.append("target 只能是 spawn_front、main_route、goal_approach 或 spawn_back")
    at = preview.get("snapped") or [decision.get("x"), decision.get("y")]
    if len(at) < 2 or any(type(v) not in (int, float) for v in at[:2]): return issues
    facts = location(at[0], at[1], mp)
    if intent == "boost" and target == "goal_approach":
        goal = mp.get("goal") or {}
        for effect in preview.get("effects", []):
            if effect.get("kind") != "wind" or "y" not in goal: continue
            axis = effect.get("direction") or [0, 0]
            offset = effect.get("originOffset") or [0, 0]
            origin = [at[0]+offset[0], at[1]+offset[1]]
            # The wind cannot lift the lower approach when its entire entry is above the flag.
            if axis[1] > .5 and origin[1] > goal["y"]+1:
                issues.append("你的用途是助推到旗台，但风扇实际在旗子上方 %.1f 格且朝%s吹，风区入口在 y=%.2f，旗子 y=%.2f 在它下方。请把入口放到可接近的前下方或改变方向；不要只改 plan，也不要把上方风扇说成升降台。" % (origin[1]-goal["y"], effect.get("directionLabel", "上"), origin[1], goal["y"]))
    if intent == "trap" and target in TARGETS:
        area = target_rect(mp, target)
        for effect in preview.get("effects", []):
            if effect.get("kind") != "projectile" or not effect.get("straight") or area is None: continue
            offset = effect.get("originOffset") or [0, 0]
            origin = [at[0]+offset[0], at[1]+offset[1]]
            axis = effect.get("direction") or [0, 0]
            if not ray_hits(origin, axis, area):
                issues.append("你声明干扰 %s，但实际初始射向为%s，射线从 (%.2f,%.2f) 出发，不经过该目标区域。请调整位置或旋转；若依赖反弹、传送或后续铺垫，使用 setup 并如实说明条件，不要声称当前就能命中。" % (target,effect.get("directionLabel","未知"),origin[0],origin[1]))
    return issues


def caption(result):
    names = list(dict.fromkeys(e.get("directionLabel", "") for e in result.get("effects", []) if e.get("directionLabel")))
    return " / ".join("朝"+name for name in names[:2])


def audit(decision, preview, actual):
    expected = (preview or {}).get("snapped")
    actual_position = actual.get("pos")
    angle = actual.get("rot")
    row = {"submitted": {k: decision.get(k) for k in ("piece", "x", "y", "rot", "intent", "target", "plan")},
           "preview": {k: (preview or {}).get(k) for k in ("snapped", "rot", "effects", "checked", "canPlace")},
           "confirmed": {k: actual.get(k) for k in ("id", "piece", "pos", "rot", "effects", "ok")}}
    row["positionMatches"] = None if not expected or not actual_position else math.dist(expected[:2], actual_position[:2]) < .06
    row["angleMatches"] = None if angle is None else abs((angle-(decision.get("rot") or 0)+180) % 360-180) < .1
    return row
