using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Reflection;
using System.Text;
using HarmonyLib;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Turn-based run phase. When PLAY starts the world freezes. Each AI gets
    /// up to 10 scripted attempts from the same checkpoint. A failed attempt
    /// rolls the level back with the game's own LevelResetEvent (the hotseat
    /// reset) and puts the runner back on the spawn.
    /// </summary>
    internal partial class Arena : MonoBehaviour
    {
        public const int MaxAttempts = 10;

        public static Arena Instance;
        public static bool Armed;
        // Installation is passive. Only an explicit AI match boot owns the game.
        public static bool SessionActive;
        public static bool SuppressScore;
        public static string StatusJson = "{\"armed\":false}";
        public static string HealthJson = "{\"ok\":true,\"scene\":\"\",\"phase\":\"NONE\",\"ver\":\"0.3.3\"}";

        // Party-box rules, pushed by the orchestrator via /arena/rules.
        // BombStreakThreshold: force bombs after this many consecutive
        // no-goal rounds (0 disables the guarantee). BombCount: how many.
        public static int BombStreakThreshold = 1;
        public static int BombCount = 2;
        public static int NoGoalStreak;
        public static int CompletedRounds;
        // Real per-player outcome of the last completed round, mapped to the
        // LastDeath values the native box logic expects ("Won" etc.).
        public static readonly Dictionary<int, string> LastRoundDeath = new Dictionary<int, string>();

        public static string ApplyRules(int streak, int count)
        {
            BombStreakThreshold = Mathf.Clamp(streak, 0, 5);
            BombCount = Mathf.Clamp(count, 1, 4);
            Plugin.Log.LogInfo("[arena] rules: bombStreak=" + BombStreakThreshold + " bombCount=" + BombCount);
            return "{\"ok\":true,\"bombStreak\":" + BombStreakThreshold + ",\"bombCount\":" + BombCount + "}";
        }

        public static bool IsBooting;
        public static float SuppressSplashUntil;
        public static string PendingLevel = "FARM";
        public static string[] Roster = new string[0];
        string wantLevel = "FARM";

        private bool frozen = true;
        private float runSpeed = 1f;
        private bool busy;
        private bool sawRun;
        private int turnPlayer;
        private int attempts;
        private string lastResult = "null";
        private readonly Dictionary<int, Vector3> spawns = new Dictionary<int, Vector3>();
        private bool hasMark;
        private InputStep[] markedSteps;
        private float markedTime;
        private Vector3 markedPos;
        private int goals;
        private readonly List<string> history = new List<string>();

        private static readonly BindingFlags Flags = BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Public;

        private void Awake()
        {
            Instance = this;
        }

        private void Update()
        {
            try
            {
                WatchPhase();
                ApplyTimeScale();
                WriteStatus();
            }
            catch (Exception ex)
            {
                Plugin.Log.LogError("[arena] " + ex);
            }
        }

        private void FixedUpdate()
        {
            try
            {
                if (SessionActive && SimultaneousMode && SimRunning && !SimWaitingForPlan)
                {
                    GameControl gc = GameApi.CurrentGame();
                    if (gc != null && gc.Phase == GameControl.GamePhase.PLAY)
                    {
                        TickSimultaneousRun(gc, Time.fixedDeltaTime);
                    }
                }
            }
            catch (Exception ex)
            {
                Plugin.Log.LogError("[arena] FixedUpdate: " + ex);
            }
        }

        private void LateUpdate()
        {
            ApplyTimeScale();
        }

        private void ApplyTimeScale()
        {
            if (IsBooting)
            {
                Time.timeScale = 1f;
                return;
            }
            if (SimultaneousMode)
            {
                if (SimWaitingForPlan) Time.timeScale = 0f;
                return;
            }
            if (!Armed) return;
            Time.timeScale = frozen ? 0f : runSpeed;
        }

        private void WatchPhase()
        {
            if (!SessionActive) return;
            if (SimultaneousMode)
            {
                WatchSimultaneousPhase();
                return;
            }
            GameControl gc = GameApi.CurrentGame();
            if (gc == null || gc.Phase != GameControl.GamePhase.PLAY)
            {
                if (Armed)
                {
                    Armed = false;
                    SuppressScore = false;
                    frozen = true;
                    sawRun = false;
                    spawns.Clear();
                    Time.timeScale = 1f;
                }
                return;
            }

            VersusControl vc = gc as VersusControl;
            bool started = vc != null && vc.runTimer != null && ReadRunStarted(vc);
            if (!started)
            {
                return;
            }
            if (!sawRun)
            {
                sawRun = true;
                CaptureSpawns(gc);
                turnPlayer = FirstPlayer(gc);
                attempts = 0;
                history.Clear();
                hasMark = false;
                markedSteps = null;
                goals = 0;
                Armed = true;
                SuppressScore = true;
                frozen = true;
                PauseClock(vc, true);
                Plugin.Log.LogInfo("[arena] armed, first turn player " + turnPlayer);
            }
            else if (frozen)
            {
                PauseClock(vc, true);
            }
        }

        private static bool ReadRunStarted(VersusControl vc)
        {
            object v = typeof(VersusControl).GetField("runStarted", Flags)?.GetValue(vc);
            return v is bool b && b;
        }

        private void CaptureSpawns(GameControl gc)
        {
            spawns.Clear();
            foreach (GamePlayer gp in GameApi.GetPlayers(gc))
            {
                if (gp?.CharacterInstance == null) continue;
                spawns[gp.networkNumber] = gp.CharacterInstance.transform.position;
            }
        }

        private static int FirstPlayer(GameControl gc)
        {
            int best = 0;
            foreach (GamePlayer gp in GameApi.GetPlayers(gc))
            {
                if (gp == null) continue;
                if (best == 0 || gp.networkNumber < best) best = gp.networkNumber;
            }
            return best;
        }

        private static void PauseClock(VersusControl vc, bool pause)
        {
            if (vc == null || vc.runTimer == null) return;
            if (pause) vc.runTimer.PauseRun();
            else vc.runTimer.UnpauseRun();
        }

            public string ClearMark()
            {
                hasMark = false;
                markedSteps = null;
                markedTime = 0f;
                return "{\"ok\":true,\"mark\":null}";
            }

            private readonly Dictionary<int, RoundStat> roundStats = new Dictionary<int, RoundStat>();
        private string lastRoundJson = "{\"ok\":true,\"round\":0,\"players\":[]}";
        private int roundIndex;

        public string RoundResultJson => lastRoundJson;

        public string RoundNext()
        {
            GameControl gc = GameApi.CurrentGame();
            if (gc == null) return GameApi.Error("no active game");
            SnapshotRound();
            Armed = false;
            SuppressScore = false;
            sawRun = false;
            frozen = false;
            hasMark = false;
            markedSteps = null;
            Time.timeScale = 1f;
            var flags = BindingFlags.NonPublic | BindingFlags.Instance;
            typeof(GameControl).GetField("paused", flags)?.SetValue(gc, false);
            typeof(GameControl).GetField("scoreboard", flags)?.SetValue(gc, false);
            typeof(GameControl).GetField("holdingForNextPhase", flags)?.SetValue(gc, false);
            typeof(GameControl).GetField("nextPhase", flags)?.SetValue(gc, GameControl.GamePhase.PLACE);
            GameEvent.GameEventManager.SendEvent(new GameEvent.EndPhaseEvent(GameControl.GamePhase.PLAY));
            Plugin.Log.LogInfo("[arena] round " + roundIndex + " closed, next phase PLACE");
            return lastRoundJson;
        }

        private void NoteAttempt(int player, int attempt, string result, float time, string cause)
        {
            if (!roundStats.TryGetValue(player, out RoundStat stat))
            {
                stat = new RoundStat { player = player, result = "none" };
                roundStats[player] = stat;
            }
            stat.attempts = attempt;
            if (stat.goal) return;
            stat.result = result;
            stat.time = time;
            stat.cause = cause ?? "";
            stat.goal = result == "goal";
        }

        private void SnapshotRound()
        {
            roundIndex++;
            var ci = CultureInfo.InvariantCulture;
            var sb = new StringBuilder(512);
            sb.Append("{\"ok\":true,\"round\":").Append(roundIndex).Append(",\"players\":[");
            bool first = true;
            foreach (RoundStat stat in roundStats.Values.OrderBy(s => s.player))
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"player\":").Append(stat.player);
                sb.Append(",\"attempts\":").Append(stat.attempts);
                sb.Append(",\"goal\":").Append(stat.goal ? "true" : "false");
                sb.Append(",\"result\":\"").Append(Esc(stat.result)).Append("\"");
                sb.Append(",\"cause\":\"").Append(Esc(stat.cause)).Append("\"");
                sb.Append(",\"time\":").Append(stat.time.ToString("F2", ci)).Append('}');
            }
            sb.Append("]}");
            lastRoundJson = sb.ToString();
            bool anyGoal = false;
            LastRoundDeath.Clear();
            foreach (RoundStat stat in roundStats.Values)
            {
                if (stat.goal) anyGoal = true;
                string cause = stat.cause ?? "";
                LastRoundDeath[stat.player] = stat.goal ? "Won"
                    : (cause == "Falling" || cause == "World" || cause == "Drowning") ? cause
                    : "Spike";
            }
            CompletedRounds++;
            NoGoalStreak = anyGoal ? 0 : NoGoalStreak + 1;
            Plugin.Log.LogInfo("[arena] round outcomes: goals=" + anyGoal + " noGoalStreak=" + NoGoalStreak);
            roundStats.Clear();
            goals = 0;
            attempts = 0;
            history.Clear();
        }

        public string SelectTurn(int player)
        {
            if (!Armed) return GameApi.Error("arena arms itself when the run starts");
            if (busy) return GameApi.Error("an attempt is still running");
            GamePlayer gp = GameApi.FindPlayer(player);
            if (gp == null) return GameApi.Error("no such player: " + player);
            turnPlayer = player;
            attempts = 0;
            history.Clear();
            hasMark = false;
            markedSteps = null;
            frozen = true;
            StartCoroutine(RollbackAndForget());
            return "{\"ok\":true,\"turn\":" + player + ",\"attempts\":0}";
        }

        private IEnumerator RollbackAndForget()
        {
            busy = true;
            yield return Rollback();
            busy = false;
        }

        public string FillBots(int count)
        {
            if (count < 1) count = 1;
            if (count > 4) count = 4;
            LevelSelectController lsc = FindObjectOfType<LevelSelectController>();
            if (lsc == null) return GameApi.Error("not in the lobby");
            MethodInfo add = typeof(LevelSelectController).GetMethod("AddLocalPlayer", Flags);
            int made = 0;
            while (PlayerManager.GetInstance().NumPlayers < count && made < 4)
            {
                var go = new GameObject("AIArenaBot" + (made + 2));
                DontDestroyOnLoad(go);
                BotController bot = go.AddComponent<BotController>();
                try
                {
                    add.Invoke(lsc, new object[] { bot });
                    made++;
                }
                catch (Exception ex)
                {
                    return GameApi.Error("fill failed: " + (ex.InnerException ?? ex).Message);
                }
            }
            return "{\"ok\":true,\"players\":" + PlayerManager.GetInstance().NumPlayers + "}";
        }

        public void StartAttempt(string json, Action<string> done, ExternalRun external = null)
        {
            if (!Armed)
            {
                done(GameApi.Error("not in a frozen run (wait until phase is PLAY and /arena says armed)"));
                return;
            }
            if (busy)
            {
                done(GameApi.Error("an attempt is already running"));
                return;
            }
            AttemptScript script = ParseScript(json);
            if (script == null)
            {
                done(GameApi.Error("bad script"));
                return;
            }
            if (script == null || script.steps == null || script.steps.Length == 0)
            {
                done(GameApi.Error("script needs a steps array"));
                return;
            }
            int player = script.player > 0 ? script.player : turnPlayer;
            if (player != turnPlayer)
            {
                done(GameApi.Error("it is player " + turnPlayer + "'s turn"));
                return;
            }
            if (script.resume && !hasMark)
            {
                done(GameApi.Error("no marked landing yet; run once with mark:true while standing on something"));
                return;
            }
            if (attempts >= MaxAttempts)
            {
                done(GameApi.Error("attempt budget used (" + MaxAttempts + ")"));
                return;
            }
            pendingAttempt = done;
            StartCoroutine(RunAttempt(script, player, result => { pendingAttempt = null; done(result); }, external));
        }

        Action<string> pendingAttempt;

        public string LeaveSession() => EndSession(returnToMenu: true);

        public string EndSession(bool returnToMenu)
        {
            if (!SessionActive) return "{\"ok\":true,\"alreadyInactive\":true}";
            ExternalRun.Leave();
            StopAllCoroutines();
            var interrupted = pendingAttempt; pendingAttempt = null;
            interrupted?.Invoke(GameApi.Error("AI session ended"));
            NativeScoreboard.Dismiss();
            foreach (var player in GameApi.GetPlayers(GameApi.CurrentGame()))
                if (player != null) GameApi.StopAll(player.networkNumber);
            SessionActive = Armed = SuppressScore = IsBooting = bootRunning = busy = sawRun = false;
            SimultaneousMode = false;
            SimNeedsPlan = false;
            HumanPlayers.Clear();
            ResetSimultaneousState();
            frozen = false;
            spawns.Clear(); history.Clear(); hasMark = false; markedSteps = null;
            NoGoalStreak = 0; CompletedRounds = 0; LastRoundDeath.Clear();
            Time.timeScale = 1f;
            NativeArenaUi.ClearSession();
            TimerFreezePatch.Restore();
            SpectatorControls.Tick(false);
            if (returnToMenu)
            {
                // Use the game's own leave flow to clear AI lobby players/controllers cleanly.
                var gc = GameApi.CurrentGame();
                if (gc != null) gc.BackToMainMenu("");
                else
                {
                    var lobby = FindObjectOfType<LevelSelectController>();
                    if (lobby != null)
                    {
                        var fadeOut = typeof(LevelSelectController).GetField("FadeOut", Flags)?.GetValue(lobby) as UISplashScreen;
                        if (fadeOut != null) fadeOut.FadeIn();
                        lobby.BackToMainMenu("");
                    }
                }
            }
            Plugin.Log.LogInfo("[arena] session ended (returnToMenu=" + returnToMenu + ", timerRestored=True)");
            return "{\"ok\":true,\"sessionActive\":false,\"returnToMenu\":" + (returnToMenu ? "true" : "false") + "}";
        }

        private IEnumerator RunAttempt(AttemptScript script, int player, Action<string> done, ExternalRun external = null)
        {
            busy = true;
            attempts++;
            int n = attempts;
            InputStep[] steps = script.resume ? JoinSteps(markedSteps, script.steps, markedTime) : script.steps;
            Array.Sort(steps, (a, b) => a.t.CompareTo(b.t));
            float extra = script.timeout > 0.1f ? Mathf.Min(script.timeout, 45f) : 20f;
            float timeout = script.resume ? markedTime + extra : extra;
            runSpeed = script.speed >= 0.25f ? Mathf.Min(script.speed, 3f) : 1f;

            yield return Rollback();

            GamePlayer gp = GameApi.FindPlayer(player);
            Character ch = gp != null ? gp.CharacterInstance : null;
            if (ch == null || !spawns.ContainsKey(player))
            {
                busy = false;
                frozen = true;
                done(GameApi.Error("player " + player + " has no character"));
                yield break;
            }

            frozen = false;
            VersusControl vc = GameApi.CurrentGame() as VersusControl;
            PauseClock(vc, false);

            var samples = new StringBuilder(2048);
            var landings = new StringBuilder(256);
            samples.Append('[');
            landings.Append('[');
            bool firstSample = true;
            bool firstLand = true;
            List<InputStep> stepList = new List<InputStep>(steps);
            Vector3 spawn = spawns[player];
            bool settling = false;
            float settleFor = 0f;
            int landingCount = 0;
            bool wasGround = ch.OnGround;
            float t = 0f;
            float nextSample = 0f;
            int step = 0;
            bool jumpHeld = false;
            var held = new HeldButtons();
            string result = "timeout";
            string cause = "";
            Vector3 end = ch.transform.position;
            Vector3 stillAnchor = end;
            float stillFor = 0f;
            var ci = CultureInfo.InvariantCulture;
            float killY = float.NegativeInfinity;
            GameControl live = GameApi.CurrentGame();
            if (live != null && live.LevelLayout != null) killY = live.LevelLayout.MinimumCharacterPosition;

            while (t < timeout)
            {
                if (external != null && !ch.Success && !ch.Dead && !ch.LocallyDead && ch.transform.position.y >= killY && (external.Cancelled || t >= external.NextAt))
                {
                    // Experimental source only: wait between bounded actions. It
                    // shares this attempt's clock and consumes no extra attempts.
                    frozen = true; Time.timeScale = 0f; PauseClock(vc, true);
                    external.Observe(t, ch, Velocity(ch), held);
                    InputStep command = null;
                    while (!external.Cancelled && external.CanWait && (external.Paused || (command = external.Take(t)) == null))
                        yield return null;
                    if (external.Cancelled || command == null)
                    {
                        result = "timeout";
                        cause = external.Cancelled ? external.Error : "实验控制等待超时";
                        end = ch.transform.position;
                        break;
                    }
                    stepList.Add(command); step = stepList.Count - 1;
                    frozen = false; Time.timeScale = runSpeed; PauseClock(vc, false);
                }
                if (!settling)
                {
                    while (step + 1 < stepList.Count && stepList[step + 1].t <= t) step++;
                    InputStep now = stepList[Mathf.Clamp(step, 0, stepList.Count - 1)];
                    ApplyStep(held, now);
                }
                ApplyHeld(ch, player, held, ref jumpHeld);

                if (t >= nextSample)
                {
                    Vector3 p = ch.transform.position;
                    Vector2 v = Velocity(ch);
                    if (!firstSample) samples.Append(',');
                    firstSample = false;
                    samples.Append('[').Append(t.ToString("F2", ci))
                        .Append(',').Append(p.x.ToString("F2", ci))
                        .Append(',').Append(p.y.ToString("F2", ci))
                        .Append(',').Append(v.x.ToString("F2", ci))
                        .Append(',').Append(v.y.ToString("F2", ci)).Append(']');
                    nextSample += 0.1f;
                }
                if (!settling && !wasGround && ch.OnGround && t > 0.2f)
                {
                    Vector3 p = ch.transform.position;
                    if ((p - spawn).sqrMagnitude > 0.25f)
                    {
                        if (!firstLand) landings.Append(',');
                        firstLand = false;
                        landings.Append('[').Append(t.ToString("F2", ci))
                            .Append(',').Append(p.x.ToString("F2", ci))
                            .Append(',').Append(p.y.ToString("F2", ci)).Append(']');
                        landingCount++;
                        if (script.markLanding > 0 && landingCount == script.markLanding)
                        {
                            settling = true;
                            settleFor = 0f;
                            held.left = held.right = held.up = held.down = 0f;
                            held.jump = false;
                            held.sprint = false;
                            stepList.Add(new InputStep { t = t, mask = 63 });
                        }
                    }
                }
                wasGround = ch.OnGround;
                if (settling && ch.OnGround && Velocity(ch).sqrMagnitude < 1f)
                {
                    settleFor += Time.deltaTime;
                    if (settleFor > 0.2f)
                    {
                        result = "landing";
                        end = ch.transform.position;
                        break;
                    }
                }

                if (ch.Success)
                {
                    result = "goal";
                    end = ch.transform.position;
                    break;
                }
                if (ch.Dead || ch.LocallyDead || ch.transform.position.y < killY)
                {
                    result = "dead";
                    cause = string.IsNullOrEmpty(ch.LastDeath) ? "Falling" : ch.LastDeath;
                    end = ch.transform.position;
                    break;
                }

                yield return null;
                float dt = Time.deltaTime;
                t += dt;
                Vector3 moved = ch.transform.position;
                if ((moved - stillAnchor).sqrMagnitude < 0.04f) stillFor += dt;
                else { stillAnchor = moved; stillFor = 0f; }
                if (t > 0.6f && stillFor > 1.1f && ch.OnGround && !ch.Success)
                {
                    result = "stuck";
                    cause = "not moving";
                    end = moved;
                    break;
                }
            }

            if (result == "timeout") end = ch.transform.position;
            ReleaseInput(ch, player);
            samples.Append(']');
            landings.Append(']');

            frozen = true;
            runSpeed = 1f;
            PauseClock(vc, true);
            bool stable = ch.OnGround && Velocity(ch).sqrMagnitude < 4f;
            bool marked = false;
            bool wantMark = script.mark || script.markLanding > 0;
            bool goodMark = result == "goal" || result == "landing" || (stable && result != "stuck");
            if (wantMark && result != "dead" && goodMark)
            {
                markedSteps = stepList.ToArray();
                markedTime = t;
                markedPos = end;
                hasMark = true;
                marked = true;
            }
            if (result == "goal") goals++;
            NoteAttempt(player, n, result, t, cause);
            bool keep = script.commit && result == "goal";
            if (!keep) yield return Rollback();

            string payload = "{\"ok\":true,\"player\":" + player
                + ",\"attempt\":" + n
                + ",\"maxAttempts\":" + MaxAttempts
                + ",\"result\":\"" + result + "\""
                + ",\"cause\":\"" + Esc(cause) + "\""
                + ",\"time\":" + t.ToString("F2", ci)
                + ",\"timeout\":" + timeout.ToString("F2", ci)
                + ",\"stable\":" + (stable ? "true" : "false")
                + ",\"marked\":" + (marked ? "true" : "false")
                + ",\"resumed\":" + (script.resume ? "true" : "false")
                + ",\"speed\":" + (script.speed >= 0.25f ? Mathf.Min(script.speed, 3f) : 1f).ToString("F2", ci)
                + ",\"end\":[" + end.x.ToString("F2", ci) + "," + end.y.ToString("F2", ci) + "]"
                + ",\"landings\":" + landings
                + ",\"samples\":" + samples
                + ",\"rolledBack\":" + (keep ? "false" : "true")
                + (external != null ? ",\"control\":" + external.Audit() : "") + "}";
            lastResult = "{\"attempt\":" + n + ",\"result\":\"" + result + "\",\"cause\":\"" + Esc(cause) + "\",\"time\":" + t.ToString("F2", ci) + "}";
            history.Add(lastResult);
            if (history.Count > 10) history.RemoveAt(0);
            Plugin.Log.LogInfo("[arena] p" + player + " attempt " + n + " " + result + " " + cause + " t=" + t.ToString("F2"));
            busy = false;
            done(payload);
        }

        private IEnumerator Rollback()
        {
            frozen = true;
            Time.timeScale = 1f;
            foreach (GamePlayer gp in GameApi.GetPlayers(GameApi.CurrentGame()))
            {
                if (gp?.CharacterInstance != null) gp.CharacterInstance.Disable(false);
            }
            GameEvent.GameEventManager.SendEvent(new GameEvent.LevelResetEvent());
            float fixedSeen = Time.fixedTime;
            float guard = Time.realtimeSinceStartup + 1.5f;
            int frames = 0;
            while (frames < 3 || (Time.fixedTime == fixedSeen && Time.realtimeSinceStartup < guard))
            {
                frames++;
                yield return null;
            }
            yield return null;
            Time.timeScale = 0f;
            frozen = true;

            DestroyCorpses();
            ClearWinOrder();
            foreach (GamePlayer gp in GameApi.GetPlayers(GameApi.CurrentGame()))
            {
                if (gp?.CharacterInstance == null) continue;
                if (gp.networkNumber == turnPlayer && spawns.TryGetValue(gp.networkNumber, out Vector3 spawn))
                {
                    Revive(gp.CharacterInstance, spawn);
                }
                else
                {
                    gp.CharacterInstance.Disable(false);
                }
            }
        }

        private static void Revive(Character ch, Vector3 spawn)
        {
            ch.Networkdead = false;
            ch.Networkdying = false;
            ch.Networksuccess = false;
            ch.LocallyDead = false;
            ch.isGhost = false;
            ch.isZombie = false;
            ch.LastDeath = "";
            ch.Enable(false);
            ch.DeadColliderSwitch(false);
            ch.Waiting = false;
            ch.PositionCharacter(spawn);
            Rigidbody2D rb = ch.GetComponent<Rigidbody2D>();
            if (rb != null)
            {
                rb.velocity = Vector2.zero;
                rb.angularVelocity = 0f;
            }
        }

        private static void DestroyCorpses()
        {
            if (Character.AllCharacters == null) return;
            var doomed = new List<Character>();
            foreach (Character c in Character.AllCharacters)
            {
                if (c != null && c.isExtraCorpse) doomed.Add(c);
            }
            foreach (Character c in doomed)
            {
                if (c != null) Destroy(c.gameObject);
            }
        }

        private static void ClearWinOrder()
        {
            GameControl gc = GameApi.CurrentGame();
            if (gc == null) return;
            object order = typeof(VersusControl).GetField("winOrder", Flags)?.GetValue(gc);
            if (order is GamePlayer[] arr)
            {
                for (int i = 0; i < arr.Length; i++) arr[i] = null;
            }
            typeof(GameControl).GetField("danceTimer", Flags)?.SetValue(gc, 0f);
        }

        private static void ApplyStep(HeldButtons held, InputStep step)
        {
            int m = step.mask;
            if (m == 0) m = 63; // older steps with no mask: every key is explicit
            if ((m & 1) != 0) held.left = step.left != 0 ? 1f : 0f;
            if ((m & 2) != 0) held.right = step.right != 0 ? 1f : 0f;
            if ((m & 4) != 0) held.up = step.up != 0 ? 1f : 0f;
            if ((m & 8) != 0) held.down = step.down != 0 ? 1f : 0f;
            if ((m & 16) != 0) held.jump = step.jump != 0;
            if ((m & 32) != 0) held.sprint = step.sprint != 0;
        }

        private static void ApplyHeld(Character ch, int player, HeldButtons held, ref bool jumpHeld)
        {
            int mask = 1 << (player - 1);
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, held.left, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, held.right, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Up, held.up, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Down, held.down, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, held.sprint, false));
            if (held.jump != jumpHeld)
            {
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, held.jump, true));
                jumpHeld = held.jump;
            }
            else if (held.jump)
            {
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, true, false));
            }
        }

        private static void ReleaseInput(Character ch, int player)
        {
            int mask = 1 << (player - 1);
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Up, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Down, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, false, true));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, false, true));
        }

        private static Vector2 Velocity(Character ch)
        {
            Rigidbody2D rb = ch.GetComponent<Rigidbody2D>();
            return rb != null ? rb.velocity : Vector2.zero;
        }

        private void WriteStatus()
        {
            var ci = CultureInfo.InvariantCulture;
            var sb = new StringBuilder(512);
            sb.Append("{\"armed\":").Append(Armed ? "true" : "false");
            sb.Append(",\"simultaneous\":").Append(SimultaneousMode ? "true" : "false");
            sb.Append(",\"hasHuman\":").Append(HasHumanPlayer ? "true" : "false");
            sb.Append(",\"simWaiting\":").Append(SimWaitingForPlan ? "true" : "false");
            sb.Append(",\"simRunning\":").Append(SimRunning ? "true" : "false");
            sb.Append(",\"frozen\":").Append(((Armed && frozen) || SimWaitingForPlan) ? "true" : "false");
            sb.Append(",\"busy\":").Append(busy ? "true" : "false");
            sb.Append(",\"turn\":").Append(turnPlayer);
            sb.Append(",\"attempts\":").Append(attempts);
            sb.Append(",\"maxAttempts\":").Append(MaxAttempts);
            GameControl gc = GameApi.CurrentGame();
            sb.Append(",\"phase\":\"").Append(gc != null ? gc.Phase.ToString() : "NONE").Append("\"");
            string scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
            HealthJson = "{\"ok\":true,\"scene\":\"" + Esc(scene) + "\",\"phase\":\"" + (gc != null ? gc.Phase.ToString() : "NONE") + "\",\"ver\":\"0.3.3\"}";
            sb.Append(",\"goals\":").Append(goals);
            sb.Append(",\"mark\":");
            if (!hasMark) sb.Append("null");
            else
            {
                sb.Append("{\"t\":").Append(markedTime.ToString("F2", ci))
                    .Append(",\"x\":").Append(markedPos.x.ToString("F2", ci))
                    .Append(",\"y\":").Append(markedPos.y.ToString("F2", ci)).Append('}');
            }
            sb.Append(",\"spawns\":[");
            bool first = true;
            foreach (KeyValuePair<int, Vector3> kv in spawns)
            {
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"player\":").Append(kv.Key)
                    .Append(",\"x\":").Append(kv.Value.x.ToString("F2", ci))
                    .Append(",\"y\":").Append(kv.Value.y.ToString("F2", ci)).Append('}');
            }
            sb.Append("],\"last\":").Append(lastResult);
            sb.Append(",\"history\":[");
            for (int i = 0; i < history.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append(history[i]);
            }
            sb.Append("]}");
            StatusJson = sb.ToString();
        }

        private static string Esc(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"");
        }

        private static AttemptScript ParseScript(string json)
        {
            if (string.IsNullOrWhiteSpace(json)) return null;
            int stepsKey = json.IndexOf("\"steps\"", StringComparison.Ordinal);
            if (stepsKey < 0) return new AttemptScript();
            int open = json.IndexOf('[', stepsKey);
            if (open < 0) return new AttemptScript();
            int close = json.LastIndexOf(']');
            if (close <= open) return new AttemptScript();
            string body = json.Substring(open + 1, close - open - 1);
            var list = new List<InputStep>();
            int p = 0;
            while (p < body.Length)
            {
                int a = body.IndexOf('{', p);
                if (a < 0) break;
                int b = body.IndexOf('}', a);
                if (b < 0) break;
                string obj = body.Substring(a, b - a + 1);
                list.Add(new InputStep
                {
                    t = ReadNum(obj, "t"),
                    left = (int)ReadNum(obj, "left"),
                    right = (int)ReadNum(obj, "right"),
                    up = (int)ReadNum(obj, "up"),
                    down = (int)ReadNum(obj, "down"),
                    jump = (int)ReadNum(obj, "jump"),
                    sprint = (int)ReadNum(obj, "sprint"),
                    mask = KeyMask(obj)
                });
                p = b + 1;
            }
            return new AttemptScript
            {
                player = (int)ReadNum(json, "player"),
                timeout = ReadNum(json, "timeout"),
                speed = ReadNum(json, "speed"),
                commit = HasFlag(json, "commit"),
                resume = HasFlag(json, "resume"),
                mark = HasFlag(json, "mark"),
                markLanding = (int)ReadNum(json, "markLanding"),
                steps = list.ToArray()
            };
        }

        private static int KeyMask(string obj)
        {
            int m = 0;
            if (obj.IndexOf("\"left\"", StringComparison.Ordinal) >= 0) m |= 1;
            if (obj.IndexOf("\"right\"", StringComparison.Ordinal) >= 0) m |= 2;
            if (obj.IndexOf("\"up\"", StringComparison.Ordinal) >= 0) m |= 4;
            if (obj.IndexOf("\"down\"", StringComparison.Ordinal) >= 0) m |= 8;
            if (obj.IndexOf("\"jump\"", StringComparison.Ordinal) >= 0) m |= 16;
            if (obj.IndexOf("\"sprint\"", StringComparison.Ordinal) >= 0) m |= 32;
            return m;
        }

        private static bool HasFlag(string json, string key)
        {
            return json.IndexOf("\"" + key + "\":true", StringComparison.Ordinal) >= 0
                || json.IndexOf("\"" + key + "\": true", StringComparison.Ordinal) >= 0;
        }

        private static InputStep[] JoinSteps(InputStep[] prefix, InputStep[] tail, float shift)
        {
            var list = new List<InputStep>();
            if (prefix != null)
            {
                foreach (InputStep s in prefix) list.Add(CopyStep(s, 0f));
            }
            if (tail != null)
            {
                foreach (InputStep s in tail) list.Add(CopyStep(s, shift));
            }
            return list.ToArray();
        }

        private static InputStep CopyStep(InputStep s, float shift)
        {
            return new InputStep
            {
                t = s.t + shift,
                left = s.left,
                right = s.right,
                up = s.up,
                down = s.down,
                jump = s.jump,
                sprint = s.sprint,
                mask = s.mask
            };
        }

        private static float ReadNum(string json, string key)
        {
            int i = json.IndexOf("\"" + key + "\"", StringComparison.Ordinal);
            if (i < 0) return 0f;
            int colon = json.IndexOf(':', i);
            if (colon < 0) return 0f;
            int s = colon + 1;
            while (s < json.Length && (json[s] == ' ' || json[s] == '\n' || json[s] == '\r')) s++;
            int e = s;
            while (e < json.Length && ("-0123456789.eE".IndexOf(json[e]) >= 0)) e++;
            float v;
            if (float.TryParse(json.Substring(s, e - s), NumberStyles.Float, CultureInfo.InvariantCulture, out v)) return v;
            return 0f;
        }

        private BotController menuBot;

        public void BeginBoot()
        {
            if (bootRunning) return;
            SessionActive = true;
            IsBooting = true;
            wantLevel = string.IsNullOrEmpty(PendingLevel) ? "FARM" : PendingLevel;
            Armed = false;
            SuppressScore = false;
            frozen = false;
            sawRun = false;
            busy = false;
            hasMark = false;
            NoGoalStreak = 0; CompletedRounds = 0; LastRoundDeath.Clear();
            markedSteps = null;
            goals = 0;
            attempts = 0;
            history.Clear();
            spawns.Clear();
            ResetSimultaneousState();
            Time.timeScale = 1f;
            ZeroBoard();
            StartCoroutine(BootRoutine());
        }

        private static void ZeroBoard()
        {
            try
            {
                GameState gs = GameState.GetInstance();
                if (gs != null && gs.PlayerScores != null)
                {
                    for (int i = 0; i < gs.PlayerScores.Length; i++) gs.PlayerScores[i] = 0;
                }
                if (LobbyManager.instance != null && LobbyManager.instance.CurrentGameController != null && ScoreKeeper.Instance != null)
                    ScoreKeeper.Instance.Setup();
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[arena] score reset " + ex.Message);
            }
        }

        private bool bootRunning;

        private IEnumerator BootRoutine()
        {
            bootRunning = true;
            float arrive = 0f;
            while (arrive < 40f)
            {
                string s = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
                bool onMenu = s == "MainMenu" || s == "TreeHouseLobby";
                bool level = s != "Init" && s != "PreInit" && s != "MainMenu" && s != "TreeHouseLobby" && LobbyManager.instance != null && LobbyManager.instance.CurrentGameController != null;
                if (onMenu || level) break;
                arrive += Time.unscaledDeltaTime;
                yield return null;
            }
            string sceneNow = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
            int targetPlayers = Mathf.Clamp(DesiredPlayerCount, 2, 4);
            Plugin.Log.LogInfo("[arena] boot: scene " + sceneNow);
            if (sceneNow != "MainMenu" && sceneNow != "TreeHouseLobby" && sceneNow != "Init" && sceneNow != "PreInit" && LobbyManager.instance != null)
            {
                float ready = 0f;
                while (ready < 15f && LobbyManager.instance.CurrentGameController == null)
                {
                    ready += Time.unscaledDeltaTime;
                    yield return null;
                }
                GameControl curGc = LobbyManager.instance.CurrentGameController;
                bool rosterCompatible = ExistingLobbyCompatible(targetPlayers);
                Plugin.Log.LogInfo("[arena] boot: reset " + sceneNow + " controller=" + (curGc != null) + " rosterCompatible=" + rosterCompatible);
                Time.timeScale = 1f;
                if (!rosterCompatible && curGc != null)
                {
                    // Roster or human/AI seats changed: go straight from level -> MainMenu (avoids TreeHouseLobby FadeOut deadlock!).
                    Plugin.Log.LogInfo("[arena] boot: lobby seats differ from requested roster, resetting via MainMenu");
                    try { curGc.BackToMainMenu(""); }
                    catch (Exception ex) { Plugin.Log.LogWarning("[arena] level->MainMenu failed: " + ex.Message); }
                    float backMenu = 0f;
                    while (backMenu < 12f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                    {
                        backMenu += Time.unscaledDeltaTime;
                        Time.timeScale = 1f;
                        yield return null;
                    }
                    if (UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                    {
                        Plugin.Log.LogWarning("[arena] boot: level->MainMenu fallback AbortGameInProgress");
                        try { LobbyManagerManager.Instance?.AbortGameInProgress(""); }
                        catch (Exception ex) { Plugin.Log.LogWarning("[arena] AbortGameInProgress: " + ex.Message); }
                        backMenu = 0f;
                        while (backMenu < 12f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                        {
                            backMenu += Time.unscaledDeltaTime;
                            Time.timeScale = 1f;
                            yield return null;
                        }
                    }
                    float menuWait = 0f;
                    while (menuWait < 6f && FindObjectOfType<MainMenuControl>() == null)
                    {
                        menuWait += Time.unscaledDeltaTime;
                        Time.timeScale = 1f;
                        yield return null;
                    }
                    for (int i = 0; i < 15; i++) yield return null;
                }
                else
                {
                    try { TabletQuitScreen.ReturnToLobby(); }
                    catch (Exception ex) { Plugin.Log.LogError("[arena] reset " + ex.Message); }
                    float back = 0f;
                    while (back < 25f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "TreeHouseLobby")
                    {
                        back += Time.unscaledDeltaTime;
                        Time.timeScale = 1f;
                        yield return null;
                    }
                    if (UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "TreeHouseLobby" && LobbyManager.instance.CurrentGameController != null)
                    {
                        Plugin.Log.LogInfo("[arena] boot: reset retry");
                        Time.timeScale = 1f;
                        try { TabletQuitScreen.ReturnToLobby(); }
                        catch (Exception ex) { Plugin.Log.LogError("[arena] reset " + ex.Message); }
                        back = 0f;
                        while (back < 20f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "TreeHouseLobby")
                        {
                            back += Time.unscaledDeltaTime;
                            Time.timeScale = 1f;
                            yield return null;
                        }
                    }
                }
                Plugin.Log.LogInfo("[arena] boot: after reset " + UnityEngine.SceneManagement.SceneManager.GetActiveScene().name);
            }
            if (UnityEngine.SceneManagement.SceneManager.GetActiveScene().name == "TreeHouseLobby")
            {
                // Wait for TreeHouseLobby's LevelSelectController & PlayerManager to finish initializing
                // before checking lobby compatibility; on frame 0 after ReturnToLobby, FindObjectOfType<LevelSelectController>()
                // can still be null, which previously skipped BackToMainMenu and left stale BotControllers on human seats!
                float lscWait = 0f;
                LevelSelectController existingLsc = null;
                while (lscWait < 8f)
                {
                    existingLsc = FindObjectOfType<LevelSelectController>();
                    PlayerManager pmNow = PlayerManager.GetInstance();
                    if (existingLsc != null && pmNow != null && (pmNow.NumPlayers >= 1 || lscWait > 1.2f))
                        break;
                    lscWait += Time.unscaledDeltaTime;
                    Time.timeScale = 1f;
                    yield return null;
                }
                for (int i = 0; i < 6; i++) yield return null;

                if (!ExistingLobbyCompatible(targetPlayers))
                {
                    if (existingLsc == null) existingLsc = FindObjectOfType<LevelSelectController>();
                    if (existingLsc != null)
                    {
                        Plugin.Log.LogInfo("[arena] boot: lobby seats differ from requested roster, resetting via MainMenu");
                        Time.timeScale = 1f;
                        try
                        {
                            // LevelSelectController.FadeToLevel waits on private FadeOut.State == SHOW,
                            // whereas BackToMainMenu only fades LoadingInterstitialSplash — trigger FadeOut first so it never deadlocks!
                            var fadeOut = typeof(LevelSelectController).GetField("FadeOut", Flags)?.GetValue(existingLsc) as UISplashScreen;
                            if (fadeOut != null) fadeOut.FadeIn();
                            existingLsc.BackToMainMenu("");
                        }
                        catch (Exception ex) { Plugin.Log.LogWarning("[arena] lobby reset: " + ex.Message); }
                        float backMenu = 0f;
                        while (backMenu < 10f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                        {
                            backMenu += Time.unscaledDeltaTime;
                            Time.timeScale = 1f;
                            yield return null;
                        }
                        if (UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                        {
                            Plugin.Log.LogWarning("[arena] boot: lobby->MainMenu fallback AbortGameInProgress");
                            try { LobbyManagerManager.Instance?.AbortGameInProgress(""); }
                            catch (Exception ex) { Plugin.Log.LogWarning("[arena] AbortGameInProgress: " + ex.Message); }
                            backMenu = 0f;
                            while (backMenu < 12f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                            {
                                backMenu += Time.unscaledDeltaTime;
                                Time.timeScale = 1f;
                                yield return null;
                            }
                        }
                        float menuWait = 0f;
                        while (menuWait < 6f && FindObjectOfType<MainMenuControl>() == null)
                        {
                            menuWait += Time.unscaledDeltaTime;
                            Time.timeScale = 1f;
                            yield return null;
                        }
                        for (int i = 0; i < 15; i++) yield return null;
                    }
                    else
                    {
                        Plugin.Log.LogWarning("[arena] boot: lobby incompatible but LevelSelectController missing; will force-rebind controllers directly");
                    }
                }
            }

            var usedHumanControllers = new HashSet<Controller>();
            MainMenuControl menu = FindObjectOfType<MainMenuControl>();
            if (menu != null && !menu.Starting)
            {
                Controller firstController = null;
                if (IsHumanPlayer(1))
                {
                    firstController = PickHumanController(usedHumanControllers);
                    Plugin.Log.LogInfo("[arena] boot: seat 1 human controller=" + (firstController != null ? firstController.GetType().Name : "fallback-bot"));
                }
                if (firstController == null)
                {
                    if (menuBot == null)
                    {
                        var go = new GameObject("AIArenaMenuBot");
                        DontDestroyOnLoad(go);
                        menuBot = go.AddComponent<BotController>();
                    }
                    firstController = menuBot;
                }
                menu.JoinControllerToMainMenu(firstController, true);
                for (int i = 0; i < 30; i++) yield return null;
                TabletMainMenuHome home = FindObjectOfType<TabletMainMenuHome>();
                if (home != null)
                {
                    FieldInfo mc = typeof(TabletMainMenuHome).GetField("mainMenuControl", Flags);
                    if (mc != null && mc.GetValue(home) == null) mc.SetValue(home, menu);
                    home.OnClickStartGame(null);
                    Plugin.Log.LogInfo("[arena] boot: clicked local play");
                }
                else Plugin.Log.LogWarning("[arena] boot: no main menu home");
            }

            float wait = 0f;
            while (wait < 30f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "TreeHouseLobby")
            {
                wait += Time.unscaledDeltaTime;
                yield return null;
            }
            Plugin.Log.LogInfo("[arena] boot: now " + UnityEngine.SceneManagement.SceneManager.GetActiveScene().name);
            float playersWait = 0f;
            while (playersWait < 15f && PlayerManager.GetInstance().NumPlayers < 1)
            {
                playersWait += Time.unscaledDeltaTime;
                yield return null;
            }
            for (int i = 1; i <= PlayerManager.GetInstance().NumPlayers; i++)
            {
                Player existing = PlayerManager.GetInstance().GetPlayer(i);
                if (existing != null && existing.UseController != null && !(existing.UseController is BotController))
                    usedHumanControllers.Add(existing.UseController);
            }
            yield return FillRoster(targetPlayers, usedHumanControllers);
            float lobbyWait = 0f;
            while (lobbyWait < 12f)
            {
                int ready = 0;
                for (int i = 1; i <= targetPlayers; i++)
                {
                    Player p = PlayerManager.GetInstance().GetPlayer(i);
                    if (p != null && p.AssociatedLobbyPlayer != null) ready++;
                }
                if (PlayerManager.GetInstance().NumPlayers >= targetPlayers && ready >= targetPlayers) break;
                if (PlayerManager.GetInstance().NumPlayers < targetPlayers)
                    yield return FillRoster(targetPlayers, usedHumanControllers);
                lobbyWait += Time.unscaledDeltaTime;
                yield return null;
            }
            Plugin.Log.LogInfo("[arena] boot: local players " + PlayerManager.GetInstance().NumPlayers + " (target=" + targetPlayers + ")");
            EnsureHumanControllersBound("lobby");
            ApplySimultaneousGameSettings();
            int picked = 0;
            float pickWait = 0f;
            while (pickWait < 6f && picked < targetPlayers)
            {
                picked = PickFreeCharacters(targetPlayers);
                pickWait += 0.5f;
                yield return new WaitForSecondsRealtime(0.5f);
            }
            Plugin.Log.LogInfo("[arena] boot: picked " + picked);
            yield return new WaitForSecondsRealtime(1f);
            LevelSelectController lsc = FindObjectOfType<LevelSelectController>();
            GameState.LevelName want = GameState.LevelName.FARM;
            try { want = (GameState.LevelName)Enum.Parse(typeof(GameState.LevelName), wantLevel, true); }
            catch (Exception) { want = GameState.LevelName.FARM; }
            LevelPortal farm = null;
            LevelPortal farmPortal = null;
            foreach (LevelPortal portal in FindObjectsOfType<LevelPortal>())
            {
                if (portal == null || portal is CustomLevelPortal) continue;
                if (portal.TargetLevel == GameState.LevelName.FARM) farmPortal = portal;
                if (portal.TargetLevel == want) { farm = portal; break; }
            }
            if (farm == null) farm = farmPortal;
            if (lsc != null && farm != null)
            {
                // Re-apply after TreeHouseLobby.setupLobby() finishes so memorized lobby presets never reset maxScore back to 250.
                ApplySimultaneousGameSettings();
                Plugin.Log.LogInfo("[arena] boot: launch " + farm.TargetLevel);
                Time.timeScale = 1f;
                SuppressSplashUntil = Time.realtimeSinceStartup + 45f;
                try { lsc.LaunchLevel(farm); }
                catch (Exception ex) { Plugin.Log.LogError("[arena] launch " + ex); }
                float load = 0f;
                bool fallback = false;
                while (load < 25f && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name == "TreeHouseLobby")
                {
                    Time.timeScale = 1f;
                    if (!fallback && load > 12f && LobbyManager.instance != null)
                    {
                        fallback = true;
                        Plugin.Log.LogInfo("[arena] boot: scene change fallback");
                        try { LobbyManager.instance.ServerChangeScene(GameState.GetLevelSceneName(GameState.LevelName.FARM)); }
                        catch (Exception ex) { Plugin.Log.LogError("[arena] fallback " + ex.Message); }
                    }
                    load += Time.unscaledDeltaTime;
                    yield return null;
                }
            }
            else Plugin.Log.LogWarning("[arena] boot: cannot launch lsc=" + (lsc != null) + " farm=" + (farm != null));
            bootRunning = false;
            IsBooting = false;
        }

        private static int PickFreeCharacters(int wanted)
        {
            var free = new List<Character>();
            foreach (LobbyStartPoint point in UnityEngine.Object.FindObjectsOfType<LobbyStartPoint>())
            {
                Character c = point.GetComponentInChildren<Character>();
                if (c != null && !c.Picked) free.Add(c);
            }
            int already = 0;
            for (int i = 1; i <= Mathf.Clamp(wanted, 1, 4); i++)
            {
                Player p = PlayerManager.GetInstance().GetPlayer(i);
                if (p == null || p.AssociatedLobbyPlayer == null) continue;
                if (p.AssociatedLobbyPlayer.PickedAnimal != Character.Animals.NONE)
                {
                    already++;
                    continue;
                }
                if (already >= wanted || free.Count == 0) break;
                string animal = (Roster != null && i - 1 < Roster.Length) ? Roster[i - 1] : "";
                Character chosen = null;
                if (!string.IsNullOrEmpty(animal))
                {
                    for (int f = 0; f < free.Count; f++)
                    {
                        if (string.Equals(free[f].CharacterSprite.ToString(), animal, StringComparison.OrdinalIgnoreCase))
                        {
                            chosen = free[f];
                            free.RemoveAt(f);
                            break;
                        }
                    }
                }
                if (chosen == null)
                {
                    chosen = free[0];
                    free.RemoveAt(0);
                }
                if (p.AssociatedLobbyPlayer.RequestPickCharacter(chosen))
                {
                    Plugin.Log.LogInfo("[arena] boot: p" + i + " picks " + chosen.CharacterSprite);
                    already++;
                }
            }
            return already;
        }

        private static readonly FieldInfo LockedInputFieldStatic =
            typeof(Controller).GetField("lockedInputField", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public);

        internal static bool IsPhysicalHumanController(Controller c)
        {
            return c != null && !(c is BotController);
        }

        internal static void ReleaseStaleLockedInputField()
        {
            try
            {
                if (HudPanel.Open) return;
                if (!Controller.InputFieldIsActive) return;
                var field = LockedInputFieldStatic?.GetValue(null) as UnityEngine.UI.InputField;
                if (field == null || !field.gameObject.activeInHierarchy || !field.isFocused)
                {
                    Controller.UnlockInputField();
                    if (Controller.InputFieldIsActive && LockedInputFieldStatic != null)
                        LockedInputFieldStatic.SetValue(null, null);
                    Plugin.Log.LogInfo("[arena] cleared stale Controller.lockedInputField so keyboard/mouse input stays responsive");
                }
            }
            catch (Exception) { }
        }

        private static bool EnsureReceiverAttached(Controller ctrl, InputReceiver receiver)
        {
            if (ctrl == null || receiver == null) return false;
            var all = ctrl.GetAllReceivers();
            if (all == null || !all.Contains(receiver))
            {
                ctrl.AddReceiver(receiver);
                return true;
            }
            return false;
        }

        internal static void EnsureHumanControllersBound(string context)
        {
            try
            {
                PlayerManager pm = PlayerManager.GetInstance();
                if (pm == null || pm.NumPlayers < 1) return;
                var usedHumans = new HashSet<Controller>();
                for (int i = 1; i <= pm.NumPlayers; i++)
                {
                    Player p = pm.GetPlayer(i);
                    if (p != null && IsHumanPlayer(i) && IsPhysicalHumanController(p.UseController))
                        usedHumans.Add(p.UseController);
                }

                PartyPickCursor[] pickCursors = (context == "level_start" || context == "phase_guard")
                    ? UnityEngine.Object.FindObjectsOfType<PartyPickCursor>()
                    : null;

                for (int i = 1; i <= pm.NumPlayers; i++)
                {
                    Player p = pm.GetPlayer(i);
                    if (p == null) continue;
                    GamePlayer gp = GameApi.FindPlayer(i);
                    if (IsHumanPlayer(i))
                    {
                        Controller ctrl = p.UseController;
                        bool rebound = false;
                        if (!IsPhysicalHumanController(ctrl))
                        {
                            Controller old = ctrl;
                            Controller physical = PickHumanController(usedHumans);
                            if (physical != null)
                            {
                                if (old != null)
                                {
                                    try { old.RemovePlayer(i); } catch (Exception) { }
                                }
                                physical.Connect();
                                physical.AddPlayer(i);
                                p.UseController = physical;
                                ctrl = physical;
                                rebound = true;
                            }
                            else if (context != "phase_guard")
                            {
                                Plugin.Log.LogWarning("[arena] seat " + i + " human controller missing in " + context + " (no physical controller available)");
                            }
                        }

                        if (IsPhysicalHumanController(ctrl))
                        {
                            if (!ctrl.Connected) ctrl.Connect();
                            if (!ctrl.ControlsPlayer(i)) ctrl.AddPlayer(i);
                            EnsureReceiverAttached(ctrl, p.PlayerCharacter);
                            bool newPlayerCur = EnsureReceiverAttached(ctrl, p.PlayerCursor);
                            if (p.PlayerCursor != null && (rebound || newPlayerCur))
                            {
                                try { p.PlayerCursor.SetLocalController(ctrl); } catch (Exception) { }
                            }
                            if (gp != null)
                            {
                                EnsureReceiverAttached(ctrl, gp.CharacterInstance);
                                bool newGpCur = EnsureReceiverAttached(ctrl, gp.CursorInstance);
                                if (gp.CursorInstance != null && (rebound || newGpCur))
                                {
                                    try { gp.CursorInstance.SetLocalController(ctrl); } catch (Exception) { }
                                }
                            }
                            if (pickCursors != null)
                            {
                                foreach (PartyPickCursor ppc in pickCursors)
                                {
                                    if (ppc == null || ppc.AssociatedGamePlayer == null || ppc.AssociatedGamePlayer.networkNumber != i) continue;
                                    bool newPpc = EnsureReceiverAttached(ctrl, ppc);
                                    if (rebound || newPpc)
                                    {
                                        try { ppc.SetLocalController(ctrl); } catch (Exception) { }
                                    }
                                }
                            }
                            if (rebound || context == "lobby" || context == "level_start")
                            {
                                int recCount = ctrl.GetAllReceivers()?.Count ?? 0;
                                Plugin.Log.LogInfo("[arena] seat " + i + " human controller=" + ctrl.GetType().Name
                                    + " context=" + context
                                    + " rebound=" + rebound
                                    + " connected=" + ctrl.Connected
                                    + " controls=" + ctrl.ControlsPlayer(i)
                                    + " receivers=" + recCount);
                            }
                        }
                    }
                    else if (IsPhysicalHumanController(p.UseController))
                    {
                        // Never leave keyboard/gamepad bound to an AI seat after switching back from human co-play.
                        Controller old = p.UseController;
                        try { old.RemovePlayer(i); } catch (Exception) { }
                        var go = new GameObject("AIArenaReboundBot" + i);
                        DontDestroyOnLoad(go);
                        BotController bot = go.AddComponent<BotController>();
                        bot.Connect();
                        bot.AddPlayer(i);
                        p.UseController = bot;
                        Plugin.Log.LogInfo("[arena] seat " + i + " AI controller rebound from " + old.GetType().Name + " -> BotController (" + context + ")");
                    }
                }
                ReleaseStaleLockedInputField();
                if (HasHumanPlayer && !HudPanel.Open && UnityEngine.Cursor.lockState != CursorLockMode.None)
                {
                    UnityEngine.Cursor.lockState = CursorLockMode.None;
                }
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[arena] EnsureHumanControllersBound(" + context + ") failed: " + ex.Message);
            }
        }

        private static bool ExistingLobbyCompatible(int targetCount)
        {
            PlayerManager pm = PlayerManager.GetInstance();
            if (pm == null || pm.NumPlayers < 1) return false;
            if (pm.NumPlayers > targetCount) return false;
            for (int i = 1; i <= pm.NumPlayers; i++)
            {
                Player p = pm.GetPlayer(i);
                if (p == null) return false;
                bool isHuman = IsPhysicalHumanController(p.UseController);
                if (isHuman != IsHumanPlayer(i)) return false;
                if (IsHumanPlayer(i) && (!p.UseController.Connected || !p.UseController.ControlsPlayer(i))) return false;
            }
            return true;
        }

        private static Controller PickHumanController(HashSet<Controller> used)
        {
            GameState gs = GameState.GetInstance();
            if (gs != null && gs.Keyboard != null && !used.Contains(gs.Keyboard))
            {
                used.Add(gs.Keyboard);
                return gs.Keyboard;
            }
            if (gs != null && gs.Controllers != null)
            {
                foreach (Controller c in gs.Controllers)
                {
                    if (c != null && !(c is BotController) && !used.Contains(c))
                    {
                        used.Add(c);
                        return c;
                    }
                }
            }
            var allCtrls = typeof(Controller).GetField("allControllers", BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public)?.GetValue(null) as IEnumerable<Controller>;
            if (allCtrls != null)
            {
                foreach (Controller c in allCtrls)
                {
                    if (c != null && !(c is BotController) && !used.Contains(c))
                    {
                        used.Add(c);
                        return c;
                    }
                }
            }
            return null;
        }

        private IEnumerator FillRoster(int targetCount, HashSet<Controller> usedHumans)
        {
            LevelSelectController lsc = FindObjectOfType<LevelSelectController>();
            if (lsc == null) yield break;
            MethodInfo add = typeof(LevelSelectController).GetMethod("AddLocalPlayer", Flags);
            if (add == null) yield break;
            PlayerManager pm = PlayerManager.GetInstance();
            while (pm.NumPlayers < targetCount)
            {
                int slot = pm.NumPlayers + 1;
                Controller ctrl = null;
                if (IsHumanPlayer(slot))
                {
                    ctrl = PickHumanController(usedHumans);
                    if (ctrl == null) Plugin.Log.LogWarning("[arena] boot: no extra physical controller for human seat " + slot + ", falling back to BotController");
                }
                if (ctrl == null)
                {
                    var go = new GameObject("AIArenaBot" + slot);
                    DontDestroyOnLoad(go);
                    ctrl = go.AddComponent<BotController>();
                }
                int before = pm.NumPlayers;
                try
                {
                    add.Invoke(lsc, new object[] { ctrl });
                }
                catch (Exception ex)
                {
                    Plugin.Log.LogError("[arena] boot: AddLocalPlayer failed for seat " + slot + ": " + (ex.InnerException ?? ex).Message);
                    yield break;
                }
                float wait = 0f;
                while (pm.NumPlayers <= before && wait < 2.5f)
                {
                    wait += Time.unscaledDeltaTime;
                    yield return null;
                }
            }
        }

        private static void ApplySimultaneousGameSettings()
        {
            if (!SimultaneousMode) return;
            try
            {
                GameSettings settings = GameSettings.GetInstance();
                if (settings == null) return;
                // In UCH native Party Mode, 1 full goal = 50 internal points (First=+10, Trap=+20, Solo=+40)
                // and GameSettings.GetPointLimitValueString divides maxScore by 50.
                // Arena reports scaled scores (raw / 10: Goal=5, First=+1, Trap=+2, Solo=+4), so
                // DesiredWinScore=15 maps to 150 internal units (3 goals). Floor at 150 so Round 1 never
                // prematurely triggers SUDDENDEATH/END.
                int internalMaxScore = Mathf.Max(150, Mathf.Clamp(DesiredWinScore, 1, 100) * 10);
                FieldInfo maxMaxScoreField = typeof(GameSettings).GetField("maxMaxScore", Flags);
                if (maxMaxScoreField != null && maxMaxScoreField.GetValue(settings) is int curMaxMax && curMaxMax < internalMaxScore)
                    maxMaxScoreField.SetValue(settings, internalMaxScore);
                FieldInfo maxScoreField = typeof(GameSettings).GetField("maxScore", Flags);
                if (maxScoreField != null) maxScoreField.SetValue(settings, internalMaxScore);
                FieldInfo maxRoundsField = typeof(GameSettings).GetField("maxRounds", Flags);
                if (maxRoundsField != null) maxRoundsField.SetValue(settings, 20);
                Plugin.Log.LogInfo("[arena] simultaneous rules: maxScore=" + internalMaxScore + " (arena winScore=" + DesiredWinScore + "), maxRounds=20");
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[arena] ApplySimultaneousGameSettings: " + ex.Message);
            }
        }
    }

    internal class RoundStat
    {
        public int player;
        public int attempts;
        public string result;
        public float time;
        public string cause;
        public bool goal;
    }

#pragma warning disable CS0649
    [Serializable]
    internal class AttemptScript
    {
        public int player;
        public float timeout;
        public float speed;
        public bool commit;
        public bool resume;
        public bool mark;
        public int markLanding;
        public InputStep[] steps;
    }

    [Serializable]
    internal class InputStep
    {
        public float t;
        public int left;
        public int right;
        public int up;
        public int down;
        public int jump;
        public int sprint;
        public int mask;
    }
#pragma warning restore CS0649

    internal class HeldButtons
    {
        public float left;
        public float right;
        public float up;
        public float down;
        public bool jump;
        public bool sprint;
    }

    [HarmonyPatch(typeof(ScoreKeeper), "AwardPoint")]
    internal static class ArenaScorePatch
    {
        private static bool Prefix()
        {
            return !Arena.SuppressScore;
        }
    }

    /// <summary>
    /// Feed the party box the arena's real round results. Every scripted attempt
    /// rolls the level back, which clears Character.LastDeath, so the native
    /// "nobody won" streak saw a loss even after a goal. Rewrite LastDeath just
    /// for the box generation, then restore it afterwards.
    /// </summary>
    [HarmonyPatch(typeof(VersusControl), "SetupPartyBoxForRound")]
    internal static class ArenaBoxTruthPatch
    {
        private static readonly FieldInfo SecondBox = typeof(VersusControl).GetField("IsSecondBox", BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Public);
        private static readonly Dictionary<Character, string> Saved = new Dictionary<Character, string>();

        private static void Prefix(VersusControl __instance, bool doChoosePieces)
        {
            Saved.Clear();
            if (!Arena.SessionActive || Arena.SimultaneousMode || !doChoosePieces || Arena.CompletedRounds < 1) return;
            if (SecondBox != null && SecondBox.GetValue(__instance) is bool second && second) return;
            foreach (GamePlayer gp in GameApi.GetPlayers(__instance))
            {
                Character ch = gp != null ? gp.CharacterInstance : null;
                if (ch == null) continue;
                string outcome;
                if (!Arena.LastRoundDeath.TryGetValue(gp.networkNumber, out outcome)) continue;
                Saved[ch] = ch.LastDeath;
                ch.LastDeath = outcome;
            }
        }

        private static void Postfix()
        {
            foreach (var item in Saved) if (item.Key != null) item.Key.LastDeath = item.Value;
            Saved.Clear();
        }
    }

    /// <summary>
    /// Guarantee demolition bombs after N consecutive rounds with no goal
    /// (configurable, default 1). The native rule only forces bombs at a
    /// loseStreak of 3, which a short arena match never reaches.
    /// </summary>
    [HarmonyPatch(typeof(PartyBox), "GenerateAdditionalPieces")]
    internal static class ArenaBombPatch
    {
        private static readonly FieldInfo SecondBox = typeof(VersusControl).GetField("IsSecondBox", BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Public);

        private static void Prefix(ref int forcedBombs)
        {
            if (!Arena.SessionActive || Arena.BombStreakThreshold < 1) return;
            if (Arena.NoGoalStreak < Arena.BombStreakThreshold) return;
            var vc = GameApi.CurrentGame() as VersusControl;
            if (vc == null) return;
            if (SecondBox != null && SecondBox.GetValue(vc) is bool second && second) return;
            if (forcedBombs < Arena.BombCount)
            {
                Plugin.Log.LogInfo("[arena] 连续 " + Arena.NoGoalStreak + " 轮无人到旗，本箱保底炸弹 " + Arena.BombCount);
                forcedBombs = Arena.BombCount;
            }
        }
    }

    [HarmonyPatch(typeof(VersusControl), "OnRunTimerLimitReached")]
    internal static class ArenaTimerPatch
    {
        private static bool Prefix()
        {
            return !Arena.Armed && !Arena.SimWaitingForPlan;
        }
    }

    [HarmonyPatch(typeof(VersusControl), "ToSuddenDeath")]
    internal static class ArenaSuddenDeathPatch
    {
        private static bool Prefix()
        {
            if (!Arena.Armed && !Arena.SimWaitingForPlan) return true;
            Plugin.Log.LogInfo("[arena] blocked sudden death while the arena is paused/running");
            return false;
        }
    }
}
