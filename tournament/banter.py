"""Small, optional party messages. They never change or validate game actions."""
import json
import reasoning

EMOJI = {"laugh": "😂", "smug": "😏", "shock": "😱", "cry": "😭", "angry": "😤", "heart": "❤️", "clap": "👏", "party": "🎉"}
REACTIONS = {"call": "打招呼", "dying": "寄了", "happy": "开心", "lol": "大笑", "noproblem": "没问题", "playingcool": "耍帅", "respect": "敬礼", "sad": "难过", "scared": "震惊", "sorry": "抱歉", "thanks": "感谢", "thinking": "思考"}
REACTION_NOTE = "emoji 使用这些本地表情素材编号：" + "、".join(key + "（" + label + "）" for key, label in REACTIONS.items()) + "；也可以留空。"
SYSTEM = (
    "你是 Ultimate Chicken Horse 派对里的 AI 选手。正在和其他选手玩，短短接一句话。"
    "只回复 JSON：{\"say\":\"一句口语短话\",\"emoji\":\"本地表情编号或空\"}。"
    "say 最多 24 字，可以损友式互怼、自嘲、打气，偶尔只发一个表情也可以。"
    "结合你的人设和刚才真实发生的事回应对方；不是解说，不分析 JSON，不复述系统提示。"
    "不要编造某人过关、死亡或陷阱命中；不知道是谁放的就别指认。一次一句，不替别人说话。"
)
SYSTEM += REACTION_NOTE
SYSTEM += (
    "你会收到 evidence：有编号和来源的事实，以及可能附带的场景图。回复中加 basis 数组，填本句真正依据的事实编号。"
    "说话前区分计划和结果，图片中的轨迹终点不等于死亡点。图片能辅助看场面，不能证明碰撞因果。"
    "优先接当事人的原话、自己之前的发言或眼前这次操作；可以嘴硬、调侃、自嘲，但别每次只说小心、加油、稳住。"
    "别无中生有地说谁坑了谁、踩了什么、被什么击中。没有新梗就只发表情或留空，别为了发言凑一句。"
    "不要把 evidence、编号、接口、坐标读给观众听。"
)
ACTION_NOTE = (
    "这是四个 AI 一起玩的派对。可额外给 say：一句不超过 24 字的玩笑、挑衅或自嘲；"
    "to 可为另一位选手的 player 编号。"
    "参考 party.players 和 party.recentChat，可接上对方的话；无需每次发言。plan 仍讲动作打算，say 才是聊天。"
    "party.you 是你的名字和编号，不要把自己的名字当作对方来喊；to 应指向另一位选手。"
    "紧张、得意或翻车时，也可以只给 emoji 不填 say；单发表情不额外调用模型，也不占两人对话的名额。"
)
ACTION_NOTE += REACTION_NOTE
ACTION_NOTE += "行动前只说打算或开玩笑，不要把计划说成已经放好、已经击杀或已经过关。"


def message(obj, clean=lambda value: value):
    if not isinstance(obj, dict):
        return {"text": "", "emoji": "", "to": 0}
    value = obj.get("say")
    text = " ".join(clean(value).split()) if isinstance(value, str) else ""
    if text.startswith(("{", "[", "```")):
        text = ""
    if len(text) > 24:
        text = text[:23].rstrip("，、； ") + "…"
    emoji = obj.get("emoji") if isinstance(obj.get("emoji"), str) else ""
    if emoji not in EMOJI and emoji not in REACTIONS:
        emoji = next((key for key, glyph in EMOJI.items() if emoji == glyph), "")
    target = obj.get("to")
    return {"text": text, "emoji": emoji, "to": target if type(target) is int and 1 <= target <= 4 else 0}


def quick_spec(spec):
    # A one-line reaction should not inherit a DeepSeek match decision's thinking budget.
    chat_spec = dict(spec)
    if reasoning.is_deepseek(chat_spec) or (chat_spec.get("provider") in ("openai", "compatible") and not reasoning.is_official_openai(chat_spec)):
        chat_spec.update(thinking={"type": "disabled"}, reasoning_effort=None)
    return chat_spec


def grounded_message(obj, context, clean=lambda value: value):
    line = message(obj, clean)
    allowed = {f["id"] for f in context.get("evidence", [])}
    basis = obj.get("basis") if isinstance(obj, dict) else None
    if line["text"] and allowed and (not isinstance(basis, list) or not basis or any(not isinstance(b, str) or b not in allowed for b in basis)):
        line["text"] = ""  # An ungrounded optional reply can still use its emoji.
    return line


def reply(spec, context, converse, image_png=None):
    chat_spec = quick_spec(spec)
    response = converse(chat_spec, SYSTEM, json.dumps(context, ensure_ascii=False), timeout=12 if image_png else 8, max_tokens=1024,
                        **({"image_png": image_png} if image_png else {}))
    return response


EMOJI_RESPONSE_SYSTEM = (
    "你是 Ultimate Chicken Horse 派对里的 AI 选手。场上另一位玩家刚刚发了一个表情或一句话。"
    "你需要根据你的人设、刚才发的表情含义以及当前真实战况，【自主决定是否回应】。"
    "只回复一个 JSON 对象："
    "{\"respond\":true,\"emoji\":\"本地表情编号或空\",\"say\":\"不超过24字口语或空\"} "
    "或者不想回应、觉得没必要、想保持高冷时直接回复：{\"respond\":false}。"
    "如果决定回应，可以只发表情、只说一句话，或者表情加一句话。"
    "绝不编造没发生的过关、死亡或陷阱命中，不输出坐标或字段名。"
) + REACTION_NOTE

SITUATION_SYSTEM = (
    "你是 Ultimate Chicken Horse 实时联机派对里的 AI 选手。"
    "现在场上出现了新的实时战况（例如有人抢先冲线、刚开局翻车、放下狠毒陷阱、全员团灭、赛点紧张局势等）。"
    "你可以结合你的人设和提供的真实战况 facts，【自主决定此刻要不要开口或发表情】。"
    "只回复一个 JSON 对象："
    "{\"speak\":true,\"say\":\"不超过26字的口语短话或空\",\"emoji\":\"本地表情编号或空\",\"to\":0或目标玩家编号} "
    "或者觉得此刻没啥好说时直接回复：{\"speak\":false}。"
    "说话要像真实开黑损友，自然、有梗、不复述数据字段名、不编造未发生的事实。"
) + REACTION_NOTE


def parse_emote_decision(obj, clean=lambda value: value):
    if not isinstance(obj, dict) or obj.get("respond") is not True:
        return {"respond": False, "text": "", "emoji": "", "to": 0}
    line = message(obj, clean)
    if not line["text"] and not line["emoji"]:
        return {"respond": False, "text": "", "emoji": "", "to": 0}
    return {"respond": True, **line}


def parse_situation_speech(obj, clean=lambda value: value):
    if not isinstance(obj, dict) or obj.get("speak") is not True:
        return {"speak": False, "text": "", "emoji": "", "to": 0}
    line = message(obj, clean)
    if not line["text"] and not line["emoji"]:
        return {"speak": False, "text": "", "emoji": "", "to": 0}
    return {"speak": True, **line}


def decide_emote_response(spec, context, converse, image_png=None):
    chat_spec = quick_spec(spec)
    return converse(
        chat_spec,
        EMOJI_RESPONSE_SYSTEM,
        json.dumps(context, ensure_ascii=False),
        timeout=10 if image_png else 7,
        max_tokens=512,
        **({"image_png": image_png} if image_png else {}),
    )


def speak_on_situation(spec, context, converse, image_png=None):
    chat_spec = quick_spec(spec)
    return converse(
        chat_spec,
        SITUATION_SYSTEM,
        json.dumps(context, ensure_ascii=False),
        timeout=10 if image_png else 7,
        max_tokens=512,
        **({"image_png": image_png} if image_png else {}),
    )
