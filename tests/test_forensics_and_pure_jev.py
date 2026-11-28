"""Unit tests for Task 1 (P4 jev-pure per-seat CLI disable) and Task 2 (roundForensics + blockade probing)."""
import copy
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOURNAMENT_DIR = ROOT / "tournament"
if str(TOURNAMENT_DIR) not in sys.path:
    sys.path.insert(0, str(TOURNAMENT_DIR))

import cli_pilots
import coplay
import gundam_cockpit
import jev_gateway
import orchestrator as arena


class _DummyArena:
    def __init__(self, cfg=None):
        self.CFG = copy.deepcopy(cfg or {
            "jev": {"baseUrl": "http://127.0.0.1:9385"},
            "match": {"rounds": 12, "winScore": 40, "level": "ROOFTOPS", "playMode": "simultaneous", "cliPlacementEnabled": True},
            "mcp": {"agentTimeoutSec": 95},
            "contestants": [
                {"id": "snake", "name": "agy-hydrogen", "player": 1, "provider": "jev", "character": "SNAKE"},
                {"id": "panda", "name": "cb-ds", "player": 2, "provider": "mcp", "character": "PANDA"},
                {"id": "robot", "name": "db-21turbo", "player": 3, "provider": "jev", "character": "ROBOT"},
                {"id": "horse", "name": "jev-pure", "player": 4, "provider": "jev", "cliEnabled": False, "character": "HORSE"},
            ],
        })
        self.STATE = {
            "running": True,
            "matchId": "test-forensics",
            "round": 8,
            "phase": "PLACE",
            "trails": [],
            "contestants": [
                {"player": c["player"], "name": c["name"], "provider": c["provider"], "score": 0, "roundScore": 0, "status": "IDLE"}
                for c in self.CFG["contestants"]
            ],
            "chat": [],
        }
        self.LOCK = threading.Lock()
        self.HUD_DIRTY = threading.Event()
        self.RECORDER = None
        self.USAGE = {}
        self.ROUND_PLACED = []
        self.logs = []
        self.player_updates = []
        self._mp = {}

    def name_of(self, p):
        for c in self.CFG["contestants"]:
            if c["player"] == p:
                return c["name"]
        return f"P{p}"

    def log_event(self, msg):
        self.logs.append(msg)

    def set_player(self, p, **kwargs):
        self.player_updates.append((p, kwargs))

    def push_hud(self):
        pass

    def active_contestants(self):
        return copy.deepcopy(self.CFG["contestants"])

    def public_text(self, s):
        return str(s or "")

    def current_map(self, fallback=None):
        return copy.deepcopy(self._mp or fallback or {})

    def grid_rel(self, x, y, ref):
        return ""

    def placement_advice(self, player):
        return {
            "candidates": [
                {"id": "c1", "piece": "5-Block", "netId": 101, "slot": 0, "x": -10.0, "y": -9.0, "rot": 0},
                {"id": "c2", "piece": "Bomb", "netId": 102, "slot": 1, "x": -27.5, "y": -6.5, "rot": 0, "forensicTag": "demolish_blockade"},
            ]
        }

    def game(self, *args, **kwargs):
        return {"ok": True}


class PureJevControlGroupTests(unittest.TestCase):
    def setUp(self):
        gundam_cockpit.COCKPIT.reset_all()

    def tearDown(self):
        gundam_cockpit.COCKPIT.reset_all()

    def test_seat_cli_enabled_per_seat_granularity(self):
        cfg = {"match": {"cliPlacementEnabled": True}}
        self.assertTrue(coplay.seat_cli_enabled({"player": 1, "provider": "jev"}, cfg))
        self.assertFalse(coplay.seat_cli_enabled({"player": 4, "provider": "jev", "cliEnabled": False}, cfg))
        self.assertFalse(coplay.seat_cli_enabled({"player": 4, "provider": "jev", "cliPlacement": False}, cfg))
        self.assertFalse(coplay.seat_cli_enabled({"player": 1, "provider": "jev"}, {"match": {"cliPlacementEnabled": False}}))

    def test_p4_pure_jev_never_calls_cli_during_place_or_replan(self):
        dummy = _DummyArena()
        p4 = dummy.CFG["contestants"][3]
        mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [{"name": "5-Block", "x": -10.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0}],
            "terrain": [],
        }
        dummy._mp = mp
        box = {"open": True, "box": [{"name": "5-Block", "netId": 101, "slot": 0}]}

        # Pre-seed stale cockpit program on P4 to prove pure Jev completely ignores it
        gundam_cockpit.COCKPIT._programs[4] = {"player": 4, "pilotCli": "OldMMX", "stance": "trap_chokepoint", "routeBias": "high_arc"}

        old_env = os.environ.pop("ARENA_DISABLE_CLI_PLACEMENT", None)
        try:
            # 1) PLACE phase: must NOT call decide_cli_placement; must call jev_gateway.choose_placement with program=None
            with mock.patch.object(cli_pilots, "decide_cli_placement") as m_cli_place, \
                 mock.patch.object(jev_gateway, "choose_placement", return_value={
                     "action": "place", "piece": "5-Block", "netId": 101, "slot": 0, "x": -10.0, "y": -9.0, "rot": 0, "latencyMs": 220, "plan": "Jev(220ms) 部署五格木板！"
                 }) as m_jev_place:
                dec = coplay._decide_ai_placement(dummy, p4, box, mp, set(), rnd=1)
            m_cli_place.assert_not_called()
            self.assertEqual(m_jev_place.call_count, 1)
            self.assertIsNone(m_jev_place.call_args.kwargs.get("program"))
            self.assertEqual(dec["action"], "place")
            captions = [kw.get("actionCaption", "") for p, kw in dummy.player_updates if p == 4]
            self.assertTrue(any("纯 Jev" in c for c in captions))
            self.assertFalse(any("CLI" in c for c in captions))

            # 2) REPLAN phase: must NOT call decide_cli_run_plan; must call jev_gateway.choose_run_plan with program=None
            dummy.player_updates.clear()
            with mock.patch.object(cli_pilots, "decide_cli_run_plan") as m_cli_replan, \
                 mock.patch.object(jev_gateway, "choose_run_plan", return_value={
                     "player": 4, "mode": "hybrid", "style": "normal", "waypoints": [[-10.0, -8.5], [18.6, -9.7]], "latencyMs": 190, "plan": "Jev(190ms)：踩桥连跳"
                 }) as m_jev_run:
                plan = coplay._plan_sim_run_for_ai(dummy, p4, mp, {}, {4: [-29.0, -9.0]}, {}, rnd=1)
            m_cli_replan.assert_not_called()
            self.assertEqual(m_jev_run.call_count, 1)
            self.assertIsNone(m_jev_run.call_args.kwargs.get("program"))
            self.assertEqual(plan["mode"], "hybrid")
            captions = [kw.get("actionCaption", "") for p, kw in dummy.player_updates if p == 4]
            self.assertTrue(any("纯 Jev" in c for c in captions))
            self.assertFalse(any("CLI" in c for c in captions))

            # 3) Cockpit set_program must reject writing CLI program to P4
            res = gundam_cockpit.COCKPIT.set_program(dummy, 4, {"stance": "rush_solo", "pilotCli": "ShouldFail"})
            self.assertFalse(res["ok"])

            # 4) Direct cli_pilots entrypoints must refuse cliEnabled=False seats
            self.assertIsNone(cli_pilots.decide_cli_placement(dummy, p4, [], [], mp, 1))
            self.assertIsNone(cli_pilots.decide_cli_run_plan(dummy, p4, mp, 1))
        finally:
            if old_env is not None:
                os.environ["ARENA_DISABLE_CLI_PLACEMENT"] = old_env

    def test_orchestrator_init_contestants_marks_pure_jev_and_clears_stale_cockpit(self):
        cfg = _DummyArena().CFG
        gundam_cockpit.COCKPIT._programs[4] = {"player": 4, "pilotCli": "mmx-m31f", "stance": "rush_solo"}
        gundam_cockpit.COCKPIT._seat_names[4] = "mmx-m31f"
        with mock.patch.object(arena, "CFG", cfg):
            arena.init_contestants()
            rows = arena.STATE["contestants"]
        p4_row = next(r for r in rows if r["player"] == 4)
        self.assertEqual(p4_row["name"], "jev-pure")
        self.assertFalse(p4_row["cliEnabled"])
        self.assertIn("纯 Jev", p4_row["model"])
        self.assertNotIn("pilotCli", p4_row)
        self.assertIsNone(gundam_cockpit.COCKPIT.get_program(4))


class RoundForensicsAndBlockadeTests(unittest.TestCase):
    def setUp(self):
        gundam_cockpit.COCKPIT.reset_all()
        self.roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "db-21turbo"},
            {"player": 4, "name": "jev-pure"},
        ]
        self.rooftops_blocked_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "L-Girder", "x": -27.5, "y": -6.5, "rot": 270, "w": 3.0, "h": 3.0},
                {"name": "Barrel", "x": -27.5, "y": -3.5, "rot": 0, "w": 2.0, "h": 2.0},
                {"name": "5-Block", "x": -10.0, "y": -9.0, "rot": 0, "w": 5.0, "h": 1.0},
                {"name": "Crossbow", "x": 12.5, "y": -9.0, "rot": 90, "w": 1.0, "h": 2.0},
            ],
            "terrain": [],
        }

    def tearDown(self):
        gundam_cockpit.COCKPIT.reset_all()

    def test_r7_r9_spawn_trapped_not_moving_diagnosed_as_spawn_blocked_not_no_bridge(self):
        # Exact reproduction of R7~R9 real match logs!
        results = [
            {"player": 1, "goal": False, "rank": 0, "time": 38.02, "cause": "not moving", "end": [-28.22, -7.11]},
            {"player": 2, "goal": False, "rank": 0, "time": 38.02, "cause": "not moving", "end": [-28.22, -7.11]},
            {"player": 3, "goal": False, "rank": 0, "time": 38.02, "cause": "not moving", "end": [-28.22, -7.11]},
            {"player": 4, "goal": False, "rank": 0, "time": 38.02, "cause": "not moving", "end": [-28.68, -7.60]},
        ]
        sim_players = [
            {"player": 1, "samples": [[0.0, -30.0, -9.06, 0, 0], [0.46, -27.64, -6.65, 5, 0], [38.0, -28.22, -7.11, 0, 0]]},
            {"player": 2, "samples": [[0.0, -29.03, -9.06, 0, 0], [0.34, -26.95, -6.71, 0, 0], [38.0, -28.22, -7.11, 0, 0]]},
            {"player": 3, "samples": [[0.0, -30.98, -9.06, 0, 0], [0.63, -29.03, -4.06, 8, 0], [38.0, -28.22, -7.11, 0, 0]]},
            {"player": 4, "samples": [[0.0, -31.95, -9.06, 0, 0], [0.63, -29.03, -4.06, 8, 0], [38.0, -28.68, -7.60, 0, 0]]},
        ]
        an7 = gundam_cockpit.COCKPIT.record_round_analysis(
            7, results, {1: 21, 2: 15, 3: 0, 4: 20}, self.roster,
            placed_pieces=[{"player": 2, "piece": "L-Girder", "x": -27.5, "y": -6.5, "rot": 270}],
            mp=self.rooftops_blocked_mp, sim_players=sim_players,
        )
        fr7 = an7["forensics"]
        self.assertEqual(an7["outcomeType"], "spawn_blocked")
        self.assertTrue(fr7["spawnBlocked"])
        self.assertFalse(fr7["goalBlocked"])
        self.assertEqual(fr7["severity"], "critical")
        self.assertEqual(fr7["blockedSinceRound"], 7)
        self.assertEqual(fr7["consecutiveZeroRounds"], 1)
        bp_names = [b["name"] for b in fr7["blockingPieces"]]
        self.assertIn("L-Girder", bp_names)
        self.assertIn("Barrel", bp_names)
        self.assertTrue(all(p["outcome"] == "spawn_trapped" for p in fr7["players"]))
        self.assertLess(fr7["players"][0]["progressX"], 5.5)
        self.assertEqual(fr7["players"][0]["killerOrBlocker"]["name"], "L-Girder")

        # Round 8 still blocked -> consecutiveZeroRounds increments, blockedSinceRound stays 7!
        an8 = gundam_cockpit.COCKPIT.record_round_analysis(
            8, results, {1: 21, 2: 15, 3: 0, 4: 20}, self.roster,
            mp=self.rooftops_blocked_mp, sim_players=sim_players,
        )
        self.assertEqual(an8["forensics"]["consecutiveZeroRounds"], 2)
        self.assertEqual(an8["forensics"]["blockedSinceRound"], 7)
        self.assertEqual(len(gundam_cockpit.COCKPIT.recent_forensics(5)), 2)

        # Bomb MUST NOT be forbidden during spawn_blocked, even with stale build_tricky_path & avoidPieces=["bomb"]!
        stale_prog = {"stance": "build_tricky_path", "avoidPieces": ["bomb"], "preferredPieces": ["bridge"]}
        self.assertFalse(coplay._should_forbid_destructive(self.rooftops_blocked_mp, program=stale_prog, last_analysis=an8, rnd=8))

        # Candidate ranking MUST put bomb-on-L-Girder #1, then spawn escape bridge, above far-away bridge!
        cands = [
            {"id": "far_bridge", "piece": "Stairs", "x": -8.5, "y": -5.5, "rot": 0},
            {"id": "far_trap", "piece": "Crossbow", "x": 10.0, "y": -8.0, "rot": 90},
            {"id": "escape_bridge", "piece": "5-Block", "x": -25.0, "y": -4.0, "rot": 0, "forensicTag": "escape_blockade"},
            {"id": "demolish_bomb", "piece": "Bomb", "x": -27.5, "y": -6.5, "rot": 0, "forensicTag": "demolish_blockade"},
        ]
        ranked = gundam_cockpit.rank_candidates_for_program(cands, self.rooftops_blocked_mp, program=stale_prog, last_analysis=an8, limit=10)
        self.assertEqual(ranked[0]["id"], "demolish_bomb")
        self.assertEqual(ranked[1]["id"], "escape_bridge")
        self.assertEqual(ranked[-1]["id"], "far_trap")

    def test_genuine_falling_gap_still_classified_as_wipeout_no_bridge(self):
        results = [
            {"player": 1, "goal": False, "rank": 0, "time": 2.2, "cause": "Falling", "end": [-13.4, -94.6]},
            {"player": 2, "goal": False, "rank": 0, "time": 3.8, "cause": "Falling", "end": [-12.0, -62.1]},
            {"player": 3, "goal": False, "rank": 0, "time": 2.3, "cause": "Falling", "end": [-13.3, -92.5]},
            {"player": 4, "goal": False, "rank": 0, "time": 4.1, "cause": "Falling", "end": [-12.8, -80.0]},
        ]
        an = gundam_cockpit.COCKPIT.record_round_analysis(
            1, results, {1: 0, 2: 0, 3: 0, 4: 0}, self.roster,
            mp={"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": []},
        )
        self.assertEqual(an["outcomeType"], "wipeout_no_bridge")
        self.assertFalse(an["forensics"]["spawnBlocked"])
        self.assertTrue(an["forensics"]["bottleneckZone"]["active"])
        self.assertTrue(an["forensics"]["bottleneckZone"]["isGap"])
        self.assertTrue(coplay._should_forbid_destructive({"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": []}, last_analysis=an, rnd=2))

    def test_goal_blocked_detection(self):
        mp_goal = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [{"name": "L-Girder", "x": 16.5, "y": -8.0, "rot": 90}],
        }
        results = [
            {"player": 1, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [15.5, -8.5]},
            {"player": 2, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [15.2, -8.6]},
            {"player": 3, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [15.8, -8.5]},
            {"player": 4, "goal": False, "rank": 0, "time": 5.0, "cause": "Falling", "end": [0.0, -50.0]},
        ]
        an = gundam_cockpit.COCKPIT.record_round_analysis(4, results, {1: 5, 2: 5, 3: 0, 4: 5}, self.roster, mp=mp_goal)
        self.assertEqual(an["outcomeType"], "goal_blocked")
        self.assertTrue(an["forensics"]["goalBlocked"])
        self.assertEqual(an["forensics"]["blockingPieces"][0]["zone"], "goal")

    def test_corridor_probe_injects_targeted_bomb_and_escape_candidates_on_spawn_block(self):
        results = [
            {"player": 1, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.2, -7.1]},
            {"player": 2, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.1, -7.2]},
            {"player": 3, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.3, -7.1]},
            {"player": 4, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.5, -7.5]},
        ]
        gundam_cockpit.COCKPIT.record_round_analysis(
            7, results, {1: 21, 2: 15, 3: 0, 4: 20}, self.roster, mp=self.rooftops_blocked_mp
        )
        box = {
            "open": True,
            "box": [
                {"name": "Bomb Mini", "netId": 201, "slot": 0},
                {"name": "5-Block", "netId": 202, "slot": 1},
            ],
        }

        def fake_game(path, **kwargs):
            # Parse x, y from /placement/check query
            import urllib.parse
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
            px = float(qs["x"][0])
            py = float(qs["y"][0])
            rot = int(qs.get("rot", ["0"])[0])
            return {"canPlace": True, "snapped": [px, py], "rot": rot, "effects": []}

        with mock.patch.object(arena, "game", side_effect=fake_game):
            kept, _ = arena._corridor_probe_candidates(1, [], box, self.rooftops_blocked_mp)

        bomb_hits = [c for c in kept if c["piece"] == "Bomb Mini" and c.get("forensicTag") == "demolish_blockade"]
        escape_hits = [c for c in kept if c["piece"] == "5-Block" and c.get("forensicTag") == "escape_blockade"]
        self.assertTrue(any(abs(c["x"] - (-27.5)) <= 0.6 and abs(c["y"] - (-6.5)) <= 0.6 for c in bomb_hits))
        self.assertTrue(len(escape_hits) >= 1)

    def test_cli_placement_and_replan_payloads_carry_forensics_in_brief_and_state(self):
        dummy = _DummyArena()
        dummy._mp = self.rooftops_blocked_mp
        results = [
            {"player": 1, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.2, -7.1]},
            {"player": 2, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.1, -7.2]},
            {"player": 3, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.3, -7.1]},
            {"player": 4, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-28.5, -7.5]},
        ]
        gundam_cockpit.COCKPIT.record_round_analysis(
            7, results, {1: 21, 2: 15, 3: 0, 4: 20}, self.roster, mp=self.rooftops_blocked_mp
        )
        brief = gundam_cockpit.COCKPIT.build_tactical_brief(dummy, player=1)
        self.assertTrue(brief["roundForensics"]["spawnBlocked"])
        self.assertEqual(len(brief["recentRoundsForensics"]), 1)

        captured_payloads = []

        def fake_http(url, payload=None, timeout=6.0):
            captured_payloads.append((url, payload))
            return {"ok": True, "placement": {"action": "skip", "plan": "ok"}, "runPlanForJev": {"routeBias": "high_arc", "runStyle": "careful", "plan": "ok"}}

        old_env = os.environ.pop("ARENA_DISABLE_CLI_PLACEMENT", None)
        try:
            with mock.patch.object(cli_pilots, "_http_json", side_effect=fake_http):
                cli_pilots.decide_cli_placement(
                    dummy, dummy.CFG["contestants"][0],
                    [{"id": "b1", "piece": "Bomb", "netId": 102, "slot": 1, "x": -27.5, "y": -6.5, "rot": 0, "forensicTag": "demolish_blockade"}],
                    [{"name": "Bomb", "netId": 102, "slot": 1}],
                    self.rooftops_blocked_mp, rnd=8, cfg=dummy.CFG, brief=brief,
                )
                cli_pilots.decide_cli_run_plan(
                    dummy, dummy.CFG["contestants"][0],
                    self.rooftops_blocked_mp, rnd=8, cfg=dummy.CFG, brief=brief,
                )
            self.assertEqual(len(captured_payloads), 2)
            for url, pl in captured_payloads:
                self.assertTrue(pl["brief"]["roundForensics"]["spawnBlocked"])
                self.assertTrue(pl["state"]["roundForensics"]["spawnBlocked"])
                self.assertEqual(len(pl["brief"]["recentRoundsForensics"]), 1)
                self.assertEqual(len(pl["state"]["recentRoundsForensics"]), 1)
            self.assertEqual(captured_payloads[0][1]["candidates"][0]["forensicTag"], "demolish_blockade")
        finally:
            if old_env is not None:
                os.environ["ARENA_DISABLE_CLI_PLACEMENT"] = old_env


if __name__ == "__main__":
    unittest.main()
