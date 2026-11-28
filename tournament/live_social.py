"""Live in-match emoji, autonomous emote-response, and real-time battle speech engine."""
import copy
import random
import threading
import time

import banter
import brain
import coplay
import gundam_cockpit
import jev_gateway
import mind

EMOTE_CATALOG = [
    {"code": "lol", "label": "大笑", "glyph": "😂", "mood": "taunt"},
    {"code": "playingcool", "label": "耍帅", "glyph": "😎", "mood": "smug"},
    {"code": "scared", "label": "震惊", "glyph": "😱", "mood": "shock"},
    {"code": "dying", "label": "寄了", "glyph": "💀", "mood": "tilt"},
    {"code": "respect", "label": "敬礼", "glyph": "🫡", "mood": "praise"},
    {"code": "call", "label": "打招呼", "glyph": "👋", "mood": "greet"},
    {"code": "happy", "label": "开心", "glyph": "🎉", "mood": "cheer"},
    {"code": "noproblem", "label": "没问题", "glyph": "👌", "mood": "calm"},
    {"code": "sad", "label": "难过", "glyph": "😭", "mood": "sad"},
    {"code": "sorry", "label": "抱歉", "glyph": "🙏", "mood": "apology"},
    {"code": "thanks", "label": "感谢", "glyph": "❤️", "mood": "thanks"},
    {"code": "thinking", "label": "思考", "glyph": "🤔", "mood": "think"},
]
EMOTE_BY_CODE = {item["code"]: item for item in EMOTE_CATALOG}
EMOTE_GLYPH = {item["code"]: item["glyph"] for item in EMOTE_CATALOG}
EMOTE_GLYPH.update(banter.EMOJI)

# Persona-aware local reaction bank (used when a seat is local AI without an external LLM key)
_LOCAL_EMOTE_REACTIONS = {
    "lol": [
        ("playingcool", "笑什么笑，待会儿看你掉坑！"),
        ("dying", "别嘲讽了，刚才手滑！"),
        ("lol", "哈哈哈彼此彼此"),
        ("noproblem", ""),
    ],
    "playingcool": [
        ("lol", "这么自信？旗子可还没拿到呢"),
        ("scared", "大佬轻点秀！"),
        ("respect", "行，这波确实帅"),
        ("playingcool", ""),
    ],
    "scared": [
        ("lol", "慌啥，这才刚开始"),
        ("noproblem", "稳住，能过！"),
        ("scared", "我也看傻了"),
    ],
    "dying": [
        ("lol", "哈哈哈哈经典复刻！"),
        ("respect", "一路走好，我替你冲"),
        ("sorry", "那个机关真不是冲你放的"),
        ("lol", ""),
    ],
    "respect": [
        ("thanks", "承让承让！"),
        ("playingcool", "基本操作"),
        ("happy", ""),
    ],
    "call": [
        ("call", "来啦来啦，准备开冲！"),
        ("noproblem", "收到，这把看我的"),
        ("happy", ""),
    ],
    "happy": [
        ("happy", "这把氛围拉满了"),
        ("playingcool", "别高兴太早哦"),
        ("respect", ""),
    ],
    "sad": [
        ("sorry", "下把帮你垫块板"),
        ("lol", "哈哈哈下次一定"),
        ("noproblem", "别急，还有机会翻盘"),
    ],
    "sorry": [
        ("noproblem", "没事，下轮还你一个陷阱"),
        ("dying", "你这道歉毫无诚意！"),
        ("lol", ""),
    ],
    "thanks": [
        ("noproblem", "小事一桩"),
        ("playingcool", "记得给我让路就行"),
        ("happy", ""),
    ],
    "thinking": [
        ("scared", "你在憋什么大坏招？"),
        ("thinking", "我也在算这条路怎么走"),
        ("lol", ""),
    ],
    "noproblem": [
        ("playingcool", "那这把就看真本事了"),
        ("happy", ""),
    ],
}

_LOCAL_SITUATION_LINES = {
    "trap_placed": [
        ("scared", "{actor}放了个{piece}，这路更阴间了！"),
        ("lol", "{actor}这手{piece}摆得够损啊"),
        ("thinking", "记住了，一会儿跳过{actor}的{piece}"),
    ],
    "bridge_placed": [
        ("thanks", "{actor}垫了块{piece}，谢啦借过！"),
        ("happy", "有{piece}能踩了，这把稳一点"),
        ("playingcool", "路修好了，谁先抢旗各凭本事"),
    ],
    "race_start": [
        ("playingcool", "开跑！第一名我先收下了"),
        ("call", "冲冲冲，别挡道！"),
        ("happy", ""),
    ],
    "race_mid_lead": [
        ("playingcool", "领先啦，后面的吃尾气吧！"),
        ("scared", "{actor}冲太快了，拦住他！"),
        ("lol", "别得意，前面还有机关呢"),
    ],
    "first_goal": [
        ("happy", "拿下首达！这波路线太丝滑了"),
        ("respect", "{actor}太快了，这也能一次过！"),
        ("playingcool", "旗子到手，轻松拿捏"),
    ],
    "solo_goal": [
        ("playingcool", "全场只有我过了？独享高分！"),
        ("scared", "就{actor}一个人过了，太离谱了"),
    ],
    "fast_death": [
        ("dying", "不是吧，开局两秒就寄了？！"),
        ("lol", "{actor}这落地成盒速度创纪录了"),
        ("scared", "前面有坑！刚看到{actor}飞下去了"),
    ],
    "player_dead": [
        ("dying", "差一点就过去了，气死！"),
        ("lol", "{actor}倒在{cause}上了哈哈哈"),
        ("sad", "这机关也太刁钻了"),
    ],
    "all_dead": [
        ("dying", "全军覆没！这图已经没法走了"),
        ("lol", "团灭哈哈哈，下轮赶紧拿炸弹吧"),
    ],
    "all_win": [
        ("scared", "全员过关等于白跑？太简单了！"),
        ("thinking", "下轮必须加点陷阱，不能让大家都过"),
    ],
    "match_point": [
        ("scared", "{actor}快到赛点了，大伙快针对一下！"),
        ("playingcool", "就差临门一脚，这把直接终结比赛"),
    ],
}


def normalize_emoji(value):
    if not isinstance(value, str):
        return ""
    v = value.strip()
    if v in banter.REACTIONS:
        return v
    if v in banter.EMOJI:
        return v
    for code, glyph in EMOTE_GLYPH.items():
        if v == glyph:
            return code
    return ""


class LiveSocialEngine:
    """Manages live emotes, autonomous AI emote-response choices, and battle commentary."""

    def __init__(self):
        self._lock = threading.Lock()
        self._player_cooldown = {}  # player -> monotonic timestamp
        self._global_last_situation = 0.0
        self._inbox = []  # recent chat/emote items for external MCP agents & polling
        self._pending_responses = {}  # message_id -> set of players who already processed/replied
        self._listeners = []

    def reset(self):
        with self._lock:
            self._player_cooldown.clear()
            self._global_last_situation = 0.0
            self._inbox.clear()
            self._pending_responses.clear()

    def recent_items(self, since_id=None, limit=20):
        with self._lock:
            items = list(self._inbox)
        if since_id:
            for idx, item in enumerate(items):
                if item.get("id") == since_id:
                    items = items[idx + 1:]
                    break
        return items[-max(1, min(limit, 50)):]

    def _can_speak(self, player, cooldown_sec=5.0):
        now = time.monotonic()
        with self._lock:
            until = self._player_cooldown.get(player, 0.0)
            if now < until:
                return False
            self._player_cooldown[player] = now + cooldown_sec
            return True

    def send_emote(self, arena, player, emoji="", text="", to=0, source="live", depth=0, reply_to_id=""):
        """Send an emoji and/or chat message during gameplay and trigger AI response choices."""
        code = normalize_emoji(emoji)
        clean_text = " ".join(arena.public_text(text or "").split()) if isinstance(text, str) else ""
        if len(clean_text) > 28:
            clean_text = clean_text[:27].rstrip("，、； ") + "…"
        if not code and not clean_text:
            return {"ok": False, "error": "表情和消息不能同时为空"}

        roster = arena.active_contestants()
        speaker = next((c for c in roster if c["player"] == player), None)
        if speaker is None:
            return {"ok": False, "error": "未找到选手 %s" % player}

        with arena.LOCK:
            match_id = arena.STATE.get("matchId") or ""
            rnd = arena.STATE.get("round") or 0
            running = arena.RUNNING

        target = int(to) if isinstance(to, int) and 1 <= to <= 4 and to != player else 0
        line = {"text": clean_text, "emoji": code, "to": target}

        if running and match_id:
            ok = arena.emit_chat(speaker, line, target, match_id, rnd, spectator=False)
            if not ok:
                return {"ok": False, "error": "当前状态无法发送（可能已暂停或停赛）"}
            with arena.LOCK:
                emitted = copy.deepcopy(arena.STATE["chat"][-1]) if arena.STATE.get("chat") else None
        else:
            emitted = arena.public_data({
                "id": str(time.time_ns()),
                "player": speaker["player"],
                "name": speaker["name"],
                "character": speaker.get("character", ""),
                "color": speaker.get("color", "#ffffff"),
                "text": clean_text,
                "emoji": code,
                "to": target,
                "round": rnd,
                "at": time.time(),
            })
            with arena.LOCK:
                arena.STATE["chat"] = (arena.STATE.get("chat", []) + [emitted])[-8:]
            arena.HUD_DIRTY.set()

        if emitted:
            emitted["source"] = source
            emitted["depth"] = depth
            if reply_to_id:
                emitted["replyTo"] = reply_to_id
            with arena.LOCK:
                chat_list = arena.STATE.get("chat") or []
                for entry in reversed(chat_list):
                    if entry.get("id") == emitted.get("id"):
                        entry["source"] = source
                        entry["depth"] = depth
                        if reply_to_id:
                            entry["replyTo"] = reply_to_id
                        break
            with self._lock:
                self._inbox.append(copy.deepcopy(emitted))
                del self._inbox[:-60]
            if arena.RECORDER:
                arena.RECORDER.event(
                    "emote" if code and not clean_text else "chat",
                    player=speaker["player"],
                    name=speaker["name"],
                    color=speaker.get("color", "#ffffff"),
                    emoji=code,
                    text=clean_text,
                    to=target,
                    source=source,
                )
            if depth < 1 and running:
                self.dispatch_emote_responses(arena, speaker, emitted, depth)
        return {"ok": True, "item": emitted}

    def dispatch_emote_responses(self, arena, sender, item, depth=0):
        """Let other active AI seats autonomously decide whether to respond to an emote/chat."""
        if not arena.RUNNING or arena.STOP.is_set() or arena.PAUSE.is_set():
            return
        if not (arena.CFG.get("match") or {}).get("emoteResponsesEnabled", True):
            return

        roster = arena.active_contestants()
        peers = [
            c for c in roster
            if c["player"] != sender["player"]
            and not coplay.is_human(c)
            and (c.get("provider") or "").lower() != "mcp"
            and c["player"] not in arena.KICKED
            and c["player"] not in arena.FORFEIT
        ]
        if not peers:
            return

        # If directed at a specific AI, prioritize that AI; otherwise pick up to 2 peers to evaluate.
        target_player = item.get("to") or 0
        ordered = sorted(peers, key=lambda c: (0 if c["player"] == target_player else 1, random.random()))
        candidates = ordered[:2]

        with arena.LOCK:
            match_id = arena.STATE.get("matchId")
            rnd = arena.STATE.get("round")
            phase = arena.STATE.get("phase")
            scores = {c["player"]: c.get("score", 0) for c in arena.STATE.get("contestants", [])}
            recent_chat = copy.deepcopy(arena.STATE.get("chat", [])[-5:])

        for peer in candidates:
            if not self._can_speak(peer["player"], cooldown_sec=5.5):
                continue
            threading.Thread(
                target=self._evaluate_emote_response,
                args=(arena, copy.deepcopy(peer), copy.deepcopy(sender), copy.deepcopy(item), match_id, rnd, phase, scores, recent_chat, depth),
                daemon=True,
                name="emote-resp-p%d" % peer["player"],
            ).start()

    def _evaluate_emote_response(self, arena, peer, sender, item, match_id, rnd, phase, scores, recent_chat, depth):
        try:
            # Slight natural human-like reaction delay
            time.sleep(random.uniform(0.35, 1.1))
            with arena.LOCK:
                if not arena.RUNNING or arena.STOP.is_set() or arena.PAUSE.is_set() or arena.STATE.get("matchId") != match_id:
                    return

            if arena.is_real(peer):
                decision = self._llm_emote_decision(arena, peer, sender, item, match_id, rnd, phase, scores, recent_chat)
            elif coplay.is_jev(peer):
                prog = gundam_cockpit.COCKPIT.get_program(peer["player"])
                decision = jev_gateway.decide_emote_response(peer, sender, item, rnd, phase, scores, cfg=arena.CFG, program=prog)
                if decision is None:
                    decision = self.local_emote_decision(peer, sender, item, scores)
            else:
                decision = self.local_emote_decision(peer, sender, item, scores)

            if not decision.get("respond"):
                return
            self.send_emote(
                arena,
                peer["player"],
                emoji=decision.get("emoji", ""),
                text=decision.get("text", ""),
                to=sender["player"],
                source="emote_response",
                depth=depth + 1,
                reply_to_id=item.get("id", ""),
            )
        except Exception:
            return

    def _llm_emote_decision(self, arena, peer, sender, item, match_id, rnd, phase, scores, recent_chat):
        acquired = mind.GATE.acquire(timeout=2.5)
        if not acquired:
            return {"respond": False}
        try:
            emoji_code = item.get("emoji") or ""
            emoji_label = banter.REACTIONS.get(emoji_code, emoji_code)
            ctx = {
                "you": {"player": peer["player"], "name": peer["name"], "persona": peer.get("persona", "")},
                "incoming": {
                    "fromPlayer": sender["player"],
                    "fromName": sender["name"],
                    "fromHuman": coplay.is_human(sender),
                    "emoji": emoji_code,
                    "emojiMeaning": emoji_label,
                    "say": item.get("text") or "",
                    "addressedToYou": item.get("to") == peer["player"],
                },
                "battleState": {
                    "round": rnd,
                    "phase": phase,
                    "scores": scores,
                    "recentChat": recent_chat,
                },
                "instruction": "自主决定是否回应这个表情/发言。如果不想理会请返回 {\"respond\":false}；如果回应，返回 {\"respond\":true,\"emoji\":\"...\",\"say\":\"...\"}。",
            }
            resp = banter.decide_emote_response(peer, ctx, brain.converse)
            arena.record_chat_usage(resp, match_id)
            parsed = brain.parse_json_object(resp.get("text") or "")
            return banter.parse_emote_decision(parsed, arena.public_text)
        finally:
            mind.GATE.release()

    def local_emote_decision(self, peer, sender, item, scores):
        """Autonomous local AI choice: respond or stay silent based on mood, persona, and emote."""
        code = item.get("emoji") or "call"
        addressed = item.get("to") == peer["player"]
        style = coplay.style_for(peer)
        # Base response probability depends on whether directly addressed & persona
        prob = 0.78 if addressed else (0.58 if style == "aggressive" else 0.42 if style == "careful" else 0.50)
        if coplay.is_human(sender):
            prob = min(0.88, prob + 0.22)  # Respond lively to human player's emojis!
        if random.random() > prob:
            return {"respond": False, "emoji": "", "text": "", "to": 0}
        pool = _LOCAL_EMOTE_REACTIONS.get(code) or _LOCAL_EMOTE_REACTIONS["call"]
        emoji, text = random.choice(pool)
        # Sometimes reply with emoji only for authentic party feel
        if text and random.random() < 0.25:
            text = ""
        return {"respond": True, "emoji": emoji, "text": text, "to": sender["player"]}

    def on_battle_event(self, arena, kind, actor_player=0, detail=None, scores=None, roster=None):
        """Trigger autonomous live battle speech & emotes based on real-time match developments."""
        if not arena.RUNNING or arena.STOP.is_set() or arena.PAUSE.is_set():
            return
        if not (arena.CFG.get("match") or {}).get("liveSpeechEnabled", True):
            return

        now = time.monotonic()
        min_gap = 2.2 if kind in ("first_goal", "solo_goal", "all_dead", "all_win", "match_point") else 4.0
        with self._lock:
            if now - self._global_last_situation < min_gap:
                return
            self._global_last_situation = now

        roster = roster or arena.active_contestants()
        detail = dict(detail or {})
        scores = dict(scores or {})
        actor = next((c for c in roster if c["player"] == actor_player), None)

        # Pick 1 relevant AI speaker (either the actor AI itself, or a reacting peer AI)
        eligible = [
            c for c in roster
            if not coplay.is_human(c)
            and (c.get("provider") or "").lower() != "mcp"
            and c["player"] not in arena.KICKED
            and c["player"] not in arena.FORFEIT
        ]
        if not eligible:
            return

        # For self-events (e.g. AI wins/dies/leads), actor often speaks; for human events, a peer reacts!
        speaker = None
        if actor and not coplay.is_human(actor) and actor in eligible and kind in ("first_goal", "solo_goal", "fast_death", "race_mid_lead"):
            if random.random() < 0.65:
                speaker = actor
        if speaker is None:
            others = [c for c in eligible if c["player"] != actor_player]
            speaker = random.choice(others) if others else random.choice(eligible)

        if not self._can_speak(speaker["player"], cooldown_sec=6.0):
            return

        with arena.LOCK:
            match_id = arena.STATE.get("matchId")
            rnd = arena.STATE.get("round")
            phase = arena.STATE.get("phase")
            recent_chat = copy.deepcopy(arena.STATE.get("chat", [])[-4:])

        threading.Thread(
            target=self._run_situation_speech,
            args=(arena, copy.deepcopy(speaker), copy.deepcopy(actor), kind, detail, scores, roster, match_id, rnd, phase, recent_chat),
            daemon=True,
            name="live-speech-p%d" % speaker["player"],
        ).start()

    def _run_situation_speech(self, arena, speaker, actor, kind, detail, scores, roster, match_id, rnd, phase, recent_chat):
        try:
            with arena.LOCK:
                if not arena.RUNNING or arena.STOP.is_set() or arena.PAUSE.is_set() or arena.STATE.get("matchId") != match_id:
                    return

            if arena.is_real(speaker):
                result = self._llm_situation_speech(arena, speaker, actor, kind, detail, scores, roster, match_id, rnd, phase, recent_chat)
            elif coplay.is_jev(speaker):
                result = jev_gateway.decide_situation_speech(speaker, actor, kind, detail, rnd, phase, scores, cfg=arena.CFG)
                if result is None:
                    result = self.local_situation_speech(speaker, actor, kind, detail)
                elif result.get("speak") and not result.get("text"):
                    local_line = self.local_situation_speech(speaker, actor, kind, detail)
                    if local_line.get("text"):
                        result["text"] = local_line["text"]
            else:
                result = self.local_situation_speech(speaker, actor, kind, detail)

            if not result.get("speak"):
                return
            to_player = result.get("to") or (actor["player"] if actor and actor["player"] != speaker["player"] else 0)
            self.send_emote(
                arena,
                speaker["player"],
                emoji=result.get("emoji", ""),
                text=result.get("text", ""),
                to=to_player,
                source="live_situation",
                depth=0,
            )
        except Exception:
            return

    def _llm_situation_speech(self, arena, speaker, actor, kind, detail, scores, roster, match_id, rnd, phase, recent_chat):
        acquired = mind.GATE.acquire(timeout=2.0)
        if not acquired:
            return {"speak": False}
        try:
            standings = sorted(
                [{"player": c["player"], "name": c["name"], "human": coplay.is_human(c), "score": scores.get(c["player"], 0)} for c in roster],
                key=lambda row: (-row["score"], row["player"]),
            )
            ctx = {
                "you": {"player": speaker["player"], "name": speaker["name"], "persona": speaker.get("persona", "")},
                "eventKind": kind,
                "actor": {"player": actor["player"], "name": actor["name"], "human": coplay.is_human(actor)} if actor else None,
                "facts": detail,
                "round": rnd,
                "phase": phase,
                "standings": standings,
                "recentChat": recent_chat,
            }
            resp = banter.speak_on_situation(speaker, ctx, brain.converse)
            arena.record_chat_usage(resp, match_id)
            parsed = brain.parse_json_object(resp.get("text") or "")
            return banter.parse_situation_speech(parsed, arena.public_text)
        finally:
            mind.GATE.release()

    def local_situation_speech(self, speaker, actor, kind, detail):
        pool = _LOCAL_SITUATION_LINES.get(kind)
        if not pool:
            return {"speak": False, "emoji": "", "text": "", "to": 0}
        emoji, tpl = random.choice(pool)
        actor_name = actor["name"] if actor else "对手"
        if actor and actor["player"] == speaker["player"]:
            # Prefer self-perspective templates if available
            self_pool = [pair for pair in pool if "{actor}" not in pair[1]]
            if self_pool:
                emoji, tpl = random.choice(self_pool)
        text = tpl.format(
            actor=actor_name,
            piece=detail.get("piece") or "机关",
            cause=detail.get("cause") or "陷阱",
        )
        return {"speak": True, "emoji": emoji, "text": text, "to": actor["player"] if actor and actor["player"] != speaker["player"] else 0}


SOCIAL = LiveSocialEngine()
