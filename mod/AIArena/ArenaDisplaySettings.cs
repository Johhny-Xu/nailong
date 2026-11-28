using UnityEngine;

namespace AIArena
{
    internal static class ArenaDisplaySettings
    {
        const string WidthKey = "AIArena.RenderWidth", HeightKey = "AIArena.RenderHeight";
        internal static string ResolutionLabel => Screen.width + " × " + Screen.height;

        internal static void Restore()
        {
            int width = PlayerPrefs.GetInt(WidthKey, 0), height = PlayerPrefs.GetInt(HeightKey, 0);
            if (width >= 1280 && height >= 720) Screen.SetResolution(width, height, Screen.fullScreenMode);
        }

        internal static void SetResolution(int width, int height)
        {
            Screen.SetResolution(width, height, Screen.fullScreenMode);
            PlayerPrefs.SetInt(WidthKey, width);
            PlayerPrefs.SetInt(HeightKey, height);
            PlayerPrefs.Save();
        }

        internal static void ToggleWindowMode()
        {
            Screen.SetResolution(Screen.width, Screen.height,
                Screen.fullScreen ? FullScreenMode.Windowed : FullScreenMode.FullScreenWindow);
        }

        internal static string Describe() => "{\"width\":" + Screen.width + ",\"height\":" + Screen.height
            + ",\"fullscreen\":" + (Screen.fullScreen ? "true" : "false") + "}";
    }
}
