import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch
from contextlib import ExitStack

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import orchestrator as arena
import presentation


class PartyPolishTests(unittest.TestCase):
    def test_all_items_are_claimed_before_any_item_is_placed_and_plans_are_not_requested_twice(self):
        specs = [dict(id=str(p), player=p, name="选手%d" % p, provider="openai", apiKey="test") for p in range(1, 5)]
        box = {"box": [{"name": "Block", "netId": p, "slot": p - 1} for p in range(1, 5)], "holding": []}
        events = []
        def game(path, **kw):
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(path)
            q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            if parsed.path == "/box": return box
            if parsed.path == "/placement/hints": return {"ok": True, "candidates": []}
            if parsed.path == "/placement/check": return {"ok": True, "checked": True, "canPlace": True}
            if parsed.path == "/box/select":
                n, player = int(q["netId"]), int(q["player"])
                item = next(i for i in box["box"] if i["netId"] == n)
                box["box"].remove(item)
                box["holding"].append({"player": player, "piece": item["name"]})
                events.append(("pick", player, n))
                return {"ok": True}
            if parsed.path == "/place":
                self.assertEqual(len([e for e in events if e[0] == "pick"]), 4)
                events.append(("place", int(q["player"])))
                return {"ok": True, "pos": [float(q["x"]), float(q["y"])]}
            return {"ok": True}
        def model(spec, *args):
            return {"ok": True, "obj": {"action": "place", "piece": "Block", "netId": spec["player"], "x": spec["player"] * 3, "y": 2, "rot": 0}}
        with ExitStack() as stack:
            for name, value in dict(KICKED=set(), FORFEIT=set(), LOG_DIR=None, MEMORY={}, ROUND_PLACED=[]).items():
                stack.enter_context(patch.object(arena, name, value))
            stack.enter_context(patch.object(arena, "game", side_effect=game))
            stack.enter_context(patch.object(arena, "current_map", return_value={}))
            stack.enter_context(patch.object(arena, "level_view", return_value={}))
            for name in ("set_player", "log_event", "push_hud"):
                stack.enter_context(patch.object(arena, name))
            ask = stack.enter_context(patch.object(arena, "ask_model", side_effect=model))
            plans = [(spec, arena.place_or_skip(spec, box, {}, prepare_only=True)) for spec in specs]
            self.assertTrue(all(plan for _, plan in plans))
            self.assertEqual(len(events), 4)
            for spec, plan in plans:
                arena.place_or_skip(spec, box, {}, prepared=plan, presentation_active=True)
            self.assertEqual(ask.call_count, 4)
        self.assertEqual([e[0] for e in events], ["pick"] * 4 + ["place"] * 4)
        self.assertEqual(len({e[2] for e in events[:4]}), 4)

    def test_disabled_extra_chat_keeps_action_expression_without_spawning_requests(self):
        actor = {"player": 1, "name": "测试"}
        state = {"matchId": "m", "round": 1, "chat": []}
        with patch.object(arena, "CFG", {"match": {}, "contestants": []}), patch.object(arena, "STATE", state), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "KICKED", set()), patch.object(arena.threading, "Thread") as worker:
            arena.schedule_banter(actor, "行动前", opening={"say": "这次稳了", "emoji": "happy"})
            arena.schedule_banter(actor, "挑战结束", result={"result": "dead"})
            worker.assert_not_called()
            self.assertEqual(len(state["chat"]), 1)
            self.assertEqual(state["chat"][0]["text"], "这次稳了")

    def test_stakes_never_promises_that_reaching_goal_will_win(self):
        seats = [{"player": 1, "name": "甲"}, {"player": 2, "name": "乙"}]
        self.assertIn("还差 2 分", presentation.stakes(1, {1: 13, 2: 8}, seats, 15, 3, 3))
        text = presentation.stakes(2, {1: 13, 2: 8}, seats, 15, 3, 3)
        self.assertIn("最后一轮", text)
        self.assertIn("落后领跑者 5 分", text)
        self.assertNotIn("到旗就赢", text)
        self.assertNotIn("第一次", presentation.stakes(2, {1: 0, 2: 0}, seats, 15, 1, 3, goal_already=True))

    def test_all_zero_scores_are_presented_as_a_tie(self):
        seats = [{"player": 1, "name": "甲"}, {"player": 2, "name": "乙"}]
        self.assertIn("平局", presentation.result_caption({1: 0, 2: 0}, seats))
        self.assertIn("冠军 · 乙", presentation.result_caption({1: 0, 2: 3}, seats))

    def test_progress_is_derived_from_closest_measured_position_not_last_death_point(self):
        previous = {"result": "dead", "samples": [[0, 0, 0], [1, 5, 0], [2, 0, -30]]}
        current = {"result": "dead", "samples": [[0, 0, 0], [1, 8, 0], [2, 0, -40]]}
        goal = {"x": 10, "y": 0}
        self.assertEqual(presentation.retry_review(previous, goal)["closestDistanceToGoal"], 5)
        self.assertIn("近了 3 格", presentation.progress_caption("甲", previous, current, goal))
        self.assertNotIn("killer", presentation.retry_review(current, goal))

    def test_invalid_chat_flag_is_rejected_before_any_configuration_mutation(self):
        with patch.object(arena, "CFG", {"match": {"rounds": 3}}):
            with self.assertRaises(ValueError):
                arena.merge_config({"match": {"rounds": 1, "banterEnabled": "false"}})
            self.assertEqual(arena.CFG["match"], {"rounds": 3})

    def test_human_retry_keeps_selection_stage_without_placing_early(self):
        spec = dict(id="one", player=1, name="测试", provider="openai", apiKey="test")
        box = {"box": [{"name": "Block", "netId": 9, "slot": 0}], "holding": []}
        def game(path, **kwargs):
            if path == "/box": return box
            if path.startswith("/placement/hints"): return {"ok": True, "candidates": []}
            if path.startswith("/placement/check"):
                return {"ok": False, "checked": True, "canPlace": False, "feedback": {"reason": "与平台重叠", "reasonCode": "overlap"}}
            self.assertFalse(path.startswith("/place?"), path)
            return {"ok": True}
        replies = [{"ok": True, "obj": {"action": "place", "piece": "Block", "x": 1, "y": 2}}] * 3 + [{"ok": True, "obj": {"action": "skip"}}]
        original = arena.place_or_skip
        with ExitStack() as stack:
            for name, value in dict(KICKED=set(), FORFEIT=set(), LOG_DIR=None, MEMORY={}).items():
                stack.enter_context(patch.object(arena, name, value))
            stack.enter_context(patch.object(arena, "game", side_effect=game))
            stack.enter_context(patch.object(arena, "current_map", return_value={}))
            stack.enter_context(patch.object(arena, "level_view", return_value={}))
            stack.enter_context(patch.object(arena, "ask_model", side_effect=replies))
            for name in ("set_player", "log_event", "capture_rules"):
                stack.enter_context(patch.object(arena, name))
            stack.enter_context(patch.object(arena, "request_decision", return_value="retry"))
            method = stack.enter_context(patch.object(arena, "place_or_skip", wraps=original))
            arena.place_or_skip(spec, box, {}, prepare_only=True)
            self.assertEqual(method.call_count, 2)
            self.assertTrue(method.call_args.kwargs["prepare_only"])

    def test_short_deepseek_chat_does_not_inherit_game_thinking_or_mutate_it(self):
        spec = {"model": "deepseek-flash", "thinking": {"type": "enabled"}, "reasoning_effort": "high"}
        with patch.object(arena.brain, "converse", return_value={}) as model:
            arena.banter.reply(spec, {}, model)
        self.assertEqual(model.call_args.args[0]["thinking"], {"type": "disabled"})
        self.assertEqual(spec["thinking"], {"type": "enabled"})


if __name__ == "__main__":
    unittest.main()
