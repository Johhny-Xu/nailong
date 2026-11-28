import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOURNAMENT_DIR = os.path.join(ROOT, "tournament")
if TOURNAMENT_DIR not in sys.path:
    sys.path.insert(0, TOURNAMENT_DIR)

import cli_pilots
import coplay
import gundam_cockpit
import jev_gateway


class OrientationAndPostPlaceReplanTests(unittest.TestCase):
    def test_infer_piece_effects_honors_uch_qe_orient_modes(self):
        # Crossbow (ROTATE): rot=0 UP, rot=90 (1xQ) LEFT, rot=180 DOWN, rot=270 (1xE) RIGHT
        cb0 = jev_gateway._infer_piece_effects({"name": "Crossbow", "rot": 0})
        cb90 = jev_gateway._infer_piece_effects({"name": "Crossbow", "rot": 90})
        cb270 = jev_gateway._infer_piece_effects({"name": "Crossbow", "rot": 270})
        self.assertEqual(cb0[0]["label"], "上")
        self.assertEqual(cb90[0]["label"], "左")
        self.assertEqual(cb270[0]["label"], "右")

        # HockeyShooter (FLIPX): rot=0 RIGHT, rot=180/flipX LEFT (horizontal mirror, NOT upside down!)
        hk0 = jev_gateway._infer_piece_effects({"name": "HockeyShooter", "rot": 0, "orientation": "FLIPX"})
        hk180 = jev_gateway._infer_piece_effects({"name": "HockeyShooter", "rot": 180, "orientation": "FLIPX", "flipX": True})
        self.assertEqual(hk0[0]["label"], "右")
        self.assertEqual(hk180[0]["label"], "左")

        # Stairs (FLIPX): rot=0 ascends UP-RIGHT, rot=180/flipX ascends UP-LEFT
        st0 = jev_gateway._infer_piece_effects({"name": "Stairs", "rot": 0, "orientation": "FLIPX"})
        st180 = jev_gateway._infer_piece_effects({"name": "Stairs", "rot": 180, "orientation": "FLIPX", "flipX": True})
        self.assertEqual(st0[0]["label"], "右上")
        self.assertEqual(st180[0]["label"], "左上")

        # Treadmill (FLIPX): rot=0 pushes RIGHT, rot=180/flipX pushes LEFT
        tm0 = jev_gateway._infer_piece_effects({"name": "Treadmill", "rot": 0, "orientation": "FLIPX"})
        tm180 = jev_gateway._infer_piece_effects({"name": "Treadmill", "rot": 180, "flipX": True})
        self.assertEqual(tm0[0]["label"], "右")
        self.assertEqual(tm180[0]["label"], "左")

        # Cannon (FLIPXANDY): 0=右上, 90=左上, 180=左下, 270=右下
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Cannon", "rot": 0})[0]["label"], "右上")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Cannon", "rot": 90})[0]["label"], "左上")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Cannon", "rot": 180})[0]["label"], "左下")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Cannon", "rot": 270})[0]["label"], "右下")

        # Flamethrower (45° diagonal ROTATE): 0=左上, 90=左下(喷地面), 180=右下(喷地面), 270=右上
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Flamethrower", "rot": 0})[0]["label"], "左上")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Flamethrower", "rot": 90})[0]["label"], "左下")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Flamethrower", "rot": 180})[0]["label"], "右下")
        self.assertEqual(jev_gateway._infer_piece_effects({"name": "Flamethrower", "rot": 270})[0]["label"], "右上")

    def test_directional_firing_beam_penalizes_front_not_back(self):
        # Crossbow at x=8 shooting LEFT (rot=90) makes bridge at x=2 (in front of muzzle) hazardous,
        # whereas shooting RIGHT (rot=270) leaves bridge at x=2 behind the shooter safe!
        base_map = {
            "spawn": {"x": -20.0, "y": -9.0},
            "goal": {"x": 18.0, "y": -9.0},
            "terrain": [],
            "pieces": [
                {"name": "5-Block", "x": -9.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "5-Block", "x": 2.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "Crossbow", "x": 8.0, "y": -8.2, "w": 0.9, "h": 2.0, "rot": 90},
            ],
        }
        geom_left = jev_gateway._extract_map_geometry(base_map)
        wps_left = jev_gateway._build_piece_bridge_waypoints(geom_left)
        mid_wp_left = next(w for w in wps_left if abs(w[0] - 2.0) < 3.0)

        safe_map = dict(base_map, pieces=[
            {"name": "5-Block", "x": -9.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
            {"name": "5-Block", "x": 2.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
            {"name": "Crossbow", "x": 8.0, "y": -8.2, "w": 0.9, "h": 2.0, "rot": 270},
        ])
        geom_right = jev_gateway._extract_map_geometry(safe_map)
        wps_right = jev_gateway._build_piece_bridge_waypoints(geom_right)
        mid_wp_right = next(w for w in wps_right if abs(w[0] - 2.0) < 3.0)

        # Facing LEFT pushes landing waypoint HIGHER to clear the arrow beam; facing RIGHT keeps normal top height!
        self.assertGreater(mid_wp_left[1], mid_wp_right[1] + 1.0)

    def test_spring_and_blower_orientation_classifies_helper_vs_hazard(self):
        # Spring facing UP (rot=0) is a helper; Spring facing LEFT (rot=90) pushes players back into pit (hazard)
        mp_up = {
            "spawn": {"x": -20.0, "y": -9.0},
            "goal": {"x": 18.0, "y": -9.0},
            "pieces": [
                {"name": "Spring", "x": -5.0, "y": -9.0, "w": 2.0, "h": 0.9, "rot": 0},
                {"name": "UpBlower", "x": 5.0, "y": -9.0, "w": 3.0, "h": 10.0, "rot": 0},
            ],
        }
        g_up = jev_gateway._extract_map_geometry(mp_up)
        self.assertEqual(len(g_up["helpers"]), 2)
        self.assertEqual(len(g_up["hazards"]), 0)

        mp_left = {
            "spawn": {"x": -20.0, "y": -9.0},
            "goal": {"x": 18.0, "y": -9.0},
            "pieces": [
                {"name": "Spring", "x": -5.0, "y": -9.0, "w": 2.0, "h": 0.9, "rot": 90},
                {"name": "UpBlower", "x": 5.0, "y": -9.0, "w": 3.0, "h": 10.0, "rot": 90},
            ],
        }
        g_left = jev_gateway._extract_map_geometry(mp_left)
        self.assertEqual(len(g_left["hazards"]), 2)

    def test_post_place_cli_replan_updates_cockpit_before_jev_runs(self):
        class DummyArena:
            CFG = {
                "jev": {"baseUrl": "http://127.0.0.1:9385"},
                "match": {"cliPlacementEnabled": True},
                "mcp": {"agentTimeoutSec": 90},
                "contestants": [{"player": 1, "name": "AGY-Hydrogen", "provider": "jev"}],
            }
            STATE = {"round": 3, "phase": "PLAY", "trails": [], "contestants": []}
            LOCK = __import__("threading").Lock()
            HUD_DIRTY = __import__("threading").Event()
            RECORDER = None
            USAGE = {}
            ROUND_PLACED = [{"player": 2, "piece": "Crossbow", "x": 8.0, "y": -8.0, "rot": 90}]

            def __init__(self):
                self.logs = []
                self.player_updates = []

            def name_of(self, p):
                return f"P{p}"

            def log_event(self, msg):
                self.logs.append(msg)

            def set_player(self, p, **kwargs):
                self.player_updates.append((p, kwargs))

            def push_hud(self):
                pass

            def active_contestants(self):
                return self.CFG["contestants"]

            def public_text(self, s):
                return str(s or "")

            def game(self, *args, **kwargs):
                return {"ok": True}

        arena = DummyArena()
        gundam_cockpit.COCKPIT.clear() if hasattr(gundam_cockpit.COCKPIT, "clear") else gundam_cockpit.COCKPIT._programs.clear()
        contestant = {"player": 1, "name": "AGY-Hydrogen", "provider": "jev", "persona": "trickster"}
        mp = {
            "spawn": {"x": -20.0, "y": -9.0},
            "goal": {"x": 18.0, "y": -9.0},
            "terrain": [],
            "pieces": [
                {"name": "5-Block", "x": -8.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "5-Block", "x": 4.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "Crossbow", "x": 8.0, "y": -8.0, "w": 0.9, "h": 2.0, "rot": 90},
            ],
        }
        replan_resp = {
            "ok": True,
            "seat": 1,
            "pilotCli": "AGY-Hydrogen",
            "pilotModel": "gemini-4-hydrogen-low",
            "cli_ms": 8400.0,
            "runPlanForJev": {
                "routeBias": "high_arc",
                "runStyle": "careful",
                "keyLandings": [[-8.0, -8.5], [4.0, -8.5]],
                "avoidCoords": [[8.0, -8.0]],
                "routeDoctrine": "高跳越过P2刚摆的左射弩箭",
                "plan": "看清左射弩箭，高弧稳过！",
                "emoji": "playingcool",
                "say": "",
            },
        }
        old_env = os.environ.pop("ARENA_DISABLE_CLI_PLACEMENT", None)
        try:
            with mock.patch.object(cli_pilots, "_http_json", return_value=replan_resp) as m_http, \
                 mock.patch.object(jev_gateway, "decide", return_value={"answers": {"route": {"choice": "high_arc"}, "style": {"choice": "careful"}, "emoji": {"choice": "none"}}, "latency_ms": 210}):
                plan = coplay._plan_sim_run_for_ai(arena, contestant, mp, {}, {1: [-20.0, -9.0]}, {}, rnd=3)
            self.assertEqual(m_http.call_count, 1)
            self.assertIn("/v1/cli/decide_run_plan", m_http.call_args[0][0])
            self.assertEqual(plan["style"], "careful")
            self.assertTrue(len(plan["waypoints"]) >= 2)
            prog = gundam_cockpit.COCKPIT.get_program(1)
            self.assertEqual(prog["routeBias"], "high_arc")
            self.assertEqual(prog["avoidCoords"], [[8.0, -8.0]])
        finally:
            if old_env is not None:
                os.environ["ARENA_DISABLE_CLI_PLACEMENT"] = old_env


if __name__ == "__main__":
    unittest.main()
