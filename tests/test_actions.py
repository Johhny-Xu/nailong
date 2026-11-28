import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import actions
import mind
import orchestrator as arena


class ActionFeedbackTests(unittest.TestCase):
    def test_valid_json_with_wrong_piece_has_validation_kind_and_specific_repair(self):
        bad = {"action": "place", "piece": "Triple Block", "x": 1, "y": 2}
        good = {"action": "place", "piece": "L-Girder", "x": 1, "y": 2}
        replies = [{"text": json.dumps(bad), "prompt": 5, "completion": 2},
                   {"text": json.dumps(good), "prompt": 7, "completion": 3}]
        with patch.object(mind.brain, "converse", side_effect=replies) as model, patch.object(mind.time, "sleep"):
            result = mind.think({}, "", "current-state", validate=lambda obj: actions.placement(obj, ["L-Girder"], held="L-Girder"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["attemptHistory"][0]["kind"], "validation")
        self.assertEqual(result["attemptHistory"][0]["issues"][0]["code"], "held_piece_mismatch")
        repair = model.call_args_list[1].args[2]
        self.assertIn("Triple Block", repair)
        self.assertIn("L-Girder", repair)
        self.assertIn("previousReply", repair)
        self.assertNotIn("JSON 不合法", repair)
        self.assertEqual((result["prompt"], result["completion"], result["requests"]), (12, 5, 2))

    def test_syntax_failure_stays_parse_and_preserves_bad_reply(self):
        with patch.object(mind.brain, "converse", return_value={"text": '{"action":'}), patch.object(mind.time, "sleep"):
            result = mind.think({}, "", "", retries=1, validate=actions.run)
        self.assertEqual(result["kind"], "parse")
        self.assertEqual(result["attemptHistory"][0]["text"], '{"action":')

    def test_field_errors_name_the_step_and_bad_key(self):
        result = actions.run({"action": "run", "steps": [{"t": 0}, {"t": 0, "jump": 2, "fly": 1}]})
        self.assertFalse(result)
        self.assertEqual({i["code"] for i in result.issues}, {"time_order", "button_value", "unknown_key"})
        self.assertIn("steps[1].t", [i["field"] for i in result.issues])

    def test_numbers_are_finite_and_not_booleans_or_truncated_angles(self):
        for field, value in [("x", True), ("y", math.nan), ("x", math.inf), ("rot", .5), ("rot", "90")]:
            obj = {"action": "place", "piece": "Block", "x": 1, "y": 2, "rot": 0, field: value}
            self.assertFalse(actions.placement(obj, ["Block"]), (field, value))

    def test_candidate_binds_to_exact_item_and_position_without_mutating_reply(self):
        candidate = {"id": "offer_2", "piece": "Block", "x": 1.5, "y": 2, "rot": 90, "netId": 22}
        reply = {"action": "place", "candidateId": "offer_2", "plan": "搭路"}
        result = actions.placement(reply, ["Block"], candidates=[candidate])
        self.assertTrue(result)
        self.assertEqual(result.value["netId"], 22)
        self.assertNotIn("piece", reply)
        path = arena.placement_path(1, result.value, {"box": [{"name": "Block", "slot": 0, "netId": 21}, {"name": "Block", "slot": 3, "netId": 22}]})
        self.assertIn("netId=22", path)
        self.assertIn("slot=3", path)
        self.assertFalse(actions.placement({**reply, "x": 9}, ["Block"], candidates=[candidate]))
        self.assertFalse(actions.placement({"action": "place", "candidateId": "stale"}, ["Block"], candidates=[candidate]))

    def test_new_error_history_is_redacted_before_logging(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(arena, "LOG_DIR", folder), patch.object(arena, "CFG", {"contestants": [{"apiKey": "secret-feedback-test"}]}):
            arena.log_model("测试", "validation", {"error": "secret-feedback-test", "text": "secret-feedback-test", "attemptHistory": [{"text": "secret-feedback-test", "issues": [{"message": "secret-feedback-test"}]}]})
            self.assertNotIn("secret-feedback-test", Path(folder, "model.jsonl").read_text(encoding="utf-8"))

    def test_rejected_preview_does_not_claim_or_consume_a_piece(self):
        spec = {"id": "test", "player": 1, "name": "测试", "provider": "openai", "apiKey": "test-only"}
        box = {"box": [{"name": "Block", "netId": 9, "slot": 0}], "holding": []}
        requested = []
        def game(path, **kwargs):
            requested.append(path)
            if path == "/box": return box
            if path.startswith("/placement/hints"):
                return {"ok": True, "candidates": []}
            if path.startswith("/placement/check"):
                return {"ok": True, "checked": True, "canPlace": False, "feedback": {"error": "预检未通过", "reason": "与出生保护区重叠", "reasonCode": "overlap", "heldPiece": "Block", "snapped": [1, 2]}}
            if path.startswith("/place?"): raise AssertionError("preview rejection must not consume a piece")
            return {"ok": True}
        replies = [{"ok": True, "obj": {"action": "place", "piece": "Block", "x": 1, "y": 2}}, {"ok": True, "obj": {"action": "skip"}}]
        with patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "current_map", return_value={}), patch.object(arena, "level_view", return_value={}), patch.object(arena, "game", side_effect=game), patch.object(arena, "set_player"), patch.object(arena, "log_event"), patch.object(arena, "ask_model", side_effect=replies) as model:
            arena.place_or_skip(spec, box, {})
        second = json.loads(model.call_args_list[1].args[2])
        self.assertIsNone(second["heldPiece"])
        self.assertIsNone(second["placementFeedback"][0]["heldPiece"])
        self.assertEqual(second["placementFeedback"][0]["stage"], "preview")
        self.assertEqual(len(second["box"]), 1)

    def test_confirmation_timeout_is_not_reported_as_illegal_coordinates(self):
        result = arena.placement_feedback({"piece": "Bomb Mini", "x": 1, "y": 2}, {"ok": False, "error": "placement not confirmed by server"})
        self.assertEqual(result["reasonCode"], "confirmation_missing")
        self.assertIn("不等于位置非法", result["reason"])

    def test_completed_placement_with_lost_ack_does_not_ask_model_to_place_again(self):
        spec = {"id": "test", "player": 1, "name": "测试", "provider": "openai", "apiKey": "test-only"}
        box = {"box": [{"name": "Bomb Mini", "netId": 9, "slot": 0}]}
        def game(path, **kwargs):
            if path == "/box": return box
            if path == "/state": return {"phase": "PLAY"}
            if path.startswith("/placement/hints"): return {"ok": True, "candidates": []}
            if path.startswith("/placement/check"): return {"ok": True, "checked": True, "canPlace": True}
            return {"ok": False, "error": "placement not confirmed by server"}
        with patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "current_map", return_value={}), patch.object(arena, "level_view", return_value={}), patch.object(arena, "game", side_effect=game), patch.object(arena, "set_player"), patch.object(arena, "log_event"), patch.object(arena, "ask_model", return_value={"ok": True, "obj": {"action": "place", "piece": "Bomb Mini", "x": 1, "y": 2}}) as model:
            arena.place_or_skip(spec, box, {})
        model.assert_called_once()

    def test_uncertain_preview_defers_to_actual_game_instead_of_rejecting_action(self):
        spec = {"id": "test", "player": 1, "name": "测试", "provider": "openai", "apiKey": "test-only"}
        box = {"box": [{"name": "Block", "netId": 9, "slot": 0}]}
        calls = []
        def game(path, **kwargs):
            calls.append(path)
            if path == "/box": return box
            if path.startswith("/placement/hints"): return {"ok": True, "candidates": []}
            if path.startswith("/placement/check"): return {"ok": True, "checked": False, "canPlace": False, "note": "附着目标不唯一"}
            return {"ok": True, "pos": [1, 2]}
        with patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "MEMORY", {}), patch.object(arena, "current_map", return_value={}), patch.object(arena, "level_view", return_value={}), patch.object(arena, "game", side_effect=game), patch.object(arena, "set_player"), patch.object(arena, "remember_place"), patch.object(arena, "log_event"), patch.object(arena, "ask_model", return_value={"ok": True, "obj": {"action": "place", "piece": "Block", "x": 1, "y": 2}}) as model:
            arena.place_or_skip(spec, box, {})
        self.assertEqual(sum(p.startswith("/place?") for p in calls), 1)
        model.assert_called_once()


if __name__ == "__main__":
    unittest.main()
