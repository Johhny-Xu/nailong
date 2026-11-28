using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>Audience presentation drawn by the game, fed by /hud.</summary>
    internal sealed class NativeArenaUi : MonoBehaviour
    {
        static NativeArenaUi instance;
        static string latest = "";
        static int revision;
        int seen = -1, mode;
        Canvas canvas;
        CanvasGroup audience, cue, result, planGroup;
        RectTransform cuePanel, resultPanel, sidebar;
        Text title, round, phase, stage, subtitle, speaker, intent, commentary, cueTitle, cueDetail, resultTitle, resultComment, modeHint;
        readonly Text[] seatNames = new Text[4], seatScores = new Text[4], seatStates = new Text[4], resultNames = new Text[4], resultScores = new Text[4];
        readonly Image[] seatColors = new Image[4], portraits = new Image[4];
        readonly Image[] seatCards = new Image[4];
        readonly ThinkingDots[] thinkingDots = new ThinkingDots[4];
        readonly CanvasGroup[] thinkingGroups = new CanvasGroup[4];
        readonly RectTransform[] seatRects = new RectTransform[4];
        readonly Color[] playerColors = new Color[4];
        readonly string[] seatStatuses = new string[4];
        readonly string[] seatBaseStates = new string[4];
        readonly float[] seatChanged = new float[4];
        readonly float[] seatStatusAgeBase = new float[4];
        readonly float[] seatStatusAgeAt = new float[4];
        readonly int[] seatPoints = new int[4];
        readonly float[] scoreChanged = new float[4];
        int selectedSeat = -1, previousRound;
        float nextThinkTick;
        string waitingSeatLabel = "";
        bool paused, waitingDecision, completed;
        Image planTape;
        sealed class ChatBubble
        {
            internal CanvasGroup group; internal RectTransform rect, sheet, reactionRoot;
            internal Text name, text; internal Image emoji, emojiBack, tape;
            internal float until, started; internal int player; internal string reaction = "";
            internal bool pendingSpeech;
            internal Vector2 sheetPosition;
        }
        readonly ChatBubble[] bubbles = new ChatBubble[4];
        readonly int[] seatPlayers = new int[4];
        readonly Queue<string> chatQueue = new Queue<string>();
        readonly HashSet<string> chatIds = new HashSet<string>();
        float nextChat, planUntil;
        string planKey = "";
        readonly string[] seatCharacters = new string[4];
        readonly string[] seatModels = new string[4];
        readonly string[] assignedCharacters = new string[4];
        int portraitMode, portraitModeApplied = -1;
        float portraitSizePx = 84f;
        bool portraitSizeDirty;
        CharacterSpriteManager portraitLibrary;
        Font font;
        Font fontUi;
        Sprite buttonSprite, paperSprite;
        Color paper, ink, accent;
        string phaseValue, activeKey = "", cueId = "", resultId = "", matchId = "", ticker = "";
        bool running, connected;
        float received, cueUntil, resultUntil, nextPortrait, nextTicker, nextClock, elapsed;
        float nextBuild;
        string pendingTicker = "";
        string lastSpeaker = "", lastPlan = "";
        Color lastSpeakerColor;
        int roundValue;
        public static void Accept(string json) { latest = json; revision++; }
        public static string PortraitModeLabel => instance == null || instance.portraitMode == 0 ? "原版动物" : instance.portraitMode == 1 ? "厂商 Logo" : "Q版娘化";
        public static void CyclePortraitMode()
        {
            if (instance == null) return;
            instance.portraitMode = (instance.portraitMode + 1) % 3;
            PlayerPrefs.SetInt("AIArena.PortraitMode", instance.portraitMode);
            instance.portraitModeApplied = -1;
        }
        // 头像大小是小人在相框里的占比（像素），60～120 任意数字，底边钉住不动
        public static float PortraitSizePx => instance == null ? 84f : instance.portraitSizePx;
        public static void SetPortraitSize(float px)
        {
            if (instance == null) return;
            instance.portraitSizePx = Mathf.Clamp(px, 60f, 120f);
            PlayerPrefs.SetFloat("AIArena.PortraitSizePx", instance.portraitSizePx);
            instance.portraitSizeDirty = true;
        }
        float PortraitScale => 1f;
        internal static void ClearSession()
        {
            latest = "";
            if (instance == null) return;
            instance.connected = instance.running = instance.completed = false;
            instance.resultUntil = instance.cueUntil = instance.planUntil = 0;
            instance.chatQueue.Clear(); instance.chatIds.Clear();
            foreach (var bubble in instance.bubbles) if (bubble != null) { bubble.pendingSpeech = false; bubble.until = 0; bubble.group.alpha = 0; }
            if (instance.audience != null) instance.audience.alpha = 0;
        }
        public static string DisplayMode => instance == null || instance.mode == 0 ? "完整观赛" : instance.mode == 1 ? "仅出场提示" : "简洁画面";
        public static void CycleMode()
        {
            if (instance == null) return;
            instance.mode = (instance.mode + 1) % 3;
            PlayerPrefs.SetInt("AIArena.AudienceMode", instance.mode);
            instance.seen = -1;
        }
        public static string Describe()
        {
            if (instance == null || instance.canvas == null) return "{\"ready\":false}";
            var s = instance;
            return "{\"ready\":true,\"mode\":\"" + HudPanel.Escape(DisplayMode) + "\",\"stage\":\"" + HudPanel.Escape(s.stage.text) + "\",\"round\":" + s.roundValue
                + ",\"font\":\"" + HudPanel.Escape(s.font.name) + "\",\"fontSource\":\"" + HudPanel.Escape(PartyArt.FontSource) + "\",\"buttonAsset\":\"" + HudPanel.Escape(s.buttonSprite != null ? s.buttonSprite.name : "")
                + "\",\"paperAsset\":\"" + HudPanel.Escape(s.paperSprite != null ? s.paperSprite.name : "") + "\",\"cueAlpha\":" + s.cue.alpha.ToString("F2", System.Globalization.CultureInfo.InvariantCulture)
                + ",\"resultAlpha\":" + s.result.alpha.ToString("F2", System.Globalization.CultureInfo.InvariantCulture)
                + ",\"speaker\":\"" + HudPanel.Escape(s.speaker.text) + "\",\"plan\":\"" + HudPanel.Escape(s.intent.text)
                + "\",\"style\":\"paper-party\",\"portraitLayout\":\"left-column\",\"portraitMode\":\"" + PortraitModeLabel + "\",\"reactionAssets\":" + ReactionAssets.Count + ",\"chatQueued\":" + s.chatQueue.Count
                + ",\"reactions\":" + s.DescribeReactions()
                + ",\"activity\":" + s.DescribeActivity() + ",\"completed\":" + (s.completed ? "true" : "false")
                + ",\"hiddenHumanHints\":" + SpectatorControls.HiddenCount
                + ",\"hiddenReadyHints\":" + SpectatorControls.ReadyHintCount
                + ",\"readyHintAlpha\":" + SpectatorControls.ReadyHintAlpha.ToString("F2", System.Globalization.CultureInfo.InvariantCulture)
                + ",\"nativePromptDiagnostics\":" + NativePromptDiagnostics.Describe()
                + ",\"hiddenSuicideNotes\":" + SpectatorControls.SuicideNoteCount
                + ",\"suicideNoteVisible\":" + (SpectatorControls.SuicideNoteVisible ? "true" : "false")
                + ",\"nativeSuicideRequested\":" + (SpectatorControls.SuicideNoteRequested ? "true" : "false")
                + ",\"suicideNoteDelay\":" + SpectatorControls.SuicideNoteDelay.ToString(System.Globalization.CultureInfo.InvariantCulture)
                + ",\"portraitCharacters\":[\"" + string.Join("\",\"", s.assignedCharacters) + "\"]"
                + ",\"labels\":" + UiTextLayout.Describe(s.canvas.transform) + "}";
        }
        void Awake()
        {
            instance = this;
            mode = Mathf.Clamp(PlayerPrefs.GetInt("AIArena.AudienceMode", 0), 0, 2);
            portraitMode = Mathf.Clamp(PlayerPrefs.GetInt("AIArena.PortraitMode", 0), 0, 2);
            portraitSizePx = Mathf.Clamp(PlayerPrefs.GetFloat("AIArena.PortraitSizePx", 84f), 60f, 120f);
        }
        bool BorrowArt()
        {
            if (!PartyArt.Load()) return false;
            font = PartyArt.Font; buttonSprite = PartyArt.ButtonSprite; paperSprite = PartyArt.PaperSprite;
            // 游戏派对字体的中文回退在小字号下又糊又丑，小字统一用系统中文字体
            fontUi = PlatformCompat.CreateUiFont(16);
            paper = PartyArt.Paper; ink = PartyArt.Ink; accent = new Color(1, .84f, .40f);
            return true;
        }
        void Build()
        {
            ReactionAssets.Load();
            var go = new GameObject("AI斗蛐蛐_原生观赛", typeof(Canvas), typeof(CanvasScaler), typeof(CanvasGroup));
            go.transform.SetParent(transform, false);
            canvas = go.GetComponent<Canvas>(); canvas.renderMode = RenderMode.ScreenSpaceOverlay; canvas.sortingOrder = 4300;
            var scaler = go.GetComponent<CanvasScaler>(); scaler.uiScaleMode = CanvasScaler.ScaleMode.ScaleWithScreenSize; scaler.referenceResolution = new Vector2(1600, 900); scaler.matchWidthOrHeight = .5f;
            audience = go.GetComponent<CanvasGroup>(); audience.blocksRaycasts = false; audience.interactable = false;
            var top = Box(go.transform, "赛事纸签", new Vector2(0, 1), new Vector2(225, -48), new Vector2(404, 70), paper);
            top.localEulerAngles = new Vector3(0, 0, .6f);
            title = Label(top, "斗蛐蛐赛场", new Vector2(0, 13), new Vector2(366, 31), 25, ink);
            round = Label(top, "", new Vector2(81, -17), new Vector2(205, 23), 16, ink);
            phase = Label(top, "准备开赛", new Vector2(-112, -17), new Vector2(144, 23), 15, PartyArt.Pencil);
            var attempt = Box(go.transform, "轮到谁啦", new Vector2(1, 1), new Vector2(-196, -50), new Vector2(344, 70), paper);
            attempt.localEulerAngles = new Vector3(0, 0, -.8f);
            stage = Label(attempt, "准备开赛", new Vector2(0, 13), new Vector2(308, 34), 24, ink);
            subtitle = Label(attempt, "F8 打开赛务本", new Vector2(0, -18), new Vector2(308, 22), 14, PartyArt.Pencil);
            var plan = Box(go.transform, "选手打算", new Vector2(.5f, 0), new Vector2(0, 65), new Vector2(600, 94), paper);
            plan.localEulerAngles = new Vector3(0, 0, .65f);
            planGroup = plan.gameObject.AddComponent<CanvasGroup>(); planGroup.alpha = 0;
            planTape = PartyArt.Tape(plan, accent, new Vector2(-205, 44), new Vector2(92, 12), -4);
            speaker = Label(plan, "", new Vector2(0, 24), new Vector2(548, 25), 16, ink);
            UiTextLayout.Single(speaker, TextAnchor.MiddleLeft);
            intent = Label(plan, "", new Vector2(0, -14), new Vector2(548, 50), 22, ink);
            UiTextLayout.Multiline(intent, TextAnchor.MiddleLeft);
            sidebar = new GameObject("左侧选手列", typeof(RectTransform)).GetComponent<RectTransform>(); sidebar.SetParent(go.transform, false);
            Anchor(sidebar, new Vector2(0, .5f)); sidebar.anchoredPosition = new Vector2(88, -12); sidebar.sizeDelta = new Vector2(140, 580);
            for (int i = 0; i < 4; i++)
            {
                var card = Box(sidebar, "选手贴纸", new Vector2(.5f, .5f), new Vector2(0, 216 - i * 158), new Vector2(124, 150), paper);
                card.localEulerAngles = new Vector3(0, 0, i % 2 == 0 ? -.8f : .8f);
                seatCards[i] = card.GetComponent<Image>();
                seatRects[i] = card; playerColors[i] = accent;
                seatColors[i] = PartyArt.Tape(card, Color.white, new Vector2(-8, 73), new Vector2(58, 9), -4 + i * 2);
                portraits[i] = PlainImage(card, "原版角色头像", new Vector2(0, 26), new Vector2(84, 84));
                portraits[i].preserveAspect = true; portraits[i].sprite = null; portraits[i].enabled = false;
                seatNames[i] = Label(card, "等待选手", new Vector2(0, -38), new Vector2(112, 24), 18, ink);
                seatStates[i] = Label(card, "等待", new Vector2(0, -56), new Vector2(118, 20), 14, ink);
                seatStates[i].fontStyle = FontStyle.Bold;
                var stateOutline = seatStates[i].gameObject.AddComponent<Outline>(); stateOutline.effectColor = new Color(1, 1, .94f, .95f); stateOutline.effectDistance = new Vector2(1, -1);
                var score = Box(card, "分数角标", new Vector2(.5f, .5f), new Vector2(50, 56), new Vector2(32, 30), paper);
                score.localEulerAngles = new Vector3(0, 0, 5);
                seatScores[i] = Label(score, "0", Vector2.zero, new Vector2(28, 28), 22, ink);
                var dots = new GameObject("正在思考的三个点", typeof(RectTransform), typeof(CanvasGroup), typeof(ThinkingDots));
                dots.transform.SetParent(sidebar, false);
                var dotsRect = dots.GetComponent<RectTransform>(); dotsRect.anchoredPosition = new Vector2(96, 174 - i * 158); dotsRect.sizeDelta = new Vector2(64, 30);
                thinkingGroups[i] = dots.GetComponent<CanvasGroup>(); thinkingGroups[i].alpha = 0;
                thinkingDots[i] = dots.GetComponent<ThinkingDots>(); thinkingDots[i].enabled = false;
            }
            commentary = Label(go.transform, "", new Vector2(270, -113), new Vector2(500, 42), 18, ink); Anchor(commentary.rectTransform, new Vector2(0, 1));
            UiTextLayout.Multiline(commentary, TextAnchor.UpperLeft);
            var commentaryOutline = commentary.gameObject.AddComponent<Outline>(); commentaryOutline.effectColor = new Color(1, 1, .94f, .9f); commentaryOutline.effectDistance = new Vector2(1, -1);
            modeHint = Label(go.transform, "F8 赛务本 · F7 精简画面", new Vector2(0, -24), new Vector2(250, 24), 11, ink); Anchor(modeHint.rectTransform, new Vector2(.5f, 1));
            cuePanel = Box(go.transform, "出场提示", new Vector2(.5f, 1), new Vector2(0, -158), new Vector2(370, 90), Color.clear);
            cue = cuePanel.gameObject.AddComponent<CanvasGroup>(); cue.alpha = 0;
            cueTitle = Label(cuePanel, "", new Vector2(0, 14), new Vector2(360, 57), 45, ink);
            var cueOutline = cueTitle.gameObject.AddComponent<Outline>(); cueOutline.effectColor = new Color(1, 1, .92f); cueOutline.effectDistance = new Vector2(2, -2);
            cueDetail = Label(cuePanel, "", new Vector2(0, -28), new Vector2(360, 27), 16, ink);
            for (int i = 0; i < bubbles.Length; i++)
            {
                var rect = new GameObject("头像旁的发言", typeof(RectTransform), typeof(CanvasGroup)).GetComponent<RectTransform>(); rect.SetParent(sidebar, false);
                rect.anchoredPosition = new Vector2(0, 216 - i * 158); rect.sizeDelta = Vector2.one;
                var bubble = bubbles[i] = new ChatBubble { rect = rect, group = rect.GetComponent<CanvasGroup>() }; bubble.group.alpha = 0;
                bubble.sheet = Box(rect, "派对小气泡", new Vector2(.5f, .5f), new Vector2(327, 0), new Vector2(266, 84), paper);
                bubble.sheet.localEulerAngles = new Vector3(0, 0, i % 2 == 0 ? -.6f : .6f);
                bubble.tape = PartyArt.Tape(bubble.sheet, accent, new Vector2(80, 40), new Vector2(52, 9), 7);
                bubble.name = Label(bubble.sheet, "", new Vector2(0, 24), new Vector2(232, 20), 13, PartyArt.Pencil); UiTextLayout.Single(bubble.name, TextAnchor.MiddleLeft);
                bubble.text = Label(bubble.sheet, "", new Vector2(0, -11), new Vector2(232, 46), 20, ink); UiTextLayout.Multiline(bubble.text, TextAnchor.MiddleLeft);
                // 尾巴与底板共用轮廓，半透明时连接处也不会叠出深色接缝。
                bubble.reactionRoot = new GameObject("表情整体", typeof(RectTransform)).GetComponent<RectTransform>();
                bubble.reactionRoot.SetParent(rect, false);
                bubble.reactionRoot.pivot = new Vector2(0, .5f);
                bubble.reactionRoot.anchoredPosition = new Vector2(66, -12);
                bubble.reactionRoot.sizeDelta = new Vector2(118, 96);
                bubble.emojiBack = PlainImage(bubble.reactionRoot, "表情底板", Vector2.zero, new Vector2(118, 96));
                bubble.emojiBack.sprite = HudPanel.ReactionBubble(); bubble.emojiBack.color = new Color(0, 0, 0, .87f);
                bubble.emojiBack.enabled = false;
                bubble.emoji = PlainImage(bubble.reactionRoot, "素材表情", new Vector2(11, 0), new Vector2(86, 86)); bubble.emoji.preserveAspect = true;
            }
            resultPanel = Box(go.transform, "本轮战报", new Vector2(.5f, .5f), Vector2.zero, new Vector2(680, 480), Color.white, paperSprite);
            result = resultPanel.gameObject.AddComponent<CanvasGroup>(); result.alpha = 0;
            Color paperInk = new Color(.15f, .17f, .19f);
            resultTitle = Label(resultPanel, "本轮战报", new Vector2(0, 172), new Vector2(590, 60), 38, paperInk);
            for (int i = 0; i < 4; i++)
            {
                resultNames[i] = Label(resultPanel, "", new Vector2(-85, 95 - i * 54), new Vector2(380, 44), 24, paperInk);
                resultScores[i] = Label(resultPanel, "", new Vector2(193, 95 - i * 54), new Vector2(180, 44), 24, paperInk);
            }
            resultComment = Label(resultPanel, "", new Vector2(0, -166), new Vector2(570, 70), 20, paperInk);
            UiTextLayout.Multiline(resultComment, TextAnchor.MiddleCenter);
            // Register after uGUI's rebuild callback, so a font/mesh rebuild
            // cannot restore the native hint's renderer alpha in the same frame.
            Canvas.willRenderCanvases += SpectatorControls.Enforce;
        }
        RectTransform Box(Transform parent, string name, Vector2 anchor, Vector2 pos, Vector2 size, Color color, Sprite sprite = null)
        {
            var image = PartyArt.Sheet(parent, name, anchor, pos, size); image.color = color;
            if (sprite != null) image.sprite = sprite;
            return image.rectTransform;
        }
        void ApplyPortraitLayout()
        {
            float size = portraitSizePx;
            for (int i = 0; i < 4; i++)
            {
                if (portraits[i] == null) continue;
                portraits[i].rectTransform.sizeDelta = new Vector2(size, size);
                portraits[i].rectTransform.anchoredPosition = new Vector2(0, size * .5f - 16);
            }
        }
        Image PlainImage(Transform parent, string name, Vector2 pos, Vector2 size)
        {
            var go = new GameObject(name, typeof(RectTransform), typeof(Image)); go.transform.SetParent(parent, false);
            var image = go.GetComponent<Image>(); image.color = Color.white; image.raycastTarget = false;
            image.rectTransform.anchoredPosition = pos; image.rectTransform.sizeDelta = size; return image;
        }
        Text Label(Transform parent, string text, Vector2 pos, Vector2 size, int fontSize, Color color)
        {
            var go = new GameObject("文字", typeof(RectTransform), typeof(Text)); go.transform.SetParent(parent, false);
            var label = go.GetComponent<Text>(); label.font = fontUi != null ? fontUi : font; label.fontSize = fontSize; label.color = color; label.text = text;
            label.supportRichText = false; label.raycastTarget = false; label.fontStyle = fontSize >= 24 ? FontStyle.Bold : FontStyle.Normal;
            label.rectTransform.anchoredPosition = pos; label.rectTransform.sizeDelta = size;
            UiTextLayout.Single(label); return label;
        }
        static void Anchor(RectTransform rect, Vector2 anchor) { rect.anchorMin = rect.anchorMax = anchor; }
        static void Set(Text label, string value) { if (label.text != value) label.text = value; }
        static int Number(string raw, string key) { int.TryParse(UiJson.Pick(raw, key), out int n); return n; }
        static string StateLabel(string state)
        {
            switch (state) { case "THINKING": return "正在思考"; case "READING": return "正在看图"; case "PLACING": return "布置机关"; case "HUMAN_PLACING": return "玩家布置中"; case "HUMAN_RUNNING": return "玩家操盘中"; case "READY": return "已就绪"; case "OFF": return "空席"; case "RUNNING": return Arena.SimultaneousMode ? "同场竞速" : "正在挑战"; case "SUCCESS": return "到达终点"; case "DEAD": return "本轮未过"; case "ERROR": return "暂时离场"; case "KICKED": return "已离场"; default: return "等待上场"; }
        }
        static string Human(string text) { return (text ?? "").Replace("not moving", "无法前进").Replace("skip_round", "本轮弃权").Replace("Falling", "坠落").Replace("stuck", "受阻").Replace("goal", "到旗").Replace("dead", "死亡").Replace("timeout", "超时"); }
        void Apply(string raw)
        {
            connected = UiJson.Member(raw, "running").Length > 0; received = Time.unscaledTime;
            running = UiJson.Pick(raw, "running") == "true"; phaseValue = UiJson.Pick(raw, "phase"); roundValue = Number(raw, "round");
            float.TryParse(UiJson.Pick(raw, "elapsedSeconds"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out elapsed);
            string currentMatch = UiJson.Pick(raw, "matchId");
            if (currentMatch != matchId)
            {
                matchId = currentMatch; resultId = cueId = activeKey = lastSpeaker = lastPlan = planKey = ""; cueUntil = resultUntil = planUntil = 0;
                chatQueue.Clear(); chatIds.Clear(); nextChat = 0;
                foreach (var bubble in bubbles) { bubble.pendingSpeech = false; bubble.until = 0; bubble.group.alpha = 0; }
            }
            Set(title, UiJson.Pick(raw, "matchName")); if (title.text.Length == 0) Set(title, "斗蛐蛐赛场");
            string status = UiJson.Pick(raw, "statusText"); paused = UiJson.Pick(raw, "paused") == "true";
            waitingDecision = false; completed = phaseValue == "DONE" && UiJson.Pick(raw, "headline") == "结束";
            if (previousRound != roundValue)
            {
                chatQueue.Clear(); foreach (var bubble in bubbles) { bubble.pendingSpeech = false; bubble.until = Mathf.Min(bubble.until, Time.unscaledTime + .16f); }
                if (roundValue > 0 && phaseValue == "PLACE" && running) ShowCue("第 " + roundValue + " 轮", roundValue == 1 ? (Arena.SimultaneousMode ? "先摆机关，再同场开跑" : "先摆机关，再轮流开跳") : "机关留下，再来过招", 1.4f);
                previousRound = roundValue;
            }
            Set(phase, paused ? "稍等一下" : phaseValue == "PLACE" ? "搭点新花样" : phaseValue == "PLAY" ? (Arena.SimultaneousMode ? "同场开跑" : "轮流开跳") : status);
            string active = null, activeStatus = ""; int activeIndex = -1, selectedPlayer = Number(raw, "activePlayer");
            string firstThinking = null, firstThinkingStatus = ""; int firstThinkingIdx = -1;
            var waitingNames = new List<string>();
            var players = UiJson.Array(UiJson.Member(raw, "players"));
            for (int i = 0; i < 4; i++)
            {
                bool activeSlot = i < players.Count;
                if (seatRects[i] != null) seatRects[i].gameObject.SetActive(activeSlot);
                if (!activeSlot) { seatPlayers[i] = 0; seatStatuses[i] = "OFF"; seatBaseStates[i] = ""; continue; }
                string player = players[i];
                seatPlayers[i] = Number(player, "player");
                string name = UiJson.Pick(player, "name"), state = UiJson.Pick(player, "status");
                bool isThinkingState = state == "THINKING" || state == "READING" || UiJson.Pick(player, "thinking") == "true";
                if (seatStatuses[i] != state) { seatStatuses[i] = state; seatChanged[i] = Time.unscaledTime; seatStatusAgeBase[i] = 0f; seatStatusAgeAt[i] = Time.unscaledTime; }
                if (float.TryParse(UiJson.Pick(player, "statusAge"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float srvAge) && srvAge >= 0f)
                {
                    seatStatusAgeBase[i] = srvAge;
                    seatStatusAgeAt[i] = Time.unscaledTime;
                }
                int points = Number(player, "score");
                if (seatPoints[i] != points) { seatPoints[i] = points; scoreChanged[i] = Time.unscaledTime; }
                Set(seatNames[i], name); Set(seatScores[i], points.ToString());
                string caption = UiJson.Pick(player, "actionCaption");
                string baseStateText = caption.Length > 0 && state != "RUNNING" && state != "SUCCESS" && state != "DEAD" ? caption : state == "RUNNING" ? (Arena.SimultaneousMode ? (Arena.IsHumanPlayer(seatPlayers[i]) ? "玩家操盘中" : "同场竞速中") : "尝试 " + Number(player, "attempts") + "/" + Number(player, "maxAttempts")) : state == "IDLE" ? (Arena.SimultaneousMode ? "准备中" : "等轮到我") : StateLabel(state);
                seatBaseStates[i] = baseStateText;
                if (isThinkingState)
                {
                    int waitSec = Mathf.Max(0, Mathf.FloorToInt(seatStatusAgeBase[i] + (Time.unscaledTime - seatStatusAgeAt[i])));
                    Set(seatStates[i], waitSec > 0 ? baseStateText + " " + waitSec + "s" : baseStateText + "…");
                    if (name.Length > 0) waitingNames.Add(name);
                    if (firstThinking == null) { firstThinking = player; firstThinkingStatus = state; firstThinkingIdx = i; }
                }
                else
                {
                    Set(seatStates[i], baseStateText);
                }
                seatCharacters[i] = UiJson.Pick(player, "character");
                seatModels[i] = UiJson.Pick(player, "model");
                if (ColorUtility.TryParseHtmlString(UiJson.Pick(player, "color"), out Color color)) { playerColors[i] = color; seatColors[i].color = Color.Lerp(Color.white, color, .68f); thinkingDots[i].color = Color.Lerp(ink, color, .55f); }
                bool selected = selectedPlayer > 0 && Number(player, "player") == selectedPlayer;
                bool fallback = selectedPlayer == 0 && active == null && (isThinkingState || state == "PLACING" || state == "RUNNING" || state == "HUMAN_PLACING" || state == "HUMAN_RUNNING");
                if (selected || fallback) { active = player; activeStatus = state; activeIndex = i; }
            }
            // Never stick on an already-READY seat while another seat is still THINKING/READING!
            if (firstThinking != null && activeStatus != "THINKING" && activeStatus != "READING" && activeStatus != "RUNNING" && activeStatus != "HUMAN_RUNNING")
            {
                active = firstThinking; activeStatus = firstThinkingStatus; activeIndex = firstThinkingIdx;
            }
            waitingSeatLabel = waitingNames.Count > 0 ? string.Join("、", waitingNames) : "";
            selectedSeat = activeIndex;
            string key = roundValue + ":" + activeIndex + ":" + activeStatus + ":" + Number(active ?? "{}", "attempts");
            if (active != null)
            {
                string name = UiJson.Pick(active, "name"); int n = Number(active, "attempts"), max = Number(active, "maxAttempts");
                bool thinking = activeStatus == "THINKING" || activeStatus == "READING";
                bool isHumanPlace = activeStatus == "HUMAN_PLACING";
                bool isHumanRun = activeStatus == "HUMAN_RUNNING";
                Set(stage, isHumanPlace ? "轮到你操作" : (isHumanRun || (Arena.SimultaneousMode && activeStatus == "RUNNING")) ? "同场竞速！" : activeStatus == "RUNNING" ? "正在尝试  " + n + "/" + max : activeStatus == "PLACING" ? "布置机关" : thinking ? (phaseValue == "PLACE" ? "正在挑选道具" : "正在重规划路线…") : activeStatus == "SUCCESS" ? "到旗！" : activeStatus == "DEAD" ? "这次没过去" : "等待下一位");
                if (thinking && waitingSeatLabel.Length > 0)
                {
                    Set(subtitle, "等待: " + waitingSeatLabel);
                }
                else if (isHumanPlace || isHumanRun)
                {
                    Set(subtitle, status.Length > 0 ? status : (name + (isHumanPlace ? " · 请挑选并放下道具" : " · 冲向终点！")));
                }
                else
                {
                    Set(subtitle, name + (activeStatus == "RUNNING" ? (Arena.SimultaneousMode ? " · 全员同场抢旗！" : (max > 0 && n == max ? " · 最后一次机会！" : " · 看它这回怎么跳")) : thinking ? (max > 0 && n == max ? " · 最后一次，得憋个新招" : " · 正在憋个新招") : activeStatus == "PLACING" ? " · 给大伙留点惊喜" : activeStatus == "SUCCESS" ? " · 这条路走通了！" : " · 下一位接着来"));
                }
                string plan = UiJson.Pick(active, "plan");
                ColorUtility.TryParseHtmlString(UiJson.Pick(active, "color"), out Color speakerColor);
                if (plan.Length > 0)
                {
                    lastSpeaker = name; lastPlan = Human(plan); lastSpeakerColor = speakerColor;
                    Set(speaker, name + "的想法");
                    speaker.color = ink; planTape.color = Color.Lerp(Color.white, speakerColor, .6f); Set(intent, "“" + lastPlan + "”");
                    string nextPlan = roundValue + ":" + activeIndex + ":" + n + ":" + plan;
                    if (nextPlan != planKey) { planKey = nextPlan; planUntil = Time.unscaledTime + 6.5f; }
                }
                else if (thinking && lastPlan.Length > 0)
                {
                    // Keep a readable caption while the next decision streams in.
                    // Never show unfinished JSON or attribute the last plan to a new speaker.
                    Set(speaker, lastSpeaker + "刚才的想法"); speaker.color = ink;
                    Set(intent, "“" + lastPlan + "”");
                }
                else
                {
                    Set(speaker, name + (isHumanPlace ? " · 真人操作" : " · 正在打算")); speaker.color = speakerColor;
                    Set(intent, thinking ? "正在想下一步…" : isHumanPlace ? (status.Length > 0 ? status : "请用键鼠挑选并放下机关！") : "本次没有提供一句话打算。");
                }
                if ((activeStatus == "RUNNING" || isHumanRun) && key != activeKey) ShowCue(Arena.SimultaneousMode ? "开跑！" : "开跳！", Arena.SimultaneousMode ? "全员同场冲向终点！" : (name + " · 第 " + n + " 次挑战"), 1.15f);
            }
            else { Set(stage, running ? "选手准备中" : "比赛已结束"); Set(subtitle, status); Set(speaker, "选手打算"); speaker.color = ink; Set(intent, running ? "机关留下，下一位接着挑战。" : "F8 打开赛务台 · 可以再来一场"); }
            activeKey = key;
            string subphase = UiJson.Pick(raw, "subphase");
            if (phaseValue == "PLACE" && subphase == "placement") { Set(stage, "依次布置机关"); Set(subtitle, active != null ? UiJson.Pick(active, "name") + " · " + UiJson.Pick(active, "selectedPiece") : "大家选好了，轮流放上去"); }
            else if (phaseValue == "PLACE" && subphase == "ready") { Set(stage, "准备开跳"); Set(subtitle, "机关摆好了，轮流挑战"); }
            else if (phaseValue == "PLACE" && subphase == "selection" && activeStatus != "THINKING" && activeStatus != "READING") { Set(stage, "正在挑选道具"); Set(subtitle, "选好后，再一起布置机关"); }
            string stakes = UiJson.Pick(raw, "stakes");
            if (phaseValue == "PLAY" && stakes.Length > 0 && active != null && (activeStatus == "RUNNING" || activeStatus == "THINKING" || activeStatus == "READING")) Set(subtitle, UiJson.Pick(active, "name") + " · " + stakes);
            if (paused) { Set(stage, "比赛暂停"); Set(subtitle, "F8 打开赛务台继续"); }
            string decision = UiJson.Member(raw, "decision");
            if (!string.IsNullOrEmpty(decision) && decision != "null") { waitingDecision = true; Set(stage, "等待裁决"); Set(subtitle, UiJson.Pick(decision, "name") + " · F8 处理"); Set(speaker, "赛务提示"); speaker.color = ink; Set(intent, "需要主控处理，按 F8 查看原因和选项。"); }
            string cueData = UiJson.Member(raw, "cue"), nextCue = UiJson.Pick(cueData, "id");
            if (nextCue.Length > 0 && nextCue != cueId) { cueId = nextCue; string detail = UiJson.Pick(cueData, "detailCaption"); ShowCue(UiJson.Pick(cueData, "title"), Human(detail.Length > 0 ? detail : UiJson.Pick(cueData, "detail")), 2.1f); }
            string overlay = UiJson.Member(raw, "overlay"), nextResult = UiJson.Pick(overlay, "id");
            if (UiJson.Pick(overlay, "presentation") == "native") { resultUntil = 0; resultId = nextResult; }
            else if (nextResult.Length > 0 && nextResult != resultId)
            {
                resultId = nextResult; resultUntil = Time.unscaledTime + 3f; Set(resultTitle, UiJson.Pick(overlay, "title")); Set(resultComment, Human(UiJson.Pick(overlay, "commentary")));
                for (int i = 0; i < 4; i++)
                {
                    bool hasRow = i < players.Count;
                    if (resultNames[i] != null) resultNames[i].gameObject.SetActive(hasRow);
                    if (resultScores[i] != null) resultScores[i].gameObject.SetActive(hasRow);
                    if (!hasRow) continue;
                    string p = players[i];
                    Set(resultNames[i], UiJson.Pick(p, "name") + "  本轮 +" + Number(p, "roundScore"));
                    Set(resultScores[i], "累计 " + Number(p, "score") + " 分");
                }
            }
            if (completed) ShowFinal(raw, players);
            pendingTicker = Human(UiJson.Pick(raw, "tickerCaption"));
            if (pendingTicker.Length == 0) pendingTicker = Human(UiJson.Pick(raw, "ticker"));
            foreach (string item in UiJson.Array(UiJson.Member(raw, "chat")))
            {
                string id = UiJson.Pick(item, "id");
                if (id.Length == 0 || !chatIds.Add(id)) continue;
                int chatRound = Number(item, "round"); if (chatRound > 0 && chatRound != roundValue) continue;
                double.TryParse(UiJson.Pick(item, "at"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out double at);
                if (at > 0 && (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds - at > 15) continue;
                if (chatQueue.Count >= 8) chatQueue.Dequeue();
                chatQueue.Enqueue(item);
            }
        }
        void UpdateChat()
        {
            if (chatQueue.Count > 0 && Time.unscaledTime >= nextChat && audience.alpha > .01f && !paused && !completed)
            {
                int occupied = 0;
                foreach (var item in bubbles) if (item.pendingSpeech || item.group.alpha > .01f || Time.unscaledTime < item.until) occupied++;
                int pending = chatQueue.Count;
                while (pending-- > 0 && occupied < 2)
                {
                    string item = chatQueue.Dequeue();
                    double.TryParse(UiJson.Pick(item, "at"), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out double at);
                    if (at > 0 && (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds - at > 24) continue;
                    int player = Number(item, "player"), index = Array.IndexOf(seatPlayers, player);
                    if (player < 1 || index < 0) continue;
                    var bubble = bubbles[index];
                    if (Time.unscaledTime < bubble.until || bubble.group.alpha > .05f) { chatQueue.Enqueue(item); continue; }
                    string text = UiJson.Pick(item, "text"), emoji = UiJson.Pick(item, "emoji");
                    var sprite = ReactionAssets.Get(emoji);
                    if (text.Length == 0 && sprite == null) continue;
                    int target = Array.IndexOf(seatPlayers, Number(item, "to"));
                    Set(bubble.name, target >= 0 ? "对" + seatNames[target].text + "说" : UiJson.Pick(item, "name") + "说");
                    Set(bubble.text, text);
                    if (ColorUtility.TryParseHtmlString(UiJson.Pick(item, "color"), out Color color)) bubble.tape.color = Color.Lerp(Color.white, color, .68f);
                    bubble.emoji.sprite = sprite; bubble.emoji.enabled = sprite != null;
                    if (bubble.emojiBack != null) bubble.emojiBack.enabled = sprite != null;
                    bubble.pendingSpeech = sprite != null && text.Length > 0;
                    bubble.sheet.gameObject.SetActive(sprite == null && text.Length > 0);
                    bubble.sheetPosition = new Vector2(209, 0);
                    bubble.player = player; bubble.reaction = ReactionAssets.Resolve(emoji);
                    bubble.started = Time.unscaledTime; bubble.until = bubble.started + (sprite != null ? 2.4f : 4.6f);
                    occupied++;
                    nextChat = Time.unscaledTime + .35f;
                }
            }
            for (int i = 0; i < bubbles.Length; i++)
            {
                var bubble = bubbles[i];
                if (paused && bubble.until > Time.unscaledTime - Time.unscaledDeltaTime)
                { bubble.until += Time.unscaledDeltaTime; bubble.started += Time.unscaledDeltaTime; }
                if (bubble.pendingSpeech && Time.unscaledTime >= bubble.until && !paused && !completed)
                {
                    bubble.pendingSpeech = false;
                    bubble.emoji.enabled = bubble.emojiBack.enabled = false;
                    bubble.sheet.gameObject.SetActive(true);
                    bubble.started = Time.unscaledTime + .12f;
                    bubble.until = bubble.started + 4.6f;
                }
                float age = Time.unscaledTime - bubble.started, remaining = bubble.until - Time.unscaledTime;
                float alpha = mode == 0 ? Mathf.Clamp01(Mathf.Min(age / .10f, remaining / .22f)) : 0;
                if (alpha <= 0 && bubble.group.alpha <= 0) continue;
                bubble.group.alpha = alpha;
                float t = Mathf.Clamp01(age / .34f), u = t - 1;
                float spring = 1 + 2.65f * u * u * u + 1.65f * u * u;
                float scale = (.18f + .82f * spring) * Mathf.Lerp(.72f, 1, Mathf.Clamp01(remaining / .22f));
                bubble.reactionRoot.localScale = Vector3.one * scale;
                // 对齐卡片中部的桌面，左侧尾尖固定，气泡水平向右展开。
                bubble.reactionRoot.anchoredPosition = new Vector2(66, -12);
                if (bubble.sheet.gameObject.activeSelf) bubble.sheet.anchoredPosition = bubble.sheetPosition + new Vector2(-10 * (1 - t), 0);
            }
        }
        [Serializable] sealed class ReactionInfo
        {
            public int player; public string asset, text, stage; public float alpha, scale, x, y, width, height; public bool textBubble;
        }
        string DescribeReactions()
        {
            var items = new List<string>();
            if (audience == null || audience.alpha < .01f) return "[]";
            foreach (var bubble in bubbles)
            {
                if (bubble.group.alpha < .01f) continue;
                var corners = new Vector3[4]; (bubble.sheet.gameObject.activeSelf ? bubble.sheet : bubble.emoji.rectTransform).GetWorldCorners(corners);
                items.Add(JsonUtility.ToJson(new ReactionInfo { player = bubble.player, asset = bubble.emoji.enabled && bubble.emoji.sprite != null ? bubble.emoji.sprite.name : "", text = bubble.text.text,
                    alpha = bubble.group.alpha, scale = bubble.reactionRoot.localScale.x, x = corners[0].x, y = Screen.height - corners[1].y,
                    width = corners[2].x - corners[0].x, height = corners[2].y - corners[0].y, textBubble = bubble.sheet.gameObject.activeSelf, stage = bubble.sheet.gameObject.activeSelf ? "text" : "emoji" }));
            }
            return "[" + string.Join(",", items) + "]";
        }
        [Serializable] sealed class ActivityInfo { public int player; public bool thinking; public float alpha, frame; }
        string DescribeActivity()
        {
            var items = new List<string>();
            for (int i = 0; i < 4; i++)
            {
                if (seatPlayers[i] <= 0) continue;
                items.Add(JsonUtility.ToJson(new ActivityInfo { player = seatPlayers[i], thinking = seatStatuses[i] == "THINKING" || seatStatuses[i] == "READING", alpha = thinkingGroups[i].alpha, frame = thinkingDots[i].Frame }));
            }
            return "[" + string.Join(",", items) + "]";
        }
        void AnimateSeats()
        {
            bool tickLabels = Time.unscaledTime >= nextThinkTick;
            if (tickLabels) nextThinkTick = Time.unscaledTime + 0.5f;
            float pulse = 0.5f + 0.5f * Mathf.Sin(Time.unscaledTime * 4.2f);
            for (int i = 0; i < 4; i++)
            {
                bool thinking = seatStatuses[i] == "THINKING" || seatStatuses[i] == "READING";
                float target = thinking && !paused && !waitingDecision && !completed && mode == 0 && audience.alpha > .01f ? 1 : 0;
                thinkingGroups[i].alpha = Mathf.MoveTowards(thinkingGroups[i].alpha, target, Time.unscaledDeltaTime * 9);
                thinkingDots[i].enabled = thinkingGroups[i].alpha > .001f;
                if (tickLabels && thinking && !string.IsNullOrEmpty(seatBaseStates[i]))
                {
                    int waitSec = Mathf.Max(0, Mathf.FloorToInt(seatStatusAgeBase[i] + (Time.unscaledTime - seatStatusAgeAt[i])));
                    Set(seatStates[i], waitSec > 0 ? seatBaseStates[i] + " " + waitSec + "s" : seatBaseStates[i] + "…");
                }
                bool highlight = i == selectedSeat || thinking || (Arena.SimultaneousMode && (seatStatuses[i] == "RUNNING" || seatStatuses[i] == "HUMAN_RUNNING" || seatStatuses[i] == "HUMAN_PLACING"));
                Color tint = seatStatuses[i] == "SUCCESS"
                    ? new Color(1, .94f, .66f)
                    : thinking
                        ? Color.Lerp(paper, playerColors[i], .14f + .16f * pulse)
                        : highlight ? Color.Lerp(paper, playerColors[i], .16f) : paper;
                seatCards[i].color = Color.Lerp(seatCards[i].color, tint, 1 - Mathf.Exp(-Time.unscaledDeltaTime * 10));
                float age = Time.unscaledTime - seatChanged[i];
                float pop = seatStatuses[i] == "RUNNING" || seatStatuses[i] == "SUCCESS" ? Mathf.Sin(Mathf.Clamp01(age / .36f) * Mathf.PI) * .045f : 0;
                seatRects[i].localScale = Vector3.one * (1 + pop);
                float scoreAge = Mathf.Clamp01((Time.unscaledTime - scoreChanged[i]) / .5f);
                seatScores[i].rectTransform.localScale = Vector3.one * (1 + Mathf.Sin(scoreAge * Mathf.PI) * .22f);
            }
        }
        void ShowFinal(string raw, List<string> players)
        {
            var ranked = new List<string>(players);
            ranked.Sort((a, b) => Number(b, "score").CompareTo(Number(a, "score")));
            int best = ranked.Count > 0 ? Number(ranked[0], "score") : 0;
            var winners = ranked.FindAll(p => Number(p, "score") == best);
            Set(resultTitle, best == 0 ? "这场，谁也没过去！" : winners.Count == 1 ? "本场冠军 · " + UiJson.Pick(winners[0], "name") : "势均力敌，并列领先！");
            int rank = 1;
            for (int i = 0; i < 4; i++)
            {
                bool hasRow = i < ranked.Count;
                if (resultNames[i] != null) resultNames[i].gameObject.SetActive(hasRow);
                if (resultScores[i] != null) resultScores[i].gameObject.SetActive(hasRow);
                if (!hasRow) continue;
                string p = ranked[i];
                if (i > 0 && Number(p, "score") != Number(ranked[i - 1], "score")) rank = i + 1;
                Set(resultNames[i], (best == 0 ? "" : "第 " + rank + " 名  ") + UiJson.Pick(p, "name"));
                Set(resultScores[i], Number(p, "score") + " 分");
            }
            Set(resultComment, "打完 " + roundValue + " 轮 · F8 打开赛务本，再来一场");
            Set(stage, "比赛结束"); Set(subtitle, UiJson.Pick(raw, "statusText"));
            Set(phase, "比赛结束");
            if (best == 0 || winners.Count > 1) Set(subtitle, best == 0 ? "都没到旗，下场再较量" : "同分选手共享本场最高分");
            resultUntil = float.PositiveInfinity; planUntil = cueUntil = 0;
        }
        void LateUpdate() { SpectatorControls.Tick(Arena.SessionActive && !Arena.HasHumanPlayer && connected && Time.unscaledTime - received < 6 && (running || completed)); }
        static readonly KeyCode[] EmoteKeys = { KeyCode.F1, KeyCode.F2, KeyCode.F3, KeyCode.F4, KeyCode.F5, KeyCode.F6 };
        static readonly string[] EmoteCodes = { "lol", "playingcool", "scared", "dying", "respect", "call" };
        float lastHumanEmoteAt;
        void CheckHumanEmoteHotkeys()
        {
            if (Time.unscaledTime - lastHumanEmoteAt < 1.2f) return;
            for (int i = 0; i < EmoteKeys.Length; i++)
            {
                if (!Input.GetKeyDown(EmoteKeys[i])) continue;
                lastHumanEmoteAt = Time.unscaledTime;
                int humanPlayer = 1;
                foreach (int h in Arena.HumanPlayers) { humanPlayer = h; break; }
                string code = EmoteCodes[i];
                System.Threading.ThreadPool.QueueUserWorkItem(_ =>
                {
                    try { HudPanel.Http("POST", "http://127.0.0.1:28900/api/emote", "{\"player\":" + humanPlayer + ",\"emoji\":\"" + code + "\"}", 3000); }
                    catch (Exception) { }
                });
                break;
            }
        }
        void OnDestroy() { Canvas.willRenderCanvases -= SpectatorControls.Enforce; SpectatorControls.Tick(false); }
        void ShowCue(string titleText, string detail, float seconds) { Set(cueTitle, titleText); Set(cueDetail, detail); cueUntil = Time.unscaledTime + seconds; }
        void Update()
        {
            if (!Arena.SessionActive) { if (audience != null) audience.alpha = 0; return; }
            if (canvas == null)
            {
                if (latest.Length == 0 || Time.unscaledTime < nextBuild) return;
                nextBuild = Time.unscaledTime + 1;
                if (!BorrowArt()) return;
                Build();
            }
            if (Input.GetKeyDown(KeyCode.F7)) CycleMode();
            if (!HudPanel.Open && Arena.HasHumanPlayer) CheckHumanEmoteHotkeys();
            if (seen != revision) { seen = revision; Apply(latest); }
            if (portraitSizeDirty) { portraitSizeDirty = false; ApplyPortraitLayout(); }
            bool visible = connected && !HudPanel.Open && (running || phaseValue == "PLACE" || phaseValue == "PLAY" || resultUntil > Time.unscaledTime);
            audience.alpha = visible && !NativeScoreboard.Active ? 1 : 0;
            stage.transform.parent.gameObject.SetActive(mode == 0); intent.transform.parent.gameObject.SetActive(mode == 0);
            planGroup.alpha = Mathf.MoveTowards(planGroup.alpha, Time.unscaledTime < planUntil ? 1 : 0, Time.unscaledDeltaTime * 4);
            UpdateChat();
            AnimateSeats();
            cue.alpha = Mathf.MoveTowards(cue.alpha, mode != 2 && Time.unscaledTime < cueUntil ? 1 : 0, Time.unscaledDeltaTime * 6);
            cuePanel.localScale = Vector3.one * Mathf.Lerp(.94f, 1, cue.alpha);
            result.alpha = Mathf.MoveTowards(result.alpha, Time.unscaledTime < resultUntil ? 1 : 0, Time.unscaledDeltaTime * 4);
            resultPanel.localScale = Vector3.one * Mathf.Lerp(.94f, 1, result.alpha);
            if (Time.unscaledTime > nextTicker)
            {
                nextTicker = Time.unscaledTime + 3; ticker = pendingTicker;
                if (ticker.Length > 32) ticker = ticker.Substring(0, 31) + "…";
                Set(commentary, ticker);
            }
            if (Time.unscaledTime - received > 6) { Set(phase, "赛务连接中断，正在重连…"); cueUntil = 0; }
            if (Time.unscaledTime > nextClock)
            {
                nextClock = Time.unscaledTime + 1;
                int seconds = Mathf.Max(0, (int)(elapsed + (running ? Time.unscaledTime - received : 0)));
                Set(round, "第 " + roundValue + " 轮 · " + (seconds / 60).ToString("00") + ":" + (seconds % 60).ToString("00"));
            }
            if (Time.unscaledTime > nextPortrait)
            {
                nextPortrait = Time.unscaledTime + 1;
                if (portraitLibrary == null) { var libraries = Resources.FindObjectsOfTypeAll<CharacterSpriteManager>(); if (libraries.Length > 0) portraitLibrary = libraries[0]; }
                bool modeChanged = portraitModeApplied != portraitMode;
                portraitModeApplied = portraitMode;
                for (int i = 0; i < 4; i++)
                {
                    string wanted = seatCharacters[i];
                    var player = seatPlayers[i] > 0 ? GameApi.FindPlayer(seatPlayers[i]) : null;
                    if (player != null && player.CharacterInstance != null) wanted = player.CharacterInstance.CharacterSprite.ToString();
                    if (!modeChanged && assignedCharacters[i] == wanted && portraits[i].sprite != null) continue;
                    Sprite sprite = null;
                    bool flip = false, chibi = false;
                    if (portraitMode != 0)
                    {
                        string vendor = PortraitAssets.Vendor(seatModels[i], seatNames[i].text);
                        sprite = portraitMode == 2 ? PortraitAssets.ChibiPortrait(vendor) : null;
                        chibi = sprite != null;
                        // Q版娘化统一翻转朝右、面向赛场；豆包吉祥物保持原方向
                        flip = chibi && vendor != "doubao";
                        if (sprite == null) sprite = PortraitAssets.Logo(vendor);
                    }
                    if (sprite == null && portraitLibrary != null && Enum.TryParse(wanted, true, out Character.Animals animal) && animal != Character.Animals.NONE)
                        sprite = portraitLibrary.GetCharacterSprites(animal)?.Portrait;
                    portraits[i].rectTransform.localScale = new Vector3(flip ? -1f : 1f, 1f, 1f);
                    portraits[i].sprite = sprite;
                    portraits[i].enabled = sprite != null;
                    assignedCharacters[i] = wanted;
                }
            }
        }
    }
}
