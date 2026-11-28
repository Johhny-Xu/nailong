import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import knowledge
import orchestrator as arena


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.original = knowledge.CATALOG
        self.items = json.loads((Path(__file__).resolve().parents[1] / "tournament/piece_catalog.json").read_text(encoding="utf-8"))["pieces"]
        knowledge.install(self.items)

    def tearDown(self):
        knowledge.CATALOG = self.original

    def test_installed_game_catalog_has_a_sourced_entry_for_every_piece(self):
        self.assertEqual(len(self.items), 104)
        self.assertFalse([x["name"] for x in self.items if knowledge.describe(x)["source"] == "待核实"])

    def test_bale_and_barrel_are_not_described_as_bouncing_or_rolling(self):
        for name in ("Hay Bale", "Barrel"):
            info = knowledge.describe({"name": name})
            self.assertIn("静态", info["effect"])
            self.assertEqual(info["parameters"], [])

    def test_cannon_and_spraypaint_do_not_inherit_the_wrong_mechanic(self):
        self.assertIn("角色", knowledge.describe({"name": "Cannon"})["effect"])
        paint = knowledge.describe({"name": "Spraypaint"})
        self.assertIn("染色", paint["effect"])
        self.assertNotIn("拆除", paint["effect"])

    def test_only_offered_pieces_enter_box_briefing_and_runtime_values_win(self):
        selected = knowledge.offered([{"name": "Spring", "slot": 4, "w": 2, "h": .9}])
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["slot"], 4)
        self.assertEqual(next(x["value"] for x in selected[0]["parameters"] if x["field"] == "Strength"), "17.83")

    def test_unknown_piece_is_explicitly_unknown(self):
        info = knowledge.describe({"name": "Future Unseen Piece"})
        self.assertEqual(info["source"], "待核实")

    def test_latest_map_replaces_prebuild_map_and_keeps_rotations(self):
        old = {"terrain": [], "pieces": []}
        new = {"terrain": [], "pieces": [{"name": "Spring", "sourceName": "Spring", "x": 2, "y": 3, "w": 2, "h": .9, "rot": 90}]}
        with patch.object(arena, "game", return_value=new):
            current = arena.current_map(old)
        self.assertEqual(arena.slim_map(current)["pieces"][0]["rot"], 90)
        self.assertEqual(len(arena.slim_map(current)["pieces"]), 1)

    def test_model_placement_request_contains_actual_offer_mechanics(self):
        spec = {"id": "test", "player": 1, "name": "测试选手", "provider": "openai", "apiKey": "test-only"}
        box = {"box": [{"name": "Cannon", "slot": 1}]}
        with patch.object(arena, "KICKED", set()), patch.object(arena, "FORFEIT", set()), patch.object(arena, "level_view", return_value={}), patch.object(arena, "current_map", return_value={}), patch.object(arena, "game", return_value=box), patch.object(arena, "set_player"), patch.object(arena, "log_event"), patch.object(arena, "ask_model", return_value={"ok": True, "obj": {"action": "skip"}}) as model:
            arena.place_or_skip(spec, box, {})
        payload = json.loads(model.call_args.args[2])
        self.assertEqual(len(payload["box"]), 1)
        self.assertIn("角色", payload["box"][0]["effect"])
        self.assertIsInstance(payload["output"]["x"], str)


if __name__ == "__main__":
    unittest.main()
