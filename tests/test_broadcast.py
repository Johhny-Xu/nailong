"""Presentation regressions; no game, network, or real model required."""
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import brain
import orchestrator as arena


class BroadcastTests(unittest.TestCase):
    def test_slim_map_keeps_actual_singular_spawn_and_trigger_metadata(self):
        original = {"spawn": {"x": -24, "y": -6}, "terrain": [{"name": "roof", "x": -25, "y": -6.6, "w": 8, "h": .2, "isTrigger": False, "collisionTags": "Solid"}]}
        slim = arena.slim_map(original)
        self.assertEqual(slim["spawn"], original["spawn"])
        self.assertFalse(slim["terrain"][0]["isTrigger"])
        self.assertEqual(slim["terrain"][0]["collisionTags"], "Solid")

    def test_map_readback_does_not_turn_triggers_into_steps(self):
        mp = {"spawn": {"x": -24, "y": -6}, "goal": {"x": -5, "y": -1}, "terrain": [
            {"name": "placement area", "x": -24, "y": -6, "w": 10, "h": 2, "isTrigger": True},
            {"name": "roof", "x": -25, "y": -6.6, "w": 8, "h": .2, "isTrigger": False}]}
        geometry = arena.map_readback(mp)
        self.assertEqual(geometry["goalOffset"], [19, 5])
        self.assertEqual([edge["name"] for edge in geometry["nearSpawnEdges"]], ["roof"])
        self.assertEqual(geometry["nearSpawnEdges"][0]["top"], -6.5)
        self.assertEqual(geometry["nearSpawnEdges"][0]["left"], -29)

    def test_retry_readback_distinguishes_late_stall_from_not_leaving_spawn(self):
        result = {"samples": [[0, -24, -6, 0, 0], [1, -12, 0, 12, 1], [2, -7, -13, 0, 0], [3, -7, -13, 0, 0]]}
        steps = [{"t": 0, "right": 1}, {"t": 1.3, "right": 0, "left": 1}]
        measured = arena.attempt_readback(result, steps, [-24, -6])
        self.assertEqual(measured["displacementFromSpawn"], [17, -7])
        self.assertEqual(measured["stationaryFromSeconds"], 2)
        self.assertEqual(measured["finalHeldKeys"], {"right": 0, "left": 1})
        self.assertNotIn("killer", measured)
        self.assertEqual(steps[-1]["t"], 1.3)

    def test_reasoning_stream_does_not_change_decision_json(self):
        events = [
            {"choices": [{"delta": {"reasoning_content": "先看落点"}}]},
            {"choices": [{"delta": {"content": '{"action":'}}]},
            {"choices": [{"delta": {"content": '"skip"}'}}]},
            {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 6}},
        ]
        response = io.BytesIO(b"".join(("data: " + json.dumps(e) + "\n").encode() for e in events) + b"data: [DONE]\n")
        visible = []
        with patch.object(brain.urllib.request, "urlopen", return_value=response):
            result = brain.converse({"provider": "openai", "apiKey": "test-only", "model": "test"}, "", "", on_delta=visible.append)
        self.assertEqual(json.loads(result["text"]), {"action": "skip"})
        self.assertEqual(visible, ["先看落点", '{"action":', '"skip"}'])
        self.assertEqual((result["prompt"], result["completion"]), (10, 6))

    def test_anthropic_thinking_and_text_stay_separate(self):
        events = [{"type": "content_block_delta", "delta": {"thinking": "观察平台"}},
                  {"type": "content_block_delta", "delta": {"text": '{"action":"skip"}'}}]
        response = io.BytesIO(b"".join(("data: " + json.dumps(e) + "\n").encode() for e in events))
        visible = []
        with patch.object(brain.urllib.request, "urlopen", return_value=response):
            result = brain.converse({"provider": "anthropic", "apiKey": "test-only", "model": "test"}, "", "", on_delta=visible.append)
        self.assertEqual(visible[0], "观察平台")
        self.assertEqual(json.loads(result["text"]), {"action": "skip"})

    def test_hud_preserves_rows_and_adds_actual_attempt_budget(self):
        state = {"phase": "PLAY", "headline": "跑图", "activePlayer": 3, "contestants": [{"player": 3, "name": "铁皮", "status": "RUNNING", "color": "#60a5fa", "attempts": 2, "maxAttempts": 7, "plan": "先垫一块板，再借墙跳上去。"}]}
        with patch.object(arena, "STATE", state), patch.object(arena, "game") as request:
            arena.push_hud()
            payload = request.call_args.kwargs["body"]
        self.assertEqual(payload["rows"], ["铁皮|RUNNING|尝试 2/7"])
        self.assertEqual(payload["players"][0]["player"], 3)
        self.assertEqual(payload["players"][0]["maxAttempts"], 7)
        self.assertEqual(payload["players"][0]["plan"], "先垫一块板，再借墙跳上去。")
        self.assertEqual(payload["activePlayer"], 3)

    def test_public_plan_is_short_plain_text_and_redacted_before_truncation(self):
        self.assertEqual(arena.short_plan("先垫一块板，\n  再借墙跳上去。"), "先垫一块板， 再借墙跳上去。")
        for value in (None, {"plan": "嵌套对象"}, '{"action":"run"}', "```json"):
            self.assertEqual(arena.short_plan(value), "")
        self.assertLessEqual(len(arena.short_plan("跳" * 80)), 40)
        with patch.object(arena, "CFG", {"contestants": [{"apiKey": "caption-secret-key"}]}):
            self.assertNotIn("caption-secret", arena.short_plan("跳" * 35 + "caption-secret-key"))

    def test_authored_plan_survives_stream_and_action_status_changes(self):
        state = {"contestants": [{"player": 2, "status": "READING", "plan": "上一手"}]}
        spec = {"player": 2, "name": "熊猫", "id": "test"}
        def think(*args, **kwargs):
            self.assertEqual(state["contestants"][0]["plan"], "")
            kwargs["on_delta"]('{"plan":"尚未完成的 JSON')
            self.assertEqual(state["contestants"][0]["plan"], "")
            return {"ok": True, "kind": "ok", "obj": {"action": "run", "plan": "先借平台上墙，再冲向旗子。"}}
        with patch.object(arena, "STATE", state), patch.object(arena.mind, "think", side_effect=think), patch.object(arena, "add_usage"), patch.object(arena, "log_model"):
            arena.ask_model(spec, "", "", None, lambda obj: True)
            arena.set_player(2, status="RUNNING")
            arena.set_player(2, status="DEAD", thought="上次 dead Falling")
        self.assertEqual(state["activePlayer"], 2)
        self.assertEqual(state["contestants"][0]["plan"], "先借平台上墙，再冲向旗子。")

    def test_secrets_and_partial_stream_suffix_are_redacted(self):
        with patch.object(arena, "CFG", {"contestants": [{"apiKey": "secret-key-value"}]}):
            self.assertNotIn("secret-key-value", arena.public_text("echo secret-key-value"))
            self.assertEqual(arena.public_text("echo secret-ke"), "echo ••••")
            self.assertEqual(arena.public_data({"apiKey": "secret-key-value", "thought": "secret-key-value"}), {"thought": "••••"})

    def test_placement_feedback_reaches_model_and_survives_manual_retry(self):
        contestant = {"id": "test", "player": 1, "name": "蛇爷", "provider": "openai", "apiKey": "test-only"}
        decision = {"action": "place", "piece": "Hay Bale", "x": -14.5, "y": -4, "rot": 0}
        failure = {"ok": False, "error": "cannot place. Piece still in hand", "heldPiece": "Hay Bale", "requested": [-14.5, -4], "snapped": [-14, -4], "reasonCode": "overlap", "reason": "与已有平台重叠"}
        replies = [{"ok": True, "obj": decision}] * 3 + [{"ok": True, "obj": {"action": "skip"}}]
        placed = []
        def game(path, **kwargs):
            if path == "/box":
                return {"box": [] if placed else [{"name": "Hay Bale", "netId": 8, "slot": 2}], "holding": [{"player": 1, "piece": "Hay Bale"}] if placed else []}
            if path.startswith("/place?"):
                placed.append(path)
            return failure
        with patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "level_view", return_value={}), patch.object(arena, "game", side_effect=game), patch.object(arena, "set_player"), patch.object(arena, "log_event"), patch.object(arena, "capture_rules"), patch.object(arena, "request_decision", return_value="retry"), patch.object(arena, "ask_model", side_effect=replies) as model:
            arena.place_or_skip(contestant, {"box": [{"name": "Hay Bale"}]}, {})
        payloads = [json.loads(call.args[2]) for call in model.call_args_list]
        self.assertNotIn("placementFeedback", payloads[0])
        self.assertEqual(payloads[1]["placementFeedback"][0]["snapped"], [-14, -4])
        self.assertEqual(payloads[1]["placementFeedback"][0]["reason"], "与已有平台重叠")
        self.assertEqual(payloads[1]["heldPiece"], "Hay Bale")
        self.assertEqual(len(payloads[3]["placementFeedback"]), 3)
        self.assertEqual(payloads[1]["box"], [])
        self.assertIn("netId=8", placed[0])
        self.assertIn("piece=Hay%20Bale", placed[0])
        self.assertNotIn("netId", placed[1])
        self.assertTrue(model.call_args.args[4]({"action": "place", "piece": "Hay Bale", "x": 1, "y": 2}))

    def test_native_scoreboard_waits_for_animation_and_never_awards_again(self):
        state = {"overlay": {"id": "test-round-2", "ranking": [{"player": 1, "rank": 1}]},
                 "contestants": [{"player": 1, "name": "蛇爷", "score": 5, "roundScore": 3}]}
        responses = [{"ok": True, "active": True}, {"ok": True, "active": True}, {"ok": True, "active": False}]
        with patch.object(arena, "STATE", state), patch.object(arena, "game", side_effect=responses) as request, patch.object(arena, "push_hud"), patch.object(arena, "dismiss_native_scoreboard") as hide, patch.object(arena.time, "sleep") as sleep:
            arena.show_round_result(2)
        self.assertEqual(state["overlay"]["presentation"], "native")
        self.assertEqual([c.args[0] for c in request.call_args_list], ["/scoreboard/show", "/scoreboard", "/scoreboard"])
        self.assertEqual(request.call_args_list[0].kwargs["body"]["players"][0]["roundScore"], 3)
        hide.assert_called_once()
        sleep.assert_called_once_with(.2)

    def test_lost_round_transition_response_does_not_replay_the_round(self):
        replies = [ConnectionResetError(10054, "connection reset"), {"phase": "PLACE"}]
        with patch.object(arena, "game", side_effect=replies) as request, patch.object(arena, "log_event"):
            result = arena.advance_round()
        self.assertTrue(result["ackRecovered"])
        self.assertEqual([c.args[0] for c in request.call_args_list], ["/round/next", "/state"])

    def test_old_placement_error_does_not_invent_a_collision_reason(self):
        result = arena.placement_feedback({"piece": "Hay Bale", "x": 1, "y": 2}, {"ok": False, "error": "cannot place. Piece still in hand"})
        self.assertIsNone(result["snapped"])
        self.assertEqual(result["reasonCode"], "placement_rejected")
        self.assertNotIn("重叠", result["reason"])
        self.assertEqual(result["heldPiece"], "Hay Bale")

    def test_export_allowlist_and_redaction(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "config.json").write_text('{"apiKey":"test-secret-value"}')
            Path(folder, "model.jsonl").write_text('{"text":"test-secret-value"}\n{"incomplete":', encoding="utf-8")
            with patch.object(arena, "LOG_DIR", folder), patch.object(arena, "CFG", {"contestants": [{"apiKey": "test-secret-value"}]}), patch.object(arena, "STATE", {"events": ["test-secret-value"]}), patch.object(arena, "SHOT_CACHE", {"png": None}):
                archive = zipfile.ZipFile(io.BytesIO(arena.export_materials()))
            self.assertNotIn("config.json", archive.namelist())
            for name in archive.namelist():
                self.assertNotIn(b"test-secret-value", archive.read(name))
            self.assertEqual(len(archive.read("model.jsonl").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
