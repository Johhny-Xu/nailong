import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import banter
import orchestrator as arena


class BanterTests(unittest.TestCase):
    def test_emoji_only_is_free_expression_without_a_reply_or_dialogue_slot(self):
        actor = {"player": 1, "name": "蛇爷"}
        state = {"matchId": "match", "round": 1, "chat": []}
        rate = dict(matchId="match", round=1, count=2, next=9999999999)
        with patch.object(arena, "STATE", state), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()), patch.object(arena, "LOG_DIR", None), patch.object(arena, "CHAT_RATE", rate), patch.object(arena.brain, "converse") as model:
            arena.schedule_banter(actor, "行动前", opening={"emoji": "thinking"})
            self.assertEqual(state["chat"][0]["emoji"], "thinking")
            self.assertEqual(state["chat"][0]["to"], 0)
            self.assertEqual(rate["count"], 2)
            model.assert_not_called()

    def setUp(self):
        self.actor = dict(player=1, id="one", name="蛇爷", provider="openai", apiKey="test-key-one", persona="爱嘴硬")
        self.peer = dict(player=2, id="two", name="熊猫", provider="openai", apiKey="test-key-two", persona="损友")
        self.state = {"matchId": "match", "round": 1, "chat": [], "contestants": [], "chatUsage": {"prompt": 0, "completion": 0, "calls": 0, "ms": 0}}

    def test_bad_optional_chatter_is_ignored_instead_of_breaking_actions(self):
        for value in (None, {}, {"say": [], "emoji": {}}, {"emoji": ["laugh"], "to": True}):
            result = banter.message(value)
            self.assertEqual(result, {"text": "", "emoji": "", "to": 0})
        self.assertEqual(banter.message({"emoji": "😂"})["emoji"], "laugh")
        self.assertLessEqual(len(banter.message({"say": "哈" * 80})["text"]), 24)

    def test_supplied_reaction_names_and_existing_aliases_both_work(self):
        for key in list(banter.REACTIONS) + list(banter.EMOJI):
            self.assertEqual(banter.message({"emoji": key})["emoji"], key)
        self.assertEqual(banter.message({"emoji": "not-an-asset"})["emoji"], "")

    def test_reply_runs_after_action_returns_and_stays_one_exchange(self):
        workers = []
        def thread(*, target, **kwargs):
            return SimpleNamespace(start=lambda: workers.append(target))
        response = {"text": '{"say":"先别吹，跳过去再说。","emoji":"laugh","name":"冒名"}', "prompt": 11, "completion": 7, "ms": 20}
        with patch.object(arena, "STATE", self.state), patch.object(arena, "CFG", {"contestants": [self.actor, self.peer], "match": {"banterEnabled": True}}), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()), patch.object(arena, "CHAT_BUSY", threading.Lock()), patch.object(arena, "CHAT_RATE", dict(matchId="", round=0, count=0, next=0)), patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena.threading, "Thread", side_effect=thread), patch.object(arena.brain, "converse", return_value=response) as model:
            arena.schedule_banter(self.actor, "行动前", opening={"say": "这回我闭眼过。", "emoji": "smug", "to": 2})
            model.assert_not_called()
            self.assertEqual(len(self.state["chat"]), 1)
            workers[0]()
            self.assertEqual(len(self.state["chat"]), 2)
            self.assertEqual([c["name"] for c in self.state["chat"]], ["蛇爷", "熊猫"])
            self.assertEqual([c["to"] for c in self.state["chat"]], [2, 1])
            self.assertIn("这回我闭眼过", model.call_args.args[2])
            arena.schedule_banter(self.actor, "行动前", opening={"emoji": "laugh"})
            self.assertEqual(len(workers), 1)
            self.assertEqual(self.state["chatUsage"]["calls"], 1)

    def test_late_chat_cannot_appear_in_next_round_or_match(self):
        with patch.object(arena, "STATE", self.state), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()), patch.object(arena, "LOG_DIR", None):
            for match_id, rnd in [("previous", 1), ("match", 0), ("match", 2)]:
                self.assertFalse(arena.emit_chat(self.actor, {"text": "迟到", "emoji": "laugh"}, 2, match_id, rnd))
            self.assertEqual(self.state["chat"], [])

    def test_auth_failure_in_chat_does_not_request_human_decision(self):
        workers = []
        with patch.object(arena, "STATE", self.state), patch.object(arena, "CFG", {"contestants": [self.actor, self.peer], "match": {"banterEnabled": True}}), patch.object(arena, "RUNNING", True), patch.object(arena, "STOP", threading.Event()), patch.object(arena, "PAUSE", threading.Event()), patch.object(arena, "CHAT_BUSY", threading.Lock()), patch.object(arena, "CHAT_RATE", dict(matchId="", round=0, count=0, next=0)), patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "LOG_DIR", None), patch.object(arena.threading, "Thread", side_effect=lambda target, **kw: SimpleNamespace(start=lambda: workers.append(target))), patch.object(arena.brain, "converse", side_effect=arena.brain.ModelError("auth", "401")), patch.object(arena, "request_decision") as decision:
            arena.schedule_banter(self.actor, "挑战结束", result={"result": "dead", "cause": "Falling", "attempt": 3})
            workers[0]()
            decision.assert_not_called()
            self.assertEqual(self.state["chat"], [])
            self.assertFalse(arena.CHAT_BUSY.locked())

    def test_secrets_are_removed_before_trimming_a_chat_line(self):
        with patch.object(arena, "CFG", {"contestants": [self.actor]}):
            result = banter.message({"say": "哈" * 18 + "test-key-one", "emoji": "smug"}, arena.public_text)
        self.assertNotIn("test-key", result["text"])


if __name__ == "__main__":
    unittest.main()
