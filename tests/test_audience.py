import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import audience


class AudienceTests(unittest.TestCase):
    def test_missing_confirmation_is_waiting_not_a_failed_placement(self):
        pending = audience.ticker("马仔 放置确认未到：请求已发送，但未收到放置确认")
        self.assertIn("正在核对", pending)
        self.assertNotIn("失败", pending)
        confirmed = audience.ticker("马仔：游戏已完成本轮放置，按游戏状态继续，避免重复提交")
        self.assertIn("已确认", confirmed)

    def test_placement_copy_uses_known_chinese_name_without_coordinates(self):
        result = audience.ticker("蛇爷 放下 Stairs @ [-3.5, 3.5]")
        self.assertIn("楼梯", result)
        self.assertNotIn("-3.5", result)
        self.assertNotIn("Stairs", result)

    def test_unknown_cause_does_not_invent_a_killer_or_a_death(self):
        self.assertEqual(audience.cue_detail("熊猫 · UnknownHazard"), "熊猫 · 这次没能通过")
        self.assertNotIn("死亡", audience.ticker("熊猫 尝试 2 → stuck not moving"))
        self.assertIn("到旗", audience.ticker("熊猫 尝试 2 → goal "))

    def test_settlement_json_does_not_enter_spectator_caption(self):
        self.assertNotIn("{", audience.ticker('回合结算 {"ok":true}'))
        self.assertNotIn("[", audience.ticker('比赛结束 {"1":0}'))

    def test_precheck_keeps_the_confirmed_reason_without_coordinate_noise(self):
        result = audience.ticker("铁皮 落点预检未通过：道具与已有物体重叠（请求 [-4, 3]，吸附 [-4, 3]）")
        self.assertIn("重叠", result)
        self.assertNotIn("请求", result)


if __name__ == "__main__":
    unittest.main()
