#!/usr/bin/env python3
"""Automated let's-play / broadcast video editor for Ultimate Chicken Horse AI Arena.

Transforms raw match captures (source.mkv or playback.mp4 + source.wav) and
telemetry logs (events-timeline.jsonl, chat.jsonl, summary.json, recording-timeline.json)
into a complete broadcast-ready video (broadcast_edit.mp4) with:
  - Jump-cut removal of AI thinking waits (preserving gameplay & chat/emoji moments)
  - Styled ASS overlays: opening title card, round chapter banners, speaker-colored
    dialogue/emoji subtitles, top-right live goal/kill feed, and champion outro
  - Optional audio loudness normalization & ducked background music (--bgm)
  - Optional automatic highlight reel (highlights.mp4) scored by action/chat density
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import banter
import hw_codec
import recording
import voice_dubbing

_EDIT_LOCKS_GUARD = threading.Lock()
_EDIT_LOCKS = {}


def _lock_for(match_dir):
    key = str(Path(match_dir).resolve()).lower()
    with _EDIT_LOCKS_GUARD:
        lock = _EDIT_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _EDIT_LOCKS[key] = lock
        return lock

EMOTE_TEXT = {
    "lol": "😂大笑",
    "playingcool": "😎耍帅",
    "scared": "😱震惊",
    "dying": "💀寄了",
    "respect": "🫡敬礼",
    "call": "👋打招呼",
    "happy": "🎉开心",
    "noproblem": "👌没问题",
    "sad": "😭难过",
    "sorry": "🙏抱歉",
    "thanks": "❤️感谢",
    "thinking": "🤔思考",
    "laugh": "😂大笑",
    "smug": "😎耍帅",
    "shock": "😱震惊",
    "cry": "😭难过",
    "angry": "😤生气",
    "heart": "❤️感谢",
    "clap": "👏鼓掌",
    "party": "🎉开心",
}


def hex_to_ass_bgr(color_hex, default="&H00FFFFFF"):
    """Convert #RRGGBB to ASS color &H00BBGGRR."""
    raw = str(color_hex or "").strip().lstrip("#")
    if len(raw) != 6:
        return default
    try:
        r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
        return "&H00%02X%02X%02X" % (b, g, r)
    except ValueError:
        return default


def ass_time(seconds):
    s = max(0.0, float(seconds))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    sec = s % 60.0
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        sec += 1
        cs = 0
    return "%d:%02d:%02d.%02d" % (h, m, int(sec), cs)


def ass_escape(text):
    return str(text or "").replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def ffmpeg_filter_path(path):
    """Escape a Windows path for FFmpeg's libass filter argument."""
    s = str(Path(path).resolve()).replace("\\", "/")
    return s.replace(":", r"\:").replace("'", r"\'")


def remap_time(src_t, removed_ranges):
    """Map a source-video timestamp to the jump-cut edited timeline."""
    removed_before = 0.0
    for a, b in sorted(removed_ranges or ()):
        if b <= src_t:
            removed_before += max(0.0, b - a)
        elif a < src_t:
            removed_before += max(0.0, src_t - a)
            break
        else:
            break
    return max(0.0, src_t - removed_before)


def _read_jsonl(path):
    rows = []
    if not Path(path).is_file():
        return rows
    for line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _read_json(path, fallback=None):
    p = Path(path)
    if not p.is_file():
        return fallback if fallback is not None else {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback if fallback is not None else {}


def _parse_fps(rate_str, fallback=30.0):
    s = str(rate_str or "").strip()
    if "/" in s:
        a, b = s.split("/", 1)
        try:
            fa, fb = float(a), float(b)
            if fb > 0 and fa > 0:
                return round(fa / fb, 3)
        except ValueError:
            pass
    try:
        v = float(s)
        if v > 0:
            return round(v, 3)
    except ValueError:
        pass
    return float(fallback)


def probe_media(path):
    probe = recording.ffprobe_path()
    if not probe:
        raise RuntimeError("未找到 ffprobe，无法检测视频信息")
    out = subprocess.check_output(
        [probe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate", "-of", "json", str(path)],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=20,
    )
    info = json.loads(out)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = _parse_fps(v.get("avg_frame_rate") or v.get("r_frame_rate"), fallback=30.0)
    return {
        "duration": float((info.get("format") or {}).get("duration") or 0.0),
        "width": int(v.get("width") or 1920),
        "height": int(v.get("height") or 1080),
        "fps": fps,
        "codec": v.get("codec_name") or "",
        "hasAudio": a is not None,
    }


def collect_editorial_events(match_dir, removed_ranges, video_offset, total_duration):
    """Build normalized, edited-timeline events from events-timeline.jsonl, chat.jsonl, and summary.json."""
    match_dir = Path(match_dir)
    timeline = _read_json(match_dir / "recording-timeline.json", {})
    capture = timeline.get("capture") or {}
    first_epoch = float(capture.get("firstFrameEpoch") or 0.0)

    raw_events = _read_jsonl(match_dir / "events-timeline.jsonl")
    events = []
    seen_chat_keys = set()

    for ev in raw_events:
        src_t = float(ev.get("t") or 0.0) - video_offset
        if src_t < 0:
            src_t = 0.0
        ed_t = min(total_duration, remap_time(src_t, removed_ranges))
        item = dict(ev, t=round(ed_t, 3))
        events.append(item)
        if ev.get("kind") in ("chat", "emote"):
            seen_chat_keys.add((ev.get("player"), ev.get("text", ""), ev.get("emoji", "")))

    # Also merge chat.jsonl entries (covers legacy matches and any chats logged before Recorder.event)
    chats = _read_jsonl(match_dir / "chat.jsonl")
    for idx, ch in enumerate(chats):
        key = (ch.get("player"), ch.get("text", ""), ch.get("emoji", ""))
        if key in seen_chat_keys:
            continue
        at = float(ch.get("at") or 0.0)
        if first_epoch > 0 and at >= first_epoch - 5:
            src_t = max(0.0, at - first_epoch)
            ed_t = min(max(0.0, total_duration - 2.0), remap_time(src_t, removed_ranges))
        else:
            # Spread cleanly if epoch missing
            ed_t = min(max(0.0, total_duration - 2.5), 3.0 + idx * max(2.2, (total_duration - 6.0) / max(1, len(chats))))
        events.append({
            "t": round(ed_t, 3),
            "kind": "emote" if ch.get("emoji") and not ch.get("text") else "chat",
            "player": ch.get("player"),
            "name": ch.get("name") or ("P%s" % ch.get("player", "")),
            "color": ch.get("color") or "#ffffff",
            "emoji": ch.get("emoji") or "",
            "text": ch.get("text") or "",
            "to": ch.get("to") or 0,
            "round": ch.get("round") or 0,
        })

    events.sort(key=lambda e: e["t"])
    return events


def build_ass_subtitles(match_dir, events, duration, width=1920, height=1080, title=""):
    """Generate a polished ASS subtitle script for a broadcast let's-play video."""
    match_dir = Path(match_dir)
    summary = _read_json(match_dir / "summary.json", {})
    replay_meta = _read_json(match_dir / "replay.json", {})
    cfg = replay_meta.get("config") or {}
    contestants = cfg.get("contestants") or []
    match_cfg = cfg.get("match") or {}

    name_by_player = {}
    color_by_player = {}
    for c in contestants:
        p = c.get("player")
        if p:
            name_by_player[p] = c.get("name") or ("P%s" % p)
            color_by_player[p] = c.get("color") or "#ffffff"

    if not title:
        has_human = any((c.get("provider") or "") == "human" for c in contestants)
        mode = match_cfg.get("playMode") or "turn_based"
        title = "超级鸡马 · 人机同场共玩实况" if has_human else ("超级鸡马 · 多 AI 同场混战实况" if mode == "simultaneous" else "超级鸡马 · AI 斗蛐蛐实况")

    roster_line = "  VS  ".join(c.get("name", "") for c in contestants if c.get("provider") != "off") if contestants else ""

    sub_font = "PingFang SC" if sys.platform == "darwin" else ("Microsoft YaHei" if os.name == "nt" else "Noto Sans CJK SC")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: TitleMain,{sub_font},62,&H00F2F0E6,&H000000FF,&H00181C22,&H80000000,1,0,0,0,100,100,2,0,1,4,2,5,60,60,60,1
Style: TitleSub,{sub_font},34,&H0070CDFF,&H000000FF,&H00181C22,&H80000000,1,0,0,0,100,100,1,0,1,3,2,5,60,60,60,1
Style: RoundTag,{sub_font},36,&H0079F8D3,&H000000FF,&H00121820,&H90000000,1,0,0,0,100,100,1,0,1,3,1,7,44,44,36,1
Style: KillFeed,{sub_font},30,&H00FFFFFF,&H000000FF,&H00121820,&H90000000,1,0,0,0,100,100,0,0,1,3,1,9,44,44,38,1
Style: ChatSub,{sub_font},36,&H00FFFFFF,&H000000FF,&H0010141A,&H96000000,1,0,0,0,100,100,0,0,1,3.5,2,2,80,80,146,1
Style: CockpitSub,{sub_font},30,&H0079F8D3,&H000000FF,&H0010141A,&H96000000,1,0,0,0,100,100,0,0,1,3,2,8,60,60,34,1
Style: OutroTitle,{sub_font},54,&H0070CDFF,&H000000FF,&H0010141A,&H90000000,1,0,0,0,100,100,2,0,1,4,2,5,60,60,60,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]

    # 1. Opening Title Card
    if duration >= 2.5:
        intro_end = min(3.2, duration * 0.4)
        lines.append("Dialogue: 3,%s,%s,TitleMain,,0,0,0,,{\\fad(300,450)\\pos(%d,%d)}%s" % (
            ass_time(0.0), ass_time(intro_end), width // 2, int(height * 0.43), ass_escape(title)))
        if roster_line:
            lines.append("Dialogue: 3,%s,%s,TitleSub,,0,0,0,,{\\fad(350,450)\\pos(%d,%d)}%s" % (
                ass_time(0.15), ass_time(intro_end), width // 2, int(height * 0.53), ass_escape(roster_line)))

    # 2. Timeline events: Round banners, Kill/Goal Feed, Chat & Emote subtitles
    last_chat_end = [0.0, 0.0]  # Two stacked subtitle lanes at bottom so rapid exchanges never overlap!
    last_feed_end = [0.0, 0.0]

    for ev in events:
        t = float(ev.get("t") or 0.0)
        if t >= duration:
            continue
        kind = ev.get("kind") or ""
        if kind == "round_start":
            rnd = ev.get("round") or 1
            mode_tag = ev.get("label") or ("第 %s 轮" % rnd)
            end = min(duration, t + 3.2)
            lines.append("Dialogue: 2,%s,%s,RoundTag,,0,0,0,,{\\fad(200,350)}▸ %s" % (
                ass_time(t), ass_time(end), ass_escape(mode_tag)))
        elif kind == "cockpit":
            pilot = ev.get("pilotCli") or ev.get("name") or "CLI"
            ver = ev.get("version") or 1
            stance_lbl = ev.get("stanceLabel") or ev.get("stance") or "策略更新"
            tgt = ev.get("targetPlayer") or 0
            tgt_txt = ("→" + name_by_player.get(tgt, "P%d" % tgt)) if tgt else ""
            note = (ev.get("mindGameLog") or "").strip()
            bgr = hex_to_ass_bgr(ev.get("color") or color_by_player.get(ev.get("player")))
            end = min(duration, t + 3.6)
            banner = "{\\fad(160,260)\\c%s}🤖 %s v%s [%s%s]{\\c&H00FFFFFF&}：%s" % (
                bgr, ass_escape(pilot), ver, ass_escape(stance_lbl), ass_escape(tgt_txt), ass_escape(note))
            lines.append("Dialogue: 4,%s,%s,CockpitSub,,0,0,34,,%s" % (ass_time(t), ass_time(end), banner))
        elif kind in ("goal", "death", "place"):
            name = ev.get("name") or name_by_player.get(ev.get("player"), "选手")
            bgr = hex_to_ass_bgr(ev.get("color") or color_by_player.get(ev.get("player")))
            if kind == "goal":
                rank = ev.get("rank") or 1
                badge = "🏁 %s 第%s个到旗！" % (name, rank)
                if ev.get("time"):
                    badge += " (%.2fs)" % float(ev["time"])
            elif kind == "death":
                cause = ev.get("cause") or "阵亡"
                badge = "💀 %s 翻车 · %s" % (name, cause)
            else:
                badge = "🔧 %s 放下 %s" % (name, ev.get("piece") or "机关")
            lane = 0 if t >= last_feed_end[0] else 1
            end = min(duration, t + 2.6)
            last_feed_end[lane] = end
            margin_v = 38 + lane * 44
            lines.append("Dialogue: 2,%s,%s,KillFeed,,0,0,%d,,{\\fad(160,260)\\c%s}%s" % (
                ass_time(t), ass_time(end), margin_v, bgr, ass_escape(badge)))
        elif kind in ("chat", "emote"):
            name = ev.get("name") or name_by_player.get(ev.get("player"), "AI")
            bgr = hex_to_ass_bgr(ev.get("color") or color_by_player.get(ev.get("player")))
            emoji_code = ev.get("emoji") or ""
            emoji_tag = EMOTE_TEXT.get(emoji_code, banter.REACTIONS.get(emoji_code, ""))
            text = (ev.get("text") or "").strip()
            to_p = ev.get("to") or 0
            to_suffix = (" → " + name_by_player[to_p]) if to_p in name_by_player else ""
            if emoji_tag and text:
                body = "[%s] %s" % (emoji_tag, text)
            elif emoji_tag:
                body = "[发送表情：%s]" % emoji_tag
            else:
                body = text
            if not body:
                continue
            show_sec = 2.6 if not text else min(4.2, max(2.8, 1.8 + len(text) * 0.1))
            lane = 0 if t >= last_chat_end[0] else 1
            start_t = max(t, last_chat_end[lane] if t < last_chat_end[lane] else t)
            if start_t >= duration - 0.3:
                continue
            end_t = min(duration, start_t + show_sec)
            last_chat_end[lane] = end_t
            margin_v = 146 + lane * 54
            formatted = "{\\fad(140,220)\\c%s}%s%s{\\c&H00FFFFFF&}：%s" % (
                bgr, ass_escape(name), ass_escape(to_suffix), ass_escape(body))
            lines.append("Dialogue: 4,%s,%s,ChatSub,,0,0,%d,,%s" % (
                ass_time(start_t), ass_time(end_t), margin_v, formatted))

    # 3. Outro Champion Card
    scores = summary.get("scores") or {}
    if scores and duration >= 6.0:
        ranked = sorted(scores.items(), key=lambda kv: (-int(kv[1]), int(kv[0])))
        top_p, top_score = int(ranked[0][0]), int(ranked[0][1])
        champ = name_by_player.get(top_p, "P%d" % top_p)
        board = "  ·  ".join("%s %s分" % (name_by_player.get(int(p), "P%s" % p), sc) for p, sc in ranked)
        outro_start = max(0.0, duration - 3.6)
        lines.append("Dialogue: 5,%s,%s,OutroTitle,,0,0,0,,{\\fad(300,400)\\pos(%d,%d)}🏆 本场冠军：%s (%d分)" % (
            ass_time(outro_start), ass_time(duration), width // 2, int(height * 0.44), ass_escape(champ), top_score))
        lines.append("Dialogue: 5,%s,%s,TitleSub,,0,0,0,,{\\fad(350,400)\\pos(%d,%d)}%s" % (
            ass_time(outro_start + 0.15), ass_time(duration), width // 2, int(height * 0.54), ass_escape(board)))

    return "\n".join(lines) + "\n"


def select_highlight_windows(events, duration, target_seconds=45.0):
    """Pick the most exciting non-overlapping windows for an automated highlight reel."""
    if duration <= 12.0 or not events:
        return [[0.0, round(duration, 2)]]
    weights = {"goal": 6.0, "cockpit": 4.5, "death": 4.0, "chat": 3.5, "emote": 3.0, "place": 1.8, "round_start": 1.2}
    buckets = int(duration) + 1
    scores = [0.0] * buckets
    for ev in events:
        sec = int(max(0, min(buckets - 1, float(ev.get("t") or 0.0))))
        w = weights.get(ev.get("kind"), 1.0)
        scores[sec] += w
        if sec > 0:
            scores[sec - 1] += w * 0.4
        if sec + 1 < buckets:
            scores[sec + 1] += w * 0.4

    ranked_secs = sorted(range(buckets), key=lambda i: scores[i], reverse=True)
    windows = []
    total = 0.0
    for sec in ranked_secs:
        if scores[sec] <= 0.5:
            break
        start = max(0.0, sec - 2.0)
        end = min(duration, sec + 3.5)
        if any(not (end <= a or start >= b) for a, b in windows):
            continue
        windows.append([round(start, 2), round(end, 2)])
        total += end - start
        if total >= target_seconds:
            break
    if not windows:
        return [[0.0, round(min(duration, target_seconds), 2)]]
    windows.sort()
    return recording.merge_ranges(windows)


def edit_match_video(match_dir, make_highlights=False, bgm_path=None, title="", output_name="broadcast_edit.mp4", dub_voices=False, cfg=None):
    """Produce a polished broadcast let's-play video (and optional highlight reel) via FFmpeg.

    Serialized per match directory with unique temp files so concurrent auto-edit
    and manual MCP/Dashboard edit_video calls never collide with WinError 32.
    """
    ffmpeg = recording.ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("未找到 FFmpeg，无法剪辑实况视频")

    match_dir = Path(match_dir).resolve()
    with _lock_for(match_dir):
        return _edit_match_video_locked(ffmpeg, match_dir, make_highlights, bgm_path, title, output_name, dub_voices=dub_voices, cfg=cfg)


def _can_reuse_broadcast(match_dir, input_video, final_out, title, bgm_path, want_dub=False):
    if title or bgm_path or not final_out.is_file() or final_out.stat().st_size < 1024:
        return False
    report = _read_json(match_dir / "broadcast-edit-report.json", {})
    if not report.get("ok"):
        return False
    if want_dub and not report.get("dubbed"):
        return False
    out_mtime = final_out.stat().st_mtime
    for dep in (input_video, match_dir / "events-timeline.jsonl", match_dir / "chat.jsonl", match_dir / "summary.json"):
        if dep.is_file() and dep.stat().st_mtime > out_mtime + 0.5:
            return False
    return True


def _resolve_audio_offset(match_dir, timeline):
    if "audioOffset" in (timeline or {}):
        try:
            return float(timeline["audioOffset"])
        except (TypeError, ValueError):
            pass
    audio_ready = _read_json(match_dir / "audio-ready.json", {})
    capture = (timeline or {}).get("capture") or {}
    if audio_ready.get("startedWall") and capture.get("firstFrameEpoch"):
        try:
            return float(audio_ready["startedWall"]) - float(capture["firstFrameEpoch"])
        except (TypeError, ValueError):
            pass
    return 0.0


def _edit_match_video_locked(ffmpeg, match_dir, make_highlights=False, bgm_path=None, title="", output_name="broadcast_edit.mp4", dub_voices=False, cfg=None):
    timeline = _read_json(match_dir / "recording-timeline.json", {})
    source_mkv = match_dir / "source.mkv"
    playback_mp4 = match_dir / "playback.mp4"

    # Prefer raw source.mkv when available (so we do single-pass jump-cut + ASS burn-in);
    # otherwise edit playback.mp4 directly (already jump-cut!).
    use_raw = source_mkv.is_file()
    if use_raw:
        input_video = source_mkv
        removed = timeline.get("removed") or []
        video_offset = float(timeline.get("videoStartOffset") or 0.0)
        src_info = probe_media(input_video)
        raw_duration = src_info["duration"]
        removed_total = sum(max(0.0, min(raw_duration, b) - max(0.0, a)) for a, b in removed)
        edited_duration = max(0.5, raw_duration - removed_total)
    elif playback_mp4.is_file():
        input_video = playback_mp4
        removed = timeline.get("removed") or []
        video_offset = float(timeline.get("videoStartOffset") or 0.0)
        src_info = probe_media(input_video)
        edited_duration = max(0.5, src_info["duration"])
    else:
        raise FileNotFoundError("目录中未找到 source.mkv 或 playback.mp4：%s" % match_dir)

    final_out = match_dir / output_name
    ass_path = match_dir / "broadcast.ass"
    events = collect_editorial_events(match_dir, removed, video_offset, edited_duration)

    # Decide whether to run offline character dubbing via MiMo-V2.5-TTS
    has_live_dub = bool(timeline.get("liveDubbed")) and bool(timeline.get("audio"))
    tts_available = bool(voice_dubbing.load_api_key(cfg))
    if dub_voices is True:
        want_dub = tts_available
    elif dub_voices is False:
        want_dub = False
    else:
        # "auto": dub whenever MiMo key is ready and live dubbing wasn't already recorded into source.wav
        want_dub = tts_available and not has_live_dub

    if _can_reuse_broadcast(match_dir, input_video, final_out, title, bgm_path, want_dub=want_dub):
        result = _read_json(match_dir / "broadcast-edit-report.json", {})
        result["ok"] = True
        result["output"] = str(final_out)
        result["reused"] = True
        out_info = probe_media(final_out)
        if make_highlights:
            windows = select_highlight_windows(events, out_info["duration"])
            hl_out = _render_highlights(ffmpeg, final_out, match_dir, windows, out_info["hasAudio"], fps=out_info.get("fps") or 30)
            result["highlights"] = str(hl_out)
            result["highlightWindows"] = windows
            (match_dir / "broadcast-edit-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    ass_content = build_ass_subtitles(match_dir, events, edited_duration, src_info["width"], src_info["height"], title=title)
    ass_path.write_text(ass_content, encoding="utf-8")

    # Optional offline character voice dubbing (MiMo-V2.5-TTS voiceclone: dfy/doubao/minimax/hjm)
    dub_info = {"ok": False, "track": None, "clips": 0, "failed": 0, "voiceMap": {}}
    dub_wav = None
    if want_dub:
        replay_meta = _read_json(match_dir / "replay.json", {})
        contestants = ((replay_meta.get("config") or {}).get("contestants") or [])
        try:
            dub_info = voice_dubbing.build_match_dubbing_track(
                match_dir, events, edited_duration, contestants=contestants, cfg=cfg
            )
            if dub_info.get("track") and Path(dub_info["track"]).is_file():
                dub_wav = Path(dub_info["track"])
        except Exception as ex:
            dub_info = {"ok": False, "track": None, "clips": 0, "failed": 0, "error": str(ex), "voiceMap": {}}

    # Build FFmpeg command (GPU decode + GPU encode first, CPU fallback)
    extra_audio = None
    audio_idx = None
    next_input_idx = 1
    if use_raw and (match_dir / "source.wav").is_file() and (match_dir / "audio-ready.json").is_file():
        extra_audio = match_dir / "source.wav"
        audio_idx = next_input_idx
        next_input_idx += 1
    elif src_info["hasAudio"]:
        audio_idx = 0

    bgm_idx = None
    if bgm_path and Path(bgm_path).is_file():
        bgm_idx = next_input_idx
        next_input_idx += 1

    dub_idx = None
    if dub_wav is not None:
        dub_idx = next_input_idx
        next_input_idx += 1

    src_fps = int(round(float((timeline.get("capture") or {}).get("fps") or timeline.get("fps") or src_info.get("fps") or 30)))
    src_fps = max(1, src_fps)
    samples_per_frame = max(1, int(round(48000 / float(src_fps))))

    v_filters = []
    if use_raw and removed:
        expr = "+".join("between(t,%.3f,%.3f)" % (a, b) for a, b in removed)
        v_filters.append("select='not(%s)',setpts=N/(%d*TB)" % (expr, src_fps))
    v_filters.append("ass='%s'" % ffmpeg_filter_path(ass_path))
    fade_out = max(0.0, edited_duration - 0.6)
    v_filters.append("fade=t=in:st=0:d=0.4,fade=t=out:st=%.3f:d=0.6" % fade_out)

    filter_parts = ["[0:v]" + ",".join(v_filters) + "[vout]"]
    map_args = ["-map", "[vout]"]

    base_audio_label = None
    if audio_idx is not None:
        a_chain = []
        if use_raw and extra_audio is not None:
            offset = _resolve_audio_offset(match_dir, timeline)
            if offset > 0.005:
                a_chain.append("adelay=%d:all=1" % round(offset * 1000))
            elif offset < -0.005:
                a_chain.append("atrim=start=%.6f,asetpts=PTS-STARTPTS" % (-offset))
            if removed:
                expr = "+".join("between(t,%.3f,%.3f)" % (a, b) for a, b in removed)
                a_chain.append("asetnsamples=n=%d:p=0,aselect='not(%s)',asetpts=N/SR/TB" % (samples_per_frame, expr))
        a_chain.append("afade=t=in:st=0:d=0.3,afade=t=out:st=%.3f:d=0.5" % fade_out)
        if bgm_idx is not None:
            filter_parts.append("[%d:a]%s[game_a]" % (audio_idx, ",".join(a_chain)))
            filter_parts.append("[%d:a]volume=0.18,afade=t=in:st=0:d=0.5,afade=t=out:st=%.3f:d=0.6[bgm_a]" % (bgm_idx, fade_out))
            filter_parts.append("[game_a][bgm_a]amix=inputs=2:duration=first:dropout_transition=2[base_a]")
        else:
            filter_parts.append("[%d:a]%s[base_a]" % (audio_idx, ",".join(a_chain)))
        base_audio_label = "base_a"
    elif bgm_idx is not None:
        filter_parts.append("[%d:a]volume=0.25,atrim=0:%.3f,afade=t=in:st=0:d=0.5,afade=t=out:st=%.3f:d=0.6[base_a]" % (bgm_idx, edited_duration, fade_out))
        base_audio_label = "base_a"

    if base_audio_label and dub_idx is not None:
        # Broadcast-grade sidechain ducking: smoothly duck game audio whenever a character speaks
        filter_parts.append("[%d:a]aformat=sample_rates=48000:channel_layouts=stereo,volume=1.18,asplit=2[dub_sc][dub_mix]" % dub_idx)
        filter_parts.append("[%s]aformat=sample_rates=48000:channel_layouts=stereo[base_fmt]" % base_audio_label)
        filter_parts.append("[base_fmt][dub_sc]sidechaincompress=threshold=0.015:ratio=6:attack=35:release=320:makeup=1[base_duck]")
        filter_parts.append("[base_duck][dub_mix]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
        map_args.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"])
    elif dub_idx is not None:
        filter_parts.append("[%d:a]volume=1.15,alimiter=limit=0.95,afade=t=out:st=%.3f:d=0.4[aout]" % (dub_idx, fade_out))
        map_args.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"])
    elif base_audio_label:
        filter_parts.append("[%s]anull[aout]" % base_audio_label)
        map_args.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"])
    else:
        map_args.append("-an")

    filter_graph = ";\n".join(filter_parts)
    filter_script = match_dir / "broadcast-filtergraph.txt"
    filter_script.write_text(filter_graph, encoding="utf-8")

    uniq = "%d_%d" % (threading.get_ident(), time.time_ns())
    part_out = match_dir / ("%s.part_%s.mp4" % (output_name, uniq))
    fg_args = ["-filter_complex", filter_graph] if len(filter_graph) < 20000 else ["-/filter_complex", str(filter_script)]

    def build_broadcast_cmd(profile):
        c = [ffmpeg, "-hide_banner", "-y", *profile["decodeArgs"], "-i", str(input_video)]
        if extra_audio is not None:
            c.extend(["-i", str(extra_audio)])
        if bgm_idx is not None:
            c.extend(["-stream_loop", "-1", "-i", str(Path(bgm_path).resolve())])
        if dub_idx is not None:
            c.extend(["-i", str(dub_wav)])
        c.extend([*fg_args, *map_args, "-r", str(src_fps), *profile["encodeArgs"], "-movflags", "+faststart", str(part_out)])
        return c

    try:
        used_codec = hw_codec.run_ffmpeg_gpu_first(ffmpeg, build_broadcast_cmd, match_dir / "broadcast-edit.log")
        part_out.replace(final_out)
    finally:
        if part_out.exists():
            try:
                part_out.unlink()
            except OSError:
                pass
    out_info = probe_media(final_out)

    result = {
        "ok": True,
        "output": str(final_out),
        "ass": str(ass_path),
        "duration": round(out_info["duration"], 2),
        "width": out_info["width"],
        "height": out_info["height"],
        "fps": out_info["fps"],
        "hasAudio": out_info["hasAudio"],
        "dubbed": bool(dub_wav is not None or has_live_dub),
        "dubClips": int(dub_info.get("clips") or 0),
        "dubMode": "offline_mix" if dub_wav is not None else ("live_loopback" if has_live_dub else "none"),
        "voiceMap": dub_info.get("voiceMap") or {},
        "gpu": used_codec["gpu"],
        "decoder": used_codec["decoder"],
        "encoder": used_codec["encoder"],
        "eventsCount": len(events),
        "highlights": None,
    }

    if make_highlights:
        windows = select_highlight_windows(events, out_info["duration"])
        hl_out = _render_highlights(ffmpeg, final_out, match_dir, windows, out_info["hasAudio"], fps=src_fps)
        result["highlights"] = str(hl_out)
        result["highlightWindows"] = windows

    (match_dir / "broadcast-edit-report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _render_highlights(ffmpeg, source_mp4, match_dir, windows, has_audio, fps=60):
    parts = []
    concat_in = []
    for i, (a, b) in enumerate(windows):
        parts.append("[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS[v%d]" % (a, b, i))
        concat_in.append("[v%d]" % i)
        if has_audio:
            parts.append("[0:a]atrim=start=%.3f:end=%.3f,asetpts=PTS-STARTPTS[a%d]" % (a, b, i))
            concat_in.append("[a%d]" % i)
    parts.append("%sconcat=n=%d:v=1:a=%d[vout]%s" % ("".join(concat_in), len(windows), 1 if has_audio else 0, "[aout]" if has_audio else ""))
    filter_graph = ";\n".join(parts)
    fg = match_dir / "highlights-filtergraph.txt"
    fg.write_text(filter_graph, encoding="utf-8")

    uniq = "%d_%d" % (threading.get_ident(), time.time_ns())
    part_hl = match_dir / ("highlights.part_%s.mp4" % uniq)
    final_hl = match_dir / "highlights.mp4"
    fg_args = ["-filter_complex", filter_graph] if len(filter_graph) < 20000 else ["-/filter_complex", str(fg)]

    def build_hl_cmd(profile):
        return [
            ffmpeg, "-hide_banner", "-y", *profile["decodeArgs"], "-i", str(source_mp4),
            *fg_args,
            "-map", "[vout]",
            "-r", str(max(1, int(round(float(fps or 30))))),
            *(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"] if has_audio else ["-an"]),
            *profile["encodeArgs"], "-movflags", "+faststart",
            str(part_hl),
        ]

    try:
        hw_codec.run_ffmpeg_gpu_first(ffmpeg, build_hl_cmd, match_dir / "highlights-edit.log")
        part_hl.replace(final_hl)
    finally:
        if part_hl.exists():
            try:
                part_hl.unlink()
            except OSError:
                pass
    return final_hl


def main():
    parser = argparse.ArgumentParser(description="超级鸡马 AI 赛场实况视频自动剪辑器")
    parser.add_argument("match_dir", help="logs/match_xxx 目录路径")
    parser.add_argument("--highlights", action="store_true", help="同时生成高能集锦 highlights.mp4")
    parser.add_argument("--bgm", default="", help="可选背景音乐文件路径")
    parser.add_argument("--title", default="", help="自定义片头标题")
    parser.add_argument("--no-dub", action="store_true", help="跳过 MiMo TTS 角色配音")
    args = parser.parse_args()
    report = edit_match_video(
        args.match_dir,
        make_highlights=args.highlights,
        bgm_path=args.bgm or None,
        title=args.title,
        dub_voices=False if args.no_dub else "auto",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
