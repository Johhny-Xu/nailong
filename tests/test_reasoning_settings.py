"""Thinking settings must survive saves and reach the actual provider payload."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import brain
import reasoning
import orchestrator as arena


class ThinkingSettingsTests(unittest.TestCase):
    def payload(self, **changes):
        spec = {"provider":"openai", "model":"deepseek-flash", "apiKey":"test-only", "baseUrl":"https://api.deepseek.com"}
        spec.update(changes)
        with patch.object(brain, "_read_sse", return_value=("OK", {"prompt":1,"completion":1})) as request:
            brain.converse(spec, "test", "test", max_tokens=2048)
        return request.call_args.args[1]

    def test_deepseek_enabled_high_reaches_http_payload(self):
        payload = self.payload(thinking={"type":"enabled"}, reasoning_effort="high")
        self.assertEqual(payload["thinking"], {"type":"enabled"})
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["max_tokens"], 2048)

    def test_deepseek_disabled_does_not_send_inactive_effort(self):
        payload = self.payload(thinking={"type":"disabled"}, reasoning_effort="max")
        self.assertEqual(payload["thinking"], {"type":"disabled"})
        self.assertNotIn("reasoning_effort", payload)

    def test_default_removes_previously_forced_settings(self):
        payload = self.payload(thinking=None, reasoning_effort="")
        self.assertNotIn("thinking", payload)
        self.assertNotIn("reasoning_effort", payload)

    def test_official_openai_uses_effort_without_vendor_thinking_object(self):
        payload = self.payload(model="gpt-5.5", baseUrl="", thinking={"type":"enabled"}, reasoning_effort="high")
        self.assertNotIn("thinking", payload)
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["max_completion_tokens"], 2048)
        payload = self.payload(model="gpt-5.5", baseUrl="", thinking={"type":"disabled"}, reasoning_effort="high")
        self.assertEqual(payload["reasoning_effort"], "none")

    def test_custom_compatible_vendor_keeps_existing_thinking_contract(self):
        payload = self.payload(model="custom", baseUrl="https://example.invalid/v1", thinking={"type":"enabled"}, reasoning_effort="low")
        self.assertEqual(payload["thinking"], {"type":"enabled"})
        self.assertEqual(payload["reasoning_effort"], "low")

    def test_save_reload_clear_and_masked_key_preservation(self):
        original = {"contestants":[{"id":"one", "name":"测试", "apiKey":"test-private-key", "thinking":{"type":"disabled"}, "reasoning_effort":"low"}, {"id":"two", "thinking":{"type":"disabled"}}], "match":{}}
        with tempfile.TemporaryDirectory() as folder:
            cfg_path = str(Path(folder)/"config.json")
            with patch.object(arena, "CFG", copy.deepcopy(original)), patch.object(arena, "CFG_PATH", cfg_path), \
                 patch.object(arena, "reload_config"), patch.object(arena, "RUNNING", False):
                arena.merge_config({"contestants":[{"id":"one", "apiKey":"••••-key", "thinking":{"type":"enabled"}, "reasoning_effort":"high"}]})
                saved = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
                self.assertEqual(saved["contestants"][0]["apiKey"], "test-private-key")
                self.assertEqual(saved["contestants"][0]["thinking"], {"type":"enabled"})
                self.assertEqual(saved["contestants"][0]["reasoning_effort"], "high")
                self.assertEqual(saved["contestants"][1], original["contestants"][1])
                arena.merge_config({"contestants":[{"id":"one", "thinking":None, "reasoning_effort":""}]})
                saved = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
                self.assertIsNone(saved["contestants"][0]["thinking"])
                self.assertEqual(saved["contestants"][0]["reasoning_effort"], "")

    def test_invalid_setting_does_not_partially_change_config(self):
        original = {"contestants":[{"id":"one", "name":"原名"}], "match":{}}
        with patch.object(arena, "CFG", copy.deepcopy(original)), patch("builtins.open") as write:
            with self.assertRaises(ValueError):
                arena.merge_config({"contestants":[{"id":"one", "name":"新名"}, {"id":"two", "reasoning_effort":"made-up"}]})
            self.assertEqual(arena.CFG, original)
            write.assert_not_called()

    def test_test_connection_keeps_selected_settings_and_has_reasoning_room(self):
        spec = {"id":"one", "provider":"openai", "apiKey":"test-only", "thinking":{"type":"enabled"}, "reasoning_effort":"high"}
        with patch.object(arena, "CFG", {"contestants":[spec]}), patch.object(brain, "complete", return_value="OK") as complete:
            self.assertTrue(arena.test_connection("one")["ok"])
        self.assertEqual(complete.call_args.args[0]["reasoning_effort"], "high")
        self.assertGreaterEqual(complete.call_args.kwargs["max_tokens"], 1024)


if __name__ == "__main__":
    unittest.main()
