using System;
using System.Runtime.InteropServices;
using UnityEngine;
using UnityEngine.EventSystems;

namespace AIArena
{
    // Unity can retain the old monitor origin after a window is restored on
    // another display. Use client coordinates for this menu only.
    internal sealed class PanelPointerInput : BaseInput
    {
        [StructLayout(LayoutKind.Sequential)] struct Point { public int x, y; }
        [StructLayout(LayoutKind.Sequential)] struct Rect { public int left, top, right, bottom; }
        [DllImport("user32.dll")] static extern IntPtr GetActiveWindow();
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
        [DllImport("user32.dll")] static extern bool GetCursorPos(out Point point);
        [DllImport("user32.dll")] static extern bool ScreenToClient(IntPtr window, ref Point point);
        [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr window, out Rect rect);
        [DllImport("user32.dll")] static extern bool ClipCursor(IntPtr rect);
        [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
        IntPtr window;
        readonly uint processId = (uint)System.Diagnostics.Process.GetCurrentProcess().Id;
        int sampledFrame = -1;
        readonly bool[] held = new bool[3], pressed = new bool[3], released = new bool[3];
        bool Windows => Application.platform == RuntimePlatform.WindowsPlayer;

        void SampleButtons()
        {
            if (sampledFrame == Time.frameCount) return;
            sampledFrame = Time.frameCount;
            for (int i = 0; i < held.Length; i++)
            {
                bool now = Application.isFocused && (GetAsyncKeyState(i == 0 ? 1 : i == 1 ? 2 : 4) & 0x8000) != 0;
                pressed[i] = now && !held[i]; released[i] = !now && held[i]; held[i] = now;
            }
        }
        public override bool GetMouseButton(int button)
        { if (!Windows || button < 0 || button >= 3) return base.GetMouseButton(button); SampleButtons(); return held[button]; }
        public override bool GetMouseButtonDown(int button)
        { if (!Windows || button < 0 || button >= 3) return base.GetMouseButtonDown(button); SampleButtons(); return pressed[button]; }
        public override bool GetMouseButtonUp(int button)
        { if (!Windows || button < 0 || button >= 3) return base.GetMouseButtonUp(button); SampleButtons(); return released[button]; }

        public override Vector2 mousePosition
        {
            get
            {
                if (!Windows) return base.mousePosition;
                IntPtr active = GetForegroundWindow();
                if (active != IntPtr.Zero) { GetWindowThreadProcessId(active, out uint owner); if (owner == processId) window = active; }
                if (window == IntPtr.Zero) window = GetActiveWindow();
                if (window != IntPtr.Zero && GetCursorPos(out Point point) && ScreenToClient(window, ref point)
                    && GetClientRect(window, out Rect rect) && rect.right > 0 && rect.bottom > 0)
                    return new Vector2(point.x * (float)Screen.width / rect.right, Screen.height - point.y * (float)Screen.height / rect.bottom);
                return base.mousePosition;
            }
        }

        void Update()
        {
            if (!HudPanel.Open || !Windows || !Application.isFocused) return;
            UnityEngine.Cursor.lockState = CursorLockMode.None;
            ClipCursor(IntPtr.Zero);
        }
    }
}
