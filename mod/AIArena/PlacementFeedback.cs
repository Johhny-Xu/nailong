using System;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    // Read the existing placement checks after rejection. Never rerun physics,
    // move the cursor, or override CanPlace's result to produce diagnostics.
    internal static class PlacementFeedback
    {
        static readonly FieldInfo Checks = typeof(Placeable).GetField("PlacementCollidersNew", BindingFlags.Instance | BindingFlags.NonPublic);
        [Serializable] class Failure
        {
            public bool ok;
            public string error, reasonCode, reason, heldPiece;
            public float[] requested, snapped;
            public float rotation;
        }
        public static string Describe(string error, Placeable piece, float x, float y, float rotation)
        {
            var info = new Failure { ok = false, error = error, reasonCode = "placement_rejected", reason = "游戏拒绝此位置，未能确定更具体的原因", heldPiece = piece.Name,
                requested = new[] { x, y }, snapped = new[] { piece.transform.position.x, piece.transform.position.y }, rotation = rotation };
            try { Explain(piece, info); }
            catch (Exception) { /* Diagnostic failure must not alter placement. */ }
            return JsonUtility.ToJson(info);
        }
        static void Reason(Failure info, string code, string reason) { info.reasonCode = code; info.reason = reason; }
        static void Explain(Placeable piece, Failure info)
        {
            var checks = Checks?.GetValue(piece) as List<CheckColliding>;
            if (checks == null || piece.IgnorePlacementRules) return;
            bool anyEnabled = false, anyInBounds = piece.IgnoreBounds;
            var required = new HashSet<GameObject>();
            var excluded = new HashSet<GameObject>();
            foreach (var check in checks)
            {
                if (check == null) return;
                anyEnabled |= check.Enabled; anyInBounds |= check.InBounds;
                var other = check.CollidingObject;
                if (check.Colliding && !check.Required && !check.AntiRequired)
                {
                    bool related = other != null && (other.transform.IsChildOf(piece.transform) || piece.transform.IsChildOf(other.transform));
                    var tag = other != null ? other.GetComponent<CollisionTag>() : null;
                    if (related || tag == null || !tag.ContainsAnyTag(Placeable.canPlaceAttachmentMask))
                    {
                        Reason(info, "overlap", "道具与已有物体重叠" + (other != null ? "（" + other.name + "）" : "") + "，请留出整个道具的空间"); return;
                    }
                }
                else if (!check.Colliding && check.Required && !check.ReverseAttach)
                {
                    Reason(info, "missing_support", "道具要求的附着点没有接触到可附着物体，请移动或旋转使附着面接触平台"); return;
                }
                if (other != null) { if (check.AntiRequired) excluded.Add(other); else if (check.Required) required.Add(other); }
            }
            foreach (var other in required)
            {
                if (excluded.Contains(other)) { Reason(info, "attachment_conflict", "同一物体同时接触了道具的必需附着面和禁止接触面，请移动或旋转"); return; }
                var support = other.GetComponent<Placeable>();
                if (piece.isSetPiece && support != null && !support.isSetPiece) { Reason(info, "invalid_support", "此道具要求附着于固定场景，当前附着对象不符合要求"); return; }
            }
            if (checks.Count > 0 && anyEnabled && !anyInBounds) Reason(info, "out_of_bounds", "道具超出允许放置的关卡边界，请移回边界内");
        }
    }
}
