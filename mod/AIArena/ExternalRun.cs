using System;
using System.Globalization;
using System.Text;
using UnityEngine;

namespace AIArena
{
    // Experimental input source. Arena still owns the single attempt, clock,
    // terminal conditions and rollback. HTTP never touches a Character off-thread.
    internal sealed class ExternalRun
    {
        internal static ExternalRun Current;
        internal readonly string Id = Guid.NewGuid().ToString("N");
        internal int Player, Sequence;
        internal bool Waiting, Finished, Cancelled, Paused;
        internal float Deadline, WaitSeconds, NextAt;
        float pauseAt;
        internal bool CanWait => Paused || Time.realtimeSinceStartup < Deadline;
        internal string Error = "", Result = "null", Observation = "{}";
        InputStep queued;
        float queuedDuration;
        string accepted = "";
        readonly StringBuilder executed = new StringBuilder();
        internal int Decisions;

        internal static string Start(string json)
        {
            if (Current != null && !Current.Finished) return GameApi.Error("实验控制已经运行");
            if (Arena.Instance == null || !Arena.SessionActive || !Arena.Armed) return GameApi.Error("请先进入 AI 跑图阶段");
            StartRequest request;
            try { request = JsonUtility.FromJson<StartRequest>(json); }
            catch (Exception) { return GameApi.Error("实验控制请求无效"); }
            if (request == null || request.player < 1 || request.player > 4 || !Finite(request.timeout) || request.timeout < .1f || request.timeout > 45 || !Finite(request.waitSeconds) || request.waitSeconds < 1 || request.waitSeconds > 120)
                return GameApi.Error("选手或时间参数无效");
            var run = new ExternalRun { Player = request.player, WaitSeconds = request.waitSeconds };
            Current = run;
            var ci = CultureInfo.InvariantCulture;
            string script = "{\"player\":" + request.player + ",\"timeout\":" + request.timeout.ToString(ci) + ",\"steps\":[{\"t\":0,\"left\":0,\"right\":0,\"jump\":0,\"sprint\":0}]}";
            Arena.Instance.StartAttempt(script, reply => { run.Result = reply; run.Finished = true; run.Waiting = false; }, run);
            return run.Status();
        }

        internal void Observe(float t, Character ch, Vector2 velocity, HeldButtons held)
        {
            Sequence++; Waiting = true; queued = null; accepted = "";
            Deadline = Time.realtimeSinceStartup + WaitSeconds;
            if (Paused) pauseAt = Time.realtimeSinceStartup;
            var ci = CultureInfo.InvariantCulture;
            var p = ch.transform.position;
            Observation = "{\"t\":" + t.ToString("F4", ci) + ",\"position\":[" + p.x.ToString("F4", ci) + "," + p.y.ToString("F4", ci)
                + "],\"velocity\":[" + velocity.x.ToString("F4", ci) + "," + velocity.y.ToString("F4", ci)
                + "],\"onGround\":" + (ch.OnGround ? "true" : "false") + ",\"jumpHeld\":" + (held.jump ? "true" : "false") + "}";
        }

        internal InputStep Take(float t)
        {
            if (queued == null) return null;
            InputStep step = queued; queued = null; Waiting = false;
            step.t = t; NextAt = t + queuedDuration;
            if (Decisions++ > 0) executed.Append(',');
            executed.Append("{\"t\":").Append(t.ToString("R", CultureInfo.InvariantCulture))
                .Append(",\"left\":").Append(step.left).Append(",\"right\":").Append(step.right)
                .Append(",\"up\":0,\"down\":0,\"jump\":").Append(step.jump).Append(",\"sprint\":").Append(step.sprint).Append('}');
            return step;
        }

        internal string Audit() => "{\"source\":\"external\",\"decisions\":" + Decisions + ",\"steps\":[" + executed + "]}";

        internal static string Submit(string json)
        {
            Command request;
            try { request = JsonUtility.FromJson<Command>(json); }
            catch (Exception) { return GameApi.Error("动作请求无效"); }
            var run = Current;
            if (request == null || run == null || request.session != run.Id) return GameApi.Error("实验会话已失效");
            if (run.Finished || run.Cancelled || !run.Waiting || request.sequence != run.Sequence || (!run.Paused && Time.realtimeSinceStartup >= run.Deadline)) return GameApi.Error("观察已过期，请重新读取");
            if (run.Paused) return GameApi.Error("实验控制已暂停，请继续后提交动作");
            if (!Finite(request.duration) || request.duration < .08f || request.duration > .5f) return GameApi.Error("短动作时长须为 0.08 到 0.5 秒");
            InputStep step = Decode(request.action);
            if (step == null) return GameApi.Error("动作不在当前动作库中");
            string signature = request.action + ":" + request.duration.ToString("R", CultureInfo.InvariantCulture);
            if (run.accepted.Length > 0)
                return run.accepted == signature ? run.Status() : GameApi.Error("这次观察已有动作，不可覆盖");
            run.accepted = signature; run.queued = step; run.queuedDuration = request.duration;
            return run.Status();
        }

        internal static InputStep Decode(string action)
        {
            switch (action)
            {
                case "neutral": return new InputStep { mask = 63 };
                case "right_walk": return new InputStep { right = 1, mask = 63 };
                case "left_walk": return new InputStep { left = 1, mask = 63 };
                case "right_run": return new InputStep { right = 1, sprint = 1, mask = 63 };
                case "left_run": return new InputStep { left = 1, sprint = 1, mask = 63 };
                case "right_jump": return new InputStep { right = 1, jump = 1, sprint = 1, mask = 63 };
                case "left_jump": return new InputStep { left = 1, jump = 1, sprint = 1, mask = 63 };
                case "jump": return new InputStep { jump = 1, mask = 63 };
                default: return null;
            }
        }

        internal string Status()
        {
            return "{\"ok\":true,\"version\":1,\"session\":\"" + Id + "\",\"player\":" + Player + ",\"sequence\":" + Sequence
                + ",\"waiting\":" + (Waiting ? "true" : "false") + ",\"finished\":" + (Finished ? "true" : "false")
                + ",\"paused\":" + (Paused ? "true" : "false") + ",\"pauseSupported\":true"
                + ",\"accepted\":" + (accepted.Length > 0 ? "true" : "false") + ",\"observation\":" + Observation + ",\"result\":" + Result + "}";
        }

        internal static string Read(string session)
        {
            if (Current == null) return "{\"ok\":true,\"version\":1,\"available\":true,\"active\":false,\"pauseSupported\":true}";
            if (!string.IsNullOrEmpty(session) && session != Current.Id) return GameApi.Error("实验会话已失效");
            return Current.Status();
        }

        internal static string Cancel(string session)
        {
            if (Current == null || session != Current.Id) return GameApi.Error("实验会话已失效");
            Current.Cancelled = true; Current.Error = "实验控制已取消";
            return Current.Status();
        }

        internal static string Pause(string session, bool paused)
        {
            var run = Current;
            if (run == null || session != run.Id || run.Finished || run.Cancelled) return GameApi.Error("实验会话已失效");
            if (run.Paused == paused) return run.Status();
            float now = Time.realtimeSinceStartup;
            if (paused)
            {
                if (run.Waiting && now >= run.Deadline) return GameApi.Error("观察已过期，不能延长已超时的会话");
                run.pauseAt = now;
            }
            else if (run.Waiting) run.Deadline += Mathf.Max(0, now - run.pauseAt);
            run.Paused = paused;
            return run.Status();
        }

        internal static void Leave()
        {
            if (Current == null) return;
            Current.Cancelled = Current.Finished = true; Current.Waiting = false;
            Current.Result = GameApi.Error("实验控制已退出");
        }

        static bool Finite(float n) => !float.IsNaN(n) && !float.IsInfinity(n);
#pragma warning disable CS0649 // Populated by Unity's JSON serializer.
        [Serializable] class StartRequest { public int player; public float timeout = 12; public float waitSeconds = 15; }
        [Serializable] class Command { public string session; public int sequence; public string action; public float duration; }
#pragma warning restore CS0649
    }
}
