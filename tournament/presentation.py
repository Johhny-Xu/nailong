"""Measured match context and captions. Never invent a collision or a winning outcome."""
import math


def stakes(player, scores, contestants, win_score, rnd, total_rounds, goal_already=False):
    score = scores.get(player, 0)
    lead = max(scores.values(), default=0)
    leaders = [c["name"] for c in contestants if scores.get(c["player"], 0) == lead]
    if lead == 0:
        return "已有选手到旗，争取更好名次" if goal_already else "先争取本场第一次到旗"
    if score < lead:
        return ("最后一轮，" if rnd == total_rounds else "") + "落后领跑者 %d 分" % (lead - score)
    if win_score > score and win_score - score <= 3:
        return "距获胜分数还差 %d 分" % (win_score - score)
    if len(leaders) > 1:
        own_name = next((c["name"] for c in contestants if c["player"] == player), "")
        return "与 %s 并列领先" % "、".join(n for n in leaders if n != own_name)
    return "目前领跑，看看能否继续拉开"


def retry_review(result, goal):
    rows = (result or {}).get("samples") or []
    if not rows:
        return None
    review = {"endPosition": rows[-1][1:3], "cause": result.get("cause"), "result": result.get("result"),
              "instruction": "先解释上次实际卡在哪一段，再调整相应起跳时机、方向或 sprint；不要只改一句想法。未确认的碰撞对象不要猜。"}
    if goal:
        distances = [math.hypot(row[1] - goal["x"], row[2] - goal["y"]) for row in rows]
        review["closestDistanceToGoal"] = round(min(distances), 2)
        review["closestAtSeconds"] = rows[distances.index(min(distances))][0]
    return review


def progress_caption(name, previous, current, goal):
    if not previous or not goal or current.get("result") == "goal":
        return ""
    before = retry_review(previous, goal)
    after = retry_review(current, goal)
    if not before or not after:
        return ""
    gain = before.get("closestDistanceToGoal", 0) - after.get("closestDistanceToGoal", 0)
    if gain >= 2:
        return "%s 这次离旗子又近了 %.0f 格。" % (name, gain)
    return ""


def result_caption(scores, contestants):
    best = max(scores.values(), default=0)
    leaders = [c["name"] for c in contestants if scores.get(c["player"], 0) == best]
    if len(leaders) > 1:
        return "全员同分，本场平局" if len(leaders) == len(contestants) else "并列领先 · " + "、".join(leaders)
    return "冠军 · " + leaders[0] if leaders else "本场结束"
