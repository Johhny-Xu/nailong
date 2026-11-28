using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Text;
using BepInEx;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Appends every game event as one JSON line to aiarena_events.jsonl
    /// and keeps a ring buffer of recent events for the /events endpoint.
    /// This is the raw match timeline the AI orchestrator consumes.
    /// </summary>
    internal static class EventLog
    {
        private static string path;
        private static readonly object writeLock = new object();
        private static readonly Queue<string> recent = new Queue<string>();
        private const int RecentCap = 500;

        // High-frequency noise that would drown the useful timeline.
        private static readonly HashSet<string> filteredTypes = new HashSet<string>
        {
            "NetworkMessageReceivedEvent"
        };

        public static void Init()
        {
            path = Path.Combine(Paths.GameRootPath, "aiarena_events.jsonl");
            try
            {
                File.WriteAllText(path, "");
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[AIArena] cannot reset event log: " + ex.Message);
            }
        }

        public static void Write(GameEvent.GameEvent e)
        {
            if (e == null || filteredTypes.Contains(e.GetType().Name)) return;
            try
            {
                var sb = new StringBuilder(256);
                sb.Append("{\"t\":").Append(Time.realtimeSinceStartup.ToString("F2"));
                sb.Append(",\"event\":\"").Append(e.GetType().Name).Append("\"");
                AppendFields(e, sb);
                sb.Append('}');
                string line = sb.ToString();
                lock (writeLock)
                {
                    File.AppendAllText(path, line + "\n");
                    recent.Enqueue(line);
                    while (recent.Count > RecentCap) recent.Dequeue();
                }
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[AIArena] event log failed for " + e.GetType().Name + ": " + ex.Message);
            }
        }

        public static string RecentAsJson(int max)
        {
            lock (writeLock)
            {
                var arr = recent.ToArray();
                int start = Math.Max(0, arr.Length - max);
                var sb = new StringBuilder("[");
                for (int i = start; i < arr.Length; i++)
                {
                    if (i > start) sb.Append(',');
                    sb.Append(arr[i]);
                }
                sb.Append(']');
                return sb.ToString();
            }
        }

        private static void AppendFields(object obj, StringBuilder sb)
        {
            foreach (FieldInfo f in obj.GetType().GetFields(BindingFlags.Public | BindingFlags.Instance))
            {
                object v;
                try
                {
                    v = f.GetValue(obj);
                }
                catch
                {
                    continue;
                }
                sb.Append(",\"").Append(f.Name).Append("\":");
                AppendValue(v, sb);
            }
        }

        private static void AppendValue(object v, StringBuilder sb)
        {
            if (v == null)
            {
                sb.Append("null");
                return;
            }
            switch (v)
            {
                case string s:
                    sb.Append('\"').Append(Escape(s)).Append('\"');
                    return;
                case bool b:
                    sb.Append(b ? "true" : "false");
                    return;
                case Enum en:
                    sb.Append('\"').Append(en).Append('\"');
                    return;
                case Vector3 vec:
                    sb.Append('[').Append(vec.x.ToString("F2")).Append(',').Append(vec.y.ToString("F2")).Append(']');
                    return;
                case Player p:
                    sb.Append(p.Number);
                    return;
                case GamePlayer gp:
                    sb.Append(gp.networkNumber);
                    return;
                case Character c:
                    sb.Append('\"').Append(Escape(c.name)).Append('\"');
                    return;
                case Placeable pl:
                    sb.Append("{\"name\":\"").Append(Escape(pl.Name)).Append("\",\"pos\":[")
                      .Append(pl.transform.position.x.ToString("F2")).Append(',')
                      .Append(pl.transform.position.y.ToString("F2")).Append("]}");
                    return;
            }
            Type t = v.GetType();
            if (t.IsPrimitive || v is float || v is double || v is decimal)
            {
                sb.Append(Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture));
                return;
            }
            sb.Append('\"').Append(Escape(v.ToString())).Append('\"');
        }

        private static string Escape(string s)
        {
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "");
        }
    }
}
