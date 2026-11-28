"""The spectator service must leave ordinary game sessions alone."""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import orchestrator as arena


class EndTicks(Exception):
    pass


class ModLifecycleTests(unittest.TestCase):
    def run_ticks(self, running, stopped=False):
        with patch.object(arena, "RUNNING", running), patch.object(arena, "SEEN_HEALTH", True), \
             patch.object(arena.STOP, "is_set", return_value=stopped), \
             patch.object(arena, "INFLIGHT", {"on": False}), \
             patch.object(arena.time, "sleep", side_effect=[None] * 4 + [EndTicks()]), \
             patch.object(arena, "health_ok", return_value=False) as health, \
             patch.object(arena, "recover") as recover:
            with self.assertRaises(EndTicks):
                arena.heartbeat()
            return health.call_count, recover.call_count

    def test_idle_service_never_reopens_closed_game(self):
        self.assertEqual(self.run_ticks(False), (0, 0))

    def test_stopped_match_never_recovers_game(self):
        self.assertEqual(self.run_ticks(True, stopped=True), (0, 0))

    def test_running_match_keeps_three_failure_recovery(self):
        self.assertEqual(self.run_ticks(True), (4, 1))

    def test_recovery_called_after_stop_cannot_kill_or_boot_game(self):
        with patch.object(arena, "RUNNING", False), patch.object(arena.subprocess, "run") as kill, \
             patch.object(arena.subprocess, "Popen") as launch:
            arena.recover("late health response")
            kill.assert_not_called()
            launch.assert_not_called()

    def test_leave_sets_stop_before_releasing_inflight_game_attempt(self):
        old = (arena.STOP.is_set(), arena.PAUSE.is_set(), arena.RESTART.is_set())
        response = io.BytesIO(json.dumps({"ok": True}).encode())
        def request(req, timeout):
            self.assertTrue(arena.STOP.is_set())
            self.assertFalse(arena.PAUSE.is_set())
            self.assertFalse(arena.RESTART.is_set())
            self.assertTrue(req.full_url.endswith("/arena/leave"))
            return response
        try:
            arena.PAUSE.set()
            arena.RESTART.set()
            with patch.object(arena.urllib.request, "urlopen", side_effect=request):
                self.assertTrue(arena.leave_match()["ok"])
        finally:
            for event, value in zip((arena.STOP, arena.PAUSE, arena.RESTART), old):
                event.set() if value else event.clear()


if __name__ == "__main__":
    unittest.main()
