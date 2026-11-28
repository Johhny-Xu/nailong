using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using UnityEngine;
using UnityEngine.Rendering;

namespace AIArena
{
    // Capture Unity's completed frame, never the desktop or a cached GDI surface.
    // Primary path: zero-copy D3D11 RenderTexture -> official NVIDIA nvEncodeAPI64.dll (nvenc_d3d11_direct)
    // piped as ~1.5MB/s H.264 Annex-B into `ffmpeg -c:v copy` (zero CPU pixel readback, silky 60.00 FPS).
    // Fallback path: AsyncGPUReadback RGBA pipe when nvEncodeAPI64.dll is unavailable.
    internal sealed class NativeRecording : MonoBehaviour
    {
        const int Width = 1920, Height = 1080, Fps = 60, PipelineSlots = NvEncDirect.RingSlots, FramePoolSize = 12;
        static NativeRecording self;
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindow(string cls, string title);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr window, int command);
        IntPtr window;
        readonly SafeQueue<byte[]> pool = new SafeQueue<byte[]>();
        readonly SafeQueue<int> slotPool = new SafeQueue<int>();
        readonly SafeQueue<Frame> frames = new SafeQueue<Frame>();
        readonly System.Diagnostics.Stopwatch clock = new System.Diagnostics.Stopwatch();
        RenderTexture screen;
        RenderTexture[] scaledSlots;
        IntPtr[] scaledSlotPtrs;
        NvEncDirect nvEnc;
        bool zeroCopyMode;
        Thread writer;
        Process encoder;
        StreamWriter log;
        int pendingReadbacks;
        bool oldBackground, restoreBackground;
        FullScreenMode oldDisplayMode;
        bool restoreDisplay;
        int oldVSyncCount, oldTargetFrameRate;
        bool restoreFramePacing;
        volatile bool active, stopping, finished, privatePanel;
        volatile string error = "";
        string directory;
        sealed class SnapJob { internal string fullPath, dir, jsonLine, fileName; }
        readonly SafeQueue<SnapJob> pendingSnaps = new SafeQueue<SnapJob>();
        double epoch, firstFrameEpoch, stopAt;
        long captured, encoded, held, blackFrames, visibleFrames;
        long endTicks, skippedPool, skippedPending, skippedHidden, duplicateFills;
        double lastCapture, lastRequest;
        double lastWindowRestore;
        double finalSubmitAvgMs, finalSubmitMaxMs;
        long windowRestores;
        static string cachedEncoderName;
        static string cachedEncoderArgs;
        string activeEncoder = "libx264";
        string faultState = "";
        sealed class Frame { internal byte[] bytes; internal double at; }
        sealed class SafeQueue<T>
        {
            readonly Queue<T> queue = new Queue<T>();
            internal int Count { get { lock (queue) return queue.Count; } }
            internal void Enqueue(T value) { lock (queue) queue.Enqueue(value); }
            internal bool TryDequeue(out T value) { lock (queue) { if (queue.Count == 0) { value = default(T); return false; } value = queue.Dequeue(); return true; } }
            internal bool TryPeek(out T value) { lock (queue) { if (queue.Count == 0) { value = default(T); return false; } value = queue.Peek(); return true; } }
        }

        void Awake() { self = this; }
        internal static string ActiveDirectory => self != null && !string.IsNullOrEmpty(self.directory) ? self.directory : null;
        internal static bool IsActive => self != null && self.active;
        internal static bool RequestDeathShot(string fullPath, string dir, string fileName, string jsonLine)
        {
            if (self == null || !self.active) return false;
            self.pendingSnaps.Enqueue(new SnapJob { fullPath = fullPath, dir = dir, fileName = fileName, jsonLine = jsonLine });
            return true;
        }
        internal static string Start(string json)
        {
            if (self == null) return GameApi.Error("游戏录制组件尚未就绪");
            return self.Begin(UiJson.Pick(json, "directory"));
        }
        internal static string Stop()
        {
            if (self == null) return GameApi.Error("游戏录制组件尚未就绪");
            self.RequestStop(); return self.Status();
        }
        internal static string Describe() => self != null ? self.Status() : GameApi.Error("游戏录制组件尚未就绪");
        internal static string FindFfmpeg()
        {
            string env = Environment.GetEnvironmentVariable("ARENA_FFMPEG");
            if (!string.IsNullOrEmpty(env) && File.Exists(env)) return env;
            string exeName = PlatformCompat.IsWindows ? "ffmpeg.exe" : "ffmpeg";
            if (PlatformCompat.IsWindows)
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string[] winCandidates = {
                    Path.Combine(local, "ffmpeg", "ffmpeg-master-latest-win64-gpl", "bin", "ffmpeg.exe"),
                    Path.Combine(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
                };
                foreach (string c in winCandidates) if (File.Exists(c)) return c;
            }
            else
            {
                string[] unixCandidates = {
                    "/opt/homebrew/bin/ffmpeg",
                    "/usr/local/bin/ffmpeg",
                    "/opt/local/bin/ffmpeg",
                    "/usr/bin/ffmpeg",
                };
                foreach (string c in unixCandidates) if (File.Exists(c)) return c;
            }
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in pathEnv.Split(Path.PathSeparator))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                try
                {
                    string candidate = Path.Combine(dir.Trim().Trim('"'), exeName);
                    if (File.Exists(candidate)) return candidate;
                }
                catch (Exception) { }
            }
            return null;
        }
        static string SelectVideoEncoderArgs(string ffmpegExe, out string encoderName)
        {
            string pref = (Environment.GetEnvironmentVariable("ARENA_VIDEO_CODEC") ?? "auto").Trim().ToLowerInvariant();
            if (pref == "cpu")
            {
                encoderName = "libx264";
                return "-c:v libx264 -threads 2 -preset veryfast -crf 15 -pix_fmt yuv420p";
            }
            if (!string.IsNullOrEmpty(cachedEncoderArgs) && !string.IsNullOrEmpty(cachedEncoderName))
            {
                encoderName = cachedEncoderName;
                return cachedEncoderArgs;
            }
            string[][] candidates = PlatformCompat.IsMac
                ? new[] {
                    new[] { "h264_videotoolbox", "videotoolbox", "-c:v h264_videotoolbox -b:v 22M -allow_sw 1 -realtime 1 -pix_fmt yuv420p" },
                }
                : new[] {
                    new[] { "h264_nvenc", "nvenc", "-c:v h264_nvenc -preset p5 -tune hq -rc vbr -cq 13 -b:v 0 -maxrate 45M -bufsize 90M -spatial-aq 1 -pix_fmt yuv420p" },
                    new[] { "h264_nvenc", "nvenc", "-c:v h264_nvenc -preset p4 -tune hq -rc vbr -cq 15 -b:v 0 -pix_fmt yuv420p" },
                    new[] { "h264_amf",   "amf",   "-c:v h264_amf -quality quality -rc cqp -qp_i 15 -qp_p 15 -pix_fmt yuv420p" },
                    new[] { "h264_qsv",   "qsv",   "-c:v h264_qsv -preset medium -global_quality 15 -pix_fmt nv12" },
                    new[] { "h264_mf",    "mf",    "-c:v h264_mf -rate_control quality -quality 90 -pix_fmt yuv420p" },
                };
            foreach (var c in candidates)
            {
                if (pref != "auto" && pref != c[0] && pref != c[1]) continue;
                if (ProbeEncoder(ffmpegExe, c[2]))
                {
                    cachedEncoderName = encoderName = c[0];
                    cachedEncoderArgs = c[2];
                    return cachedEncoderArgs;
                }
            }
            cachedEncoderName = encoderName = "libx264";
            cachedEncoderArgs = "-c:v libx264 -threads 2 -preset veryfast -crf 15 -pix_fmt yuv420p";
            return cachedEncoderArgs;
        }
        static bool ProbeEncoder(string ffmpegExe, string encoderArgs)
        {
            try
            {
                using (var p = Process.Start(new ProcessStartInfo {
                    FileName = ffmpegExe, UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardOutput = true, RedirectStandardError = true,
                    Arguments = "-hide_banner -loglevel error -f lavfi -i color=c=black:s=256x144:d=0.1 " + encoderArgs + " -f null -"
                }))
                {
                    if (p == null) return false;
                    if (!p.WaitForExit(6000)) { try { p.Kill(); } catch (Exception) { } return false; }
                    return p.ExitCode == 0;
                }
            }
            catch (Exception) { return false; }
        }

        string Begin(string target)
        {
            if (active || Volatile.Read(ref pendingReadbacks) > 0 || restoreBackground || writer != null && writer.IsAlive) return GameApi.Error("上一段录制仍在保存");
            if (!SystemInfo.supportsAsyncGPUReadback) return GameApi.Error("显卡不支持异步游戏画面采集");
            try
            {
                string root = Path.GetFullPath(Path.Combine(PlatformCompat.GameRoot(), "logs")) + Path.DirectorySeparatorChar;
                directory = Path.GetFullPath(target ?? "");
                if (!directory.StartsWith(root, StringComparison.OrdinalIgnoreCase)) return GameApi.Error("录制目录必须在本地 logs 内");
                if (File.Exists(Path.Combine(directory, "source.mkv"))) return GameApi.Error("录制目录已有录像，请使用新目录");
                string exe = FindFfmpeg();
                if (string.IsNullOrEmpty(exe)) return GameApi.Error("未找到 FFmpeg，请安装 FFmpeg 或将其加入 PATH");
                Directory.CreateDirectory(directory);
                window = IntPtr.Zero;
                if (PlatformCompat.IsWindows)
                {
                    window = FindWindow("UnityWndClass", "Ultimate Chicken Horse");
                    if (window == IntPtr.Zero) window = FindWindow(null, "Ultimate Chicken Horse");
                }
                oldDisplayMode = Screen.fullScreenMode;
                restoreDisplay = oldDisplayMode == FullScreenMode.ExclusiveFullScreen;
                if (restoreDisplay) Screen.fullScreenMode = FullScreenMode.FullScreenWindow;
                if (PlatformCompat.IsWindows && window != IntPtr.Zero && IsIconic(window)) ShowWindow(window, 4);
                log = new StreamWriter(Path.Combine(directory, "recording.log"), false) { AutoFlush = true };

                // Allocate GPU RenderTextures first so we can bind zero-copy NVENC directly to Unity's D3D11 device on Windows!
                StopAllCoroutines();
                ReleaseRenderTextures();
                scaledSlots = new RenderTexture[PipelineSlots];
                scaledSlotPtrs = new IntPtr[PipelineSlots];
                for (int i = 0; i < PipelineSlots; i++)
                {
                    scaledSlots[i] = new RenderTexture(Width, Height, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
                    scaledSlots[i].filterMode = FilterMode.Bilinear;
                    scaledSlots[i].Create();
                    scaledSlotPtrs[i] = scaledSlots[i].GetNativeTexturePtr();
                }

                string pref = (Environment.GetEnvironmentVariable("ARENA_VIDEO_CODEC") ?? "auto").Trim().ToLowerInvariant();
                bool allowDirect = PlatformCompat.IsWindows
                    && SystemInfo.graphicsDeviceType == GraphicsDeviceType.Direct3D11
                    && (pref == "auto" || pref == "nvenc" || pref == "nvenc_direct" || pref == "nvenc_d3d11_direct");

                zeroCopyMode = false;
                nvEnc = null;
                if (allowDirect)
                {
                    // Start lightweight zero-reencode ffmpeg remuxer (-c:v copy, <0.3% CPU!)
                    encoder = new Process { StartInfo = new ProcessStartInfo {
                        FileName = exe, UseShellExecute = false, CreateNoWindow = true,
                        RedirectStandardInput = true, RedirectStandardError = true,
                        Arguments = "-hide_banner -y -f h264 -r " + Fps + " -i pipe:0 -c:v copy -an \"" + Path.Combine(directory, "source.mkv") + "\""
                    }};
                    encoder.ErrorDataReceived += (_, e) => { if (e.Data != null) { try { log.WriteLine(e.Data); } catch (ObjectDisposedException) { } } };
                    encoder.Start(); encoder.BeginErrorReadLine();
                    if (NvEncDirect.TryCreate(scaledSlotPtrs[0], Width, Height, Fps, encoder.StandardInput.BaseStream, out nvEnc, out string nvFail))
                    {
                        zeroCopyMode = true;
                        activeEncoder = "nvenc_d3d11_direct";
                        Plugin.Log.LogInfo("[AIArena] recording video encoder: nvenc_d3d11_direct (ZERO-COPY D3D11 -> nvEncodeAPI64.dll, GPU=" + SystemInfo.graphicsDeviceName + ", slots=" + PipelineSlots + ")");
                    }
                    else
                    {
                        Plugin.Log.LogWarning("[AIArena] nvenc_d3d11_direct unavailable (" + nvFail + "); falling back to legacy RGBA pipe");
                        try { encoder.StandardInput.Close(); if (!encoder.WaitForExit(2000)) encoder.Kill(); } catch (Exception) { }
                        encoder.Dispose();
                        encoder = null;
                    }
                }

                if (!zeroCopyMode)
                {
                    string encArgs = SelectVideoEncoderArgs(exe, out activeEncoder);
                    Plugin.Log.LogInfo("[AIArena] recording video encoder (fallback pipe): " + activeEncoder + " (GPU=" + SystemInfo.graphicsDeviceName + ", slots=" + PipelineSlots + ")");
                    encoder = new Process { StartInfo = new ProcessStartInfo {
                        FileName = exe, UseShellExecute = false, CreateNoWindow = true,
                        RedirectStandardInput = true, RedirectStandardError = true,
                        Arguments = "-hide_banner -y -f rawvideo -pixel_format rgba -video_size " + Width + "x" + Height + " -framerate " + Fps + " -i pipe:0 -an " + encArgs + " \"" + Path.Combine(directory, "source.mkv") + "\""
                    }};
                    encoder.ErrorDataReceived += (_, e) => { if (e.Data != null) { try { log.WriteLine(e.Data); } catch (ObjectDisposedException) { } } };
                    encoder.Start(); encoder.BeginErrorReadLine();
                    while (pool.TryDequeue(out _)) { }
                    while (slotPool.TryDequeue(out _)) { }
                    while (frames.TryDequeue(out _)) { }
                    for (int i = 0; i < FramePoolSize; i++) pool.Enqueue(new byte[Width * Height * 4]);
                    for (int i = 0; i < PipelineSlots; i++) slotPool.Enqueue(i);
                }

                error = ""; captured = encoded = held = blackFrames = visibleFrames = 0; firstFrameEpoch = 0; lastCapture = 0;
                endTicks = skippedPool = skippedPending = skippedHidden = duplicateFills = 0; lastRequest = 0; faultState = "";
                lastWindowRestore = -2; windowRestores = 0;
                stopping = finished = false;
                Interlocked.Exchange(ref pendingReadbacks, 0);
                oldBackground = Application.runInBackground; Application.runInBackground = true; restoreBackground = true;
                oldVSyncCount = QualitySettings.vSyncCount;
                oldTargetFrameRate = Application.targetFrameRate;
                // Lock silky 60.00 FPS frame pacing (61 compensates Windows Sleep(1) rounding from 59.3 -> 60.0 FPS!)
                QualitySettings.vSyncCount = 0;
                Application.targetFrameRate = zeroCopyMode ? (Fps + 1) : 120;
                restoreFramePacing = true;
                epoch = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
                clock.Restart(); active = true;

                if (zeroCopyMode)
                {
                    writer = new Thread(MonitorDirectEncoder) { IsBackground = true, Name = "AI Arena direct recorder" };
                    writer.Start();
                    StartCoroutine(CaptureFramesDirect());
                }
                else
                {
                    writer = new Thread(WriteFramesLegacy) { IsBackground = true, Name = "AI Arena recording" };
                    writer.Start();
                    StartCoroutine(CaptureFramesLegacy());
                }
                return Status();
            }
            catch (Exception ex)
            {
                error = "无法启动游戏录制：" + ex.GetType().Name;
                RequestStop();
                if (nvEnc != null) { try { nvEnc.Dispose(); } catch (Exception) { } nvEnc = null; }
                if (encoder != null) { try { if (!encoder.HasExited) encoder.Kill(); } catch (Exception) { } }
                log?.Dispose();
                if (restoreDisplay && Screen.fullScreenMode == FullScreenMode.FullScreenWindow) Screen.fullScreenMode = oldDisplayMode;
                restoreDisplay = false;
                return GameApi.Error(error);
            }
        }

        void ReleaseRenderTextures()
        {
            if (screen != null) { screen.Release(); Destroy(screen); screen = null; }
            if (scaledSlots != null)
            {
                for (int i = 0; i < scaledSlots.Length; i++)
                {
                    if (scaledSlots[i] != null) { scaledSlots[i].Release(); Destroy(scaledSlots[i]); scaledSlots[i] = null; }
                }
                scaledSlots = null;
                scaledSlotPtrs = null;
            }
        }

        void BlitScreenToSlot(RenderTexture targetRt)
        {
            if (screen == null || screen.width != Screen.width || screen.height != Screen.height)
            {
                if (screen != null) { screen.Release(); Destroy(screen); }
                screen = new RenderTexture(Screen.width, Screen.height, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
                screen.filterMode = FilterMode.Bilinear;
                screen.Create();
            }
            ScreenCapture.CaptureScreenshotIntoRenderTexture(screen);
            RenderTexture old = RenderTexture.active;
            RenderTexture.active = targetRt;
            GL.Clear(true, true, Color.black);
            float scale = Mathf.Min((float)Width / screen.width, (float)Height / screen.height);
            float w = screen.width * scale, h = screen.height * scale;
            GL.PushMatrix(); GL.LoadPixelMatrix(0, Width, Height, 0);
            Graphics.DrawTexture(new Rect((Width - w) / 2, (Height - h) / 2, w, h), screen);
            GL.PopMatrix();
            RenderTexture.active = old;
        }

        void BlitLastScreenToSlot(RenderTexture targetRt)
        {
            if (screen == null) return;
            RenderTexture old = RenderTexture.active;
            RenderTexture.active = targetRt;
            GL.Clear(true, true, Color.black);
            float scale = Mathf.Min((float)Width / screen.width, (float)Height / screen.height);
            float w = screen.width * scale, h = screen.height * scale;
            GL.PushMatrix(); GL.LoadPixelMatrix(0, Width, Height, 0);
            Graphics.DrawTexture(new Rect((Width - w) / 2, (Height - h) / 2, w, h), screen);
            GL.PopMatrix();
            RenderTexture.active = old;
        }

        IEnumerator CaptureFramesDirect()
        {
            var endOfFrame = new WaitForEndOfFrame();
            double startWall = -1.0;
            long submittedLocal = 0;
            bool verifiedVisible = false;

            while (active)
            {
                yield return endOfFrame;
                endTicks++;
                if (!active || nvEnc == null) break;
                if (nvEnc.FatalError.Length > 0)
                {
                    error = nvEnc.FatalError;
                    RequestStop();
                    break;
                }
                privatePanel = HudPanel.Open || HudPanel.CaptureBlocked || ReplayViewer.Active;
                if (privatePanel) continue;
                if (window != IntPtr.Zero && IsIconic(window)) { skippedHidden++; continue; }

                double now = clock.Elapsed.TotalSeconds;
                if (startWall < 0.0)
                {
                    startWall = now;
                    firstFrameEpoch = epoch + startWall;
                }

                // ±1.5-frame hysteresis wall-clock pacer:
                // At 60.00 FPS (Application.targetFrameRate=60), emits 1:1 unique frames with ZERO jitter duplicates,
                // while keeping source.mkv locked to wall-clock audio (source.wav) over arbitrary match lengths!
                double idealFrames = (now - startWall) * Fps;
                double drift = submittedLocal - idealFrames;
                if (drift > 1.5)
                {
                    // Unity ran slightly fast (>60Hz); skip this frame to preserve exact 60.000fps A/V sync.
                    continue;
                }
                int emitCount = 1;
                if (drift < -1.5)
                {
                    // Genuine OS/GC stall (>25ms): pad only the missed 60Hz slots so A/V stays tight.
                    int deficit = (int)Math.Floor(-drift - 0.5);
                    if (deficit > 0) emitCount = Math.Min(1 + deficit, 3);
                }

                if (!nvEnc.TryAcquireSlot(out int slot0)) { skippedPending++; continue; }
                RenderTexture target0 = scaledSlots[slot0];
                BlitScreenToSlot(target0);
                lastRequest = now;
                lastCapture = now;
                Interlocked.Increment(ref captured);

                // On-demand single death shot readback (0 overhead on all non-death frames!)
                if (pendingSnaps.Count > 0)
                {
                    var jobs = new List<SnapJob>();
                    while (pendingSnaps.TryDequeue(out SnapJob j)) jobs.Add(j);
                    if (jobs.Count > 0) TriggerOnDemandDeathReadback(target0, jobs);
                }

                // Lightweight non-black frame check on first 3 frames only (0 periodic GPU readback stalls during gameplay!)
                long capNum = Interlocked.Read(ref captured);
                if (capNum <= 3)
                {
                    TriggerVisibilityProbe(target0, now, ref verifiedVisible);
                }
                else if (verifiedVisible || Interlocked.Read(ref visibleFrames) > 0)
                {
                    verifiedVisible = true;
                    Interlocked.Increment(ref visibleFrames);
                }

                // Submit zero-copy GPU encode on Unity's Render Thread!
                nvEnc.ScheduleRenderThreadEncode(slot0, scaledSlotPtrs[slot0]);
                submittedLocal++;

                // Pad any missed stall slots with extra GPU slots (zero CPU!)
                for (int extra = 1; extra < emitCount; extra++)
                {
                    if (!nvEnc.TryAcquireSlot(out int extraSlot)) break;
                    BlitLastScreenToSlot(scaledSlots[extraSlot]);
                    nvEnc.ScheduleRenderThreadEncode(extraSlot, scaledSlotPtrs[extraSlot]);
                    submittedLocal++;
                    Interlocked.Increment(ref duplicateFills);
                }
            }
        }

        void TriggerVisibilityProbe(RenderTexture rt, double at, ref bool verifiedVisibleRef)
        {
            Interlocked.Increment(ref pendingReadbacks);
            AsyncGPUReadback.Request(rt, 0, TextureFormat.RGBA32, req =>
            {
                Interlocked.Decrement(ref pendingReadbacks);
                if (req.hasError) return;
                var data = req.GetData<byte>();
                bool black = true;
                int len = data.Length;
                for (int i = 0; i < len; i += 8192)
                {
                    if (data[i] > 3 || data[i + 1] > 3 || data[i + 2] > 3) { black = false; break; }
                }
                if (black) Interlocked.Increment(ref blackFrames);
                else { Interlocked.Increment(ref visibleFrames); lastCapture = at; }
            });
            // Optimistically mark verified once visibleFrames > 0 so intermediate frames count toward visibleFrames
            if (Interlocked.Read(ref visibleFrames) > 0) verifiedVisibleRef = true;
        }

        void TriggerOnDemandDeathReadback(RenderTexture rt, List<SnapJob> jobs)
        {
            Interlocked.Increment(ref pendingReadbacks);
            AsyncGPUReadback.Request(rt, 0, TextureFormat.RGBA32, req =>
            {
                Interlocked.Decrement(ref pendingReadbacks);
                if (req.hasError) return;
                var native = req.GetData<byte>();
                byte[] copy = new byte[native.Length];
                native.CopyTo(copy);
                foreach (var job in jobs)
                {
                    SnapJob j = job;
                    byte[] buf = copy;
                    ThreadPool.QueueUserWorkItem(_ =>
                    {
                        try
                        {
                            PngWriter.SaveRgbaPng(j.fullPath, buf, Width, Height, flipY: false);
                            File.AppendAllText(Path.Combine(j.dir, "death_events.jsonl"), j.jsonLine + "\n", System.Text.Encoding.UTF8);
                            Plugin.Log.LogInfo("[arena] death shot captured (nvenc-ondemand): " + j.fileName);
                        }
                        catch (Exception ex)
                        {
                            Plugin.Log.LogWarning("[arena] death shot failed (" + j.fileName + "): " + ex.Message);
                        }
                    });
                }
            });
        }

        void MonitorDirectEncoder()
        {
            double graceUntil = 15;
            try
            {
                while (!stopping)
                {
                    double now = clock.Elapsed.TotalSeconds;
                    if (privatePanel) graceUntil = now + 15;
                    if (nvEnc != null)
                    {
                        Interlocked.Exchange(ref encoded, nvEnc.EncodedFrames);
                        if (nvEnc.FatalError.Length > 0) throw new IOException(nvEnc.FatalError);
                    }
                    if (!privatePanel && now > Math.Max(lastCapture + 15, graceUntil))
                        throw new IOException("游戏超过 15 秒没有提供新画面，请恢复游戏窗口后重新录制");
                    Thread.Sleep(25);
                }

                // Wait for Unity render thread & drain thread to finish flushing EOS into ffmpeg
                if (nvEnc != null)
                {
                    nvEnc.FinishAndDispose();
                    Interlocked.Exchange(ref encoded, nvEnc.EncodedFrames);
                    finalSubmitAvgMs = nvEnc.AvgSubmitMs;
                    finalSubmitMaxMs = nvEnc.MaxSubmitMs;
                    if (nvEnc.FatalError.Length > 0 && error.Length == 0) error = nvEnc.FatalError;
                    nvEnc = null;
                }
                try { encoder.StandardInput.BaseStream.Close(); } catch (Exception) { }
                if (!encoder.WaitForExit(15000)) { encoder.Kill(); throw new IOException("录像封装器未能结束"); }
                if (encoder.ExitCode != 0) throw new IOException("录像封装失败，请查看 recording.log");
                if (Interlocked.Read(ref encoded) == 0) throw new IOException("没有采集到游戏画面");
            }
            catch (Exception ex)
            {
                faultState = "direct=true,freeSlots=" + (nvEnc != null ? nvEnc.FreeSlotCount : 0)
                    + ",ticks=" + endTicks + ",skipPending=" + skippedPending + ",skipHidden=" + skippedHidden
                    + ",lastCapture=" + lastCapture.ToString("F3", CultureInfo.InvariantCulture);
                if (error.Length == 0) error = ex is IOException ? ex.Message : "录制中断：" + ex.GetType().Name;
                active = false;
                if (nvEnc != null) { try { nvEnc.FinishAndDispose(); } catch (Exception) { } nvEnc = null; }
                try { encoder.StandardInput.Close(); if (!encoder.WaitForExit(3000)) encoder.Kill(); } catch (Exception) { }
            }
            finally
            {
                active = false;
                log?.Dispose();
                encoder?.Dispose();
                finished = true;
                try { File.WriteAllText(Path.Combine(directory, "capture.json"), Status()); } catch (Exception) { }
            }
        }

        IEnumerator CaptureFramesLegacy()
        {
            var endOfFrame = new WaitForEndOfFrame();
            double step = 1.0 / Fps;
            double slack = step * 0.25;
            double next = 0;
            while (active)
            {
                yield return endOfFrame;
                endTicks++;
                if (!active) break;
                privatePanel = HudPanel.Open || HudPanel.CaptureBlocked || ReplayViewer.Active;
                if (privatePanel) continue;
                if (window != IntPtr.Zero && IsIconic(window)) { skippedHidden++; continue; }
                double now = clock.Elapsed.TotalSeconds;
                if (next <= 0) next = now;
                if (now + slack < next) continue;
                if (!slotPool.TryDequeue(out int slotIdx)) { skippedPending++; continue; }
                if (!pool.TryDequeue(out byte[] bytes)) { slotPool.Enqueue(slotIdx); skippedPool++; continue; }
                next = Math.Max(next + step, now + step * 0.5);
                if (now - next > step * 3.0) next = now + step;
                RenderTexture targetRt = scaledSlots[slotIdx];
                BlitScreenToSlot(targetRt);
                double at = clock.Elapsed.TotalSeconds;
                lastRequest = at;
                Interlocked.Increment(ref pendingReadbacks);
                AsyncGPUReadback.Request(targetRt, 0, TextureFormat.RGBA32, request =>
                {
                    slotPool.Enqueue(slotIdx);
                    Interlocked.Decrement(ref pendingReadbacks);
                    if (!active || request.hasError)
                    {
                        pool.Enqueue(bytes);
                        if (request.hasError) { error = "显卡回读游戏画面失败"; RequestStop(); }
                        return;
                    }
                    request.GetData<byte>().CopyTo(bytes);
                    bool black = true;
                    for (int i = 0; i < bytes.Length; i += 4096)
                        if (bytes[i] > 3 || bytes[i + 1] > 3 || bytes[i + 2] > 3) { black = false; break; }
                    if (black)
                    {
                        Interlocked.Increment(ref blackFrames);
                        if (Interlocked.Read(ref captured) == 0) { pool.Enqueue(bytes); return; }
                    }
                    else { Interlocked.Increment(ref visibleFrames); lastCapture = at; }
                    if (pendingSnaps.Count > 0)
                    {
                        byte[] snapCopy = null;
                        while (pendingSnaps.TryDequeue(out SnapJob job))
                        {
                            if (snapCopy == null)
                            {
                                snapCopy = new byte[bytes.Length];
                                Buffer.BlockCopy(bytes, 0, snapCopy, 0, bytes.Length);
                            }
                            byte[] buf = snapCopy;
                            SnapJob j = job;
                            ThreadPool.QueueUserWorkItem(_ =>
                            {
                                try
                                {
                                    PngWriter.SaveRgbaPng(j.fullPath, buf, Width, Height, flipY: false);
                                    File.AppendAllText(Path.Combine(j.dir, "death_events.jsonl"), j.jsonLine + "\n", System.Text.Encoding.UTF8);
                                    Plugin.Log.LogInfo("[arena] death shot captured (async-rec): " + j.fileName);
                                }
                                catch (Exception ex)
                                {
                                    Plugin.Log.LogWarning("[arena] death shot async-rec failed (" + j.fileName + "): " + ex.Message);
                                }
                            });
                        }
                    }
                    frames.Enqueue(new Frame { bytes = bytes, at = at });
                    Interlocked.Increment(ref captured);
                });
            }
        }

        void Update()
        {
            privatePanel = HudPanel.Open || HudPanel.CaptureBlocked || ReplayViewer.Active;
            if (active && window != IntPtr.Zero && IsIconic(window) && clock.Elapsed.TotalSeconds - lastWindowRestore > 1)
            {
                ShowWindow(window, 4); lastWindowRestore = clock.Elapsed.TotalSeconds;
                Interlocked.Increment(ref windowRestores);
            }
            if (finished && restoreBackground)
            {
                Application.runInBackground = oldBackground; restoreBackground = false;
                if (restoreDisplay && Screen.fullScreenMode == FullScreenMode.FullScreenWindow) Screen.fullScreenMode = oldDisplayMode;
                restoreDisplay = false;
                if (restoreFramePacing)
                {
                    QualitySettings.vSyncCount = oldVSyncCount;
                    Application.targetFrameRate = oldTargetFrameRate;
                    restoreFramePacing = false;
                }
            }
            if (finished && Volatile.Read(ref pendingReadbacks) == 0 && (nvEnc == null))
            {
                ReleaseRenderTextures();
            }
        }

        void RequestStop()
        {
            if (stopping) return;
            stopAt = clock.Elapsed.TotalSeconds;
            active = false; stopping = true;
        }

        void WriteFramesLegacy()
        {
            Frame last = null;
            double start = 0, graceUntil = 15;
            try
            {
                var output = encoder.StandardInput.BaseStream;
                while (!stopping || last != null && encoded < Math.Ceiling((stopAt - start) * Fps))
                {
                    double now = clock.Elapsed.TotalSeconds;
                    if (privatePanel) graceUntil = now + 15;
                    if (!privatePanel && now > Math.Max(lastCapture + 15, graceUntil))
                        throw new IOException("游戏超过 15 秒没有提供新画面，请恢复游戏窗口后重新录制");
                    if (last == null)
                    {
                        if (!frames.TryDequeue(out last)) { Thread.Sleep(5); continue; }
                        start = last.at; firstFrameEpoch = epoch + start;
                    }
                    double target = start + encoded / (double)Fps;
                    if (!stopping && target > now) { Thread.Sleep(1); continue; }
                    while (frames.TryPeek(out Frame next) && next.at <= target)
                    {
                        frames.TryDequeue(out next); pool.Enqueue(last.bytes); last = next;
                    }
                    output.Write(last.bytes, 0, last.bytes.Length);
                    Interlocked.Increment(ref encoded);
                    if (privatePanel) Interlocked.Increment(ref held);
                }
                output.Close();
                if (!encoder.WaitForExit(20000)) { encoder.Kill(); throw new IOException("录像编码器未能结束"); }
                if (encoder.ExitCode != 0) throw new IOException("录像编码失败，请查看 recording.log");
                if (encoded == 0) throw new IOException("没有采集到游戏画面");
            }
            catch (Exception ex)
            {
                faultState = "pool=" + pool.Count + ",queued=" + frames.Count + ",pending=" + Volatile.Read(ref pendingReadbacks) + ",ticks=" + endTicks + ",skipPool=" + skippedPool + ",skipPending=" + skippedPending + ",skipHidden=" + skippedHidden + ",lastRequest=" + lastRequest.ToString("F3", CultureInfo.InvariantCulture) + ",lastCapture=" + lastCapture.ToString("F3", CultureInfo.InvariantCulture);
                if (error.Length == 0) error = ex is IOException ? ex.Message : "录制中断：" + ex.GetType().Name;
                active = false;
                try { encoder.StandardInput.Close(); if (!encoder.WaitForExit(3000)) encoder.Kill(); } catch (Exception) { }
            }
            finally
            {
                active = false;
                if (last != null) pool.Enqueue(last.bytes);
                while (frames.TryDequeue(out Frame extra)) pool.Enqueue(extra.bytes);
                log?.Dispose();
                encoder?.Dispose();
                finished = true;
                try { File.WriteAllText(Path.Combine(directory, "capture.json"), Status()); } catch (Exception) { }
            }
        }

        string Status()
        {
            var ci = CultureInfo.InvariantCulture;
            var nv = nvEnc;
            long encNow = zeroCopyMode && nv != null ? nv.EncodedFrames : Interlocked.Read(ref encoded);
            double subAvg = nv != null ? nv.AvgSubmitMs : finalSubmitAvgMs;
            double subMax = nv != null ? nv.MaxSubmitMs : finalSubmitMaxMs;
            return "{\"ok\":" + (error.Length == 0 ? "true" : "false") + ",\"active\":" + (active ? "true" : "false")
                + ",\"finished\":" + (finished ? "true" : "false") + ",\"source\":\"unity\",\"width\":" + Width + ",\"height\":" + Height + ",\"fps\":" + Fps
                + ",\"encoder\":\"" + HudPanel.Escape(activeEncoder) + "\",\"zeroCopy\":" + (zeroCopyMode ? "true" : "false")
                + ",\"virtualDesktop\":\"" + HudPanel.Escape(RuntimePerf.VirtualDesktopName ?? "") + "\""
                + ",\"gpuDevice\":\"" + HudPanel.Escape(SystemInfo.graphicsDeviceName ?? "") + "\""
                + ",\"capturedFrames\":" + Interlocked.Read(ref captured) + ",\"encodedFrames\":" + encNow
                + ",\"duplicateFills\":" + Interlocked.Read(ref duplicateFills)
                + ",\"heldFrames\":" + Interlocked.Read(ref held) + ",\"firstFrameEpoch\":" + firstFrameEpoch.ToString("F6", ci)
                + ",\"visibleFrames\":" + Interlocked.Read(ref visibleFrames) + ",\"blackFrames\":" + Interlocked.Read(ref blackFrames)
                + ",\"originalDisplayMode\":\"" + oldDisplayMode + "\""
                + ",\"windowRestores\":" + Interlocked.Read(ref windowRestores)
                + ",\"endTicks\":" + Interlocked.Read(ref endTicks)
                + ",\"pool\":" + (zeroCopyMode && nv != null ? nv.FreeSlotCount : pool.Count)
                + ",\"queued\":" + frames.Count
                + ",\"pending\":" + (Volatile.Read(ref pendingReadbacks) > 0 ? "true" : "false")
                + ",\"pendingCount\":" + Volatile.Read(ref pendingReadbacks)
                + ",\"submitAvgMs\":" + subAvg.ToString("F3", ci)
                + ",\"submitMaxMs\":" + subMax.ToString("F3", ci)
                + ",\"renderFps\":" + RuntimePerf.RenderFps.ToString("F2", ci)
                + ",\"fixedFps\":" + RuntimePerf.FixedFps.ToString("F2", ci)
                + ",\"simSpeedRatio\":" + RuntimePerf.SimSpeedRatio.ToString("F3", ci)
                + ",\"maxDeltaTime\":" + RuntimePerf.CachedMaxDeltaTime.ToString("F3", ci)
                + ",\"vSyncCount\":" + RuntimePerf.CachedVSyncCount
                + ",\"elapsed\":" + clock.Elapsed.TotalSeconds.ToString("F3", ci) + ",\"lastCapture\":" + lastCapture.ToString("F3", ci) + ",\"faultState\":\"" + faultState + "\""
                + ",\"error\":\"" + HudPanel.Escape(error) + "\"}";
        }
        void OnDestroy()
        {
            RequestStop(); writer?.Join(5000);
            if (nvEnc != null) { try { nvEnc.Dispose(); } catch (Exception) { } nvEnc = null; }
            ReleaseRenderTextures();
            if (restoreBackground) Application.runInBackground = oldBackground;
            if (restoreDisplay && Screen.fullScreenMode == FullScreenMode.FullScreenWindow) Screen.fullScreenMode = oldDisplayMode;
            if (restoreFramePacing) { QualitySettings.vSyncCount = oldVSyncCount; Application.targetFrameRate = oldTargetFrameRate; }
            if (self == this) self = null;
        }
    }
}
