"""Optional model deadlines must not make a silent model impossible to stop."""
import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import brain
import mind
import orchestrator as arena


class LimitsConfigTests(unittest.TestCase):
    def test_legacy_limits_and_longer_deadline(self):
        with patch.object(arena, "CFG", {"match": {}}):
            self.assertEqual(arena.think_timeout(), 50)
            self.assertEqual(arena.round_budget(), 480)
            arena.CFG["match"]["thinkTimeoutSec"] = 900
            self.assertEqual(arena.think_timeout(), 900)

    def test_unlimited_does_not_forfeit_even_after_long_round(self):
        with patch.object(arena, "CFG", {"match": {"thinkTimeoutEnabled": False, "roundBudgetEnabled": False}}), patch.object(arena, "TAPE", None):
            self.assertIsNone(arena.think_timeout())
            self.assertIsNone(arena.round_budget())
            self.assertFalse(arena.round_over_budget(time.time() - 86400))
            arena.CFG["match"]["roundBudgetEnabled"] = True
            self.assertTrue(arena.round_over_budget(time.time() - 86400))

    def test_saving_switches_preserves_keys_and_finite_values(self):
        original = {"match": {"thinkTimeoutSec": 180, "roundBudgetSec": 480}, "contestants": [{"id": "one", "apiKey": "test-private"}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(arena, "CFG", copy.deepcopy(original)), patch.object(arena, "CFG_PATH", str(Path(folder) / "config.json")), patch.object(arena, "reload_config"):
            arena.merge_config({"match": {"thinkTimeoutEnabled": False, "roundBudgetEnabled": False}})
            saved = json.loads(Path(arena.CFG_PATH).read_text(encoding="utf-8"))
            self.assertEqual(saved["contestants"], original["contestants"])
            self.assertEqual(saved["match"]["thinkTimeoutSec"], 180)
            self.assertFalse(saved["match"]["thinkTimeoutEnabled"])
            arena.merge_config({"match": {"thinkTimeoutEnabled": True, "thinkTimeoutSec": 7200}})
            self.assertEqual(arena.think_timeout(), 7200)

    def test_bad_limits_are_rejected_before_other_fields_change(self):
        original = {"match": {}, "contestants": [{"id": "one", "name": "原名"}]}
        for changes in ({"thinkTimeoutEnabled": "false"}, {"roundBudgetEnabled": 0}, {"thinkTimeoutSec": 0}, {"thinkTimeoutSec": True}, {"roundBudgetSec": 7201}):
            with self.subTest(changes=changes), patch.object(arena, "CFG", copy.deepcopy(original)), patch("builtins.open") as write:
                with self.assertRaises(ValueError):
                    arena.merge_config({"match": changes, "contestants": [{"id": "one", "name": "新名"}]})
                self.assertEqual(arena.CFG, original)
                write.assert_not_called()


class StreamWaitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ready = threading.Event()
        cls.disconnected = threading.Event()
        cls.streaming = threading.Event()
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path.startswith("/silent"):
                    cls.ready.set()
                    self.connection.settimeout(3)
                    if not self.connection.recv(1):
                        cls.disconnected.set()
                    return
                if self.path.startswith("/delayed"):
                    time.sleep(.35)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    if self.path.startswith("/stream"):
                        for _ in range(30):
                            self.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"thinking"}}]}\n\n')
                            self.wfile.flush()
                            if _ == 0:
                                cls.streaming.set()
                            time.sleep(.03)
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"{\\"ok\\":true}"}}]}\n\ndata: [DONE]\n\n')
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def spec(self, path):
        return {"provider": "openai", "apiKey": "local-test", "model": "local", "baseUrl": "http://127.0.0.1:%d/%s" % (self.server.server_port, path)}

    def test_no_limit_waits_for_delayed_first_response(self):
        reply = brain.converse(self.spec("delayed"), "", "", timeout=None, checkpoint=lambda: None)
        self.assertEqual(json.loads(reply["text"]), {"ok": True})

    def test_finite_limit_also_covers_headers(self):
        with self.assertRaises(brain.ModelError) as failure:
            brain.converse(self.spec("delayed"), "", "", timeout=.1, checkpoint=lambda: None)
        self.assertEqual(failure.exception.kind, "timeout")

    def test_finite_limit_covers_continuous_thinking(self):
        visible = []
        self.streaming.clear()
        def stream_ready():
            # Header/connection deadlines have their own test. Start this
            # stream-specific window once the server has emitted reasoning;
            # Windows TLS setup alone can exceed the 150 ms test window.
            self.assertTrue(self.streaming.wait(2), "local thinking stream did not start")
        with self.assertRaises(brain.ModelError) as failure:
            brain.converse(self.spec("stream"), "", "", timeout=.15, checkpoint=stream_ready, on_delta=visible.append)
        self.assertEqual(failure.exception.kind, "timeout")
        self.assertTrue(visible)

    def test_stop_without_first_token_closes_connection_and_releases_gate(self):
        self.ready.clear()
        self.disconnected.clear()
        class Stopped(Exception):
            pass
        started = time.monotonic()
        gate = threading.Semaphore(1)
        def checkpoint():
            if self.ready.is_set():
                raise Stopped()
        with patch.object(mind, "GATE", gate), self.assertRaises(Stopped):
            mind.think(self.spec("silent"), "", "", timeout=None, retries=3, checkpoint=checkpoint)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(self.disconnected.wait(1))
        self.assertTrue(gate.acquire(blocking=False))

    def test_pausing_before_first_response_does_not_consume_limit(self):
        paused = False
        def checkpoint():
            nonlocal paused
            if not paused:
                paused = True
                time.sleep(.5)
        result = brain.converse(self.spec("delayed"), "", "", timeout=.2, checkpoint=checkpoint)
        self.assertTrue(json.loads(result["text"])["ok"])


if __name__ == "__main__":
    unittest.main()
