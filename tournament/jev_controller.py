"""Opt-in short-action controller. No access to scores, placement or match reset."""
from contextlib import closing
from dataclasses import dataclass, field
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

import model_wait


class ControlError(RuntimeError):
    def __init__(self, kind, message, detail=None):
        super().__init__(message)
        self.kind = kind
        self.detail = detail


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward a configured bearer key to another host.


def system_proxies():
    """A NO_PROXY-only environment must not hide Windows' enabled proxy."""
    proxies = urllib.request.getproxies()
    registry = getattr(urllib.request, "getproxies_registry", None)
    if not any(proxies.get(scheme) for scheme in ("http", "https")) and callable(registry):
        proxies = {**registry(), **proxies}
    return proxies


# Full button states, identical to ExternalRun.Decode. They are permitted input
# primitives, not promises of a collision-free or reachable move.
ACTIONS = {
    "neutral": ("松开所有键，短暂等待或重新允许起跳", {}),
    "right_walk": ("向右步行，松开跳跃", {"right": 1}),
    "left_walk": ("向左步行，松开跳跃", {"left": 1}),
    "right_run": ("向右 sprint，松开跳跃", {"right": 1, "sprint": 1}),
    "left_run": ("向左 sprint，松开跳跃", {"left": 1, "sprint": 1}),
    "right_jump": ("向右 sprint 并按住 jump；已经按住时只是续按，不会凭空再跳", {"right": 1, "sprint": 1, "jump": 1}),
    "left_jump": ("向左 sprint 并按住 jump；已经按住时只是续按，不会凭空再跳", {"left": 1, "sprint": 1, "jump": 1}),
    "jump": ("松开左右，原地按住 jump；续按不是再次起跳", {"jump": 1}),
}
JEV_CRITERIA = {
    "neutral": "Release all buttons; briefly wait or rearm jumping.",
    "right_walk": "Walk right, release jump and sprint.",
    "left_walk": "Walk left, release jump and sprint.",
    "right_run": "Sprint right, release jump.",
    "left_run": "Sprint left, release jump.",
    "right_jump": "Sprint right and HOLD jump. If jump is already held, continue holding, NOT a new jump.",
    "left_jump": "Sprint left and HOLD jump. If jump is already held, continue holding, NOT a new jump.",
    "jump": "Release horizontal input and HOLD jump. Continued holding does NOT start another jump.",
}


@dataclass(frozen=True)
class Settings:
    model: str = "jev-1.14.0"
    api_key: str = field(default="", repr=False)
    base_url: str = "https://api.typesafe.ai"
    step_seconds: float = .2
    request_seconds: float = 8
    wait_seconds: float = 15
    min_confidence: float = .35
    max_decisions: int = 160

    @classmethod
    def from_config(cls, root):
        row = root.get("controller") or {}
        result = cls(model=row.get("model", cls.model), api_key=row.get("apiKey", ""), base_url=row.get("baseUrl", cls.base_url),
                     step_seconds=row.get("stepSeconds", .2), request_seconds=row.get("requestTimeoutSec", 8),
                     wait_seconds=row.get("waitTimeoutSec", 15), min_confidence=row.get("minConfidence", .35),
                     max_decisions=row.get("maxDecisions", 160))
        result.validate()
        return result

    def validate(self):
        for value, low, high in ((self.step_seconds, .08, .5), (self.request_seconds, .2, 60), (self.wait_seconds, 1, 120), (self.min_confidence, 0, 1)):
            if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
                raise ControlError("config", "Jev 控制参数超出允许范围")
        if self.wait_seconds < self.request_seconds + 2:
            raise ControlError("config", "游戏等待上限须比 Jev 请求上限至少多 2 秒")
        if type(self.max_decisions) is not int or not 1 <= self.max_decisions <= 1000:
            raise ControlError("config", "每次尝试的决策上限须为 1 到 1000")
        if not isinstance(self.api_key, str) or not isinstance(self.model, str) or not self.model:
            raise ControlError("config", "Jev 模型或 Key 格式错误")
        url = urllib.parse.urlsplit(self.base_url)
        if url.username or url.password or url.query or url.fragment or url.scheme not in ("https", "http") or not url.hostname:
            raise ControlError("config", "Jev 地址格式错误")
        if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ControlError("config", "远程 Jev 地址须使用 HTTPS")


def choice_request(state, settings):
    return {"model": settings.model, "state": state, "questions": {"next_action": {
        "type": "choice",
        "instructions": "Choose ONE short input action toward the current route target. Use measured relative geometry and velocity; do not invent surfaces or wind. Held jump must be released before another jump. If movementFeedback says repeated horizontal input produced no displacement, do not keep repeating that same run: consider jumping over a step, rearming jump, or changing direction. A jump command while still on ground with jumpHeld=true has not proved a successful takeoff. Each action lasts actionIntervalSeconds. Options are permitted inputs, NOT guaranteed safe moves.",
        "criteria": JEV_CRITERIA,
    }}}


def parse_choice(response, allowed=None):
    allowed = set(ACTIONS if allowed is None else allowed)
    if not isinstance(response, dict):
        raise ControlError("schema", "Jev 回复不是结构化对象")
    answer = (response.get("answers") or {}).get("next_action") or {}
    choice, confidence = answer.get("choice"), answer.get("confidence")
    probabilities = answer.get("probabilities")
    if answer.get("type") != "choice" or choice not in allowed or type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ControlError("schema", "Jev 返回了动作库以外的动作或无效置信度")
    if not isinstance(probabilities, dict) or set(probabilities) != allowed or any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in probabilities.values()) or abs(sum(probabilities.values()) - 1) > .02:
        raise ControlError("schema", "Jev 动作概率分布无效")
    if probabilities[choice] < max(probabilities.values()) - 1e-6:
        raise ControlError("schema", "Jev 选择与概率分布不一致")
    usage = response.get("usage") or {}
    return {"action": choice, "confidence": confidence, "probabilities": probabilities, "model": str(response.get("model") or ""),
            "usage": {k: v for k, v in usage.items() if k in ("input_tokens", "output_tokens") and type(v) is int and v >= 0}}


class JevSelector:
    """Dedicated TypeSafe adapter; errors never include request bodies or keys."""
    def __init__(self, settings):
        settings.validate()
        if not settings.api_key:
            raise ControlError("config", "尚未配置 Jev Key；请在 tournament/config.json 的 controller.apiKey 填写")
        self.settings = settings

    def choose(self, state, checkpoint=lambda: None):
        return self._request(choice_request(state, self.settings), checkpoint)

    def choose_options(self, state, criteria, instructions, checkpoint=lambda: None):
        """Bind each reply to the exact candidates offered for this observation."""
        if not isinstance(criteria, dict) or not 1 <= len(criteria) <= 255 or any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in criteria.items()):
            raise ControlError("schema", "实验动作候选无效")
        payload = {"model": self.settings.model, "state": state, "questions": {"next_action": {
            "type": "choice", "instructions": instructions, "criteria": criteria}}}
        return self._request(payload, checkpoint)

    def _request(self, payload, checkpoint):
        settings = self.settings
        request = urllib.request.Request(settings.base_url.rstrip("/") + "/v1/systemone",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + settings.api_key, "Content-Type": "application/json"}, method="POST")
        started = time.monotonic()
        try:
            with closing(model_wait.lines(request, settings.request_seconds, checkpoint, handlers=(NoRedirect(), urllib.request.ProxyHandler(system_proxies())))) as lines:
                parts, size = [], 0
                for raw in lines:
                    size += len(raw)
                    if size > 1024 * 1024: raise ControlError("schema", "Jev 回复过大")
                    parts.append(raw)
            result = parse_choice(json.loads(b"".join(parts)), payload["questions"]["next_action"]["criteria"])
        except urllib.error.HTTPError as ex:
            code = ex.code
            ex.close()
            if code == 451:
                raise ControlError("http_451", "Jev 返回 HTTP 451：服务限制当前访问地区，请向 TypeSafe 确认可用地区") from None
            raise ControlError("http_%d" % code, "Jev 接口返回 HTTP %d" % code) from None
        except (TimeoutError, urllib.error.URLError, OSError):
            raise ControlError("network", "Jev 请求超时或连接失败") from None
        except (ValueError, TypeError, AttributeError):
            raise ControlError("schema", "Jev 回复无法识别") from None
        result["latencyMs"] = round((time.monotonic() - started)*1000)
        if result["confidence"] < settings.min_confidence:
            raise ControlError("uncertain", "Jev 对下一步把握不足，已停止本次实验控制", result)
        return result


def finite_pair(value):
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(type(n) in (int, float) and math.isfinite(n) for n in value)


def route_plan(value, goal):
    """Validate a planner's bounded route. No derived targets or invented landings."""
    if not isinstance(value, dict) or not finite_pair(goal): raise ControlError("plan", "路线或终点无效")
    points = value.get("waypoints") or [goal]
    if not isinstance(points, list) or not 1 <= len(points) <= 12 or not all(finite_pair(p) for p in points):
        raise ControlError("plan", "路线须包含 1 到 12 个有效坐标")
    points = [list(p) for p in points]
    if math.dist(points[-1], goal) > .1:
        if len(points) == 12: raise ControlError("plan", "路线最后一点必须接近旗子，或给终点留一个位置")
        points.append(list(goal))
    return {"plan": str(value.get("plan") or "按路线接近终点")[:90], "waypoints": points, "goal": list(goal)}


class RouteProgress:
    def __init__(self, plan):
        self.plan, self.index = plan, 0

    def target(self, observation):
        position = observation["position"]
        points = self.plan["waypoints"]
        # Reaching a waypoint is not the same as engine-confirmed success.
        while self.index < len(points)-1 and math.dist(position, points[self.index]) < 1.2:
            self.index += 1
        return points[self.index]


def compact_state(observation, mp, route, recent=None):
    if not finite_pair(observation.get("position")) or not finite_pair(observation.get("velocity")):
        raise ControlError("observation", "游戏观察缺少有效位置或速度")
    px, py = observation["position"]
    target = route.target(observation)
    surfaces = []
    for row in mp.get("terrain") or []:
        if row.get("isTrigger") is not False or "Solid" not in str(row.get("collisionTags")): continue
        if any(type(row.get(k)) not in (int, float) or not math.isfinite(row[k]) for k in ("x", "y", "w", "h")): continue
        if row["w"] <= 0 or row["h"] <= 0: continue
        distance = math.hypot(max(abs(px-row["x"])-row["w"]/2, 0), max(abs(py-row["y"])-row["h"]/2, 0))
        surfaces.append((distance, {"leftFromMe": round(row["x"]-row["w"]/2-px, 2), "rightFromMe": round(row["x"]+row["w"]/2-px, 2), "topFromMe": round(row["y"]+row["h"]/2-py, 2)}))
    pieces = []
    for row in mp.get("pieces") or []:
        if type(row.get("x")) not in (int, float) or type(row.get("y")) not in (int, float): continue
        distance = math.hypot(row["x"]-px, row["y"]-py)
        if distance < 12:
            item = {k: row.get(k) for k in ("name", "x", "y", "w", "h", "rot", "effects")}
            colliders=[]
            for collider in (row.get('geometry') or {}).get('colliders') or []:
                bounds=collider.get('bounds')
                if not isinstance(bounds,list) or len(bounds)!=4 or any(type(v) not in (int,float) or not math.isfinite(v) for v in bounds):continue
                colliders.append({'relativeBounds':[round(bounds[0]-px,3),round(bounds[1]-py,3),round(bounds[2]-px,3),round(bounds[3]-py,3)],
                                  'trigger':collider.get('trigger'),'shape':collider.get('shape'),'collisionTags':collider.get('collisionTags')})
            if colliders:item['collisionBoxes']=colliders
            pieces.append((distance, item))
    dx, dy = target[0]-px, target[1]-py
    history = (recent or [])[-3:]
    horizontal = [r for r in history if str(r.get("action", "")).startswith(("left_", "right_")) and finite_pair(r.get("position"))]
    stalled = len(horizontal) >= 2 and all(abs(r["position"][0]-px) < .15 for r in horizontal[-2:])
    movement = {"repeatedHorizontalInputWithoutDisplacement": stalled,
                "onGroundWhileJumpHeld": bool(observation.get("onGround") and observation.get("jumpHeld")),
                "notice": "Derived from actual positions, not an inferred collision cause. Holding jump again is not a new press; release then press to rearm."}
    return {"runner": observation, "strategy": route.plan["plan"], "target": target,
            "movementFeedback": movement,
            "targetRelation": {"horizontal": "right" if dx > .3 else "left" if dx < -.3 else "aligned", "vertical": "above" if dy > .5 else "below" if dy < -.5 else "level", "dx": round(dx, 2), "dy": round(dy, 2)},
            "nearbySolidTerrain": [v for _, v in sorted(surfaces, key=lambda r: r[0])[:6]],
            "nearbyPieces": [v for _, v in sorted(pieces, key=lambda r: r[0])[:6]],
            "body": {k: (mp.get("body") or {}).get(k) for k in ("runSpeed", "sprintSpeed", "jumpSpeed", "killY")},
            "recent": (recent or [])[-4:], "notice": "Terrain bounds and collisionBoxes are measured. collisionBoxes order is left,bottom,right,top relative to the runner; triggers are NOT solid supports. Legacy piece w/h is only the largest sub-collider, NOT the entire staircase. Rotated or curved boxes may contain empty space. Moving pieces may have changed since this map snapshot. No collision-free guarantee."}


class LocalGame:
    def __init__(self, url="http://127.0.0.1:28850"):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ControlError("config", "实验控制只连接本机游戏")
        self.url = url.rstrip("/")

    def __call__(self, path, body=None):
        request = urllib.request.Request(self.url+path, data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
        with urllib.request.urlopen(request, timeout=5) as response: result = json.load(response)
        if result.get("ok") is False: raise ControlError("game", str(result.get("error") or "游戏拒绝实验请求"))
        return result


def run_attempt(game, selector, settings, player, mp, plan, timeout=12, checkpoint=lambda: None, record=lambda row: None):
    """One native attempt, many bounded decisions. No automatic fallback player."""
    if type(player) is not int or not 1 <= player <= 4 or type(timeout) not in (int, float) or not .1 <= timeout <= 45:
        raise ControlError("config", "实验选手或尝试时长无效")
    settings.validate()
    session, finished = None, False
    route, recent = RouteProgress(plan), []
    calls = 0
    try:
        checkpoint()
        status = game("/control/start", {"player": player, "timeout": timeout, "waitSeconds": settings.wait_seconds})
        session = status.get("session")
        if not session: raise ControlError("protocol", "游戏未返回实验会话")
        record({"kind": "start", "version": 1, "player": player, "timeout": timeout, "plan": plan})
        deadline = time.monotonic() + 1800  # Emergency watchdog for this standalone experiment.
        while True:
            checkpoint()
            if time.monotonic() > deadline: raise ControlError("watchdog", "实验控制总等待超过 30 分钟")
            if status.get("finished"):
                finished = True
                result = status.get("result")
                if not isinstance(result, dict) or result.get("ok") is not True: raise ControlError("game", "游戏未完成本次实验尝试")
                record({"kind": "result", "result": result, "modelCalls": calls})
                return result
            if status.get("waiting") and not status.get("accepted"):
                if calls >= settings.max_decisions: raise ControlError("budget", "本次实验已达到决策调用上限")
                observation = status.get("observation") or {}
                state = compact_state(observation, mp, route, recent)
                state["actionIntervalSeconds"] = settings.step_seconds
                try:
                    choice = selector.choose(state, checkpoint)
                except ControlError as error:
                    record({"kind": "decisionRejected", "sequence": status["sequence"], "state": state, "choice": error.detail,
                            "errorKind": error.kind, "error": str(error)})
                    raise
                checkpoint()
                action = choice.get("action")
                if action not in ACTIONS: raise ControlError("schema", "选择器返回了未知动作")
                # The route may select actions, but only the game changes the world.
                command = {"session": session, "sequence": status["sequence"], "action": action, "duration": settings.step_seconds}
                status = game("/control/input", command)
                calls += 1
                recent.append({"position": observation["position"], "action": action})
                record({"kind": "decision", "sequence": command["sequence"], "state": state, "choice": choice, "duration": settings.step_seconds})
            time.sleep(.03)
            status = game("/control?session="+urllib.parse.quote(session))
    finally:
        if session and not finished:
            try: game("/control/cancel?session="+urllib.parse.quote(session), {})
            except (OSError, ControlError): pass


def playback_script(rows, player):
    result = next((r["result"] for r in reversed(rows) if r.get("kind") == "result"), None)
    steps = ((result or {}).get("control") or {}).get("steps")
    if not result or not result.get("ok") or not steps: raise ControlError("replay", "实验记录尚未完整结束，不能重放")
    if type(player) is not int or not 1 <= player <= 4 or not isinstance(steps, list) or not 1 <= len(steps) <= 1000:
        raise ControlError("replay", "实验重放选手或步数无效")
    previous = -1
    for step in steps:
        if not isinstance(step, dict) or type(step.get("t")) not in (int, float) or not math.isfinite(step["t"]) or step["t"] <= previous:
            raise ControlError("replay", "实验重放的时间轴无效")
        previous = step["t"]
        if set(step)-{"t", "left", "right", "up", "down", "jump", "sprint"} or any(type(v) is not int or v not in (0, 1) for k, v in step.items() if k != "t"):
            raise ControlError("replay", "实验重放的按键无效")
    timeout = result.get("timeout")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not .1 <= timeout <= 45:
        raise ControlError("replay", "实验重放时长无效")
    # Native timestamps, rather than summed requested durations, preserve frame rounding.
    return {"player": player, "timeout": timeout, "steps": steps, "speed": 1}


PLAN_SYSTEM = ('你是超级鸡马参赛者，只规划自己的路线，不生成按键脚本。根据实际地图、出生点和终点，输出 JSON：'
               '{"plan":"一句简短第一人称打算","waypoints":[[x,y],...] }。最多12个途经点。'
               '途经点是希望身体接近的位置；不要把危险物、触发区域或未知道具一概当作可站立平台。'
               'geometry.colliders 是各段实际碰撞盒，bounds 顺序为左、下、右、上。旧 w/h 只是最大单段，不是整段楼梯占地。'
               'collisionTags 是引擎内部分类，不等于外观或致死机制；普通木板、楼梯、L形梁也有内部 Hazard 小触发器，不能据此编造它们有尖刺。'
               '道具机制优先按 obstacleGuide 和已核实组件理解；未知危险区不能反过来声称一定安全。'
               '优先规划少量清晰落脚点，身体目标不要放进实体碰撞盒内部；触发器不是支撑面。最终目标是旗子，不能声称一定能过。'
               'effects.direction 是原生组件给出的真实作用方向，不能从 rot 或名字猜；移动机关的 geometry 只是此刻位置，不是永久平台。'
               'body.gravity 是基础重力，原版持跳有额外重力曲线，不能直接套恒定重力抛体公式推断只能跳约2.8格。'
               '正常角色在当前原版参数下，实测持跳约0.5秒可上升约5格；有初速度的 sprint 跳同高度水平约8～10格。'
               '这些仅是无机关的实测参考，不是任意尺寸角色、风场或落点都能达到的保证；要给落脚点留余量。'
               'lastAttempt 若存在，就是上次真实尝试的轨迹、按键及结果。根据它明确调整途经点或起跳策略，不要原样照抄失败路线。'
               '未给出的碰撞原因、机关命中或推力是否激活，不能自行编造。每次执行都消耗一次原生尝试。')


def attempt_feedback(result, rows, previous_plan=None):
    """Measured failure evidence for the next planner; no inferred death cause."""
    if not isinstance(result, dict): raise ControlError('observation', '上次尝试结果无效')
    decisions = [row for row in rows if row.get('kind') == 'decision']
    recent = []
    for row in decisions[-8:]:
        runner = (row.get('state') or {}).get('runner') or {}
        recent.append({'position': runner.get('position'), 'velocity': runner.get('velocity'),
                       'onGround': runner.get('onGround'), 'choice': (row.get('choice') or {}).get('action')})
    samples = result.get('samples') or []
    return {'result': result.get('result'), 'cause': result.get('cause'), 'nativeAttempt': result.get('attempt'),
            'time': result.get('time'), 'end': result.get('end'), 'samples': samples[-60::2],
            'landings': (result.get('landings') or [])[-8:], 'recentControls': recent,
            'actualSteps': ((result.get('control') or {}).get('steps') or [])[-60:],
            'previousPlan': previous_plan,
            'notice': '轨迹和动作是实测；cause 仅保留游戏返回值。没有推断具体碰撞物。新尝试从出生点重新开始，不是从失败位置继续。'}


def plan_with_model(spec, mp, player, spawn=None, image_png=None, checkpoint=None, last_attempt=None, timeout=120, on_delta=None):
    """The contestant owns the route; Jev cannot silently replace its strategy."""
    import brain
    if not spec.get('apiKey') or spec.get('provider') in (None, '', 'fake'):
        raise ControlError('plan', '路线规划需要配置真实参赛模型')
    payload = {'map': mp, 'runner': {'player': player, 'spawn': spawn},
               'notice': '请给出明确的中间接近位置和落脚顺序，而不是只重复旗子坐标。坐标是身体希望接近的位置；地形中心不是上沿。'}
    import knowledge
    payload['obstacleGuide'] = knowledge.obstacles(mp.get('pieces') or [])
    if last_attempt is not None: payload['lastAttempt'] = last_attempt
    reply = brain.converse(spec, PLAN_SYSTEM, json.dumps(payload, ensure_ascii=False), timeout=timeout, max_tokens=8192,
                           image_png=image_png, checkpoint=checkpoint, on_delta=on_delta)
    parsed = brain.parse_json_object(reply.get('text')) or {}
    goal = [(mp.get('goal') or {}).get(k) for k in ('x', 'y')]
    plan = route_plan(parsed, goal)
    if not parsed.get('waypoints'):
        text=str(reply.get('text') or '').replace(spec['apiKey'],'••••')[:1200]
        raise ControlError('plan', '规划模型没有给出途经点，不能把空回复当成已规划路线',
                           {'finalText':text,'usage':{k:reply.get(k) for k in ('prompt','completion','ms')}})
    return plan, {k: reply.get(k) for k in ('prompt', 'completion', 'ms')}
