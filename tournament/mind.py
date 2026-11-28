"""Retries, validation, and the two-at-a-time gate in front of brain.converse."""
import json
import threading
import time

import brain

GATE = threading.Semaphore(4)
DELAYS = (2, 5, 10)


def think(spec, system, user, image_png=None, timeout=50, retries=3, validate=None, repair="只回一个 JSON 对象，不要解释。", on_delta=None, on_retry=None, checkpoint=None):
    last = {"ok": False, "kind": "parse", "error": "没有回复", "text": "", "obj": None, "prompt": 0, "completion": 0, "ms": 0}
    prompt = user
    history = []
    total_prompt = total_completion = 0
    started = time.monotonic()
    def finish(result):
        result.update(attemptHistory=history, requests=len(history), prompt=total_prompt, completion=total_completion,
                      ms=int((time.monotonic() - started) * 1000))
        return result
    for attempt in range(max(1, retries)):
        try:
            if checkpoint:
                checkpoint()
            while not GATE.acquire(timeout=.2):
                if checkpoint:
                    checkpoint()
            try:
                options = {"checkpoint": checkpoint} if checkpoint else {}
                reply = brain.converse(spec, system, prompt, timeout=timeout, image_png=image_png, on_delta=on_delta, **options)
            finally:
                GATE.release()
        except brain.ModelError as ex:
            last = {"ok": False, "kind": ex.kind, "error": str(ex), "text": "", "obj": None, "prompt": 0, "completion": 0, "ms": 0}
            history.append({"attempt": attempt + 1, "kind": ex.kind, "error": str(ex)})
            if ex.kind in ("auth", "fatal") or attempt + 1 >= retries:
                return finish(last)
            wait_retry(DELAYS[min(attempt, len(DELAYS) - 1)], checkpoint)
            continue
        text = reply.get("text") or ""
        obj = brain.parse_json_object(text)
        total_prompt += int(reply.get("prompt") or 0)
        total_completion += int(reply.get("completion") or 0)
        issues = []
        last = {
            "ok": False,
            "kind": "parse",
            "error": "回复无法解析为 JSON 对象；请检查引号、逗号、括号并只返回一个对象",
            "text": text,
            "obj": obj,
            "prompt": reply.get("prompt") or 0,
            "completion": reply.get("completion") or 0,
            "ms": reply.get("ms") or 0,
        }
        if obj is not None:
            checked = validate(obj) if validate is not None else True
            if checked:
                last.update(ok=True, kind="ok", error="", obj=getattr(checked, "value", obj))
            else:
                issues = getattr(checked, "issues", []) or [{"code": "action_invalid", "field": "$", "message": "JSON 格式正确，但动作不符合本轮规则；请检查当前可选道具、手持物和动作字段"}]
                last.update(kind="validation", error="；".join(i["message"] for i in issues[:4]), issues=issues)
        history.append({"attempt": attempt + 1, "kind": last["kind"], "error": last["error"], "issues": issues, "text": text[:6000],
                        "prompt": reply.get("prompt") or 0, "completion": reply.get("completion") or 0})
        if last["ok"]:
            return finish(last)
        if attempt + 1 >= retries:
            return finish(last)
        feedback = {"previousReply": text[:6000], "kind": last["kind"], "reason": last["error"], "issues": issues,
                    "instruction": "只修正明确指出的问题；以本轮可选清单和 heldPiece 为准，不要自行更换手里的道具。" + repair}
        prompt = user + "\n\n纠错反馈：\n" + json.dumps(feedback, ensure_ascii=False)
        if on_retry:
            on_retry(feedback)
        wait_retry(DELAYS[min(attempt, len(DELAYS) - 1)], checkpoint)
    return finish(last)


def wait_retry(seconds, checkpoint):
    if checkpoint is None:
        time.sleep(seconds)
        return
    remaining = seconds
    while remaining > 0:
        checkpoint()
        step = min(.2, remaining)
        time.sleep(step)
        remaining -= step
