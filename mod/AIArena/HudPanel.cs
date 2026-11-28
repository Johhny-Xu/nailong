using System;
using System.Net;
using System.Text;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    // Persistent labels; strings and player references are refreshed outside drawing.
    internal class HudPanel : MonoBehaviour
    {
        public static string Phase = "", Headline = "";
        public static bool Open, HideForCapture, CaptureBlocked;
        static HudMessage message = new HudMessage();
        static int revision;
        int seenRevision = -1;
        readonly Plate[] plates = new Plate[4];
        Canvas canvas;
        Font font;
        float nextResolve;
        bool cursorHeld, previousVisible;
        CursorLockMode previousLock;
        [Serializable] public class HudMessage { public string phase, headline; public string[] rows; public HudPlayer[] players; }
        [Serializable] public class HudPlayer { public int player, attempts, maxAttempts; public string name, color, status; }
        class Plate
        {
            public RectTransform root;
            public Text name;
            public GamePlayer player;
            public float width = 70;
            public Color color = Color.white;
        }
        public static string Apply(string json)
        {
            try
            {
                var incoming = new HudMessage { phase = UiJson.Pick(json, "phase"), headline = UiJson.Pick(json, "headline") };
                incoming.rows = UiJson.Array(UiJson.Member(json, "rows")).ConvertAll(UiJson.Decode).ToArray();
                incoming.players = UiJson.Array(UiJson.Member(json, "players")).ConvertAll(raw =>
                {
                    int.TryParse(UiJson.Pick(raw, "player"), out int player);
                    int.TryParse(UiJson.Pick(raw, "attempts"), out int attempts);
                    int.TryParse(UiJson.Pick(raw, "maxAttempts"), out int maxAttempts);
                    return new HudPlayer { player = player, attempts = attempts, maxAttempts = maxAttempts, name = UiJson.Pick(raw, "name"), color = UiJson.Pick(raw, "color"), status = UiJson.Pick(raw, "status") };
                }).ToArray();
                if (incoming == null) return GameApi.Error("empty hud");
                message = incoming; Phase = incoming.phase ?? ""; Headline = incoming.headline ?? ""; revision++;
                NativeArenaUi.Accept(json);
                return "{\"ok\":true,\"headline\":\"" + Escape(Headline) + "\",\"row\":\"" + Escape(incoming.rows != null && incoming.rows.Length > 0 ? incoming.rows[0] : "") + "\"}";
            }
            catch (Exception) { return GameApi.Error("invalid hud"); }
        }
        public static string StatusLabel(string status)
        {
            switch (status)
            {
                case "READING": case "THINKING": case "PLACING": return "正在思考…";
                case "RUNNING": return "正在跑图";
                case "SUCCESS": return "到达终点！";
                case "DEAD": return "× 挑战失败";
                case "ERROR": return "! 暂时离场";
                case "HUMAN_PLACING": return "玩家布置中";
                case "HUMAN_RUNNING": return "玩家操盘中";
                case "READY": return "已就绪";
                case "OFF": return "空席";
                case "KICKED": return "已离场";
                default: return "等待上场";
            }
        }
        internal static Font GameFont()
        {
            foreach (var tag in Resources.FindObjectsOfTypeAll<NameTag>())
                if (tag.nameBox != null && tag.nameBox.font != null && tag.nameBox.font.HasCharacter('?')) return tag.nameBox.font;
            foreach (var text in Resources.FindObjectsOfTypeAll<Text>())
                if (text.font != null && text.font.HasCharacter('赛')) return text.font;
            return PlatformCompat.CreateRoundedFont(18);
        }
        static Sprite rounded;
        internal static Sprite RoundedSprite()
        {
            if (rounded != null) return rounded;
            var tex = new Texture2D(32, 32, TextureFormat.RGBA32, false);
            for (int y = 0; y < 32; y++) for (int x = 0; x < 32; x++)
            {
                float dx = Mathf.Max(0, Mathf.Max(8 - x, x - 23)), dy = Mathf.Max(0, Mathf.Max(8 - y, y - 23));
                tex.SetPixel(x, y, new Color(1, 1, 1, Mathf.Clamp01(8 - Mathf.Sqrt(dx * dx + dy * dy))));
            }
            tex.Apply();
            rounded = Sprite.Create(tex, new Rect(0, 0, 32, 32), new Vector2(.5f, .5f), 100, 0, SpriteMeshType.FullRect, new Vector4(10, 10, 10, 10));
            return rounded;
        }
        static Sprite triangle;
        /// <summary>左指小三角，气泡尾巴用。</summary>
        internal static Sprite Triangle()
        {
            if (triangle != null) return triangle;
            const int n = 32;
            var tex = new Texture2D(n, n, TextureFormat.RGBA32, false) { filterMode = FilterMode.Bilinear };
            for (int y = 0; y < n; y++) for (int x = 0; x < n; x++)
            {
                float fx = (x + .5f) / n, fy = (y + .5f) / n;
                float dist = fx * .32f - Mathf.Abs(fy - .5f);
                tex.SetPixel(x, y, new Color(1, 1, 1, Mathf.Clamp01(dist * n * .5f + .5f)));
            }
            tex.Apply();
            triangle = Sprite.Create(tex, new Rect(0, 0, n, n), new Vector2(.5f, .5f), 100, 0, SpriteMeshType.FullRect);
            return triangle;
        }
        static Sprite smoothRounded;
        static Sprite reactionBubble;
        internal static Sprite ReactionBubble()
        {
            if (reactionBubble != null) return reactionBubble;
            const int sample = 4, width = 118 * sample, height = 96 * sample;
            var pixels = new Color[width * height];
            var a = new Vector2(0, 48); var b = new Vector2(24, 30); var c = new Vector2(24, 66);
            for (int y = 0; y < height; y++) for (int x = 0; x < width; x++)
            {
                var p = new Vector2((x + .5f) / sample, (y + .5f) / sample);
                float qx = Mathf.Abs(p.x - 70) - 44, qy = Mathf.Abs(p.y - 48) - 44;
                float body = Mathf.Sqrt(Mathf.Max(qx, 0) * Mathf.Max(qx, 0) + Mathf.Max(qy, 0) * Mathf.Max(qy, 0)) + Mathf.Min(Mathf.Max(qx, qy), 0) - 4;
                float tail = Mathf.Min(EdgeDistance(a, b, p), Mathf.Min(EdgeDistance(b, c, p), EdgeDistance(c, a, p)));
                float alpha = Mathf.Clamp01(.5f - Mathf.Min(body, -tail) * sample);
                pixels[y * width + x] = new Color(1, 1, 1, alpha);
            }
            var tex = new Texture2D(width, height, TextureFormat.RGBA32, false) { filterMode = FilterMode.Bilinear, wrapMode = TextureWrapMode.Clamp };
            tex.SetPixels(pixels); tex.Apply(false, true);
            reactionBubble = Sprite.Create(tex, new Rect(0, 0, width, height), new Vector2(.5f, .5f), 100, 0, SpriteMeshType.FullRect);
            return reactionBubble;
        }
        static float EdgeDistance(Vector2 a, Vector2 b, Vector2 p)
        {
            Vector2 edge = b - a, offset = p - a;
            return (edge.x * offset.y - edge.y * offset.x) / edge.magnitude;
        }
        /// <summary>128px SDF 圆角方块，抗锯齿边缘；大图/放大不会出马赛克。</summary>
        internal static Sprite SmoothRounded()
        {
            if (smoothRounded != null) return smoothRounded;
            const int n = 128; const float r = 10f;
            var tex = new Texture2D(n, n, TextureFormat.RGBA32, false) { filterMode = FilterMode.Bilinear };
            for (int y = 0; y < n; y++) for (int x = 0; x < n; x++)
            {
                float cx = x + .5f - n * .5f, cy = y + .5f - n * .5f;
                float qx = Mathf.Abs(cx) - (n * .5f - r), qy = Mathf.Abs(cy) - (n * .5f - r);
                float d = Mathf.Sqrt(Mathf.Max(qx, 0) * Mathf.Max(qx, 0) + Mathf.Max(qy, 0) * Mathf.Max(qy, 0)) + Mathf.Min(Mathf.Max(qx, qy), 0) - r;
                tex.SetPixel(x, y, new Color(1, 1, 1, Mathf.Clamp01(.5f - d)));
            }
            tex.Apply();
            smoothRounded = Sprite.Create(tex, new Rect(0, 0, n, n), new Vector2(.5f, .5f), 100, 0, SpriteMeshType.FullRect, new Vector4(44, 44, 44, 44));
            return smoothRounded;
        }
        void Build()
        {
            font = GameFont();
            var root = new GameObject("ArenaNameplates", typeof(Canvas));
            root.transform.SetParent(transform, false);
            canvas = root.GetComponent<Canvas>(); canvas.renderMode = RenderMode.ScreenSpaceOverlay; canvas.sortingOrder = 4200;
            for (int i = 0; i < plates.Length; i++)
            {
                var p = plates[i] = new Plate();
                p.name = Label(root.transform, Vector2.zero, new Vector2(112, 30), 19);
                p.name.fontStyle = FontStyle.Bold;
                UiTextLayout.Single(p.name);
                p.root = p.name.rectTransform; p.root.anchorMin = p.root.anchorMax = Vector2.zero;
                p.root.gameObject.SetActive(false);
            }
        }
        Text Label(Transform parent, Vector2 pos, Vector2 size, int fontSize)
        {
            var go = new GameObject("文字", typeof(RectTransform), typeof(Text), typeof(Outline)); go.transform.SetParent(parent, false);
            var text = go.GetComponent<Text>(); text.font = font; text.fontSize = fontSize; text.alignment = TextAnchor.MiddleCenter;
            text.supportRichText = false; text.raycastTarget = false; text.rectTransform.sizeDelta = size; text.rectTransform.anchoredPosition = pos;
            go.GetComponent<Outline>().effectColor = new Color(0, 0, 0, .8f); go.GetComponent<Outline>().effectDistance = new Vector2(1, -1);
            return text;
        }
        internal static string Describe()
        {
            var self = FindObjectOfType<HudPanel>();
            return "{\"style\":\"name-only\",\"labels\":" + UiTextLayout.Describe(self != null && self.canvas != null ? self.canvas.transform : null) + "}";
        }
        void RefreshState()
        {
            for (int i = 0; i < plates.Length; i++)
            {
                var p = plates[i]; string name = p.player != null ? p.player.playerName : "", state = "IDLE", action = "";
                HudPlayer detail = null;
                if (message.players != null) foreach (var item in message.players) if (item.player == i + 1) { detail = item; break; }
                if (message.rows != null) foreach (var row in message.rows)
                {
                    var parts = (row ?? "").Split(new[] { '|' }, 3);
                    if (parts.Length < 2 || parts[0] != (detail != null ? detail.name : name)) continue;
                    name = parts[0]; state = parts[1]; action = parts.Length > 2 ? parts[2] : ""; break;
                }
                if (detail != null)
                {
                    name = detail.name; state = detail.status;
                    if (state == "RUNNING" && detail.maxAttempts > 0) action = "尝试 " + detail.attempts + "/" + detail.maxAttempts;
                    if (ColorUtility.TryParseHtmlString(detail.color, out Color color)) p.color = color;
                }
                else if (p.player != null) p.color = p.player.PlayerColor;
                if (p.name.text != name)
                {
                    p.name.text = name;
                    p.width = Mathf.Clamp(p.name.preferredWidth + 12, 46, 180);
                    p.root.sizeDelta = new Vector2(p.width, 30);
                }
                p.name.color = p.color;
            }
        }
        void LateUpdate()
        {
            if (Open)
            {
                if (!cursorHeld) { previousLock = UnityEngine.Cursor.lockState; previousVisible = UnityEngine.Cursor.visible; cursorHeld = true; }
                UnityEngine.Cursor.lockState = CursorLockMode.None; UnityEngine.Cursor.visible = true;
            }
            else if (cursorHeld) { UnityEngine.Cursor.lockState = previousLock; UnityEngine.Cursor.visible = previousVisible; cursorHeld = false; }
            var gc = GameApi.CurrentGame();
            if (gc == null || !Arena.SessionActive) { if (canvas != null) canvas.enabled = false; return; }
            if (canvas == null) Build(); canvas.enabled = true;
            if (Time.unscaledTime >= nextResolve)
            {
                nextResolve = Time.unscaledTime + .5f;
                for (int i = 0; i < plates.Length; i++) plates[i].player = GameApi.FindPlayer(i + 1);
                RefreshState();
            }
            if (seenRevision != revision) { seenRevision = revision; RefreshState(); }
            Camera cam = ZoomCamera.CurrentZoomCamera != null ? ZoomCamera.CurrentZoomCamera : Camera.main;
            if (cam == null) return;
            float scale = Mathf.Clamp(Screen.height / 900f, .75f, 1.25f);
            for (int i = 0; i < plates.Length; i++)
            {
                var p = plates[i]; var ch = p.player != null ? p.player.CharacterInstance : null;
                Vector3 position = ch != null ? ch.transform.position : Vector3.zero;
                if (p.player != null && GoalCelebration.TryPosition(p.player.networkNumber, out Vector3 celebrated)) position = celebrated;
                Vector3 sp = ch != null ? cam.WorldToScreenPoint(position + Vector3.up * 1.62f) : new Vector3(0, 0, -1);
                bool visible = !NativeScoreboard.Active && ch != null && ch.gameObject.activeInHierarchy && sp.z > 0 && sp.x > -80 && sp.x < Screen.width + 80 && sp.y > 0 && sp.y < Screen.height + 50;
                if (p.root.gameObject.activeSelf != visible) p.root.gameObject.SetActive(visible);
                if (!visible) continue;
                float halfWidth = p.width * scale * .5f + 4;
                Vector2 desired = new Vector2(Mathf.Clamp(sp.x, halfWidth, Screen.width - halfWidth), Mathf.Clamp(sp.y, 18 * scale, Screen.height - 18 * scale));
                Vector2 chosen = desired;
                // Check against all already placed labels after each displacement.
                // A single pass can move the fourth label back over the second one.
                for (int slot = 0; slot < 12; slot++)
                {
                    chosen = desired + new Vector2((slot / 4) * (p.width + 8) * scale, (slot % 4) * 30 * scale);
                    chosen.x = Mathf.Clamp(chosen.x, halfWidth, Screen.width - halfWidth);
                    if (chosen.y > Screen.height - 18 * scale) chosen.y = desired.y - (slot % 4) * 30 * scale;
                    bool collision = false;
                    for (int j = 0; j < i; j++)
                    {
                        var other = plates[j].root;
                        if (other.gameObject.activeSelf && Mathf.Abs(chosen.x - other.anchoredPosition.x) < (p.width + plates[j].width) * .5f * scale + 4 && Mathf.Abs(chosen.y - other.anchoredPosition.y) < 28 * scale) { collision = true; break; }
                    }
                    if (!collision) break;
                }
                p.root.anchoredPosition = chosen;
                p.root.localScale = Vector3.one * scale;
            }
        }
        internal static string Escape(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "").Replace("\n", "\\n").Replace("\t", "\\t");
        }
        internal static string Http(string method, string url, string body, int timeoutMs = 25000)
        {
            var req = (HttpWebRequest)WebRequest.Create(url); req.Method = method; req.Timeout = timeoutMs;
            if (body != null)
            {
                byte[] bytes = Encoding.UTF8.GetBytes(body); req.ContentType = "application/json"; req.ContentLength = bytes.Length;
                using (var stream = req.GetRequestStream()) stream.Write(bytes, 0, bytes.Length);
            }
            using (var resp = (HttpWebResponse)req.GetResponse())
            using (var reader = new System.IO.StreamReader(resp.GetResponseStream(), Encoding.UTF8)) return reader.ReadToEnd();
        }
    }
}
