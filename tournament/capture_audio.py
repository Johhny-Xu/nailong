"""Capture the default speaker's loopback only; never select a microphone."""
import json
from pathlib import Path
import sys
import time
import warnings
import wave

import numpy as np
import soundcard as sc

warnings.filterwarnings("ignore")

directory = Path(sys.argv[1])
stop = directory / "audio.stop"
try:
    speaker = sc.default_speaker()
    loopback = sc.get_microphone(speaker.id, include_loopback=True)
    if not loopback.isloopback:
        raise RuntimeError("选中的设备不是扬声器回环，已拒绝录音")
    peak = 0.0
    sq_sum = 0.0
    total_frames = 0
    with wave.open(str(directory / "source.wav"), "wb") as output:
        output.setnchannels(2)
        output.setsampwidth(2)
        output.setframerate(48000)
        with loopback.recorder(samplerate=48000, channels=2, blocksize=2048) as source:
            (directory / "audio-ready.json").write_text(
                json.dumps(
                    {
                        "started": time.monotonic(),
                        "startedWall": time.time(),
                        "loopback": True,
                        "speaker": getattr(speaker, "name", ""),
                        "samplerate": 48000,
                        "channels": 2,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            while not stop.exists():
                block = source.record(numframes=2048)
                clipped = np.clip(block, -1.0, 1.0)
                if clipped.size:
                    b_peak = float(np.max(np.abs(clipped)))
                    if b_peak > peak:
                        peak = b_peak
                    sq_sum += float(np.mean(clipped * clipped)) * clipped.shape[0]
                    total_frames += int(clipped.shape[0])
                output.writeframes((clipped * 32767.0).astype("<i2").tobytes())
    rms = float(np.sqrt(sq_sum / max(1, total_frames)))
    (directory / "audio-stats.json").write_text(
        json.dumps(
            {
                "ok": True,
                "speaker": getattr(speaker, "name", ""),
                "frames": total_frames,
                "duration": round(total_frames / 48000.0, 3),
                "peak": round(peak, 5),
                "rms": round(rms, 5),
                "audible": peak > 0.0005,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
except Exception as ex:
    (directory / "audio-error.txt").write_text(str(ex), encoding="utf-8")
    raise
