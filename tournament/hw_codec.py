"""GPU-first FFmpeg hardware encoder/decoder auto-detection with safe CPU fallback.

Priority order:
  macOS   : h264_videotoolbox (Apple Silicon / Intel) -> libx264 (CPU)
  Windows : h264_nvenc (NVIDIA) -> h264_amf (AMD) -> h264_qsv (Intel) -> h264_mf (Windows MF) -> libx264 (CPU)
  Decoders: videotoolbox (macOS) / cuda (NVIDIA NVDEC) -> d3d11va (Windows D3D11) -> dxva2 -> qsv -> software

Override via environment variable ARENA_VIDEO_CODEC=auto|videotoolbox|nvenc|amf|qsv|mf|cpu.
"""
import os
import subprocess
import sys
import threading

_LOCK = threading.Lock()
_CACHE = {}

_MAC_ENCODERS = (
    ("h264_videotoolbox", "videotoolbox", ["-c:v", "h264_videotoolbox", "-b:v", "22M", "-allow_sw", "1", "-pix_fmt", "yuv420p"]),
)
_WIN_ENCODERS = (
    ("h264_nvenc", "nvenc", ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", "15", "-b:v", "0", "-maxrate", "28M", "-bufsize", "56M", "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "20", "-pix_fmt", "yuv420p"]),
    ("h264_nvenc", "nvenc", ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "16", "-b:v", "0", "-pix_fmt", "yuv420p"]),
    ("h264_amf", "amf", ["-c:v", "h264_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "16", "-qp_p", "16", "-pix_fmt", "yuv420p"]),
    ("h264_qsv", "qsv", ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "16", "-pix_fmt", "nv12"]),
    ("h264_mf", "mf", ["-c:v", "h264_mf", "-rate_control", "quality", "-quality", "88", "-pix_fmt", "yuv420p"]),
)
_ENCODERS = _MAC_ENCODERS if sys.platform == "darwin" else _WIN_ENCODERS
_CPU_ENCODE_ARGS = ["-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p"]
_DECODERS = ("videotoolbox",) if sys.platform == "darwin" else ("cuda", "d3d11va", "dxva2", "qsv")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _probe_encoder(ffmpeg_exe, codec_name, encode_args=None):
    try:
        args = list(encode_args) if encode_args else ["-pix_fmt", "yuv420p", "-c:v", codec_name]
        proc = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.1",
             *args, "-f", "null", "-"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, creationflags=_NO_WINDOW,
        )
        return getattr(proc, "returncode", None) == 0
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError):
        return False


def _available_hwaccels(ffmpeg_exe):
    try:
        out = subprocess.check_output([ffmpeg_exe, "-hide_banner", "-hwaccels"], stderr=subprocess.DEVNULL, timeout=6, creationflags=_NO_WINDOW)
        return {line.strip().lower() for line in out.decode("utf-8", errors="ignore").splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError):
        return set()


def cpu_profile():
    return {
        "gpu": False,
        "encoder": "libx264",
        "decoder": "cpu",
        "decodeArgs": [],
        "encodeArgs": list(_CPU_ENCODE_ARGS),
    }


def detect(ffmpeg_exe, force_refresh=False):
    """Detect the fastest working GPU encoder and decoder for the given FFmpeg binary."""
    if not ffmpeg_exe or not os.path.isfile(str(ffmpeg_exe)):
        return cpu_profile()
    pref = (os.environ.get("ARENA_VIDEO_CODEC") or "auto").strip().lower()
    if pref == "cpu":
        return cpu_profile()

    cache_key = (str(ffmpeg_exe), pref)
    with _LOCK:
        if not force_refresh and cache_key in _CACHE:
            return dict(_CACHE[cache_key])

    hwaccels = _available_hwaccels(ffmpeg_exe)
    chosen_enc = None
    chosen_args = None
    for codec, alias, args in _ENCODERS:
        if pref != "auto" and pref not in (codec, alias):
            continue
        if _probe_encoder(ffmpeg_exe, codec, args):
            chosen_enc = codec
            chosen_args = list(args)
            break

    chosen_dec = "cpu"
    decode_args = []
    # Only attach a hardware decoder when a real hardware encoder probed OK;
    # ffmpeg -hwaccels lists compiled-in backends (e.g. cuda on CPU-only Linux containers).
    if chosen_enc:
        dec_order = (
            ("videotoolbox",) if sys.platform == "darwin"
            else ("cuda", "d3d11va", "dxva2") if chosen_enc == "h264_nvenc"
            else ("qsv", "d3d11va", "dxva2") if chosen_enc == "h264_qsv"
            else ("d3d11va", "dxva2", "qsv")
        )
        for dec in dec_order:
            if dec in hwaccels:
                chosen_dec = dec
                decode_args = ["-hwaccel", dec]
                break

    profile = {
        "gpu": bool(chosen_enc),
        "encoder": chosen_enc or "libx264",
        "decoder": chosen_dec,
        "decodeArgs": decode_args,
        "encodeArgs": chosen_args if chosen_args is not None else list(_CPU_ENCODE_ARGS),
    }
    with _LOCK:
        _CACHE[cache_key] = profile
    return dict(profile)


def run_ffmpeg_gpu_first(ffmpeg_exe, build_cmd, log_path):
    """Execute FFmpeg with GPU codec first; transparently retry with CPU if GPU fails."""
    profile = detect(ffmpeg_exe)
    cmd = build_cmd(profile)
    with open(log_path, "wb") as log:
        proc = subprocess.run(cmd, stdout=log, stderr=log, creationflags=_NO_WINDOW)
    if proc.returncode == 0:
        return profile
    if not profile["gpu"]:
        raise subprocess.CalledProcessError(proc.returncode, cmd)
    fallback = cpu_profile()
    cmd_cpu = build_cmd(fallback)
    with open(log_path, "ab") as log:
        log.write(b"\n--- GPU encode/decode failed; retrying with CPU libx264 ---\n")
        subprocess.run(cmd_cpu, stdout=log, stderr=log, check=True, creationflags=_NO_WINDOW)
    return fallback
