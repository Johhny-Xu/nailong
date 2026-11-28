"""Unit tests for simultaneous multi-AI and human+AI co-play mode."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import actions
import coplay
import orchestrator as arena


class CoplayConfigAndValidationTests(unittest.TestCase):
    def sample_cfg(self):
        return {
            "match": {"rounds": 3, "attemptsPerRound": 3, "winScore": 15, "level": "FARM", "playMode": "simultaneous"},
            "contestants": [
                {"id": "p1", "name": "玩家1", "player": 1, "provider": "human", "model": "键鼠 / 手柄", "character": "SNAKE", "color": "#4ade80", "persona": "", "baseUrl": "", "apiKey": ""},
                {"id": "p2", "name": "GLM", "player": 2, "provider": "fake", "model": "smart-bot", "character": "PANDA", "color": "#fb923c", "persona": "稳一点", "baseUrl": "", "apiKey": ""},
                {"id": "p3", "name": "kimi", "player": 3, "provider": "off", "model": "", "character": "ROBOT", "color": "#60a5fa", "persona": "", "baseUrl": "", "apiKey": ""},
                {"id": "p4", "name": "doubao", "player": 4, "provider": "openai", "model": "gpt-4o-mini", "character": "HORSE", "color": "#f472b6", "persona": "冲刺", "baseUrl": "", "apiKey": "sk-test-key"},
            ],
        }

    def test_active_roster_skips_off_seats_and_renumbers_sequentially(self):
        roster = coplay.active_roster(self.sample_cfg())
        self.assertEqual([c["id"] for c in roster], ["p1", "p2", "p4"])
        self.assertEqual([c["player"] for c in roster], [1, 2, 3])
        self.assertEqual([c["seat"] for c in roster], [1, 2, 4])

    def test_reset_url_includes_coplay_params_humans_and_needs_plan(self):
        with patch.object(arena, "CFG", self.sample_cfg()), patch.object(arena, "TAPE", None):
            url = arena.reset_url()
            self.assertIn("playMode=simultaneous", url)
            self.assertIn("players=3", url)
            self.assertIn("humans=1", url)
            self.assertIn("needsPlan=1", url)
            self.assertIn("animals=SNAKE%2CPANDA%2CHORSE", url)

    def test_reset_url_sets_no_needs_plan_when_only_local_ai_and_human(self):
        cfg = self.sample_cfg()
        cfg["contestants"][3]["provider"] = "fake"
        cfg["contestants"][3]["apiKey"] = ""
        with patch.object(arena, "CFG", cfg), patch.object(arena, "TAPE", None):
            url = arena.reset_url()
            self.assertIn("playMode=simultaneous", url)
            self.assertIn("humans=1", url)
            self.assertNotIn("needsPlan=1", url)

    def test_merge_config_validates_play_mode_min_players_and_human_compatibility(self):
        cfg = self.sample_cfg()
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(arena, "CFG", copy.deepcopy(cfg)), \
             patch.object(arena, "CFG_PATH", str(Path(folder) / "config.json")), \
             patch.object(arena, "reload_config"):
            with self.assertRaises(ValueError):
                arena.merge_config({"match": {"playMode": "bogus"}})
            with self.assertRaises(ValueError):
                arena.merge_config({"match": {"playMode": "turn_based"}, "contestants": [{"id": "p1", "provider": "human"}]})
            with self.assertRaises(ValueError):
                arena.merge_config({"contestants": [{"id": "p2", "provider": "off"}, {"id": "p4", "provider": "off"}]})

            arena.merge_config({"match": {"playMode": "simultaneous"}, "contestants": [{"id": "p3", "provider": "fake"}]})
            saved = json.loads(Path(arena.CFG_PATH).read_text(encoding="utf-8"))
            self.assertEqual(saved["match"]["playMode"], "simultaneous")
            self.assertEqual(saved["contestants"][2]["provider"], "fake")

    def test_presets_switch_between_human_ai_multi_ai_and_turn_based(self):
        base = self.sample_cfg()
        multi = coplay.apply_preset(base, "multi_ai")
        self.assertEqual(multi["match"]["playMode"], "simultaneous")
        self.assertTrue(all(c["provider"] not in ("human", "off") for c in multi["contestants"]))

        human_ai = coplay.apply_preset(multi, "human_ai")
        self.assertEqual(human_ai["match"]["playMode"], "simultaneous")
        self.assertEqual(human_ai["contestants"][0]["provider"], "human")
        self.assertTrue(all(c["provider"] not in ("human", "off") for c in human_ai["contestants"][1:]))

        turn = coplay.apply_preset(human_ai, "turn_based")
        self.assertEqual(turn["match"]["playMode"], "turn_based")
        self.assertTrue(all(c["provider"] not in ("human", "off") for c in turn["contestants"]))

    def test_sim_run_validation_accepts_waypoints_or_steps_and_rejects_bad_input(self):
        ok_wp = actions.sim_run({"action": "run", "waypoints": [[-10, -2], [2, 1.5]], "style": "aggressive", "plan": "直接冲"})
        self.assertTrue(ok_wp)
        self.assertEqual(ok_wp.value["style"], "aggressive")

        ok_steps = actions.sim_run({"action": "run", "steps": [{"t": 0, "right": 1, "sprint": 1}, {"t": 0.4, "jump": 1}]})
        self.assertTrue(ok_steps)

        bad_empty = actions.sim_run({"action": "run"})
        self.assertFalse(bad_empty)

        bad_style = actions.sim_run({"action": "run", "waypoints": [[0, 0]], "style": "fly"})
        self.assertFalse(bad_style)

        bad_wp = actions.sim_run({"action": "run", "waypoints": [["not-a-num", 0]]})
        self.assertFalse(bad_wp)

    def test_choose_local_candidate_respects_claimed_net_ids(self):
        box = [
            {"slot": 0, "netId": 101, "name": "5-Block"},
            {"slot": 1, "netId": 102, "name": "Spikes"},
        ]
        cands = [
            {"id": "c1", "piece": "5-Block", "netId": 101, "x": -10, "y": -4, "rot": 0},
            {"id": "c2", "piece": "Spikes", "netId": 102, "x": -4, "y": -3, "rot": 0},
        ]
        mp = {"spawn": {"x": -20, "y": -5}, "goal": {"x": 10, "y": 2}}
        pick = coplay.choose_local_candidate({"player": 2}, cands, box, mp, claimed_net_ids={101}, rnd=2)
        self.assertIsNotNone(pick)
        self.assertEqual(pick["netId"], 102)
        self.assertEqual(pick["piece"], "Spikes")


class SimultaneousRoundFlowTests(unittest.TestCase):
    def test_human_plus_llm_and_local_ai_round_end_to_end(self):
        cfg = {
            "match": {"rounds": 3, "attemptsPerRound": 3, "winScore": 15, "level": "FARM", "playMode": "simultaneous"},
            "contestants": [
                {"id": "p1", "name": "玩家1", "player": 1, "provider": "human", "model": "", "character": "SNAKE", "color": "#4ade80", "persona": "", "baseUrl": "", "apiKey": ""},
                {"id": "p2", "name": "本地AI", "player": 2, "provider": "fake", "model": "smart-bot", "character": "PANDA", "color": "#fb923c", "persona": "稳", "baseUrl": "", "apiKey": ""},
                {"id": "p3", "name": "云端AI", "player": 3, "provider": "openai", "model": "gpt-4o-mini", "character": "ROBOT", "color": "#60a5fa", "persona": "冲", "baseUrl": "", "apiKey": "sk-real"},
            ],
        }
        roster = coplay.active_roster(cfg)
        state = {
            "phase": "PLACE",
            "box_open": True,
            "held": {},
            "placed": {1: False, 2: False, 3: False},
            "sim_waiting": True,
            "sim_started": False,
            "sim_polls": 0,
            "scores": [0, 0, 0],
            "sim_plans_submitted": None,
        }

        def fake_game(path, method="GET", body=None, timeout=30):
            if path == "/state":
                if state["phase"] == "PLACE" and all(state["placed"].values()):
                    state["phase"] = "PLAY"
                if state["phase"] == "PLAY" and state["sim_started"] and state["sim_polls"] >= 2:
                    state["phase"] = "PLACE"
                    state["scores"] = [3, 0, 2]
                return {
                    "phase": state["phase"],
                    "scores": list(state["scores"]),
                    "players": [{"num": i, "placed": state["placed"][i], "human": i == 1} for i in (1, 2, 3)],
                }
            if path == "/box":
                # Simulate human picking right after AIs pick
                if len(state["held"]) >= 2:
                    state["box_open"] = False
                items = [
                    {"slot": 0, "netId": 10, "name": "5-Block"},
                    {"slot": 1, "netId": 11, "name": "L-Girder"},
                    {"slot": 2, "netId": 12, "name": "Spikes"},
                ]
                return {
                    "open": state["box_open"],
                    "boxesLeft": 0,
                    "box": [it for it in items if it["netId"] not in state["held"].values()],
                    "holding": [{"player": p, "piece": "5-Block" if nid == 10 else "L-Girder"} for p, nid in state["held"].items()],
                }
            if path.startswith("/placement/hints"):
                return {
                    "ok": True,
                    "candidates": [
                        {"id": "c1", "piece": "5-Block", "netId": 10, "x": -14, "y": -4, "rot": 0},
                        {"id": "c2", "piece": "L-Girder", "netId": 11, "x": -8, "y": -3, "rot": 0},
                    ],
                }
            if path.startswith("/box/select?"):
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(path).query)
                p = int(qs["player"][0])
                nid = int(qs.get("netId", [10])[0])
                state["held"][p] = nid
                return {"ok": True}
            if path.startswith("/place?"):
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(path).query)
                p = int(qs["player"][0])
                state["placed"][p] = True
                if state["placed"][2] and state["placed"][3]:
                    # Human finishes placing too
                    state["placed"][1] = True
                return {"ok": True, "pos": [float(qs["x"][0]), float(qs["y"][0])]}
            if path == "/map":
                return {"terrain": [], "pieces": [], "spawn": {"x": -20, "y": -5}, "goal": {"x": 12, "y": 2}}
            if path.startswith("/screenshotinfo"):
                return {"view": "level"}
            if path.startswith("/screenshot"):
                return b"\x89PNG\r\n\x1a\nfake"
            if path == "/arena/sim/config":
                return {"ok": True}
            if path == "/arena/sim/status":
                if state["sim_started"]:
                    state["sim_polls"] += 1
                done = state["sim_started"] and state["sim_polls"] >= 2
                return {
                    "ok": True,
                    "simultaneous": True,
                    "phase": state["phase"],
                    "waitingForPlan": state["sim_waiting"] and not state["sim_started"],
                    "running": state["sim_started"] and not done,
                    "finished": done,
                    "spawns": [{"player": 1, "x": -20, "y": -5}, {"player": 2, "x": -21, "y": -5}, {"player": 3, "x": -22, "y": -5}],
                    "players": [
                        {"player": 1, "human": True, "done": done, "goal": done, "rank": 1 if done else 0, "result": "goal" if done else "running", "cause": "goal" if done else "", "time": 2.4},
                        {"player": 2, "human": False, "done": done, "goal": False, "rank": 0, "result": "dead" if done else "running", "cause": "Spike" if done else "", "time": 1.9},
                        {"player": 3, "human": False, "done": done, "goal": done, "rank": 2 if done else 0, "result": "goal" if done else "running", "cause": "goal" if done else "", "time": 3.1},
                    ],
                }
            if path == "/arena/sim/start":
                state["sim_started"] = True
                state["sim_waiting"] = False
                state["sim_plans_submitted"] = body
                return {"ok": True, "plans": len(body.get("plans") or [])}
            if path == "/arena/sim/result":
                return {
                    "ok": True,
                    "round": 1,
                    "players": [
                        {"player": 1, "human": True, "goal": True, "rank": 1, "result": "goal", "cause": "goal", "time": 2.4, "end": [12, 2], "samples": [[0, -20, -5, 0, 0], [2.4, 12, 2, 5, 0]]},
                        {"player": 2, "human": False, "goal": False, "rank": 0, "result": "dead", "cause": "Spike", "time": 1.9, "end": [-4, -3], "samples": [[0, -21, -5, 0, 0]]},
                        {"player": 3, "human": False, "goal": True, "rank": 2, "result": "goal", "cause": "goal", "time": 3.1, "end": [12, 2], "samples": [[0, -22, -5, 0, 0], [3.1, 12, 2, 4, 0]]},
                    ],
                }
            return {"ok": True}

        def fake_ask_model(contestant, system, user, image, validate):
            if system == arena.PLACE_SYSTEM:
                obj = {"action": "place", "piece": "L-Girder", "x": -8, "y": -3, "rot": 0, "plan": "搭桥"}
                self.assertTrue(validate(obj))
                return {"ok": True, "obj": obj}
            obj = {"action": "run", "waypoints": [[-10, -3], [2, 0], [12, 2]], "style": "aggressive", "plan": "一路狂奔！"}
            self.assertTrue(validate(obj))
            return {"ok": True, "obj": obj}

        scores = {1: 0, 2: 0, 3: 0}
        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "game", side_effect=fake_game), \
             patch.object(arena, "ask_model", side_effect=fake_ask_model), \
             patch.object(arena, "schedule_banter"), \
             patch.object(arena, "push_hud"), \
             patch.object(arena.time, "sleep"):
            arena.STOP.clear()
            arena.PAUSE.clear()
            arena.init_contestants()
            results, ended = coplay.run_simultaneous_round(arena, 1, scores, roster)

        self.assertFalse(ended)
        self.assertEqual(len(results), 3)
        self.assertEqual(scores, {1: 3, 2: 0, 3: 2})
        self.assertIsNotNone(state["sim_plans_submitted"])
        self.assertEqual(state["sim_plans_submitted"]["countdown"], 1.0)
        plans_by_player = {p["player"]: p for p in state["sim_plans_submitted"]["plans"]}
        self.assertEqual(plans_by_player[2]["mode"], "pilot")
        self.assertEqual(plans_by_player[3]["mode"], "hybrid")
        self.assertEqual(plans_by_player[3]["waypoints"], [[-10, -3], [2, 0], [12, 2]])
        self.assertNotIn(1, plans_by_player)  # Human player is never overwritten by AI plans

    def test_virtual_desktop_isolation_skipped_when_human_playing(self):
        human_cfg = {
            "match": {"playMode": "simultaneous", "virtualDesktop": "超级鸡马"},
            "contestants": [
                {"id": "p1", "name": "我", "provider": "human", "character": "SNAKE"},
                {"id": "p2", "name": "AI", "provider": "fake", "character": "PANDA"},
            ],
        }
        ai_cfg = {
            "match": {"playMode": "simultaneous", "virtualDesktop": "超级鸡马"},
            "contestants": [
                {"id": "p1", "name": "AI1", "provider": "fake", "character": "SNAKE"},
                {"id": "p2", "name": "AI2", "provider": "fake", "character": "PANDA"},
            ],
        }
        fake_win = {"ok": True, "desktop": "Default", "visible": True, "iconic": False, "hwndDec": 12345}

        with patch.object(arena, "CFG", human_cfg), \
             patch.object(arena.os, "name", "nt"), \
             patch.object(arena, "game", return_value=fake_win), \
             patch.object(arena.virtual_desktop, "ensure_game_on_current_desktop", return_value={"ok": True, "moved": True}) as mock_cur, \
             patch.object(arena.virtual_desktop, "ensure_game_on_desktop", return_value={"ok": True, "moved": True}) as mock_bg:
            arena.ensure_visible_game_window(allow_relaunch=False)
            mock_cur.assert_called_once()
            mock_bg.assert_not_called()

        with patch.object(arena, "CFG", ai_cfg), \
             patch.object(arena.os, "name", "nt"), \
             patch.object(arena, "game", return_value=fake_win), \
             patch.object(arena.virtual_desktop, "ensure_game_on_current_desktop", return_value={"ok": True, "moved": False}) as mock_cur, \
             patch.object(arena.virtual_desktop, "ensure_game_on_desktop", return_value={"ok": True, "moved": True}) as mock_bg:
            arena.ensure_visible_game_window(allow_relaunch=False)
            mock_bg.assert_called_once()
            mock_cur.assert_not_called()


if __name__ == "__main__":
    unittest.main()
