"""Spectator copy only; original events and decisions remain unchanged."""
import re

import knowledge

CAUSES = {"not moving": "无法继续前进", "Falling": "掉下去了", "stuck": "被卡住了", "timeout": "挑战超时",
          "dead": "这次翻车了", "Blackhole": "被黑洞吞掉了", "BlackHole": "被黑洞吞掉了",
          "Fire": "碰到了火焰", "Spikes": "撞上了尖刺", "DeathPit": "掉进了危险区"}


def cause(text):
    if text in CAUSES:
        return CAUSES[text]
    return text if re.search(r"[\u4e00-\u9fff]", text or "") else "这次没能通过"


def cue_detail(text):
    name, separator, detail = (text or "").partition(" · ")
    return name + separator + cause(detail) if separator else cause(text)


def ticker(text):
    text = re.sub(r"^\d\d:\d\d:\d\d\s+", "", text or "").strip()
    placed = re.fullmatch(r"(.+?) 放下 (.+?) @ .+", text)
    if placed:
        name, piece = placed.groups()
        label = knowledge.describe({"name": piece})["label"]
        if not re.search(r"[\u4e00-\u9fff]", label):
            label = "新机关"
        return name + "摆好了" + label + "，下一跳见分晓。"
    attempt = re.fullmatch(r"(.+?) 尝试 (\d+) → (\S+)\s*(.*)", text)
    if attempt:
        name, n, result, reason = attempt.groups()
        outcome = "到旗了！" if result == "goal" else "受阻，没能继续前进。" if result == "stuck" else "超时了。" if result == "timeout" else cause(reason) + "。"
        return name + "第 " + n + " 次挑战" + outcome
    if text.startswith("回合结算 "):
        return "本轮结算完毕，机关留在场上。"
    if text.startswith("比赛结束 "):
        return "本场结束，看看谁拿下最高分。"
    if " 放置确认未到：" in text:
        return text.split(" 放置确认未到：", 1)[0] + "正在核对放置结果，稍等一下。"
    if "：游戏已完成本轮放置" in text:
        return text.split("：", 1)[0] + "的本轮放置已确认，接着来。"
    if "落点预检未通过" in text or "放置被拒" in text:
        clean = text.split("（请求", 1)[0]
        return re.sub(r"（[A-Za-z0-9 _().-]+）", "", clean)[:42]
    if "{" in text or "[" in text:
        return "赛务准备中，马上接着来。"
    text = re.sub(r"\s*@.*", "", text)
    return text[:42]
