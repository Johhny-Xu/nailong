"""Decision tape with strict ordering, a public configuration and live result audits."""
import copy
import hashlib
import json
from pathlib import Path
import re
import threading


class Diverged(RuntimeError):
    pass


def public_config(config):
    controller = config.get("controller") or {}
    return {"controller": {k: controller[k] for k in ("motor", "allowUncertain") if k in controller}, "match": copy.deepcopy(config.get("match", {})), "realPlayers": [c["player"] for c in config.get("contestants", []) if c.get("provider") not in (None, "", "fake") and c.get("apiKey")], "contestants": [
        {k: copy.deepcopy(row[k]) for k in ("id", "player", "name", "character", "color", "model", "persona", "provider") if k in row}
        for row in config.get("contestants", [])]}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def load(root, name):
    if not isinstance(name, str) or not re.fullmatch(r"match_\d{8}_\d{6}(?:_\d+)?", name):
        raise ValueError("回放名称无效")
    path = Path(root) / name / "replay.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1 or not data.get("complete") or not data.get("boxes"):
        raise ValueError("这场比赛尚未完整记录，不能回放")
    if data.get("sha256") != digest({k: v for k, v in data.items() if k != "sha256"}):
        raise ValueError("回放文件校验失败")
    return data


def listing(root):
    rows = []
    for path in sorted(Path(root).glob("match_*/replay.json"), reverse=True)[:30]:
        try:
            data = load(root, path.parent.name)
            rows.append({"id": path.parent.name, "rounds": len(data.get("summary", {}).get("rounds", [])),
                         "scores": data.get("summary", {}).get("scores", {}), "modelCalls": sum(e["kind"] == "model" for e in data["events"])})
        except (ValueError, OSError):
            continue
    return rows


class Tape:
    def __init__(self, path, config, sanitize, source=None):
        self.path = Path(path)
        self.sanitize = sanitize
        self.playing = source is not None
        self.data = copy.deepcopy(source) if source else {"version": 1, "complete": False, "config": public_config(config), "events": [], "chat": [], "boxes": []}
        self.cursor = 0
        self.chat_cursor = 0
        self.lock = threading.RLock()
        self.audit = []

    def save(self):
        with self.lock:
            if self.playing:
                data = {"source": self.data.get("sha256"), "verified": False, "checked": self.cursor, "audit": self.audit}
                target = self.path.with_name("replay-audit.json")
            else:
                data = self.sanitize(copy.deepcopy(self.data))
                data.pop("sha256", None)
                data["sha256"] = digest(data)
                target = self.path
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(target)

    def event(self, kind, key, value=None, compare=False):
        with self.lock:
            if not self.playing:
                self.data["events"].append({"kind": kind, "key": key, "value": self.sanitize(copy.deepcopy(value))})
                self.cursor = len(self.data["events"])
                self.save()
                return value
            if self.cursor >= len(self.data["events"]):
                raise Diverged("回放出现额外步骤：" + kind)
            item = self.data["events"][self.cursor]
            if item["kind"] != kind or item["key"] != key:
                raise Diverged("回放步骤不一致：预期 %s %s，实际 %s %s" % (item["kind"], item["key"], kind, key))
            self.cursor += 1
            expected = copy.deepcopy(item["value"])
            if compare and expected != value:
                self.audit.append({"kind": kind, "key": key, "expected": expected, "actual": value})
                self.save()
                raise Diverged("回放核对失败：" + kind + " " + str(key))
            return expected

    def chat(self, item):
        if self.playing:
            return
        with self.lock:
            self.data["chat"].append({"anchor": self.cursor, "item": self.sanitize(copy.deepcopy(item))})
            self.save()

    def due_chat(self):
        with self.lock:
            due = []
            while self.chat_cursor < len(self.data["chat"]):
                entry = self.data["chat"][self.chat_cursor]
                if entry["anchor"] > self.cursor:
                    break
                due.append(copy.deepcopy(entry["item"]))
                self.chat_cursor += 1
            return due

    def finish(self, summary, boxes):
        if self.playing:
            if self.cursor != len(self.data["events"]):
                raise Diverged("回放提前结束，仍有未执行动作")
            self.event_summary(summary)
            self.save()
            target = self.path.with_name("replay-audit.json")
            data = json.loads(target.read_text(encoding="utf-8")); data["verified"] = True
            target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            self.data.update(complete=True, summary=summary, boxes=boxes)
            self.save()

    def event_summary(self, summary):
        for key in ("scores", "rounds"):
            # Outcome audit ignores recorded wall-clock usage, never gameplay scores.
            if digest(self.data["summary"][key]) != digest(summary[key]):
                raise Diverged("回放最终%s不一致" % ("比分" if key == "scores" else "回合结果"))


def attempt_facts(result):
    return {k: result.get(k) for k in ("ok", "player", "attempt", "result", "cause", "time", "end", "samples", "landings")}


def verify_attempt(expected, actual):
    for key in ("ok", "player", "attempt", "result", "cause"):
        if expected.get(key) != actual.get(key):
            raise Diverged("跑图回放结果不一致：" + key)
    # Even small timing/trajectory deviations can alter the ranking: reject them.
    if expected.get("time") != actual.get("time") or expected.get("end") != actual.get("end") or expected.get("samples") != actual.get("samples"):
        raise Diverged("跑图物理轨迹与原场不同，已停止回放；没有替换结果或比分")
