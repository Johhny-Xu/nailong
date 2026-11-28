import json
from pathlib import Path
import sys
import unittest
import copy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tournament"))
import jev_controller as control
import jev_skills as motor


def scene():
    mp = {"terrain": [{"x": 0, "y": -1, "w": 10, "h": 1, "isTrigger": False, "collisionTags": "Solid"}],
          "pieces": [{"name": "step", "geometry": {"colliders": [
              {"bounds": [2, -.5, 3, .5], "trigger": False, "collisionTags": "Solid"},
              {"bounds": [-1, -.5, 1, 3], "trigger": True, "collisionTags": "Hazard"}]}}]}
    return motor.Scene(mp, control.route_plan({"waypoints": [[1, 0], [4, 2], [10, 0]]}, [10, 0]))


class SceneTests(unittest.TestCase):
    def test_arrival_above_flag_offers_braking_instead_of_only_forward_jump(self):
        world=scene()
        state=world.observe({'position':[9,3],'velocity':[12,4],'onGround':False,'jumpHeld':True},[])
        self.assertTrue(state['goalApproach']['needsBrakingNearGoal'])
        self.assertEqual(state['goalApproach']['countersteerDirection'],'left')
        self.assertEqual(motor.candidates(state)['left_brake'].steps,(('left_walk',.1),))
        far=world.observe({'position':[0,3],'velocity':[12,4],'onGround':False,'jumpHeld':True},[])
        self.assertFalse(far['goalApproach']['needsBrakingNearGoal'])
    def test_fresh_snapshot_moves_platform_without_rewinding_route(self):
        world=scene();world.index=1
        changed=copy.deepcopy(world.mp)
        changed['pieces'][0]['geometry']['colliders'][0]['bounds']=[5,-.5,6,.5]
        world.update_map(changed)
        state=world.observe({'position':[0,0],'velocity':[0,0],'onGround':True},[])
        self.assertEqual(world.index,1)
        self.assertEqual(state['directions']['right']['obstacle']['distanceFromCenter'],5)
        with self.assertRaises(control.ControlError):world.update_map({'pieces':[]})

    def test_native_effect_directions_and_polygon_are_not_guessed_from_rotation(self):
        mp={'pieces':[{'name':'fan','x':4,'y':2,'rot':90,'effects':[
            {'kind':'wind','direction':[-1,0],'originOffset':[0,0],'area':[0,-1,0,1,-10,1,-10,-1]}]}]}
        inside=motor.mechanisms(mp,[0,2])[0]
        outside=motor.mechanisms(mp,[5,2])[0]
        boundary=motor.mechanisms(mp,[4,2])[0]
        self.assertEqual(inside['direction'],[-1,0])
        self.assertTrue(inside['centerInsideConfiguredArea'])
        self.assertTrue(boundary['centerInsideConfiguredArea'])
        self.assertFalse(outside['centerInsideConfiguredArea'])
        self.assertNotIn('forceActive',inside)
    def test_ground_support_calibrates_feet_and_reports_real_step_height(self):
        state = scene().observe({"position": [0, 0], "velocity": [0, 0], "onGround": True}, [])
        self.assertEqual(state["directions"]["right"]["obstacle"], {"distanceFromCenter": 2, "topAboveFeet": 1, "source": "step"})
        self.assertTrue(state["directions"]["right"]["raisedObstacleSoon"])
        self.assertEqual(state["directions"]["right"]["supportEdgeDistance"], 5)
        self.assertFalse(state["directions"]["left"]["raisedObstacleSoon"])

    def test_airborne_observation_does_not_invent_ground_edge(self):
        state = scene().observe({"position": [0, 3], "velocity": [1, -2], "onGround": False}, [])
        self.assertIsNone(state["directions"]["right"]["supportEdgeDistance"])
        self.assertEqual(state["runner"]["phase"], "falling")

    def test_edge_deadline_uses_actual_speed_not_maximum_sprint_speed(self):
        world = scene()
        standing = world.observe({"position": [3.5, 0], "velocity": [0, 0], "onGround": True}, [])
        moving = world.observe({"position": [3.5, 0], "velocity": [12, 0], "onGround": True}, [])
        self.assertFalse(standing["directions"]["right"]["jumpDeadlineNow"])
        self.assertTrue(moving["directions"]["right"]["jumpDeadlineNow"])

    def test_transit_waypoint_can_be_passed_above_without_reversing(self):
        world = scene()
        world.index = 1
        self.assertEqual(world.target([5, 4]), [10, 0])
        world.index = 1
        self.assertEqual(world.target([5, 0]), [4, 2])  # below the desired route, not passed

    def test_jump_rearm_is_part_of_chosen_skill_and_no_ground_takeoff_midair(self):
        state = scene().observe({"position": [0, 0], "velocity": [0, 0], "onGround": True, "jumpHeld": True}, [])
        self.assertEqual(motor.candidates(state)["right_takeoff"].steps, (("neutral", .08),)+(("right_jump", .1),)*4)
        state["runner"].update(onGround=False, velocity=[2, 3])
        options = motor.candidates(state)
        self.assertNotIn("right_takeoff", options)
        self.assertIn("right_hold_rising", options)

    def test_first_transit_waypoint_also_advances_after_an_overhead_jump(self):
        world = scene()
        world.target([-2, 0])
        self.assertEqual(world.target([2, 3]), [4, 2])

    def test_runup_timing_responds_to_relative_obstacle_distance(self):
        near = scene().observe({"position": [0, 0], "velocity": [0, 0], "onGround": True}, [])
        far = scene().observe({"position": [-2, 0], "velocity": [0, 0], "onGround": True}, [])
        short = motor.candidates(near)["right_runup_jump"].steps[0][1]
        longer = motor.candidates(far)["right_runup_jump"].steps[0][1]
        self.assertGreater(longer, short)
        self.assertLessEqual(longer, .4)

    def test_dynamic_reply_cannot_escape_observation_candidates(self):
        reply = {"answers": {"next_action": {"type": "choice", "choice": "right_takeoff", "confidence": .8,
                                               "probabilities": {"right_takeoff": .9, "wait_release": .1}}}}
        self.assertEqual(control.parse_choice(reply, {"right_takeoff", "wait_release"})["action"], "right_takeoff")
        with self.assertRaises(control.ControlError): control.parse_choice(reply)
        with self.assertRaises(control.ControlError): control.parse_choice(reply, {"wait_release"})


class SkillLoopTests(unittest.TestCase):
    def test_landing_ends_selected_skill_then_asks_model_again(self):
        records = []
        class Game:
            count = 0
            def __call__(self, path, body=None):
                if path == "/control/input": self.count += 1
                if self.count == 3: return {"finished": True, "result": {"ok": True, "result": "goal"}}
                return {"session": "s", "sequence": self.count+1, "waiting": True,
                        "observation": {"position": [self.count, 0], "velocity": [1, 0], "onGround": self.count != 1}}
        class Selector:
            calls = 0
            def choose_options(self, *args):
                self.calls += 1
                return {"action": "right_takeoff" if self.calls == 1 else "wait_release"}
        selector = Selector()
        motor.run_attempt(Game(), selector, control.Settings(), 1, {}, control.route_plan({}, [10, 0]), record=records.append)
        self.assertEqual(selector.calls, 2)
        self.assertEqual([r["action"] for r in records if r["kind"] == "input"], ["right_jump", "right_jump", "neutral"])
        self.assertEqual(next(r["reason"] for r in records if r["kind"] == "skillEnd"), "landed")

    def test_model_chosen_rearm_substeps_use_one_attempt_and_one_model_call(self):
        calls, records = [], []
        class Game:
            count = 0
            def __call__(self, path, body=None):
                calls.append((path, body))
                if path == "/control/input": self.count += 1
                if self.count == 2:
                    return {"session": "s", "finished": True, "result": {"ok": True, "result": "goal", "attempt": 1}}
                return {"session": "s", "sequence": self.count+1, "waiting": True,
                        "observation": {"position": [0, 0], "velocity": [0, 0], "onGround": True, "jumpHeld": True}}
        class Selector:
            calls = 0
            def choose_options(self, state, criteria, instructions, checkpoint):
                self.calls += 1
                return {"action": "right_takeoff"}
        selector = Selector()
        result = motor.run_attempt(Game(), selector, control.Settings(), 1, {}, control.route_plan({}, [10, 0]), record=records.append)
        self.assertEqual(result["attempt"], 1)
        self.assertEqual(selector.calls, 1)
        self.assertEqual([r[1]["action"] for r in calls if r[0] == "/control/input"], ["neutral", "right_jump"])
        self.assertEqual(sum(p == "/control/start" for p, _ in calls), 1)
        self.assertEqual(records[-1]["modelCalls"], 1)

    def test_rejected_skill_cancels_without_any_fallback_input(self):
        paths = []
        def game(path, body=None):
            paths.append(path)
            return {"session": "s", "sequence": 1, "waiting": True,
                    "observation": {"position": [0, 0], "velocity": [0, 0], "onGround": True}}
        class Selector:
            def choose_options(self, *args): raise control.ControlError("network", "连接失败")
        with self.assertRaises(control.ControlError):
            motor.run_attempt(game, Selector(), control.Settings(), 1, {}, control.route_plan({}, [10, 0]))
        self.assertNotIn("/control/input", paths)
        self.assertIn("/control/cancel?session=s", paths)


if __name__ == "__main__": unittest.main()
