using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text;
using HarmonyLib;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>Presentation only: animate Arena awards with the original scoreboard and score pieces.</summary>
    internal sealed class NativeScoreboard : MonoBehaviour
    {
        const BindingFlags Fields = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
        static readonly FieldInfo BoardField = typeof(VersusControl).GetField("graphScoreBoardInstance", Fields);
        static readonly FieldInfo LinesField = typeof(GraphScoreBoard).GetField("scorelineRelation", Fields);
        static readonly FieldInfo VisibleField = typeof(BaseScoreboard).GetField("actuallyVisible", Fields);
        static readonly FieldInfo HiddenField = typeof(BaseScoreboard).GetField("actuallyHidden", Fields);
        static readonly FieldInfo PiecesField = typeof(ScoreLine).GetField("scorePieces", Fields);
        static NativeScoreboard instance;
        GraphScoreBoard board;
        Coroutine playback;
        IEnumerator activeRoutine;
        readonly HashSet<string> shown = new HashSet<string>();
        readonly Dictionary<int, int> totals = new Dictionary<int, int>();
        readonly Dictionary<int, Vector3> starts = new Dictionary<int, Vector3>();
        readonly Dictionary<Animator, AnimatorUpdateMode> animatorModes = new Dictionary<Animator, AnimatorUpdateMode>();
        string currentId = "", error = "";
        int goal;
        bool active, cancelled;
        internal static bool Active => instance != null && instance.active;

        // Set only around a synchronous native AddScorePointBlock call. No scoring APIs are called here.
        internal static GraphScoreBoard DrawingBoard;
        internal static int DrawingPoints;
        internal static bool Silent;

        sealed class Award
        {
            internal int player, points, total, rank;
            internal string name;
        }

        void Awake() { instance = this; }
        static int Number(string raw, string key) { int.TryParse(UiJson.Pick(raw, key), out int n); return n; }
        static bool Flag(FieldInfo field, object obj) => field?.GetValue(obj) is bool value && value;

        internal static string Present(string raw)
        {
            if (instance == null) return GameApi.Error("原版积分榜尚未就绪");
            var gc = GameApi.CurrentGame() as VersusControl;
            var current = gc != null ? BoardField?.GetValue(gc) as GraphScoreBoard : null;
            if (current == null || !(LinesField?.GetValue(current) is Dictionary<int, ScoreLine> lines) || lines.Count == 0)
                return GameApi.Error("当前场景没有已初始化的原版积分榜");
            if (current.TargetGoalDistanc == null || current.GridHolder == null)
                return GameApi.Error("原版积分榜缺少刻度资源");
            string id = UiJson.Pick(raw, "id");
            if (id.Length == 0) return GameApi.Error("缺少结算标识");
            if (instance.board == current && instance.shown.Contains(id)) return Status();
            if (Active) return GameApi.Error("上一轮积分榜仍在播放");
            var awards = new List<Award>();
            var players = new HashSet<int>();
            foreach (string item in UiJson.Array(UiJson.Member(raw, "players")))
            {
                var a = new Award { player = Number(item, "player"), points = Number(item, "roundScore"), total = Number(item, "score"), rank = Number(item, "rank"), name = UiJson.Pick(item, "name") };
                if (!players.Add(a.player) || !lines.ContainsKey(a.player) || a.points < 0 || a.total < a.points)
                    return GameApi.Error("积分榜选手或分数无效");
                awards.Add(a);
            }
            if (awards.Count != lines.Count) return GameApi.Error("积分榜必须包含本场全部选手");
            if (instance.board != current)
            {
                instance.board = current; instance.goal = 0; instance.shown.Clear(); instance.totals.Clear(); instance.starts.Clear();
                foreach (var pair in lines) instance.starts[pair.Key] = pair.Value.NextAttachPosition;
            }
            instance.currentId = id; instance.error = ""; instance.active = true; instance.cancelled = false; instance.shown.Add(id);
            instance.activeRoutine = instance.Play(awards, lines, Number(raw, "round"), Mathf.Max(1, Number(raw, "winScore")));
            instance.playback = instance.StartCoroutine(instance.GuardedPlay(instance.activeRoutine));
            return Status();
        }

        IEnumerator GuardedPlay(IEnumerator routine)
        {
            try
            {
                while (true)
                {
                    bool more;
                    try { more = routine.MoveNext(); }
                    catch (Exception ex)
                    {
                        error = "积分榜播放失败：" + ex.GetType().Name;
                        Plugin.Log.LogError("[scoreboard] " + ex);
                        yield break;
                    }
                    if (!more) yield break;
                    yield return routine.Current;
                }
            }
            finally { (routine as IDisposable)?.Dispose(); }
        }

        void ConfigureGrid(int target)
        {
            if (goal == target) return;
            goal = target;
            // The native holder also contains goal/extension markers used by ScoreLine.
            // Replace only the grid lines generated from these two native prefabs.
            foreach (Transform child in board.GridHolder.transform)
                if (child.name == board.SolidLinePrefab.name + "(Clone)" || child.name == board.DashedLinePrefab.name + "(Clone)") Destroy(child.gameObject);
            float distance = board.TargetGoalDistanc.transform.localPosition.x;
            board.SizeFactor = distance / target;
            int step = Mathf.Max(1, Mathf.CeilToInt(target / 10f));
            for (int points = 0; points <= target; points += points == target ? 1 : Mathf.Min(step, target - points))
            {
                bool edge = points == 0 || points == target;
                var line = Instantiate(edge ? board.SolidLinePrefab : board.DashedLinePrefab, board.GridHolder.transform, false);
                line.transform.localScale = Vector3.one * 2;
                line.transform.localPosition = new Vector3(distance * points / target, 0, 0);
                var text = line.GetComponentInChildren<Text>();
                if (text != null) { text.text = points.ToString(); text.transform.localScale = new Vector3(.5f, 1, 1); }
            }
        }

        void UnscaledAnimations()
        {
            foreach (var animator in board.GetComponentsInChildren<Animator>(true))
            {
                if (!animatorModes.ContainsKey(animator)) animatorModes.Add(animator, animator.updateMode);
                animator.updateMode = AnimatorUpdateMode.UnscaledTime;
            }
        }

        void Draw(ScoreLine line, Award award, int points, bool silent)
        {
            var type = award.rank == 1 ? PointBlock.pointBlockType.first : award.rank == 2 ? PointBlock.pointBlockType.second : award.rank == 3 ? PointBlock.pointBlockType.third : PointBlock.pointBlockType.win;
            DrawingBoard = board; DrawingPoints = points; Silent = silent;
            bool oldSkip = board.Skip;
            try { board.Skip = silent; line.AddScorePointBlock(new PointBlock(type, award.player)); }
            finally { DrawingBoard = null; Silent = false; board.Skip = oldSkip; }
            if (silent)
                foreach (var animator in line.GetComponentsInChildren<Animator>()) { animator.SetTrigger("TurnOn"); animator.Update(100); }
        }

        IEnumerator Play(List<Award> awards, Dictionary<int, ScoreLine> lines, int round, int target)
        {
            bool finished = false;
            string previousTitle = board.CustomLevelText.text;
            bool previousTitleEnabled = board.CustomLevelText.enabled;
            try
            {
                ConfigureGrid(target);
                UnscaledAnimations();
                foreach (Award a in awards)
                {
                    var line = lines[a.player];
                    line.SetHandicap(100); line.DeActivateComeback();
                    int before = a.total - a.points;
                    if (!totals.TryGetValue(a.player, out int rendered) || rendered != before)
                    {
                        foreach (var piece in line.GetComponentsInChildren<ScorePiece>(true)) Destroy(piece.gameObject);
                        (PiecesField?.GetValue(line) as List<ScorePiece>)?.Clear();
                        line.clearLastNewScorePiece(); line.NextAttachPosition = starts[a.player];
                        if (before > 0) Draw(line, a, before, true);
                        totals[a.player] = before;
                    }
                    line.UseAnimalName(a.name + "  " + before + " 分");
                }
                UnscaledAnimations();
                board.DrawingScore = true;
                board.ShowCustomLevelText("第 " + round + " 轮结算 · 尝试更少、用时更短者排名靠前");
                board.Show(0f, true);
                float deadline = Time.unscaledTime + 5;
                while (board != null && !Flag(VisibleField, board) && Time.unscaledTime < deadline) yield return null;
                if (board == null || !Flag(VisibleField, board)) { error = "原版积分榜入场动画未完成"; yield break; }
                awards.Sort((a, b) => (a.rank > 0 ? a.rank : 99).CompareTo(b.rank > 0 ? b.rank : 99));
                foreach (Award a in awards)
                {
                    if (a.points > 0)
                    {
                        Draw(lines[a.player], a, a.points, false);
                        totals[a.player] = a.total;
                        lines[a.player].UseAnimalName(a.name + "  " + a.total + " 分");
                        yield return new WaitForSecondsRealtime(.8f);
                    }
                }
                yield return new WaitForSecondsRealtime(3f);
                foreach (var line in lines.Values) line.clearLastNewScorePiece();
                board.DrawingScore = false;
                board.Hide(false, false); // No ScoreboardEvent: Arena remains responsible for advancing the round.
                deadline = Time.unscaledTime + 3;
                while (board != null && !Flag(HiddenField, board) && Time.unscaledTime < deadline) yield return null;
                finished = true;
            }
            finally
            {
                if (board != null)
                {
                    board.DrawingScore = false; board.Hide(false, false);
                    board.CustomLevelText.text = previousTitle; board.CustomLevelText.enabled = previousTitleEnabled;
                }
                foreach (var pair in animatorModes) if (pair.Key != null) pair.Key.updateMode = pair.Value;
                animatorModes.Clear(); active = false; playback = null; activeRoutine = null;
                if (!finished && !cancelled && error.Length == 0) error = "积分榜播放已中止";
            }
        }

        internal static string Dismiss()
        {
            if (instance != null && instance.playback != null)
            {
                var routine = instance.activeRoutine;
                instance.cancelled = true;
                instance.StopCoroutine(instance.playback);
                // Unity StopCoroutine does not reliably Dispose iterator finally blocks.
                (routine as IDisposable)?.Dispose();
            }
            return Status();
        }

        internal static string Status()
        {
            if (instance == null) return "{\"ok\":false,\"active\":false}";
            var sb = new StringBuilder("{\"ok\":true,\"active\":").Append(Active ? "true" : "false")
                .Append(",\"id\":\"").Append(HudPanel.Escape(instance.currentId)).Append("\",\"error\":\"").Append(HudPanel.Escape(instance.error)).Append("\",\"showing\":").Append(instance.board != null && instance.board.Showing ? "true" : "false")
                .Append(",\"timeScale\":").Append(Time.timeScale.ToString("F2", CultureInfo.InvariantCulture)).Append(",\"totals\":[");
            bool first = true;
            foreach (var p in instance.totals)
            {
                if (!first) sb.Append(','); first = false;
                sb.Append("{\"player\":").Append(p.Key).Append(",\"score\":").Append(p.Value).Append('}');
            }
            sb.Append("],\"bars\":["); first = true;
            if (instance.board != null && LinesField.GetValue(instance.board) is Dictionary<int, ScoreLine> lines)
                foreach (var pair in lines)
                    foreach (var piece in pair.Value.GetComponentsInChildren<ScorePiece>(true))
                    {
                        if (!first) sb.Append(','); first = false;
                        var a = piece.GetComponent<Animator>();
                        sb.Append("{\"player\":").Append(pair.Key).Append(",\"width\":").Append(piece.width.ToString("F2", CultureInfo.InvariantCulture))
                            .Append(",\"fill\":").Append(piece.pieceImage.fillAmount.ToString("F2", CultureInfo.InvariantCulture))
                            .Append(",\"scale\":").Append(piece.transform.localScale.x.ToString("F2", CultureInfo.InvariantCulture))
                            .Append(",\"alpha\":").Append(piece.pieceImage.color.a.ToString("F2", CultureInfo.InvariantCulture))
                            .Append(",\"enabled\":").Append(piece.pieceImage.enabled ? "true" : "false")
                            .Append(",\"animatorEnabled\":").Append(a != null && a.isActiveAndEnabled ? "true" : "false")
                            .Append(",\"speed\":").Append((a != null ? a.speed : 0).ToString("F2", CultureInfo.InvariantCulture))
                            .Append(",\"culling\":\"").Append(a != null ? a.cullingMode.ToString() : "none").Append('"')
                            .Append(",\"animatorMode\":\"").Append(a != null ? a.updateMode.ToString() : "none")
                            .Append("\",\"animationTime\":").Append((a != null ? a.GetCurrentAnimatorStateInfo(0).normalizedTime : 0).ToString("F2", CultureInfo.InvariantCulture)).Append('}');
                    }
            return sb.Append("]}").ToString();
        }
    }

    [HarmonyPatch(typeof(GraphScoreBoard), "GetPreinstantiatedPointBlock")]
    internal static class ArenaScorePiecePresentation
    {
        static void Postfix(GraphScoreBoard __instance, ScorePiece __result)
        {
            if (__instance != NativeScoreboard.DrawingBoard || __result == null) return;
            __result.width = NativeScoreboard.DrawingPoints;
            __result.text.text = "+" + NativeScoreboard.DrawingPoints.ToString(CultureInfo.InvariantCulture) + " 分";
            var animator = __result.GetComponent<Animator>();
            if (animator != null) animator.updateMode = AnimatorUpdateMode.UnscaledTime;
        }
    }

    [HarmonyPatch(typeof(ScorePiece), "animate")]
    internal static class ArenaScorePieceSilentRestore
    {
        static bool Prefix(ScorePiece __instance)
        {
            if (NativeScoreboard.DrawingBoard == null) return true;
            // The pooled object has just been activated and reparented. At timeScale=0
            // its initial animator evaluation must happen before TurnOn is triggered.
            var animator = __instance.GetComponent<Animator>();
            if (animator != null)
            {
                animator.Update(0f);
                // Re-apply the clock after the newly activated controller has initialized.
                animator.updateMode = AnimatorUpdateMode.Normal;
                animator.updateMode = AnimatorUpdateMode.UnscaledTime;
            }
            return !NativeScoreboard.Silent;
        }
    }
}
