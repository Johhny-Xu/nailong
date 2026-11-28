using System;
using System.IO;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Cross-platform helpers ensuring AIArena runs cleanly on Windows, macOS (Intel / Apple Silicon via Rosetta 2), and Linux.
    /// </summary>
    internal static class PlatformCompat
    {
        internal static bool IsWindows =>
            Application.platform == RuntimePlatform.WindowsPlayer ||
            Application.platform == RuntimePlatform.WindowsEditor;

        internal static bool IsMac =>
            Application.platform == RuntimePlatform.OSXPlayer ||
            Application.platform == RuntimePlatform.OSXEditor;

        internal static bool IsUnix => !IsWindows;

        /// <summary>
        /// Return the Ultimate Chicken Horse game installation directory (the folder containing BepInEx/ and tournament/).
        /// On Windows/Linux, Application.dataPath is &lt;GameRoot&gt;/UltimateChickenHorse_Data (1 level up).
        /// On macOS, Application.dataPath is &lt;GameRoot&gt;/UltimateChickenHorse.app/Contents (2 levels up!).
        /// </summary>
        internal static string GameRoot()
        {
            try
            {
                string bepRoot = BepInEx.Paths.GameRootPath;
                if (!string.IsNullOrEmpty(bepRoot) && Directory.Exists(bepRoot))
                    return Path.GetFullPath(bepRoot);
            }
            catch (Exception) { }

            string dataPath = Application.dataPath ?? "";
            var parent = Directory.GetParent(dataPath);
            if (parent == null) return Path.GetFullPath(".");
            if (IsMac && parent.Name.EndsWith(".app", StringComparison.OrdinalIgnoreCase))
            {
                var grand = parent.Parent;
                if (grand != null) return grand.FullName;
            }
            return parent.FullName;
        }

        internal static Font CreateUiFont(int size)
        {
            string[] candidates = IsMac
                ? new[] { "PingFang SC", "Hiragino Sans GB", "Heiti SC", "STHeiti", "Arial Unicode MS", "Microsoft YaHei", "Noto Sans CJK SC" }
                : new[] { "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "WenQuanYi Micro Hei" };
            return Font.CreateDynamicFontFromOSFont(candidates, size);
        }

        internal static Font CreateRoundedFont(int size)
        {
            string[] candidates = IsMac
                ? new[] { "PingFang SC", "Hiragino Sans GB", "Heiti SC", "STHeiti", "Arial Unicode MS" }
                : new[] { "YouYuan", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC" };
            return Font.CreateDynamicFontFromOSFont(candidates, size);
        }

        internal static string FindPythonExecutable(string root)
        {
            if (IsWindows)
            {
                string venvW = Path.Combine(root, ".venv", "Scripts", "pythonw.exe");
                if (File.Exists(venvW)) return venvW;
                string venv = Path.Combine(root, ".venv", "Scripts", "python.exe");
                if (File.Exists(venv)) return venv;
                return "pythonw.exe";
            }

            string[] unixCandidates = {
                Path.Combine(root, ".venv", "bin", "python3"),
                Path.Combine(root, ".venv", "bin", "python"),
                "/opt/homebrew/bin/python3",
                "/usr/local/bin/python3",
                "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
                "/usr/bin/python3",
            };
            foreach (string c in unixCandidates)
            {
                if (File.Exists(c)) return c;
            }
            return "python3";
        }

        internal static string LauncherHintName => IsMac ? "start_arena_mac.command" : (IsWindows ? "启动赛场.bat" : "start_arena_mac.sh");
    }
}
