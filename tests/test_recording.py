"""A recording is available only after capture and the encoded video pass checks."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import recording

HEALTHY = dict(ok=True, active=False, finished=True, capturedFrames=90, visibleFrames=90, encodedFrames=94, firstFrameEpoch=1000.1, width=1920, height=1080)


class RecordingTests(unittest.TestCase):
    def test_black_empty_failed_and_unfinished_captures_cannot_pass(self):
        recording.validate_capture(HEALTHY)
        for changes in ({"visibleFrames": 0}, {"capturedFrames": 0}, {"encodedFrames": 0}, {"finished": False}, {"active": True}, {"ok": False, "error": "采集失败"}):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                recording.validate_capture(dict(HEALTHY, **changes))

    def test_rejected_legacy_video_is_preserved_but_unavailable(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            p.joinpath("playback.mp4").write_bytes(b"existing recording")
            self.assertTrue(recording.video_available(p))
            p.joinpath("recording-validation.json").write_text('{"valid":false}', encoding="utf-8")
            self.assertFalse(recording.video_available(p))
            self.assertEqual(p.joinpath("playback.mp4").read_bytes(), b"existing recording")
            p.joinpath("recording-validation.json").write_text('invalid', encoding="utf-8")
            self.assertFalse(recording.video_available(p))

    def test_busy_native_recorder_does_not_stop_someone_elses_recording(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(recording, "ffmpeg_path", return_value="ffmpeg.exe"), patch.object(recording.subprocess, "Popen", return_value=Mock(returncode=0)), patch.object(recording.Recorder, "_capture", return_value={"ok": False, "error": "上一段录制仍在保存"}) as capture:
            with self.assertRaises(RuntimeError): recording.Recorder(folder)
            self.assertEqual([c.args[0] for c in capture.call_args_list], ["start"])

    def test_start_waits_for_a_real_frame_and_uses_game_capture(self):
        statuses = [{"ok": True, "capturedFrames": 0}, dict(HEALTHY, active=True, finished=False)]
        with tempfile.TemporaryDirectory() as folder, patch.object(recording, "ffmpeg_path", return_value="ffmpeg.exe"), patch.object(recording.subprocess, "Popen", return_value=Mock(returncode=0)) as launch, patch.object(recording.time, "sleep"), patch.object(recording.Recorder, "_capture", side_effect=statuses) as capture:
            r = recording.Recorder(folder)
            self.assertEqual([c.args[0] for c in capture.call_args_list], ["start", "status"])
            self.assertEqual(r.dimensions, (1920, 1080))
            self.assertEqual(launch.call_count, 1)  # Only the audio helper; no GDI video process.
            self.assertFalse(json.loads(Path(folder, "recording-validation.json").read_text())["valid"])
            r._stop_audio()

    def recorder(self, folder, status):
        r = recording.Recorder.__new__(recording.Recorder)
        r.directory = Path(folder); r.monitor_stop = threading.Event()
        r.started_wall = 1000; r.started = 100
        r.waits = [[1, 4]]; r.protected = []; r.control_waits = []
        r.stamp = lambda: 5
        r.audio = Mock(returncode=1)
        r._stop_audio = Mock()
        r._capture = Mock(return_value=status)
        return r

    def test_failed_capture_stops_audio_and_never_encodes_a_success(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(recording.subprocess, "run") as encode:
            r = self.recorder(folder, dict(HEALTHY, visibleFrames=0))
            with self.assertRaises(RuntimeError): r.finish(True)
            r._stop_audio.assert_called_once()
            encode.assert_not_called()
            self.assertFalse(recording.video_available(folder))

    def test_success_uses_native_frame_epoch_and_publishes_only_after_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            r = self.recorder(folder, HEALTHY)
            def encode(*args, **kwargs):
                Path(folder, "playback.part.mp4").write_bytes(b"test video")
            with patch.object(recording.subprocess, "run", side_effect=encode), patch.object(recording, "ffmpeg_path", return_value="ffmpeg.exe"), patch.object(recording, "inspect_video", return_value={"duration": 3.1}):
                r.finish(True)
            timeline = json.loads(Path(folder, "recording-timeline.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(timeline["videoStartOffset"], .1)
            self.assertTrue(recording.video_available(folder))
            self.assertFalse(Path(folder, "playback.part.mp4").exists())
            self.assertEqual(timeline["source"], "Unity 实际渲染画面")

    def test_wrong_video_format_is_rejected(self):
        for info in ({"streams": [], "format": {"duration": "4"}}, {"streams": [{"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}], "format": {"duration": "0"}}):
            with patch.object(recording, "ffmpeg_path", return_value="ffmpeg.exe"), patch.object(recording.subprocess, "check_output", return_value=json.dumps(info).encode()), self.assertRaises(RuntimeError):
                recording.inspect_video("test.mp4")


if __name__ == "__main__": unittest.main()
