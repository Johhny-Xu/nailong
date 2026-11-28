"""Unity-rendered frames; remove thinking waits without re-simulating physics."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import sys
import urllib.request

import hw_codec


def ffmpeg_path():
    env = os.environ.get("ARENA_FFMPEG")
    if env and Path(env).is_file():
        return env
    candidates = (
        (
            Path.home() / "AppData/Local/ffmpeg/ffmpeg-master-latest-win64-gpl/bin/ffmpeg.exe",
            Path.home() / "AppData/Local/Microsoft/WinGet/Links/ffmpeg.exe",
        )
        if os.name == "nt"
        else (
            Path("/opt/homebrew/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
            Path("/opt/local/bin/ffmpeg"),
            Path("/usr/bin/ffmpeg"),
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("ffmpeg")
    return str(found) if found else None


def ffprobe_path():
    ff = ffmpeg_path()
    if ff:
        sibling = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    found = shutil.which("ffprobe")
    return str(found) if found else None


def removal_ranges(waits, protected, duration, lead=.6, tail=.4, minimum=.25):
    ranges = []
    for start, end in waits:
        fragments = [(max(0, start + lead), min(duration, end - tail))]
        for a, b in protected:
            remaining = []
            for x, y in fragments:
                if b <= x or a >= y: remaining.append((x, y))
                else:
                    if x < a: remaining.append((x, a))
                    if b < y: remaining.append((b, y))
            fragments = remaining
        ranges.extend((x, y) for x, y in fragments if y - x > minimum)
    return merge_ranges(ranges)


def merge_ranges(ranges):
    merged = []
    for x, y in sorted(ranges):
        if merged and x <= merged[-1][1]: merged[-1] = (merged[-1][0], max(y, merged[-1][1]))
        else: merged.append((x, y))
    return merged


class Recorder:
    def __init__(self, directory, game_api="http://127.0.0.1:28850", on_status=None):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        if (self.directory / "source.mkv").exists():
            raise RuntimeError("录制目录已有录像，请使用新目录")
        self.game_api = game_api.rstrip("/")
        self.monitor_stop = threading.Event()
        self.on_status = on_status
        self.waits, self.protected, self.control_waits = [], [], []
        self.events = []
        self.auto_edit = False
        self.live_dubbed = False
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.lock = threading.Lock()
        exe = ffmpeg_path()
        if not exe: raise RuntimeError("未找到 FFmpeg，无法录制游戏画面")
        self.log = (self.directory / "audio-capture.log").open("wb")
        self.audio = subprocess.Popen([sys.executable, str(Path(__file__).with_name("capture_audio.py")), str(self.directory)],
            stdout=self.log, stderr=self.log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        started_native = False
        try:
            status = self._capture("start", {"directory": str(self.directory)})
            started_native = status.get("ok", False)
            deadline = time.monotonic() + 18
            while status.get("ok") and not status.get("capturedFrames") and time.monotonic() < deadline:
                time.sleep(.1)
                status = self._capture("status")
            if not status.get("ok") or not status.get("capturedFrames"):
                raise RuntimeError(status.get("error") or "未收到游戏渲染画面，请恢复游戏窗口后重试")
            self.dimensions = (status["width"], status["height"])
        except Exception:
            if started_native:
                try: self._capture("stop", {})
                except OSError: pass
            self._stop_audio()
            raise
        (self.directory / "recording-validation.json").write_text('{"valid":false,"reason":"录像尚未生成完成"}', encoding="utf-8")
        if on_status:
            threading.Thread(target=self._monitor, name="recording-health", daemon=True).start()

    def _monitor(self):
        failures = 0
        while not self.monitor_stop.wait(2):
            try:
                status = self._capture("status")
                failures = 0
                fps = int(status.get("fps") or 60)
                note = "正在录制 · 1080p · %d 帧" % fps if status.get("ok") and status.get("active") else "录制异常：" + (status.get("error") or "采集已停止，请查看原始素材")
            except (OSError, ValueError):
                failures += 1
                if failures < 3: continue
                note = "录制状态失联，请检查游戏窗口；原始素材会保留"
            if not self.monitor_stop.is_set(): self.on_status(note)

    def _capture(self, action, body=None):
        req = urllib.request.Request(self.game_api + "/recording/" + action,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.load(response)

    def _stop_audio(self):
        (self.directory / "audio.stop").touch()
        try: self.audio.wait(timeout=5)
        except subprocess.TimeoutExpired: self.audio.terminate(); self.audio.wait(timeout=5)
        self.log.close()

    def stamp(self): return time.monotonic() - self.started

    def waited(self, start, kind="plan"):
        with self.lock:
            (self.control_waits if kind == "control" else self.waits).append([start, self.stamp()])

    def chat(self, line):
        now = self.stamp()
        duration = (2.8 if line.get("emoji") else 0) + (5 if line.get("text") else 0)
        with self.lock: self.protected.append([max(0, now - .5), now + duration + .5])

    def event(self, kind, **data):
        """Record a timestamped gameplay/social event for automated broadcast video editing."""
        now = self.stamp()
        entry = {"t": round(now, 3), "wall": time.time(), "kind": kind, **data}
        with self.lock:
            if not hasattr(self, "events"):
                self.events = []
            self.events.append(entry)
            if kind in ("goal", "death", "round_start", "place"):
                self.protected.append([max(0, now - 1.0), now + 2.2])
            try:
                with (self.directory / "events-timeline.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def stop_capture(self, completed):
        """Stop native video + loopback audio capture and write timeline (~1s, non-blocking for encoding)."""
        self.monitor_stop.set()
        try:
            try:
                capture = self._capture("stop", {})
                deadline = time.monotonic() + 35
                while not capture.get("finished") and time.monotonic() < deadline:
                    time.sleep(.15)
                    capture = self._capture("status")
            except OSError:
                saved = self.directory / "capture.json"
                if not saved.is_file(): raise RuntimeError("游戏录制连接中断，原始素材已保留") from None
                capture = json.loads(saved.read_text(encoding="utf-8"))
        finally:
            self._stop_audio()
        validate_capture(capture)
        duration = self.stamp()
        video_offset = capture["firstFrameEpoch"] - self.started_wall
        waits = [[max(0, a-video_offset), max(0, b-video_offset)] for a,b in self.waits]
        control_waits = [[max(0, a-video_offset), max(0, b-video_offset)] for a,b in self.control_waits]
        protected = [[max(0, a-video_offset), max(0, b-video_offset)] for a,b in self.protected]
        remove = removal_ranges(waits, protected, duration-video_offset)
        remove = merge_ranges(remove + removal_ranges(control_waits, protected, duration-video_offset, lead=.03, tail=.03, minimum=.06))
        fps = max(1, int(capture.get("fps") or 30))
        remove = [[round(a*fps)/fps, round(b*fps)/fps] for a,b in remove]
        audio_ready = self.directory / "audio-ready.json"
        has_audio = self.audio.returncode == 0 and audio_ready.is_file()
        audio_offset = 0.0
        if has_audio:
            try:
                audio_offset = float(json.loads(audio_ready.read_text(encoding="utf-8"))["started"]) - self.started - video_offset
            except (OSError, ValueError, KeyError, TypeError):
                audio_offset = 0.0
        timeline = {"complete": completed, "duration": duration, "fps": fps, "videoStartOffset": video_offset, "audioOffset": round(audio_offset, 6), "waits": self.waits, "controlWaits": self.control_waits, "protectedChat": self.protected, "removed": remove,
                    "source": "Unity 实际渲染画面", "capture": capture, "playback": "仅移除思考等待，动作、表情、结算均来自原场录像", "audio": has_audio, "liveDubbed": bool(getattr(self, "live_dubbed", False))}
        (self.directory / "recording-timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"capture": capture, "fps": fps, "remove": remove, "has_audio": has_audio, "audio_offset": audio_offset, "completed": completed}

    def encode_playback(self, meta):
        """Encode jump-cut playback.mp4 from raw source.mkv + source.wav (safe to run in background thread)."""
        if not meta.get("completed"):
            return
        capture = meta["capture"]
        fps = meta["fps"]
        remove = meta["remove"]
        has_audio = meta["has_audio"]
        audio_offset = meta["audio_offset"]
        expression = "+".join("between(t,%.3f,%.3f)" % tuple(pair) for pair in remove) or "0"
        v_expr = "select='not(%s)',setpts=N/(%d*TB)" % (expression, fps)
        filter_path = self.directory / "playback-filter.txt"
        filter_path.write_text(v_expr, encoding="utf-8")
        v_args = ["-vf", v_expr] if len(v_expr) < 20000 else ["-/filter:v", str(filter_path)]
        audio_args = ["-an"]
        if has_audio:
            offset = audio_offset
            audio_filter = self.directory / "playback-audio-filter.txt"
            align = "adelay=%d:all=1" % round(offset*1000) if offset >= 0 else "atrim=start=%.6f,asetpts=PTS-STARTPTS" % -offset
            samples_per_frame = max(1, int(round(48000 / float(fps))))
            a_expr = align + ",asetnsamples=n=%d:p=0,aselect='not(%s)',asetpts=N/SR/TB" % (samples_per_frame, expression)
            audio_filter.write_text(a_expr, encoding="utf-8")
            a_filter_args = ["-af", a_expr] if len(a_expr) < 20000 else ["-/filter:a", str(audio_filter)]
            audio_args = [*a_filter_args, "-c:a", "aac", "-b:a", "192k", "-shortest"]
        exe = ffmpeg_path()
        codec_used = hw_codec.detect(exe)
        with (self.directory / "playback-encode.log").open("wb") as log:
            cmd = [exe, "-hide_banner", "-y", *codec_used["decodeArgs"], "-i", str(self.directory / "source.mkv"), *(["-i", str(self.directory / "source.wav")] if has_audio else []),
                *v_args, "-r", str(fps), *audio_args, *codec_used["encodeArgs"], "-movflags", "+faststart",
                str(self.directory / "playback.part.mp4")]
            try:
                subprocess.run(cmd, stdout=log, stderr=log, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.CalledProcessError:
                if not codec_used["gpu"]:
                    raise
                codec_used = hw_codec.cpu_profile()
                cmd_cpu = [exe, "-hide_banner", "-y", "-i", str(self.directory / "source.mkv"), *(["-i", str(self.directory / "source.wav")] if has_audio else []),
                    *v_args, "-r", str(fps), *audio_args, *codec_used["encodeArgs"], "-movflags", "+faststart",
                    str(self.directory / "playback.part.mp4")]
                subprocess.run(cmd_cpu, stdout=log, stderr=log, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        video = inspect_video(self.directory / "playback.part.mp4")
        (self.directory / "playback.part.mp4").replace(self.directory / "playback.mp4")
        (self.directory / "recording-validation.json").write_text(json.dumps({"valid": True, "source": "unity", "decoder": codec_used["decoder"], "encoder": codec_used["encoder"], "gpu": codec_used["gpu"], "capture": capture, "video": video}, ensure_ascii=False, indent=2), encoding="utf-8")
        if getattr(self, "auto_edit", False):
            try:
                import video_editor
                video_editor.edit_match_video(self.directory, make_highlights=False)
            except Exception as ex:
                try:
                    (self.directory / "broadcast-edit-error.txt").write_text(str(ex), encoding="utf-8")
                except OSError:
                    pass

    def finish(self, completed):
        meta = self.stop_capture(completed)
        self.encode_playback(meta)


def validate_capture(capture):
    if not capture.get("ok"):
        raise RuntimeError(capture.get("error") or "游戏画面采集失败，原始素材已保留")
    if not capture.get("finished") or capture.get("active"):
        raise RuntimeError("游戏录像仍未保存完成，请查看 recording.log")
    if capture.get("capturedFrames", 0) < 2 or capture.get("visibleFrames", 0) < 2 or capture.get("encodedFrames", 0) < 2 or not capture.get("firstFrameEpoch"):
        raise RuntimeError("没有足够的有效游戏画面，不会将空录像标记为成功")


def video_available(directory):
    directory = Path(directory)
    if not (directory / "playback.mp4").is_file():
        return False
    validation = directory / "recording-validation.json"
    if not validation.is_file():
        return True  # Legacy videos can be reviewed and explicitly rejected.
    try:
        return json.loads(validation.read_text(encoding="utf-8")).get("valid") is True
    except (OSError, ValueError):
        return False


def audio_capture_status():
    """Return loopback audio capture availability without opening a recording stream."""
    try:
        import warnings
        warnings.filterwarnings("ignore")
        import soundcard as sc
        spk = sc.default_speaker()
        lb = sc.get_microphone(spk.id, include_loopback=True)
        return {
            "ready": bool(getattr(lb, "isloopback", False)),
            "speaker": getattr(spk, "name", ""),
            "loopback": bool(getattr(lb, "isloopback", False)),
            "error": "",
        }
    except Exception as ex:
        return {"ready": False, "speaker": "", "loopback": False, "error": str(ex)}


def inspect_video(path):
    probe = ffprobe_path() or str(Path(ffmpeg_path()).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe"))
    output = subprocess.check_output([probe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(path)],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20)
    info = json.loads(output)
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    duration = float((info.get("format") or {}).get("duration") or 0)
    if video.get("codec_name") != "h264" or (video.get("width"), video.get("height")) != (1920, 1080) or duration < .1:
        raise RuntimeError("录像检查未通过，原始素材已保留")
    return {"width": 1920, "height": 1080, "duration": duration, "codec": "h264"}
