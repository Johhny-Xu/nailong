using System;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Eliminates background slow-motion in Unity + Windows 11:
    /// 1) Disables Windows 11 EcoQoS (ProcessPowerThrottling) and enables 1ms multimedia timer precision.
    /// 2) Raises Time.maximumDeltaTime from UCH's 0.05s (20fps floor -> 2x-3.3x slow-mo when unfocused)
    ///    to 0.20s (5fps floor) so Unity always executes 60 FixedUpdates per real second (1.00x speed!).
    /// 3) Tracks rolling 1-second renderFps, fixedFps, simSpeedRatio, and frame time telemetry for /perf & capture.json.
    /// </summary>
    internal sealed class RuntimePerf : MonoBehaviour
    {
        private const float TargetMaxDeltaTime = 0.20f;
        private const uint ProcessPowerThrottlingCurrentVersion = 1;
        private const uint ProcessPowerThrottlingExecutionSpeed = 0x1;
        private const int ProcessInformationPowerThrottling = 4;

        [StructLayout(LayoutKind.Sequential)]
        private struct ProcessPowerThrottlingState
        {
            public uint Version;
            public uint ControlMask;
            public uint StateMask;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetProcessInformation(IntPtr hProcess, int infoClass, ref ProcessPowerThrottlingState info, int size);

        [DllImport("winmm.dll")]
        private static extern uint timeBeginPeriod(uint uPeriod);

        [DllImport("winmm.dll")]
        private static extern uint timeEndPeriod(uint uPeriod);

        private static RuntimePerf self;
        private static bool ecoQosDisabled;
        private static bool timerPeriodEnabled;
        private static float desiredMaxDeltaTime = TargetMaxDeltaTime;

        private readonly System.Diagnostics.Stopwatch wallClock = System.Diagnostics.Stopwatch.StartNew();
        private double windowStart;
        private double lastUpdateWall;
        private int windowRenderFrames;
        private int windowFixedTicks;
        private double windowFixedSimSec;
        private double windowScaledWallSec;
        private double windowFrameMsSum;
        private double windowMaxFrameMs;

        internal static double RenderFps { get; private set; }
        internal static double FixedFps { get; private set; }
        internal static double SimSpeedRatio { get; private set; } = 1.0;
        internal static double AvgFrameMs { get; private set; }
        internal static double MaxFrameMs { get; private set; }
        internal static float CachedMaxDeltaTime { get; private set; } = TargetMaxDeltaTime;
        internal static int CachedVSyncCount { get; private set; }
        internal static string VirtualDesktopName { get; set; } = "";
        internal static string VirtualDesktopGuid { get; set; } = "";
        internal static bool EcoQosDisabled => ecoQosDisabled;
        internal static bool TimerPeriod1ms => timerPeriodEnabled;

        private void Awake()
        {
            self = this;
            DisableEcoQosAndBoostTimer();
            EnforceTimingPolicy();
            windowStart = wallClock.Elapsed.TotalSeconds;
            lastUpdateWall = windowStart;
        }

        private static void DisableEcoQosAndBoostTimer()
        {
            if (PlatformCompat.IsWindows)
            {
                try
                {
                    var state = new ProcessPowerThrottlingState
                    {
                        Version = ProcessPowerThrottlingCurrentVersion,
                        ControlMask = ProcessPowerThrottlingExecutionSpeed,
                        StateMask = 0 // 0 = disable EcoQoS throttling
                    };
                    ecoQosDisabled = SetProcessInformation(GetCurrentProcess(), ProcessInformationPowerThrottling, ref state, Marshal.SizeOf(state));
                }
                catch (Exception)
                {
                    ecoQosDisabled = false;
                }
                try
                {
                    timerPeriodEnabled = timeBeginPeriod(1) == 0;
                }
                catch (Exception)
                {
                    timerPeriodEnabled = false;
                }
            }
            Plugin.Log.LogInfo("[perf] platform=" + Application.platform
                + " EcoQoS disabled=" + ecoQosDisabled
                + " timer1ms=" + timerPeriodEnabled
                + " initialFixedDt=" + Time.fixedDeltaTime.ToString("F6", CultureInfo.InvariantCulture)
                + " initialMaxDt=" + Time.maximumDeltaTime.ToString("F4", CultureInfo.InvariantCulture)
                + " vSync=" + QualitySettings.vSyncCount
                + " targetFps=" + Application.targetFrameRate);
        }

        private static void EnforceTimingPolicy()
        {
            if (Time.maximumDeltaTime < desiredMaxDeltaTime - 0.001f)
            {
                Time.maximumDeltaTime = desiredMaxDeltaTime;
            }
            CachedMaxDeltaTime = Time.maximumDeltaTime;
            CachedVSyncCount = QualitySettings.vSyncCount;
            if (Arena.SessionActive)
            {
                if (!Application.runInBackground) Application.runInBackground = true;
            }
        }

        private void FixedUpdate()
        {
            windowFixedTicks++;
            if (Time.timeScale > 0.01f)
            {
                windowFixedSimSec += Time.fixedDeltaTime;
            }
        }

        private void Update()
        {
            EnforceTimingPolicy();
            double now = wallClock.Elapsed.TotalSeconds;
            double dtWall = now - lastUpdateWall;
            lastUpdateWall = now;
            if (dtWall > 0.0 && dtWall < 2.0)
            {
                double ms = dtWall * 1000.0;
                windowFrameMsSum += ms;
                if (ms > windowMaxFrameMs) windowMaxFrameMs = ms;
                if (Time.timeScale > 0.01f)
                {
                    windowScaledWallSec += dtWall;
                }
            }
            windowRenderFrames++;

            double elapsed = now - windowStart;
            if (elapsed >= 1.0)
            {
                RenderFps = windowRenderFrames / elapsed;
                FixedFps = windowFixedTicks / elapsed;
                AvgFrameMs = windowRenderFrames > 0 ? (windowFrameMsSum / windowRenderFrames) : 0.0;
                MaxFrameMs = windowMaxFrameMs;
                if (windowScaledWallSec > 0.15)
                {
                    SimSpeedRatio = windowFixedSimSec / windowScaledWallSec;
                }
                windowStart = now;
                windowRenderFrames = 0;
                windowFixedTicks = 0;
                windowFixedSimSec = 0.0;
                windowScaledWallSec = 0.0;
                windowFrameMsSum = 0.0;
                windowMaxFrameMs = 0.0;
            }
        }

        private void OnDestroy()
        {
            if (timerPeriodEnabled)
            {
                try { timeEndPeriod(1); } catch (Exception) { }
                timerPeriodEnabled = false;
            }
            if (self == this) self = null;
        }

        internal static string Configure(int? vsync, int? targetFps, float? maxDt)
        {
            if (vsync.HasValue) QualitySettings.vSyncCount = Mathf.Clamp(vsync.Value, 0, 2);
            if (targetFps.HasValue) Application.targetFrameRate = targetFps.Value;
            if (maxDt.HasValue)
            {
                desiredMaxDeltaTime = Mathf.Clamp(maxDt.Value, 0.0167f, 0.333f);
                Time.maximumDeltaTime = desiredMaxDeltaTime;
            }
            return Json();
        }

        internal static string Json()
        {
            var ci = CultureInfo.InvariantCulture;
            return "{\"ok\":true"
                + ",\"renderFps\":" + RenderFps.ToString("F2", ci)
                + ",\"fixedFps\":" + FixedFps.ToString("F2", ci)
                + ",\"simSpeedRatio\":" + SimSpeedRatio.ToString("F3", ci)
                + ",\"avgFrameMs\":" + AvgFrameMs.ToString("F2", ci)
                + ",\"maxFrameMs\":" + MaxFrameMs.ToString("F2", ci)
                + ",\"deltaTime\":" + Time.deltaTime.ToString("F5", ci)
                + ",\"unscaledDeltaTime\":" + Time.unscaledDeltaTime.ToString("F5", ci)
                + ",\"fixedDeltaTime\":" + Time.fixedDeltaTime.ToString("F6", ci)
                + ",\"maximumDeltaTime\":" + Time.maximumDeltaTime.ToString("F4", ci)
                + ",\"timeScale\":" + Time.timeScale.ToString("F2", ci)
                + ",\"captureFramerate\":" + Time.captureFramerate
                + ",\"vSyncCount\":" + QualitySettings.vSyncCount
                + ",\"targetFrameRate\":" + Application.targetFrameRate
                + ",\"isFocused\":" + (Application.isFocused ? "true" : "false")
                + ",\"runInBackground\":" + (Application.runInBackground ? "true" : "false")
                + ",\"fullScreenMode\":\"" + Screen.fullScreenMode + "\""
                + ",\"width\":" + Screen.width
                + ",\"height\":" + Screen.height
                + ",\"ecoQosDisabled\":" + (ecoQosDisabled ? "true" : "false")
                + ",\"timerPeriod1ms\":" + (timerPeriodEnabled ? "true" : "false")
                + "}";
        }
    }
}
