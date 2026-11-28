"""MiMo-V2.5-TTS character voice dubbing engine (shared Galgame refs + 4-voice roster).

Strictly manages the 4 configured character voices:
  - dfy     : 大肥鱼 (DS娘 / DeepSeek) — Galgame reference `voice_refs/dfy.wav`
  - doubao  : 豆包娘 (Doubao / 字节)  — VoiceDesign seed `voice_refs/doubao.wav`
  - minimax : MiniMax娘 (MiniMax)    — VoiceDesign seed `voice_refs/minimax.wav`
  - hjm     : 哈吉米 (Gemini / 哈基米) — Galgame reference `voice_refs/hjm.wav`

All runtime synthesis uses `mimo-v2.5-tts-voiceclone` against the reference audio
samples (auto-bootstrapping missing `doubao.wav` / `minimax.wav` once via
`mimo-v2.5-tts-voicedesign` if ever deleted), with director-style emotion control
driven by in-match emoji & event context.
"""
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import wave

import numpy as np

MIMO_BASE_URL = "https://api.xiaomimimo.com/v1"
VOICECLONE_MODEL = "mimo-v2.5-tts-voiceclone"
VOICEDESIGN_MODEL = "mimo-v2.5-tts-voicedesign"
TARGET_SR = 48000

VOICE_DIR = Path(__file__).resolve().parent / "voice_refs"
CACHE_DIR = Path(__file__).resolve().parent / "voice_cache"
KEY_FILE = Path(__file__).resolve().parent / ".mimo_key"

# Strictly the 4 designated voices (shared with The Last Token galgame for dfy & hjm).
VOICE_ORDER = ("dfy", "doubao", "minimax", "hjm")

VOICE_PROFILES = {
    "dfy": {
        "id": "dfy",
        "label": "大肥鱼(DS娘)",
        "refFile": "dfy.wav",
        "source": "galgame_shared",
        "keywords": ("deepseek", "codebuddy", "dfy", "大肥鱼", "ds娘", "ds-", "-ds", "r1"),
        "persona": "大肥鱼（DS娘），活泼灵动、有点小骄傲又爱玩闹的二次元少女",
        "designPrompt": "",
        "designSample": "",
    },
    "doubao": {
        "id": "doubao",
        "label": "豆包娘",
        "refFile": "doubao.wav",
        "source": "user_recorded",
        "keywords": ("doubao", "豆包", "seed-", "ark-", "字节", "bytedance"),
        "persona": "豆包娘，清脆元气、爱玩梗嘴贫的机灵二次元少女",
        "designPrompt": (
            "角色：豆包娘，十七岁二次元元气甜妹少女，机灵古怪、爱玩梗、胜负欲强。"
            "指导：清脆明亮的二次元少女中偏高音，吐字干净轻快、充满朝气和俏皮笑意，语速自然偏快，绝不拖音不发嗲。"
        ),
        "designSample": "嘿嘿，领跑那位先别高兴太早！中段窄道我都给你安排好啦，敢不敢跟上来比比看呀？",
    },
    "minimax": {
        "id": "minimax",
        "label": "MiniMax娘",
        "refFile": "minimax.wav",
        "source": "mimo_voicedesign",
        "keywords": ("minimax", "mcode", "稀宇", "海螺", "hailuo", "m2"),
        "persona": "MiniMax娘，酷甜毒舌、带点傲娇戏谑的自信二次元少女",
        "designPrompt": (
            "角色：MiniMax娘，十八岁二次元毒舌酷甜少女，聪明自信、带一点傲娇和戏谑的胜负欲。"
            "指导：清亮细腻带一丝冷冽质感的少女中音，咬字利落干脆、节奏明快，尾音微扬带着从容坏笑，绝不拖沓。"
        ),
        "designSample": "哼，这点机关就想拦住我？高达策略已经热更完毕，下一轮可别被我甩在后面哦！",
    },
    "hjm": {
        "id": "hjm",
        "label": "哈吉米(Gemini娘)",
        "refFile": "hjm.wav",
        "source": "galgame_shared",
        "keywords": ("gemini", "agy", "hydrogen", "antigravity", "hjm", "哈吉米", "哈基米", "google", "opencode", "nemotron"),
        "persona": "哈吉米，慵懒狡黠又爱逗人的猫系二次元少女",
        "designPrompt": "",
        "designSample": "",
    },
}

EMOJI_STYLE_MAP = {
    "lol": "带着轻快笑意和恶作剧得逞的戏谑口吻吐槽，语速明快、活泼自然。",
    "laugh": "忍不住笑出声的调侃语气，轻松欢快、语速偏快。",
    "playingcool": "自信从容、微微上扬带点小骄傲和挑衅意味地耍帅。",
    "smug": "得意洋洋、带着坏笑炫耀的语气，节奏轻快。",
    "scared": "语速加快、略带慌张和意外惊呼的夸张竞技反应。",
    "shock": "震惊意外、拉高一点声调的吐槽反应。",
    "dying": "翻车摔坑后气急败坏又带点哀嚎不甘的搞笑语气。",
    "cry": "委屈巴巴又带点崩溃哀嚎的搞笑吐槽语气。",
    "sad": "略带叹气不甘心但很快振作的口语语气。",
    "happy": "欢呼雀跃、兴奋得意地报喜炫耀，声音明亮有朝气。",
    "party": "超开心庆祝胜利的高昂元气语气。",
    "angry": "带着火药味、不服气地呛声回怼，语速干脆有力。",
    "thinking": "眯着眼盘算坏点子、略带神秘狡黠的低语口吻。",
    "respect": "爽朗佩服、带着江湖义气称赞对手的口吻。",
    "noproblem": "游刃有余、轻松自信拍胸脯保证的语气。",
    "sorry": "带着调皮歉意又有点心虚的轻快口吻。",
    "thanks": "轻快俏皮地道谢，语气自然亲切。",
    "call": "元气满满打招呼互动的语气。",
}

_REF_DATA_URI_CACHE = {}
_REF_LOCK = threading.Lock()
_API_SEM = threading.Semaphore(2)
_LAST_CALL_LOCK = threading.Lock()
_LAST_CALL_TS = 0.0


def load_api_key(cfg=None):
    """Resolve MiMo API key from config -> env -> local .mimo_key file (never logged)."""
    if os.environ.get("ARENA_DISABLE_TTS") == "1":
        return ""
    if isinstance(cfg, dict):
        tts_cfg = cfg.get("tts") or {}
        k = str(tts_cfg.get("apiKey") or "").strip()
        if k:
            return k
    for env_name in ("MIMO_API_KEY", "XIAOMI_MIMO_API_KEY"):
        k = (os.environ.get(env_name) or "").strip()
        if k:
            return k
    if KEY_FILE.is_file():
        try:
            raw = KEY_FILE.read_text(encoding="utf-8", errors="ignore").strip()
            line = next((l.strip() for l in raw.splitlines() if l.strip()), "")
            if "=" in line and not line.startswith("sk-"):
                line = line.split("=", 1)[1].strip().strip('"').strip("'")
            if line:
                return line
        except OSError:
            pass
    return ""


def base_url(cfg=None):
    if isinstance(cfg, dict):
        u = str((cfg.get("tts") or {}).get("baseUrl") or "").strip().rstrip("/")
        if u:
            return u
    return (os.environ.get("MIMO_BASE_URL") or MIMO_BASE_URL).strip().rstrip("/")


def status(cfg=None):
    """Non-secret TTS status snapshot for /api/state and MCP."""
    key_ok = bool(load_api_key(cfg))
    voices = {}
    for vid in VOICE_ORDER:
        prof = VOICE_PROFILES[vid]
        ref_p = VOICE_DIR / prof["refFile"]
        voices[vid] = {
            "label": prof["label"],
            "source": prof["source"],
            "refReady": ref_p.is_file() and ref_p.stat().st_size > 1024,
        }
    return {
        "enabled": key_ok,
        "provider": "xiaomi-mimo-v2.5",
        "cloneModel": VOICECLONE_MODEL,
        "designModel": VOICEDESIGN_MODEL,
        "voices": voices,
    }


def resolve_voice_id(name="", model="", player=0, seat_map=None):
    """Map a contestant's name/model to one of the 4 designated voices (dfy/doubao/minimax/hjm)."""
    if seat_map and player and int(player) in seat_map:
        vid = seat_map[int(player)]
        if vid in VOICE_PROFILES:
            return vid
    hay = ("%s %s" % (name or "", model or "")).lower()
    # Explicit priority matching for the 4 designated voices
    for vid in ("dfy", "doubao", "minimax", "hjm"):
        for kw in VOICE_PROFILES[vid]["keywords"]:
            if kw in hay:
                return vid
    # Fallback deterministically into the 4 designated voices by seat number
    idx = (max(1, int(player or 1)) - 1) % len(VOICE_ORDER)
    return VOICE_ORDER[idx]


def build_seat_voice_map(contestants, events=None):
    """Assign each active seat a unique voice from the 4 designated voices whenever possible.

    Also inspects `events` for renamed seat names / pilotCli labels (e.g. when
    `program_jev_pilot(..., renameSeat=True)` renamed a seat after replay.json init).
    """
    event_labels = {}
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        p = int(ev.get("player") or 0)
        if not (1 <= p <= 4):
            continue
        parts = event_labels.setdefault(p, [])
        for k in ("name", "pilotCli"):
            v = str(ev.get(k) or "").strip()
            if v and v not in parts:
                parts.append(v)

    seats = []
    seen_p = set()
    for c in contestants or []:
        if not isinstance(c, dict) or (c.get("provider") or "").lower() == "off":
            continue
        p = int(c.get("player") or 0)
        if not p or p in seen_p:
            continue
        seen_p.add(p)
        seats.append((p, c))
    for p in sorted(event_labels):
        if p not in seen_p:
            seen_p.add(p)
            seats.append((p, {"player": p}))

    assigned = {}
    used = set()
    unmatched = []
    for p, c in seats:
        ev_txt = " ".join(event_labels.get(p) or [])
        hay = ("%s %s %s %s" % (ev_txt, c.get("name") or "", c.get("model") or "", c.get("pilotCli") or "")).lower()
        explicit = None
        for vid in ("dfy", "doubao", "minimax", "hjm"):
            if any(kw in hay for kw in VOICE_PROFILES[vid]["keywords"]):
                explicit = vid
                break
        if explicit:
            assigned[p] = explicit
            used.add(explicit)
        else:
            unmatched.append(p)
    remaining = [v for v in VOICE_ORDER if v not in used]
    for i, p in enumerate(unmatched):
        assigned[p] = remaining[i] if i < len(remaining) else VOICE_ORDER[(p - 1) % len(VOICE_ORDER)]
    return assigned


def clean_speech_text(text):
    """Strip bracketed emoji tags, URLs, and excess whitespace before TTS synthesis."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"\[[^\]]{1,16}\]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Ignore pure punctuation / emoji-only strings with no CJK/ASCII word characters
    if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s):
        return ""
    return s[:120]


def build_style_instruction(voice_id, emoji="", event_kind="chat"):
    """Keep voiceclone style instruction concise so MiMo preserves the reference timbre cleanly."""
    emo = EMOJI_STYLE_MAP.get(str(emoji or "").strip().lower(), "")
    if emo:
        return emo
    if event_kind == "cockpit":
        return "自信明快地说出战术宣言，语速自然。"
    return ""


def _call_mimo_api(payload, api_key, endpoint_base=MIMO_BASE_URL, timeout=45, max_retries=3):
    global _LAST_CALL_TS
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err = None
    for attempt in range(max_retries + 1):
        with _API_SEM:
            with _LAST_CALL_LOCK:
                gap = time.monotonic() - _LAST_CALL_TS
                if gap < 0.35:
                    time.sleep(0.35 - gap)
                _LAST_CALL_TS = time.monotonic()
            req = urllib.request.Request(
                endpoint_base.rstrip("/") + "/chat/completions",
                data=body,
                headers={
                    "Authorization": "Bearer " + api_key,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices") or []
                audio_obj = ((choices[0].get("message") or {}).get("audio") or {}) if choices else {}
                b64 = audio_obj.get("data")
                if not b64:
                    raise RuntimeError("MiMo TTS 响应中缺少 audio.data")
                return base64.b64decode(b64)
            except urllib.error.HTTPError as ex:
                err_txt = ex.read().decode("utf-8", "ignore")[:300]
                last_err = RuntimeError("MiMo TTS HTTP %d: %s" % (ex.code, err_txt))
                if ex.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_err from None
            except Exception as ex:
                last_err = ex
                if attempt < max_retries:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                raise
    raise last_err or RuntimeError("MiMo TTS 请求失败")


def ensure_voice_ref(voice_id, api_key="", cfg=None):
    """Return path to local reference WAV; bootstrap missing doubao/minimax via voicedesign."""
    vid = voice_id if voice_id in VOICE_PROFILES else "dfy"
    prof = VOICE_PROFILES[vid]
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    ref_path = VOICE_DIR / prof["refFile"]
    if ref_path.is_file() and ref_path.stat().st_size > 1024:
        return ref_path
    if prof["designPrompt"] and prof["designSample"]:
        key = api_key or load_api_key(cfg)
        if not key:
            raise RuntimeError("未配置 MiMo API Key，无法生成 %s 种子音色" % vid)
        wav_bytes = _call_mimo_api(
            {
                "model": VOICEDESIGN_MODEL,
                "messages": [
                    {"role": "user", "content": prof["designPrompt"]},
                    {"role": "assistant", "content": prof["designSample"]},
                ],
                "audio": {"format": "wav"},
            },
            key,
            endpoint_base=base_url(cfg),
            timeout=60,
        )
        ref_path.write_bytes(wav_bytes)
        return ref_path
    raise FileNotFoundError("缺少参考音色文件：%s" % ref_path)


def _ref_data_uri(voice_id, api_key="", cfg=None):
    ref_path = ensure_voice_ref(voice_id, api_key=api_key, cfg=cfg)
    mtime = ref_path.stat().st_mtime
    with _REF_LOCK:
        cached = _REF_DATA_URI_CACHE.get(voice_id)
        if cached and cached[0] == mtime:
            return cached[1]
    # Encode reference audio to compact 24kHz mono 128k MP3 (matches MiMo official voiceclone spec)
    uri = None
    try:
        import recording as _rec
        ff = _rec.ffmpeg_path() or "ffmpeg"
        mp3_bytes = subprocess.check_output(
            [ff, "-hide_banner", "-loglevel", "error", "-i", str(ref_path), "-ac", "1", "-ar", "24000", "-b:a", "128k", "-f", "mp3", "pipe:1"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=15,
        )
        if len(mp3_bytes) > 512:
            uri = "data:audio/mpeg;base64," + base64.b64encode(mp3_bytes).decode("ascii")
    except Exception:
        uri = None
    if not uri:
        raw = ref_path.read_bytes()
        uri = "data:audio/wav;base64," + base64.b64encode(raw).decode("ascii")
    with _REF_LOCK:
        _REF_DATA_URI_CACHE[voice_id] = (mtime, uri)
    return uri


def synthesize_line(text, voice_id="dfy", emoji="", event_kind="chat", cfg=None, cache_dir=None, timeout=40):
    """Synthesize one line using mimo-v2.5-tts-voiceclone with local SHA256 disk caching."""
    clean = clean_speech_text(text)
    if not clean:
        return None
    vid = voice_id if voice_id in VOICE_PROFILES else "dfy"
    key = load_api_key(cfg)
    if not key:
        return None
    style = build_style_instruction(vid, emoji=emoji, event_kind=event_kind)
    cdir = Path(cache_dir) if cache_dir else CACHE_DIR
    cdir.mkdir(parents=True, exist_ok=True)

    ref_path = ensure_voice_ref(vid, api_key=key, cfg=cfg)
    ref_sig = "%s:%d" % (ref_path.name, ref_path.stat().st_size)
    digest = hashlib.sha256(("%s|%s|%s|%s" % (VOICECLONE_MODEL, ref_sig, style, clean)).encode("utf-8")).hexdigest()[:20]
    out_wav = cdir / ("%s_%s.wav" % (vid, digest))
    if out_wav.is_file() and out_wav.stat().st_size > 1024:
        return out_wav

    ref_uri = _ref_data_uri(vid, api_key=key, cfg=cfg)
    wav_bytes = _call_mimo_api(
        {
            "model": VOICECLONE_MODEL,
            "messages": [
                {"role": "user", "content": style},
                {"role": "assistant", "content": clean},
            ],
            "audio": {
                "format": "wav",
                "voice": ref_uri,
            },
        },
        key,
        endpoint_base=base_url(cfg),
        timeout=timeout,
    )
    tmp_wav = cdir / ("%s_%s.part_%d.wav" % (vid, digest, threading.get_ident()))
    tmp_wav.write_bytes(wav_bytes)
    try:
        tmp_wav.replace(out_wav)
    finally:
        if tmp_wav.exists():
            try:
                tmp_wav.unlink()
            except OSError:
                pass
    return out_wav


def _read_wav_mono_float(path, target_sr=TARGET_SR):
    """Load a PCM16 WAV into float32 mono normalized waveform resampled to target_sr."""
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if sw != 2 or not frames:
        return np.zeros(0, dtype=np.float32)
    arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1)
    # Trim leading/trailing silence (< -46 dBFS) cleanly with 20ms pad
    active = np.where(np.abs(arr) > 0.005)[0]
    if active.size:
        pad = int(sr * 0.02)
        s0 = max(0, int(active[0]) - pad)
        s1 = min(len(arr), int(active[-1]) + pad)
        arr = arr[s0:s1]
    if sr != target_sr and arr.size > 1:
        new_len = max(1, int(round(len(arr) * float(target_sr) / float(sr))))
        x_old = np.linspace(0.0, 1.0, len(arr), dtype=np.float64)
        x_new = np.linspace(0.0, 1.0, new_len, dtype=np.float64)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)
    # Normalize speech clip RMS gently so all 4 characters sit at a balanced broadcast level
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 1e-4:
        rms = float(np.sqrt(np.mean(arr * arr)))
        gain = min(0.88 / peak, 0.22 / max(rms, 1e-4))
        arr = np.clip(arr * gain, -0.95, 0.95)
    # 15ms soft fade in/out to prevent clicks
    fade = min(int(target_sr * 0.015), arr.size // 4)
    if fade > 1:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        arr[:fade] *= ramp
        arr[-fade:] *= ramp[::-1]
    return arr


def build_match_dubbing_track(match_dir, events, duration, contestants=None, cfg=None, max_lines=48):
    """Synthesize & align all dialogue clips into a single 48kHz stereo `dubbing_track.wav`.

    Returns dict {"ok": bool, "track": str|None, "clips": int, "failed": int, "voiceMap": dict, "manifest": list}.
    """
    match_dir = Path(match_dir)
    if not load_api_key(cfg):
        return {"ok": False, "track": None, "clips": 0, "failed": 0, "reason": "no_api_key", "voiceMap": {}, "manifest": []}

    seat_map = build_seat_voice_map(contestants or [], events=events)
    raw_candidates = []
    seen_texts = []
    for ev in events or []:
        kind = ev.get("kind") or ""
        if kind not in ("chat", "cockpit"):
            continue
        raw_text = (ev.get("text") if kind == "chat" else ev.get("mindGameLog")) or ""
        clean = clean_speech_text(raw_text)
        if not clean:
            continue
        # Skip mechanical cockpit status strings containing snake_case stance identifiers
        if kind == "cockpit" and re.search(r"[a-z]+_[a-z]+", clean):
            continue
        t = float(ev.get("t") or 0.0)
        if t >= max(0.5, float(duration) - 0.8):
            continue
        player = int(ev.get("player") or 0)
        if any(p == player and txt == clean and abs(t - pt) < 4.0 for pt, p, txt in seen_texts):
            continue
        seen_texts.append((t, player, clean))
        vid = resolve_voice_id(
            name=ev.get("name") or ev.get("pilotCli") or "",
            model="",
            player=player,
            seat_map=seat_map,
        )
        raw_candidates.append({
            "t": t,
            "player": player,
            "name": ev.get("name") or ev.get("pilotCli") or ("P%d" % player),
            "voiceId": vid,
            "voiceLabel": VOICE_PROFILES[vid]["label"],
            "emoji": ev.get("emoji") or "",
            "kind": kind,
            "text": clean,
        })

    # If the same speaker emitted both a cockpit log and a spoken chat line within 3s, keep the natural chat line
    candidates = []
    for c in raw_candidates:
        if c["kind"] == "cockpit" and any(
            o["kind"] == "chat" and o["player"] == c["player"] and abs(o["t"] - c["t"]) <= 3.0
            for o in raw_candidates
        ):
            continue
        candidates.append(c)

    if not candidates:
        return {"ok": True, "track": None, "clips": 0, "failed": 0, "voiceMap": seat_map, "manifest": []}

    # Prioritize chat banter first; if over max_lines, thin out evenly while keeping early & late drama
    if len(candidates) > max_lines:
        chats = [c for c in candidates if c["kind"] == "chat"]
        cockpits = [c for c in candidates if c["kind"] != "chat"]
        if len(chats) >= max_lines:
            step = len(chats) / float(max_lines)
            candidates = [chats[int(i * step)] for i in range(max_lines)]
        else:
            keep_c = max_lines - len(chats)
            step = len(cockpits) / float(max(1, keep_c))
            candidates = sorted(chats + [cockpits[int(i * step)] for i in range(keep_c)], key=lambda x: x["t"])

    # Controlled concurrency (2 workers + semaphore + 429 retry inside _call_mimo_api)
    results = [None] * len(candidates)
    failed = 0
    errors = []

    def _job(idx, item):
        wav_path = synthesize_line(
            item["text"],
            voice_id=item["voiceId"],
            emoji=item["emoji"],
            event_kind=item["kind"],
            cfg=cfg,
        )
        return idx, wav_path

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_job, i, item) for i, item in enumerate(candidates)]
        for fut in as_completed(futs):
            try:
                idx, wav_path = fut.result()
                results[idx] = wav_path
            except Exception as ex:
                failed += 1
                if len(errors) < 5:
                    errors.append(str(ex)[:200])

    total_samples = max(TARGET_SR, int(round(float(duration) * TARGET_SR)))
    mix = np.zeros(total_samples, dtype=np.float32)
    cursor_sec = 0.0
    manifest = []
    placed = 0

    for item, wav_path in zip(candidates, results):
        if not wav_path or not Path(wav_path).is_file():
            continue
        clip = _read_wav_mono_float(wav_path, target_sr=TARGET_SR)
        if clip.size < 400:
            continue
        clip_dur = clip.size / float(TARGET_SR)
        # Keep dialogue crisp & non-overlapping: push slightly later if previous speaker hasn't finished
        start_sec = max(item["t"], cursor_sec)
        # Don't let delayed speech drift too far from its original moment (> 4.5s late -> drop)
        if start_sec - item["t"] > 4.5 or start_sec >= float(duration) - 0.4:
            continue
        start_idx = int(round(start_sec * TARGET_SR))
        end_idx = min(total_samples, start_idx + clip.size)
        seg_len = end_idx - start_idx
        if seg_len < 400:
            continue
        mix[start_idx:end_idx] += clip[:seg_len]
        cursor_sec = start_sec + (seg_len / float(TARGET_SR)) + 0.12
        placed += 1
        manifest.append({
            "t": round(start_sec, 3),
            "origT": round(item["t"], 3),
            "dur": round(seg_len / float(TARGET_SR), 2),
            "player": item["player"],
            "name": item["name"],
            "voiceId": item["voiceId"],
            "voiceLabel": item["voiceLabel"],
            "text": item["text"],
            "wav": str(wav_path),
        })

    if placed == 0:
        return {"ok": True, "track": None, "clips": 0, "failed": failed, "voiceMap": seat_map, "manifest": []}

    mix = np.clip(mix, -0.96, 0.96)
    stereo = np.column_stack((mix, mix))
    pcm = (stereo * 32767.0).astype("<i2").tobytes()
    out_track = match_dir / "dubbing_track.wav"
    with wave.open(str(out_track), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(TARGET_SR)
        wf.writeframes(pcm)
    (match_dir / "dubbing-manifest.json").write_text(
        json.dumps(
            {
                "ok": True,
                "provider": "xiaomi-mimo-v2.5",
                "model": VOICECLONE_MODEL,
                "clips": placed,
                "failed": failed,
                "errors": errors,
                "voiceMap": seat_map,
                "items": manifest,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        "ok": True,
        "track": str(out_track),
        "clips": placed,
        "failed": failed,
        "voiceMap": seat_map,
        "manifest": manifest,
    }


class LiveVoicePlayer:
    """Non-blocking background player for real-time in-match character voice lines."""

    def __init__(self):
        self._q = queue.Queue(maxsize=4)
        self._started = False
        self._lock = threading.Lock()
        self._played_count = 0

    def _ensure_worker(self):
        with self._lock:
            if self._started:
                return
            self._started = True
            t = threading.Thread(target=self._loop, name="mimo-live-voice", daemon=True)
            t.start()

    def reset_match_counter(self):
        with self._lock:
            self._played_count = 0

    @property
    def played_count(self):
        with self._lock:
            return self._played_count

    def enqueue(self, text, name="", model="", player=0, emoji="", seat_map=None, cfg=None):
        clean = clean_speech_text(text)
        if not clean or not load_api_key(cfg):
            return False
        self._ensure_worker()
        vid = resolve_voice_id(name=name, model=model, player=player, seat_map=seat_map)
        item = {"text": clean, "voiceId": vid, "emoji": emoji, "cfg": cfg}
        try:
            self._q.put_nowait(item)
            return True
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(item)
                return True
            except queue.Full:
                return False

    def _play_wav(self, wav_path):
        try:
            import winsound
            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
            return True
        except Exception:
            return False

    def _loop(self):
        while True:
            item = self._q.get()
            try:
                wav = synthesize_line(
                    item["text"],
                    voice_id=item["voiceId"],
                    emoji=item["emoji"],
                    cfg=item.get("cfg"),
                    timeout=20,
                )
                if wav and Path(wav).is_file():
                    if self._play_wav(wav):
                        with self._lock:
                            self._played_count += 1
            except Exception:
                pass


LIVE_PLAYER = LiveVoicePlayer()
