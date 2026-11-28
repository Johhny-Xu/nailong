"""Tests for live AI emotes, autonomous emote responses, live battle speech,
broadcast video editing, and the LAN MCP server / Agent bridge."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tournament"))
import banter
import coplay
import gundam_cockpit
import hw_codec
import jev_gateway
import live_social
import mcp_server
import orchestrator as arena
import recording
import video_editor
import voice_dubbing


class LiveSocialTests(unittest.TestCase):
    def sample_cfg(self):
        return {
            "match": {
                "rounds": 3, "attemptsPerRound": 3, "winScore": 15, "level": "FARM",
                "playMode": "simultaneous", "emoteResponsesEnabled": True, "liveSpeechEnabled": True,
            },
            "contestants": [
                {"id": "p1", "name": "玩家1", "player": 1, "provider": "human", "character": "SNAKE", "color": "#4ade80", "persona": ""},
                {"id": "p2", "name": "DeepSeek", "player": 2, "provider": "openai", "model": "deepseek-chat", "apiKey": "sk-test", "character": "PANDA", "color": "#fb923c", "persona": "嘴硬爱秀"},
                {"id": "p3", "name": "本地AI", "player": 3, "provider": "fake", "model": "smart-bot", "character": "ROBOT", "color": "#60a5fa", "persona": "稳健"},
            ],
        }

    def test_parse_emote_decision_supports_respond_true_and_silent_false(self):
        yes = banter.parse_emote_decision({"respond": True, "emoji": "playingcool", "say": "下把看我操作！"})
        self.assertTrue(yes["respond"])
        self.assertEqual(yes["emoji"], "playingcool")
        self.assertEqual(yes["text"], "下把看我操作！")

        emoji_only = banter.parse_emote_decision({"respond": True, "emoji": "lol", "say": ""})
        self.assertTrue(emoji_only["respond"])
        self.assertEqual(emoji_only["emoji"], "lol")
        self.assertEqual(emoji_only["text"], "")

        no = banter.parse_emote_decision({"respond": False, "emoji": "lol", "say": "不该发"})
        self.assertFalse(no["respond"])

        empty_yes = banter.parse_emote_decision({"respond": True, "emoji": "", "say": ""})
        self.assertFalse(empty_yes["respond"])

    def test_parse_situation_speech_supports_speak_true_and_false(self):
        yes = banter.parse_situation_speech({"speak": True, "say": "差点就踩到尖刺了！", "emoji": "scared", "to": 1})
        self.assertTrue(yes["speak"])
        self.assertEqual(yes["emoji"], "scared")
        self.assertEqual(yes["to"], 1)

        no = banter.parse_situation_speech({"speak": False})
        self.assertFalse(no["speak"])

    def test_llm_autonomously_chooses_whether_to_respond_to_emote(self):
        cfg = self.sample_cfg()
        social = live_social.LiveSocialEngine()
        emitted = []

        def fake_emit(speaker, line, target, match_id, rnd, spectator=False, evidence_ref=None):
            item = {"id": str(time.time_ns()), "player": speaker["player"], "name": speaker["name"],
                    "emoji": line["emoji"], "text": line["text"], "to": target, "round": rnd, "at": time.time()}
            emitted.append(item)
            arena.STATE["chat"].append(item)
            return True

        # Case 1: LLM chooses respond=True with an emoji + reply
        def fake_converse_yes(*args, **kwargs):
            return {"text": '{"respond":true,"emoji":"playingcool","say":"别笑，马上反超你！"}', "prompt": 10, "completion": 8, "ms": 50}

        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.object(arena, "emit_chat", side_effect=fake_emit), \
             patch.object(live_social.brain, "converse", side_effect=fake_converse_yes):
            arena.STOP.clear()
            arena.PAUSE.clear()
            arena.STATE["matchId"] = "m1"
            arena.STATE["round"] = 1
            arena.STATE["phase"] = "PLAY"
            arena.STATE["chat"] = []
            arena.init_contestants()

            res = social.send_emote(arena, 1, emoji="lol", text="哈哈哈哈")
            self.assertTrue(res["ok"])
            # Evaluate LLM response synchronously via _llm_emote_decision
            decision_yes = social._llm_emote_decision(arena, cfg["contestants"][1], cfg["contestants"][0], res["item"], "m1", 1, "PLAY", {1: 3, 2: 0}, [])
            self.assertTrue(decision_yes["respond"])
            self.assertEqual(decision_yes["emoji"], "playingcool")

        # Case 2: LLM chooses respond=False (stays silent!)
        def fake_converse_no(*args, **kwargs):
            return {"text": '{"respond":false}', "prompt": 10, "completion": 4, "ms": 40}

        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(live_social.brain, "converse", side_effect=fake_converse_no):
            decision_no = social._llm_emote_decision(arena, cfg["contestants"][1], cfg["contestants"][0], {"emoji": "lol", "text": "", "to": 0}, "m1", 1, "PLAY", {1: 3, 2: 0}, [])
            self.assertFalse(decision_no["respond"])

    def test_live_situation_speech_generates_contextual_output(self):
        social = live_social.LiveSocialEngine()
        speaker = {"player": 3, "name": "本地AI", "provider": "fake", "persona": "稳健"}
        actor = {"player": 1, "name": "玩家1", "provider": "human"}
        speech = social.local_situation_speech(speaker, actor, "trap_placed", {"piece": "电锯"})
        self.assertTrue(speech["speak"])
        self.assertIn("电锯", speech["text"])
        self.assertIn(speech["emoji"], banter.REACTIONS)


class VideoEditorTests(unittest.TestCase):
    def test_remap_time_shifts_timestamps_across_removed_waits(self):
        removed = [[2.0, 5.0], [10.0, 14.0]]
        self.assertAlmostEqual(video_editor.remap_time(1.5, removed), 1.5)
        self.assertAlmostEqual(video_editor.remap_time(3.5, removed), 2.0)
        self.assertAlmostEqual(video_editor.remap_time(7.0, removed), 4.0)
        self.assertAlmostEqual(video_editor.remap_time(16.0, removed), 9.0)

    def test_build_ass_subtitles_and_highlight_windows(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "summary.json").write_text(json.dumps({"scores": {"1": 6, "2": 3}}), encoding="utf-8")
            (d / "replay.json").write_text(json.dumps({
                "config": {
                    "match": {"playMode": "simultaneous"},
                    "contestants": [
                        {"player": 1, "name": "玩家1", "provider": "human", "color": "#4ade80"},
                        {"player": 2, "name": "DeepSeek", "provider": "openai", "color": "#fb923c"},
                    ],
                }
            }), encoding="utf-8")
            events = [
                {"t": 1.0, "kind": "round_start", "round": 1, "label": "第 1 轮 · 人机同场共玩"},
                {"t": 4.2, "kind": "place", "player": 2, "name": "DeepSeek", "piece": "电锯"},
                {"t": 8.0, "kind": "chat", "player": 2, "name": "DeepSeek", "color": "#fb923c", "emoji": "lol", "text": "试试我刚放的电锯！", "to": 1},
                {"t": 11.5, "kind": "goal", "player": 1, "name": "玩家1", "color": "#4ade80", "rank": 1, "time": 2.35},
            ]
            ass = video_editor.build_ass_subtitles(d, events, duration=20.0)
            self.assertIn("人机同场共玩实况", ass)
            self.assertIn("试试我刚放的电锯！", ass)
            self.assertIn("第1个到旗", ass)
            self.assertIn("本场冠军：玩家1", ass)
            windows = video_editor.select_highlight_windows(events, duration=20.0, target_seconds=12.0)
            self.assertTrue(len(windows) >= 1)
            self.assertTrue(all(a < b for a, b in windows))

    def test_ffmpeg_discovery_finds_installed_binary(self):
        self.assertIsNotNone(recording.ffmpeg_path())
        self.assertIsNotNone(recording.ffprobe_path())

    def test_hw_codec_prefers_gpu_and_supports_cpu_override(self):
        import sys
        gpu_prof = hw_codec.detect(recording.ffmpeg_path(), force_refresh=True)
        if gpu_prof["gpu"]:
            self.assertIn(gpu_prof["encoder"], ("h264_nvenc", "h264_amf", "h264_qsv", "h264_mf", "h264_videotoolbox", "h264_vaapi"))
            self.assertIn(gpu_prof["decoder"], ("cuda", "d3d11va", "dxva2", "qsv", "videotoolbox", "vaapi"))
        elif sys.platform in ("win32", "darwin"):
            self.fail(f"Expected hardware codec on {sys.platform}, got {gpu_prof}")
        with patch.dict("os.environ", {"ARENA_VIDEO_CODEC": "cpu"}):
            cpu_prof = hw_codec.detect(recording.ffmpeg_path(), force_refresh=True)
            self.assertFalse(cpu_prof["gpu"])
            self.assertEqual(cpu_prof["encoder"], "libx264")


class MCPServerAndBridgeTests(unittest.TestCase):
    def sample_cfg(self):
        return {
            "match": {"rounds": 3, "attemptsPerRound": 3, "winScore": 15, "level": "FARM", "playMode": "simultaneous", "emoteResponsesEnabled": False},
            "contestants": [
                {"id": "p1", "name": "玩家1", "player": 1, "provider": "human", "character": "SNAKE", "color": "#4ade80", "persona": "", "apiKey": ""},
                {"id": "p2", "name": "外部Agent", "player": 2, "provider": "mcp", "character": "PANDA", "color": "#fb923c", "persona": "", "apiKey": ""},
                {"id": "p3", "name": "云端AI", "player": 3, "provider": "openai", "model": "gpt-4o", "character": "ROBOT", "color": "#60a5fa", "persona": "", "apiKey": "sk-secret-must-never-leak"},
            ],
        }

    def post_json(self, url, obj, token="", session_id=""):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(url, data=json.dumps(obj).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_mcp_http_protocol_auth_tools_resources_and_bridge_control(self):
        cfg = self.sample_cfg()
        mcp_server.BRIDGE.reset_pending()
        live_social.SOCIAL.reset()

        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.object(arena, "game", return_value={"ok": True, "terrain": [], "pieces": []}):
            arena.STOP.clear()
            arena.PAUSE.clear()
            arena.STATE["matchId"] = "mcp-test"
            arena.STATE["round"] = 1
            arena.STATE["phase"] = "PLACE"
            arena.STATE["chat"] = []
            arena.init_contestants()

            srv = mcp_server.MCPServer(arena, host="127.0.0.1", port=0, token="lan-secret-123")
            info = srv.start()
            base = "http://127.0.0.1:%d" % info["port"]
            try:
                # 1. Unauthorized rejected
                with self.assertRaises(urllib.error.HTTPError) as err:
                    self.post_json(base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
                self.assertEqual(err.exception.code, 401)

                # 2. Initialize & tools/list & resources/list
                code, init_res = self.post_json(base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"}, token="lan-secret-123")
                self.assertEqual(code, 200)
                self.assertEqual(init_res["result"]["serverInfo"]["name"], "uch-ai-arena-mcp")

                _, tools_res = self.post_json(base + "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token="lan-secret-123")
                tool_names = {t["name"] for t in tools_res["result"]["tools"]}
                self.assertTrue({"get_match_state", "claim_seat", "place_piece", "submit_run_plan", "send_emote", "respond_to_emote", "send_live_input"}.issubset(tool_names))

                # 3. Claim MCP seat
                _, claim_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "claim_seat", "arguments": {"agentName": "LAN-Claude"}},
                }, token="lan-secret-123")
                claim_data = json.loads(claim_res["result"]["content"][0]["text"])
                self.assertTrue(claim_data["ok"])
                self.assertEqual(claim_data["player"], 2)

                # 4. Secrets never leak via get_match_state or arena://state
                _, state_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "get_match_state", "arguments": {}},
                }, token="lan-secret-123")
                self.assertNotIn("sk-secret-must-never-leak", state_res["result"]["content"][0]["text"])

                # 5. Send emote via MCP & verify visible in arena://chat
                _, emote_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "send_emote", "arguments": {"player": 2, "emoji": "playingcool", "say": "局域网Agent已接管！"}},
                }, token="lan-secret-123")
                emote_data = json.loads(emote_res["result"]["content"][0]["text"])
                self.assertTrue(emote_data["ok"])

                _, chat_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 6, "method": "resources/read",
                    "params": {"uri": "arena://chat"},
                }, token="lan-secret-123")
                self.assertIn("局域网Agent已接管！", chat_res["result"]["contents"][0]["text"])

                # 6. Coordinate a live pending placement decision through AgentBridge
                holder = {}
                def wait_turn():
                    holder["decision"] = mcp_server.BRIDGE.wait_for_decision(
                        arena, 2, "place",
                        {"names": ["5-Block"], "held": None, "candidates": [{"id": "c1", "piece": "5-Block", "x": -10, "y": -3, "rot": 0}]},
                        timeout_sec=5.0,
                    )
                t = threading.Thread(target=wait_turn)
                t.start()
                time.sleep(0.1)
                _, place_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                    "params": {"name": "place_piece", "arguments": {"player": 2, "candidateId": "c1", "plan": "先垫板"}},
                }, token="lan-secret-123")
                t.join(timeout=3)
                place_data = json.loads(place_res["result"]["content"][0]["text"])
                self.assertTrue(place_data["ok"])
                self.assertEqual(holder["decision"]["piece"], "5-Block")
                self.assertEqual(holder["decision"]["x"], -10)

                # 7. Coordinate a live pending run plan through AgentBridge
                holder2 = {}
                def wait_run():
                    holder2["plan"] = mcp_server.BRIDGE.wait_for_decision(arena, 2, "run", {"goal": {"x": 12, "y": 2}}, timeout_sec=5.0)
                t2 = threading.Thread(target=wait_run)
                t2.start()
                time.sleep(0.1)
                _, run_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 8, "method": "tools/call",
                    "params": {"name": "submit_run_plan", "arguments": {"player": 2, "waypoints": [[-8, -2], [12, 2]], "style": "aggressive"}},
                }, token="lan-secret-123")
                t2.join(timeout=3)
                run_data = json.loads(run_res["result"]["content"][0]["text"])
                self.assertTrue(run_data["ok"])
                self.assertEqual(holder2["plan"]["waypoints"], [[-8.0, -2.0], [12.0, 2.0]])
            finally:
                srv.stop()
                mcp_server.BRIDGE.reset_all()

    def test_mcp_screenshot_compression_schemas_validation_and_session_fallback(self):
        import base64
        import io
        from PIL import Image

        cfg = self.sample_cfg()
        mcp_server.BRIDGE.reset_pending()
        live_social.SOCIAL.reset()

        # Build a realistic 1920x1080 colorful PNG (> 100 KB raw PNG) to verify downscale + JPEG compression
        img = Image.new("RGB", (1920, 1080))
        px = img.load()
        for y in range(0, 1080, 4):
            for x in range(0, 1920, 4):
                c = ((x * 37) % 256, (y * 53) % 256, ((x + y) * 19) % 256)
                for dy in range(4):
                    for dx in range(4):
                        px[x + dx, y + dy] = c
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        big_png = buf.getvalue()

        box_calls = []

        def fake_game(path, timeout=5):
            if path.startswith("/screenshot?"):
                return big_png
            if path == "/screenshotinfo":
                return {
                    "view": "game", "left": -20.0, "right": 20.0, "bottom": -11.25, "top": 11.25,
                    "gridSpacing": 0, "width": 1920, "height": 1080,
                    "projection": [0.5, 0.025, 0.0, 0.5, 0.0, -0.044444],
                }
            if path == "/box":
                return {"open": True, "boxesLeft": 2, "box": [], "holding": []}
            return {"ok": True}

        def fake_advice(player):
            box_calls.append(player)
            return {"candidates": [], "notes": []}

        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "game", side_effect=fake_game), \
             patch.object(arena, "placement_advice", side_effect=fake_advice):
            arena.STATE["matchId"] = "mcp-hardening"
            arena.STATE["round"] = 1
            arena.STATE["phase"] = "PLACE"
            arena.init_contestants()

            srv = mcp_server.MCPServer(arena, host="127.0.0.1", port=0, token="")
            info = srv.start()
            base = "http://127.0.0.1:%d" % info["port"]
            sid = "session-manusbot-001"
            try:
                # 1. Schema assertions: 12 emoji enum + full steps object schema + get_screenshot options
                _, tools_res = self.post_json(base + "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, session_id=sid)
                by_name = {t["name"]: t for t in tools_res["result"]["tools"]}
                for tname in ("place_piece", "skip_placement", "submit_run_plan", "send_emote", "respond_to_emote"):
                    enum_vals = by_name[tname]["inputSchema"]["properties"]["emoji"].get("enum")
                    self.assertEqual(len(enum_vals), 12)
                    self.assertIn("lol", enum_vals)
                    self.assertIn("thinking", enum_vals)
                step_item = by_name["submit_run_plan"]["inputSchema"]["properties"]["steps"]["items"]
                self.assertIn("t", step_item["properties"])
                self.assertIn("jump", step_item["properties"])
                self.assertEqual(step_item["required"], ["t"])
                self.assertIn("maxWidth", by_name["get_screenshot"]["inputSchema"]["properties"])

                # 2. Compressed get_screenshot(view="game") -> 1024x576 JPEG <= 200KB & synced screenshotinfo
                _, shot_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "get_screenshot", "arguments": {"view": "game"}},
                }, session_id=sid)
                self.assertFalse(shot_res["result"]["isError"])
                img_block, meta_block = shot_res["result"]["content"]
                self.assertEqual(img_block["mimeType"], "image/jpeg")
                decoded = base64.b64decode(img_block["data"])
                self.assertLessEqual(len(decoded), 200 * 1024)
                meta = json.loads(meta_block["text"])
                self.assertEqual(meta["screenshotinfo"]["width"], 1024)
                self.assertEqual(meta["screenshotinfo"]["height"], 576)
                self.assertEqual(meta["screenshotinfo"]["originalWidth"], 1920)
                self.assertEqual(meta["screenshotinfo"]["projectionSpace"], "normalized_0_1")
                with Image.open(io.BytesIO(decoded)) as out_img:
                    self.assertEqual(out_img.size, (1024, 576))

                # 3. Missing/invalid tool params return clean Chinese isError (no Python KeyError)
                for req_id, tname, bad_args, expect_sub in [
                    (3, "send_emote", {}, "player"),
                    (4, "place_piece", {"player": "bad"}, "整数"),
                    (5, "send_emote", {"player": 2, "emoji": "not_an_emote"}, "emoji"),
                    (6, "respond_to_emote", {"player": 2}, "respond"),
                    (7, "claim_seat", {}, "agentName"),
                    (8, "send_live_input", {"player": 2}, "key"),
                ]:
                    _, err_res = self.post_json(base + "/mcp", {
                        "jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                        "params": {"name": tname, "arguments": bad_args},
                    }, session_id=sid)
                    self.assertNotIn("error", err_res)
                    self.assertTrue(err_res["result"]["isError"])
                    payload = json.loads(err_res["result"]["content"][0]["text"])
                    self.assertFalse(payload["ok"])
                    self.assertIn(expect_sub, payload["error"])
                    self.assertNotIn("KeyError", payload["error"])

                # 4. Unknown resource URI returns JSON-RPC -32002 without repr single quotes
                _, res_err = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 9, "method": "resources/read",
                    "params": {"uri": "arena://does-not-exist"},
                }, session_id=sid)
                self.assertEqual(res_err["error"]["code"], -32002)
                self.assertNotIn("'Unknown", res_err["error"]["message"])
                self.assertIn("arena://does-not-exist", res_err["error"]["message"])

                # 5. Session-based seat fallback on get_box & myPlayer on get_match_state
                _, cl_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 10, "method": "tools/call",
                    "params": {"name": "claim_seat", "arguments": {"agentName": "manusbot"}},
                }, session_id=sid)
                self.assertEqual(json.loads(cl_res["result"]["content"][0]["text"])["player"], 2)

                _, bx_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 11, "method": "tools/call",
                    "params": {"name": "get_box", "arguments": {}},
                }, session_id=sid)
                bx_data = json.loads(bx_res["result"]["content"][0]["text"])
                self.assertEqual(bx_data["player"], 2)
                self.assertEqual(box_calls[-1], 2)

                _, st_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 12, "method": "tools/call",
                    "params": {"name": "get_match_state", "arguments": {}},
                }, session_id=sid)
                st_data = json.loads(st_res["result"]["content"][0]["text"])
                self.assertEqual(st_data["myPlayer"], 2)

                # 6. claim_seat synchronizes display name across contestants[] and send_emote item.name
                _, cl2 = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 13, "method": "tools/call",
                    "params": {"name": "claim_seat", "arguments": {"agentName": "manusbot-jev", "player": 2}},
                }, session_id=sid)
                cl2_data = json.loads(cl2["result"]["content"][0]["text"])
                self.assertEqual(cl2_data["seatName"], "manusbot-jev")
                self.assertEqual(cl2_data["agentName"], "manusbot-jev")

                _, st2 = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 14, "method": "tools/call",
                    "params": {"name": "get_match_state", "arguments": {}},
                }, session_id=sid)
                st2_data = json.loads(st2["result"]["content"][0]["text"])
                p2_row = next(c for c in st2_data["contestants"] if c["player"] == 2)
                self.assertEqual(p2_row["name"], "manusbot-jev")

                _, em2 = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 15, "method": "tools/call",
                    "params": {"name": "send_emote", "arguments": {"player": 2, "emoji": "playingcool", "say": "同步改名测试"}},
                }, session_id=sid)
                em2_data = json.loads(em2["result"]["content"][0]["text"])
                self.assertTrue(em2_data["ok"])
                self.assertEqual(em2_data["item"]["name"], "manusbot-jev")

                # Verify get_match_state.chat includes source & replyTo metadata
                _, rp2 = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 16, "method": "tools/call",
                    "params": {"name": "respond_to_emote", "arguments": {"player": 2, "respond": True, "messageId": em2_data["item"]["id"], "emoji": "lol", "say": "带来源回复"}},
                }, session_id=sid)
                self.assertTrue(json.loads(rp2["result"]["content"][0]["text"])["ok"])
                _, st3 = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 17, "method": "tools/call",
                    "params": {"name": "get_match_state", "arguments": {}},
                }, session_id=sid)
                chat_rows = json.loads(st3["result"]["content"][0]["text"])["chat"]
                self.assertEqual(chat_rows[-1]["source"], "mcp_response")
                self.assertEqual(chat_rows[-1]["replyTo"], em2_data["item"]["id"])
            finally:
                srv.stop()
                mcp_server.BRIDGE.reset_all()

    def test_jev_gateway_multihead_place_run_emote_and_presets(self):
        fake_place_resp = {
            "ok": True,
            "provider": "jev",
            "provider_model": "jev-1.14.0",
            "latency_ms": 245.2,
            "answers": {
                "placement": {"type": "choice", "choice": "c2", "confidence": 0.71},
                "emoji": {"type": "choice", "choice": "lol", "confidence": 0.62},
            },
        }
        fake_run_resp = {
            "ok": True,
            "provider": "jev",
            "provider_model": "jev-1.14.0",
            "latency_ms": 230.0,
            "answers": {
                "route": {"type": "choice", "choice": "high_arc", "confidence": 0.68},
                "style": {"type": "choice", "choice": "aggressive", "confidence": 0.8},
                "emoji": {"type": "choice", "choice": "playingcool", "confidence": 0.55},
            },
        }
        fake_emote_resp = {
            "ok": True,
            "provider": "jev",
            "answers": {
                "respond": {"type": "choice", "choice": "yes", "confidence": 0.77},
                "emoji": {"type": "choice", "choice": "respect", "confidence": 0.66},
                "with_text": {"type": "choice", "choice": "text", "confidence": 0.6},
            },
        }
        seat = {"player": 1, "name": "jev-trickster", "provider": "jev", "baseUrl": "http://127.0.0.1:9385", "persona": "老六"}
        box_items = [{"name": "WoodPlank", "netId": 10, "slot": 0}, {"name": "Spikes", "netId": 11, "slot": 1}]
        cands = [
            {"id": "c1", "piece": "WoodPlank", "netId": 10, "slot": 0, "x": -4, "y": 0, "rot": 0},
            {"id": "c2", "piece": "Spikes", "netId": 11, "slot": 1, "x": 6, "y": 1, "rot": 0},
        ]
        mp = {"spawn": {"x": -15, "y": 0}, "goal": {"x": 15, "y": 2}, "pieces": []}

        with patch.object(jev_gateway, "decide", return_value=fake_place_resp):
            dec = jev_gateway.choose_placement(seat, cands, box_items, mp, rnd=2)
            self.assertEqual(dec["action"], "place")
            self.assertEqual(dec["piece"], "Spikes")
            self.assertEqual(dec["emoji"], "lol")
            self.assertEqual(dec["latencyMs"], 245)

        with patch.object(jev_gateway, "decide", return_value=fake_run_resp):
            plan = jev_gateway.choose_run_plan(seat, mp, [-15, 0])
            self.assertEqual(plan["style"], "aggressive")
            self.assertEqual(plan["emoji"], "playingcool")
            self.assertEqual(len(plan["waypoints"]), 3)

        with patch.object(jev_gateway, "decide", return_value=fake_emote_resp):
            rep = jev_gateway.decide_emote_response(seat, {"player": 2, "name": "manusbot-jev"}, {"emoji": "lol", "text": "哈哈"}, 1, "PLAY", {1: 0, 2: 3})
            self.assertTrue(rep["respond"])
            self.assertEqual(rep["emoji"], "respect")
            self.assertEqual(rep["to"], 2)

        # Verify multi_mcp and jev_arena presets
        base_cfg = self.sample_cfg()
        mcp_cfg = coplay.apply_preset(base_cfg, "multi_mcp")
        self.assertEqual(mcp_cfg["match"]["playMode"], "simultaneous")
        self.assertTrue(all(c["provider"] == "mcp" for c in mcp_cfg["contestants"]))

        jev_cfg = coplay.apply_preset(base_cfg, "jev_arena")
        self.assertEqual(jev_cfg["match"]["playMode"], "simultaneous")
        self.assertEqual(jev_cfg["contestants"][0]["provider"], "jev")
        self.assertEqual(jev_cfg["contestants"][1]["provider"], "mcp")
        self.assertEqual(jev_cfg["contestants"][2]["provider"], "jev")

        gundam_cfg = coplay.apply_preset(base_cfg, "gundam_arena")
        self.assertEqual(gundam_cfg["match"]["level"], "ROOFTOPS")
        self.assertEqual(gundam_cfg["match"]["rounds"], 12)
        self.assertEqual(gundam_cfg["match"]["winScore"], 40)

    def test_gundam_cockpit_mcp_tools_ranking_and_ass_subtitles(self):
        cfg = self.sample_cfg()
        mcp_server.BRIDGE.reset_all()
        gundam_cockpit.COCKPIT.reset_all()
        live_social.SOCIAL.reset()

        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.object(arena, "game", return_value={"ok": True, "terrain": [], "pieces": [{"name": "Saw", "x": 8, "y": 1, "rot": 0}]}):
            arena.STATE["matchId"] = "gundam-test"
            arena.STATE["round"] = 2
            arena.STATE["phase"] = "PLACE"
            arena.STATE["chat"] = []
            arena.init_contestants()

            # Record a Too-Easy round analysis and verify candidate ranking prioritizes traps over planks
            analysis = gundam_cockpit.COCKPIT.record_round_analysis(
                1,
                [
                    {"player": 1, "goal": True, "rank": 1, "time": 2.4},
                    {"player": 2, "goal": True, "rank": 2, "time": 3.1},
                    {"player": 3, "goal": True, "rank": 3, "time": 3.5},
                ],
                {1: 0, 2: 0, 3: 0},
                arena.active_contestants(),
            )
            self.assertEqual(analysis["outcomeType"], "too_easy_zero_pts")

            srv = mcp_server.MCPServer(arena, host="127.0.0.1", port=0, token="")
            info = srv.start()
            base = "http://127.0.0.1:%d" % info["port"]
            try:
                _, prog_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {
                        "name": "program_jev_pilot",
                        "arguments": {
                            "player": 3,
                            "pilotCli": "MiMo-CLI",
                            "stance": "break_too_easy",
                            "targetPlayer": 1,
                            "placementDoctrine": "上轮全员过关0分，本轮抢电锯封死终点前！",
                            "preferredPieces": ["Saw", "trap"],
                            "avoidPieces": ["WoodPlank"],
                            "zoneBias": "goal_approach",
                            "runStyle": "careful",
                            "routeBias": "high_arc",
                            "mindGameLog": "打破0分僵局，电锯封死P1终点路！",
                            "emoji": "lol",
                            "say": "全员过关太无聊，来点电锯！",
                        },
                    },
                })
                prog_data = json.loads(prog_res["result"]["content"][0]["text"])
                self.assertTrue(prog_data["ok"])
                self.assertEqual(prog_data["program"]["version"], 1)
                self.assertEqual(prog_data["program"]["stanceLabel"], "破局下死手")

                _, brief_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "get_tactical_brief", "arguments": {"player": 3}},
                })
                brief_data = json.loads(brief_res["result"]["content"][0]["text"])
                self.assertEqual(brief_data["lastRoundAnalysis"]["outcomeType"], "too_easy_zero_pts")
                self.assertEqual(brief_data["yourProgram"]["pilotCli"], "MiMo-CLI")

                # Verify rank_candidates_for_program elevates Saw near goal above WoodPlank near spawn
                mp = {"spawn": {"x": -15, "y": 0}, "goal": {"x": 15, "y": 2}}
                cands = [
                    {"id": "c_plank", "piece": "WoodPlank", "x": -10, "y": 0, "rot": 0},
                    {"id": "c_saw", "piece": "Saw", "x": 12, "y": 2, "rot": 0},
                ]
                ranked = gundam_cockpit.rank_candidates_for_program(cands, mp, program=prog_data["program"], last_analysis=analysis)
                self.assertEqual(ranked[0]["id"], "c_saw")

                # Verify arena://cockpit resource works
                _, res_ck = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 3, "method": "resources/read",
                    "params": {"uri": "arena://cockpit"},
                })
                self.assertIn("MiMo-CLI", res_ck["result"]["contents"][0]["text"])

                # Verify cockpit events burn into ASS subtitles
                with tempfile.TemporaryDirectory() as folder:
                    ass = video_editor.build_ass_subtitles(
                        Path(folder),
                        [{"t": 3.0, "kind": "cockpit", "player": 3, "pilotCli": "MiMo-CLI", "version": 1, "stanceLabel": "破局下死手", "targetPlayer": 1, "mindGameLog": "打破0分僵局，电锯封死P1终点路！"}],
                        duration=15.0,
                    )
                    self.assertIn("MiMo-CLI v1", ass)
                    self.assertIn("打破0分僵局", ass)

                # Verify wipeout_no_bridge (Falling) populates deathHotspots.pos, boosts bridge, penalizes bomb
                fall_an = gundam_cockpit.COCKPIT.record_round_analysis(
                    2,
                    [
                        {"player": 1, "goal": False, "cause": "Falling", "time": 2.1, "end": [-6.5, -14.0]},
                        {"player": 2, "goal": False, "cause": "World", "time": 3.0, "end": [-2.2, -14.1]},
                        {"player": 3, "goal": False, "cause": "Falling", "time": 2.4, "end": [-4.0, -14.0]},
                    ],
                    {1: 0, 2: 0, 3: 0},
                    arena.active_contestants(),
                )
                self.assertEqual(fall_an["outcomeType"], "wipeout_no_bridge")
                self.assertEqual(fall_an["deathHotspots"][0]["pos"], [-6.5, -14.0])
                ranked_fall = gundam_cockpit.rank_candidates_for_program(
                    [
                        {"id": "c_bomb", "piece": "Bomb", "x": 0, "y": 0, "rot": 0},
                        {"id": "c_plank", "piece": "WoodPlank", "x": 0, "y": 0, "rot": 0},
                    ],
                    mp,
                    program={"stance": "demolish_blockade", "preferredPieces": ["bomb"]},
                    last_analysis=fall_an,
                )
                self.assertEqual(ranked_fall[0]["id"], "c_plank")

                # Verify renameSeat persists across init_contestants & active_contestants AND gpuCodec is non-null
                _, rn_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "program_jev_pilot", "arguments": {"player": 3, "pilotCli": "Doubao-CLI", "stance": "build_tricky_path", "renameSeat": True}},
                })
                self.assertTrue(json.loads(rn_res["result"]["content"][0]["text"])["ok"])
                arena.init_contestants()
                self.assertEqual(arena.name_of(3), "Doubao-CLI")
                _, ms_res = self.post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "get_match_state", "arguments": {}},
                })
                ms_data = json.loads(ms_res["result"]["content"][0]["text"])
                self.assertIsNotNone(ms_data.get("gpuCodec"))
                self.assertIn("encoder", ms_data["gpuCodec"])
                self.assertEqual(next(c for c in ms_data["contestants"] if c["player"] == 3)["name"], "Doubao-CLI")
            finally:
                srv.stop()
                mcp_server.BRIDGE.reset_all()
                gundam_cockpit.COCKPIT.reset_all()

    def test_video_editor_per_dir_lock_prevents_concurrent_temp_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            l1 = video_editor._lock_for(d)
            l2 = video_editor._lock_for(str(d))
            self.assertIs(l1, l2)
            self.assertEqual(coplay._extract_end_pos({"samples": [[0.2, -5.123, 1.456]]}), [-5.12, 1.46])
            self.assertEqual(coplay._extract_end_pos({"end": [3.5, -2.25]}), [3.5, -2.25])

    def test_voice_dubbing_four_designated_voices_and_non_overlapping_mix(self):
        self.assertEqual(voice_dubbing.VOICE_ORDER, ("dfy", "doubao", "minimax", "hjm"))
        contestants = [
            {"player": 1, "name": "OpenCode-Nemotron", "provider": "jev", "model": "jev-latest"},
            {"player": 2, "name": "CodeBuddy-DeepSeek", "provider": "mcp", "model": "deepseek-v3"},
            {"player": 3, "name": "Doubao-CLI", "provider": "jev", "model": "doubao-seed"},
            {"player": 4, "name": "MiniMax-MCode", "provider": "jev", "model": "minimax-m2"},
        ]
        smap = voice_dubbing.build_seat_voice_map(contestants)
        self.assertEqual(smap[2], "dfy")
        self.assertEqual(smap[3], "doubao")
        self.assertEqual(smap[4], "minimax")
        self.assertEqual(smap[1], "hjm")
        self.assertEqual(len(set(smap.values())), 4)

        # Also verify events override stale default replay.json names
        stale = [
            {"player": 1, "name": "jev-trickster", "provider": "jev"},
            {"player": 2, "name": "manusbot", "provider": "mcp"},
            {"player": 3, "name": "jev-speedrunner", "provider": "jev"},
            {"player": 4, "name": "jev-survivor", "provider": "jev"},
        ]
        smap_ev = voice_dubbing.build_seat_voice_map(stale, events=[
            {"player": 1, "name": "AGY-Hydrogen"},
            {"player": 2, "name": "CodeBuddy-DeepSeek"},
            {"player": 3, "name": "Doubao-CLI"},
            {"player": 4, "name": "MiniMax-MCode"},
        ])
        self.assertEqual(smap_ev, {1: "hjm", 2: "dfy", 3: "doubao", 4: "minimax"})
        self.assertEqual(video_editor._parse_fps("60/1"), 60.0)
        self.assertEqual(video_editor._parse_fps("30000/1001"), 29.97)

        import numpy as np, wave
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            # Create two mock 1-second 24kHz WAV clips
            clip_paths = []
            for idx in range(2):
                p = d / ("clip_%d.wav" % idx)
                t = np.linspace(0, 1.0, 24000, endpoint=False)
                tone = (0.4 * np.sin(2 * np.pi * (440 + idx * 110) * t) * 32767).astype("<i2")
                with wave.open(str(p), "wb") as wf:
                    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000)
                    wf.writeframes(tone.tobytes())
                clip_paths.append(p)

            events = [
                {"t": 1.0, "kind": "chat", "player": 2, "name": "CodeBuddy-DeepSeek", "text": "冲鸭！", "emoji": "lol"},
                {"t": 1.3, "kind": "chat", "player": 3, "name": "Doubao-CLI", "text": "中段窄道见！", "emoji": "playingcool"},
            ]
            call_idx = {"i": 0}
            def fake_synth(text, voice_id="dfy", emoji="", event_kind="chat", cfg=None, **kw):
                i = call_idx["i"]
                call_idx["i"] += 1
                return clip_paths[i % len(clip_paths)]

            with patch.object(voice_dubbing, "load_api_key", return_value="sk-fake-test-key"), \
                 patch.object(voice_dubbing, "synthesize_line", side_effect=fake_synth):
                res = voice_dubbing.build_match_dubbing_track(d, events, duration=8.0, contestants=contestants)
            self.assertTrue(res["ok"])
            self.assertEqual(res["clips"], 2)
            self.assertTrue(Path(res["track"]).is_file())
            # Second clip should be pushed after first clip finishes (~2.12s) to prevent overlap
            self.assertGreaterEqual(res["manifest"][1]["t"], 2.0)

        # Verify audio offset resolution & ASS non-overlap margin
        self.assertAlmostEqual(video_editor._resolve_audio_offset(Path("."), {"audioOffset": 0.42}), 0.42)
        with tempfile.TemporaryDirectory() as folder:
            ass = video_editor.build_ass_subtitles(
                Path(folder),
                [{"t": 1.0, "kind": "chat", "player": 2, "name": "CodeBuddy-DeepSeek", "text": "冲鸭！", "emoji": "lol"}],
                duration=10.0,
            )
            self.assertIn("ChatSub,,0,0,146,,", ass)

    def test_coplay_fallback_blocks_bomb_and_discards_forced_bomb_safely(self):
        rooftops_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [{"name": "WoodPlank", "x": -5.0, "y": -9.0}],
        }
        contestant = {"player": 2, "name": "CodeBuddy-DeepSeek"}
        prog = {"stance": "build_tricky_path", "avoidPieces": ["Bomb", "BlackHole"], "preferredPieces": ["WoodPlank", "Spring"]}
        last_an = {"outcomeType": "wipeout_no_bridge"}

        # 1. Target plank stolen; remaining box has Bomb + BlackHole + Spring -> MUST pick Spring
        box_items = [
            {"name": "Bomb", "netId": "b1", "slot": 0},
            {"name": "BlackHole", "netId": "bh1", "slot": 1},
            {"name": "Spring", "netId": "sp1", "slot": 2},
        ]
        cands = [
            {"piece": "Bomb", "netId": "b1", "slot": 0, "x": -5.0, "y": -9.0, "rot": 0},
            {"piece": "BlackHole", "netId": "bh1", "slot": 1, "x": -5.0, "y": -9.0, "rot": 0},
            {"piece": "Spring", "netId": "sp1", "slot": 2, "x": -12.0, "y": -9.0, "rot": 0},
        ]
        chosen = coplay.choose_local_candidate(
            contestant, cands, box_items, rooftops_mp, claimed_net_ids=set(), rnd=3,
            program=prog, last_analysis=last_an,
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen["piece"], "Spring")

        # 2. Only Bomb left aiming at mid-gap bridge (-5, -9) -> MUST divert bomb to harmless edge
        only_bomb_box = [{"name": "Bomb", "netId": "b2", "slot": 0}]
        only_bomb_cands = [{"piece": "Bomb", "netId": "b2", "slot": 0, "x": -5.0, "y": -9.0, "rot": 0}]
        discard = coplay.choose_local_candidate(
            contestant, only_bomb_cands, only_bomb_box, rooftops_mp, claimed_net_ids=set(), rnd=4,
            program=prog, last_analysis=last_an,
        )
        self.assertIsNotNone(discard)
        self.assertFalse(coplay._bomb_endangers_bridge(discard["x"], discard["y"], rooftops_mp))
        self.assertTrue(discard["x"] < -14.0 or discard["x"] > 4.0)

    def test_piece_bridge_rot90_and_cli_placement_updates_cockpit(self):
        import os
        import cli_pilots

        # Exact Rooftops 3-segment bridge scenario where vertical 4-Block @ [7.0, -9.5, rot=90] broke naive interpolation
        rooftops_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "Triple Block", "x": -16.0, "y": -9.0, "w": 3.0, "h": 1.0, "rot": 0},
                {"name": "5-Block", "x": -5.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "4-Block", "x": 7.0, "y": -9.5, "w": 4.0, "h": 1.0, "rot": 90},
            ],
            "terrain": [],
        }
        routes = jev_gateway._candidate_waypoints([-29.0, -9.0], rooftops_mp["goal"], mp=rooftops_mp)
        self.assertIn("piece_bridge", routes)
        pb = routes["piece_bridge"]
        # 3 stepping stones sorted by X + final goal = 4 waypoints
        self.assertEqual(len(pb), 4)
        self.assertAlmostEqual(pb[0][0], -16.0, places=1)
        self.assertAlmostEqual(pb[1][0], -5.0, places=1)
        self.assertAlmostEqual(pb[2][0], 7.0, places=1)
        # Vertical 4-Block (w=4, h=1, rot=90) -> eff_h=4.0, top=-9.5+2.0=-7.5, waypoint=-7.5+0.65=-6.85!
        self.assertAlmostEqual(pb[2][1], -6.85, places=1)
        self.assertAlmostEqual(pb[3][0], 18.6, places=1)

        # Also verify occupiedBounds overrides raw x/y/w/h accurately
        occ_mp = {
            "spawn": {"x": -20.0, "y": -5.0},
            "goal": {"x": 15.0, "y": -5.0},
            "pieces": [
                {"name": "L-Girder", "x": 0.0, "y": -5.0, "w": 4.0, "h": 1.0, "rot": 90,
                 "geometry": {"occupiedBounds": [-1.0, -7.0, 2.0, -2.0]}},
            ],
        }
        occ_routes = jev_gateway._candidate_waypoints([-20.0, -5.0], occ_mp["goal"], mp=occ_mp)
        self.assertAlmostEqual(occ_routes["piece_bridge"][0][0], 0.5, places=1)
        self.assertAlmostEqual(occ_routes["piece_bridge"][0][1], -1.35, places=1)

        # Verify choose_run_plan honors CLI's runStyle & piece_bridge even if Jev suggests direct/aggressive
        prog = {
            "pilotCli": "AGY-Hydrogen",
            "version": 2,
            "stance": "build_tricky_path",
            "routeBias": "piece_bridge",
            "runStyle": "careful",
            "routeDoctrine": "精准踩桥过竖直4格木块",
        }
        fake_jev = {
            "ok": True,
            "latency_ms": 210,
            "provider_model": "jev-1.14.0",
            "answers": {
                "route": {"choice": "direct"},
                "style": {"choice": "aggressive"},
                "emoji": {"choice": "playingcool"},
            },
        }
        seat = {"player": 1, "name": "AGY-Hydrogen", "provider": "jev", "baseUrl": "http://127.0.0.1:9385"}
        with patch.object(jev_gateway, "decide", return_value=fake_jev):
            plan = jev_gateway.choose_run_plan(seat, rooftops_mp, [-29.0, -9.0], program=prog)
        self.assertEqual(plan["style"], "careful")
        self.assertEqual(plan["waypoints"], pb)
        self.assertIn("踩桥连跳", plan["plan"])

        # Verify decide_cli_placement parses CLI response, updates COCKPIT BEFORE PLAY, and returns validated placement
        cfg = self.sample_cfg()
        gundam_cockpit.COCKPIT.reset_all()
        live_social.SOCIAL.reset()
        box_items = [
            {"name": "5-Block", "netId": 101, "slot": 0},
            {"name": "Saw", "netId": 102, "slot": 1},
        ]
        cands = [
            {"id": "c1", "piece": "5-Block", "netId": 101, "slot": 0, "x": -10.0, "y": -9.0, "rot": 0},
            {"id": "c2", "piece": "Saw", "netId": 102, "slot": 1, "x": 12.0, "y": -9.0, "rot": 0},
        ]
        fake_cli_resp = {
            "ok": True,
            "seat": 1,
            "pilotCli": "AGY-Hydrogen",
            "pilotModel": "gemini-4-hydrogen-low",
            "cli_ms": 6400,
            "used_fallback": False,
            "placement": {
                "action": "place",
                "candidateId": "c1",
                "piece": "5-Block",
                "x": -10.0,
                "y": -9.0,
                "rot": 0,
                "plan": "先铺中段主桥，保自己稳过！",
                "emoji": "thinking",
            },
            "program": {
                "stance": "build_tricky_path",
                "targetPlayer": 2,
                "placementDoctrine": "补齐中段主桥，禁用炸弹",
                "preferredPieces": ["bridge", "5-Block"],
                "avoidPieces": ["Bomb", "BlackHole"],
                "zoneBias": "mid_chokepoint",
                "routeDoctrine": "踩桥连跳稳过三段桥",
                "runStyle": "careful",
                "routeBias": "piece_bridge",
                "banterDoctrine": "冷静嘲讽",
                "mindGameLog": "AGY先修中段窄桥，Jev踩桥稳过抢独过分！",
                "renameSeat": True,
                "emoji": "thinking",
                "say": "先修桥，后面再阴你们！",
            },
        }
        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.dict(os.environ, {"ARENA_DISABLE_CLI_PLACEMENT": "0"}), \
             patch.object(cli_pilots, "_http_json", return_value=fake_cli_resp):
            arena.STATE["matchId"] = "cli-place-test"
            arena.STATE["round"] = 1
            arena.STATE["phase"] = "PLACE"
            arena.STATE["chat"] = []
            arena.init_contestants()
            dec = cli_pilots.decide_cli_placement(arena, seat, cands, box_items, rooftops_mp, rnd=1, cfg=cfg)
            self.assertIsNotNone(dec)
            self.assertEqual(dec["action"], "place")
            self.assertEqual(dec["piece"], "5-Block")
            self.assertEqual(dec["netId"], 101)
            self.assertEqual(dec["source"], "cli_llm")
            prog_now = gundam_cockpit.COCKPIT.get_program(1)
            self.assertIsNotNone(prog_now)
            self.assertEqual(prog_now["pilotCli"], "AGY-Hydrogen")
            self.assertEqual(prog_now["routeBias"], "piece_bridge")
            self.assertEqual(prog_now["runStyle"], "careful")

    def test_corridor_filter_live_probing_box_metadata_trails_and_run_plan_for_jev(self):
        import os
        import cli_pilots

        rooftops_mp = {
            "spawn": {"x": -29.0, "y": -9.0},
            "goal": {"x": 18.6, "y": -9.7},
            "pieces": [
                {"name": "5-Block", "x": -17.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "5-Block", "x": -5.0, "y": -9.0, "w": 5.0, "h": 1.0, "rot": 0},
                # Under-bridge abyss junk board MUST be ignored by piece_bridge!
                {"name": "5-Block", "x": -5.0, "y": -14.5, "w": 5.0, "h": 1.0, "rot": 0},
                {"name": "4-Block", "x": 7.0, "y": -9.5, "w": 4.0, "h": 1.0, "rot": 90},
            ],
            "terrain": [],
        }

        # 1. Behind-spawn (x=-34) & abyss (y=-14) candidates must be rejected by choose_local_candidate
        junk_box = [{"name": "Crossbow", "netId": 201, "slot": 0}]
        junk_cands = [
            {"id": "j1", "piece": "Crossbow", "netId": 201, "slot": 0, "x": -34.0, "y": -8.0, "rot": 0},
            {"id": "j2", "piece": "Crossbow", "netId": 201, "slot": 0, "x": -5.0, "y": -14.0, "rot": 0},
        ]
        self.assertIsNone(coplay.choose_local_candidate({"player": 3, "name": "Doubao-CLI"}, junk_cands, junk_box, rooftops_mp, rnd=4))

        # 2. _corridor_probe_candidates filters junk & probes bridge-top/flight-arc with multiple rots via /placement/check
        probed_queries = []
        def fake_game(path, **kw):
            if path.startswith("/placement/check?"):
                probed_queries.append(path)
                import urllib.parse
                qs = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
                return {
                    "ok": True, "checked": True, "canPlace": True,
                    "snapped": [float(qs["x"]), float(qs["y"])],
                    "rot": int(qs["rot"]),
                    "effects": [{"kind": "projectile", "directionLabel": "左" if qs["rot"] == "180" else "右"}],
                }
            return {"ok": True}

        box_raw = {
            "open": True,
            "box": [
                {
                    "name": "Crossbow", "netId": 201, "slot": 0, "w": 2.0, "h": 1.0,
                    "metadata": {
                        "components": ["ProjectileLauncher"],
                        "category": "TRAP",
                        "placement": {"needsContact": False},
                        "directions": [{"rot": 0, "effects": [{"directionLabel": "右"}]}, {"rot": 180, "effects": [{"directionLabel": "左"}]}],
                    },
                }
            ],
        }
        with patch.object(arena, "game", side_effect=fake_game):
            arena.STATE["trails"] = [{"player": 2, "round": 1, "dead": False, "samples": [[0.0, -29.0, -9.0], [1.5, -11.0, -5.0], [3.0, 2.0, -4.5], [4.5, 18.6, -9.7]]}]
            kept, notes = arena._corridor_probe_candidates(1, junk_cands, box_raw, rooftops_mp)
        self.assertGreaterEqual(len(kept), 4)
        self.assertTrue(all(arena.in_corridor(c["x"], c["y"], rooftops_mp) for c in kept))
        self.assertGreaterEqual(len({c["rot"] for c in kept}), 2)

        # 3. piece_bridge filters out under-bridge junk (y=-14.5) and obeys CLI keyLandings & avoidCoords
        prog = {
            "pilotCli": "AGY-Hydrogen",
            "version": 3,
            "stance": "trap_chokepoint",
            "routeBias": "piece_bridge",
            "runStyle": "careful",
            "keyLandings": [[-17.0, -8.5], [-5.0, -8.5], [7.0, -7.5]],
            "avoidCoords": [[-5.0, -8.5]],
            "routeDoctrine": "高跳越过中段蜂蜜直冲终点",
        }
        routes = jev_gateway._candidate_waypoints([-29.0, -9.0], rooftops_mp["goal"], mp=rooftops_mp, program=prog)
        pb = routes["piece_bridge"]
        # No waypoint may dip below y=-11.5 (the under-bridge junk at y=-14.5 is completely excluded!)
        self.assertTrue(all(pt[1] > -11.5 for pt in pb))
        # Mid waypoint at x=-5 should be boosted above avoidCoords (-5.0, -8.5)
        mid_pts = [pt for pt in pb if abs(pt[0] - (-5.0)) < 2.0]
        if mid_pts:
            self.assertGreater(mid_pts[0][1], -7.0)

        # 4. decide_cli_placement passes full box metadata, state.trails, timeoutSec >= 75, and saves keyLandings/avoidCoords
        captured = {}
        def fake_post(url, payload=None, timeout=None):
            captured["payload"] = payload
            captured["timeout"] = timeout
            return {
                "ok": True, "seat": 1, "pilotCli": "AGY-Hydrogen", "pilotModel": "gemini-4-hydrogen-low",
                "cli_ms": 14200, "used_fallback": False,
                "placement": {"action": "place", "candidateId": kept[0]["id"], "piece": "Crossbow", "x": kept[0]["x"], "y": kept[0]["y"], "rot": kept[0]["rot"], "plan": "桥顶架弩卡主走廊"},
                "program": {
                    "stance": "trap_chokepoint",
                    "routeBias": "piece_bridge",
                    "runStyle": "careful",
                    "keyLandings": [[-17.0, -8.5], [-5.0, -8.5]],
                    "avoidCoords": [[7.0, -7.5]],
                    "mindGameLog": "桥顶精准架弩，Jev严格按CLI指令踩桥！",
                },
            }

        cfg = self.sample_cfg()
        gundam_cockpit.COCKPIT.reset_all()
        with patch.object(arena, "CFG", cfg), \
             patch.object(arena, "RUNNING", True), \
             patch.object(arena, "RECORDER", None), \
             patch.object(arena, "TAPE", None), \
             patch.object(arena, "LOG_DIR", None), \
             patch.dict(os.environ, {"ARENA_DISABLE_CLI_PLACEMENT": "0"}), \
             patch.object(cli_pilots, "_http_json", side_effect=fake_post):
            arena.STATE["round"] = 2
            arena.STATE["phase"] = "PLACE"
            arena.STATE["trails"] = [{"player": 2, "round": 1, "dead": False, "samples": [[0.0, -29.0, -9.0], [2.0, -5.0, -5.5]]}]
            arena.init_contestants()
            dec = cli_pilots.decide_cli_placement(arena, {"player": 1, "name": "AGY-Hydrogen"}, kept, box_raw["box"], rooftops_mp, rnd=2, cfg=cfg, timeout=88.0)
            self.assertIsNotNone(dec)
            self.assertGreaterEqual(captured["timeout"], 85.0)
            self.assertGreaterEqual(captured["payload"]["timeoutSec"], 75.0)
            # Full box metadata & state.trails forwarded!
            box0 = captured["payload"]["box"][0]
            self.assertEqual(box0["w"], 2.0)
            self.assertIn("effect", box0)
            self.assertIn("directions", box0)
            self.assertEqual(len(captured["payload"]["state"]["trails"]), 1)
            # Saved keyLandings & avoidCoords in COCKPIT!
            saved = gundam_cockpit.COCKPIT.get_program(1)
            self.assertEqual(saved["keyLandings"], [[-17.0, -8.5], [-5.0, -8.5]])
            self.assertEqual(saved["avoidCoords"], [[7.0, -7.5]])


if __name__ == "__main__":
    unittest.main()
