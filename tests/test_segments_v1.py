"""Unit tests for Phase 0: segments v1 closed-loop protocol, map.physics, P4 segments=[] guard, and segmentStats."""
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

import actions
import cli_pilots
import coplay
import gundam_cockpit
import jev_gateway
import mcp_server
import orchestrator as arena


SAMPLE_PHYSICS = {
    "hitboxW": 0.85,
    "hitboxH": 1.50,
    "safeGapH": 1.80,
    "walkSpeed": 9.00,
    "sprintSpeed": 12.80,
    "maxVy": 19.46,
    "shortJumpHoldSec": 0.10,
    "shortJumpHeight": 2.20,
    "midJumpHoldSec": 0.25,
    "midJumpHeight": 4.00,
    "fullJumpHoldSec": 0.42,
    "fullJumpHeight": 5.10,
    "standingJumpSpan": 6.50,
    "sprintJumpSpan": 12.00,
    "dropJumpMaxSpan": 13.00,
    "wallKickClimb": 3.00,
    "minRunupX": 2.00,
}

SAMPLE_SEGMENTS = [
    {"op": "run_to", "targetX": -31.0, "sprint": True},  # explicit leftward retreat!
    {"op": "jump_at", "takeoffX": -29.2, "dir": 1, "sprint": True, "holdSec": 0.40, "landX": -23.0, "landY": -4.5},
    {"op": "wall_jump", "wallX": -20.0, "targetY": -1.5, "exitDir": 1, "maxKicks": 3},
    {"op": "wait_safe", "holdX": -6.0, "maxWaitSec": 2.4, "hazardDir": "right"},
]


class _DummyArena:
    def __init__(self):
        self.CFG = {
            "jev": {"baseUrl": "http://127.0.0.1:9385"},
            "match": {"rounds": 12, "winScore": 40, "level": "ROOFTOPS", "playMode": "simultaneous", "cliPlacementEnabled": True},
            "mcp": {"agentTimeoutSec": 95},
            "contestants": [
                {"id": "snake", "name": "agy-hydrogen", "player": 1, "provider": "jev", "character": "SNAKE"},
                {"id": "panda", "name": "cb-ds", "player": 2, "provider": "mcp", "character": "PANDA"},
                {"id": "robot", "name": "db-21turbo", "player": 3, "provider": "jev", "character": "ROBOT"},
                {"id": "horse", "name": "jev-pure", "player": 4, "provider": "jev", "cliEnabled": False, "character": "HORSE"},
            ],
        }
        self.STATE = {
            "running": True,
            "matchId": "seg-test",
            "round": 4,
            "phase": "PLAY",
            "trails": [],
            "contestants": [
                {"player": c["player"], "name": c["name"], "provider": c["provider"], "score": 0, "roundScore": 0, "status": "IDLE"}
                for c in self.CFG["contestants"]
            ],
            "chat": [],
        }
        self.LOCK = threading.Lock()
        self.STOP = threading.Event()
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

    def game(self, *args, **kwargs):
        return {"ok": True}


class SegmentsV1ProtocolTests(unittest.TestCase):
    def setUp(self):
        gundam_cockpit.COCKPIT.reset_all()
        mcp_server.BRIDGE.reset_all()

    def tearDown(self):
        gundam_cockpit.COCKPIT.reset_all()
        mcp_server.BRIDGE.reset_all()

    def test_actions_sanitize_and_sim_run_accepts_segments_only(self):
        dirty = [
            {"op": "run_to", "targetX": -31.123, "sprint": False},
            {"op": "jump_at", "takeoffX": -28.0, "dir": "right", "holdSec": 9.99, "landX": -20.0, "landY": -4.0},
            {"op": "wall_jump", "wallX": -18.0, "targetY": -1.0, "exitDir": "left", "maxKicks": 99},
            {"op": "wait_safe", "holdX": -5.0, "maxWaitSec": 99.0, "hazardDir": "INVALID"},
            {"op": "bogus_op", "targetX": 0.0},
            {"op": "run_to", "targetX": "not_a_num"},
        ]
        cleaned = actions.sanitize_segments(dirty)
        self.assertEqual(len(cleaned), 4)
        self.assertEqual(cleaned[0], {"op": "run_to", "targetX": -31.12, "sprint": False})
        self.assertEqual(cleaned[1]["dir"], 1)
        self.assertEqual(cleaned[1]["holdSec"], 0.5)
        self.assertEqual(cleaned[2]["exitDir"], -1)
        self.assertEqual(cleaned[2]["maxKicks"], 8)
        self.assertEqual(cleaned[3]["maxWaitSec"], 10.5)
        self.assertEqual(cleaned[3]["hazardDir"], "right")

        checked = actions.sim_run({"action": "run", "style": "careful", "segments": SAMPLE_SEGMENTS})
        self.assertTrue(bool(checked), checked.issues)
        self.assertEqual(len(checked.value["segments"]), 4)

    def test_slim_map_and_wire_map_preserve_physics_and_untruncated_bounds(self):
        many_pieces = [
            {"name": f"5-Block-{i}", "x": float(i), "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0, "geometry": {"occupiedBounds": [i - 2.5, -9.5, i + 2.5, -8.5]}}
            for i in range(50)
        ]
        many_terrain = [
            {"name": f"Roof-{i}", "x": float(i), "y": -10.0, "w": 12.0, "h": 2.0, "isTrigger": False, "collisionTags": "Solid"}
            for i in range(55)
        ]
        mp = {"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": many_pieces, "terrain": many_terrain, "physics": SAMPLE_PHYSICS}

        sm = arena.slim_map(mp)
        self.assertEqual(sm["physics"], SAMPLE_PHYSICS)
        self.assertEqual(len(sm["pieces"]), 50)
        self.assertEqual(len(sm["terrain"]), 55)
        self.assertEqual(len(sm["terrain"][0]["occupiedBounds"]), 4)

        wm = cli_pilots._build_wire_map(mp)
        self.assertEqual(wm["physics"], SAMPLE_PHYSICS)
        self.assertEqual(len(wm["pieces"]), 50)
        self.assertEqual(len(wm["terrain"]), 55)
        self.assertEqual(len(wm["terrain"][0]["occupiedBounds"]), 4)

    def test_cli_replan_passes_segments_and_p4_pure_jev_forces_empty_segments(self):
        dummy = _DummyArena()
        mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [{"name": "5-Block", "x": -23.0, "y": -5.0, "w": 5.0, "h": 1.0, "rot": 0}],
            "terrain": [],
            "physics": SAMPLE_PHYSICS,
        }
        dummy._mp = mp
        replan_resp = {
            "ok": True,
            "seat": 1,
            "pilotCli": "agy-hydrogen",
            "pilotModel": "gemini-4-hydrogen-low",
            "cli_ms": 9200,
            "runPlanForJev": {
                "routeBias": "piece_bridge",
                "runStyle": "careful",
                "segments": SAMPLE_SEGMENTS,
                "plan": "先左退助跑再精跳翻墙！",
            },
        }
        old_env = os.environ.pop("ARENA_DISABLE_CLI_PLACEMENT", None)
        try:
            # P1 (CLI-enabled) receives & forwards segments to /arena/sim/start plan
            with mock.patch.object(cli_pilots, "_http_json", return_value=replan_resp) as m_http, \
                 mock.patch.object(jev_gateway, "choose_run_plan", return_value={"waypoints": [[-23.0, -4.5], [18.6, -9.7]], "style": "normal", "latencyMs": 180}):
                p1_plan = coplay._plan_sim_run_for_ai(dummy, dummy.CFG["contestants"][0], mp, {}, {1: [-29.0, -9.0]}, {}, rnd=4)
            self.assertEqual(m_http.call_count, 1)
            self.assertEqual(m_http.call_args[1]["payload"]["map"]["physics"], SAMPLE_PHYSICS)
            self.assertEqual(len(p1_plan["segments"]), 4)
            self.assertEqual(p1_plan["segments"][0]["op"], "run_to")
            self.assertEqual(p1_plan["segments"][0]["targetX"], -31.0)
            self.assertEqual(p1_plan["style"], "careful")

            # P4 (jev-pure, cliEnabled=False) MUST force segments=[] and NEVER call CLI replan!
            with mock.patch.object(cli_pilots, "_http_json") as m_http_p4, \
                 mock.patch.object(jev_gateway, "choose_run_plan", return_value={"waypoints": [[-23.0, -4.5], [18.6, -9.7]], "style": "normal", "latencyMs": 200}):
                p4_plan = coplay._plan_sim_run_for_ai(dummy, dummy.CFG["contestants"][3], mp, {}, {4: [-31.0, -9.0]}, {}, rnd=4)
            m_http_p4.assert_not_called()
            self.assertEqual(p4_plan["segments"], [])
        finally:
            if old_env is not None:
                os.environ["ARENA_DISABLE_CLI_PLACEMENT"] = old_env

    def test_mcp_submit_run_plan_forwards_segments_for_seat_2(self):
        dummy = _DummyArena()
        mp = {"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": [], "terrain": []}
        holder = {}

        def _worker():
            holder["plan"] = coplay._plan_sim_run_for_ai(dummy, dummy.CFG["contestants"][1], mp, {}, {2: [-29.0, -9.0]}, {}, rnd=4)

        t = threading.Thread(target=_worker)
        t.start()
        import time
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if 2 in mcp_server.BRIDGE.pending_snapshot():
                break
            time.sleep(0.02)

        res = mcp_server.call_tool(
            dummy,
            "submit_run_plan",
            {"player": 2, "style": "normal", "segments": SAMPLE_SEGMENTS, "waypoints": [[-23.0, -4.5], [18.6, -9.7]], "plan": "Seat2 闭环分段直冲"},
        )
        t.join(timeout=3.0)
        self.assertFalse(res.get("isError"), res)
        self.assertEqual(len(holder["plan"]["segments"]), 4)
        self.assertEqual(holder["plan"]["segments"][1]["op"], "jump_at")

    def test_round_forensics_records_segment_stats_per_seat(self):
        roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "db-21turbo"},
            {"player": 4, "name": "jev-pure"},
        ]
        results = [
            {"player": 1, "goal": True, "rank": 1, "time": 5.2, "cause": "goal", "end": [18.0, -9.0]},
            {"player": 2, "goal": False, "rank": 0, "time": 12.1, "cause": "Crossbow", "end": [8.0, -8.5]},
            {"player": 3, "goal": False, "rank": 0, "time": 9.4, "cause": "Falling", "end": [-5.0, -40.0]},
            {"player": 4, "goal": False, "rank": 0, "time": 38.0, "cause": "not moving", "end": [-22.0, -8.5]},
        ]
        sim_players = [
            {"player": 1, "samples": [[0.0, -29.0, -9.0, 0, 0], [5.2, 18.0, -9.0, 12, 0]], "segmentStats": {"enabled": True, "total": 4, "reached": 4, "completed": True, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": "jump_at"}},
            {"player": 2, "samples": [[0.0, -29.0, -9.0, 0, 0], [12.1, 8.0, -8.5, 4, 0]], "segmentStats": {"enabled": True, "total": 5, "reached": 3, "completed": False, "fallbackTriggered": True, "fallbackReason": "jump_at_air_timeout", "resyncs": 1, "lastOp": "jump_at"}},
            {"player": 3, "samples": [[0.0, -29.0, -9.0, 0, 0], [9.4, -5.0, -40.0, 2, -10]], "segmentStats": {"enabled": True, "total": 4, "reached": 2, "completed": False, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": "wall_jump"}},
            {"player": 4, "samples": [[0.0, -31.0, -9.0, 0, 0], [38.0, -22.0, -8.5, 0, 0]], "segmentStats": {"enabled": False, "total": 0, "reached": 0, "completed": False, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": ""}},
        ]
        an = gundam_cockpit.COCKPIT.record_round_analysis(
            4, results, {1: 8, 2: 0, 3: 0, 4: 0}, roster,
            mp={"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": []},
            sim_players=sim_players,
        )
        fr = an["forensics"]
        self.assertTrue(fr["segmentStats"]["1"]["completed"])
        self.assertTrue(fr["segmentStats"]["2"]["fallbackTriggered"])
        self.assertEqual(fr["segmentStats"]["2"]["fallbackReason"], "jump_at_air_timeout")
        self.assertFalse(fr["segmentStats"]["4"]["enabled"])
        self.assertEqual(fr["players"][1]["segmentStats"]["reached"], 3)
        recent = gundam_cockpit.COCKPIT.recent_forensics(5)
        self.assertEqual(recent[-1]["segmentSummary"]["2"]["reason"], "jump_at_air_timeout")
        self.assertFalse(recent[-1]["segmentSummary"]["4"]["enabled"])

    def test_calibrated_physics_and_live_bot_pilot_guards(self):
        game_api = (ROOT / "mod" / "AIArena" / "GameApi.cs").read_text(encoding="utf-8")
        self.assertIn('"fullJumpHeight\\":5.10', game_api)
        self.assertIn('"sprintJumpSpan\\":12.00', game_api)
        self.assertIn('"dropJumpMaxSpan\\":13.00', game_api)

        pilot = (ROOT / "mod" / "AIArena" / "LiveBotPilot.cs").read_text(encoding="utf-8")
        self.assertIn("float ceilProbe = 2.1f;", pilot)
        self.assertIn("pos.y < seg.landY - 2.6f", pilot)
        self.assertIn("segElapsed > 0.55f && vel.y < -3.2f && pos.y < refY - 2.2f", pilot)
        self.assertIn("bool earlyClimbKick = onWall && hasTargetY && pos.y < targetY - 0.5f && vel.y < 2.0f;", pilot)
        self.assertIn("Mathf.Abs(pos.x - nextSeg.takeoffX) <= 3.0f", pilot)

    def test_coplay_and_orchestrator_persist_segment_stats_in_results(self):
        coplay_src = (TOURNAMENT_DIR / "coplay.py").read_text(encoding="utf-8")
        orch_src = (TOURNAMENT_DIR / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn('res_entry["segmentStats"] = seg_stats', coplay_src)
        self.assertIn('round_rec["segmentStats"] = seg_map', orch_src)

    def test_three_player_roster_and_ceiling_over_gap_guards(self):
        import json
        cfg = json.loads((TOURNAMENT_DIR / "config.json").read_text(encoding="utf-8"))
        roster = coplay.active_roster(cfg)
        self.assertEqual(len(roster), 3)
        self.assertEqual([c["player"] for c in roster], [1, 2, 3])
        self.assertEqual(len({c["name"] for c in roster if c.get("name")}), 3)
        self.assertTrue(coplay.is_mcp(roster[1]))
        self.assertFalse(coplay.seat_cli_enabled(roster[2], cfg))

        # Verify reset_url sends players=3 and 3 animals
        old_cfg = arena.CFG
        try:
            arena.CFG = copy.deepcopy(cfg)
            url = arena.reset_url()
            self.assertIn("players=3", url)
            self.assertIn("animals=SNAKE%2CPANDA%2CHORSE", url)
        finally:
            arena.CFG = old_cfg

        # Verify P3 jev-pure forces segments=[] and zero CLI replan calls in 3-player mode
        dummy = _DummyArena()
        p3_jev = dict(roster[2], provider="jev", model="jev-latest", cliEnabled=False)
        dummy.CFG["contestants"] = [copy.deepcopy(roster[0]), copy.deepcopy(roster[1]), p3_jev]
        mp = {"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": [], "terrain": [], "physics": SAMPLE_PHYSICS}
        dummy._mp = mp
        with mock.patch.object(cli_pilots, "_http_json") as m_http_p3, \
             mock.patch.object(jev_gateway, "choose_run_plan", return_value={"waypoints": [[18.6, -9.7]], "style": "normal", "latencyMs": 120}):
            p3_plan = coplay._plan_sim_run_for_ai(dummy, p3_jev, mp, {}, {3: [-29.0, -9.0]}, {}, rnd=1)
        m_http_p3.assert_not_called()
        self.assertEqual(p3_plan["segments"], [])

        # Verify 3-player forensics works cleanly without assuming 4 seats
        res3 = [
            {"player": 1, "goal": True, "rank": 1, "time": 5.0, "cause": "goal", "end": [18.0, -9.0]},
            {"player": 2, "goal": False, "rank": 0, "time": 8.0, "cause": "Falling", "end": [-5.0, -35.0]},
            {"player": 3, "goal": True, "rank": 2, "time": 6.1, "cause": "goal", "end": [18.0, -9.0]},
        ]
        sim3 = [
            {"player": 1, "samples": [[0.0, -29.0, -9.0, 0, 0], [5.0, 18.0, -9.0, 12, 0]], "segmentStats": {"enabled": True, "total": 4, "reached": 4, "completed": True, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": "jump_at"}},
            {"player": 2, "samples": [[0.0, -29.0, -9.0, 0, 0], [8.0, -5.0, -35.0, 2, -10]], "segmentStats": {"enabled": True, "total": 5, "reached": 3, "completed": False, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": "jump_at"}},
            {"player": 3, "samples": [[0.0, -30.0, -9.0, 0, 0], [6.1, 18.0, -9.0, 12, 0]], "segmentStats": {"enabled": False, "total": 0, "reached": 0, "completed": False, "fallbackTriggered": False, "fallbackReason": "", "resyncs": 0, "lastOp": ""}},
        ]
        an3 = gundam_cockpit.COCKPIT.record_round_analysis(1, res3, {1: 6, 2: 0, 3: 5}, roster, mp=mp, sim_players=sim3)
        self.assertEqual(len(an3["forensics"]["players"]), 3)
        self.assertFalse(an3["forensics"]["segmentStats"]["3"]["enabled"])

        # Verify C# ceiling-over-gap clearance guard & 3-player NativeArenaUi hiding
        pilot = (ROOT / "mod" / "AIArena" / "LiveBotPilot.cs").read_text(encoding="utf-8")
        self.assertIn("MeasureCeilingClearance(ch, pos, jdir, ceilProbe)", pilot)
        self.assertIn("bool veryTightCeiling = ceilClearance < 1.80f;", pilot)
        self.assertIn("(mustJumpEdge && !ceilingAbove) ? Mathf.Max(seg.holdSec, 0.36f) : seg.holdSec", pilot)
        self.assertIn("FastForwardWaypointsAfterSegments(pos, goalPos, segCompleted);", pilot)
        self.assertIn("if (hadSegments && segCompleted)", pilot)
        ui = (ROOT / "mod" / "AIArena" / "NativeArenaUi.cs").read_text(encoding="utf-8")
        self.assertIn("bool hasRow = i < ranked.Count;", ui)
        self.assertIn("if (seatPlayers[i] <= 0) continue;", ui)

    def test_segment_v2_crouch_jump_power_wait_phase_and_motion_passthrough(self):
        raw = [
            {"action": "run_to", "x": -20.5, "sprint": True, "crouch": True},
            {"op": "crouch", "x": -18.0, "duration": 1.25, "watchX": -15.0, "watchY": -7.5, "windowSec": 0.65, "maxWait": 3.5},
            {"op": "jump_at", "x": -17.5, "dir": 1, "sprint": True, "jumpPower": "short", "landX": -11.0, "landY": -9.0},
            {"op": "jump_at", "takeoffX": -10.5, "dir": 1, "sprint": True, "jumpHold": 0.52, "landX": -1.5, "landY": -6.0},
            {"op": "jump_at", "takeoffX": -1.0, "dir": 1, "sprint": True, "apexDy": 5.1, "landX": 8.0, "landY": -5.0},
            {"op": "wait_safe", "x": -5.0, "crouch": True, "watchX": -1.5, "watchY": -7.0, "windowSec": 0.60, "maxWait": 4.2, "waitForPlatform": True},
        ]
        cleaned = actions.sanitize_segments(raw)
        self.assertEqual(len(cleaned), 6)
        self.assertEqual(cleaned[0], {"op": "run_to", "targetX": -20.5, "sprint": True, "crouch": True})
        self.assertEqual(cleaned[1]["op"], "crouch")
        self.assertEqual(cleaned[1]["holdX"], -18.0)
        self.assertEqual(cleaned[1]["durationSec"], 1.25)
        self.assertEqual(cleaned[1]["watchX"], -15.0)
        self.assertEqual(cleaned[1]["windowSec"], 0.65)
        self.assertEqual(cleaned[2]["jumpPower"], "short")
        self.assertAlmostEqual(cleaned[2]["holdSec"], 0.10, places=2)
        self.assertEqual(cleaned[3]["jumpHold"], 0.52)
        self.assertAlmostEqual(cleaned[3]["holdSec"], 0.218, places=2)
        self.assertEqual(cleaned[4]["apexDy"], 5.1)
        self.assertAlmostEqual(cleaned[4]["holdSec"], 0.42, places=2)
        self.assertTrue(cleaned[5]["crouch"])
        self.assertTrue(cleaned[5]["waitForPlatform"])
        self.assertEqual(cleaned[5]["watchX"], -1.5)
        self.assertEqual(cleaned[5]["windowSec"], 0.60)
        self.assertEqual(cleaned[5]["maxWaitSec"], 4.2)

        checked = actions.sim_run({"action": "run", "style": "normal", "segments": raw})
        self.assertTrue(bool(checked), checked.issues)

        # Verify slim_map & _build_wire_map preserve piece.motion and piece.surface
        sample_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "terrain": [],
            "physics": SAMPLE_PHYSICS,
            "pieces": [
                {
                    "name": "Spinning Death",
                    "x": -4.0,
                    "y": -6.0,
                    "rot": 0,
                    "w": 8.0,
                    "h": 8.0,
                    "motion": {"motionType": "rotate", "pivotX": -4.0, "pivotY": -6.0, "sweepRadius": 4.1, "angularVelDegPerSec": -70.0, "periodSec": 5.14},
                    "geometry": {"occupiedBounds": [-8.0, -10.0, 0.0, -2.0]},
                },
                {
                    "name": "Double Ice",
                    "x": 9.5,
                    "y": -9.0,
                    "rot": 0,
                    "w": 1.8,
                    "h": 0.3,
                    "surface": "ice",
                    "geometry": {"occupiedBounds": [8.6, -9.8, 10.4, -9.5]},
                },
            ],
        }
        sm = arena.slim_map(sample_mp)
        wm = cli_pilots._build_wire_map(sample_mp)
        self.assertEqual(sm["pieces"][0]["motion"]["motionType"], "rotate")
        self.assertEqual(sm["pieces"][1]["surface"], "ice")
        self.assertEqual(wm["pieces"][0]["motion"]["periodSec"], 5.14)
        self.assertEqual(wm["pieces"][1]["surface"], "ice")

        # Verify MCP submit_run_plan schema exposes Segment v2 controls
        run_tool = next(t for t in mcp_server.TOOLS_SPEC if t["name"] == "submit_run_plan")
        seg_props = run_tool["inputSchema"]["properties"]["segments"]["items"]["properties"]
        self.assertIn("crouch", seg_props["op"]["enum"])
        for k in ("crouch", "jumpPower", "jumpHold", "apexDy", "watchX", "watchY", "windowSec", "waitForPlatform", "durationSec"):
            self.assertIn(k, seg_props)

    def test_csharp_v2_anti_wall_stuck_crouch_air_steer_motion_and_p3_isolation(self):
        pilot = (ROOT / "mod" / "AIArena" / "LiveBotPilot.cs").read_text(encoding="utf-8")
        game_api = (ROOT / "mod" / "AIArena" / "GameApi.cs").read_text(encoding="utf-8")
        sim = (ROOT / "mod" / "AIArena" / "SimultaneousArena.cs").read_text(encoding="utf-8")

        # 1. Anti-wall-stuck & ceiling step-out & stronger wall-kick & sprint preservation
        self.assertIn("MeasureWallHeight(ch, pos, dir)", pilot)
        self.assertIn("HoldSecForWallHeight(wallH)", pilot)
        self.assertIn("segWallStuckFrames >= 10", pilot)
        self.assertIn("segCeilStepOutTimer = 0.26f;", pilot)
        self.assertIn("holdDuration = 0.40f;", pilot)
        self.assertIn("wallKickTimer = 0.04f;", pilot)
        self.assertIn("bool climbingWallAhead =", pilot)
        self.assertIn("bool pitBackWallKick = onWall && overAbyss", pilot)
        self.assertIn("segRescueKicks >= 7", pilot)
        self.assertIn("TryMidairWallKickRescue(ch, pos, vel, onWall, wallDir, true, tgtY", pilot)
        self.assertIn("DancingMovingMultipiecePlatform", pilot)
        self.assertIn("vel.y < -0.9f && !onGround && wallKickTimer <= 0f", pilot)
        self.assertIn("sprint = (seg.sprint || isBigSpan) && !steppingBack;", pilot)

        # 2. Crouch input & standalone crouch op
        self.assertIn("InputEvent.InputKey.Down, crouch ? 1f : 0f", pilot)
        self.assertIn('seg.op == "wait_safe" || seg.op == "crouch"', pilot)

        # 3. Pinpoint midair landX steering with takeoff-ledge & ascent protection + runup reserve + wait stuckTimer reset
        self.assertIn("PredictLandingX(pos, vel, targetLandY, holdLeft)", pilot)
        self.assertIn("bool clearedTakeoffLedge =", pilot)
        self.assertIn("bool pastPit = clearedTakeoffLedge", pilot)
        self.assertIn("if (!pastPit || vel.y > 3.0f)", pilot)
        self.assertIn("else if (!IsIntentionallyWaiting)", pilot)
        self.assertIn("segRunupBackTimer = 0.26f;", pilot)
        self.assertIn("float pulledBackX = ns.takeoffX - nd * 2.2f;", pilot)

        # 4. Rotating/periodic phase-lock (active lethal collider only, ignoring static trap rails) & moving platform timing & corpse guard
        self.assertIn("IsWatchZoneSafeForWindow(ch, pos, seg, dt)", pilot)
        self.assertIn("IsMovingPlatformInWindow(ch, pos, seg)", pilot)
        self.assertIn("IsActiveLethalCollider(col)", pilot)
        self.assertIn("HasSafeNonTrapFloorBelow(", pilot)
        self.assertIn("bool safeTopPiece =", pilot)
        self.assertIn("float floorProbeDist = Mathf.Clamp(Mathf.Max(2.8f, dropToLandY + 2.2f), 2.8f, 14.0f);", pilot)
        self.assertIn("if (pastLandCenter && safeAtLand)", pilot)
        self.assertIn("float maxPullSpeed = Mathf.Clamp(alongFromLand * 2.2f, 1.8f, 3.5f);", pilot)
        self.assertIn("&& fwdSpeed > 1.5f)", pilot)
        self.assertIn("if (fwdSpeed < -0.5f && !predSafe && safeAtLand)", pilot)
        self.assertIn("bool levelFloorBehind = HasSafeSolidBelow(", pilot)
        self.assertIn("bool skyOpenClose = fwdClearClose > 3.8f;", pilot)
        self.assertIn("bool skyOpenNearLip = fwdClearLip > 3.8f;", pilot)
        self.assertIn("bool headroomOkForLip = straightUp >= 1.05f;", pilot)
        self.assertIn("bool highDropApproach = nearLandZone && safeAtLand && dropToLandY > 2.0f;", pilot)
        self.assertIn("bool nearLandZone =", pilot)
        self.assertIn("ch.LocallyDead || ch.Dying || ch.Success", pilot)

        # 5. GameApi physics & motion/surface export + UnLockBox filter + RunPhase hazard geometry + triggerDangerBox
        for field in ("crouchHitboxH", "crouchCrawlSpeed", "groundAccel", "groundDecel", "airAccel", "fallGravity", "jumpProfiles"):
            self.assertIn(f'"{field}\\":', game_api)
        self.assertIn("AppendPieceMechanics(sb, p, ci);", game_api)
        self.assertIn("triggerDangerBox", game_api)
        self.assertIn('string.Equals(p.Name, "UnLockBox"', game_api)
        pgeom = (ROOT / "mod" / "AIArena" / "PieceGeometry.cs").read_text(encoding="utf-8")
        self.assertIn("IsPlayPhaseCollider(", pgeom)
        self.assertIn("TryWorldBounds(", pgeom)
        self.assertIn("return cmc.RunPhase;", pgeom)
        pdir = (ROOT / "mod" / "AIArena" / "PieceDirections.cs").read_text(encoding="utf-8")
        self.assertIn("passDir = doorB.center - detB.center;", pdir)
        # Anti-hyperactivity & ground-level Barbed Wire ray checks in LiveBotPilot.cs
        self.assertIn("bool alreadyAtOrPastLand =", pilot)
        self.assertIn("dir = pastAlong > 0f ? jdir : Mathf.Sign(dxTo);", pilot)
        self.assertIn("segJustFinishedWait", pilot)
        self.assertIn("new Vector2(0f, -0.28f)", pilot)
        self.assertIn("new Vector2(moveDir * 1.15f, 0.15f), Vector2.down, 0.95f", pilot)
        self.assertIn("segDirHoldTimer = 0.14f;", pilot)
        # Universal Pro wall-climb (#417) + high-platform safe step-down (#418) + Cycle 36 forensics fixes (#430)
        self.assertIn("bool pitBackWallKick =", pilot)
        self.assertIn("segRescueKicks >= 7", pilot)
        self.assertIn("IsSafeStepDown(ch, pos, dir,", pilot)
        self.assertIn("TryLighterFlameBounds(Lighter lt, out Bounds env)", pgeom)
        self.assertIn("PieceGeometry.TryLighterFlameBounds(lt, out Bounds flb)", game_api)
        self.assertIn("PieceGeometry.TryLighterFlameBounds(lt, out Bounds fb)", pilot)
        self.assertIn("ShouldMidairBrakeForLandingHazard(", pilot)
        self.assertIn("HasCannonOrOverhangBlockingWallTop(", pilot)
        self.assertIn("bool narrowLandPad = !(safeLandLeft && safeLandRight);", pilot)
        self.assertIn("ResolveExactDeathCause(", sim)

        # 6. SimultaneousArena ParseSegments v2 fields & intentional wait anti-stuck-kill guard
        for key in ('"jumpPower"', '"jumpHold"', '"apexDy"', '"watchX"', '"windowSec"', '"waitForPlatform"', '"durationSec"'):
            self.assertIn(key, sim)
        self.assertIn("IsIntentionallyWaiting", pilot)
        self.assertIn("!tr.pilot.IsIntentionallyWaiting", sim)
        self.assertIn("Mathf.Clamp(fmw, 0.2f, 10.5f)", sim)
        self.assertIn("NativeRecording.RequestDeathShot(", sim)
        self.assertIn("CaptureDeathShotAsync(", sim)
        self.assertIn("death_events.jsonl", sim)
        self.assertIn("pos.y < -12.6f && curVel.y < -3.0f", sim)
        rperf = (ROOT / "mod" / "AIArena" / "RuntimePerf.cs").read_text(encoding="utf-8")
        self.assertIn("TargetMaxDeltaTime = 0.20f", rperf)
        self.assertIn("SetProcessInformation(", rperf)
        arena_cs = (ROOT / "mod" / "AIArena" / "Arena.cs").read_text(encoding="utf-8")
        self.assertIn("TickSimultaneousRun(gc, Time.fixedDeltaTime);", arena_cs)
        nvenc_cs = (ROOT / "mod" / "AIArena" / "NvEncDirect.cs").read_text(encoding="utf-8")
        self.assertIn("nvEncodeAPI64.dll", nvenc_cs)
        self.assertIn("GL.IssuePluginEvent(", nvenc_cs)
        self.assertIn("fnCopyResource(", nvenc_cs)
        nrec_cs = (ROOT / "mod" / "AIArena" / "NativeRecording.cs").read_text(encoding="utf-8")
        self.assertIn("nvenc_d3d11_direct", nrec_cs)
        self.assertIn("zeroCopy", nrec_cs)
        self.assertIn("virtualDesktop", nrec_cs)
        apihost_cs = (ROOT / "mod" / "AIArena" / "ApiHost.cs").read_text(encoding="utf-8")
        self.assertIn("IVirtualDesktopManager", apihost_cs)
        self.assertIn("MoveWindowToDesktop", apihost_cs)
        vd_py = (ROOT / "tournament" / "virtual_desktop.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_GAME_DESKTOP_NAME", vd_py)
        self.assertIn("AA509086-5CA9-4C25-8F95-589D3C07B48A", vd_py)
        self.assertIn("def ensure_game_on_current_desktop(", vd_py)
        # Human co-play controller binding & input guard regressions (#451)
        self.assertIn("EnsureHumanControllersBound(", arena_cs)
        self.assertIn("IsPhysicalHumanController(", arena_cs)
        self.assertIn("ReleaseStaleLockedInputField(", arena_cs)
        self.assertIn("PartyPickCursor", arena_cs)
        self.assertIn("if (pm == null || pm.NumPlayers < 1) return false;", arena_cs)
        self.assertIn(r'\"controller\":', apihost_cs)
        self.assertIn(r'\"controlsPlayer\":', apihost_cs)
        self.assertIn(r'\"inputFieldActive\":', apihost_cs)
        settings_cs = (ROOT / "mod" / "AIArena" / "SettingsUi.cs").read_text(encoding="utf-8")
        self.assertIn("Arena.ReleaseStaleLockedInputField();", settings_cs)
        orch_py = (ROOT / "tournament" / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("ensure_game_on_current_desktop(", orch_py)
        # Clean session teardown on stop_match so no zombie PartyBox / 999s frozen timer remains (#454)
        self.assertIn("public string EndSession(bool returnToMenu)", arena_cs)
        self.assertIn("/arena/session/end", apihost_cs)
        self.assertIn("/arena/session/end?menu=1", orch_py)
        ui_cs = (ROOT / "mod" / "AIArena" / "NativeArenaUi.cs").read_text(encoding="utf-8")
        self.assertIn('bool isHumanPlace = activeStatus == "HUMAN_PLACING";', ui_cs)
        self.assertIn("轮到你操作", ui_cs)
        coplay_py = (ROOT / "tournament" / "coplay.py").read_text(encoding="utf-8")
        self.assertIn('actionCaption="等你挑道具"', coplay_py)
        self.assertIn('actionCaption="等你放道具"', coplay_py)

        # 7. P3 jev-pure isolation: TickReactivePilot MUST stay untouched and NEVER send crouch=true
        reactive_start = pilot.index("private void TickReactivePilot(")
        reactive_end = pilot.index("private Vector3 ResolveTarget(")
        reactive_body = pilot[reactive_start:reactive_end]
        self.assertIn("ApplyControls(ch, dir, sprint, startJump);", reactive_body)
        self.assertNotIn("InputKey.Down", reactive_body)
        self.assertNotIn("crouch", reactive_body)

    def test_four_player_human_coplay_seat3_cli_and_seat4_pure_jev_routing(self):
        cfg4 = {
            "jev": {"baseUrl": "http://127.0.0.1:9385"},
            "match": {"playMode": "simultaneous", "level": "ROOFTOPS", "rounds": 12, "winScore": 40, "cliPlacementEnabled": True},
            "contestants": [
                {"id": "chicken", "name": "你(真人)", "player": 1, "provider": "human", "character": "CHICKEN", "color": "#38bdf8", "cliEnabled": False, "cliPlacement": False},
                {"id": "panda", "name": "opencode-ds1017", "player": 2, "provider": "mcp", "character": "PANDA", "color": "#fb923c", "cliEnabled": True, "cliPlacement": True},
                {"id": "snake", "name": "agy-hyd-low", "player": 3, "provider": "jev", "model": "jev-latest", "character": "SNAKE", "color": "#4ade80", "baseUrl": "http://127.0.0.1:9385", "cliEnabled": True, "cliPlacement": True, "reasoning_effort": "low"},
                {"id": "horse", "name": "jev-pure", "player": 4, "provider": "jev", "model": "jev-latest", "character": "HORSE", "color": "#f472b6", "baseUrl": "http://127.0.0.1:9385", "cliEnabled": False, "cliPlacement": False},
            ],
        }
        roster = coplay.active_roster(cfg4)
        self.assertEqual(len(roster), 4)
        self.assertEqual([c["player"] for c in roster], [1, 2, 3, 4])
        self.assertTrue(coplay.is_human(roster[0]))
        self.assertTrue(coplay.is_mcp(roster[1]))
        self.assertTrue(coplay.seat_cli_enabled(roster[1], cfg4))
        self.assertTrue(coplay.seat_cli_enabled(roster[2], cfg4))
        self.assertFalse(coplay.seat_cli_enabled(roster[3], cfg4))

        old_cfg = arena.CFG
        try:
            arena.CFG = copy.deepcopy(cfg4)
            url = arena.reset_url()
            self.assertIn("players=4", url)
            self.assertIn("humans=1", url)
            self.assertIn("animals=CHICKEN%2CPANDA%2CSNAKE%2CHORSE", url)
        finally:
            arena.CFG = old_cfg

        mp = {"spawn": {"x": -29.0, "y": -9.0}, "goal": {"x": 18.6, "y": -9.7}, "pieces": [], "terrain": [], "physics": SAMPLE_PHYSICS}
        dummy = _DummyArena()
        dummy.CFG = copy.deepcopy(cfg4)
        dummy._mp = mp

        # Seat 3 (agy-hyd-low) MUST call CLI replan with seat=3 and reasoning_effort="low"
        captured = {}
        def _fake_http(url, payload=None, timeout=6.0):
            captured["url"] = url
            captured["payload"] = payload
            return {"ok": True, "pilotCli": "agy-hyd-low", "runPlanForJev": {"routeBias": "piece_bridge", "runStyle": "normal", "segments": [{"op": "run_to", "x": -10.0}]}}

        with mock.patch.object(cli_pilots, "_http_json", side_effect=_fake_http), \
             mock.patch.object(jev_gateway, "choose_run_plan", return_value={"waypoints": [[18.6, -9.7]], "style": "normal", "latencyMs": 90}):
            p3_plan = coplay._plan_sim_run_for_ai(dummy, roster[2], mp, {}, {3: [-29.0, -9.0]}, {}, rnd=1)
        self.assertEqual(captured["payload"]["seat"], 3)
        self.assertEqual(captured["payload"]["reasoning_effort"], "low")
        self.assertEqual(len(p3_plan["segments"]), 1)

        # Seat 4 (jev-pure) MUST NOT call CLI and MUST enforce segments=[]
        with mock.patch.object(cli_pilots, "_http_json") as m_http_p4, \
             mock.patch.object(jev_gateway, "choose_run_plan", return_value={"waypoints": [[18.6, -9.7]], "style": "normal", "latencyMs": 80}):
            p4_plan = coplay._plan_sim_run_for_ai(dummy, roster[3], mp, {}, {4: [-29.0, -9.0]}, {}, rnd=1)
        m_http_p4.assert_not_called()
        self.assertEqual(p4_plan["segments"], [])


if __name__ == "__main__":
    unittest.main()
