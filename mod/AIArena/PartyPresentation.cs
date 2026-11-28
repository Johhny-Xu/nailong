using System;
using System.Collections;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>Pick animation and render-only placement rehearsal. Gameplay stays in /place.</summary>
    internal sealed class PartyPresentation : MonoBehaviour
    {
        static PartyPresentation self;
        string stage = "", caption = "";
        readonly Dictionary<Renderer, bool> hidden = new Dictionary<Renderer, bool>();
        readonly List<Renderer> restore = new List<Renderer>();
        readonly HashSet<Renderer> maskNow = new HashSet<Renderer>();
        GameObject ghost;
        float ghostUntil, captionUntil;
        Vector3 captionAt;
        Text label;
        CanvasGroup labelGroup;
        RectTransform labelRect;
        int picked, placed;
        int pickingPlayer;
        float pickProgress;
        Vector3 pickPosition;
        Camera captionCamera;
        Color captionColor = new Color(1, .91f, .59f);
        void Awake() { self = this; }

        internal static string SetStage(string value)
        {
            if (self == null) return GameApi.Error("观赛演出尚未就绪");
            if (value != "selection" && value != "placement" && value != "clear") return GameApi.Error("未知演出阶段");
            self.ClearVisual(); self.stage = value == "clear" ? "" : value;
            if (value == "selection") { self.picked = self.placed = 0; GoalCelebration.Clear(); }
            if (value == "clear") GoalCelebration.Clear();
            return "{\"ok\":true,\"stagedSelection\":true}";
        }
        internal static string Describe() => self == null ? "{}" : "{\"stage\":\"" + self.stage
            + "\",\"picked\":" + self.picked + ",\"placed\":" + self.placed + ",\"pickingPlayer\":" + self.pickingPlayer
            + ",\"pickProgress\":" + self.pickProgress.ToString(System.Globalization.CultureInfo.InvariantCulture)
            + ",\"ghost\":" + (self.ghost != null ? "true" : "false") + "}";

        internal static IEnumerator Pick(int player, string pieceName, int slot, uint netId, string caption, Action<string> done)
        {
            var game = GameApi.CurrentGame() as VersusControl;
            var gp = GameApi.FindPlayer(player);
            var hand = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
            if (game == null || game.Phase != GameControl.GamePhase.PLACE || !game.PartyBoxStillActive || hand == null)
            { done(GameApi.Error("当前不在选物阶段，请重新读取箱子与手持物")); yield break; }
            if (hand.Piece != null)
            { done("{\"ok\":true,\"alreadyHeld\":true}"); yield break; }
            var block = GameApi.FindPartyBoxPickable(pieceName, slot, netId);
            if (block == null) { done(GameApi.Error("道具已被其他选手领取，请从当前箱子重新选择")); yield break; }
            PartyPickCursor cursor = null;
            foreach (var pc in FindObjectsOfType<PartyPickCursor>())
                if (pc.AssociatedGamePlayer != null && pc.AssociatedGamePlayer.networkNumber == player) { cursor = pc; break; }
            if (cursor != null)
            {
                cursor.Freeze();
                if (self != null)
                {
                    self.pickingPlayer = player; self.pickProgress = 0;
                    self.caption = caption; self.captionAt = block.transform.position; self.captionUntil = Time.unscaledTime + 1;
                    self.captionCamera = game.PartyBox != null ? game.PartyBox.UICamera : null;
                    self.captionColor = gp.PlayerColor;
                }
                Vector3 start = cursor.transform.position, target = block.transform.position;
                target.z = start.z;
                float begin = Time.unscaledTime;
                while (Time.unscaledTime - begin < .65f && cursor != null && block != null)
                {
                    float t = Mathf.Clamp01((Time.unscaledTime - begin) / .65f);
                    cursor.transform.position = Vector3.Lerp(start, target, t * t * (3 - 2 * t));
                    if (self != null) { self.pickProgress = t; self.pickPosition = cursor.transform.position; }
                    yield return null;
                }
                if (cursor != null) cursor.transform.position = target;
                yield return new WaitForSecondsRealtime(.18f);
            }
            if (!GameApi.CanPick(block)) { done(GameApi.Error("选中前道具已不可用，请重新选择")); yield break; }
            // Same host-local event used by the existing placement API, only the pick is separated.
            block.Disable();
            if (cursor != null) { cursor.Freeze(); cursor.Disable(); }
            GameEvent.GameEventManager.SendEvent(new GameEvent.PickBlockEvent(player, block));
            float deadline = Time.unscaledTime + 5;
            while (hand != null && hand.Piece == null && Time.unscaledTime < deadline) yield return null;
            if (hand == null || hand.Piece == null) { done(GameApi.Error("选物尚未收到确认，请核对手持物后重试")); yield break; }
            if (self != null) { self.picked++; self.pickingPlayer = 0; self.pickProgress = 1; }
            done("{\"ok\":true,\"piece\":\"" + HudPanel.Escape(hand.Piece.Name) + "\"}");
        }

        internal static IEnumerator PlacePreview(int player, float x, float y, float rotation, string text, Action<string> done, float holdSeconds = 8)
        {
            if (self == null) { done(GameApi.Error("观赛演出尚未就绪")); yield break; }
            var gp = GameApi.FindPlayer(player);
            var cursor = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
            if (cursor == null || cursor.Piece == null) { done(GameApi.Error("选手没有待放置道具")); yield break; }
            var game = GameApi.CurrentGame() as VersusControl;
            float deadline = Time.unscaledTime + 5;
            while (game != null && game.PartyBoxStillActive && Time.unscaledTime < deadline) yield return null;
            if (game != null && game.PartyBoxStillActive) { done(GameApi.Error("还有选手未完成选物，暂不播放放置演出")); yield break; }
            self.ClearGhost();
            self.captionCamera = null; self.captionColor = gp.PlayerColor;
            self.ghost = new GameObject("AI_放置演出_仅渲染");
            self.ghost.transform.position = cursor.Piece.transform.position;
            foreach (var sprite in cursor.Piece.GetComponentsInChildren<SpriteRenderer>(true))
            {
                if (!PlacementAppearance.IsVisibleArt(sprite, cursor.Piece)) continue;
                var copy = new GameObject("道具外观", typeof(SpriteRenderer)); copy.transform.SetParent(self.ghost.transform, false);
                copy.transform.position = sprite.transform.position; copy.transform.rotation = sprite.transform.rotation;
                copy.transform.localScale = sprite.transform.lossyScale;
                PlacementAppearance.Copy(sprite, copy.GetComponent<SpriteRenderer>());
            }
            Vector3 start = self.ghost.transform.position;
            Vector3 target = new Vector3(x, y, start.z);
            self.caption = text; self.captionUntil = Time.unscaledTime + 4;
            self.ghostUntil = Time.unscaledTime + Mathf.Clamp(holdSeconds, 1, 300);
            float began = Time.unscaledTime;
            Quaternion turn = Quaternion.Euler(0, 0, rotation - cursor.Piece.transform.eulerAngles.z);
            while (Time.unscaledTime - began < .8f && self.ghost != null)
            {
                float t = Mathf.Clamp01((Time.unscaledTime - began) / .8f), eased = t * t * (3 - 2 * t);
                self.ghost.transform.position = Vector3.Lerp(start, target, eased);
                self.ghost.transform.rotation = Quaternion.Slerp(Quaternion.identity, turn, eased);
                self.captionAt = self.ghost.transform.position;
                yield return null;
            }
            if (self.ghost != null) self.ghost.transform.position = target;
            self.captionAt = target;
            done("{\"ok\":true}");
        }

        internal static string Confirm(int player, bool success, string text, float x, float y)
        {
            if (self == null) return "{\"ok\":true}";
            self.ClearGhost();
            if (success) { self.placed++; self.caption = text; self.captionAt = new Vector3(x, y, 0); self.captionUntil = Time.unscaledTime + 1.8f; }
            else self.captionUntil = 0;
            return "{\"ok\":true}";
        }

        void LateUpdate()
        {
            var game = GameApi.CurrentGame();
            if (!Arena.SessionActive || game == null || game.Phase != GameControl.GamePhase.PLACE)
            { if (stage.Length > 0) { stage = ""; ClearVisual(); } TickCaption(); return; }
            if (ghost != null && Time.unscaledTime >= ghostUntil) ClearGhost();
            maskNow.Clear();
            if (stage.Length > 0)
            foreach (var gp in GameApi.GetPlayers(game))
            {
                if (gp != null && Arena.IsHumanPlayer(gp.networkNumber)) continue;
                var cursor = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
                if (cursor == null || cursor.Piece == null || cursor.Piece.Placed) continue;
                foreach (var r in cursor.Piece.GetComponentsInChildren<Renderer>(true)) maskNow.Add(r);
                foreach (var r in cursor.GetComponentsInChildren<Renderer>(true)) maskNow.Add(r);
            }
            restore.Clear();
            foreach (var pair in hidden)
                if (pair.Key == null || !maskNow.Contains(pair.Key)) { if (pair.Key != null) pair.Key.forceRenderingOff = pair.Value; restore.Add(pair.Key); }
            foreach (var r in restore) hidden.Remove(r);
            foreach (var r in maskNow) { if (!hidden.ContainsKey(r)) hidden[r] = r.forceRenderingOff; r.forceRenderingOff = true; }
            TickCaption();
        }

        void TickCaption()
        {
            if (label == null && captionUntil > Time.unscaledTime)
            {
                var root = new GameObject("AI_机关归属", typeof(Canvas)); root.transform.SetParent(transform, false);
                root.GetComponent<Canvas>().renderMode = RenderMode.ScreenSpaceOverlay; root.GetComponent<Canvas>().sortingOrder = 4400;
                var child = new GameObject("归属文字", typeof(RectTransform), typeof(CanvasGroup), typeof(Text), typeof(Outline)); child.transform.SetParent(root.transform, false);
                label = child.GetComponent<Text>(); label.font = PlatformCompat.CreateUiFont(20);
                label.fontSize = 20; label.color = new Color(1, .91f, .59f); label.raycastTarget = false; label.supportRichText = false;
                label.alignment = TextAnchor.MiddleCenter; labelGroup = child.GetComponent<CanvasGroup>(); labelRect = label.rectTransform; labelRect.sizeDelta = new Vector2(340, 36);
                child.GetComponent<Outline>().effectColor = new Color(0, 0, 0, .85f);
            }
            if (label == null) return;
            var camera = captionCamera != null ? captionCamera : ZoomCamera.CurrentZoomCamera != null ? ZoomCamera.CurrentZoomCamera : Camera.main;
            bool show = captionUntil > Time.unscaledTime && camera != null && !HudPanel.Open;
            Vector3 screen = show ? camera.WorldToScreenPoint(captionAt + Vector3.up) : Vector3.back;
            labelGroup.alpha = show && screen.z > 0 ? Mathf.Clamp01((captionUntil - Time.unscaledTime) / .25f) : 0;
            labelRect.position = new Vector3(Mathf.Clamp(screen.x, 170, Screen.width - 170), Mathf.Clamp(screen.y, 25, Screen.height - 25), 0);
            if (label.text != caption) label.text = caption;
            label.color = Color.Lerp(Color.white, captionColor, .45f);
        }
        void ClearGhost() { if (ghost != null) Destroy(ghost); ghost = null; }
        void ClearVisual()
        {
            ClearGhost(); captionUntil = 0;
            foreach (var pair in hidden) if (pair.Key != null) pair.Key.forceRenderingOff = pair.Value;
            hidden.Clear();
        }
        void OnDestroy() { ClearVisual(); if (self == this) self = null; }
    }
}
