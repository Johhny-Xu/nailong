import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import placement_guidance as guide
import orchestrator as arena


MAP = {"spawn": {"x": -24, "y": -6.07}, "goal": {"x": -4.89, "y": -1.53},
       "terrain": [{"x": -24.63, "y": -6.63, "w": 8.25, "h": .25, "isTrigger": False, "collisionTags": "Solid"}]}
WIND = {"kind": "wind", "direction": [0, 1], "directionLabel": "上", "originOffset": [0, .5], "length": 7}


class PlacementGuidanceTests(unittest.TestCase):
    def test_spawn_reference_is_not_the_platform_departure_edge(self):
        result = guide.context(MAP)
        self.assertAlmostEqual(result["spawnFront"]["x"], -20.505)
        self.assertNotEqual(result["spawnFront"]["x"], -24)
        self.assertEqual(guide.location(-32, -3.5, MAP)["region"], "出生点后方")
        self.assertEqual(guide.location(-4, 4, MAP)["goalSide"], "终点上方")

    def test_direction_of_progress_follows_the_map_instead_of_assuming_right(self):
        mp = dict(MAP, spawn={"x": 24, "y": -6}, goal={"x": 4, "y": -1})
        self.assertEqual(guide.context(mp)["forward"], "左")
        self.assertEqual(guide.location(32, -3, mp)["region"], "出生点后方")

    def test_upward_fan_above_flag_cannot_claim_to_lift_the_lower_approach(self):
        decision = {"piece": "UpBlower", "x": -4, "y": 4, "intent": "boost", "target": "goal_approach"}
        issues = guide.review(decision, {"snapped": [-4, 4], "effects": [WIND]}, MAP)
        self.assertIn("旗子上方", issues[0])
        self.assertIn("不要只改 plan", issues[0])
        self.assertEqual(guide.review(dict(decision, y=-5), {"snapped": [-4, -5], "effects": [WIND]}, MAP), [])
        self.assertEqual(decision["y"], 4, "The helper must never relocate the submitted action")

    def test_party_traps_and_future_setups_are_not_banned_by_the_boost_check(self):
        for intent in ("trap", "setup", None):
            self.assertEqual(guide.review({"x": -4, "y": 4, "intent": intent, "target": "goal_approach"}, {"effects": [WIND]}, MAP), [])
        self.assertEqual(guide.review({"x": 0, "y": 0, "intent": "boost", "target": "goal_approach"}, {"effects": []}, MAP), [])

    def test_audit_accepts_native_snapping_but_reports_angle_and_position_drift(self):
        action = {"x": -14, "y": -5, "rot": 270}
        preview = {"snapped": [-13.5, -5]}
        good = guide.audit(action, preview, {"pos": [-13.5, -5], "rot": -90})
        self.assertTrue(good["positionMatches"])
        self.assertTrue(good["angleMatches"])
        bad = guide.audit(action, preview, {"pos": [-24, -5], "rot": 0})
        self.assertFalse(bad["positionMatches"])
        self.assertFalse(bad["angleMatches"])

    def test_a_vertical_arrow_behind_spawn_does_not_cover_the_main_route(self):
        shot = {"kind":"projectile", "straight":True, "originOffset":[0,0], "direction":[0,1], "directionLabel":"上"}
        decision = {"x":-32,"y":-3.5,"intent":"trap","target":"main_route"}
        self.assertIn("不经过",guide.review(decision,{"effects":[shot]},MAP)[0])
        self.assertEqual(guide.review(dict(decision,target="spawn_back"),{"effects":[shot]},MAP),[])
        self.assertEqual(guide.review(dict(decision,intent="setup"),{"effects":[shot]},MAP),[])
        self.assertEqual(guide.review(decision,{"effects":[dict(shot,straight=False)]},MAP),[])
        self.assertTrue(guide.ray_hits([-32,-3.5],[1,0],guide.target_rect(MAP,"main_route")))
        self.assertFalse(guide.ray_hits([-32,-3.5],[-1,0],guide.target_rect(MAP,"main_route")))

    def test_effect_failure_is_returned_to_the_model_and_only_its_new_choice_is_selected(self):
        spec = {"id": "a", "name": "测试", "player": 1, "provider": "openai", "apiKey": "test"}
        box = {"box": [{"name": "UpBlower", "slot": 0, "netId": 12}], "holding": []}
        calls, prompts = [], []
        outputs = iter([{"action": "place", "piece": "UpBlower", "x": -4, "y": 4, "rot": 0, "intent": "boost", "target": "goal_approach"},
                        {"action": "place", "piece": "UpBlower", "x": -8, "y": -5, "rot": 0, "intent": "boost", "target": "goal_approach"}])
        def model(*args):
            prompts.append(json.loads(args[2]))
            return {"ok": True, "obj": next(outputs)}
        def game(path, **kwargs):
            import urllib.parse
            calls.append(path)
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
            if path == "/box": return box
            if path.startswith("/placement/hints"): return {"candidates": []}
            if path.startswith("/placement/check"):
                return {"ok": True, "checked": True, "canPlace": True, "snapped": [float(q['x']),float(q['y'])], "effects": [WIND]}
            return {"ok": True}
        with patch.multiple(arena, KICKED=set(), FORFEIT=set(), LOG_DIR=None), patch.object(arena, "game", side_effect=game), patch.object(arena, "ask_model", side_effect=model), patch.object(arena, "current_map", return_value=MAP), patch.object(arena, "level_view", return_value={}), patch.object(arena, "set_player"), patch.object(arena, "log_event"):
            chosen = arena.place_or_skip(spec, box, MAP, prepare_only=True)
        self.assertEqual(chosen["x"], -8)
        selected = [p for p in calls if p.startswith("/box/select")]
        self.assertEqual(len(selected), 1)
        self.assertIn("x=-8", selected[0])
        self.assertEqual(prompts[1]["placementFeedback"][-1]["reasonCode"], "effect_intent_mismatch")
        self.assertEqual(prompts[1]["placementFeedback"][-1]["effectReadback"]["effects"][0]["directionLabel"], "上")


if __name__ == "__main__": unittest.main()
