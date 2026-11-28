import copy
import io
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

from PIL import Image
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import actions
import banter
import orchestrator as arena
import visual_context


class VisualContextTests(unittest.TestCase):
    def test_annotations_keep_projection_size_and_dont_change_input(self):
        image = Image.new("RGB", (800, 450), "white"); buffer = io.BytesIO(); image.save(buffer, "PNG")
        png = buffer.getvalue()
        info = dict(left=-30, right=20, bottom=-20, top=15)
        proposal = dict(x=-10, y=-2, rot=0)
        preview = {"snapped": [-9.5, -2], "effects": [{"direction": [0, 1]}]}
        original = copy.deepcopy(preview)
        output = visual_context.annotate(png, info, {"spawn": {"x": -24, "y": -6}, "goal": {"x": 5, "y": 2}}, proposal, preview)
        self.assertEqual(Image.open(io.BytesIO(output)).size, (800, 450))
        self.assertNotEqual(output, png)
        self.assertEqual(preview, original)

    def test_evidence_preserves_uncertainty_and_real_speaker(self):
        facts = visual_context.evidence({"name": "甲"}, "尝试失败", result={"result": "stuck", "cause": "not moving", "attempt": 2},
                                        quotes=[{"name": "甲", "text": "这次稳了", "round": 1}], placed=[{"by": "乙", "piece": "风扇"}])
        self.assertEqual(facts[1]["result"], "stuck")
        self.assertEqual(next(f for f in facts if f["id"] == "quote1")["name"], "甲")
        self.assertNotIn("killer", json.dumps(facts))
        self.assertIn("不代表", facts[-1]["notice"])

    def test_untraceable_optional_text_is_dropped_but_emoji_is_kept(self):
        context = {"evidence": [{"id": "outcome"}]}
        obj = {"say": "都是乙的风扇害的", "emoji": "laugh", "basis": ["made-up"]}
        self.assertEqual(banter.grounded_message(obj, context)["text"], "")
        self.assertEqual(banter.grounded_message(obj, context)["emoji"], "laugh")
        obj.update(say="你刚才不是说稳了吗", basis=["outcome"])
        self.assertTrue(banter.grounded_message(obj, context)["text"])

    def test_banter_receives_scene_image_without_mutating_decision_thinking(self):
        spec = {"provider": "openai", "model": "GLM-custom", "baseUrl": "https://example.invalid", "thinking": {"type": "enabled"}}
        with patch.object(arena.brain, "converse", return_value={}) as model:
            banter.reply(spec, {"evidence": []}, model, image_png=b"PNG")
        self.assertEqual(model.call_args.kwargs["image_png"], b"PNG")
        self.assertEqual(model.call_args.args[0]["thinking"]["type"], "disabled")
        self.assertEqual(spec["thinking"]["type"], "enabled")


class VisualReviewTests(unittest.TestCase):
    def setUp(self):
        self.actor = dict(id="one", player=1, name="甲", provider="openai", apiKey="test", model="local", baseUrl="https://example.invalid")
        self.decision = dict(action="place", piece="Block", x=1, y=2, rot=0, candidateId="old", plan="补一块板")

    def review(self, reply):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for name, value in dict(TAPE=None, RECORDER=None, LOG_DIR=None).items(): stack.enter_context(patch.object(arena, name, value))
            for name in ("set_player", "push_hud", "gate", "add_usage", "log_event", "save_visual_evidence"):
                stack.enter_context(patch.object(arena, name))
            cleanup = stack.enter_context(patch.object(arena, "clear_placement_preview"))
            stack.enter_context(patch.object(arena, "evidence_view", return_value=b"image"))
            stack.enter_context(patch.object(arena.mind, "GATE", threading.Semaphore(2)))
            model = stack.enter_context(patch.object(arena.brain, "converse", return_value={"text": json.dumps(reply)}))
            result = arena.review_placement(self.actor, self.decision, {"checked": True, "canPlace": True}, [{"id": "new", "piece": "Block", "x": 6, "y": 3, "rot": 90}], "Block", {}, 0)
            cleanup.assert_called_once()
            return result

    def test_model_can_adjust_only_its_held_piece_and_transient_ids_are_removed(self):
        result = self.review({"verdict": "adjust", "reason": "这边更靠近路线", "replacement": {"candidateId": "new", "plan": "改到中段"}})
        self.assertEqual((result["piece"], result["x"], result["y"], result["rot"]), ("Block", 6, 3, 90))
        self.assertNotIn("candidateId", result)
        self.assertTrue(actions.placement(result, ["Block"], "Block"))

    def test_invalid_replacement_does_not_override_prechecked_action(self):
        self.assertIsNone(self.review({"verdict": "adjust", "replacement": {"x": "left", "y": 2}}))
        self.assertIsNone(self.review({"verdict": "uncertain", "reason": "看不清"}))

    def test_known_mismatch_without_safe_new_coordinate_requests_replanning(self):
        result = self.review({"verdict": "uncertain", "intentMatches": False, "reason": "计划在旗子旁，但预览在出生点"})
        self.assertTrue(result["_visualReplan"])
        self.assertIn("出生点", result["reason"])

    def test_stop_during_review_is_not_swallowed_and_preview_is_removed(self):
        with patch.object(arena, "TAPE", None), patch.object(arena, "RECORDER", None), patch.object(arena, "set_player"), patch.object(arena, "push_hud"), patch.object(arena, "evidence_view", side_effect=arena.MatchStopped()), patch.object(arena, "clear_placement_preview") as cleanup:
            with self.assertRaises(arena.MatchStopped):
                arena.review_placement(self.actor, self.decision, {}, [], "Block", {}, 0)
            cleanup.assert_called_once()

    def test_legacy_replay_does_not_make_visual_model_calls(self):
        from types import SimpleNamespace
        tape = SimpleNamespace(playing=True, cursor=0, data={"events": [{"kind": "placement"}]})
        with patch.object(arena, "TAPE", tape), patch.object(arena.brain, "converse") as model:
            self.assertIsNone(arena.review_placement(self.actor, self.decision, {}, [], "Block", {}, 0))
            model.assert_not_called()

    def test_adjustment_is_prechecked_again_and_original_action_is_never_placed(self):
        self.check_placement_flow(replan=False)

    def test_known_mismatch_is_given_back_to_main_model_without_placing_original(self):
        self.check_placement_flow(replan=True)

    def check_placement_flow(self, replan):
        from contextlib import ExitStack
        from urllib.parse import urlsplit, parse_qs
        calls = []
        box = {"box": [], "holding": [{"player": 1, "piece": "Block"}]}
        def game(path, **kwargs):
            calls.append(path)
            q = parse_qs(urlsplit(path).query)
            if path == "/box": return box
            if path.startswith("/placement/check"):
                return {"ok": True, "checked": True, "canPlace": True, "snapped": [float(q['x'][0]), float(q['y'][0])]}
            if path.startswith("/place?"):
                return {"ok": True, "pos": [float(q['x'][0]), float(q['y'][0])], "rot": float(q['rot'][0])}
            return {"ok": True}
        with ExitStack() as stack:
            for name, value in dict(KICKED=set(), FORFEIT=set(), LOG_DIR=None, MEMORY={}, ROUND_PLACED=[]).items(): stack.enter_context(patch.object(arena, name, value))
            for name in ("set_player", "push_hud", "log_event"):
                stack.enter_context(patch.object(arena, name))
            stack.enter_context(patch.object(arena, "game", side_effect=game))
            stack.enter_context(patch.object(arena, "current_map", return_value={}))
            stack.enter_context(patch.object(arena, "level_view", return_value={}))
            stack.enter_context(patch.object(arena, "placement_advice", return_value={"candidates": []}))
            stack.enter_context(patch.object(arena, "presentation_call", return_value={"ok": True}))
            review_result = {"_visualReplan": True, "reason": "计划在旗子旁，但预览在出生点"} if replan else dict(self.decision, x=6, y=3)
            review = stack.enter_context(patch.object(arena, "review_placement", return_value=review_result))
            model = stack.enter_context(patch.object(arena, "ask_model", return_value={"ok": True, "obj": dict(self.decision, x=6, y=3)}))
            stack.enter_context(patch.object(arena, "CFG", {"match": {"visualReviewEnabled": True}, "contestants": [self.actor]}))
            arena.place_or_skip(self.actor, box, {}, prepared=self.decision, presentation_active=True)
            review.assert_called_once()
            if replan:
                model.assert_called_once()
                payload = json.loads(model.call_args.args[2])
                self.assertEqual(payload["placementFeedback"][-1]["stage"], "visual")
                self.assertEqual(payload["placementFeedback"][-1]["reasonCode"], "visual_intent_mismatch")
            else:
                model.assert_not_called()
        prechecks = [c for c in calls if c.startswith('/placement/check')]
        placements = [c for c in calls if c.startswith('/place?')]
        self.assertEqual(len(prechecks), 2)
        self.assertEqual(len(placements), 1)
        self.assertIn('x=6', placements[0])
        self.assertIn('y=3', placements[0])


if __name__ == "__main__": unittest.main()
