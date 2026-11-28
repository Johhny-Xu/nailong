using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Globalization;
using HarmonyLib;
using UnityEngine;

namespace AIArena
{
    // Explicitly armed for the arena; ordinary games keep their native random boxes.
    internal static class ReplayBoxes
    {
        [Serializable] internal sealed class Item { public string prefab; public Vector3 position, scale; }
        [Serializable] internal sealed class Box { public Item[] items; public UnityEngine.Random.State before, after; }
        [Serializable] internal sealed class Session { public string mode = "off"; public Box[] boxes = Array.Empty<Box>(); }
        static readonly FieldInfo[] RandomFields = typeof(UnityEngine.Random.State).GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic).OrderBy(f => f.Name).ToArray();
        static string StateJson(UnityEngine.Random.State state) => "{" + string.Join(",", RandomFields.Select(f => "\"" + f.Name + "\":" + Convert.ToString(f.GetValue(state), CultureInfo.InvariantCulture))) + "}";
        static UnityEngine.Random.State ReadState(string json)
        {
            object state = new UnityEngine.Random.State();
            foreach (var field in RandomFields)
            {
                string value = UiJson.Pick(json, field.Name);
                if (value.Length == 0) throw new ArgumentException("回放随机状态缺少字段：" + field.Name);
                field.SetValue(state, Convert.ChangeType(value, field.FieldType, CultureInfo.InvariantCulture));
            }
            return (UnityEngine.Random.State)state;
        }
        static readonly FieldInfo Pieces = AccessTools.Field(typeof(PartyBox), "pieces");
        static readonly List<Box> captured = new List<Box>();
        static Session session = new Session();
        static int index;
        static string error = "";
        internal static string Configure(string json)
        {
            var next = new Session { mode = UiJson.Pick(json, "mode") };
            if (next.mode == "play") next.boxes = UiJson.Array(UiJson.Member(json, "boxes")).Select(raw => new Box {
                before = ReadState(UiJson.Member(raw, "before")), after = ReadState(UiJson.Member(raw, "after")),
                items = UiJson.Array(UiJson.Member(raw, "items")).Select(item => JsonUtility.FromJson<Item>(item)).ToArray() }).ToArray();
            if (next == null || (next.mode != "record" && next.mode != "play" && next.mode != "off")) return GameApi.Error("回放模式无效");
            if (next.mode == "play" && (next.boxes == null || next.boxes.Length == 0)) return GameApi.Error("回放缺少道具箱记录");
            session = next; index = 0; error = ""; captured.Clear(); return Info();
        }
        internal static string Info() => "{\"ok\":" + (error.Length == 0 ? "true" : "false") + ",\"mode\":\"" + session.mode
            + "\",\"error\":\"" + HudPanel.Escape(error) + "\",\"consumed\":" + index + ",\"boxes\":["
            + string.Join(",", captured.Select(box => "{\"before\":" + StateJson(box.before) + ",\"after\":" + StateJson(box.after)
                + ",\"items\":[" + string.Join(",", box.items.Select(item => JsonUtility.ToJson(item))) + "]}")) + "]}";
        internal static void Before(ref int amount, ref List<Placeable> forceBlocks, out UnityEngine.Random.State state)
        {
            state = UnityEngine.Random.state;
            if (!Arena.SessionActive || session.mode != "play") return;
            if (index >= session.boxes.Length) { error = "回放出现未记录的道具箱"; return; }
            var saved = session.boxes[index]; var forced = new List<Placeable>();
            foreach (var item in saved.items)
            {
                var prefab = PlaceableMetadataList.Instance.allBlockPrefabs.FirstOrDefault(p => p.name == item.prefab);
                if (prefab == null) { error = "缺少回放道具：" + item.prefab; return; }
                forced.Add(prefab.GetComponent<Placeable>());
            }
            forceBlocks = forced; amount = forced.Count; UnityEngine.Random.state = saved.before;
        }
        internal static void After(PartyBox box, UnityEngine.Random.State before)
        {
            if (!Arena.SessionActive || session.mode == "off") return;
            var pieces = Pieces.GetValue(box) as List<PickableBlock>;
            if (pieces == null) { error = "无法读取原版道具箱"; return; }
            if (session.mode == "play")
            {
                if (error.Length > 0 || index >= session.boxes.Length) return;
                var saved = session.boxes[index]; var unused = new List<PickableBlock>(pieces); var ordered = new List<PickableBlock>();
                foreach (var item in saved.items)
                {
                    var p = unused.FirstOrDefault(b => b.placeablePrefab.name == item.prefab);
                    if (p == null) { error = "道具箱与回放不一致：" + item.prefab; return; }
                    unused.Remove(p); ordered.Add(p); p.transform.localPosition = item.position; p.NetworkStartPosition = item.position; p.transform.localScale = item.scale;
                }
                if (unused.Count > 0) { error = "回放出现额外道具"; return; }
                pieces.Clear(); pieces.AddRange(ordered); UnityEngine.Random.state = saved.after;
            }
            captured.Add(new Box { before = before, after = UnityEngine.Random.state, items = pieces.Select(p => new Item {
                prefab = p.placeablePrefab.name, position = p.transform.localPosition, scale = p.transform.localScale }).ToArray() }); index++;
        }
    }
    [HarmonyPatch(typeof(PartyBox), "ChoosePieces")]
    internal static class ReplayBoxPatch
    {
        static void Prefix(ref int amount, ref List<Placeable> forceBlocks, out UnityEngine.Random.State __state) => ReplayBoxes.Before(ref amount, ref forceBlocks, out __state);
        static void Postfix(PartyBox __instance, UnityEngine.Random.State __state) => ReplayBoxes.After(__instance, __state);
    }
}
