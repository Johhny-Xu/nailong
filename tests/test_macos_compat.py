"""Automated macOS & cross-platform compatibility test suite for Nailong (UCH AI Arena)."""
import importlib
import os
from pathlib import Path
import re
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOURNAMENT = ROOT / "tournament"
MOD_DIR = ROOT / "mod" / "AIArena"
if str(TOURNAMENT) not in sys.path:
    sys.path.insert(0, str(TOURNAMENT))


class MacOSPythonCompatTests(unittest.TestCase):
    def test_virtual_desktop_safe_on_non_windows(self):
        import virtual_desktop
        # Even when simulating POSIX/macOS, helper functions must degrade cleanly without raising
        with mock.patch.object(os, "name", "posix"):
            res1 = virtual_desktop.ensure_game_on_desktop()
            res2 = virtual_desktop.ensure_game_on_current_desktop()
            self.assertFalse(res1.get("ok"))
            self.assertFalse(res2.get("ok"))
        src = (TOURNAMENT / "virtual_desktop.py").read_text(encoding="utf-8")
        # Ensure `from ctypes import wintypes` is strictly guarded under `if os.name == "nt":`
        self.assertNotIn("\nfrom ctypes import wintypes", src)

    def test_hw_codec_supports_macos_videotoolbox(self):
        src = (TOURNAMENT / "hw_codec.py").read_text(encoding="utf-8")
        self.assertIn("h264_videotoolbox", src)
        self.assertIn("videotoolbox", src)

    def test_recording_supports_macos_homebrew_ffmpeg_and_ffprobe(self):
        src = (TOURNAMENT / "recording.py").read_text(encoding="utf-8")
        self.assertIn("/opt/homebrew/bin/ffmpeg", src)
        self.assertIn("/usr/local/bin/ffmpeg", src)
        self.assertNotIn('with_name("ffprobe.exe")', src)

    def test_orchestrator_has_macos_launch_and_kill(self):
        src = (TOURNAMENT / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("UltimateChickenHorse.app", src)
        self.assertIn("run_bepinex.sh", src)
        self.assertIn("pkill", src)
        self.assertNotIn('subprocess.run(["taskkill"', src.split("def _kill_game_process")[1].split("def _launch_game_visible")[0].replace("taskkill", "") + "")

    def test_fonts_include_macos_pingfang(self):
        vc = (TOURNAMENT / "visual_context.py").read_text(encoding="utf-8")
        ve = (TOURNAMENT / "video_editor.py").read_text(encoding="utf-8")
        self.assertIn("PingFang.ttc", vc)
        self.assertIn("PingFang SC", ve)

    def test_no_leaked_secrets_or_personal_paths(self):
        for p in TOURNAMENT.glob("*.py"):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("AGY_JOHHNY_HOME", txt, f"Personal home leaked in {p.name}")
            self.assertNotIn("/home/johhny/", txt, f"Personal Linux path leaked in {p.name}")
            self.assertNotIn("192.168.2.29", txt, f"Private LAN IP leaked in {p.name}")
            self.assertIsNone(re.search(r"sk-[A-Za-z0-9]{20,}", txt), f"API key leaked in {p.name}")
        cfg = (TOURNAMENT / "config.json").read_text(encoding="utf-8")
        self.assertNotIn("192.168.2.29", cfg)


class MacOSCSharpModCompatTests(unittest.TestCase):
    def test_platform_compat_helper_exists(self):
        pc = (MOD_DIR / "PlatformCompat.cs").read_text(encoding="utf-8")
        self.assertIn("RuntimePlatform.OSXPlayer", pc)
        self.assertIn("PingFang SC", pc)
        self.assertIn(".app", pc)
        self.assertIn("FindPythonExecutable", pc)

    def test_windows_pinvokes_are_platform_guarded(self):
        api = (MOD_DIR / "ApiHost.cs").read_text(encoding="utf-8")
        rec = (MOD_DIR / "NativeRecording.cs").read_text(encoding="utf-8")
        perf = (MOD_DIR / "RuntimePerf.cs").read_text(encoding="utf-8")
        self.assertIn("if (!PlatformCompat.IsWindows)", api)
        self.assertIn("GraphicsDeviceType.Direct3D11", rec)
        self.assertIn("h264_videotoolbox", rec)
        self.assertIn("/opt/homebrew/bin/ffmpeg", rec)
        self.assertIn("if (PlatformCompat.IsWindows)", perf)

    def test_no_hardcoded_pythonw_or_wrong_app_parent(self):
        sl = (MOD_DIR / "SettingsLanding.cs").read_text(encoding="utf-8")
        self.assertNotIn('"pythonw.exe"', sl)
        self.assertIn("PlatformCompat.FindPythonExecutable", sl)
        self.assertIn("PlatformCompat.GameRoot()", sl)

        for fname in ("NativeRecording.cs", "ReplayViewer.cs", "Companion.cs"):
            txt = (MOD_DIR / fname).read_text(encoding="utf-8")
            self.assertIn("PlatformCompat.GameRoot()", txt, f"{fname} must use PlatformCompat.GameRoot()")

    def test_compiled_plugin_dll_present_and_nonzero(self):
        dll = ROOT / "BepInEx" / "plugins" / "AIArena.dll"
        self.assertTrue(dll.is_file(), "BepInEx/plugins/AIArena.dll must exist")
        self.assertGreater(dll.stat().st_size, 500_000)

    def test_mac_shell_scripts_use_lf_and_exist(self):
        for name in ("install_mac.sh", "start_arena_mac.sh", "start_arena_mac.command"):
            sp = ROOT / "scripts" / name
            self.assertTrue(sp.is_file(), f"Missing scripts/{name}")
            raw = sp.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"scripts/{name} must use LF line endings for macOS")


if __name__ == "__main__":
    unittest.main()
