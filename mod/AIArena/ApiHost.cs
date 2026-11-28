using System;
using System.Collections.Generic;
using System.Collections.Concurrent;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Local HTTP endpoint for the AI orchestrator.
    ///
    ///   GET /state          current match snapshot (phase, players, scores)
    ///   GET /events?n=100   recent game events (JSON array, newest last)
    ///   GET /map            level terrain + placed pieces + goal + player positions
    ///   GET /pieces         catalog of placeable pieces
    ///   GET /screenshot     PNG of the game view with world-grid overlay
    ///   GET /screenshotinfo world->screen mapping for the last screenshot
    ///   GET /place?player=1&piece=Bomb&x=-16&y=-3&rot=0   place a piece (PLACE phase)
    ///   GET /input?player=1&key=right&pressed=1           hold/release a key (PLAY phase)
    ///   GET /stop?player=1                                  release all keys
    ///
    /// Requests touching Unity APIs are dispatched to the main thread via a
    /// queue; the listener thread blocks until the work is done.
    /// </summary>
    internal class ApiHost : MonoBehaviour
    {
        public const int Port = 28850;

        private volatile string cachedState = "{\"status\":\"warming_up\"}";
        private volatile string cachedSplashDebug = "{}";
        private HttpListener listener;
        private Thread listenerThread;
        private readonly BlockingCollection<HttpListenerContext> controlRequests = new BlockingCollection<HttpListenerContext>();
        private readonly object captureLock = new object();

        private class PendingRequest
        {
            public Func<string> work;
            public bool isScreenshot;
            public readonly ManualResetEventSlim done = new ManualResetEventSlim(false);
            public string result;
        }

        private readonly Queue<PendingRequest> requestQueue = new Queue<PendingRequest>();
        private readonly object queueLock = new object();

        private void Start()
        {
            DontDestroyOnLoad(gameObject);
            listenerThread = new Thread(ListenerBootstrap) { IsBackground = true };
            listenerThread.Start();
            new Thread(() =>
            {
                foreach (var request in controlRequests.GetConsumingEnumerable()) HandleSafely(request);
            }) { IsBackground = true }.Start();
        }

        // Port 28850 can linger after a killed game process (HTTP.sys holds the
        // orphaned listener). Retry for a minute instead of dying permanently.
        private void ListenerBootstrap()
        {
            for (int attempt = 1; attempt <= 20; attempt++)
            {
                try
                {
                    listener = new HttpListener();
                    listener.Prefixes.Add("http://127.0.0.1:" + Port + "/");
                    listener.Start();
                    Plugin.Log.LogInfo("[AIArena] API listening on http://127.0.0.1:" + Port + "/state");
                    ListenLoop();
                    return;
                }
                catch (Exception ex)
                {
                    Plugin.Log.LogWarning("[AIArena] API 端口暂被占用，3 秒后重试（" + attempt + "/20）：" + ex.Message);
                    try { listener?.Close(); } catch (Exception) { }
                    listener = null;
                    Thread.Sleep(3000);
                }
            }
            Plugin.Log.LogError("[AIArena] HttpListener failed to start after 20 attempts");
        }

        private float splashWatchdogTimer;
        private float nextStateCacheAt;
        private static readonly System.Reflection.FieldInfo PlacementTimerField =
            typeof(VersusControl).GetField("placementTimer",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);

        private void Update()
        {
            float nowUnscaled = Time.unscaledTime;
            if (nowUnscaled >= nextStateCacheAt || Time.frameCount <= 3)
            {
                nextStateCacheAt = nowUnscaled + 0.08f;
                try
                {
                    cachedState = BuildStateJson();
                }
                catch (Exception ex)
                {
                    cachedState = "{\"status\":\"error\",\"message\":\"" + Escape(ex.Message) + "\"}";
                }
            }

            lock (queueLock)
            {
                while (rawQueue.Count > 0)
                {
                    try { rawQueue.Dequeue()(); }
                    catch (Exception ex) { Plugin.Log.LogError("[AIArena] raw dispatch failed: " + ex); }
                }
                while (requestQueue.Count > 0)
                {
                    PendingRequest req = requestQueue.Dequeue();
                    try
                    {
                        if (req.isScreenshot)
                        {
                            GameApi.screenshotDone.Reset();
                            StartCoroutine(CaptureFor(req));
                        }
                        else
                        {
                            req.result = req.work();
                            req.done.Set();
                        }
                    }
                    catch (Exception ex)
                    {
                        req.result = GameApi.Error("dispatch failed: " + ex.Message);
                        Plugin.Log.LogError("[AIArena] dispatch failed: " + ex);
                        req.done.Set();
                    }
                }
            }

            splashWatchdogTimer += Time.unscaledDeltaTime;
            if (splashWatchdogTimer > 3f)
            {
                splashWatchdogTimer = 0f;
                RunSplashWatchdog();
            }
        }

        private System.Collections.IEnumerator CaptureFor(PendingRequest req)
        {
            yield return GameApi.CaptureScreenshot();
            req.result = GameApi.lastScreenshot != null ? "OK" : GameApi.lastScreenshotInfo;
            req.done.Set();
        }

        // Startup splashes (BlackFade / Splash / AudioSplash) can get stuck in
        // SHOW when the backend is unreachable and the normal skip path never
        // runs. Force-hide them ONLY if they persist far longer than any
        // legitimate scene-transition fade — never kill an active transition.
        private static readonly string[] stuckSplashNames = { "BlackFade", "Splash", "AudioSplash" };
        private const float StuckThresholdSeconds = 15f;
        private static readonly Dictionary<int, float> splashStateSince = new Dictionary<int, float>();

        private static void RunSplashWatchdog()
        {
            if (!Arena.SessionActive) return;
            if (Arena.IsBooting || Time.realtimeSinceStartup < Arena.SuppressSplashUntil) return;
            var seen = new HashSet<int>();
            foreach (UISplashScreen s in UnityEngine.Object.FindObjectsOfType<UISplashScreen>())
            {
                if (!s.gameObject.activeInHierarchy) continue;
                bool watched = false;
                foreach (string n in stuckSplashNames)
                {
                    if (s.name == n || s.name == n + "(Clone)") { watched = true; break; }
                }
                if (!watched) continue;
                if (s.State != UISplashScreen.STATE.SHOW && s.State != UISplashScreen.STATE.FADING_IN) continue;

                int id = s.GetInstanceID();
                seen.Add(id);
                if (!splashStateSince.TryGetValue(id, out float since))
                {
                    splashStateSince[id] = Time.realtimeSinceStartup;
                    continue;
                }
                if (Time.realtimeSinceStartup - since < StuckThresholdSeconds) continue;

                Plugin.Log.LogInfo("[AIArena] force-hiding stuck splash: " + s.name + " (state " + s.State + " for " + (Time.realtimeSinceStartup - since).ToString("F0") + "s)");
                s.Hide();
                s.Skip();
                Canvas canvas = s.GetComponent<Canvas>();
                if (canvas != null) canvas.enabled = false;
                CanvasGroup group = s.GetComponent<CanvasGroup>();
                if (group != null) group.alpha = 0f;
                splashStateSince.Remove(id);
            }
            // forget splashes that left the watched state
            var stale = new List<int>();
            foreach (int id in splashStateSince.Keys)
            {
                if (!seen.Contains(id)) stale.Add(id);
            }
            foreach (int id in stale) splashStateSince.Remove(id);
        }

        private void ListenLoop()
        {
            while (listener != null && listener.IsListening)
            {
                HttpListenerContext ctx = null;
                try
                {
                    ctx = listener.GetContext();
                    string path = ctx.Request.Url.AbsolutePath;
                    if (path == "/screenshot" || path == "/state" || path == "/health" || path == "/hud" || path == "/hud/info" || path == "/arena/sim/status" || path == "/arena/sim/result")
                    {
                        var displayRequest = ctx;
                        ThreadPool.QueueUserWorkItem(_ => HandleSafely(displayRequest));
                    }
                    else controlRequests.Add(ctx);
                }
                catch (Exception)
                {
                    try { ctx?.Response.OutputStream.Close(); } catch (Exception) { }
                }
            }
        }

        private void HandleSafely(HttpListenerContext ctx)
        {
            try
            {
                // Capture uses shared frame buffers, so concurrent viewers share this lock.
                if (ctx.Request.Url.AbsolutePath == "/screenshot")
                {
                    lock (captureLock) HandleRequest(ctx);
                }
                else HandleRequest(ctx);
            }
            catch (Exception) { try { ctx.Response.OutputStream.Close(); } catch (Exception) { } }
        }

        private void HandleRequest(HttpListenerContext ctx)
        {
            string path = ctx.Request.Url.AbsolutePath;
            var q = ParseQuery(ctx.Request.Url.Query);

            if (path == "/screenshot")
            {
                GameApi.shotView = q.ContainsKey("view") ? q["view"] : "level";
                int longEdge;
                GameApi.shotLong = q.ContainsKey("long") && int.TryParse(q["long"], out longEdge) ? longEdge : 0;
                GameApi.shotFormat = q.ContainsKey("format") ? q["format"] : "png";
                int quality;
                GameApi.shotQuality = q.ContainsKey("quality") && int.TryParse(q["quality"], out quality) ? quality : 78;
                var req = new PendingRequest { isScreenshot = true };
                Enqueue(req);
                if (req.done.Wait(8000) && GameApi.lastScreenshot != null)
                {
                    ctx.Response.Headers["X-Arena-Frame"] = GameApi.lastScreenshotInfo;
                    ctx.Response.Headers["X-Arena-Held"] = GameApi.screenshotHeld ? "true" : "false";
                    WriteBytes(ctx, GameApi.lastScreenshot, GameApi.lastScreenshotMime ?? "image/png");
                }
                else
                {
                    WriteJson(ctx, GameApi.Error("screenshot timeout"), 504);
                }
                return;
            }

            string body;
            int status = 200;
            if (ExternalRun.Current != null && !ExternalRun.Current.Finished && (path == "/match/reset" || path == "/arena/boot" || path == "/round/next"))
            {
                WriteJson(ctx, GameApi.Error("实验控制仍在收尾，请先取消或退出 AI"), 409);
                return;
            }
            switch (path)
            {
                case "/":
                case "/state":
                    body = cachedState;
                    break;
                case "/splashdebug":
                    body = Dispatch(() => BuildSplashDebug());
                    break;
                case "/perf":
                {
                    if (ctx.Request.HttpMethod == "POST")
                    {
                        ReadBody(ctx);
                        int? vs = q.ContainsKey("vsync") && int.TryParse(q["vsync"], out int vsv) ? (int?)vsv : null;
                        int? tf = q.ContainsKey("targetFps") && int.TryParse(q["targetFps"], out int tfv) ? (int?)tfv : null;
                        float? md = q.ContainsKey("maxDt") && float.TryParse(q["maxDt"], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float mdv) ? (float?)mdv : null;
                        body = Dispatch(() => RuntimePerf.Configure(vs, tf, md));
                    }
                    else
                    {
                        body = Dispatch(() => RuntimePerf.Json());
                    }
                    break;
                }
                case "/events":
                    body = EventLog.RecentAsJson(GetInt(q, "n", 100));
                    break;
                case "/screenshotinfo":
                    body = GameApi.lastScreenshotInfo;
                    break;
                case "/hud/info":
                    body = Dispatch(() => SettingsUi.Describe());
                    break;
                case "/recording/start":
                    string recordingBody = ReadBody(ctx);
                    body = Dispatch(() => NativeRecording.Start(recordingBody));
                    break;
                case "/recording/stop":
                    body = Dispatch(() => NativeRecording.Stop());
                    break;
                case "/recording/status":
                    body = Dispatch(() => NativeRecording.Describe());
                    break;
                case "/map":
                    body = Dispatch(() => GameApi.ExportMap());
                    break;
                case "/pieces":
                    body = Dispatch(() => GameApi.ListPieces());
                    break;
                case "/audit/pieces":
                    body = Dispatch(() => PieceAuditLab.AuditAllPieces());
                    break;
                case "/audit/place":
                {
                    string auditPlaceBody = ReadBody(ctx);
                    var req = new PendingRequest();
                    EnqueueRaw(() => StartCoroutine(PieceAuditLab.LabPlacePiece(auditPlaceBody, r => { req.result = r; req.done.Set(); })));
                    body = req.done.Wait(15000) ? req.result : GameApi.Error("audit place timed out");
                    break;
                }
                case "/audit/clear":
                    body = Dispatch(() => PieceAuditLab.LabClearPieces());
                    break;
                case "/place":
                {
                    int p = GetInt(q, "player", 1);
                    string pc = q.ContainsKey("piece") ? q["piece"] : "";
                    float px = GetFloat(q, "x", 0f), py = GetFloat(q, "y", 0f), pr = GetFloat(q, "rot", 0f);
                    int slot = q.ContainsKey("slot") ? GetInt(q, "slot", -1) : -1;
                    uint.TryParse(q.ContainsKey("netId") ? q["netId"] : "0", out uint pickableId);
                    var req = new PendingRequest { isScreenshot = false };
                    EnqueueRaw(() => StartCoroutine(GameApi.PlacePieceOfficial(p, pc, px, py, pr, slot, r => { req.result = r; req.done.Set(); }, pickableId)));
                    body = req.done.Wait(45000) ? req.result : GameApi.Error("place request timed out");
                    break;
                }
                case "/box":
                    body = Dispatch(() => GameApi.ListBoxOfferings());
                    break;
                case "/presentation/info":
                    body = Dispatch(() => "{\"placement\":" + PartyPresentation.Describe() + ",\"finishers\":" + GoalCelebration.Describe() + "}");
                    break;
                case "/replay/info":
                    body = Dispatch(() => ReplayBoxes.Info());
                    break;
                case "/replay/watch":
                    string watchBody = ReadBody(ctx);
                    body = Dispatch(() => ReplayViewer.Watch(watchBody));
                    break;
                case "/replay/config":
                    string replayBody = ReadBody(ctx);
                    body = Dispatch(() => ReplayBoxes.Configure(replayBody));
                    break;
                case "/presentation/appearance":
                    body = Dispatch(() => PlacementAppearance.Describe(q.ContainsKey("piece") ? q["piece"] : "Hay Bale"));
                    break;
                case "/presentation/stage":
                    body = Dispatch(() => PartyPresentation.SetStage(q.ContainsKey("stage") ? q["stage"] : "clear"));
                    break;
                case "/box/select":
                {
                    uint.TryParse(q.ContainsKey("netId") ? q["netId"] : "0", out uint id);
                    var req = new PendingRequest();
                    EnqueueRaw(() => StartCoroutine(PartyPresentation.Pick(GetInt(q, "player", 1), q.ContainsKey("piece") ? q["piece"] : "", GetInt(q, "slot", -1), id, q.ContainsKey("caption") ? q["caption"] : "", r => { req.result = r; req.done.Set(); })));
                    body = req.done.Wait(12000) ? req.result : GameApi.Error("选物演出未收到确认，请重新读取手持物");
                    break;
                }
                case "/presentation/place":
                {
                    var req = new PendingRequest();
                    EnqueueRaw(() => StartCoroutine(PartyPresentation.PlacePreview(GetInt(q, "player", 1), GetFloat(q, "x", 0), GetFloat(q, "y", 0), GetFloat(q, "rot", 0), q.ContainsKey("caption") ? q["caption"] : "", r => { req.result = r; req.done.Set(); }, GetFloat(q, "hold", 8))));
                    body = req.done.Wait(10000) ? req.result : GameApi.Error("放置演出超时");
                    break;
                }
                case "/presentation/confirm":
                    body = Dispatch(() => PartyPresentation.Confirm(GetInt(q, "player", 1), GetInt(q, "success", 0) == 1, q.ContainsKey("caption") ? q["caption"] : "", GetFloat(q, "x", 0), GetFloat(q, "y", 0)));
                    break;
                case "/presentation/goal":
                    body = Dispatch(() => GoalCelebration.Present(GetInt(q, "player", 1), GetFloat(q, "x", 0), GetFloat(q, "y", 0)));
                    break;
                case "/placement/hints":
                {
                    int player = GetInt(q, "player", 1);
                    var req = new PendingRequest();
                    EnqueueRaw(() => StartCoroutine(PlacementHints.Build(player, result => { req.result = result; req.done.Set(); })));
                    body = req.done.Wait(15000) ? req.result : GameApi.Error("落点辅助预检超时");
                    break;
                }
                case "/placement/check":
                {
                    uint.TryParse(q.ContainsKey("netId") ? q["netId"] : "0", out uint netId);
                    body = Dispatch(() => PlacementHints.Check(GetInt(q, "player", 1), q.ContainsKey("piece") ? q["piece"] : "", netId,
                        GetFloat(q, "x", 0), GetFloat(q, "y", 0), GetInt(q, "rot", 0)));
                    break;
                }
                case "/input":
                    body = Dispatch(() => GameApi.SendInput(
                        GetInt(q, "player", 1),
                        q.ContainsKey("key") ? q["key"] : "",
                        GetInt(q, "pressed", 1) != 0));
                    break;
                case "/stop":
                    body = Dispatch(() => GameApi.StopAll(GetInt(q, "player", 1)));
                    break;
                case "/arena":
                    body = Arena.StatusJson;
                    break;
                case "/arena/sim/status":
                    body = Arena.SimStatusJson;
                    break;
                case "/arena/sim/result":
                    body = Arena.LastSimRoundJson;
                    break;
                case "/arena/sim/config":
                {
                    string simCfgBody = ReadBody(ctx);
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.ConfigureSim(simCfgBody) : GameApi.Error("arena not loaded"));
                    break;
                }
                case "/arena/sim/start":
                {
                    string simStartBody = ReadBody(ctx);
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.StartSimPlans(simStartBody) : GameApi.Error("arena not loaded"));
                    break;
                }
                case "/health":
                    body = Arena.HealthJson;
                    break;
                case "/window":
                    body = Dispatch(() => InspectAndOptionallyRestoreWindow(
                        GetInt(q, "restore", 0) != 0,
                        q.ContainsKey("desktop") ? q["desktop"] : null,
                        GetInt(q, "focus", 0) != 0));
                    break;
                case "/round/result":
                    body = Arena.Instance != null ? Arena.Instance.RoundResultJson : "{\"ok\":true,\"round\":0,\"players\":[]}";
                    break;
                case "/round/next":
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.RoundNext() : GameApi.Error("arena not loaded"));
                    break;
                case "/name":
                    body = Dispatch(() => GameApi.SetPlayerName(GetInt(q, "player", 1), q.ContainsKey("name") ? q["name"] : ""));
                    break;
                case "/focus":
                    body = Dispatch(() => GameApi.FocusPlayer(GetInt(q, "player", 1)));
                    break;
                case "/score":
                    body = Dispatch(() => GameApi.AddScore(GetInt(q, "player", 1), GetInt(q, "points", 0)));
                    break;
                case "/scoreboard/show":
                {
                    string scoreBody = ReadBody(ctx);
                    body = Dispatch(() => NativeScoreboard.Present(scoreBody));
                    break;
                }
                case "/scoreboard":
                    body = Dispatch(() => NativeScoreboard.Status());
                    break;
                case "/scoreboard/hide":
                    ReadBody(ctx);
                    body = Dispatch(() => NativeScoreboard.Dismiss());
                    break;
                case "/hud":
                {
                    string hudBody = ReadBody(ctx);
                    body = Dispatch(() => HudPanel.Apply(hudBody));
                    break;
                }
                case "/color":
                    body = Dispatch(() => GameApi.SetPlayerColor(GetInt(q, "player", 1), q.ContainsKey("color") ? q["color"] : ""));
                    break;
                case "/arena/turn":
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.SelectTurn(GetInt(q, "player", 0)) : GameApi.Error("arena not loaded"));
                    break;
                case "/arena/rules":
                    body = Dispatch(() => Arena.ApplyRules(GetInt(q, "bombStreak", Arena.BombStreakThreshold), GetInt(q, "bombCount", Arena.BombCount)));
                    break;
                case "/arena/unmark":
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.ClearMark() : GameApi.Error("arena not loaded"));
                    break;
                case "/arena/fill":
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.FillBots(GetInt(q, "count", 4)) : GameApi.Error("arena not loaded"));
                    break;
                case "/match/reset":
                case "/arena/boot":
                    body = Dispatch(() =>
                    {
                        if (Arena.Instance == null) return GameApi.Error("arena not loaded");
                        if (q.ContainsKey("level")) Arena.PendingLevel = q["level"];
                        if (q.ContainsKey("animals")) Arena.Roster = (q["animals"] ?? "").Split(',');
                        string playMode = q.ContainsKey("playMode") ? q["playMode"] : "turn_based";
                        string humans = q.ContainsKey("humans") ? q["humans"] : "";
                        int playersCount = GetInt(q, "players", 4);
                        int winScore = GetInt(q, "winScore", 40);
                        bool needsPlan = q.ContainsKey("needsPlan") && (q["needsPlan"] == "1" || string.Equals(q["needsPlan"], "true", StringComparison.OrdinalIgnoreCase));
                        Arena.ConfigureSession(playMode, humans, playersCount, winScore, needsPlan);
                        Arena.Instance.BeginBoot();
                        return "{\"ok\":true,\"booting\":true,\"playMode\":\"" + Escape(playMode) + "\",\"players\":" + playersCount + "}";
                    });
                    break;
                case "/arena/leave":
                    body = Dispatch(() => Arena.Instance != null ? Arena.Instance.LeaveSession() : GameApi.Error("arena not loaded"));
                    break;
                case "/arena/session/end":
                    body = Dispatch(() => Arena.Instance != null
                        ? Arena.Instance.EndSession(GetInt(q, "menu", 1) != 0)
                        : GameApi.Error("arena not loaded"));
                    break;
                case "/skip":
                    body = Dispatch(() =>
                    {
                        GameApi.SkipPlacement(GetInt(q, "player", 1));
                        return "{\"ok\":true,\"skipped\":" + GetInt(q, "player", 1) + "}";
                    });
                    break;
                case "/control/start":
                case "/control/input":
                {
                    if (ctx.Request.HttpMethod != "POST") { body = GameApi.Error("此实验接口须使用 POST"); status = 405; break; }
                    string input = ReadBody(ctx);
                    body = Dispatch(() => path == "/control/start" ? ExternalRun.Start(input) : ExternalRun.Submit(input));
                    break;
                }
                case "/control":
                    body = Dispatch(() => ExternalRun.Read(q.ContainsKey("session") ? q["session"] : ""));
                    break;
                case "/control/cancel":
                    if (ctx.Request.HttpMethod != "POST") { body = GameApi.Error("取消实验控制须使用 POST"); status = 405; break; }
                    ReadBody(ctx);
                    body = Dispatch(() => ExternalRun.Cancel(q.ContainsKey("session") ? q["session"] : ""));
                    break;
                case "/control/pause":
                {
                    if (ctx.Request.HttpMethod != "POST") { body = GameApi.Error("暂停实验控制须使用 POST"); status = 405; break; }
                    ReadBody(ctx);
                    if (!q.ContainsKey("paused") || !bool.TryParse(q["paused"], out bool paused)) { body = GameApi.Error("paused 须为 true 或 false"); status = 400; break; }
                    body = Dispatch(() => ExternalRun.Pause(q.ContainsKey("session") ? q["session"] : "", paused));
                    break;
                }
                case "/attempt":
                {
                    if (ctx.Request.HttpMethod != "POST")
                    {
                        body = GameApi.Error("POST a script to /attempt");
                        status = 405;
                        break;
                    }
                    string script = ReadBody(ctx);
                    var req = new PendingRequest();
                    EnqueueRaw(() =>
                    {
                        if (Arena.Instance == null)
                        {
                            req.result = GameApi.Error("arena not loaded");
                            req.done.Set();
                            return;
                        }
                        Arena.Instance.StartAttempt(script, r => { req.result = r; req.done.Set(); });
                    });
                    body = req.done.Wait(120000) ? req.result : GameApi.Error("attempt timed out");
                    break;
                }
                default:
                    body = GameApi.Error("unknown endpoint: " + path);
                    status = 404;
                    break;
            }
            WriteJson(ctx, body, status);
        }

        private string Dispatch(Func<string> work)
        {
            var req = new PendingRequest { work = work };
            Enqueue(req);
            if (req.done.Wait(5000))
            {
                return req.result;
            }
            return GameApi.Error("request timed out (game not running?)");
        }

        private void Enqueue(PendingRequest req)
        {
            lock (queueLock)
            {
                requestQueue.Enqueue(req);
            }
        }

        private readonly Queue<Action> rawQueue = new Queue<Action>();

        private void EnqueueRaw(Action action)
        {
            lock (queueLock)
            {
                rawQueue.Enqueue(action);
            }
        }

        private static string ReadBody(HttpListenerContext ctx)
        {
            if (!ctx.Request.HasEntityBody) return "";
            using (var reader = new System.IO.StreamReader(ctx.Request.InputStream, Encoding.UTF8))
            {
                return reader.ReadToEnd();
            }
        }

        private static Dictionary<string, string> ParseQuery(string query)
        {
            var dict = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            string q = query.TrimStart('?');
            foreach (string pair in q.Split('&'))
            {
                if (string.IsNullOrEmpty(pair)) continue;
                int eq = pair.IndexOf('=');
                if (eq < 0)
                {
                    dict[Uri.UnescapeDataString(pair)] = "";
                }
                else
                {
                    dict[Uri.UnescapeDataString(pair.Substring(0, eq))] = Uri.UnescapeDataString(pair.Substring(eq + 1));
                }
            }
            return dict;
        }

        private static int GetInt(Dictionary<string, string> q, string key, int fallback)
        {
            return q.ContainsKey(key) && int.TryParse(q[key], out int v) ? v : fallback;
        }

        private static float GetFloat(Dictionary<string, string> q, string key, float fallback)
        {
            return q.ContainsKey(key) && float.TryParse(q[key], System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture, out float v) ? v : fallback;
        }

        private static void WriteJson(HttpListenerContext ctx, string body, int status)
        {
            ctx.Response.StatusCode = status;
            WriteBytes(ctx, Encoding.UTF8.GetBytes(body), "application/json; charset=utf-8");
        }

        private static void WriteBytes(HttpListenerContext ctx, byte[] bytes, string contentType)
        {
            ctx.Response.ContentType = contentType;
            ctx.Response.ContentLength64 = bytes.Length;
            ctx.Response.OutputStream.Write(bytes, 0, bytes.Length);
            ctx.Response.OutputStream.Close();
        }

        private void OnDestroy()
        {
            try { listener?.Stop(); } catch (Exception) { }
        }

        private static string BuildStateJson()
        {
            var sb = new StringBuilder(512);
            sb.Append("{\"status\":\"ok\"");
            sb.Append(",\"scene\":\"").Append(Escape(UnityEngine.SceneManagement.SceneManager.GetActiveScene().name)).Append("\"");

            GameControl gc = GameApi.CurrentGame();
            sb.Append(",\"buddy\":\"").Append(Escape(Companion.Status)).Append("\"");
            if (gc == null)
            {
                sb.Append(",\"phase\":\"NONE\",\"players\":[]}");
                return sb.ToString();
            }

            sb.Append(",\"phase\":\"").Append(gc.Phase).Append("\"");
            sb.Append(",\"simultaneous\":").Append(Arena.SimultaneousMode ? "true" : "false");
            sb.Append(",\"simWaiting\":").Append(Arena.SimWaitingForPlan ? "true" : "false");
            sb.Append(",\"simRunning\":").Append(Arena.SimRunning ? "true" : "false");
            sb.Append(",\"hudOpen\":").Append(HudPanel.Open ? "true" : "false");
            sb.Append(",\"captureBlocked\":").Append(HudPanel.CaptureBlocked ? "true" : "false");
            sb.Append(",\"inputFieldActive\":").Append(Controller.InputFieldIsActive ? "true" : "false");
            sb.Append(",\"timeScale\":").Append(Time.timeScale.ToString("F2", System.Globalization.CultureInfo.InvariantCulture));
            sb.Append(",\"nextPhase\":\"").Append(gc.NextPhase).Append("\"");
            sb.Append(",\"mode\":\"").Append(GameSettings.GetInstance().GameMode).Append("\"");
            sb.Append(",\"usePlaceTimer\":").Append(GameSettings.GetInstance().UsePlaceTimer ? "true" : "false");
            if (gc is VersusControl vc)
            {
                object pt = PlacementTimerField?.GetValue(vc);
                if (pt is float f)
                {
                    sb.Append(",\"placeTimer\":").Append(f.ToString("F1", System.Globalization.CultureInfo.InvariantCulture));
                }
            }

            GameState gs = GameState.GetInstance();
            int scoreSlots = Math.Max(4, gs != null && gs.PlayerScores != null ? gs.PlayerScores.Length : 4);
            int[] liveScores = new int[scoreSlots];
            int[] rawScores = new int[scoreSlots];
            if (Arena.SimultaneousMode && ScoreKeeper.Instance != null)
            {
                foreach (GamePlayer gp in GameApi.GetPlayers(gc))
                {
                    if (gp == null) continue;
                    int idx = gp.networkNumber - 1;
                    if (idx >= 0 && idx < scoreSlots)
                    {
                        int raw = ScoreKeeper.Instance.GetPlayerTotal(gp);
                        rawScores[idx] = raw;
                        liveScores[idx] = raw / 10;
                        if (gs != null && gs.PlayerScores != null && idx < gs.PlayerScores.Length)
                            gs.PlayerScores[idx] = liveScores[idx];
                    }
                }
            }
            else if (gs != null && gs.PlayerScores != null)
            {
                for (int i = 0; i < gs.PlayerScores.Length; i++)
                {
                    liveScores[i] = gs.PlayerScores[i];
                    rawScores[i] = gs.PlayerScores[i];
                }
            }
            sb.Append(",\"scores\":[");
            for (int i = 0; i < liveScores.Length; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(liveScores[i]);
            }
            sb.Append("],\"rawScores\":[");
            for (int i = 0; i < rawScores.Length; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(rawScores[i]);
            }
            sb.Append(']');

            sb.Append(",\"players\":[");
            bool first = true;
            PartyPickCursor[] pickCursors = gc.Phase == GameControl.GamePhase.PLACE
                ? UnityEngine.Object.FindObjectsOfType<PartyPickCursor>()
                : null;
            foreach (GamePlayer gp in GameApi.GetPlayers(gc))
            {
                if (gp == null) continue;
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"num\":").Append(gp.networkNumber);
                sb.Append(",\"name\":\"").Append(Escape(gp.playerName ?? "")).Append("\"");
                sb.Append(",\"human\":").Append(Arena.IsHumanPlayer(gp.networkNumber) ? "true" : "false");
                Player pmPlayer = PlayerManager.GetInstance()?.GetPlayer(gp.networkNumber);
                Controller pCtrl = pmPlayer != null ? pmPlayer.UseController : null;
                sb.Append(",\"controller\":\"").Append(Escape(pCtrl != null ? pCtrl.GetType().Name : "none")).Append("\"");
                sb.Append(",\"controllerConnected\":").Append(pCtrl != null && pCtrl.Connected ? "true" : "false");
                sb.Append(",\"controlsPlayer\":").Append(pCtrl != null && pCtrl.ControlsPlayer(gp.networkNumber) ? "true" : "false");
                if (gp.CursorInstance != null)
                {
                    Vector3 cp = gp.CursorInstance.transform.position;
                    sb.Append(",\"cursorEnabled\":").Append(gp.CursorInstance.Enabled ? "true" : "false");
                    sb.Append(",\"cursorPos\":[").Append(cp.x.ToString("F2", System.Globalization.CultureInfo.InvariantCulture))
                      .Append(',').Append(cp.y.ToString("F2", System.Globalization.CultureInfo.InvariantCulture)).Append(']');
                }
                if (pickCursors != null)
                {
                    foreach (PartyPickCursor ppc in pickCursors)
                    {
                        if (ppc == null || ppc.AssociatedGamePlayer == null || ppc.AssociatedGamePlayer.networkNumber != gp.networkNumber) continue;
                        Vector3 pp = ppc.transform.position;
                        sb.Append(",\"pickCursorEnabled\":").Append(ppc.Enabled ? "true" : "false");
                        sb.Append(",\"pickCursorPos\":[").Append(pp.x.ToString("F2", System.Globalization.CultureInfo.InvariantCulture))
                          .Append(',').Append(pp.y.ToString("F2", System.Globalization.CultureInfo.InvariantCulture)).Append(']');
                        break;
                    }
                }
                sb.Append(",\"placed\":").Append(GameApi.HasFinishedThisBox(gp.networkNumber) ? "true" : "false");
                Character ch = gp.CharacterInstance;
                if (ch != null)
                {
                    Vector3 p = ch.transform.position;
                    sb.Append(",\"char\":\"").Append(Escape(ch.name)).Append("\"");
                    if (p.sqrMagnitude > 40000f)
                    {
                        sb.Append(",\"parked\":true");
                    }
                    else
                    {
                        sb.Append(",\"pos\":[").Append(p.x.ToString("F2")).Append(',').Append(p.y.ToString("F2")).Append(']');
                        sb.Append(",\"dead\":").Append(ch.Dead ? "true" : "false");
                    }
                }
                else
                {
                    sb.Append(",\"char\":null");
                }
                sb.Append('}');
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static string BuildSplashDebug()
        {
            var sb = new StringBuilder(1024);
            sb.Append("{\"splashes\":[");
            bool first = true;
            foreach (UISplashScreen s in UnityEngine.Object.FindObjectsOfType<UISplashScreen>())
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"path\":\"").Append(Escape(FullPath(s.transform))).Append("\"");
                sb.Append(",\"state\":\"").Append(s.State).Append("\"");
                sb.Append(",\"active\":").Append(s.gameObject.activeInHierarchy ? "true" : "false");
                sb.Append('}');
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static string FullPath(Transform t)
        {
            string p = t.name;
            while (t.parent != null)
            {
                t = t.parent;
                p = t.name + "/" + p;
            }
            return p;
        }

        private static string Escape(string s)
        {
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "");
        }

        private struct WinRect { public int Left, Top, Right, Bottom; }
        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
        [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
        [DllImport("kernel32.dll")] private static extern uint GetCurrentProcessId();
        [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
        [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hWnd);
        [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr hWnd, out WinRect rect);
        [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr hWnd, int cmd);
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")] private static extern int GetSystemMetrics(int index);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int max);
        [DllImport("user32.dll")] private static extern IntPtr GetThreadDesktop(uint threadId);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool GetUserObjectInformation(IntPtr hObj, int idx, byte[] buf, uint len, out uint needed);

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode)]
        private static extern int RegGetValueW(IntPtr hkey, string subKey, string value, uint flags, out uint type, StringBuilder data, ref uint size);

        [ComImport]
        [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        [Guid("A5CD92FF-29BE-454C-8D04-D82879FB3F1B")]
        private interface IVirtualDesktopManager
        {
            [PreserveSig] int IsWindowOnCurrentVirtualDesktop(IntPtr topLevelWindow, [MarshalAs(UnmanagedType.Bool)] out bool onCurrentDesktop);
            [PreserveSig] int GetWindowDesktopId(IntPtr topLevelWindow, out Guid desktopId);
            [PreserveSig] int MoveWindowToDesktop(IntPtr topLevelWindow, [In] ref Guid desktopId);
        }

        [ComImport]
        [Guid("AA509086-5CA9-4C25-8F95-589D3C07B48A")]
        private class VirtualDesktopManagerCom { }

        private static string ReadVirtualDesktopFriendlyName(Guid deskGuid)
        {
            if (!PlatformCompat.IsWindows || deskGuid == Guid.Empty) return "";
            try
            {
                IntPtr HKEY_CURRENT_USER = unchecked((IntPtr)(int)0x80000001);
                string subKey = @"Software\Microsoft\Windows\CurrentVersion\Explorer\VirtualDesktops\Desktops\{" + deskGuid.ToString().ToUpperInvariant() + "}";
                uint size = 512;
                var sb = new StringBuilder(256);
                if (RegGetValueW(HKEY_CURRENT_USER, subKey, "Name", 0x00000002u, out _, sb, ref size) == 0)
                    return sb.ToString();
            }
            catch (Exception) { }
            return "";
        }

        private static string ReadDesktopName()
        {
            if (!PlatformCompat.IsWindows) return "Default";
            try
            {
                IntPtr hDesk = GetThreadDesktop(GetCurrentThreadId());
                byte[] buf = new byte[256];
                if (GetUserObjectInformation(hDesk, 2, buf, (uint)buf.Length, out uint need) && need >= 2)
                    return Encoding.Unicode.GetString(buf, 0, (int)(need - 2));
            }
            catch (Exception) { }
            return "";
        }

        private static string InspectAndOptionallyRestoreWindow(bool restore, string targetDesktopGuid = null, bool focus = false)
        {
            if (!PlatformCompat.IsWindows)
            {
                return "{\"ok\":true,\"platform\":\"" + Escape(Application.platform.ToString())
                    + "\",\"desktop\":\"Default\",\"visible\":true,\"iconic\":false,\"windowFound\":false"
                    + ",\"hwndDec\":0,\"virtualDesktopGuid\":\"\",\"virtualDesktopName\":\"\",\"onCurrentVirtualDesktop\":true,\"movedDesktop\":false"
                    + ",\"screenWidth\":" + Screen.width + ",\"screenHeight\":" + Screen.height + "}";
            }
            uint myPid = GetCurrentProcessId();
            IntPtr found = IntPtr.Zero;
            string foundClass = "", foundTitle = "";
            EnumWindows((h, l) =>
            {
                GetWindowThreadProcessId(h, out uint pid);
                if (pid != myPid) return true;
                var cls = new StringBuilder(128);
                GetClassName(h, cls, cls.Capacity);
                var title = new StringBuilder(256);
                GetWindowText(h, title, title.Capacity);
                string c = cls.ToString();
                if (c == "UnityWndClass" || found == IntPtr.Zero)
                {
                    found = h;
                    foundClass = c;
                    foundTitle = title.ToString();
                    if (c == "UnityWndClass") return false;
                }
                return true;
            }, IntPtr.Zero);

            bool movedDesktop = false;
            bool onCurrentVd = true;
            Guid vdGuid = Guid.Empty;
            string vdName = "";
            string vdError = "";
            if (found != IntPtr.Zero)
            {
                try
                {
                    var vdm = (IVirtualDesktopManager)new VirtualDesktopManagerCom();
                    if (!string.IsNullOrEmpty(targetDesktopGuid) && Guid.TryParse(targetDesktopGuid, out Guid wanted) && wanted != Guid.Empty)
                    {
                        vdm.GetWindowDesktopId(found, out Guid curBefore);
                        if (curBefore != wanted)
                        {
                            int hrMove = vdm.MoveWindowToDesktop(found, ref wanted);
                            if (hrMove == 0) movedDesktop = true;
                            else vdError = "MoveWindowToDesktop hr=0x" + hrMove.ToString("X8");
                        }
                    }
                    if (vdm.GetWindowDesktopId(found, out Guid curAfter) == 0)
                    {
                        vdGuid = curAfter;
                        vdName = ReadVirtualDesktopFriendlyName(curAfter);
                        RuntimePerf.VirtualDesktopGuid = curAfter.ToString();
                        RuntimePerf.VirtualDesktopName = vdName;
                    }
                    vdm.IsWindowOnCurrentVirtualDesktop(found, out onCurrentVd);
                }
                catch (Exception ex)
                {
                    vdError = ex.GetType().Name + ": " + ex.Message;
                }
            }

            int screenW = GetSystemMetrics(0);
            int screenH = GetSystemMetrics(1);
            if (restore && found != IntPtr.Zero)
            {
                // Use SW_SHOWNOACTIVATE (4) unless explicit focus=1 is requested so we never steal user's active virtual desktop!
                ShowWindow(found, focus ? 9 : 4);
                GetWindowRect(found, out WinRect r0);
                int w = Math.Max(640, r0.Right - r0.Left);
                int h = Math.Max(360, r0.Bottom - r0.Top);
                if (r0.Right <= 50 || r0.Bottom <= 50 || r0.Left >= screenW - 50 || r0.Top >= screenH - 50)
                {
                    int nx = Math.Max(0, (screenW - w) / 2);
                    int ny = Math.Max(0, (screenH - h) / 2);
                    uint flags = 0x0001u | 0x0004u | (focus ? 0x0040u : 0x0010u); // NOSIZE | NOZORDER | (SHOWWINDOW or NOACTIVATE)
                    SetWindowPos(found, IntPtr.Zero, nx, ny, 0, 0, flags);
                }
                if (focus && onCurrentVd) SetForegroundWindow(found);
            }

            bool vis = found != IntPtr.Zero && IsWindowVisible(found);
            bool iconic = found != IntPtr.Zero && IsIconic(found);
            WinRect r = new WinRect();
            if (found != IntPtr.Zero) GetWindowRect(found, out r);
            string desk = ReadDesktopName();
            return "{\"ok\":true"
                + ",\"pid\":" + myPid
                + ",\"hwnd\":\"0x" + found.ToInt64().ToString("X") + "\""
                + ",\"hwndDec\":" + found.ToInt64()
                + ",\"visible\":" + (vis ? "true" : "false")
                + ",\"iconic\":" + (iconic ? "true" : "false")
                + ",\"rect\":[" + r.Left + "," + r.Top + "," + r.Right + "," + r.Bottom + "]"
                + ",\"size\":[" + (r.Right - r.Left) + "," + (r.Bottom - r.Top) + "]"
                + ",\"primaryScreen\":[" + screenW + "," + screenH + "]"
                + ",\"class\":\"" + Escape(foundClass) + "\""
                + ",\"title\":\"" + Escape(foundTitle) + "\""
                + ",\"desktop\":\"" + Escape(desk) + "\""
                + ",\"virtualDesktopGuid\":\"" + Escape(vdGuid == Guid.Empty ? "" : vdGuid.ToString()) + "\""
                + ",\"virtualDesktopName\":\"" + Escape(vdName) + "\""
                + ",\"onCurrentVirtualDesktop\":" + (onCurrentVd ? "true" : "false")
                + ",\"movedDesktop\":" + (movedDesktop ? "true" : "false")
                + ",\"virtualDesktopError\":\"" + Escape(vdError) + "\""
                + "}";
        }
    }
}
