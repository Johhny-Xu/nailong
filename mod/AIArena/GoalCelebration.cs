using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    /// <summary>Native win animations on visual copies; never revive or unfreeze a finisher.</summary>
    internal sealed class GoalCelebration : MonoBehaviour
    {
        static GoalCelebration self;
        static readonly FieldInfo AnimatorField = typeof(Character).GetField("animator", BindingFlags.Instance | BindingFlags.NonPublic);
        sealed class Finisher
        {
            internal GameObject visual; internal Vector3 position, start, landing; internal float began; internal Animator animator;
            internal Character original; internal Renderer[] hidden; internal bool[] previousMask;
        }
        readonly Dictionary<int, Finisher> finishers = new Dictionary<int, Finisher>();
        void Awake() { self = this; }
        internal static bool TryPosition(int player, out Vector3 position)
        {
            if (self != null && self.finishers.TryGetValue(player, out var item) && item.visual != null)
            { position = item.position; return true; }
            position = Vector3.zero; return false;
        }
        internal static bool HideOriginal(int player) { return TryPosition(player, out _); }
        internal static bool MaskOriginal(Character character)
        {
            var player = character.AssociatedGamePlayer;
            if (self == null || player == null || !self.finishers.TryGetValue(player.networkNumber, out var item)) return false;
            if (item.original != character)
            {
                RestoreOriginal(item);
                item.original = character; item.hidden = character.GetComponentsInChildren<Renderer>(true);
                item.previousMask = new bool[item.hidden.Length];
                for (int i = 0; i < item.hidden.Length; i++) item.previousMask[i] = item.hidden[i].forceRenderingOff;
            }
            foreach (var renderer in item.hidden) if (renderer != null) renderer.forceRenderingOff = true;
            return true;
        }
        static void RestoreOriginal(Finisher item)
        {
            if (item.hidden == null) return;
            for (int i = 0; i < item.hidden.Length; i++) if (item.hidden[i] != null) item.hidden[i].forceRenderingOff = item.previousMask[i];
        }
        internal static string Present(int player, float x, float y)
        {
            if (self == null || !Arena.Armed) return GameApi.Error("尚未进入跑图阶段");
            var gp = GameApi.FindPlayer(player);
            var ch = gp != null ? gp.CharacterInstance : null;
            var donor = ch != null ? AnimatorField?.GetValue(ch) as Animator : null;
            if (donor == null || donor.runtimeAnimatorController == null) return GameApi.Error("未找到角色原版动画");
            if (self.finishers.TryGetValue(player, out var old)) { RestoreOriginal(old); Destroy(old.visual); }
            var root = new GameObject("AI_终点庆祝_仅渲染"); root.SetActive(false);
            root.transform.SetParent(self.transform, false); root.transform.position = new Vector3(x, y, ch.transform.position.z);
            root.transform.localScale = ch.transform.lossyScale;
            Transform visual = CopyVisual(donor.transform, root.transform, ch.SpriteRenderer);
            visual.localPosition = ch.transform.InverseTransformPoint(donor.transform.position);
            visual.localRotation = Quaternion.Inverse(ch.transform.rotation) * donor.transform.rotation;
            var animator = visual.gameObject.AddComponent<Animator>();
            animator.runtimeAnimatorController = donor.runtimeAnimatorController;
            animator.updateMode = AnimatorUpdateMode.UnscaledTime; animator.cullingMode = AnimatorCullingMode.AlwaysAnimate;
            animator.applyRootMotion = false; animator.fireEvents = false;
            root.SetActive(true);
            animator.SetInteger("State", (int)Character.AnimState.WIN); animator.SetInteger("SecondaryState", 0);
            animator.speed = 1;
            Vector3 start = root.transform.position, landing = start;
            float footOffset = ch.SpriteRenderer != null ? Mathf.Clamp(ch.transform.position.y - ch.SpriteRenderer.bounds.min.y, 0, 2) : 0;
            foreach (var hit in Physics2D.RaycastAll(start + Vector3.up * .15f, Vector2.down, 16))
            {
                if (hit.collider == null || hit.collider.isTrigger || hit.normal.y < .5f) continue;
                var tag = hit.collider.GetComponent<CollisionTag>() ?? hit.collider.GetComponentInParent<CollisionTag>();
                if (tag == null || !tag.ContainsAnyTag(TagComparer.Tag.Solid | TagComparer.Tag.SolidNotWall | TagComparer.Tag.OneWay) || tag.ContainsAnyTag(TagComparer.Tag.Hazard)) continue;
                landing.y = hit.point.y + footOffset; break;
            }
            if (landing.y < start.y - .15f) animator.SetInteger("State", (int)Character.AnimState.JUMP);
            self.finishers[player] = new Finisher { visual = root, position = start, start = start, landing = landing, began = Time.unscaledTime, animator = animator };
            MaskOriginal(ch);
            return "{\"ok\":true,\"visualOnly\":true}";
        }
        static Transform CopyVisual(Transform source, Transform parent, SpriteRenderer body)
        {
            var node = new GameObject(source.name).transform; node.SetParent(parent, false);
            node.localPosition = source.localPosition; node.localRotation = source.localRotation; node.localScale = source.localScale;
            foreach (var sr in source.GetComponents<SpriteRenderer>())
            {
                var copy = node.gameObject.AddComponent<SpriteRenderer>(); copy.sprite = sr.sprite; copy.sharedMaterial = sr.sharedMaterial;
                copy.color = sr.color; copy.flipX = sr.flipX; copy.flipY = sr.flipY;
                copy.sortingLayerID = sr.sortingLayerID; copy.sortingOrder = sr.sortingOrder;
                copy.enabled = sr.enabled || sr == body;
            }
            foreach (Transform child in source) CopyVisual(child, node, body);
            node.gameObject.SetActive(source.gameObject.activeSelf);
            return node;
        }
        internal static void Clear()
        {
            if (self == null) return;
            foreach (var item in self.finishers.Values) { RestoreOriginal(item); if (item.visual != null) Destroy(item.visual); }
            self.finishers.Clear();
        }
        internal static string Describe()
        {
            if (self == null) return "[]";
            var rows = new List<string>();
            foreach (var pair in self.finishers)
            {
                var item = pair.Value;
                rows.Add("{\"player\":" + pair.Key + ",\"state\":" + item.animator.GetInteger("State")
                    + ",\"animatedTime\":" + item.animator.GetCurrentAnimatorStateInfo(0).normalizedTime.ToString(System.Globalization.CultureInfo.InvariantCulture) + "}");
            }
            return "[" + string.Join(",", rows) + "]";
        }
        void Update()
        {
            var gc = GameApi.CurrentGame();
            if (!Arena.SessionActive || gc == null || gc.Phase != GameControl.GamePhase.PLAY) { if (finishers.Count > 0) Clear(); }
            foreach (var item in finishers.Values)
            {
                float t = Mathf.Clamp01((Time.unscaledTime - item.began) / .45f);
                item.position = Vector3.Lerp(item.start, item.landing, t * t);
                item.visual.transform.position = item.position;
                if (t >= 1 && item.animator.GetInteger("State") != (int)Character.AnimState.WIN) item.animator.SetInteger("State", (int)Character.AnimState.WIN);
            }
        }
        void OnDestroy() { Clear(); if (self == this) self = null; }
    }
}
