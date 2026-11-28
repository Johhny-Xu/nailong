import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import replay
import recording
import orchestrator as arena


class ReplayTests(unittest.TestCase):
    def test_numeric_score_keys_are_sanitized_without_breaking_archive_completion(self):
        with tempfile.TemporaryDirectory() as root:
            tape = replay.Tape(Path(root, "replay.json"), {"contestants": [], "match": {}}, arena.public_data)
            tape.finish({"scores": {1: 3, 2: 0}, "rounds": []}, [{"items": []}])
            data = json.loads(tape.path.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["scores"], {"1": 3, "2": 0})
            self.assertTrue(data["complete"])
    def test_archive_is_complete_only_after_finish_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root, "match_20261024_120000"); directory.mkdir()
            tape = replay.Tape(directory / "replay.json", {"match": {}, "contestants": [{"id": "a", "apiKey": "secret", "baseUrl": "private"}]}, lambda x: x)
            tape.event("model", [1, 1, "run"], {"ok": True})
            self.assertNotIn("secret", tape.path.read_text(encoding="utf-8"))
            self.assertEqual(replay.listing(root), [])
            summary = {"scores": {"1": 3}, "rounds": []}
            tape.finish(summary, [{"items": []}])
            loaded = replay.load(root, directory.name)
            playback = replay.Tape(directory / "replay.json", {}, lambda x: x, loaded)
            self.assertEqual(playback.event("model", [1, 1, "run"]), {"ok": True})
            playback.finish(summary, [])
            self.assertTrue(json.loads((directory / "replay-audit.json").read_text(encoding="utf-8"))["verified"])
            loaded["events"][0]["value"]["ok"] = False
            tape.path.write_text(json.dumps(loaded), encoding="utf-8")
            with self.assertRaises(ValueError): replay.load(root, directory.name)

    def test_replay_rejects_missing_extra_or_reordered_events(self):
        with tempfile.TemporaryDirectory() as root:
            source = {"events": [{"kind": "model", "key": [1, 2], "value": 1}], "chat": []}
            tape = replay.Tape(Path(root, "replay.json"), {}, lambda x: x, source)
            with self.assertRaises(replay.Diverged): tape.event("model", [2, 1])
            self.assertEqual(tape.cursor, 0)
            tape.event("model", [1, 2])
            with self.assertRaises(replay.Diverged): tape.event("model", [1, 2])

    def test_replay_refuses_any_changed_physics_instead_of_substituting_saved_results(self):
        expected = {"ok": True, "player": 1, "attempt": 1, "result": "goal", "time": 4.1, "end": [20, 3], "samples": [[0, 0, 0], [4.1, 20, 3]]}
        replay.verify_attempt(expected, copy.deepcopy(expected))
        for key, value in (("result", "dead"), ("time", 4.11), ("end", [20.01, 3]), ("samples", [])):
            with self.subTest(key=key), self.assertRaises(replay.Diverged):
                replay.verify_attempt(expected, dict(expected, **{key: value}))

    def test_model_outputs_are_reused_and_transient_network_ids_are_rebound_by_slot(self):
        spec = {"player": 1, "name": "甲"}
        saved = {"reply": {"ok": True, "obj": {"action": "place", "piece": "Block", "netId": 17, "candidateId": "old", "x": 2, "y": 3}}, "slot": 2}
        with tempfile.TemporaryDirectory() as root:
            tape = replay.Tape(Path(root, "replay.json"), {}, lambda x: x, {"events": [{"kind": "model", "key": [1, 1, "place"], "value": saved}], "chat": []})
            with patch.object(arena, "TAPE", tape), patch.object(arena, "STATE", {"round": 1}), patch.object(arena, "set_player"), patch.object(arena, "game", return_value={"box": [{"slot": 2, "name": "Block", "netId": 913}]}), patch.object(arena, "log_model"), patch.object(arena, "schedule_banter"), patch.object(arena, "gate"), patch.object(arena.time, "sleep"), patch.object(arena.mind, "think") as model:
                result = arena.ask_model(spec, arena.PLACE_SYSTEM, "{}", None, lambda obj: obj["netId"] == 913)
                model.assert_not_called()
                self.assertEqual(result["obj"]["netId"], 913)
                self.assertNotIn("candidateId", result["obj"])
                self.assertEqual(result["obj"]["x"], 2)

    def test_skip_ranges_keep_every_chat_visible_and_do_not_touch_action_gaps(self):
        ranges = recording.removal_ranges([[0, 40], [50, 60]], [[10, 18], [30, 38]], 70)
        for start, end in ranges:
            self.assertTrue(end <= 40 or start >= 50)
            self.assertFalse(start < 18 and end > 10)
            self.assertFalse(start < 38 and end > 30)
        self.assertEqual(recording.removal_ranges([[2, 2.5]], [], 10), [])

    def test_late_spectator_cannot_interrupt_their_new_active_turn(self):
        with patch.object(arena, "STATE", {"activePlayer": 2, "round": 1, "matchId": "m", "chat": []}), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()):
            self.assertFalse(arena.emit_chat({"player": 2}, {"text": "吐槽", "emoji": ""}, 1, "m", 1, spectator=True))

    def test_replay_path_cannot_escape_log_directory(self):
        for value in ("../config", "C:/data", "match_20261024_120000/../../config", None):
            with self.assertRaises(ValueError): replay.load("logs", value)


if __name__ == "__main__": unittest.main()
