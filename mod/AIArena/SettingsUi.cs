using System;
using System.Collections;
using System.Collections.Generic;
using System.Text;
using HarmonyLib;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>
    /// F8 match desk. Built with the game's uGUI font and button art when those
    /// objects exist in the loaded scene.
    /// </summary>
    internal partial class SettingsUi : MonoBehaviour
    {
        static SettingsUi instance;
        internal static void CloseForReplay() { if (HudPanel.Open && instance != null) instance.Toggle(); }
        void Awake() { instance = this; ArenaDisplaySettings.Restore(); }
        [Serializable] class UiRect { public string kind, label; public bool active; public float x, y, width, height; }
        internal static string Describe()
        {
            var self = instance;
            if (self == null || self.curtain == null) return "{\"open\":false,\"display\":" + ArenaDisplaySettings.Describe() + ",\"broadcast\":" + NativeArenaUi.Describe() + ",\"nameplates\":" + HudPanel.Describe() + "}";
            var items = new List<UiRect>();
            foreach (var rect in self.curtain.GetComponentsInChildren<RectTransform>(true))
            {
                var button = rect.GetComponent<Button>();
                if (rect != self.panel && button == null) continue;
                var corners = new Vector3[4]; rect.GetWorldCorners(corners);
                var label = button != null ? button.GetComponentInChildren<Text>() : null;
                items.Add(new UiRect { kind = button != null ? "button" : "panel", label = label != null ? label.text : "", active = rect.gameObject.activeInHierarchy,
                    x = corners[0].x, y = Screen.height - corners[1].y, width = corners[2].x - corners[0].x, height = corners[2].y - corners[0].y });
            }
            var info = new StringBuilder();
            info.Append("{\"open\":").Append(HudPanel.Open ? "true" : "false");
            info.Append(",\"sessionActive\":").Append(Arena.SessionActive ? "true" : "false");
            info.Append(",\"display\":").Append(ArenaDisplaySettings.Describe());
            info.Append(",\"timeScale\":").Append(Time.timeScale.ToString(System.Globalization.CultureInfo.InvariantCulture));
            var rules = GameSettings.GetInstance();
            info.Append(",\"placementTimer\":").Append(rules != null && rules.UsePlaceTimer ? "true" : "false");
            info.Append(",\"eventSystem\":\"").Append(HudPanel.Escape(EventSystem.current != null ? EventSystem.current.name : "")).Append("\"");
            info.Append(",\"applicationFocused\":").Append(Application.isFocused ? "true" : "false");
            info.Append(",\"eventSystemFocused\":").Append(EventSystem.current != null && EventSystem.current.isFocused ? "true" : "false");
            info.Append(",\"inputModule\":\"").Append(EventSystem.current != null && EventSystem.current.currentInputModule != null ? EventSystem.current.currentInputModule.GetType().Name : "").Append("\"");
            var pointer = self.ownEvents != null ? self.ownEvents.GetComponent<PanelPointerInput>() : null;
            Vector2 pointerPosition = pointer != null ? pointer.mousePosition : (Vector2)Input.mousePosition;
            info.Append(",\"uiMouse\":[").Append(pointerPosition.x).Append(',').Append(pointerPosition.y).Append(']');
            info.Append(",\"mouse\":[").Append(Input.mousePosition.x).Append(',').Append(Input.mousePosition.y).Append(']');
            var hits = new List<RaycastResult>();
            if (EventSystem.current != null) EventSystem.current.RaycastAll(new PointerEventData(EventSystem.current) { position = pointerPosition }, hits);
            info.Append(",\"pointerHit\":\"").Append(HudPanel.Escape(hits.Count > 0 ? hits[0].gameObject.name : "")).Append("\"");
            var hovered = hits.Count > 0 ? hits[0].gameObject.GetComponentInChildren<Text>() : null;
            info.Append(",\"pointerLabel\":\"").Append(HudPanel.Escape(hovered != null && hovered.GetComponentInParent<InputField>() == null ? hovered.text : "")).Append("\"");
            info.Append(",\"alpha\":").Append(self.curtain.alpha.ToString(System.Globalization.CultureInfo.InvariantCulture));
            info.Append(",\"font\":\"").Append(HudPanel.Escape(self.uiFont != null ? self.uiFont.name : "")).Append("\",\"elements\":[");
            for (int i = 0; i < items.Count; i++) { if (i > 0) info.Append(','); info.Append(JsonUtility.ToJson(items[i])); }
            info.Append("],\"characters\":[");
            bool first = true;
            foreach (var player in GameApi.GetPlayers(GameApi.CurrentGame()))
            {
                var ch = player != null ? player.CharacterInstance : null;
                if (ch == null) continue;
                if (!first) info.Append(','); first = false;
                info.Append("{\"player\":").Append(player.networkNumber)
                    .Append(",\"enabled\":").Append(ch.Enabled ? "true" : "false")
                    .Append(",\"rendered\":").Append(ch.SpriteRenderer != null && ch.SpriteRenderer.enabled ? "true" : "false")
                    .Append(",\"feetCollision\":").Append(ch.FeetPhysicsCollider.GetComponent<Collider2D>().enabled ? "true" : "false")
                    .Append('}');
            }
            return info.Append("],\"broadcast\":").Append(NativeArenaUi.Describe())
                .Append(",\"nameplates\":").Append(HudPanel.Describe())
                .Append(",\"labels\":").Append(UiTextLayout.Describe(self.curtain.transform)).Append('}').ToString();
        }
        const string Orchestrator = "http://127.0.0.1:28900";
        static readonly string[] Providers = { "human", "jev", "fake", "mcp", "openai", "anthropic", "compatible", "off" };
        static readonly string[] ProviderLabels = { "真人玩家", "Jev 超快 AI (LAN)", "本地 AI", "外部 MCP Agent", "OpenAI", "Anthropic", "OpenAI 兼容", "空席不上场" };
        static readonly string[] PlayModes = { "simultaneous", "turn_based" };
        static readonly string[] PlayModeLabels = { "同场共玩", "轮流回合" };
        static readonly string[] Animals = { "CHICKEN", "HORSE", "SHEEP", "RACCOON", "CHAMELEON", "SQUIRREL", "ROBOT", "ELEPHANT", "MONKEY", "SNAKE", "HIPPO", "TURTLE", "PANDA", "FOX", "PLATYPUS" };
        static readonly string[] AnimalLabels = { "鸡", "马", "绵羊", "浣熊", "变色龙", "松鼠", "兔子", "大象", "猴子", "蛇", "河马", "乌龟", "熊猫", "狐狸", "鸭嘴兽" };
        static readonly string[] Levels = { "FARM", "ROOFTOPS", "WATERFALL", "WINDMILL", "PYRAMID", "METALPLANT" };
        static readonly string[] LevelLabels = { "农场", "屋顶", "瀑布", "风车", "金字塔", "金属工厂" };
        static string DisplayValue(string value, string[] keys, string[] labels) { int i = Array.IndexOf(keys, value); return i >= 0 ? labels[i] : value; }

        CanvasGroup curtain;
        RectTransform panel;
        Text modeText;
        Text footerStatus;
        Text saveNote;
        Button startButton;
        Text startLabel;
        GameObject settingsPage;
        GameObject statusPage;
        RectTransform statusList;
        RectTransform popup;
        bool settingsLoaded;
        bool showingSettings = false;
        bool pollBusy;
        readonly Text[] statusLabels = new Text[4];
        readonly Image[] statusColors = new Image[4];
        readonly List<InputField> inputOrder = new List<InputField>();
        Text pauseLabel;
        Text recentEvents;
        GameObject decisionBox;
        Text decisionText;
        string decisionId = "";
        EventSystem ownEvents;
        EventSystem previousEvents;
        float anim;
        bool animOpen;
        string pendingConfig;
        string pendingState;
        string pendingNote;
        Seat[] seats = new Seat[4];
        InputField roundsInput;
        InputField attemptsInput;
        InputField winInput;
        InputField budgetInput;
        InputField thinkInput;
        Text thinkLimitLabel, roundLimitLabel;
        bool thinkLimitEnabled = true, roundLimitEnabled = true;
        InputField decisionInput;
        InputField retryInput;
        InputField bombStreakInput;
        InputField bombCountInput;
        Text portraitModeLabel;
        InputField portraitSizeInput;
        Text fullscreenLabel;
        Text resolutionLabel;
        Text banterLabel;
        Text visualReviewLabel;
        bool visualReviewEnabled = true;
        bool banterEnabled, advancedExpanded;
        readonly List<GameObject> advancedRows = new List<GameObject>();
        Text levelLabel;
        string levelValue = "FARM";
        Text playModeLabel;
        string playModeValue = "simultaneous";
        string statusText = "未开始";
        bool running;
        bool canStart = true;
        Font uiFont;
        Sprite skin;
        Sprite paperSkin;
        Color paper;
        Color ink;
        Color buttonColor;
        Color fieldColor;

        class Seat
        {
            public GameObject editor;
            public string id = "";
            public string provider = "fake";
            public string character = "SNAKE";
            public string thinkingJson = "null", reasoningEffort = "";
            public InputField name;
            public InputField color;
            public InputField model;
            public InputField url;
            public InputField key;
            public InputField persona;
            public volatile string pendingTestResult;
            public Text providerLabel;
            public Text characterLabel;
            public Text testResult;
            public Image swatch;
            public Text hint;
            public Text thinkingLabel, effortLabel;
        }

        void Update()
        {
            if (Input.GetKeyDown(KeyCode.F8)) Toggle();
            if (HudPanel.Open && Input.GetKeyDown(KeyCode.Escape))
            { if (characterPicker != null && characterPicker.activeSelf) characterPicker.SetActive(false); else Toggle(); }
            if (HudPanel.Open && showingSettings && Input.GetKeyDown(KeyCode.Return)) Save();
            if (HudPanel.Open && showingSettings && Input.GetKeyDown(KeyCode.Tab))
            {
                int current = inputOrder.FindIndex(f => f.isFocused);
                for (int n = 1; n <= inputOrder.Count; n++)
                {
                    var next = inputOrder[(current + n + inputOrder.Count) % inputOrder.Count];
                    if (next.interactable && next.gameObject.activeInHierarchy) { next.Select(); next.ActivateInputField(); break; }
                }
            }
            if (pendingNote != null) { saveNote.text = pendingNote; pendingNote = null; }
            foreach (var seat in seats)
                if (seat != null && seat.pendingTestResult != null) { seat.testResult.text = seat.pendingTestResult; seat.pendingTestResult = null; }
            if (pendingConfig != null) { string raw = pendingConfig; pendingConfig = null; ApplyConfig(raw); }
            if (pendingState != null) { string raw = pendingState; pendingState = null; ApplyState(raw); }
            UpdateEntry();
            if (resolutionLabel != null) resolutionLabel.text = ArenaDisplaySettings.ResolutionLabel;
            if (fullscreenLabel != null) fullscreenLabel.text = Screen.fullScreen ? "切换窗口" : "切换全屏";
            if (curtain == null) return;
            float target = animOpen ? 1f : 0f;
            anim = Mathf.MoveTowards(anim, target, Time.unscaledDeltaTime / 0.15f);
            curtain.alpha = anim;
            curtain.blocksRaycasts = HudPanel.Open;
            HudPanel.CaptureBlocked = anim > 0f || HudPanel.Open;
            panel.localScale = Vector3.one * Mathf.Lerp(0.92f, 1f, anim);
            if (!animOpen && anim <= 0f) curtain.gameObject.SetActive(false);
        }

        void LateUpdate()
        {
            if (HudPanel.Open && ownEvents != null && EventSystem.current != ownEvents)
            {
                previousEvents = EventSystem.current;
                if (previousEvents != null) previousEvents.enabled = false;
                ownEvents.gameObject.SetActive(true); ownEvents.enabled = true; EventSystem.current = ownEvents;
            }
            if (curtain != null && HudPanel.Open && animOpen) curtain.gameObject.SetActive(true);
            if (panel == null) return;
            var canvasRect = curtain.GetComponent<RectTransform>().rect;
            float w = Mathf.Min(1120f, canvasRect.width - 40f);
            float h = Mathf.Min(680f, canvasRect.height - 40f);
            panel.sizeDelta = new Vector2(w, h);
            Vector2 pos = panel.anchoredPosition;
            float limitX = Mathf.Max(0f, (canvasRect.width - w) * 0.5f);
            float limitY = Mathf.Max(0f, (canvasRect.height - h) * 0.5f);
            panel.anchoredPosition = new Vector2(Mathf.Clamp(pos.x, -limitX, limitX), Mathf.Clamp(pos.y, -limitY, limitY));
        }

        void Toggle()
        {
            if (curtain == null) Build();
            HudPanel.Open = !HudPanel.Open;
            animOpen = HudPanel.Open;
            if (!HudPanel.Open) confirmEntry = false;
            if (!HudPanel.Open && characterPicker != null) characterPicker.SetActive(false);
            if (!HudPanel.Open && popup != null) popup.gameObject.SetActive(false);
            if (HudPanel.Open)
            {
                previousEvents = EventSystem.current;
                if (previousEvents != null && previousEvents != ownEvents) previousEvents.enabled = false;
                ownEvents.gameObject.SetActive(true);
                EventSystem.current = ownEvents;
            }
            else
            {
                ownEvents.SetSelectedGameObject(null);
                ownEvents.gameObject.SetActive(false);
                if (previousEvents != null)
                {
                    previousEvents.enabled = true;
                    EventSystem.current = previousEvents;
                }
                else
                {
                    foreach (var es in FindObjectsOfType<EventSystem>())
                    {
                        if (es != null && es != ownEvents)
                        {
                            es.enabled = true;
                            EventSystem.current = es;
                            break;
                        }
                    }
                }
                Arena.ReleaseStaleLockedInputField();
            }
            if (HudPanel.Open)
            {
                curtain.gameObject.SetActive(true);
                if (!settingsLoaded) EnsureService();
                if (portraitModeLabel != null) portraitModeLabel.text = NativeArenaUi.PortraitModeLabel;
                if (portraitSizeInput != null && !portraitSizeInput.isFocused) portraitSizeInput.text = ((int)NativeArenaUi.PortraitSizePx).ToString();
                if (fullscreenLabel != null) fullscreenLabel.text = Screen.fullScreen ? "切换窗口" : "切换全屏";
                RefreshHome();
                ClickSound();
            }
        }

        void Build()
        {
            BorrowArt();
            EnsureEventSystem();
            var root = new GameObject("AIArenaDesk", typeof(Canvas), typeof(CanvasScaler), typeof(GraphicRaycaster));
            root.transform.SetParent(transform, false);
            var canvas = root.GetComponent<Canvas>();
            canvas.renderMode = RenderMode.ScreenSpaceOverlay;
            canvas.sortingOrder = 5000;
            var scaler = root.GetComponent<CanvasScaler>();
            scaler.uiScaleMode = CanvasScaler.ScaleMode.ScaleWithScreenSize;
            scaler.referenceResolution = new Vector2(1280f, 800f);
            scaler.matchWidthOrHeight = .5f;
            root.AddComponent<Image>().color = new Color(0, 0, 0, .58f);
            curtain = root.AddComponent<CanvasGroup>();
            curtain.alpha = 0f;
            curtain.gameObject.SetActive(false);

            panel = Box(root.transform, "panel", paper);
            panel.anchorMin = panel.anchorMax = new Vector2(0.5f, 0.5f);
            panel.pivot = new Vector2(0.5f, 0.5f);
            panel.sizeDelta = new Vector2(1000f, 800f);
            var shadow = panel.gameObject.AddComponent<Shadow>();
            shadow.effectColor = new Color(0, 0, 0, .5f); shadow.effectDistance = new Vector2(0, -9);
            var outline = panel.gameObject.AddComponent<Outline>();
            outline.effectColor = new Color(.16f, .14f, .12f); outline.effectDistance = new Vector2(3, -3);
            panel.GetComponent<Image>().sprite = HudPanel.RoundedSprite();
            panel.GetComponent<Image>().type = Image.Type.Sliced;
            panel.GetComponent<Image>().color = paper;
            outline.effectColor = new Color(.16f, .20f, .17f); outline.effectDistance = new Vector2(4, -4);
            BuildSidebar();
            contentPanel = new GameObject("主内容区", typeof(RectTransform)).GetComponent<RectTransform>();
            contentPanel.SetParent(panel, false); Stretch(contentPanel);
            contentPanel.offsetMin = new Vector2(246, 24); contentPanel.offsetMax = new Vector2(-28, -24);
            var layout = contentPanel.gameObject.AddComponent<VerticalLayoutGroup>();
            layout.spacing = 10; layout.childControlWidth = layout.childControlHeight = true; layout.childForceExpandHeight = false;
            var header = Row(contentPanel, 38);
            pageHeading = Label(header, "观赛大厅", 340, 26, FontStyle.Normal);
            modeText = Label(header, "", 250, 15, FontStyle.Normal);
            var close = MakeButton(header, "返回游戏 ×", 130, Toggle); Quiet(close);
            var headerHit = header.gameObject.AddComponent<Image>(); headerHit.color = Color.clear;
            var drag = header.gameObject.AddComponent<DragHeader>(); drag.panel = panel;

            settingsPage = new GameObject("settings", typeof(RectTransform));
            settingsPage.transform.SetParent(contentPanel, false);
            var settingsLe = settingsPage.AddComponent<LayoutElement>();
            settingsLe.flexibleHeight = 1f;
            var scroll = settingsPage.AddComponent<ScrollRect>();
            scroll.horizontal = false;
            scroll.movementType = ScrollRect.MovementType.Clamped;
            scroll.scrollSensitivity = 36f;
            var viewport = Box(settingsPage.transform, "view", new Color(0f, 0f, 0f, 0.01f));
            Stretch(viewport);
            viewport.gameObject.AddComponent<RectMask2D>();
            scroll.viewport = viewport;
            var content = new GameObject("content", typeof(RectTransform)).GetComponent<RectTransform>();
            content.SetParent(viewport, false);
            content.anchorMin = new Vector2(0f, 1f);
            content.anchorMax = new Vector2(1f, 1f);
            content.pivot = new Vector2(0.5f, 1f);
            content.sizeDelta = Vector2.zero;
            content.anchoredPosition = Vector2.zero;
            var v = content.gameObject.AddComponent<VerticalLayoutGroup>();
            v.spacing = 6f;
            v.childControlWidth = true;
            v.childControlHeight = true;
            v.childForceExpandHeight = false;
            var fit = content.gameObject.AddComponent<ContentSizeFitter>();
            fit.verticalFit = ContentSizeFitter.FitMode.PreferredSize;
            scroll.content = content;

            Label(content, "设置好一次，以后直接开赛", 860, 25, FontStyle.Bold).GetComponent<LayoutElement>().preferredHeight = 40;
            var explanation = Label(content, "选择下方一个席位来编辑。修改后保存；比赛中修改将在下一场生效。", 860, 17, FontStyle.Normal);
            UiTextLayout.Multiline(explanation); explanation.GetComponent<LayoutElement>().preferredHeight = 46;
            var rules = Row(content, 42f);
            Label(rules, "本场规则", 90, 18, FontStyle.Bold);
            Label(rules, "打几轮", 58, 16, FontStyle.Normal);
            roundsInput = Field(rules, "12", 48);
            Label(rules, "每轮机会", 72, 16, FontStyle.Normal);
            attemptsInput = Field(rules, "3", 48);
            var extraRules = Row(content, 42);
            Label(extraRules, "关卡", 90, 16, FontStyle.Normal);
            levelLabel = MakeButton(extraRules, "农场", 120, () => OpenList(levelLabel.rectTransform, LevelLabels, value => { levelValue = Levels[Array.IndexOf(LevelLabels, value)]; levelLabel.text = value; })); Quiet(levelLabel);
            Label(extraRules, "获胜分数", 90, 16, FontStyle.Normal);
            winInput = Field(extraRules, "40", 64);
            Label(extraRules, "达到此分数可提前结束", 250, 14, FontStyle.Normal);

            var modeRow = Row(content, 42);
            Label(modeRow, "比赛赛制", 90, 16, FontStyle.Bold);
            playModeLabel = MakeButton(modeRow, "同场共玩", 140, () => OpenList(playModeLabel.rectTransform, PlayModeLabels, value =>
            {
                int idx = Array.IndexOf(PlayModeLabels, value);
                playModeValue = idx >= 0 ? PlayModes[idx] : "simultaneous";
                playModeLabel.text = value;
                RefreshHome();
            }));
            Quiet(playModeLabel);
            Label(modeRow, "同场共玩：多 AI 同屏混战或我+AI共玩；轮流回合：经典逐个尝试", 520, 14, FontStyle.Normal);

            var thinkingTime = Row(content, 42);
            Label(thinkingTime, "思考时间", 90, 16, FontStyle.Bold);
            thinkLimitLabel = MakeButton(thinkingTime, "限时：开启", 140, () => { thinkLimitEnabled = !thinkLimitEnabled; RefreshTimeLimits(); });
            Quiet(thinkLimitLabel);
            Label(thinkingTime, "上限（秒）", 90, 14, FontStyle.Normal);
            thinkInput = Field(thinkingTime, "50", 76);
            Label(thinkingTime, "关闭后一直等模型完成；仍可停止比赛", 300, 14, FontStyle.Normal);
            var roundTime = Row(content, 42);
            Label(roundTime, "整轮时间", 90, 16, FontStyle.Bold);
            roundLimitLabel = MakeButton(roundTime, "限时：开启", 140, () => { roundLimitEnabled = !roundLimitEnabled; RefreshTimeLimits(); });
            Quiet(roundLimitLabel);
            Label(roundTime, "上限（秒）", 90, 14, FontStyle.Normal);
            budgetInput = Field(roundTime, "480", 76);
            Label(roundTime, "长思考建议关闭两项；保存后用于后续思考", 310, 14, FontStyle.Normal);

            Text advancedLabel = null;
            advancedLabel = MakeButton(content, "高级参数  ▸", 180, () =>
            {
                advancedExpanded = !advancedExpanded;
                foreach (var row in advancedRows) row.SetActive(advancedExpanded);
                advancedLabel.text = advancedExpanded ? "高级参数  ▾" : "高级参数  ▸";
            });
            Quiet(advancedLabel);
            var paceRules = Row(content, 42);
            advancedRows.Add(paceRules.gameObject); paceRules.gameObject.SetActive(false);
            Label(paceRules, "节奏（秒）", 90, 16, FontStyle.Bold);
            Label(paceRules, "裁决窗口", 72, 14, FontStyle.Normal);
            decisionInput = Field(paceRules, "20", 48);
            Label(paceRules, "模型重试", 72, 14, FontStyle.Normal);
            retryInput = Field(paceRules, "3", 40);

            var bombRules = Row(content, 42);
            advancedRows.Add(bombRules.gameObject); bombRules.gameObject.SetActive(false);
            Label(bombRules, "保底炸弹", 90, 16, FontStyle.Bold);
            Label(bombRules, "连败几轮必出", 100, 14, FontStyle.Normal);
            bombStreakInput = Field(bombRules, "1", 40);
            Label(bombRules, "每次几颗", 72, 14, FontStyle.Normal);
            bombCountInput = Field(bombRules, "2", 40);
            Label(bombRules, "连败 = 无人到旗；轮数填 0 关闭保底", 260, 13, FontStyle.Normal);

            var lookRules = Row(content, 42);
            Label(lookRules, "观赛外观", 90, 16, FontStyle.Bold);
            Label(lookRules, "头像样式", 72, 14, FontStyle.Normal);
            portraitModeLabel = MakeButton(lookRules, NativeArenaUi.PortraitModeLabel, 130, () => { NativeArenaUi.CyclePortraitMode(); portraitModeLabel.text = NativeArenaUi.PortraitModeLabel; });
            Quiet(portraitModeLabel);
            Label(lookRules, "头像大小", 72, 14, FontStyle.Normal);
            portraitSizeInput = Field(lookRules, "84", 56);
            portraitSizeInput.onValueChanged.AddListener(value => { int n; if (int.TryParse(value, out n)) NativeArenaUi.SetPortraitSize(n); });
            Label(lookRules, "60～120", 60, 13, FontStyle.Normal);
            Label(lookRules, "数字直填即时生效", 130, 13, FontStyle.Normal);

            var displayRules = Row(content, 42);
            Label(displayRules, "画面清晰度", 90, 16, FontStyle.Bold);
            Label(displayRules, "分辨率", 72, 14, FontStyle.Normal);
            resolutionLabel = MakeButton(displayRules, ArenaDisplaySettings.ResolutionLabel, 160, () =>
                OpenList(resolutionLabel.rectTransform, new[] { "1280 × 720", "1600 × 900", "1920 × 1080", "2560 × 1440" }, value =>
                {
                    string[] size = value.Split('×');
                    ArenaDisplaySettings.SetResolution(int.Parse(size[0].Trim()), int.Parse(size[1].Trim()));
                }));
            Quiet(resolutionLabel);
            fullscreenLabel = MakeButton(displayRules, Screen.fullScreen ? "切换窗口" : "切换全屏", 110, ArenaDisplaySettings.ToggleWindowMode);
            Quiet(fullscreenLabel);
            Label(displayRules, "即时生效并记住；1080p 起更清晰", 300, 13, FontStyle.Normal);

            var chatRules = Row(content, 42);
            Label(chatRules, "对局互动", 90, 16, FontStyle.Bold);
            banterLabel = MakeButton(chatRules, "额外互聊：关闭", 170, () =>
            { banterEnabled = !banterEnabled; banterLabel.text = banterEnabled ? "额外互聊：开启" : "额外互聊：关闭"; });
            Quiet(banterLabel);
            Label(chatRules, "默认关闭省 token；行动自带的短句和表情仍显示", 470, 13, FontStyle.Normal);
            var visualRules = Row(content, 42);
            Label(visualRules, "落点核对", 90, 16, FontStyle.Bold);
            visualReviewLabel = MakeButton(visualRules, "看图核对：开启", 170, () =>
            { visualReviewEnabled = !visualReviewEnabled; visualReviewLabel.text = visualReviewEnabled ? "看图核对：开启" : "看图核对：关闭"; });
            Quiet(visualReviewLabel);
            Label(visualRules, "放置前额外看一次预览；关闭可省图片 token", 470, 13, FontStyle.Normal);

            var editorBar = Row(content, 42);
            for (int i = 0; i < 4; i++)
            {
                int chosen = i;
                editorTabs[i] = MakeButton(editorBar, "选手 " + (i + 1), 155, () => SelectEditor(chosen));
                Quiet(editorTabs[i]);
            }
            for (int i = 0; i < 4; i++) { seats[i] = BuildSeat(content, i); seats[i].editor.SetActive(i == 0); }

            BuildHome();
            BuildActions();

            popup = Box(root.transform, "popup", buttonColor);
            popup.gameObject.SetActive(false);
            popup.gameObject.AddComponent<VerticalLayoutGroup>().spacing = 2f;
            StartCoroutine(Poll());
        }

        Seat BuildSeat(Transform parent, int index)
        {
            var seat = new Seat();
            var card = Box(parent, "seat" + index, new Color(.94f, .94f, .92f));
            seat.editor = card.gameObject;
            var le = card.gameObject.AddComponent<LayoutElement>();
            le.minHeight = 276f;
            le.preferredHeight = 276f;
            var v = card.gameObject.AddComponent<VerticalLayoutGroup>();
            v.padding = new RectOffset(8, 8, 6, 6);
            v.spacing = 4f;
            v.childControlWidth = true;
            v.childControlHeight = true;
            v.childForceExpandHeight = false;

            var top = Row(card, 36f);
            Label(top, "①②③④"[index].ToString(), 24, 18, FontStyle.Bold);
            Label(top, "名字", 36, 14, FontStyle.Normal);
            seat.name = Field(top, "", 120);
            Label(top, "颜色", 36, 14, FontStyle.Normal);
            seat.color = Field(top, "#4ade80", 80);
            seat.swatch = Box(top, "swatch", Color.white).GetComponent<Image>();
            seat.swatch.rectTransform.sizeDelta = new Vector2(18f, 18f);
            seat.swatch.gameObject.AddComponent<LayoutElement>().preferredWidth = 18f;
            Label(top, "角色", 36, 14, FontStyle.Normal);
            seat.characterLabel = MakeButton(top, "蛇", 100, () => OpenCharacterPicker(seat));

            var prov = Row(card, 36f);
            Label(prov, "供应商", 72, 14, FontStyle.Normal);
            seat.providerLabel = MakeButton(prov, "本地演示", 180, () => OpenList(seat.providerLabel.rectTransform, ProviderLabels, value =>
            {
                int p = System.Array.IndexOf(ProviderLabels, value);
                seat.provider = p >= 0 ? Providers[p] : "fake";
                seat.providerLabel.text = value;
                if (seat.provider == "human")
                {
                    playModeValue = "simultaneous";
                    if (playModeLabel != null) playModeLabel.text = "同场共玩";
                }
                ApplyProviderDefaults(seat);
                RefreshSeat(seat);
                RefreshHome();
            }));
            AddThinkingControls(prov, seat);
            seat.hint = Label(card, "", 680, 13, FontStyle.Normal);
            UiTextLayout.Multiline(seat.hint); seat.hint.GetComponent<LayoutElement>().preferredHeight = 28;

            var model = Row(card, 36f);
            Label(model, "模型", 72, 14, FontStyle.Normal);
            seat.model = Field(model, "script-v1", 150);
            Label(model, "接口地址", 64, 14, FontStyle.Normal);
            seat.url = Field(model, "", 220);
            seat.model.onValueChanged.AddListener(_ => RefreshThinking(seat));
            seat.url.onValueChanged.AddListener(_ => RefreshThinking(seat));

            var key = Row(card, 36f);
            Label(key, "API Key", 72, 14, FontStyle.Normal);
            seat.key = Field(key, "", 180);
            seat.key.contentType = InputField.ContentType.Password;
            MakeButton(key, "测试连接", 80, () => Test(seat));
            seat.testResult = Label(key, "", 180, 14, FontStyle.Normal);

            var persona = Row(card, 36f);
            Label(persona, "人设", 72, 14, FontStyle.Normal);
            seat.persona = Field(persona, "", 420);
            Label(card, "名字用于名牌 · 颜色同步赛场 · 人设指导模型 · Key 仅以密码显示", 680, 12, FontStyle.Normal);
            foreach (var button in card.GetComponentsInChildren<Button>(true)) Quiet(button.GetComponentInChildren<Text>(true));
            return seat;
        }

        void ShowPage(bool settings)
        {
            showingSettings = settings;
            if (settingsPage != null) settingsPage.SetActive(settings);
            if (statusPage != null) statusPage.SetActive(!settings);
            RefreshHome();
            if (settings && !settingsLoaded) EnsureService();
        }

        void ApplyProviderDefaults(Seat seat)
        {
            if (seat.provider == "human") { seat.model.text = "键鼠 / 手柄"; seat.url.text = ""; }
            else if (seat.provider == "jev") { seat.model.text = "jev-latest"; if (string.IsNullOrEmpty(seat.url.text) || !seat.url.text.StartsWith("http")) seat.url.text = "http://127.0.0.1:9385"; }
            else if (seat.provider == "mcp") { seat.model.text = "MCP 外部操控"; seat.url.text = ""; }
            else if (seat.provider == "off") { seat.model.text = "不上场"; seat.url.text = ""; }
            else if (seat.provider == "fake") { seat.model.text = "smart-bot"; seat.url.text = ""; }
            else if (seat.provider == "openai") { seat.model.text = "gpt-4o-mini"; seat.url.text = "https://api.openai.com/v1"; }
            else if (seat.provider == "anthropic") { seat.model.text = "claude-haiku-4-5"; seat.url.text = "https://api.anthropic.com/v1/messages"; }
            else if (string.IsNullOrEmpty(seat.url.text)) seat.url.text = "https://api.deepseek.com/v1";
        }

        void RefreshSeat(Seat seat)
        {
            bool noModel = seat.provider == "fake" || seat.provider == "human" || seat.provider == "mcp" || seat.provider == "off";
            bool isJev = seat.provider == "jev";
            seat.model.interactable = !noModel && !isJev;
            seat.url.interactable = !noModel || isJev;
            seat.key.interactable = !noModel && !isJev;
            seat.hint.text = seat.provider == "human" ? "由你使用键鼠或手柄亲自操作（F1~F6 可发表情），自动切换同场共玩"
                : seat.provider == "jev" ? "局域网 Jev System-1 超快多头决策（~300ms，免 Key，自动三级热备）"
                : seat.provider == "mcp" ? "由局域网 CLI 或外部 Agent 通过 MCP 接口（默认 28901 端口）操控"
                : seat.provider == "off" ? "本场不上场（最少保留 2 名活跃选手）"
                : seat.provider == "fake" ? "本地智能 AI，无需 API Key"
                : (seat.provider == "compatible" ? "接口地址必填" : "");
            Paint(seat.color.text, seat.swatch);
            RefreshThinking(seat);
        }

        void RefreshMode() { RefreshHome(); }

        static bool HasRealKey(Seat seat)
        {
            string key = seat.key.text ?? "";
            return key.Length > 0;
        }

        void Reload() { EnsureService(); }

        void ApplyConfig(string raw)
        {
            settingsLoaded = true;
            var match = SliceObject(raw, "match");
            banterEnabled = Pick(match, "banterEnabled") == "true";
            if (banterLabel != null) banterLabel.text = banterEnabled ? "额外互聊：开启" : "额外互聊：关闭";
            visualReviewEnabled = Pick(match, "visualReviewEnabled") != "false";
            if (visualReviewLabel != null) visualReviewLabel.text = visualReviewEnabled ? "看图核对：开启" : "看图核对：关闭";
            if (roundsInput != null)
            {
                roundsInput.text = Pick(match, "rounds");
                if (string.IsNullOrEmpty(roundsInput.text)) roundsInput.text = "12";
                attemptsInput.text = Pick(match, "attemptsPerRound");
                if (string.IsNullOrEmpty(attemptsInput.text)) attemptsInput.text = "3";
                winInput.text = Pick(match, "winScore");
                if (string.IsNullOrEmpty(winInput.text)) winInput.text = "40";
                levelValue = Pick(match, "level");
                if (string.IsNullOrEmpty(levelValue)) levelValue = "FARM";
                levelLabel.text = DisplayValue(levelValue, Levels, LevelLabels);
                playModeValue = Pick(match, "playMode");
                if (playModeValue != "simultaneous" && playModeValue != "turn_based") playModeValue = "simultaneous";
                if (playModeLabel != null) playModeLabel.text = DisplayValue(playModeValue, PlayModes, PlayModeLabels);
                budgetInput.text = Pick(match, "roundBudgetSec");
                if (string.IsNullOrEmpty(budgetInput.text)) budgetInput.text = "480";
                thinkInput.text = Pick(match, "thinkTimeoutSec");
                if (string.IsNullOrEmpty(thinkInput.text)) thinkInput.text = "50";
                thinkLimitEnabled = Pick(match, "thinkTimeoutEnabled") != "false";
                roundLimitEnabled = Pick(match, "roundBudgetEnabled") != "false";
                RefreshTimeLimits();
                bombStreakInput.text = Pick(match, "bombStreak");
                if (string.IsNullOrEmpty(bombStreakInput.text)) bombStreakInput.text = "1";
                bombCountInput.text = Pick(match, "bombCount");
                if (string.IsNullOrEmpty(bombCountInput.text)) bombCountInput.text = "2";
                decisionInput.text = Pick(SliceObject(raw, "decision"), "timeoutSec");
                if (string.IsNullOrEmpty(decisionInput.text)) decisionInput.text = "20";
                retryInput.text = Pick(SliceObject(raw, "retry"), "max");
                if (string.IsNullOrEmpty(retryInput.text)) retryInput.text = "3";
            }
            var bodies = SliceArray(raw, "contestants");
            for (int i = 0; i < seats.Length && i < bodies.Count; i++)
            {
                var seat = seats[i];
                string obj = bodies[i];
                seat.id = Pick(obj, "id");
                seat.name.text = Pick(obj, "name");
                seat.provider = Pick(obj, "provider");
                if (string.IsNullOrEmpty(seat.provider)) seat.provider = "fake";
                int p = System.Array.IndexOf(Providers, seat.provider);
                seat.providerLabel.text = p >= 0 ? ProviderLabels[p] : seat.provider;
                seat.model.text = Pick(obj, "model");
                seat.color.text = Pick(obj, "color");
                seat.persona.text = Pick(obj, "persona");
                seat.character = Pick(obj, "character");
                if (string.IsNullOrEmpty(seat.character)) seat.character = Animals[Mathf.Min(i, Animals.Length - 1)];
                seat.characterLabel.text = DisplayValue(seat.character, Animals, AnimalLabels);
                seat.url.text = Pick(obj, "baseUrl");
                seat.key.text = Pick(obj, "apiKey");
                seat.thinkingJson = UiJson.Member(obj, "thinking");
                if (string.IsNullOrEmpty(seat.thinkingJson)) seat.thinkingJson = "null";
                seat.reasoningEffort = Pick(obj, "reasoning_effort");
                RefreshSeat(seat);
            }
            RefreshMode();
            SelectEditor(editorIndex);
        }

        void ApplyState(string raw)
        {
            lastState = raw;
            serviceReady = true;
            statusText = Pick(raw, "statusText");
            running = Pick(raw, "running") == "true";
            canStart = !running;
            RefreshHome();
        }

        string Validate()
        {
            var names = new HashSet<string>();
            var characters = new HashSet<string>();
            int activeCount = 0;
            bool hasHuman = false;
            for (int i = 0; i < seats.Length; i++)
            {
                var seat = seats[i];
                if (seat.provider == "off") continue;
                activeCount++;
                if (seat.provider == "human") hasHuman = true;
                string who = "选手" + (i + 1);
                if (string.IsNullOrWhiteSpace(seat.name.text)) return who + " 名字不能空";
                if (!names.Add(seat.name.text.Trim())) return who + " 名字和别人重复";
                if (Array.IndexOf(Animals, seat.character) < 0) return who + " 请选择游戏支持的角色";
                if (!characters.Add(seat.character)) return "每位上场选手需要不同的角色，请换掉重复的角色";
                if (!System.Text.RegularExpressions.Regex.IsMatch(seat.color.text ?? "", "^#[0-9A-Fa-f]{6}$")) return who + " 颜色要写成 #RRGGBB";
                if (seat.provider != "fake" && seat.provider != "human" && seat.provider != "mcp")
                {
                    if (string.IsNullOrWhiteSpace(seat.model.text)) return who + " 要填模型名";
                    if (string.IsNullOrWhiteSpace(seat.key.text)) return who + " 要填 API Key";
                    if (seat.provider == "compatible" && string.IsNullOrWhiteSpace(seat.url.text)) return who + " 要填接口地址";
                }
                int n;
                if (!int.TryParse(roundsInput.text, out n) || n < 1 || n > 20) return "轮数要在 1 到 20";
                if (!int.TryParse(attemptsInput.text, out n) || n < 1 || n > 10) return "每轮尝试要在 1 到 10";
                if (!int.TryParse(winInput.text, out n) || n < 1) return "总分要是正数";
            }
            if (activeCount < 2) return "至少需要 2 位上场选手，请启用更多席位";
            if (hasHuman && playModeValue != "simultaneous")
            {
                playModeValue = "simultaneous";
                if (playModeLabel != null) playModeLabel.text = "同场共玩";
            }
            if (!Range(budgetInput, 60, 7200)) return "整轮上限要在 60 到 7200 秒";
            if (!Range(thinkInput, 10, 7200)) return "思考上限要在 10 到 7200 秒";
            if (!Range(decisionInput, 5, 120)) return "裁决窗口要在 5 到 120 秒";
            if (!Range(retryInput, 1, 5)) return "模型重试要在 1 到 5 次";
            if (!Range(bombStreakInput, 0, 5)) return "保底连败轮数要在 0 到 5";
            if (!Range(bombCountInput, 1, 4)) return "保底炸弹每次 1 到 4 颗";
            return null;
        }

        static bool Range(InputField field, int min, int max)
        {
            int n;
            return field != null && int.TryParse(field.text, out n) && n >= min && n <= max;
        }

        void RefreshTimeLimits()
        {
            if (thinkLimitLabel != null) thinkLimitLabel.text = thinkLimitEnabled ? "限时：开启" : "不限时";
            if (roundLimitLabel != null) roundLimitLabel.text = roundLimitEnabled ? "限时：开启" : "不限时";
            if (thinkInput != null) thinkInput.interactable = thinkLimitEnabled;
            if (budgetInput != null) budgetInput.interactable = roundLimitEnabled;
        }

        void Save()
        {
            if (!HudPanel.Open || seats[0] == null || seats[0].name == null) return;
            string error = Validate();
            if (error != null) { saveNote.text = error; return; }
            string body = BuildBody();
            System.Threading.ThreadPool.QueueUserWorkItem(_ => PostConfig(body));
        }

        void PostConfig(string body)
        {
            try
            {
                string raw = HudPanel.Http("POST", Orchestrator + "/api/config", body);
                pendingNote = raw.Contains("\"next\"") ? "已保存，下一场生效" : "已保存并应用";
                pendingConfig = HudPanel.Http("GET", Orchestrator + "/api/config", null);
            }
            catch (Exception) { pendingNote = "保存失败"; }
        }

        string BuildBody()
        {
            var sb = new StringBuilder();
            sb.Append("{\"match\":{");
            sb.Append("\"rounds\":").Append(roundsInput.text.Trim());
            sb.Append(",\"attemptsPerRound\":").Append(attemptsInput.text.Trim());
            sb.Append(",\"winScore\":").Append(winInput.text.Trim());
            sb.Append(",\"roundBudgetSec\":").Append(budgetInput.text.Trim());
            sb.Append(",\"thinkTimeoutSec\":").Append(thinkInput.text.Trim());
            sb.Append(",\"thinkTimeoutEnabled\":").Append(thinkLimitEnabled ? "true" : "false");
            sb.Append(",\"roundBudgetEnabled\":").Append(roundLimitEnabled ? "true" : "false");
            sb.Append(",\"bombStreak\":").Append(bombStreakInput.text.Trim());
            sb.Append(",\"bombCount\":").Append(bombCountInput.text.Trim());
            sb.Append(",\"banterEnabled\":").Append(banterEnabled ? "true" : "false");
            sb.Append(",\"visualReviewEnabled\":").Append(visualReviewEnabled ? "true" : "false");
            sb.Append(",\"playMode\":\"").Append(HudPanel.Escape(playModeValue)).Append("\"");
            sb.Append(",\"level\":\"").Append(HudPanel.Escape(levelValue)).Append("\"}");
            sb.Append(",\"decision\":{\"timeoutSec\":").Append(decisionInput.text.Trim()).Append('}');
            sb.Append(",\"retry\":{\"max\":").Append(retryInput.text.Trim()).Append('}');
            sb.Append(",\"contestants\":[");
            for (int i = 0; i < seats.Length; i++)
            {
                if (i > 0) sb.Append(',');
                var seat = seats[i];
                sb.Append("{\"id\":\"").Append(HudPanel.Escape(seat.id));
                sb.Append("\",\"name\":\"").Append(HudPanel.Escape(seat.name.text.Trim()));
                sb.Append("\",\"provider\":\"").Append(HudPanel.Escape(seat.provider));
                sb.Append("\",\"model\":\"").Append(HudPanel.Escape(seat.model.text.Trim()));
                sb.Append("\",\"color\":\"").Append(HudPanel.Escape(seat.color.text.Trim()));
                sb.Append("\",\"persona\":\"").Append(HudPanel.Escape(seat.persona.text));
                sb.Append("\",\"character\":\"").Append(HudPanel.Escape(seat.character));
                sb.Append("\",\"baseUrl\":\"").Append(HudPanel.Escape(seat.url.text.Trim()));
                sb.Append("\",\"apiKey\":\"").Append(HudPanel.Escape(seat.key.text)).Append("\"");
                sb.Append(",\"thinking\":").Append(seat.thinkingJson);
                sb.Append(",\"reasoning_effort\":\"").Append(HudPanel.Escape(seat.reasoningEffort)).Append("\"}");
            }
            sb.Append("]}");
            return sb.ToString();
        }

        void Test(Seat seat)
        {
            if (seat.provider == "human") { seat.testResult.text = "✓ 真人键鼠/手柄"; return; }
            if (seat.provider == "mcp") { seat.testResult.text = "✓ MCP 外部接口"; return; }
            if (seat.provider == "off") { seat.testResult.text = "— 空席不上场"; return; }
            if (seat.provider == "fake" || string.IsNullOrEmpty(seat.key.text))
            {
                seat.testResult.text = "✓ 本地 AI 模式";
                return;
            }
            string error = Validate();
            if (error != null) { saveNote.text = error; return; }
            string body = BuildBody();
            string id = seat.id;
            seat.testResult.text = "…";
            System.Threading.ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    HudPanel.Http("POST", Orchestrator + "/api/config", body);
                    string raw = HudPanel.Http("POST", Orchestrator + "/api/test", "{\"id\":\"" + id + "\"}", 60000);
                    seat.pendingTestResult = raw.Contains("\"ok\": true") || raw.Contains("\"ok\":true")
                        ? "✓ " + (int.Parse(string.IsNullOrEmpty(Pick(raw, "ms")) ? "0" : Pick(raw, "ms")) / 1000f).ToString("0.0") + " 秒"
                        : DescribeError(raw);
                }
                catch (Exception) { seat.pendingTestResult = "✗ 连接超时"; }
            });
        }

        static string DescribeError(string raw)
        {
            string error = Pick(raw, "error");
            if (error.Contains("401")) return "✗ 401 密钥无效";
            if (error.Contains("unreachable") || error.Contains("超时")) return "✗ 连接超时";
            return "✗ " + (string.IsNullOrEmpty(error) ? "连接失败" : error);
        }

        void StartMatch()
        {
            if (!canStart || actionBusy || !settingsLoaded || !serviceReady) return;
            string error = Validate();
            if (error != null) { saveNote.text = error; ShowPage(true); return; }
            // Entering the AI arena leaves a human lobby. Make that concrete
            // before sending the first request; the second click starts it.
            string scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
            if (!Arena.SessionActive && scene != "MainMenu" && !confirmEntry)
            {
                confirmEntry = true;
                RefreshHome();
                return;
            }
            string body = BuildBody();
            actionBusy = true;
            saveNote.text = "正在准备 AI 比赛，游戏会自动建房并进入关卡…";
            RefreshHome();
            System.Threading.ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    HudPanel.Http("POST", Orchestrator + "/api/config", body);
                    string result = HudPanel.Http("POST", Orchestrator + "/api/match/start", "{\"recordVideo\":" + (recordNextMatch ? "true" : "false")
                        + ",\"motor\":\"" + (jevNextMatch ? "jev_skills" : "script") + "\",\"allowUncertain\":" + (jevNextMatch ? "true" : "false") + "}");
                    if (Pick(result, "ok") != "true") { pendingActionError = Pick(result, "error"); return; }
                    closeAfterStart = true;
                }
                catch (Exception) { pendingActionError = "开赛连接失败，请点“重试连接”后再开始。"; }
                finally { finishAction = true; }
            });
        }

        void Fire(string path)
        {
            System.Threading.ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string response = HudPanel.Http("POST", Orchestrator + path, "{}");
                    if (Pick(response, "ok") != "true") { pendingNote = Pick(response, "error"); return; }
                    if (path == "/api/replay/watch") { pendingNote = "回放已打开，空格暂停，Esc 返回。"; return; }
                    pendingNote = path.EndsWith("pause") ? (Pick(response, "paused") == "true" ? "已请求暂停，当前动作结束后停下。" : "比赛继续。按 F8 收起面板观看。") : "正在结束本场，收尾后可以再来一场。";
                }
                catch (Exception) { pendingNote = "编排器没开"; }
            });
        }

        IEnumerator Poll()
        {
            var wait = new WaitForSecondsRealtime(0.6f);
            while (true)
            {
                yield return wait;
                if (!HudPanel.Open || pollBusy) continue;
                pollBusy = true;
                System.Threading.ThreadPool.QueueUserWorkItem(_ =>
                {
                    try { pendingState = HudPanel.Http("GET", Orchestrator + "/api/state", null); }
                    catch (Exception) { pendingDisconnected = true; pendingNote = "赛场连接中断，请点“重试连接”。普通游戏可继续玩。"; }
                    finally { pollBusy = false; }
                });
            }
        }

        void OpenList(RectTransform anchor, string[] options, Action<string> onPick)
        {
            if (popup == null) return;
            for (int i = popup.childCount - 1; i >= 0; i--) { popup.GetChild(i).gameObject.SetActive(false); Destroy(popup.GetChild(i).gameObject); }
            popup.gameObject.SetActive(true);
            float width = 194, height = 36 * options.Length + 8;
            var root = curtain.GetComponent<RectTransform>();
            var corners = new Vector3[4]; anchor.GetWorldCorners(corners);
            RectTransformUtility.ScreenPointToLocalPointInRectangle(root, corners[0], null, out Vector2 point);
            popup.anchorMin = popup.anchorMax = new Vector2(.5f, .5f); popup.pivot = new Vector2(0, 1);
            popup.sizeDelta = new Vector2(width, height);
            popup.anchoredPosition = new Vector2(Mathf.Clamp(point.x, root.rect.xMin + 8, root.rect.xMax - width - 8),
                Mathf.Clamp(point.y - 6, root.rect.yMin + height + 8, root.rect.yMax - 8));
            popup.SetAsLastSibling();
            foreach (string option in options)
            {
                string captured = option;
                var label = MakeButton(popup, captured, width - 8, () => { onPick(captured); popup.gameObject.SetActive(false); }); Quiet(label);
            }
        }

        void BorrowArt()
        {
            PartyArt.Load();
            paper = new Color(.98f, .98f, .96f); ink = new Color(.16f, .18f, .17f);
            buttonColor = new Color(1f, .82f, .32f); fieldColor = Color.white;
            skin = PartyArt.ButtonSprite; paperSkin = PartyArt.PaperSprite;
            if (skin == null) skin = HudPanel.RoundedSprite();
            // The game's English display font reports Chinese glyph support via
            // fallback, but mixes serif CJK with thick Latin lettering. This
            // settings menu needs one consistent, readable Chinese family.
            uiFont = PlatformCompat.CreateUiFont(20);
        }

        void EnsureEventSystem()
        {
            // The game's KeyboardOnlyInputModule ignores mouse clicks until an
            // original game input field is focused. Use a scoped module for this desk.
            var go = new GameObject("AIArenaEventSystem");
            go.SetActive(false);
            go.AddComponent<EventSystem>();
            var input = go.AddComponent<StandaloneInputModule>();
            input.inputOverride = go.AddComponent<PanelPointerInput>();
            go.transform.SetParent(transform, false);
            ownEvents = go.GetComponent<EventSystem>();
            go.SetActive(false);
        }

        void Decide(string action)
        {
            string id = decisionId; if (id.Length == 0) return;
            System.Threading.ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string current = HudPanel.Http("GET", Orchestrator + "/api/decision", null);
                    if (UiJson.Pick(current, "id") != id) { pendingNote = "这条裁决已结束，请等待最新赛况"; return; }
                    HudPanel.Http("POST", Orchestrator + "/api/decision", "{\"id\":\"" + HudPanel.Escape(id) + "\",\"action\":\"" + action + "\"}");
                    pendingNote = "裁决已提交";
                }
                catch (Exception) { pendingNote = "裁决提交失败，请检查赛务连接"; }
            });
        }

        void ClickSound()
        {
            try
            {
                var engine = Type.GetType("AkSoundEngine, Assembly-CSharp");
                var post = engine != null ? engine.GetMethod("PostEvent", new[] { typeof(string), typeof(GameObject) }) : null;
                if (post != null) post.Invoke(null, new object[] { "UI_UPad_Button_Click_Accept", gameObject });
            }
            catch (Exception) { }
        }

        RectTransform Row(Transform parent, float height)
        {
            var row = new GameObject("row", typeof(RectTransform)).GetComponent<RectTransform>();
            row.SetParent(parent, false);
            var h = row.gameObject.AddComponent<HorizontalLayoutGroup>();
            h.spacing = 6f;
            h.childAlignment = TextAnchor.MiddleLeft;
            h.childControlWidth = true;
            h.childControlHeight = true;
            h.childForceExpandWidth = false;
            h.childForceExpandHeight = false;
            var le = row.gameObject.AddComponent<LayoutElement>();
            le.minHeight = height;
            le.preferredHeight = height;
            return row;
        }

        Text Label(Transform parent, string text, float width, int size, FontStyle style)
        {
            var go = new GameObject("label", typeof(RectTransform));
            go.transform.SetParent(parent, false);
            var t = go.AddComponent<Text>();
            t.font = uiFont;
            t.fontSize = size;
            t.fontStyle = style;
            t.color = ink;
            t.text = text;
            t.raycastTarget = false;
            t.supportRichText = false;
            UiTextLayout.Single(t, TextAnchor.MiddleLeft);
            var le = go.AddComponent<LayoutElement>();
            le.preferredWidth = width;
            le.minWidth = Mathf.Min(40f, width);
            le.flexibleWidth = width > 200f ? 1f : 0f;
            le.preferredHeight = Mathf.Ceil(size * 1.35f);
            return t;
        }

        InputField Field(Transform parent, string value, float width)
        {
            var box = Box(parent, "field", fieldColor);
            var le = box.gameObject.AddComponent<LayoutElement>();
            le.preferredWidth = width;
            le.minHeight = 32f;
            le.flexibleWidth = width > 200f ? 1f : 0f;
            var text = Label(box, "", width - 16f, 17, FontStyle.Normal);
            Stretch(text.rectTransform);
            var input = box.gameObject.AddComponent<InputField>();
            input.textComponent = text;
            input.text = value;
            input.lineType = InputField.LineType.SingleLine;
            inputOrder.Add(input);
            return input;
        }

        Text MakeButton(Transform parent, string text, float width, Action onClick)
        {
            var box = Box(parent, "button", buttonColor);
            var le = box.gameObject.AddComponent<LayoutElement>();
            le.preferredWidth = width;
            le.minHeight = 36f;
            var label = Label(box, text, width - 16f, 18, FontStyle.Bold);
            UiTextLayout.Single(label);
            Stretch(label.rectTransform);
            var button = box.gameObject.AddComponent<Button>();
            button.targetGraphic = box.GetComponent<Image>();
            var colors = button.colors;
            colors.highlightedColor = new Color(1f, .92f, .68f);
            colors.pressedColor = new Color(.8f, .72f, .5f);
            colors.fadeDuration = .12f; button.colors = colors;
            button.onClick.AddListener(() => { ClickSound(); onClick(); });
            return label;
        }

        RectTransform Box(Transform parent, string name, Color color)
        {
            var go = new GameObject(name, typeof(RectTransform));
            go.transform.SetParent(parent, false);
            var image = go.AddComponent<Image>();
            bool sheet = name == "panel" || name.StartsWith("seat") || name == "选手赛况" || name == "人工裁决" || name == "popup";
            image.sprite = sheet && paperSkin != null ? paperSkin : skin;
            image.type = image.sprite != null && image.sprite.border.sqrMagnitude > 0f ? Image.Type.Sliced : Image.Type.Simple;
            image.color = color;
            image.sprite = HudPanel.RoundedSprite(); image.type = Image.Type.Sliced;
            return go.GetComponent<RectTransform>();
        }

        static void Stretch(RectTransform rect)
        {
            rect.anchorMin = Vector2.zero;
            rect.anchorMax = Vector2.one;
            rect.offsetMin = new Vector2(4f, 2f);
            rect.offsetMax = new Vector2(-4f, -2f);
        }

        static void Paint(string hex, Image image)
        {
            if (image == null) return;
            Color parsed;
            if (!string.IsNullOrEmpty(hex) && ColorUtility.TryParseHtmlString(hex, out parsed)) image.color = parsed;
        }

        static string Pick(string json, string key) { return UiJson.Pick(json, key); }
        static string SliceObject(string json, string key) { return UiJson.Member(json, key); }
        static List<string> SliceArray(string json, string key) { return UiJson.Array(UiJson.Member(json, key)); }

        class DragHeader : MonoBehaviour, IDragHandler
        {
            public RectTransform panel;
            public void OnDrag(PointerEventData eventData)
            {
                if (panel != null && eventData.pointerPressRaycast.gameObject == gameObject)
                    panel.anchoredPosition += eventData.delta / panel.GetComponentInParent<Canvas>().scaleFactor;
            }
        }
    }

    [HarmonyPatch]
    internal static class PanelCursorBlock
    {
        static IEnumerable<System.Reflection.MethodBase> TargetMethods()
        {
            yield return AccessTools.Method(typeof(Cursor), "Update");
            // AI timelines call Character.ReceiveEvent directly. Only physical
            // controller notifications are consumed while the operator desk is open.
            yield return AccessTools.Method(typeof(Controller), "Notify");
        }
        static bool Prefix()
        {
            return !HudPanel.Open && !HudPanel.CaptureBlocked && !ReplayViewer.Active;
        }
    }
}
