using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.Rendering;

namespace AIArena
{
    /// <summary>
    /// Simultaneous co-play engine for multi-AI and human+AI matches.
    /// Runs inside the game's native PLAY phase without hotseat rollback or
    /// native score suppression, optionally pausing briefly at run start while
    /// real LLMs plan in parallel.
    /// </summary>
    internal partial class Arena
    {
        public static bool SimultaneousMode;
        public static readonly HashSet<int> HumanPlayers = new HashSet<int>();
        public static bool HasHumanPlayer => HumanPlayers.Count > 0;
        public static bool IsHumanPlayer(int playerNumber) => HumanPlayers.Contains(playerNumber);

        public static int DesiredPlayerCount = 4;
        public static int DesiredWinScore = 40;
        public static bool SimNeedsPlan;
        public static bool SimWaitingForPlan;
        public static bool SimCountdownActive;
        public static bool SimRunning;
        public static string SimStatusJson = "{\"simultaneous\":false}";
        public static string LastSimRoundJson = "{\"ok\":true,\"round\":0,\"players\":[]}";

        private bool simSawRun;
        private bool simPlansReady;
        private bool simRoundFinalized;
        private int simRoundNumber;
        private int simFinishRank;
        private float simElapsed;
        private float simCountdownLeft;
        private float simWaitStartedAt;
        private string simBannerText = "";
        private GameControl simRulesAppliedForGc;
        private float nextHumanGuardAt;

        private readonly Dictionary<int, SimPlan> simPlans = new Dictionary<int, SimPlan>();
        private readonly Dictionary<int, SimTracker> simTrackers = new Dictionary<int, SimTracker>();

        private sealed class DeathShotRequest
        {
            public string dir;
            public string fullPath;
            public string fileName;
            public string jsonLine;
        }
        private readonly Queue<DeathShotRequest> deathShotQueue = new Queue<DeathShotRequest>();
        private bool deathShotPumping;
        private int lastDeathShotFrame = -1;
        private string cachedMatchLogDir;
        private float cachedMatchLogDirAt = -99f;

        private sealed class SimPlan
        {
            public int player;
            public string mode = "pilot"; // "pilot" | "hybrid" | "script"
            public string style = "normal";
            public InputStep[] steps = new InputStep[0];
            public Vector2[] waypoints = new Vector2[0];
            public RouteSegment[] segments = new RouteSegment[0];
        }

        private sealed class SimTracker
        {
            public int player;
            public bool isHuman;
            public bool done;
            public bool goal;
            public string result = "running";
            public string cause = "";
            public float time;
            public int rank;
            public Vector3 lastPos;
            public float nextSample;
            public int sampleCount;
            public readonly StringBuilder samples = new StringBuilder(512);

            // Script execution state
            public int stepIndex;
            public readonly HeldButtons held = new HeldButtons();
            public bool jumpHeld;
            public bool scriptFinished;
            public float scriptEndTime;

            // Real-time pilot
            public LiveBotPilot pilot;
            public Vector3 stuckAnchor;
            public bool hasStuckAnchor;
            public float stuckSeconds;

            // In-engine death screenshot state (Insurance A)
            public bool capturedAbyssShot;
            public float abyssShotTime = -99f;
            public bool capturedDeathShot;
            public string resolvedCause = "";
        }

        public static void ConfigureSession(string playMode, string humansCsv, int playerCount, int winScore, bool needsPlan)
        {
            SimultaneousMode = string.Equals(playMode, "simultaneous", StringComparison.OrdinalIgnoreCase);
            HumanPlayers.Clear();
            if (!string.IsNullOrEmpty(humansCsv))
            {
                foreach (string part in humansCsv.Split(','))
                {
                    if (int.TryParse(part.Trim(), out int p) && p >= 1 && p <= 4)
                        HumanPlayers.Add(p);
                }
            }
            DesiredPlayerCount = Mathf.Clamp(playerCount, 2, 4);
            DesiredWinScore = Mathf.Clamp(winScore, 1, 100);
            SimNeedsPlan = SimultaneousMode && needsPlan;
            Plugin.Log.LogInfo("[arena] session config: mode=" + (SimultaneousMode ? "simultaneous" : "turn_based")
                + " players=" + DesiredPlayerCount
                + " humans=" + (HumanPlayers.Count > 0 ? string.Join(",", HumanPlayers.OrderBy(x => x)) : "none")
                + " winScore=" + DesiredWinScore
                + " simNeedsPlan=" + SimNeedsPlan);
        }

        public string ConfigureSim(string json)
        {
            if (UiJson.Member(json, "needsPlan").Length > 0)
            {
                SimNeedsPlan = UiJson.Pick(json, "needsPlan") == "true";
            }
            if (UiJson.Member(json, "banner").Length > 0)
            {
                simBannerText = UiJson.Pick(json, "banner");
            }
            return "{\"ok\":true,\"needsPlan\":" + (SimNeedsPlan ? "true" : "false") + "}";
        }

        public string StartSimPlans(string json)
        {
            if (!SessionActive || !SimultaneousMode)
                return GameApi.Error("not in simultaneous mode");

            simPlans.Clear();
            var entries = UiJson.Array(UiJson.Member(json, "plans"));
            foreach (string raw in entries)
            {
                int player = ParseInt(UiJson.Pick(raw, "player"), 0);
                if (player < 1 || player > 4 || IsHumanPlayer(player)) continue;
                string mode = UiJson.Pick(raw, "mode");
                if (string.IsNullOrEmpty(mode)) mode = "pilot";
                string style = UiJson.Pick(raw, "style");
                if (string.IsNullOrEmpty(style)) style = "normal";

                InputStep[] steps = ParseStepArray(UiJson.Member(raw, "steps"));
                Vector2[] waypoints = ParseWaypoints(UiJson.Member(raw, "waypoints"));
                RouteSegment[] segments = ParseSegments(UiJson.Member(raw, "segments"));
                simPlans[player] = new SimPlan
                {
                    player = player,
                    mode = mode.ToLowerInvariant(),
                    style = style.ToLowerInvariant(),
                    steps = steps,
                    waypoints = waypoints,
                    segments = segments
                };
            }

            float countdown = ParseFloat(UiJson.Pick(json, "countdown"), HasHumanPlayer ? 1.0f : 0f);
            simPlansReady = true;

            if (simSawRun)
            {
                BindSimPilots();
                if (SimWaitingForPlan)
                {
                    if (countdown > 0.05f && HasHumanPlayer)
                    {
                        SimCountdownActive = true;
                        simCountdownLeft = Mathf.Clamp(countdown, 0.2f, 3.0f);
                        simBannerText = "AI 就绪，准备起跑！";
                    }
                    else
                    {
                        ReleaseSimStart();
                    }
                }
            }

            Plugin.Log.LogInfo("[arena] sim plans accepted: count=" + simPlans.Count + " countdown=" + countdown.ToString("F1", CultureInfo.InvariantCulture));
            return "{\"ok\":true,\"plans\":" + simPlans.Count + ",\"waiting\":" + (SimWaitingForPlan ? "true" : "false") + "}";
        }

        private void ResetSimultaneousState()
        {
            simSawRun = false;
            simPlansReady = false;
            simRoundFinalized = false;
            simRoundNumber = 0;
            simRulesAppliedForGc = null;
            SimWaitingForPlan = false;
            SimCountdownActive = false;
            SimRunning = false;
            simElapsed = 0f;
            simCountdownLeft = 0f;
            simBannerText = "";
            cachedMatchLogDir = null;
            cachedMatchLogDirAt = -99f;
            simPlans.Clear();
            simTrackers.Clear();
            WriteSimStatus();
        }

        private void WatchSimultaneousPhase()
        {
            if (IsBooting) return;
            GameControl gc = GameApi.CurrentGame();
            if (gc != null && gc != simRulesAppliedForGc &&
                (gc.Phase == GameControl.GamePhase.PLACE || gc.Phase == GameControl.GamePhase.START || gc.Phase == GameControl.GamePhase.PLAY))
            {
                simRulesAppliedForGc = gc;
                ApplySimultaneousGameSettings();
                EnsureHumanControllersBound("level_start");
            }
            if (HasHumanPlayer && gc != null && Time.unscaledTime >= nextHumanGuardAt)
            {
                nextHumanGuardAt = Time.unscaledTime + 0.25f;
                // Keep human keyboard/mouse receivers attached across PLACE <-> PLAY cursor/character spawns
                if (gc.Phase == GameControl.GamePhase.PLACE || gc.Phase == GameControl.GamePhase.PLAY)
                    EnsureHumanControllersBound("phase_guard");
            }
            if (gc == null || gc.Phase != GameControl.GamePhase.PLAY)
            {
                if (simSawRun)
                {
                    FinalizeSimRound(gc);
                    ReleaseAllSimInputs();
                    simSawRun = false;
                    simPlansReady = false;
                    simRoundFinalized = false;
                    SimWaitingForPlan = false;
                    SimCountdownActive = false;
                    SimRunning = false;
                    simBannerText = "";
                    frozen = false;
                    Time.timeScale = 1f;
                }
                WriteSimStatus();
                return;
            }

            VersusControl vc = gc as VersusControl;
            bool started = vc != null && vc.runTimer != null && ReadRunStarted(vc);
            if (!started)
            {
                WriteSimStatus();
                return;
            }

            if (!simSawRun)
            {
                simSawRun = true;
                simRoundFinalized = false;
                simRoundNumber++;
                simFinishRank = 0;
                simElapsed = 0f;
                CaptureSpawns(gc);
                InitSimTrackers(gc);

                if (SimNeedsPlan && !simPlansReady)
                {
                    SimWaitingForPlan = true;
                    SimCountdownActive = false;
                    SimRunning = false;
                    frozen = true;
                    simWaitStartedAt = Time.unscaledTime;
                    simBannerText = "AI 选手正在规划本轮路线…";
                    Time.timeScale = 0f;
                    PauseClock(vc, true);
                    Plugin.Log.LogInfo("[arena] sim round " + simRoundNumber + ": paused for AI route planning");
                }
                else
                {
                    BindSimPilots();
                    ReleaseSimStart();
                    Plugin.Log.LogInfo("[arena] sim round " + simRoundNumber + ": started immediately");
                }
                WriteSimStatus();
                return;
            }

            if (SimWaitingForPlan)
            {
                Time.timeScale = 0f;
                PauseClock(vc, true);
                if (SimCountdownActive)
                {
                    simCountdownLeft -= Time.unscaledDeltaTime;
                    if (simCountdownLeft <= 0f)
                    {
                        ReleaseSimStart();
                    }
                }
                WriteSimStatus();
                return;
            }

            // TickSimultaneousRun now executes in Arena.FixedUpdate() at locked 60Hz (Time.fixedDeltaTime)
            // alongside Character.FixedUpdate -> fullUpdate so background FPS drops never cause slow-mo or stale inputs!
            WriteSimStatus();
        }

        private void ReleaseSimStart()
        {
            VersusControl vc = GameApi.CurrentGame() as VersusControl;
            SimWaitingForPlan = false;
            SimCountdownActive = false;
            SimRunning = true;
            frozen = false;
            simBannerText = "";
            Time.timeScale = 1f;
            PauseClock(vc, false);
        }

        private void InitSimTrackers(GameControl gc)
        {
            cachedMatchLogDir = null;
            cachedMatchLogDirAt = -99f;
            simTrackers.Clear();
            foreach (GamePlayer gp in GameApi.GetPlayers(gc))
            {
                if (gp == null) continue;
                int p = gp.networkNumber;
                Vector3 pos = gp.CharacterInstance != null ? gp.CharacterInstance.transform.position : Vector3.zero;
                var tr = new SimTracker
                {
                    player = p,
                    isHuman = IsHumanPlayer(p),
                    lastPos = pos,
                    stuckAnchor = pos,
                    hasStuckAnchor = true
                };
                tr.samples.Append('[');
                simTrackers[p] = tr;
            }
        }

        private void BindSimPilots()
        {
            foreach (var kv in simTrackers)
            {
                int p = kv.Key;
                SimTracker tr = kv.Value;
                if (tr.isHuman) continue;
                if (!simPlans.TryGetValue(p, out SimPlan plan))
                {
                    string autoStyle = p % 3 == 0 ? "aggressive" : (p % 3 == 2 ? "careful" : "normal");
                    plan = new SimPlan { player = p, mode = "pilot", style = autoStyle };
                    simPlans[p] = plan;
                }
                tr.stepIndex = 0;
                tr.jumpHeld = false;
                tr.scriptFinished = plan.steps == null || plan.steps.Length == 0;
                tr.scriptEndTime = (plan.steps != null && plan.steps.Length > 0) ? plan.steps[plan.steps.Length - 1].t : 0f;
                tr.pilot = new LiveBotPilot(p, plan.style, plan.waypoints, simRoundNumber, plan.segments);
            }
        }

        private void TickSimultaneousRun(GameControl gc, float dt)
        {
            if (dt <= 0f) return;
            simElapsed += dt;

            Vector3 goalPos = new Vector3(20f, 0f, 0f);
            if (GameApi.TryGoal(gc, out Vector3 foundGoal)) goalPos = foundGoal;
            float killY = gc.LevelLayout != null ? gc.LevelLayout.MinimumCharacterPosition : float.NegativeInfinity;

            // Check whether all human players have finished so stuck bots don't stall the round.
            bool allHumansDone = true;
            foreach (var kv in simTrackers)
            {
                if (!kv.Value.isHuman) continue;
                GamePlayer hgp = GameApi.FindPlayer(kv.Key);
                Character hch = hgp != null ? hgp.CharacterInstance : null;
                if (hch != null && !hch.Success && !hch.Dead && !hch.LocallyDead)
                {
                    allHumansDone = false;
                    break;
                }
            }

            var ci = CultureInfo.InvariantCulture;
            bool allDone = simTrackers.Count > 0;

            foreach (var kv in simTrackers)
            {
                int p = kv.Key;
                SimTracker tr = kv.Value;
                GamePlayer gp = GameApi.FindPlayer(p);
                Character ch = gp != null ? gp.CharacterInstance : null;
                if (ch == null)
                {
                    if (!tr.done)
                    {
                        tr.done = true;
                        tr.result = "dead";
                        tr.cause = "missing";
                        tr.time = simElapsed;
                    }
                    continue;
                }

                Vector3 pos = ch.transform.position;
                Vector2 curVel = Velocity(ch);
                tr.lastPos = pos;

                if (!tr.done && simElapsed >= tr.nextSample && tr.sampleCount < 120)
                {
                    if (tr.sampleCount > 0) tr.samples.Append(',');
                    tr.samples.Append('[').Append(simElapsed.ToString("F2", ci))
                        .Append(',').Append(pos.x.ToString("F2", ci))
                        .Append(',').Append(pos.y.ToString("F2", ci))
                        .Append(',').Append(curVel.x.ToString("F2", ci))
                        .Append(',').Append(curVel.y.ToString("F2", ci)).Append(']');
                    tr.sampleCount++;
                    tr.nextSample += 0.15f;
                }

                if (tr.done) continue;

                // Insurance A (Abyss pre-death capture): first frame dropping below platform rim while still inside camera view
                if (!ch.Success && !ch.Dead && !ch.LocallyDead && !ch.Dying && !tr.capturedAbyssShot
                    && pos.y < -12.6f && curVel.y < -3.0f)
                {
                    tr.capturedAbyssShot = true;
                    tr.abyssShotTime = simElapsed;
                    QueueDeathShot(tr, pos, curVel, "abyss_pre", "abyss");
                }

                // Insurance A (Lethal hit first-frame capture): captures exact frame of trap impact (ch.Dying) before corpse vanishes
                if (!ch.Success && !tr.capturedDeathShot && (ch.Dying || ch.LocallyDead || ch.Dead || pos.y < killY))
                {
                    string rawCause = !string.IsNullOrEmpty(ch.LastDeath) ? ch.LastDeath : (pos.y < killY ? "Falling" : "hit");
                    string exactCause = ResolveExactDeathCause(rawCause, pos);
                    if (!string.IsNullOrEmpty(exactCause)) tr.resolvedCause = exactCause;
                    bool duplicateAbyssFall = tr.capturedAbyssShot && (simElapsed - tr.abyssShotTime) <= 2.0f
                        && (string.Equals(exactCause, "Falling", StringComparison.OrdinalIgnoreCase) || pos.y < killY);
                    tr.capturedDeathShot = true;
                    if (!duplicateAbyssFall)
                    {
                        QueueDeathShot(tr, pos, curVel, "lethal", exactCause);
                    }
                }

                if (ch.Success)
                {
                    tr.done = true;
                    tr.goal = true;
                    tr.result = "goal";
                    tr.cause = "goal";
                    tr.time = simElapsed;
                    tr.rank = ++simFinishRank;
                    if (!tr.isHuman) ReleaseSimPlayer(tr, ch);
                    Plugin.Log.LogInfo("[arena] sim p" + p + " GOAL rank=" + tr.rank + " t=" + simElapsed.ToString("F2", ci));
                    continue;
                }

                if (ch.Dead || ch.LocallyDead || pos.y < killY)
                {
                    tr.done = true;
                    tr.goal = false;
                    tr.result = "dead";
                    string baseCause = string.IsNullOrEmpty(ch.LastDeath) ? "Falling" : ch.LastDeath;
                    tr.cause = !string.IsNullOrEmpty(tr.resolvedCause)
                        && (string.Equals(baseCause, "Trap", StringComparison.OrdinalIgnoreCase) || string.Equals(baseCause, "hit", StringComparison.OrdinalIgnoreCase))
                        ? tr.resolvedCause
                        : ResolveExactDeathCause(baseCause, pos);
                    tr.time = simElapsed;
                    AppendDeathEventLine(tr, pos, curVel, "death_final", tr.cause, "");
                    if (!tr.isHuman) ReleaseSimPlayer(tr, ch);
                    Plugin.Log.LogInfo("[arena] sim p" + p + " DEAD cause=" + tr.cause + " t=" + simElapsed.ToString("F2", ci));
                    continue;
                }

                allDone = false;

                if (!tr.isHuman)
                {
                    if ((pos - tr.stuckAnchor).sqrMagnitude > 0.25f)
                    {
                        tr.stuckAnchor = pos;
                        tr.stuckSeconds = 0f;
                    }
                    else if (tr.pilot == null || !tr.pilot.IsIntentionallyWaiting)
                    {
                        tr.stuckSeconds += dt;
                    }

                    TickSimAgent(tr, ch, goalPos, simElapsed, dt);

                    // Prevent an eternally stuck AI from holding up the round once all humans are done.
                    if (allHumansDone && (tr.stuckSeconds > 6.5f || simElapsed > 38f))
                    {
                        if (!tr.capturedDeathShot)
                        {
                            tr.capturedDeathShot = true;
                            QueueDeathShot(tr, pos, curVel, "stuck_pre", "not_moving");
                        }
                        ReleaseSimPlayer(tr, ch);
                        try { ch.KillCharacter("Stuck", false, 0, true); }
                        catch (Exception) { GameApi.SendInput(p, "suicide", true); }
                        tr.done = true;
                        tr.goal = false;
                        tr.result = "dead";
                        tr.cause = "not moving";
                        tr.time = simElapsed;
                        AppendDeathEventLine(tr, pos, curVel, "death_final", tr.cause, "");
                        Plugin.Log.LogInfo("[arena] sim p" + p + " force-ended (stuck)");
                    }
                }
            }

            if (allDone && !simRoundFinalized)
            {
                FinalizeSimRound(gc);
            }
        }

        private void TickSimAgent(SimTracker tr, Character ch, Vector3 goalPos, float t, float dt)
        {
            if (!simPlans.TryGetValue(tr.player, out SimPlan plan))
            {
                if (tr.pilot == null) tr.pilot = new LiveBotPilot(tr.player, "normal", null, simRoundNumber);
                tr.pilot.Tick(ch, goalPos, dt);
                return;
            }

            bool hasSteps = plan.steps != null && plan.steps.Length > 0;
            bool useSteps = hasSteps && (plan.mode == "script" || (plan.mode == "hybrid" && !tr.scriptFinished));

            if (useSteps)
            {
                while (tr.stepIndex + 1 < plan.steps.Length && plan.steps[tr.stepIndex + 1].t <= t)
                    tr.stepIndex++;
                InputStep now = plan.steps[Mathf.Clamp(tr.stepIndex, 0, plan.steps.Length - 1)];
                ApplyStep(tr.held, now);
                ApplyHeld(ch, tr.player, tr.held, ref tr.jumpHeld);

                if (plan.mode == "hybrid" && (t > tr.scriptEndTime + 0.35f || tr.stuckSeconds > 1.2f))
                {
                    tr.scriptFinished = true;
                    ReleaseInput(ch, tr.player);
                    tr.jumpHeld = false;
                }
                return;
            }

            if (plan.mode == "script")
            {
                ReleaseInput(ch, tr.player);
                return;
            }

            if (tr.pilot == null) tr.pilot = new LiveBotPilot(tr.player, plan.style, plan.waypoints, simRoundNumber, plan.segments);
            tr.pilot.Tick(ch, goalPos, dt);
        }

        private static void ReleaseSimPlayer(SimTracker tr, Character ch)
        {
            if (tr.pilot != null) tr.pilot.Release(ch);
            ReleaseInput(ch, tr.player);
        }

        /// <summary>
        /// Disambiguates generic UCH kill causes ("Trap", "hit") at the exact death impact position by inspecting
        /// nearby lethal Placeables (including Lighter 4.5u flame cones) so forensics never mis-attributes a
        /// Flamethrower kill to a distant "Trap Door" via substring match.
        /// </summary>
        private static string ResolveExactDeathCause(string rawCause, Vector3 impactPos)
        {
            if (!string.IsNullOrEmpty(rawCause)
                && !string.Equals(rawCause, "Trap", StringComparison.OrdinalIgnoreCase)
                && !string.Equals(rawCause, "hit", StringComparison.OrdinalIgnoreCase))
            {
                return rawCause;
            }
            try
            {
                Collider2D[] hits = Physics2D.OverlapCircleAll((Vector2)impactPos, 5.2f);
                string bestName = null;
                float bestDist = float.PositiveInfinity;
                for (int i = 0; i < hits.Length; i++)
                {
                    Collider2D c = hits[i];
                    if (c == null) continue;
                    if (c.GetComponentInParent<Character>() != null) continue;
                    Lighter lt = c.GetComponentInParent<Lighter>();
                    if (lt != null && PieceGeometry.TryLighterFlameBounds(lt, out Bounds flb))
                    {
                        if (impactPos.x >= flb.min.x - 0.5f && impactPos.x <= flb.max.x + 0.5f
                            && impactPos.y >= flb.min.y - 0.5f && impactPos.y <= flb.max.y + 0.5f)
                        {
                            string ln = !string.IsNullOrEmpty(lt.Name) ? lt.Name : "Flamethrower";
                            return ln;
                        }
                    }
                    Placeable pl = c.GetComponentInParent<Placeable>();
                    if (pl == null || pl.Category != Placeable.PieceCategory.TRAP) continue;
                    string pname = !string.IsNullOrEmpty(pl.Name) ? pl.Name : (pl.UsefulName ?? "");
                    if (string.IsNullOrEmpty(pname)) continue;
                    if (pname.IndexOf("trap door", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                    float d = Vector2.Distance((Vector2)impactPos, (Vector2)c.bounds.center);
                    if (d < bestDist)
                    {
                        bestDist = d;
                        bestName = pname;
                    }
                }
                if (!string.IsNullOrEmpty(bestName) && bestDist <= 4.8f) return bestName;
            }
            catch (Exception) { }
            return string.IsNullOrEmpty(rawCause) ? "Trap" : rawCause;
        }

        private string ResolveDeathShotDirectory()
        {
            string activeRec = NativeRecording.ActiveDirectory;
            if (!string.IsNullOrEmpty(activeRec) && Directory.Exists(activeRec))
            {
                cachedMatchLogDir = activeRec;
                cachedMatchLogDirAt = Time.unscaledTime;
                return activeRec;
            }
            if (!string.IsNullOrEmpty(cachedMatchLogDir) && Directory.Exists(cachedMatchLogDir) && Time.unscaledTime - cachedMatchLogDirAt < 10f)
                return cachedMatchLogDir;
            try
            {
                string logsRoot = Path.GetFullPath(Path.Combine(Application.dataPath, "..", "logs"));
                if (Directory.Exists(logsRoot))
                {
                    string newest = null;
                    string newestName = "";
                    foreach (string d in Directory.GetDirectories(logsRoot, "match_*"))
                    {
                        string name = Path.GetFileName(d) ?? "";
                        if (string.CompareOrdinal(name, newestName) > 0)
                        {
                            newestName = name;
                            newest = d;
                        }
                    }
                    if (!string.IsNullOrEmpty(newest))
                    {
                        cachedMatchLogDir = newest;
                        cachedMatchLogDirAt = Time.unscaledTime;
                        return newest;
                    }
                }
                string fallback = Path.Combine(logsRoot, "death_shots");
                Directory.CreateDirectory(fallback);
                cachedMatchLogDir = fallback;
                cachedMatchLogDirAt = Time.unscaledTime;
                return fallback;
            }
            catch (Exception)
            {
                return null;
            }
        }

        private static string SanitizeShotTag(string raw)
        {
            if (string.IsNullOrEmpty(raw)) return "unknown";
            var sb = new StringBuilder(raw.Length);
            foreach (char c in raw)
            {
                if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_')
                    sb.Append(c);
                else if (c == ' ')
                    sb.Append('_');
                if (sb.Length >= 24) break;
            }
            return sb.Length > 0 ? sb.ToString() : "unknown";
        }

        private string BuildDeathEventJson(SimTracker tr, Vector3 pos, Vector2 vel, string kind, string trigger, string reason, string fileName)
        {
            var ci = CultureInfo.InvariantCulture;
            double utcEpoch = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
            var sb = new StringBuilder(320);
            sb.Append("{\"event\":\"").Append(Esc(kind)).Append("\"");
            sb.Append(",\"round\":").Append(simRoundNumber);
            sb.Append(",\"player\":").Append(tr.player);
            sb.Append(",\"trigger\":\"").Append(Esc(trigger)).Append("\"");
            sb.Append(",\"reason\":\"").Append(Esc(reason)).Append("\"");
            sb.Append(",\"t\":").Append(simElapsed.ToString("F3", ci));
            sb.Append(",\"utcEpoch\":").Append(utcEpoch.ToString("F3", ci));
            sb.Append(",\"pos\":[").Append(pos.x.ToString("F2", ci)).Append(',').Append(pos.y.ToString("F2", ci)).Append(']');
            sb.Append(",\"vel\":[").Append(vel.x.ToString("F2", ci)).Append(',').Append(vel.y.ToString("F2", ci)).Append(']');
            sb.Append(",\"file\":\"").Append(Esc(fileName)).Append("\"");
            sb.Append(",\"segmentStats\":").Append(tr.pilot != null ? tr.pilot.SegmentStatsJson() : "{\"enabled\":false}");
            sb.Append('}');
            return sb.ToString();
        }

        private void AppendDeathEventLine(SimTracker tr, Vector3 pos, Vector2 vel, string trigger, string reason, string fileName)
        {
            string dir = ResolveDeathShotDirectory();
            if (string.IsNullOrEmpty(dir)) return;
            try
            {
                string line = BuildDeathEventJson(tr, pos, vel, "death_final", trigger, reason, fileName);
                File.AppendAllText(Path.Combine(dir, "death_events.jsonl"), line + "\n", Encoding.UTF8);
            }
            catch (Exception) { }
        }

        private void QueueDeathShot(SimTracker tr, Vector3 pos, Vector2 vel, string trigger, string rawReason)
        {
            string dir = ResolveDeathShotDirectory();
            if (string.IsNullOrEmpty(dir)) return;
            var ci = CultureInfo.InvariantCulture;
            string tag = SanitizeShotTag(rawReason);
            string fileName = "death_R" + simRoundNumber.ToString("D2", ci)
                + "_P" + tr.player.ToString(ci)
                + "_" + tag
                + "_t" + simElapsed.ToString("F2", ci) + ".png";
            string fullPath = Path.Combine(dir, fileName);
            string jsonLine = BuildDeathEventJson(tr, pos, vel, "shot", trigger, rawReason, fileName);
            // Zero-stall path A: reuse NativeRecording's active AsyncGPUReadback pipeline (0.0ms main-thread overhead!)
            if (NativeRecording.RequestDeathShot(fullPath, dir, fileName, jsonLine))
            {
                return;
            }
            // Zero-stall path B (when NativeRecording is off): AsyncGPUReadback into RenderTexture + ThreadPool PNG encode
            var req = new DeathShotRequest
            {
                dir = dir,
                fullPath = fullPath,
                fileName = fileName,
                jsonLine = jsonLine
            };
            deathShotQueue.Enqueue(req);
            if (!deathShotPumping)
            {
                deathShotPumping = true;
                StartCoroutine(PumpDeathShotQueue());
            }
        }

        private IEnumerator PumpDeathShotQueue()
        {
            var eof = new WaitForEndOfFrame();
            while (deathShotQueue.Count > 0)
            {
                yield return eof;
                if (deathShotQueue.Count == 0) break;
                DeathShotRequest next = deathShotQueue.Dequeue();
                CaptureDeathShotAsync(next);
                lastDeathShotFrame = Time.frameCount;
                yield return null;
            }
            deathShotPumping = false;
        }

        private static void CaptureDeathShotAsync(DeathShotRequest req)
        {
            try
            {
                if (!SystemInfo.supportsAsyncGPUReadback || Screen.width <= 0 || Screen.height <= 0)
                {
                    File.AppendAllText(Path.Combine(req.dir, "death_events.jsonl"), req.jsonLine + "\n", Encoding.UTF8);
                    return;
                }
                int w = Mathf.Min(Screen.width, 1920);
                int h = Mathf.RoundToInt(w * (Screen.height / (float)Screen.width));
                if (h > 1080) { h = 1080; w = Mathf.RoundToInt(h * (Screen.width / (float)Screen.height)); }
                w = Mathf.Max(2, w & ~1);
                h = Mathf.Max(2, h & ~1);
                RenderTexture raw = RenderTexture.GetTemporary(Screen.width, Screen.height, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
                RenderTexture scaled = RenderTexture.GetTemporary(w, h, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
                ScreenCapture.CaptureScreenshotIntoRenderTexture(raw);
                RenderTexture old = RenderTexture.active;
                RenderTexture.active = scaled;
                GL.PushMatrix();
                GL.LoadPixelMatrix(0, w, h, 0);
                Graphics.DrawTexture(new Rect(0, 0, w, h), raw);
                GL.PopMatrix();
                RenderTexture.active = old;
                RenderTexture.ReleaseTemporary(raw);
                AsyncGPUReadback.Request(scaled, 0, TextureFormat.RGBA32, r =>
                {
                    RenderTexture.ReleaseTemporary(scaled);
                    if (r.hasError)
                    {
                        Plugin.Log.LogWarning("[arena] death shot async readback error: " + req.fileName);
                        return;
                    }
                    byte[] rgba = r.GetData<byte>().ToArray();
                    ThreadPool.QueueUserWorkItem(_ =>
                    {
                        try
                        {
                            PngWriter.SaveRgbaPng(req.fullPath, rgba, w, h, flipY: false);
                            File.AppendAllText(Path.Combine(req.dir, "death_events.jsonl"), req.jsonLine + "\n", Encoding.UTF8);
                            Plugin.Log.LogInfo("[arena] death shot captured (async-rt): " + req.fileName);
                        }
                        catch (Exception ex)
                        {
                            Plugin.Log.LogWarning("[arena] death shot async-rt write failed (" + req.fileName + "): " + ex.Message);
                        }
                    });
                });
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[arena] death shot async failed (" + req.fileName + "): " + ex.Message);
            }
        }

        private void ReleaseAllSimInputs()
        {
            foreach (var kv in simTrackers)
            {
                if (kv.Value.isHuman) continue;
                GamePlayer gp = GameApi.FindPlayer(kv.Key);
                Character ch = gp != null ? gp.CharacterInstance : null;
                if (ch != null) ReleaseSimPlayer(kv.Value, ch);
            }
        }

        private void FinalizeSimRound(GameControl gc)
        {
            if (simRoundFinalized) return;
            simRoundFinalized = true;

            var ci = CultureInfo.InvariantCulture;
            var sb = new StringBuilder(1024);
            sb.Append("{\"ok\":true,\"round\":").Append(simRoundNumber).Append(",\"players\":[");
            bool first = true;
            bool anyGoal = false;
            foreach (var tr in simTrackers.Values.OrderBy(x => x.player))
            {
                if (!tr.done)
                {
                    GamePlayer gp = GameApi.FindPlayer(tr.player);
                    Character ch = gp != null ? gp.CharacterInstance : null;
                    if (ch != null && ch.Success)
                    {
                        tr.goal = true;
                        tr.result = "goal";
                        tr.cause = "goal";
                        tr.time = simElapsed;
                        if (tr.rank == 0) tr.rank = ++simFinishRank;
                    }
                    else
                    {
                        tr.goal = false;
                        tr.result = "dead";
                        tr.cause = ch != null && !string.IsNullOrEmpty(ch.LastDeath) ? ch.LastDeath : "timeout";
                        tr.time = simElapsed;
                    }
                    tr.done = true;
                }
                if (tr.goal) anyGoal = true;
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"player\":").Append(tr.player);
                sb.Append(",\"human\":").Append(tr.isHuman ? "true" : "false");
                sb.Append(",\"goal\":").Append(tr.goal ? "true" : "false");
                sb.Append(",\"rank\":").Append(tr.rank);
                sb.Append(",\"result\":\"").Append(Esc(tr.result)).Append("\"");
                sb.Append(",\"cause\":\"").Append(Esc(tr.cause)).Append("\"");
                sb.Append(",\"time\":").Append(tr.time.ToString("F2", ci));
                sb.Append(",\"end\":[").Append(tr.lastPos.x.ToString("F2", ci)).Append(',').Append(tr.lastPos.y.ToString("F2", ci)).Append(']');
                sb.Append(",\"segmentStats\":").Append(tr.pilot != null ? tr.pilot.SegmentStatsJson() : "{\"enabled\":false,\"total\":0,\"reached\":0,\"completed\":false,\"fallbackTriggered\":false,\"fallbackReason\":\"\",\"resyncs\":0,\"lastOp\":\"\"}");
                sb.Append(",\"samples\":").Append(tr.samples).Append("]}");
            }
            sb.Append("]}");
            LastSimRoundJson = sb.ToString();
            lastRoundJson = LastSimRoundJson;
            CompletedRounds++;
            NoGoalStreak = anyGoal ? 0 : NoGoalStreak + 1;
            Plugin.Log.LogInfo("[arena] sim round " + simRoundNumber + " finalized: goals=" + anyGoal + " noGoalStreak=" + NoGoalStreak);
        }

        private void WriteSimStatus()
        {
            var ci = CultureInfo.InvariantCulture;
            GameControl gc = GameApi.CurrentGame();
            var sb = new StringBuilder(512);
            sb.Append("{\"ok\":true,\"simultaneous\":").Append(SimultaneousMode ? "true" : "false");
            sb.Append(",\"phase\":\"").Append(gc != null ? gc.Phase.ToString() : "NONE").Append("\"");
            sb.Append(",\"round\":").Append(simRoundNumber);
            sb.Append(",\"waitingForPlan\":").Append(SimWaitingForPlan ? "true" : "false");
            sb.Append(",\"countdown\":").Append(SimCountdownActive ? simCountdownLeft.ToString("F2", ci) : "0");
            sb.Append(",\"running\":").Append(SimRunning ? "true" : "false");
            sb.Append(",\"finished\":").Append(simRoundFinalized ? "true" : "false");
            sb.Append(",\"elapsed\":").Append(simElapsed.ToString("F2", ci));
            sb.Append(",\"humans\":[");
            bool hf = true;
            foreach (int h in HumanPlayers.OrderBy(x => x))
            {
                if (!hf) sb.Append(',');
                hf = false;
                sb.Append(h);
            }
            sb.Append("],\"spawns\":[");
            bool sf = true;
            foreach (var kv in spawns.OrderBy(x => x.Key))
            {
                if (!sf) sb.Append(',');
                sf = false;
                sb.Append("{\"player\":").Append(kv.Key)
                    .Append(",\"x\":").Append(kv.Value.x.ToString("F2", ci))
                    .Append(",\"y\":").Append(kv.Value.y.ToString("F2", ci)).Append('}');
            }
            sb.Append("],\"players\":[");
            bool pf = true;
            foreach (var tr in simTrackers.Values.OrderBy(x => x.player))
            {
                if (!pf) sb.Append(',');
                pf = false;
                sb.Append("{\"player\":").Append(tr.player)
                    .Append(",\"human\":").Append(tr.isHuman ? "true" : "false")
                    .Append(",\"done\":").Append(tr.done ? "true" : "false")
                    .Append(",\"goal\":").Append(tr.goal ? "true" : "false")
                    .Append(",\"rank\":").Append(tr.rank)
                    .Append(",\"result\":\"").Append(Esc(tr.result)).Append("\"")
                    .Append(",\"cause\":\"").Append(Esc(tr.cause)).Append("\"")
                    .Append(",\"time\":").Append(tr.time.ToString("F2", ci))
                    .Append(",\"pos\":[").Append(tr.lastPos.x.ToString("F2", ci)).Append(',').Append(tr.lastPos.y.ToString("F2", ci)).Append("]}");
            }
            sb.Append("]}");
            SimStatusJson = sb.ToString();
        }

        private void OnGUI()
        {
            if (!SessionActive || !SimultaneousMode || HudPanel.Open) return;
            if (!SimWaitingForPlan && !SimCountdownActive) return;
            string text;
            if (SimCountdownActive)
            {
                text = "AI 规划完成，准备起跑！ " + Mathf.CeilToInt(Mathf.Max(0.1f, simCountdownLeft));
            }
            else
            {
                string rawBanner = string.IsNullOrEmpty(simBannerText) ? "AI 选手正在规划本轮路线" : simBannerText.TrimEnd('…', '.');
                int waitSec = Mathf.Max(0, Mathf.FloorToInt(Time.unscaledTime - simWaitStartedAt));
                int dotPhase = ((int)(Time.unscaledTime * 2.5f)) % 3 + 1;
                string animDots = dotPhase == 1 ? " ·" : (dotPhase == 2 ? " ··" : " ···");
                text = rawBanner + animDots + " (" + waitSec + "s)";
            }

            var boxStyle = new GUIStyle(GUI.skin.box)
            {
                fontSize = 24,
                fontStyle = FontStyle.Bold,
                alignment = TextAnchor.MiddleCenter
            };
            boxStyle.normal.textColor = new Color(1f, 0.94f, 0.72f);
            float w = Mathf.Min(640f, Screen.width - 80f);
            float h = 58f;
            Rect rect = new Rect((Screen.width - w) * 0.5f, 84f, w, h);
            Color prev = GUI.color;
            GUI.color = new Color(0.08f, 0.11f, 0.16f, 0.88f);
            GUI.Box(rect, "", boxStyle);
            GUI.color = Color.white;
            GUI.Label(rect, text, boxStyle);
            GUI.color = prev;
        }

        private static InputStep[] ParseStepArray(string arrayJson)
        {
            var items = UiJson.Array(arrayJson);
            if (items.Count == 0) return new InputStep[0];
            var list = new List<InputStep>(items.Count);
            foreach (string obj in items)
            {
                list.Add(new InputStep
                {
                    t = ParseFloat(UiJson.Pick(obj, "t"), 0f),
                    left = ParseInt(UiJson.Pick(obj, "left"), 0),
                    right = ParseInt(UiJson.Pick(obj, "right"), 0),
                    up = ParseInt(UiJson.Pick(obj, "up"), 0),
                    down = ParseInt(UiJson.Pick(obj, "down"), 0),
                    jump = ParseInt(UiJson.Pick(obj, "jump"), 0),
                    sprint = ParseInt(UiJson.Pick(obj, "sprint"), 0),
                    mask = KeyMask(obj)
                });
            }
            list.Sort((a, b) => a.t.CompareTo(b.t));
            return list.ToArray();
        }

        private static Vector2[] ParseWaypoints(string arrayJson)
        {
            var items = UiJson.Array(arrayJson);
            if (items.Count == 0) return new Vector2[0];
            var list = new List<Vector2>(items.Count);
            foreach (string pair in items)
            {
                var coords = UiJson.Array(pair);
                if (coords.Count >= 2 &&
                    float.TryParse(UiJson.Decode(coords[0]), NumberStyles.Float, CultureInfo.InvariantCulture, out float x) &&
                    float.TryParse(UiJson.Decode(coords[1]), NumberStyles.Float, CultureInfo.InvariantCulture, out float y))
                {
                    list.Add(new Vector2(x, y));
                }
            }
            return list.ToArray();
        }

        private static float HoldSecFromApexDy(float apexDy)
        {
            if (apexDy <= 1.20f) return 0.06f;
            if (apexDy <= 2.15f) return Mathf.Lerp(0.06f, 0.10f, (apexDy - 1.20f) / 0.95f);
            if (apexDy <= 3.55f) return Mathf.Lerp(0.10f, 0.22f, (apexDy - 2.15f) / 1.40f);
            if (apexDy <= 5.10f) return Mathf.Lerp(0.22f, 0.42f, (apexDy - 3.55f) / 1.55f);
            return 0.44f;
        }

        private static RouteSegment[] ParseSegments(string arrayJson)
        {
            var items = UiJson.Array(arrayJson);
            if (items.Count == 0) return new RouteSegment[0];
            var list = new List<RouteSegment>(Math.Min(items.Count, 16));
            foreach (string obj in items)
            {
                if (list.Count >= 16) break;
                string op = (UiJson.Pick(obj, "op") ?? "").Trim().ToLowerInvariant();
                if (string.IsNullOrEmpty(op))
                    op = (UiJson.Pick(obj, "action") ?? "").Trim().ToLowerInvariant();
                if (op != "run_to" && op != "jump_at" && op != "wall_jump" && op != "wait_safe" && op != "crouch") continue;
                var seg = new RouteSegment { op = op };
                string xAlias = UiJson.Pick(obj, "x");
                string tx = UiJson.Pick(obj, "targetX");
                if (string.IsNullOrEmpty(tx) && op == "run_to") tx = xAlias;
                if (float.TryParse(tx, NumberStyles.Float, CultureInfo.InvariantCulture, out float ftx)) seg.targetX = ftx;
                string ty = UiJson.Pick(obj, "targetY");
                if (float.TryParse(ty, NumberStyles.Float, CultureInfo.InvariantCulture, out float fty)) { seg.targetY = fty; seg.hasTargetY = true; }
                string tof = UiJson.Pick(obj, "takeoffX");
                if (string.IsNullOrEmpty(tof) && op == "jump_at") tof = xAlias;
                if (float.TryParse(tof, NumberStyles.Float, CultureInfo.InvariantCulture, out float ftof)) seg.takeoffX = ftof;
                string dirRaw = UiJson.Pick(obj, "dir");
                if (!string.IsNullOrEmpty(dirRaw))
                {
                    if (int.TryParse(dirRaw, NumberStyles.Integer, CultureInfo.InvariantCulture, out int idir) && idir != 0)
                    {
                        seg.dir = idir > 0 ? 1 : -1; seg.hasDir = true;
                    }
                    else if (string.Equals(dirRaw, "left", StringComparison.OrdinalIgnoreCase)) { seg.dir = -1; seg.hasDir = true; }
                    else if (string.Equals(dirRaw, "right", StringComparison.OrdinalIgnoreCase)) { seg.dir = 1; seg.hasDir = true; }
                }
                string spRaw = UiJson.Pick(obj, "sprint");
                if (!string.IsNullOrEmpty(spRaw))
                    seg.sprint = !string.Equals(spRaw, "false", StringComparison.OrdinalIgnoreCase) && spRaw != "0";
                string crouchRaw = UiJson.Pick(obj, "crouch");
                if (!string.IsNullOrEmpty(crouchRaw))
                    seg.crouch = string.Equals(crouchRaw, "true", StringComparison.OrdinalIgnoreCase) || crouchRaw == "1";
                if (op == "crouch") seg.crouch = true;

                string jpRaw = (UiJson.Pick(obj, "jumpPower") ?? "").Trim().ToLowerInvariant();
                if (jpRaw == "short" || jpRaw == "low") seg.jumpPower = "short";
                else if (jpRaw == "medium" || jpRaw == "mid") seg.jumpPower = "medium";
                else if (jpRaw == "full" || jpRaw == "high" || jpRaw == "long") seg.jumpPower = "full";

                string holdRaw = UiJson.Pick(obj, "holdSec");
                string jhRaw = UiJson.Pick(obj, "jumpHold");
                string apexRaw = UiJson.Pick(obj, "apexDy");
                if (float.TryParse(holdRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fhold))
                {
                    seg.holdSec = Mathf.Clamp(fhold, 0.05f, 0.50f);
                    seg.hasExplicitHold = true;
                }
                else if (float.TryParse(jhRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fjh))
                {
                    float norm = Mathf.Clamp(fjh, 0.15f, 1.0f);
                    seg.holdSec = Mathf.Clamp(norm * 0.42f, 0.06f, 0.48f);
                    seg.hasExplicitHold = true;
                }
                else if (!string.IsNullOrEmpty(seg.jumpPower))
                {
                    seg.holdSec = seg.jumpPower == "short" ? 0.10f : (seg.jumpPower == "medium" ? 0.22f : 0.42f);
                    seg.hasExplicitHold = true;
                }
                else if (float.TryParse(apexRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fapex))
                {
                    seg.holdSec = Mathf.Clamp(HoldSecFromApexDy(fapex), 0.06f, 0.48f);
                    seg.hasExplicitHold = true;
                }

                string lx = UiJson.Pick(obj, "landX");
                if (float.TryParse(lx, NumberStyles.Float, CultureInfo.InvariantCulture, out float flx)) { seg.landX = flx; seg.hasLandX = true; }
                string ly = UiJson.Pick(obj, "landY");
                if (float.TryParse(ly, NumberStyles.Float, CultureInfo.InvariantCulture, out float fly)) { seg.landY = fly; seg.hasLandY = true; }
                string wx = UiJson.Pick(obj, "wallX");
                if (float.TryParse(wx, NumberStyles.Float, CultureInfo.InvariantCulture, out float fwx)) seg.wallX = fwx;
                string edRaw = UiJson.Pick(obj, "exitDir");
                if (!string.IsNullOrEmpty(edRaw))
                {
                    if (int.TryParse(edRaw, NumberStyles.Integer, CultureInfo.InvariantCulture, out int ied) && ied != 0) seg.exitDir = ied > 0 ? 1 : -1;
                    else if (string.Equals(edRaw, "left", StringComparison.OrdinalIgnoreCase)) seg.exitDir = -1;
                    else if (string.Equals(edRaw, "right", StringComparison.OrdinalIgnoreCase)) seg.exitDir = 1;
                }
                seg.maxKicks = Mathf.Clamp(ParseInt(UiJson.Pick(obj, "maxKicks"), 4), 1, 8);

                string hx = UiJson.Pick(obj, "holdX");
                if (string.IsNullOrEmpty(hx) && (op == "wait_safe" || op == "crouch"))
                {
                    hx = !string.IsNullOrEmpty(xAlias) ? xAlias : UiJson.Pick(obj, "targetX");
                }
                if (float.TryParse(hx, NumberStyles.Float, CultureInfo.InvariantCulture, out float fhx)) { seg.holdX = fhx; seg.hasHoldX = true; }

                string watchXRaw = UiJson.Pick(obj, "watchX");
                if (float.TryParse(watchXRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fwatchX)) { seg.watchX = fwatchX; seg.hasWatchX = true; }
                string watchYRaw = UiJson.Pick(obj, "watchY");
                if (float.TryParse(watchYRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fwatchY)) { seg.watchY = fwatchY; seg.hasWatchY = true; }
                string winRaw = UiJson.Pick(obj, "windowSec");
                if (float.TryParse(winRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fwin)) seg.windowSec = Mathf.Clamp(fwin, 0.25f, 1.50f);
                string wfpRaw = UiJson.Pick(obj, "waitForPlatform");
                if (!string.IsNullOrEmpty(wfpRaw))
                    seg.waitForPlatform = string.Equals(wfpRaw, "true", StringComparison.OrdinalIgnoreCase) || wfpRaw == "1";

                string durRaw = UiJson.Pick(obj, "durationSec");
                if (string.IsNullOrEmpty(durRaw)) durRaw = UiJson.Pick(obj, "duration");
                if (float.TryParse(durRaw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fdur))
                    seg.durationSec = Mathf.Clamp(fdur, 0.10f, 5.0f);

                string mw = UiJson.Pick(obj, "maxWaitSec");
                if (string.IsNullOrEmpty(mw)) mw = UiJson.Pick(obj, "maxWait");
                if (float.TryParse(mw, NumberStyles.Float, CultureInfo.InvariantCulture, out float fmw))
                    seg.maxWaitSec = Mathf.Clamp(fmw, 0.2f, 10.5f);
                else if (seg.hasWatchX || seg.waitForPlatform)
                    seg.maxWaitSec = 3.8f;

                string hd = (UiJson.Pick(obj, "hazardDir") ?? "").Trim().ToLowerInvariant();
                if (hd == "left" || hd == "right" || hd == "up" || hd == "down" || hd == "any") seg.hazardDir = hd;
                list.Add(seg);
            }
            return list.ToArray();
        }

        private static int ParseInt(string s, int fallback)
        {
            return int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out int v) ? v : fallback;
        }

        private static float ParseFloat(string s, float fallback)
        {
            return float.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out float v) ? v : fallback;
        }
    }
}
