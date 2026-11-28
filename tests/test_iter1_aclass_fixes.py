"""Regression tests for Iter 1 -> Iter 2 A-class fixes (A3-Win & A4-Win)."""
import concurrent.futures
import pathlib
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tournament"))

import cli_pilots
import coplay
import gundam_cockpit
import orchestrator


ROOFTOPS_MAP = {
    "spawn": {"x": -29.0, "y": -9.0},
    "goal": {"x": 18.6, "y": -9.7},
    "terrain": [],
    "pieces": [
        {"name": "Triple Block", "x": -13.0, "y": -9.0, "rot": 0},
        {"name": "4-Block", "x": -18.0, "y": -4.5, "rot": 0},
        {"name": "4-Block", "x": -0.5, "y": -5.0, "rot": 0},
        {"name": "L-Girder", "x": 9.5, "y": -6.5, "rot": 0},
        {"name": "Barbed Wire x3", "x": 14.0, "y": -9.0, "rot": 0},
        {"name": "Flamethrower", "x": 12.0, "y": -5.0, "rot": 90},
        {"name": "Linear Saw", "x": 7.0, "y": -9.5, "rot": 0},
        {"name": "Thwomp", "x": -22.5, "y": -10.0, "rot": 90},
    ],
}


class Iter1AClassFixesTest(unittest.TestCase):
    def setUp(self):
        with orchestrator._ADVICE_CACHE_LOCK:
            orchestrator._ADVICE_CACHE.update(key=None, at=0.0, result=None)

    def test_fallback_rejects_low_downward_flamethrower_and_spawn_blocker(self):
        box_items = [
            {"netId": 101, "slot": 0, "name": "Flamethrower"},
            {"netId": 102, "slot": 1, "name": "One Way Door"},
        ]
        bad_cands = [
            {"id": "f1", "piece": "Flamethrower", "netId": 101, "slot": 0, "x": 0.0, "y": -10.0, "rot": 180},
            {"id": "f2", "piece": "Flamethrower", "netId": 101, "slot": 0, "x": -5.0, "y": -9.0, "rot": 90},
            {"id": "d1", "piece": "One Way Door", "netId": 102, "slot": 1, "x": -24.5, "y": -7.5, "rot": 0},
        ]
        seat = {"player": 2, "name": "cb-ds"}
        # All candidates are junk -> must refuse and return None (clean skip)
        self.assertIsNone(coplay.choose_local_candidate(seat, bad_cands, box_items, ROOFTOPS_MAP, rnd=5))

        # High overhead rot=90 Flamethrower (y=-5.0) or low upward rot=0 Flamethrower MUST still be allowed
        mixed = bad_cands + [
            {"id": "f_high", "piece": "Flamethrower", "netId": 101, "slot": 0, "x": 12.0, "y": -5.0, "rot": 90},
        ]
        chosen = coplay.choose_local_candidate(seat, mixed, box_items, ROOFTOPS_MAP, rnd=7)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["x"], 12.0)
        self.assertEqual(chosen["y"], -5.0)
        self.assertEqual(chosen["rot"], 90)

    def test_same_tile_overlap_nudges_away_from_round_placed(self):
        placed_calls = []

        class _DummyArena:
            STOP = threading.Event()
            PAUSE = threading.Event()
            LOCK = threading.Lock()
            STATE = {"round": 8}
            CFG = {"match": {"cliPlacementEnabled": True}}
            ROUND_PLACED = [{"player": 2, "piece": "Cannon", "x": 9.5, "y": -6.5, "rot": 180}]
            MEMORY = {}
            RECORDER = None

            class MatchStopped(Exception):
                pass

            def game(self, path, method="GET", body=None, timeout=5):
                if path == "/box":
                    return {"open": False, "holding": [{"player": 3, "piece": "L-Girder"}]}
                if path == "/state":
                    return {"phase": "PLACE", "players": [{"num": 3, "placed": False}]}
                if path.startswith("/place?"):
                    placed_calls.append(path)
                    return {"ok": True, "pos": [10.5, -6.5]}
                return {"ok": True}

            def held_piece(self, box, player):
                return "L-Girder"

            def current_map(self, prev):
                return ROOFTOPS_MAP

            def placement_advice(self, player):
                return {"candidates": []}

            def remember_place(self, player, piece, x, y, rot):
                self.ROUND_PLACED.append({"player": player, "piece": piece, "x": x, "y": y, "rot": rot})

            def set_player(self, *a, **kw):
                pass

            def log_event(self, *a, **kw):
                pass

        arena = _DummyArena()
        seat = {"player": 3, "name": "mmx-m31f", "provider": "jev", "color": "#fff"}
        decision = {"action": "place", "piece": "L-Girder", "x": 9.5, "y": -6.5, "rot": 0, "source": "cli_llm"}
        with mock.patch("coplay.live_social.SOCIAL.on_battle_event"):
            coplay._place_held_piece(arena, seat, decision, ROOFTOPS_MAP)
        self.assertEqual(len(placed_calls), 1)
        # First attempt should nudge away from (9.5, -6.5) to (10.5, -6.5)
        self.assertIn("x=10.5", placed_calls[0])

    def test_placement_advice_singleflight_and_timeout_probe_fallback(self):
        hints_calls = {"n": 0}
        box_resp = {"open": True, "box": [{"netId": 501, "slot": 0, "name": "4-Block"}], "holding": []}

        def fake_game(path, method="GET", body=None, timeout=5):
            if path == "/box":
                return box_resp
            if path.startswith("/placement/hints"):
                hints_calls["n"] += 1
                time.sleep(0.08)
                return {
                    "ok": True,
                    "candidates": [
                        {"id": "501_0_0", "piece": "4-Block", "netId": 501, "slot": 0, "x": -10.0, "y": -6.0, "rot": 0}
                    ],
                    "notes": [],
                }
            if path.startswith("/placement/check"):
                return {"ok": True, "canPlace": False}
            return {"ok": True}

        with mock.patch.object(orchestrator, "current_map", return_value=ROOFTOPS_MAP), \
             mock.patch.object(orchestrator, "game", side_effect=fake_game), \
             mock.patch.object(orchestrator, "_corridor_probe_candidates", side_effect=lambda p, c, b, m: (c, [])):
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(orchestrator.placement_advice, [1, 2, 3, 4]))
        self.assertEqual(hints_calls["n"], 1)
        for r in results:
            self.assertEqual(len(r["candidates"]), 1)

        # Now verify that even if /placement/hints times out, _corridor_probe_candidates still populates candidates!
        with orchestrator._ADVICE_CACHE_LOCK:
            orchestrator._ADVICE_CACHE.update(key=None, at=0.0, result=None)

        def timeout_game(path, method="GET", body=None, timeout=5):
            if path == "/box":
                return box_resp
            if path.startswith("/placement/hints"):
                raise OSError("timed out")
            return {"ok": True}

        probed_cand = [{"id": "501_0_p0", "piece": "4-Block", "netId": 501, "slot": 0, "x": -8.0, "y": -6.0, "rot": 0}]
        with mock.patch.object(orchestrator, "current_map", return_value=ROOFTOPS_MAP), \
             mock.patch.object(orchestrator, "game", side_effect=timeout_game), \
             mock.patch.object(orchestrator, "_corridor_probe_candidates", return_value=(probed_cand, ["probed"])):
            res = orchestrator.placement_advice(3)
        self.assertEqual(len(res["candidates"]), 1)
        self.assertEqual(res["candidates"][0]["id"], "501_0_p0")

    def test_slim_and_wire_map_filter_junk_pieces(self):
        dirty_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "terrain": [],
            "pieces": [
                {"name": "CrumbleBlockA", "x": -18.0, "y": -200.71, "rot": 0, "w": 1.0, "h": 1.0},
                {"name": "", "x": -5.0, "y": -9.0, "rot": 0, "w": 0.2, "h": 0.2},
                {"name": "PaperAirplaneShooter", "x": -13.0, "y": -4.0, "rot": 180, "w": 2.0, "h": 4.0},
                {"name": "Treadmill", "x": -5.0, "y": -9.0, "rot": 0, "w": 3.0, "h": 1.0},
            ],
        }
        slim = orchestrator.slim_map(dirty_mp)
        wire = cli_pilots._build_wire_map(dirty_mp)
        self.assertEqual([p["name"] for p in slim["pieces"]], ["PaperAirplaneShooter", "Treadmill"])
        self.assertEqual([p["name"] for p in wire["pieces"]], ["PaperAirplaneShooter", "Treadmill"])

    def test_forensics_classifies_thwomp_and_late_trap_wipeouts_as_trap_hell(self):
        cockpit = gundam_cockpit.CockpitRegistry()
        roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "mmx-m31f"},
            {"player": 4, "name": "jev-pure"},
        ]
        # Iter 1 R10: 3x Thwomp with corpses falling to y=-46.48 + 1x Falling -> MUST be wipeout_trap_hell!
        r10_results = [
            {"player": 1, "goal": False, "cause": "Falling", "time": 4.64, "end": [-11.08, -35.6]},
            {"player": 2, "goal": False, "cause": "Thwomp", "time": 4.09, "end": [-22.06, -46.48]},
            {"player": 3, "goal": False, "cause": "Thwomp", "time": 4.14, "end": [-22.10, -45.0]},
            {"player": 4, "goal": False, "cause": "Thwomp", "time": 4.14, "end": [-22.50, -44.0]},
        ]
        an10 = cockpit.record_round_analysis(10, r10_results, {1: 11, 2: 17, 3: 16, 4: 11}, roster, mp=ROOFTOPS_MAP)
        self.assertEqual(an10["outcomeType"], "wipeout_trap_hell")
        thwomp_outcomes = [pf["outcome"] for pf in an10["forensics"]["players"] if pf["cause"] == "Thwomp"]
        self.assertEqual(thwomp_outcomes, ["trap_killed", "trap_killed", "trap_killed"])

        # Iter 1 R8: P2 reached x=17.75 & died to BarbedWire, others fell dodging traps on bridged map -> wipeout_trap_hell!
        r8_results = [
            {"player": 1, "goal": False, "cause": "Falling", "time": 4.78, "end": [-12.67, -119.94]},
            {"player": 2, "goal": False, "cause": "BarbedWire", "time": 9.02, "end": [15.97, -9.07]},
            {"player": 3, "goal": False, "cause": "Falling", "time": 2.30, "end": [-16.60, -80.0]},
            {"player": 4, "goal": False, "cause": "Falling", "time": 2.50, "end": [-19.38, -80.0]},
        ]
        an8 = cockpit.record_round_analysis(8, r8_results, {1: 11, 2: 9, 3: 16, 4: 10}, roster, mp=ROOFTOPS_MAP)
        self.assertEqual(an8["outcomeType"], "wipeout_trap_hell")

        # Iter 1 R2: 4x Falling on early sparse map -> MUST remain wipeout_no_bridge!
        sparse_map = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [{"name": "Triple Block", "x": -13.0, "y": -9.0, "rot": 0}],
        }
        r2_results = [
            {"player": 1, "goal": False, "cause": "Falling", "time": 3.02, "end": [-19.11, -202.95]},
            {"player": 2, "goal": False, "cause": "Falling", "time": 2.91, "end": [-12.92, -204.86]},
            {"player": 3, "goal": False, "cause": "Falling", "time": 2.83, "end": [-18.18, -200.0]},
            {"player": 4, "goal": False, "cause": "Falling", "time": 5.50, "end": [7.05, -200.0]},
        ]
        an2 = cockpit.record_round_analysis(2, r2_results, {1: 0, 2: 0, 3: 8, 4: 0}, roster, mp=sparse_map)
        self.assertEqual(an2["outcomeType"], "wipeout_no_bridge")

    def test_bomb_probe_always_targets_traps_and_annotates_blast_hits(self):
        # Even when /placement/hints already returned 12 empty-air bomb candidates far from Ball Launcher@(-18,-3),
        # _corridor_probe_candidates MUST still probe directly onto (-18,-3) and annotate blastTargets accurately!
        mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "terrain": [],
            "pieces": [
                {"name": "Ball Launcher", "x": -18.0, "y": -3.0, "rot": 180, "w": 1.8, "h": 1.8},
                {"name": "Hay Bale", "x": -18.0, "y": -6.0, "rot": 90, "w": 2.0, "h": 2.0},
            ],
        }
        raw_air_bombs = [
            {"id": f"b{i}", "piece": "3x3 Bomb", "netId": 700, "slot": 0, "x": -25.0 + i * 3.0, "y": -1.0, "rot": 0}
            for i in range(12)
        ]
        box = {"open": True, "box": [{"netId": 700, "slot": 0, "name": "3x3 Bomb"}]}
        probed_coords = []

        def fake_check(path, method="GET", body=None, timeout=5):
            if path.startswith("/placement/check?"):
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(path).query)
                px, py = float(qs["x"][0]), float(qs["y"][0])
                probed_coords.append((px, py))
                return {"ok": True, "canPlace": True, "snapped": [px, py], "rot": 0, "effects": []}
            return {"ok": True}

        with mock.patch.object(orchestrator, "game", side_effect=fake_check):
            kept, _ = orchestrator._corridor_probe_candidates(1, raw_air_bombs, box, mp)

        # Must have actively probed directly on Ball Launcher (-18, -3) and Hay Bale (-18, -6)
        self.assertIn((-18.0, -3.0), probed_coords)
        direct_hit = next((c for c in kept if c["x"] == -18.0 and c["y"] == -3.0), None)
        self.assertIsNotNone(direct_hit)
        self.assertIn("Ball Launcher", direct_hit.get("blastTargets") or [])
        self.assertIn("爆破命中", direct_hit.get("where") or "")

        # Far empty-air bomb at (-19.0, -1.0) vs Ball Launcher@(-18,-3): verify _bomb_hits_pieces respects real 3x3 extent
        miss_far = orchestrator._bomb_hits_pieces("3x3 Bomb", -19.0, 1.0, mp)
        self.assertEqual(miss_far, [])

    def test_trap_bottleneck_populates_blocking_pieces_and_avoids_zero_stuck_label(self):
        cockpit = gundam_cockpit.CockpitRegistry()
        roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "mmx-m31f"},
            {"player": 4, "name": "jev-pure"},
        ]
        mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "Ball Launcher", "x": -18.0, "y": -3.0, "rot": 180},
                {"name": "Hay Bale", "x": -18.0, "y": -6.0, "rot": 90},
                {"name": "5-Block", "x": -13.0, "y": -9.0, "rot": 0},
            ],
        }
        # Iter 2 R9/R10 pattern: trap kill + falls at x~-19 near Ball Launcher -> wipeout_trap_hell, blockingPieces has Ball Launcher, no 0人卡死!
        r9_results = [
            {"player": 1, "goal": False, "cause": "TennisBallLauncher", "time": 6.29, "end": [-19.2, -5.0]},
            {"player": 2, "goal": False, "cause": "Falling", "time": 2.40, "end": [-18.9, -80.0]},
            {"player": 3, "goal": False, "cause": "Falling", "time": 8.87, "end": [-19.3, -80.0]},
            {"player": 4, "goal": False, "cause": "Falling", "time": 2.21, "end": [-19.0, -80.0]},
        ]
        an = cockpit.record_round_analysis(9, r9_results, {1: 24, 2: 27, 3: 10, 4: 0}, roster, mp=mp)
        self.assertEqual(an["outcomeType"], "wipeout_trap_hell")
        self.assertNotIn("0人卡死", an["forensics"].get("alert") or "")
        bp_names = [b["name"] for b in an["forensics"].get("blockingPieces") or []]
        self.assertIn("Ball Launcher", bp_names)

    def test_iter4_zero_trap_fell_gap_stays_wipeout_no_bridge_and_movers_are_bridges(self):
        # Platform/bridge classification synced with N5095 A1
        for nm in ("Scaffold", "LongDistanceMove", "DancingMover", "Seesaw", "Teeter", "FerrisWheel", "Elevator", "Beam", "Steel", "L-Girder"):
            self.assertEqual(gundam_cockpit.classify_piece(nm), "bridge", msg=nm)
            self.assertTrue(coplay._is_bridge_piece(nm), msg=nm)

        # Iter 4 R3 exact replay: 4/4 fell_gap, 0 trap kills, Trap Door + LongDistanceMove near gap -> MUST be wipeout_no_bridge (never self-bomb bridges!)
        cockpit = gundam_cockpit.CockpitRegistry()
        roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "mmx-m31f"},
            {"player": 4, "name": "jev-pure"},
        ]
        r3_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "5-Block", "x": -21.0, "y": -9.0, "rot": 0},
                {"name": "Triple Block", "x": -17.0, "y": -9.0, "rot": 0},
                {"name": "LongDistanceMove", "x": -13.07, "y": -6.0, "rot": 0},
                {"name": "Trap Door", "x": -8.5, "y": -9.0, "rot": 0},
            ],
        }
        r3_results = [
            {"player": 1, "goal": False, "cause": "Falling", "time": 3.2, "end": [-10.0, -90.0]},
            {"player": 2, "goal": False, "cause": "Falling", "time": 3.5, "end": [-9.5, -90.0]},
            {"player": 3, "goal": False, "cause": "Falling", "time": 3.1, "end": [-11.0, -90.0]},
            {"player": 4, "goal": False, "cause": "Falling", "time": 3.8, "end": [-10.2, -90.0]},
        ]
        an3 = cockpit.record_round_analysis(3, r3_results, {1: 0, 2: 0, 3: 0, 4: 0}, roster, mp=r3_mp)
        self.assertEqual(an3["outcomeType"], "wipeout_no_bridge")
        self.assertTrue(an3["forensics"]["bottleneckZone"]["isGap"])
        self.assertEqual(an3["forensics"]["recommendedAction"], "build_bridge")
        self.assertEqual(an3["forensics"]["blockingPieces"], [])

    def test_iter5_exact_bomb_blast_radii_and_fallen_multipiece_filter(self):
        # Exact Iter 5 Flamethrower@(-17,-5) body box [-17.5,-5.5,-16.5,-4.5], Ball Launcher@(-8,-5),
        # plus fallen Double Ice ghost collider at y=-201.46..-201.21 while root remained at (-13.5,-5.0)!
        iter5_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "terrain": [],
            "pieces": [
                {
                    "name": "Flamethrower", "x": -17.0, "y": -5.0, "rot": 90, "w": 1.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-17.5, -5.5, -16.5, -4.5]},
                },
                {
                    "name": "Ball Launcher", "x": -8.0, "y": -5.0, "rot": 0, "w": 1.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-8.5, -5.5, -7.5, -4.5]},
                },
                {
                    "name": "Double Ice", "x": -13.5, "y": -5.0, "rot": 0, "w": 1.0, "h": 0.3,
                    "geometry": {"occupiedBounds": [-14.5, -201.463, -13.5, -201.213]},
                },
            ],
        }

        # A2-Win: fallen Double Ice ghost collider MUST be filtered out by slim_map and _build_wire_map
        slim = orchestrator.slim_map(iter5_mp)
        wire = cli_pilots._build_wire_map(iter5_mp)
        self.assertEqual([p["name"] for p in slim["pieces"]], ["Flamethrower", "Ball Launcher"])
        self.assertEqual([p["name"] for p in wire["pieces"]], ["Flamethrower", "Ball Launcher"])

        # A1-Win: exact UCH BombKillzone half-extents (Bomb Mini=0.50, 3x3 Bomb=1.45, Bomb Mega=2.45)
        self.assertAlmostEqual(orchestrator._bomb_blast_half("Bomb Mini"), 0.45)
        self.assertAlmostEqual(orchestrator._bomb_blast_half("3x3 Bomb"), 1.45)
        self.assertAlmostEqual(orchestrator._bomb_blast_half("Bomb Mega"), 2.45)
        self.assertEqual(orchestrator._bomb_blast_half("Spraypaint"), 0.0)

        # Iter 5 whiff positions MUST NOT falsely claim to hit Flamethrower@(-17,-5) or Ball Launcher@(-8,-5)!
        self.assertEqual(orchestrator._bomb_hits_pieces("Bomb Mini", -14.0, -5.0, iter5_mp), [])
        self.assertEqual(orchestrator._bomb_hits_pieces("3x3 Bomb", -14.0, -5.0, iter5_mp), [])
        self.assertEqual(orchestrator._bomb_hits_pieces("3x3 Bomb", -17.0, -3.0, iter5_mp), [])
        self.assertEqual(orchestrator._bomb_hits_pieces("Bomb Mini", -8.0, -3.0, iter5_mp), [])
        self.assertEqual(orchestrator._bomb_hits_pieces("Spraypaint", -17.0, -5.0, iter5_mp), [])

        # Direct on-target & in-range positions MUST hit!
        self.assertEqual([h["name"] for h in orchestrator._bomb_hits_pieces("Bomb Mini", -17.0, -5.0, iter5_mp)], ["Flamethrower"])
        self.assertEqual([h["name"] for h in orchestrator._bomb_hits_pieces("3x3 Bomb", -17.0, -5.0, iter5_mp)], ["Flamethrower"])
        self.assertEqual([h["name"] for h in orchestrator._bomb_hits_pieces("Bomb Mega", -17.0, -3.0, iter5_mp)], ["Flamethrower"])

        # Nearby air hint at (-17, -4) MUST NOT dedup-block probing exact target (-17, -5),
        # and out-of-range hints at (-14, -5) MUST NOT receive bogus demolish_blockade tag!
        raw_hints = [
            {"id": "h0", "piece": "Bomb Mini", "netId": 901, "slot": 0, "x": -17.0, "y": -4.0, "rot": 0},
            {"id": "h1", "piece": "Bomb Mini", "netId": 901, "slot": 0, "x": -14.0, "y": -5.0, "rot": 0},
        ]
        box = {"open": True, "box": [{"netId": 901, "slot": 0, "name": "Bomb Mini"}]}
        fake_forensics = {
            "spawnBlocked": False,
            "goalBlocked": False,
            "bottleneckZone": {"active": True, "isGap": False, "centerX": -17.0, "centerY": -5.0, "culpritPieces": [{"name": "Flamethrower", "x": -17.0, "y": -5.0}]},
            "blockingPieces": [{"name": "Flamethrower", "x": -17.0, "y": -5.0}],
        }

        def fake_check(path, method="GET", body=None, timeout=5):
            if path.startswith("/placement/check?"):
                from urllib.parse import parse_qs, urlsplit
                qs = parse_qs(urlsplit(path).query)
                px, py = float(qs["x"][0]), float(qs["y"][0])
                hits = [h["name"] for h in orchestrator._bomb_hits_pieces("Bomb Mini", px, py, iter5_mp)]
                return {"ok": True, "canPlace": True, "snapped": [px, py], "rot": 0, "effects": [], "blastVerified": True, "blastTargets": hits}
            return {"ok": True}

        with mock.patch.object(gundam_cockpit.COCKPIT, "last_forensics", return_value=fake_forensics), \
             mock.patch.object(orchestrator, "game", side_effect=fake_check):
            kept, _ = orchestrator._corridor_probe_candidates(1, raw_hints, box, iter5_mp)

        whiff_14 = next((c for c in kept if c["x"] == -14.0 and c["y"] == -5.0), None)
        self.assertIsNotNone(whiff_14)
        self.assertEqual(whiff_14.get("blastTargets"), [])
        self.assertNotEqual(whiff_14.get("forensicTag"), "demolish_blockade")
        self.assertIn("空爆", whiff_14.get("where") or "")

        direct_17 = next((c for c in kept if c["x"] == -17.0 and c["y"] == -5.0), None)
        self.assertIsNotNone(direct_17)
        self.assertEqual(direct_17.get("blastTargets"), ["Flamethrower"])
        self.assertEqual(direct_17.get("forensicTag"), "demolish_blockade")

        # Ranker must place real-hit bomb strictly above whiff bomb!
        ranked = gundam_cockpit.rank_candidates_for_program(kept, iter5_mp, program={"stance": "demolish_blockade"}, forensics=fake_forensics, limit=10)
        self.assertEqual((ranked[0]["x"], ranked[0]["y"]), (-17.0, -5.0))

    def test_fly_by_wire_mcp_empty_waypoints_gets_dijkstra_baseline_and_no_phantom_landings(self):
        import jev_gateway

        # Iter 9 R11 map: 6-Block@[-25.5,-5.0] overhead roof + bridges
        r11_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "terrain": [],
            "pieces": [
                {"name": "6-Block", "x": -25.5, "y": -5.0, "w": 6.0, "h": 1.0, "rot": 0},
                {"name": "5-Block", "x": -14.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "Stairs", "x": -4.5, "y": -9.5, "w": 3.0, "h": 3.0, "rot": 0},
                {"name": "6-Block", "x": 6.0, "y": -9.5, "w": 6.0, "h": 1.0, "rot": 0},
            ],
        }
        p4_wps = jev_gateway.build_baseline_waypoints(r11_mp, spawn=(-29.0, -9.0), program=None)
        self.assertGreaterEqual(len(p4_wps), 4)
        self.assertAlmostEqual(p4_wps[0][0], -25.5, places=1)  # Upper 6-Block roof first!

        # Hallucinated mid-air keyLanding (-19.0, 2.0) MUST NOT inject a phantom air waypoint into Dijkstra!
        geom = jev_gateway._extract_map_geometry(r11_mp, spawn=(-29.0, -9.0))
        wps_with_phantom = jev_gateway._build_piece_bridge_waypoints(
            geom, program={"keyLandings": [[-19.0, 2.0]]}
        )
        self.assertFalse(any(abs(pt[0] - (-19.0)) < 0.5 and pt[1] > 1.0 for pt in wps_with_phantom))

        # routeBias="direct" on a bridged map MUST keep piece_bridge instead of downgrading to blind 3-point direct!
        seat = {"player": 1, "name": "agy-hydrogen", "provider": "jev"}
        with mock.patch.object(
            jev_gateway,
            "decide",
            return_value={"answers": {"route": {"choice": "direct"}, "style": {"choice": "aggressive"}, "emoji": {"choice": "none"}}, "latency_ms": 10},
        ):
            plan = jev_gateway.choose_run_plan(seat, r11_mp, (-29.0, -9.0), program={"routeBias": "direct", "runStyle": "aggressive"})
        self.assertEqual(plan["waypoints"], p4_wps)

        # Seat 2 MCP returning segments with empty waypoints=[] MUST auto-fill clean Dijkstra baseline waypoints!
        class _DummyArena:
            CFG = {"mcp": {"agentTimeoutSec": 20}, "match": {"cliPlacementEnabled": True}}
            ROUND_PLACED = []
            MEMORY = {}
            USAGE = {}
            RECORDER = None
            HUD_DIRTY = threading.Event()
            LOCK = threading.Lock()
            STATE = {"round": 11, "phase": "PLAY", "contestants": []}

            def set_player(self, *a, **kw):
                pass

            def log_event(self, *a, **kw):
                pass

            def public_text(self, s):
                return s

            def current_map(self, prev=None):
                return r11_mp

            def slim_map(self, m):
                return m

            def map_readback(self, m, sp):
                return {}

            def party_context(self, p):
                return {}

        mcp_seat = {"player": 2, "name": "cb-ds", "provider": "mcp"}
        mcp_reply = {
            "plan": "MCP segments without waypoints",
            "style": "normal",
            "waypoints": [],
            "segments": [{"op": "run_to", "targetX": -26.0, "sprint": True}],
        }
        with mock.patch("coplay.mcp_server.BRIDGE.wait_for_decision", return_value=mcp_reply):
            out = coplay._plan_sim_run_for_ai(_DummyArena(), mcp_seat, r11_mp, {}, {2: (-29.0, -9.0)}, {}, 11)
        self.assertEqual(len(out["segments"]), 1)
        self.assertEqual(out["waypoints"], p4_wps)

        # P4 pure-Jev control group strictly retains segments=[] and baseline Dijkstra waypoints!
        p4_seat = {"player": 4, "name": "jev-pure", "provider": "jev", "cliEnabled": False}
        with mock.patch.object(
            jev_gateway,
            "decide",
            return_value={"answers": {"route": {"choice": "piece_bridge"}, "style": {"choice": "normal"}, "emoji": {"choice": "none"}}, "latency_ms": 12},
        ):
            out_p4 = coplay._plan_sim_run_for_ai(_DummyArena(), p4_seat, r11_mp, {}, {4: (-29.0, -9.0)}, {}, 11)
        self.assertEqual(out_p4["segments"], [])
        self.assertEqual(out_p4["waypoints"], p4_wps)

    def test_r09_pinch_forensics_blames_stairs_not_supporting_6block_floor(self):
        """Exact R09 match_20261126_100217 repro: 6-Block@(-21.5,-9) pinched under Stairs@(-21.5,-5.5,rot=180)."""
        r09_mp = {
            "spawn": {"x": -29.03, "y": -9.07},
            "goal": {"x": 18.61, "y": -9.75},
            "terrain": [],
            "pieces": [
                {
                    "name": "Treadmill (Glue 1)", "x": -26.0, "y": -9.0, "rot": 0, "w": 3.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-27.5, -9.5, -24.5, -8.5], "solidSubBoxes": [[-27.5, -9.5, -24.5, -8.5]]},
                },
                {
                    "name": "6-Block", "x": -21.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-24.5, -9.5, -18.5, -8.5], "solidSubBoxes": [[-24.5, -9.5, -18.5, -8.5]]},
                },
                {
                    "name": "Stairs", "x": -21.5, "y": -5.5, "rot": 180, "w": 4.0, "h": 4.0,
                    "geometry": {
                        "occupiedBounds": [-23.5, -7.5, -19.5, -3.5],
                        "solidSubBoxes": [
                            [-23.5, -4.5, -22.5, -3.5],
                            [-22.5, -5.5, -21.5, -4.5],
                            [-21.5, -6.5, -20.5, -5.5],
                            [-20.5, -7.5, -19.5, -6.5],
                        ],
                    },
                },
                {
                    "name": "6-Block", "x": -16.5, "y": -5.0, "rot": 180, "w": 6.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-19.5, -5.5, -13.5, -4.5], "solidSubBoxes": [[-19.5, -5.5, -13.5, -4.5]]},
                },
            ],
        }
        roster = [
            {"player": 1, "name": "agy-hydrogen"},
            {"player": 2, "name": "cb-ds"},
            {"player": 3, "name": "mmx-m31f"},
            {"player": 4, "name": "jev-pure"},
        ]
        r09_results = [
            {"player": p, "goal": False, "cause": "not moving", "time": 38.03, "end": [-21.07, -8.07]}
            for p in (1, 2, 3, 4)
        ]
        cockpit = gundam_cockpit.CockpitRegistry()
        an = cockpit.record_round_analysis(9, r09_results, {1: 21, 2: 0, 3: 6, 4: 0}, roster, mp=r09_mp)
        fr = an["forensics"]
        self.assertEqual(an["outcomeType"], "bottleneck_blocked")
        self.assertTrue(fr["blockingPieces"])
        self.assertEqual(fr["blockingPieces"][0]["name"], "Stairs")
        self.assertEqual(fr["blockingPieces"][0]["reason"], "pinch_blocker")
        self.assertEqual(fr["blockingPieces"][0]["clearance"], 1.0)
        # Supporting floor 6-Block@(-21.5,-9.0) MUST NEVER be blamed in blockingPieces or killerOrBlocker!
        self.assertFalse(any(bp["name"] == "6-Block" and abs(bp["y"] - (-9.0)) < 0.5 for bp in fr["blockingPieces"]))
        for pf in fr["players"]:
            self.assertEqual(pf["killerOrBlocker"]["name"], "Stairs")
        self.assertTrue(any(sf["name"] == "6-Block" and abs(sf["y"] - (-9.0)) < 0.5 for sf in fr["supportingFloors"]))
        self.assertIn("严禁误炸脚下承重桥", fr["alert"])

    def test_r10_bomb_annotation_flags_bridge_only_and_prioritizes_stairs_demolish(self):
        """Exact R10 repro: Bomb Mini@(-22,-9) hitting floor 6-Block MUST get destroysBridgeOnly, NOT demolish_blockade."""
        r10_mp = {
            "spawn": {"x": -29.03, "y": -9.07},
            "goal": {"x": 18.61, "y": -9.75},
            "terrain": [],
            "pieces": [
                {
                    "name": "6-Block", "x": -21.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-24.5, -9.5, -18.5, -8.5], "solidSubBoxes": [[-24.5, -9.5, -18.5, -8.5]]},
                },
                {
                    "name": "Stairs", "x": -21.5, "y": -5.5, "rot": 180, "w": 4.0, "h": 4.0,
                    "geometry": {"occupiedBounds": [-23.5, -7.5, -19.5, -3.5], "solidSubBoxes": [[-20.5, -7.5, -19.5, -6.5]]},
                },
            ],
        }
        fake_fr = {
            "round": 9,
            "outcomeType": "bottleneck_blocked",
            "spawnBlocked": False,
            "goalBlocked": False,
            "blockingPieces": [{"name": "Stairs", "x": -21.5, "y": -5.5, "rot": 180, "reason": "pinch_blocker"}],
            "supportingFloors": [{"name": "6-Block", "x": -21.5, "y": -9.0, "rot": 0, "top": -8.5, "left": -24.5, "right": -18.5}],
            "bottleneckZone": {"active": True, "isGap": False, "centerX": -21.1, "centerY": -8.1, "culpritPieces": [{"name": "Stairs", "x": -21.5, "y": -5.5}]},
        }
        raw_cands = [
            {"id": "b_floor", "piece": "Bomb Mini", "netId": 900, "slot": 0, "x": -22.0, "y": -9.0, "rot": 0, "blastVerified": True, "blastTargets": ["6-Block"]},
            {"id": "b_stairs", "piece": "Bomb Mini", "netId": 900, "slot": 0, "x": -21.5, "y": -5.5, "rot": 0, "blastVerified": True, "blastTargets": ["Stairs"]},
        ]
        box = {"open": True, "box": [{"netId": 900, "slot": 0, "name": "Bomb Mini"}]}
        with mock.patch.object(gundam_cockpit.COCKPIT, "last_forensics", return_value=fake_fr), \
             mock.patch.object(orchestrator, "game", return_value={"ok": True, "canPlace": False}):
            kept, _ = orchestrator._corridor_probe_candidates(1, raw_cands, box, r10_mp)
        by_id = {c["id"]: c for c in kept}
        self.assertTrue(by_id["b_floor"].get("destroysBridgeOnly"))
        self.assertNotEqual(by_id["b_floor"].get("forensicTag"), "demolish_blockade")
        self.assertIn("仅炸毁支撑桥面", by_id["b_floor"].get("where", ""))
        self.assertEqual(by_id["b_stairs"].get("forensicTag"), "demolish_blockade")
        self.assertFalse(by_id["b_stairs"].get("destroysBridgeOnly", False))

        ranked = gundam_cockpit.rank_candidates_for_program(kept, r10_mp, forensics=fake_fr)
        self.assertEqual(ranked[0]["id"], "b_stairs")

    def test_jev_pinch_aware_dijkstra_routes_over_rev_stairs_not_through_pinch(self):
        """S1 live lab repro: Dijkstra MUST route UP over Stairs top (-21.5,-3.5) -> 6-Block(-16.5,-5.0), NOT through pinch."""
        import jev_gateway
        s1_mp = {
            "spawn": {"x": -29.03, "y": -9.07},
            "goal": {"x": 18.61, "y": -9.75},
            "terrain": [],
            "pieces": [
                {
                    "name": "6-Block", "x": -21.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-24.5, -9.5, -18.5, -8.5], "solidSubBoxes": [[-24.5, -9.5, -18.5, -8.5]]},
                },
                {
                    "name": "Stairs", "x": -21.5, "y": -5.5, "rot": 180, "w": 4.0, "h": 4.0,
                    "geometry": {
                        "occupiedBounds": [-23.5, -7.5, -19.5, -3.5],
                        "solidSubBoxes": [
                            [-23.5, -4.5, -22.5, -3.5],
                            [-22.5, -5.5, -21.5, -4.5],
                            [-21.5, -6.5, -20.5, -5.5],
                            [-20.5, -7.5, -19.5, -6.5],
                        ],
                    },
                },
                {
                    "name": "6-Block", "x": -16.5, "y": -5.0, "rot": 0, "w": 6.0, "h": 1.0,
                    "geometry": {"occupiedBounds": [-19.5, -5.5, -13.5, -4.5], "solidSubBoxes": [[-19.5, -5.5, -13.5, -4.5]]},
                },
                {"name": "6-Block", "x": -11.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0},
                {"name": "6-Block", "x": -1.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0},
                {"name": "6-Block", "x": 8.5, "y": -9.0, "rot": 0, "w": 6.0, "h": 1.0},
            ],
        }
        wps = jev_gateway.build_baseline_waypoints(s1_mp)
        # Must NOT contain the dead-end pinched center [-21.5, -7.85], and MUST climb high (>= -4.5) over Stairs/6-Block!
        self.assertNotIn([-21.5, -7.85], wps)
        self.assertTrue(any(p[1] >= -4.5 for p in wps), f"Expected high bypass waypoint over Stairs, got {wps}")

    def test_ground_truth_classification_glue_platforms_and_directions(self):
        import jev_gateway
        for safe_glue in (
            "Ferris Wheel (Glue 3)", "Floating Platform (Glue 1)", "Horizontal Moving Platform (Glue 2)",
            "LongDistanceMove (Glue 1)", "DiagonalMover(Glue1)", "SmoothRotate(Glue2)", "Spinning Tire (Glue 1)",
            "UpBlower", "Trap Door", "PaperAirplaneShooter",
        ):
            self.assertEqual(gundam_cockpit.classify_piece(safe_glue), "bridge", safe_glue)
        for real_trap in ("Thwomp", "Beehive", "Spinning Death", "SwingingAxe", "Ball Launcher", "PunchingBlock"):
            self.assertEqual(gundam_cockpit.classify_piece(real_trap), "trap", real_trap)
            self.assertFalse(coplay._is_bridge_piece(real_trap), real_trap)
        for paint in ("Spraypaint", "Small Spraypaint", "Large Spraypaint"):
            self.assertEqual(gundam_cockpit.classify_piece(paint), "other", paint)
            self.assertEqual(orchestrator._bomb_blast_half(paint), 0.0, paint)
            self.assertFalse(coplay._is_bomb_piece(paint), paint)
        self.assertEqual(orchestrator._bomb_blast_half("Bomb Mini"), 0.45)
        # One Way Door ground-truth orientation (verified in Unity + S3a/S3b live physics!)
        ow0 = jev_gateway._infer_piece_effects({"name": "One Way Door", "rot": 0})
        ow180 = jev_gateway._infer_piece_effects({"name": "One Way Door", "rot": 180})
        self.assertEqual(ow0[0]["label"], "左")
        self.assertEqual(ow180[0]["label"], "右")
        # Map geometry places (Glue 3) Ferris Wheel in helpers, NOT hazards, and Thwomp/Beehive in hazards!
        geom = jev_gateway._extract_map_geometry({
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "Ferris Wheel (Glue 3)", "x": 2.0, "y": -7.0, "rot": 0, "w": 7.0, "h": 6.0},
                {"name": "Thwomp", "x": -10.0, "y": -3.0, "rot": 0, "w": 2.0, "h": 1.3},
                {"name": "Beehive", "x": -5.0, "y": -7.0, "rot": 0, "w": 1.5, "h": 1.5},
            ],
        })
        self.assertIn("Ferris Wheel (Glue 3)", [h["name"] for h in geom["helpers"]])
        self.assertNotIn("Ferris Wheel (Glue 3)", [h["name"] for h in geom["hazards"]])
        self.assertIn("Thwomp", [h["name"] for h in geom["hazards"]])
        self.assertIn("Beehive", [h["name"] for h in geom["hazards"]])

    def test_hud_waiting_state_retargets_active_player_and_banner(self):
        orig_contestants = orchestrator.STATE.get("contestants")
        orig_active = orchestrator.STATE.get("activePlayer")
        try:
            with orchestrator.LOCK:
                orchestrator.STATE["contestants"] = [
                    {"player": 1, "name": "agy-hydrogen", "status": "THINKING", "attempts": 0, "maxAttempts": 1, "statusSince": time.time() - 5},
                    {"player": 2, "name": "cb-ds", "status": "THINKING", "attempts": 0, "maxAttempts": 1, "statusSince": time.time() - 12},
                ]
                orchestrator.STATE["activePlayer"] = 1
            # When P1 finishes READY, activePlayer MUST immediately hand over to still-thinking P2 cb-ds!
            orchestrator.set_player(1, status="READY", actionCaption="CLI 5.0s")
            self.assertEqual(orchestrator.STATE["activePlayer"], 2)

            pushed = {}
            def fake_game(path, method="GET", body=None, timeout=4):
                if path == "/hud":
                    pushed["body"] = body
                return {"ok": True}

            with mock.patch.object(orchestrator, "game", side_effect=fake_game):
                orchestrator.push_hud()
            p_map = {p["player"]: p for p in pushed["body"]["players"]}
            self.assertFalse(p_map[1]["thinking"])
            self.assertTrue(p_map[2]["thinking"])
            self.assertGreaterEqual(p_map[2]["statusAge"], 10.0)

            # Banner update helper clearly lists remaining waiting seat(s)
            banners = []
            class _HudArena:
                LOCK = threading.Lock()
                STATE = {"statusText": "", "activePlayer": 1}
                HUD_DIRTY = threading.Event()
                def push_hud(self): pass
                def game(self, path, method="GET", body=None, timeout=3):
                    banners.append(body)
                    return {"ok": True}

            ha = _HudArena()
            coplay._update_waiting_banner(ha, 1, "重规划", [{"player": 2, "name": "cb-ds"}], push_sim_banner=True)
            self.assertIn("等待重规划: cb-ds", ha.STATE["statusText"])
            self.assertEqual(ha.STATE["activePlayer"], 2)
            self.assertEqual(banners[-1]["banner"], "等待重规划: cb-ds")
        finally:
            with orchestrator.LOCK:
                orchestrator.STATE["contestants"] = orig_contestants
                orchestrator.STATE["activePlayer"] = orig_active

    def test_launch_game_visible_prefers_steam_and_recovers_from_hidden_exebox_desktop(self):
        import sys
        popen_calls = []
        with mock.patch.object(orchestrator, "_find_steam_exe", return_value=r"C:\Program Files (x86)\Steam\steam.exe"), \
             mock.patch.object(orchestrator.subprocess, "Popen", side_effect=lambda cmd, **kw: popen_calls.append(cmd)):
            orchestrator._launch_game_visible()
        if sys.platform == "darwin":
            self.assertEqual(popen_calls, [["open", "steam://rungameid/386940"]])
        else:
            self.assertEqual(popen_calls, [[r"C:\Program Files (x86)\Steam\steam.exe", "steam://rungameid/386940"]])

        # When /window reports a hidden sandbox desktop ('exebox-...'), Windows ensure_visible_game_window MUST relaunch via Steam!
        relaunch_calls = []
        game_calls = []
        def fake_game(path, method="GET", body=None, timeout=4):
            game_calls.append(path)
            if path == "/window":
                return {"ok": True, "desktop": "exebox-HIDDEN", "visible": True, "iconic": False}
            if path == "/window?restore=1":
                return {"ok": True, "desktop": "Default", "visible": True, "iconic": False}
            return {"ok": True}

        with mock.patch.object(orchestrator.os, "name", "nt"), \
             mock.patch.object(orchestrator, "game", side_effect=fake_game), \
             mock.patch.object(orchestrator, "_find_steam_exe", return_value=r"C:\Program Files (x86)\Steam\steam.exe"), \
             mock.patch.object(orchestrator.subprocess, "run"), \
             mock.patch.object(orchestrator.time, "sleep"), \
             mock.patch.object(orchestrator, "_launch_game_visible", side_effect=lambda: relaunch_calls.append(1)), \
             mock.patch.object(orchestrator, "wait_health"):
            win = orchestrator.ensure_visible_game_window(allow_relaunch=True)
        self.assertEqual(len(relaunch_calls), 1)
        self.assertEqual(win["desktop"], "Default")
        self.assertIn("/window?restore=1", game_calls)


if __name__ == "__main__":
    unittest.main()
