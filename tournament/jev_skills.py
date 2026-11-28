"""Experimental Jev motor: measured local features and explicitly chosen skills.

No physics probes, hidden retry, route search or substitute action chooser. Each
skill is a bounded button sequence in the existing single native attempt.
"""
from dataclasses import dataclass
import math
import time
import urllib.parse

import jev_controller as control


INSTRUCTIONS = (
    "You control an Ultimate Chicken Horse character. Choose ONE offered skill to follow the contestant's route toward the flag. "
    "The world is paused during inference, so there is NO network reaction delay in simulated time. "
    "Use forward obstacle and support-edge facts: running does not climb a raised solid block; jump before a near obstacle or gap. "
    "If jumpDeadlineNow is true in the route direction while grounded, a non-jump sprint will walk off the platform before the next decision: choose forward takeoff now. "
    "While rising over an obstacle/gap, preserve horizontal momentum and hold jump. While falling, steer toward a landing surface. "
    "EXCEPTION near the goal/landing target: do not keep sprinting past it while high in the air. "
    "When needsBrakingNearGoal is true, use countersteering/brake to shed horizontal speed and land by the flag, rather than preserving forward momentum. "
    "For a long forward jump, build horizontal speed before takeoff. A standing jump travels less far. "
    "If a raised obstacle is still distant and horizontal speed is low, approach/build speed first rather than immediately jumping from rest. "
    "If a waypoint has been passed above it, continue along the remaining route rather than reversing to touch it. "
    "A newly pressed jump needs ground or a wall; holding jump is not repeated jumping. "
    "Repeated no-progress movement is a failed action, try another skill. Avoid unnecessary waiting. "
    "Read mechanisms: wind/spring/transport directions are native component vectors, not inferred from rotation or icon names. "
    "Inside a configured wind area does not prove wind is currently pushing: occlusion and native activation still apply. "
    "Moving supports are measured at the current paused decision, not fixed at their pre-run positions. "
    "Geometry is approximate, not a promise of safety. Only the game determines death or success."
)


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    steps: tuple  # (raw action, simulated seconds); selected before execution


def _bounds(value):
    return isinstance(value, (list, tuple)) and len(value) == 4 and all(type(v) in (int, float) and math.isfinite(v) for v in value) and value[0] < value[2] and value[1] < value[3]


def solid_boxes(mp):
    """Keep every measured solid sub-collider; ignore trigger-only support."""
    boxes = []
    for row in mp.get("terrain") or []:
        if row.get("isTrigger") is not False or "Solid" not in str(row.get("collisionTags")): continue
        if any(type(row.get(k)) not in (int, float) or not math.isfinite(row[k]) for k in ("x", "y", "w", "h")): continue
        x, y, w, h = (row[k] for k in ("x", "y", "w", "h"))
        if w > 0 and h > 0: boxes.append(([x-w/2, y-h/2, x+w/2, y+h/2], str(row.get("name") or "terrain")))
    for row in mp.get("pieces") or []:
        # Legacy w/h cannot reconstruct a staircase, collider offsets or rotation.
        for collider in (row.get("geometry") or {}).get("colliders") or []:
            bounds = collider.get("bounds")
            if collider.get("trigger") is False and "Solid" in str(collider.get("collisionTags")) and _bounds(bounds):
                boxes.append((list(bounds), str(row.get("name") or "piece")))
    return boxes


def _inside_polygon(point, vertices):
    inside = False
    x, y = point
    previous = vertices[-1]
    for current in vertices:
        ax, ay = previous
        bx, by = current
        cross = (x-ax)*(by-ay)-(y-ay)*(bx-ax)
        if abs(cross) < 1e-7 and min(ax, bx)-1e-7 <= x <= max(ax, bx)+1e-7 and min(ay, by)-1e-7 <= y <= max(ay, by)+1e-7:
            return True
        if (ay > y) != (by > y) and x < (bx-ax)*(y-ay)/(by-ay)+ax: inside = not inside
        previous = current
    return inside


def mechanisms(mp, position):
    """Describe configured native effects; never claim a ray hit or actual force."""
    px, py = position
    rows = []
    for piece in mp.get("pieces") or []:
        if not control.finite_pair([piece.get("x"), piece.get("y")]): continue
        for effect in piece.get("effects") or []:
            if not isinstance(effect, dict) or not control.finite_pair(effect.get("direction")) or not control.finite_pair(effect.get("originOffset")): continue
            x = piece["x"]+effect["originOffset"][0]
            y = piece["y"]+effect["originOffset"][1]
            area = effect.get("area")
            vertices = None
            if isinstance(area, list) and len(area) >= 6 and len(area) % 2 == 0 and all(type(n) in (int, float) and math.isfinite(n) for n in area):
                vertices = [(piece["x"]+area[i], piece["y"]+area[i+1]) for i in range(0, len(area), 2)]
            distance = math.hypot(x-px, y-py)
            inside = _inside_polygon([px, py], vertices) if vertices else None
            if distance > 16 and not inside: continue
            row = {"piece": piece.get("name"), "kind": effect.get("kind"), "direction": effect["direction"],
                   "originFromMe": [round(x-px, 2), round(y-py, 2)], "centerInsideConfiguredArea": inside,
                   "note": effect.get("note")}
            if vertices: row["areaRelative"] = [[round(vx-px, 2), round(vy-py, 2)] for vx, vy in vertices]
            for key in ("length", "halfWidth", "straight"):
                if key in effect: row[key] = effect[key]
            rows.append((0 if inside else distance, row))
    return [row for _, row in sorted(rows, key=lambda entry: entry[0])[:6]]


class Scene:
    def __init__(self, mp, plan):
        self.mp, self.plan, self.index = mp, plan, 0
        self.boxes = solid_boxes(mp)
        self.foot_offset = None
        self.start = None

    def update_map(self, mp):
        if not isinstance(mp, dict) or not isinstance(mp.get("terrain"), list) or not isinstance(mp.get("pieces"), list):
            raise control.ControlError("observation", "当前场景快照无效，停止使用过期地图")
        self.mp, self.boxes = mp, solid_boxes(mp)

    def target(self, position):
        points = self.plan["waypoints"]
        if self.start is None: self.start = list(position)
        while self.index < len(points)-1:
            point = points[self.index]
            previous = points[self.index-1] if self.index else self.start
            # These are transit/body waypoints, not compulsory landing events.
            passed = previous is not None and abs(point[0]-previous[0]) > .2 and (position[0]-point[0])*(point[0]-previous[0]) >= 0 and position[1] >= point[1]-.8
            if math.dist(position, point) < 1.2 or passed: self.index += 1
            else: break
        return points[self.index]

    def observe(self, observation, recent):
        if not control.finite_pair(observation.get("position")) or not control.finite_pair(observation.get("velocity")):
            raise control.ControlError("observation", "游戏观察缺少有效位置或速度")
        px, py = observation["position"]
        vx, vy = observation["velocity"]
        ground = bool(observation.get("onGround"))
        held = bool(observation.get("jumpHeld"))
        below = [(py-b[3], b, name) for b, name in self.boxes if b[0]-.01 <= px <= b[2]+.01 and 0 < py-b[3] <= 1.2]
        if ground and below: self.foot_offset = min(below, key=lambda r: r[0])[0]
        feet = py - self.foot_offset if self.foot_offset is not None else None
        target = self.target([px, py])
        directions = {}
        for sign, name in ((1, "right"), (-1, "left")):
            obstacles = []
            for b, source in self.boxes:
                distance = b[0]-px if sign == 1 else px-b[2]
                front = b[2] > px+.1 if sign == 1 else b[0] < px-.1
                # Without measured feet, only claim a block if it overlaps center.
                raised = b[3] > (feet+.15 if feet is not None else py+.1)
                if front and -.6 <= distance <= 6 and b[1] < py+.8 and raised:
                    obstacles.append((max(0, distance), {"distanceFromCenter": round(max(0, distance), 2),
                        "topAboveFeet": round(b[3]-feet, 2) if feet is not None else None, "source": source}))
            obstacle = min(obstacles, key=lambda r: r[0])[1] if obstacles else None
            edge = None
            if ground and feet is not None:
                spans = sorted((b[0], b[2]) for b, _ in self.boxes if abs(b[3]-feet) < .15)
                merged = []
                for left, right in spans:
                    if merged and left <= merged[-1][1]+.05: merged[-1][1] = max(merged[-1][1], right)
                    else: merged.append([left, right])
                supporting = next((b for b in merged if b[0]-.05 <= px <= b[1]+.05), None)
                if supporting: edge = max(0, supporting[1]-px if sign == 1 else px-supporting[0])
            # Use measured forward speed, not maximum sprint speed: a stationary
            # spawn still has run-up time even on a relatively short platform.
            edge_deadline = ground and edge is not None and edge <= max(0, vx*sign)*.28+.45
            directions[name] = {"obstacle": obstacle, "supportEdgeDistance": round(edge, 2) if edge is not None else None,
                                "raisedObstacleSoon": obstacle is not None and obstacle["distanceFromCenter"] <= 3.5,
                                "supportEndsSoon": edge is not None and edge <= 2.5,
                                "jumpDeadlineNow": bool(edge_deadline)}
        surfaces = []
        for b, name in self.boxes:
            distance = math.hypot(max(b[0]-px, px-b[2], 0), b[3]-py)
            if distance < 12:
                surfaces.append((distance, {"left": round(b[0]-px, 2), "right": round(b[2]-px, 2), "top": round(b[3]-py, 2), "source": name}))
        stalled = len(recent) >= 2 and all(abs(r["position"][0]-px) < .15 and abs(r["position"][1]-py) < .15 for r in recent[-2:])
        goal_dx = self.plan['goal'][0]-px
        above_goal = py > self.plan['goal'][1]+.8
        brake = above_goal and abs(vx) > 4 and abs(goal_dx) < max(1.8, abs(vx)*.2)
        return {"runner": {"phase": "grounded" if ground else "rising" if vy > .25 else "falling" if vy < -.25 else "airborne_or_settling",
                           "position": [px, py], "velocity": [vx, vy], "onGround": ground, "jumpHeld": held},
                "route": {"strategy": self.plan["plan"], "targetDx": round(target[0]-px, 2), "targetDy": round(target[1]-py, 2),
                          "remainingPoints": self.plan["waypoints"][self.index:self.index+3], "goal": self.plan["goal"]},
                "goalApproach": {"horizontalDistance": round(goal_dx,2), "aboveGoal": above_goal,
                                 "needsBrakingNearGoal": brake, "countersteerDirection": "left" if vx > 0 else "right" if vx < 0 else None,
                                 "notice": "Proximity/speed reminder, not an exact stopping-distance or landing prediction."},
                "directions": directions, "nearbySurfaceTopsRelativeToCenter": [v for _, v in sorted(surfaces, key=lambda r: r[0])[:7]],
                "mechanisms": mechanisms(self.mp, [px, py]),
                "repeatedMovementWithoutDisplacement": stalled,
                "recent": recent[-3:], "notice": "Solid bounds measured at map snapshot; moving objects can change. Head/foot collider shape unknown. Internal trigger tags do not prove lethal objects. No predicted jump guarantee."}


def candidates(state):
    runner = state["runner"]
    skills = [Skill("wait_release", "Release all keys for 0.10s. Can settle spawn or rearm jump; makes no deliberate horizontal progress.", (("neutral", .1),))]
    for direction in ("right", "left"):
        front = state["directions"][direction]
        obstacle = front["obstacle"]
        warning = ""
        if front["raisedObstacleSoon"]:
            warning += f" Raised solid obstacle {obstacle['distanceFromCenter']} units ahead; running cannot climb it."
        if front["supportEndsSoon"]:
            warning += f" Current support ends {front['supportEdgeDistance']} units ahead."
        if front.get("jumpDeadlineNow"):
            warning += " TAKEOFF DEADLINE: a full non-jump sprint will walk off this platform. Jump now to cross a gap instead of falling."
        skills.extend((
            Skill(direction+"_approach", f"Walk {direction} for 0.16s, release jump; precise positioning or landing steering."+warning, ((direction+"_walk", .16),)),
            Skill(direction+"_sprint", f"Sprint {direction} for up to 0.28s, release jump. Cover ground or steer through a falling jump. Ends on a detected landing."+warning, ((direction+"_run", .14), (direction+"_run", .14))),
        ))
        sign = 1 if direction == "right" else -1
        if runner["velocity"][0]*sign < -2:
            skills.append(Skill(direction+"_brake", f"Countersteer {direction} for 0.10s and release jump. Reduce opposite horizontal momentum; reobserve before committing to a full reversal. Useful for landing near a target instead of overshooting.", ((direction+"_walk", .1),)))
        if runner["onGround"]:
            prefix = (("neutral", .08),) if runner["jumpHeld"] else ()
            skills.append(Skill(direction+"_takeoff", f"{'Release jump for 0.08s then' if prefix else 'Newly press jump and'} sprint {direction}, holding jump for up to 0.40s to gain height and clear a raised obstacle/gap. Takeoff requires ground. Ends on a detected landing."+warning, prefix+((direction+"_jump", .1),)*4))
            sign = 1 if direction == "right" else -1
            if runner["velocity"][0]*sign < 8 and (obstacle is None or obstacle["distanceFromCenter"] > 1.5) and (front["supportEdgeDistance"] is None or front["supportEdgeDistance"] > 1.5):
                # A bounded timing heuristic based on relative obstacle distance,
                # not an absolute map coordinate or a claim of simulated reachability.
                runup = round(min(.4, .16+max(0, obstacle["distanceFromCenter"]-2.5)*.125), 3) if obstacle else .16
                if front["supportEdgeDistance"] is not None:
                    runup = min(runup, max(.08, (front["supportEdgeDistance"]-.65)/12.8))
                skills.append(Skill(direction+"_runup_jump", f"Build sprint speed {direction} for {runup:.3f}s (also release old jump), then newly press and hold jump while sprinting {direction} for up to 0.40s. Run-up timing is a bounded estimate from the measured obstacle distance, not a safety guarantee. More horizontal reach than jumping from rest; needs run-up space. Ends on a detected landing."+warning,
                                    ((direction+"_run", runup),)+((direction+"_jump", .1),)*4))
        elif runner["jumpHeld"] and runner["velocity"][1] > 0:
            skills.append(Skill(direction+"_hold_rising", f"Continue holding jump and sprint {direction} for up to 0.20s. Preserve rising-jump height; does not start a new jump. Ends on a detected landing.", ((direction+"_jump", .1),)*2))
        elif front["obstacle"] and front["obstacle"]["distanceFromCenter"] < .65:
            # The observation does not expose OnWall. Offer an uncertain wall-jump
            # press without falsely declaring it available or automatically doing it.
            prefix = (("neutral", .08),) if runner["jumpHeld"] else ()
            skills.append(Skill(direction+"_wall_press", f"New jump press while steering {direction} for 0.20s. Only succeeds if touching a jumpable wall or landing; wall contact is NOT confirmed.", prefix+((direction+"_jump", .2),)))
    return {skill.name: skill for skill in skills}


def run_attempt(game, selector, settings, player, mp, plan, timeout=12, checkpoint=lambda: None, record=lambda row: None, refresh_map=None):
    """Ask Jev once per chosen skill; execute every logged substep unchanged."""
    if type(player) is not int or not 1 <= player <= 4 or type(timeout) not in (int, float) or not .1 <= timeout <= 45:
        raise control.ControlError("config", "实验选手或尝试时长无效")
    settings.validate()
    scene, recent = Scene(mp, plan), []
    session, finished, calls = None, False, 0
    pending, active, was_airborne = [], None, False
    try:
        checkpoint()
        status = game("/control/start", {"player": player, "timeout": timeout, "waitSeconds": settings.wait_seconds})
        session = status.get("session")
        if not session: raise control.ControlError("protocol", "游戏未返回实验会话")
        record({"kind": "start", "version": 2, "motor": "skills", "player": player, "timeout": timeout, "plan": plan})
        deadline = time.monotonic()+1800
        while True:
            checkpoint()
            if time.monotonic() > deadline: raise control.ControlError("watchdog", "实验控制总等待超过 30 分钟")
            if status.get("finished"):
                finished = True
                result = status.get("result")
                if not isinstance(result, dict) or result.get("ok") is not True: raise control.ControlError("game", "游戏未完成本次实验尝试")
                record({"kind": "result", "result": result, "modelCalls": calls})
                return result
            if status.get("waiting") and not status.get("accepted"):
                observation = status.get("observation") or {}
                if active and not observation.get("onGround"): was_airborne = True
                if pending and was_airborne and observation.get("onGround"):
                    record({"kind": "skillEnd", "skill": active, "reason": "landed", "observation": observation, "unexecutedSubsteps": len(pending)})
                    pending.clear()
                if not pending:
                    if calls >= settings.max_decisions: raise control.ControlError("budget", "本次实验已达到决策调用上限")
                    if refresh_map is not None:
                        checkpoint()
                        scene.update_map(refresh_map())
                        record({"kind": "scene", "sequence": status["sequence"], "simulationTime": observation.get("t"),
                                "pieces": scene.mp.get("pieces", [])})
                    state = scene.observe(observation, recent)
                    offered = candidates(state)
                    criteria = {key: skill.description for key, skill in offered.items()}
                    try: choice = selector.choose_options(state, criteria, INSTRUCTIONS, checkpoint)
                    except control.ControlError as error:
                        record({"kind": "decisionRejected", "sequence": status["sequence"], "state": state, "choice": error.detail, "errorKind": error.kind, "error": str(error)})
                        raise
                    checkpoint()
                    active = choice.get("action")
                    if active not in offered: raise control.ControlError("schema", "选择器返回了未提供的动作片段")
                    pending = list(offered[active].steps)
                    was_airborne = not observation.get("onGround")
                    calls += 1
                    record({"kind": "decision", "sequence": status["sequence"], "state": state, "candidates": criteria, "choice": choice,
                            "steps": [{"action": action, "duration": duration} for action, duration in pending]})
                    recent.append({"position": observation["position"], "skill": active})
                action, duration = pending.pop(0)
                if action not in control.ACTIONS or not .08 <= duration <= .5: raise control.ControlError("schema", "动作片段包含无效按键")
                command = {"session": session, "sequence": status["sequence"], "action": action, "duration": duration}
                status = game("/control/input", command)
                record({"kind": "input", "sequence": command["sequence"], "skill": active, "action": action, "duration": duration, "observation": observation})
            time.sleep(.02)
            status = game("/control?session="+urllib.parse.quote(session))
    finally:
        if session and not finished:
            try: game("/control/cancel?session="+urllib.parse.quote(session), {})
            except (OSError, control.ControlError): pass
