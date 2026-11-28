using System;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    // Guided entry and session controls, separate from the model editor.
    internal partial class SettingsUi
    {
        RectTransform contentPanel;
        Text pageHeading;
        Text homeTab, settingsTab, homeTitle, homeDescription, matchSummary, homeHelp;
        Text stopLabel, exitLabel, viewLabel;
        Text replayLabel, recordLabel, motorLabel, presetHumanLabel, presetMultiAiLabel;
        bool recordNextMatch, jevNextMatch;
        readonly Text[] rosterNames = new Text[4], rosterModels = new Text[4];
        readonly Image[] rosterPortraits = new Image[4];
        readonly Text[] editorTabs = new Text[4];
        int editorIndex;
        GameObject instructions, matchActions, settingsActions, retryConnection;
        bool serviceReady, actionBusy, confirmEntry, leaving;
        int connecting;
        volatile bool finishAction, closeAfterStart, closeAfterLeave;
        volatile bool pendingDisconnected;
        volatile string pendingActionError;
        string lastState = "{}";
        CharacterSpriteManager rosterLibrary;

        void BuildHome()
        {
            statusPage = new GameObject("开赛向导", typeof(RectTransform), typeof(VerticalLayoutGroup), typeof(LayoutElement));
            statusPage.transform.SetParent(contentPanel, false);
            statusPage.GetComponent<LayoutElement>().flexibleHeight = 1;
            var layout = statusPage.GetComponent<VerticalLayoutGroup>();
            layout.spacing = 8; layout.childControlHeight = layout.childControlWidth = true;
            layout.childForceExpandHeight = false;
            statusList = statusPage.GetComponent<RectTransform>();

            homeTitle = Label(statusList, "四位选手，准备开场。", 800, 32, FontStyle.Normal);
            homeTitle.GetComponent<LayoutElement>().preferredHeight = 46;
            homeDescription = Label(statusList, "搭桥、设陷阱、轮流闯关——你负责看热闹。", 800, 18, FontStyle.Normal);
            UiTextLayout.Multiline(homeDescription); homeDescription.color = PartyArt.Pencil;
            homeDescription.GetComponent<LayoutElement>().preferredHeight = 40;
            var roster = Row(statusList, 202); roster.GetComponent<HorizontalLayoutGroup>().spacing = 14;
            for (int i = 0; i < 4; i++)
            {
                var card = new GameObject("参赛席位", typeof(RectTransform), typeof(LayoutElement)).GetComponent<RectTransform>();
                card.SetParent(roster, false);
                var le = card.GetComponent<LayoutElement>(); le.flexibleWidth = 1; le.preferredWidth = 0; le.minWidth = 0; le.preferredHeight = 202;
                statusColors[i] = Box(card, "选手底色", buttonColor).GetComponent<Image>();
                statusColors[i].raycastTarget = false;
                Place(statusColors[i].rectTransform, new Vector2(.5f, 1), new Vector2(0, -58), new Vector2(112, 108));
                var portrait = new GameObject("角色头像", typeof(RectTransform), typeof(Image)); portrait.transform.SetParent(card, false);
                rosterPortraits[i] = portrait.GetComponent<Image>(); rosterPortraits[i].preserveAspect = true; rosterPortraits[i].raycastTarget = false;
                Place(rosterPortraits[i].rectTransform, new Vector2(.5f, 1), new Vector2(0, -55), new Vector2(94, 94));
                rosterPortraits[i].enabled = false;
                rosterNames[i] = CardLabel(card, "选手 " + (i + 1), -127, 30, 24);
                rosterModels[i] = CardLabel(card, "读取配置中", -153, 22, 14); rosterModels[i].color = PartyArt.Pencil;
                statusLabels[i] = CardLabel(card, "等待开赛", -182, 36, 16);
                UiTextLayout.Multiline(statusLabels[i], TextAnchor.MiddleCenter);
            }

            var decision = Box(statusList, "人工裁决", Color.Lerp(paper, buttonColor, .4f));
            decisionBox = decision.gameObject;
            decisionBox.AddComponent<LayoutElement>().preferredHeight = 118;
            var dv = decisionBox.AddComponent<VerticalLayoutGroup>();
            dv.padding = new RectOffset(12, 12, 8, 8); dv.spacing = 6; dv.childForceExpandHeight = false;
            decisionText = Label(decision, "", 880, 18, FontStyle.Normal);
            UiTextLayout.Multiline(decisionText); decisionText.GetComponent<LayoutElement>().preferredHeight = 64;
            var buttons = Row(decision, 36);
            MakeButton(buttons, "再试一次", 110, () => Decide("retry"));
            MakeButton(buttons, "本轮弃权", 110, () => Decide("skip_round"));
            MakeButton(buttons, "踢出本场", 110, () => Decide("kick"));
            decisionBox.SetActive(false);

            recentEvents = Label(statusList, "", 800, 17, FontStyle.Normal);
            UiTextLayout.Multiline(recentEvents); recentEvents.GetComponent<LayoutElement>().preferredHeight = 42;
            recentEvents.gameObject.SetActive(false);
            matchSummary = Label(statusList, "正在读取本场安排…", 900, 18, FontStyle.Normal);
            UiTextLayout.Multiline(matchSummary);
            matchSummary.GetComponent<LayoutElement>().preferredHeight = 52;
            matchSummary.color = PartyArt.Pencil;
            homeHelp = Label(statusList, "正常玩游戏时，关闭此页即可；只有开赛后，AI 才会接管。", 900, 17, FontStyle.Normal);
            UiTextLayout.Multiline(homeHelp); homeHelp.color = PartyArt.Pencil;
            homeHelp.GetComponent<LayoutElement>().preferredHeight = 32;
            settingsPage.SetActive(false);
        }

        void BuildSidebar()
        {
            var side = Box(panel, "导航", new Color(.93f, .94f, .92f));
            side.GetComponent<Image>().sprite = HudPanel.RoundedSprite(); side.GetComponent<Image>().type = Image.Type.Sliced;
            side.anchorMin = Vector2.zero; side.anchorMax = new Vector2(0, 1); side.pivot = new Vector2(0, .5f);
            side.offsetMin = new Vector2(8, 8); side.offsetMax = new Vector2(222, -8);
            var layout = side.gameObject.AddComponent<VerticalLayoutGroup>(); layout.padding = new RectOffset(20, 20, 22, 16); layout.spacing = 12;
            layout.childControlWidth = layout.childControlHeight = true; layout.childForceExpandHeight = false;
            var brand = Label(side, "AI 斗蛐蛐", 174, 29, FontStyle.Normal); brand.GetComponent<LayoutElement>().preferredHeight = 50;
            Label(side, "超级鸡马 · 观赛模组", 174, 14, FontStyle.Normal).GetComponent<LayoutElement>().preferredHeight = 30;
            homeTab = MakeButton(side, "观赛大厅", 174, () => ShowPage(false)); homeTab.GetComponentInParent<Button>(true).GetComponent<LayoutElement>().minHeight = 48;
            settingsTab = MakeButton(side, "选手与规则", 174, () => ShowPage(true)); settingsTab.GetComponentInParent<Button>(true).GetComponent<LayoutElement>().minHeight = 48;
            recordLabel = MakeButton(side, "录制下场：关闭", 174, () => { recordNextMatch = !recordNextMatch; recordLabel.text = "录制下场：" + (recordNextMatch ? "开启" : "关闭"); });
            replayLabel = MakeButton(side, "回放上一场", 174, () => Fire("/api/replay/watch"));
            presetHumanLabel = MakeButton(side, "我 + AI 共玩", 174, ApplyHumanCoplayPreset);
            Quiet(presetHumanLabel);
            presetMultiAiLabel = MakeButton(side, "多 AI 同场共玩", 174, ApplyMultiAiPreset);
            Quiet(presetMultiAiLabel);
            motorLabel = MakeButton(side, "Jev 实验：关闭", 174, () => { jevNextMatch = !jevNextMatch; RefreshHome(); });
            Quiet(motorLabel);
            var space = new GameObject("留白", typeof(RectTransform), typeof(LayoutElement)); space.transform.SetParent(side, false); space.GetComponent<LayoutElement>().flexibleHeight = 1;
            var guide = Label(side, "第一次来？\n\n1  确认四位选手\n2  点“开始 AI 比赛”\n3  收起面板，看戏", 174, 16, FontStyle.Normal);
            UiTextLayout.Multiline(guide); guide.GetComponent<LayoutElement>().preferredHeight = 154;
            instructions = guide.gameObject;
            var back = MakeButton(side, "F8  返回游戏", 174, Toggle); Quiet(back);
        }

        void SelectNav(Text label, bool selected)
        {
            var button = label.GetComponentInParent<Button>(true); var c = button.colors;
            c.normalColor = selected ? new Color(1, .99f, .93f, .95f) : new Color(1, 1, 1, 0);
            c.highlightedColor = new Color(1, .99f, .93f, .7f); c.pressedColor = new Color(.9f, .8f, .5f); button.colors = c;
            label.color = ink; label.fontSize = label.resizeTextMaxSize = 20;
        }

        void SelectEditor(int selected)
        {
            editorIndex = selected;
            for (int i = 0; i < seats.Length; i++)
            {
                if (seats[i] == null || seats[i].editor == null) continue;
                seats[i].editor.SetActive(i == selected);
                editorTabs[i].text = seats[i].name.text.Length > 0 ? seats[i].name.text : "选手 " + (i + 1);
                SelectNav(editorTabs[i], i == selected);
            }
        }

        Text CardLabel(Transform card, string text, float y, float height, int size)
        {
            var label = Label(card, text, 200, size, FontStyle.Normal);
            var r = label.rectTransform; r.anchorMin = new Vector2(0, 1); r.anchorMax = new Vector2(1, 1);
            r.anchoredPosition = new Vector2(0, y); r.sizeDelta = new Vector2(-16, height);
            UiTextLayout.Single(label); return label;
        }

        static void Place(RectTransform rect, Vector2 anchor, Vector2 pos, Vector2 size)
        {
            rect.anchorMin = rect.anchorMax = anchor; rect.anchoredPosition = pos; rect.sizeDelta = size;
        }

        void BuildActions()
        {
            var primary = Row(contentPanel, 54); matchActions = primary.gameObject;
            startLabel = MakeButton(primary, "正在准备…", 272, StartMatch);
            startLabel.fontSize = startLabel.resizeTextMaxSize = 24;
            startButton = startLabel.GetComponentInParent<Button>(true); startButton.interactable = false;
            startButton.GetComponent<LayoutElement>().minHeight = 54;
            pauseLabel = MakeButton(primary, "暂停比赛", 142, () => Fire("/api/match/pause"));
            stopLabel = MakeButton(primary, "结束本场", 142, () => Fire("/api/match/stop"));
            exitLabel = MakeButton(primary, "退出 AI，回主菜单", 230, LeaveMatch);
            retryConnection = MakeButton(primary, "重试连接", 150, EnsureService).transform.parent.gameObject;

            var settingsBar = Row(contentPanel, 48); settingsActions = settingsBar.gameObject;
            MakeButton(settingsBar, "保存设置", 180, Save);
            MakeButton(settingsBar, "撤销未保存修改", 200, Reload);
            MakeButton(settingsBar, "返回开赛向导", 180, () => ShowPage(false));
            MakeButton(settingsBar, "浏览器控制台", 170, () => Application.OpenURL(Orchestrator));
            settingsActions.SetActive(false);

            var bottom = Row(contentPanel, 30);
            footerStatus = Label(bottom, "", 480, 16, FontStyle.Normal);
            footerStatus.color = PartyArt.Pencil;
            viewLabel = MakeButton(bottom, "画面：" + NativeArenaUi.DisplayMode, 240,
                () => { NativeArenaUi.CycleMode(); viewLabel.text = "画面：" + NativeArenaUi.DisplayMode; });
            saveNote = Label(contentPanel, "F8 打开 / 收起 · Esc 返回游戏", 900, 15, FontStyle.Normal);
            saveNote.GetComponent<LayoutElement>().preferredHeight = 28;
            Quiet(homeTab); Quiet(settingsTab);
            Quiet(recordLabel); Quiet(replayLabel);
            Quiet(pauseLabel); Quiet(stopLabel); Quiet(exitLabel); Quiet(viewLabel);
            foreach (var button in settingsActions.GetComponentsInChildren<Button>(true))
            { var label = button.GetComponentInChildren<Text>(true); if (label.text != "保存设置") Quiet(label); }
            RefreshHome();
        }

        void Quiet(Text label)
        {
            var button = label.GetComponentInParent<Button>(true); if (button == null) return;
            var image = button.GetComponent<Image>(); image.sprite = HudPanel.RoundedSprite(); image.type = Image.Type.Sliced; image.color = Color.white;
            var c = button.colors; c.normalColor = new Color(.25f, .21f, .16f, .035f); c.highlightedColor = new Color(.8f, .66f, .38f, .2f);
            c.pressedColor = new Color(.8f, .66f, .38f, .35f); c.disabledColor = new Color(.5f, .5f, .5f, .025f); button.colors = c;
            label.fontStyle = FontStyle.Normal;
        }

        void RefreshHome()
        {
            if (homeTitle == null || startButton == null) return;
            bool owned = Arena.SessionActive;
            bool busy = running || actionBusy;
            if (replayLabel != null) replayLabel.GetComponentInParent<Button>(true).interactable = serviceReady && !busy && Pick(lastState, "replayAvailable") == "true";
            if (recordLabel != null) recordLabel.GetComponentInParent<Button>(true).interactable = !busy;
            bool hasDecision = UiJson.Pick(UiJson.Member(lastState, "decision"), "id").Length > 0;
            bool live = owned || busy;
            bool paused = Pick(lastState, "paused") == "true";
            int real = 0, humans = 0, activeSeats = 0;
            foreach (var seat in seats)
            {
                if (seat == null || seat.provider == "off") continue;
                activeSeats++;
                if (seat.provider == "human") humans++;
                else if (seat.provider != "fake" && seat.provider != "mcp" && seat.key != null && HasRealKey(seat)) real++;
            }
            bool sim = playModeValue == "simultaneous";
            string rosterSummary = humans > 0 ? ("我 + " + Math.Max(0, activeSeats - humans) + " AI 共玩") : (sim ? (activeSeats + " AI 同场共玩") : (real == 0 ? "本地演示" : real + " 位真实 AI"));
            modeText.text = !serviceReady ? (connecting != 0 ? "正在准备赛场…" : "赛场尚未连接") : busy ? "● " + (paused ? "已暂停" : "比赛进行中") : "● " + rosterSummary;
            modeText.color = serviceReady ? new Color(.27f, .40f, .24f) : PartyArt.Pencil;
            homeTab.text = live ? "比赛控制" : "观赛大厅";
            SelectNav(homeTab, !showingSettings);
            SelectNav(settingsTab, showingSettings);
            homeTitle.fontSize = homeTitle.resizeTextMaxSize = 30;
            pageHeading.text = showingSettings ? "选手与规则" : live ? "比赛控制" : "观赛大厅";
            homeTitle.text = actionBusy ? (leaving ? "正在退出赛场…" : "正在准备赛场…") : live ? (hasDecision ? "选手遇到了麻烦，需要你决定。" : paused ? "比赛暂停了，随时接着看。" : running ? (humans > 0 ? "同场共玩进行中，按 F8 回去操作！" : "比赛正在进行，好戏就在场上。") : "本场结束，再来较量一场？") : (humans > 0 ? "你和 AI 搭档，同场开玩！" : sim ? "多 AI 同场混战，准备开场。" : "四位选手，准备开场。");
            homeDescription.text = paused ? "暂停在当前动作结束后生效。点“继续比赛”接着进行。" : live ? (humans > 0 ? "按 F8 收起面板，用键鼠/手柄亲自挑道具、跑图抢旗！" : "按 F8 收起面板观看。想自己玩？退出后或选“我 + AI 共玩”。") : (humans > 0 ? "你用键鼠/手柄与 AI 同时抢箱子、放陷阱、一起起跑抢旗！" : sim ? "所有 AI 同时抢道具、同时起跑、互相碰撞抢旗！" : "搭桥、设陷阱、轮流闯关——你负责看热闹。");
            instructions.SetActive(!live);
            matchSummary.text = settingsLoaded ? "本场安排   " + DisplayValue(playModeValue, PlayModes, PlayModeLabels) + "  ·  " + DisplayValue(levelValue, Levels, LevelLabels) + "  ·  " + roundsInput.text + " 轮  ·  " + (sim ? "同屏实时竞速" : "每人每轮 " + attemptsInput.text + " 次机会") : "正在读取本场安排…";
            if (running) matchSummary.text = "第 " + Pick(lastState, "round") + " / " + roundsInput.text + " 轮   ·   " + statusText;
            string recordingStatus = Pick(lastState, "recordingStatus");
            if (!string.IsNullOrEmpty(recordingStatus)) matchSummary.text += "\n" + recordingStatus;
            string decisionRaw = UiJson.Member(lastState, "decision");
            decisionId = UiJson.Pick(decisionRaw, "id");
            decisionBox.SetActive(live && hasDecision);
            if (hasDecision) decisionText.text = UiJson.Pick(decisionRaw, "name") + " 暂时无法继续\n" + UiJson.Pick(decisionRaw, "reason");
            recentEvents.gameObject.SetActive(live && !hasDecision);
            var events = UiJson.Array(UiJson.Member(lastState, "events"));
            var recent = new StringBuilder();
            for (int i = Math.Max(0, events.Count - 2); i < events.Count; i++) recent.AppendLine(UiJson.Decode(events[i]));
            recentEvents.text = events.Count > 0 ? UiJson.Decode(events[events.Count - 1]) : "正在准备下一步…";
            homeHelp.gameObject.SetActive(!hasDecision);
            homeTitle.gameObject.SetActive(!hasDecision);
            homeDescription.gameObject.SetActive(!hasDecision);
            homeHelp.text = confirmEntry ? "进入 AI 赛场会结束当前普通对局。再点一次下方按钮确认进入；关闭此页可取消。" : live ? "结束本场可重新开赛；退出 AI 会返回主菜单，恢复普通游戏。" : "开赛后自动建房并进入关卡。随时按 F8 管理比赛。";
            homeHelp.color = confirmEntry ? new Color(.62f, .27f, .12f) : PartyArt.Pencil;
            if (!live && jevNextMatch && !confirmEntry)
                homeHelp.text = "模型规划、Jev 操作；低置信度动作仍会执行。";
            if (presetHumanLabel != null) presetHumanLabel.GetComponentInParent<Button>(true).interactable = settingsLoaded && !running && !actionBusy;
            if (presetMultiAiLabel != null) presetMultiAiLabel.GetComponentInParent<Button>(true).interactable = settingsLoaded && !running && !actionBusy;
            motorLabel.text = "Jev 实验：" + (sim ? "仅轮流模式" : ((running ? UiJson.Pick(lastState, "controllerMode").Contains("Jev") : jevNextMatch) ? "开启" : "关闭"));
            motorLabel.GetComponentInParent<Button>(true).interactable = !running && !actionBusy && !sim;

            var entries = SliceArray(lastState, "contestants");
            if (rosterLibrary == null)
            {
                var libraries = Resources.FindObjectsOfTypeAll<CharacterSpriteManager>();
                if (libraries.Length > 0) rosterLibrary = libraries[0];
            }
            for (int i = 0; i < seats.Length; i++)
            {
                var seat = seats[i]; if (seat == null || seat.name == null) continue;
                rosterNames[i].text = seat.provider == "off" ? "空席" : (seat.name.text.Length > 0 ? seat.name.text : "选手 " + (i + 1));
                rosterModels[i].text = seat.provider == "human" ? "真人玩家 · 键鼠/手柄" : seat.provider == "mcp" ? "外部 MCP Agent" : seat.provider == "off" ? "本场不上场" : seat.provider == "fake" ? "本地智能 AI · 无需 Key" : seat.model.text;
                Paint(seat.color.text, statusColors[i]); statusColors[i].color = seat.provider == "off" ? new Color(.92f, .92f, .90f) : Color.Lerp(new Color(.98f, .97f, .92f), statusColors[i].color, .22f);
                if (rosterLibrary != null && seat.provider != "off" && Enum.TryParse(seat.character, true, out Character.Animals animal) && animal != Character.Animals.NONE)
                { rosterPortraits[i].sprite = rosterLibrary.GetCharacterSprites(animal)?.Portrait; rosterPortraits[i].enabled = rosterPortraits[i].sprite != null; }
                else if (rosterPortraits[i] != null) rosterPortraits[i].enabled = false;
                statusLabels[i].text = !settingsLoaded ? "读取中…" : seat.provider == "off" ? "空席" : seat.provider == "human" ? "等你操控" : seat.provider == "mcp" ? "待 MCP 接入" : seat.provider != "fake" && !HasRealKey(seat) ? "需填写 Key" : "已就位";
                if (live && seat.provider != "off")
                {
                    string matchEntry = entries.Find(e => Pick(e, "id") == seat.id);
                    if (!string.IsNullOrEmpty(matchEntry))
                        statusLabels[i].text = HudPanel.StatusLabel(Pick(matchEntry, "status")) + "\n" + Pick(matchEntry, "score") + " 分" + (sim ? "" : "  ·  尝试 " + Pick(matchEntry, "attempts") + "/" + Pick(matchEntry, "maxAttempts"));
                }
            }
            startLabel.text = !settingsLoaded || !serviceReady ? "正在准备赛场…" : actionBusy ? "正在进入赛场…" : confirmEntry ? "确认进入共玩赛场" : owned && !running ? "再来一场比赛" : humans > 0 ? "开始人机共玩！" : sim ? "开始多 AI 共玩" : real == 0 ? "开始演示，先看看" : "开始 AI 比赛";
            startButton.gameObject.SetActive(!running && !leaving);
            startButton.interactable = settingsLoaded && serviceReady && canStart && !actionBusy && connecting == 0;
            pauseLabel.text = paused ? "继续比赛" : "暂停比赛";
            pauseLabel.transform.parent.gameObject.SetActive(running && !actionBusy);
            stopLabel.transform.parent.gameObject.SetActive(running && !actionBusy);
            exitLabel.transform.parent.gameObject.SetActive(owned);
            exitLabel.text = leaving ? "正在退出…" : "退出 AI，回主菜单";
            exitLabel.GetComponentInParent<Button>(true).interactable = !actionBusy;
            retryConnection.SetActive(!serviceReady && connecting == 0);
            matchActions.SetActive(!showingSettings);
            settingsActions.SetActive(showingSettings);
            viewLabel.transform.parent.gameObject.SetActive(owned && !showingSettings);
            footerStatus.text = live ? "开着此页不会暂停比赛 · F8 收起观看" : "普通游戏模式 · AI 不会自动接管";
        }

        void EnsureService()
        {
            if (Interlocked.CompareExchange(ref connecting, 1, 0) != 0) return;
            if (saveNote != null) saveNote.text = "正在准备本地赛场，首次打开需要几秒…";
            RefreshHome();
            string root = PlatformCompat.GameRoot();
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    bool ready = ProbeService();
                    if (!ready)
                    {
                        string script = Path.Combine(root, "tournament", "orchestrator.py");
                        if (!File.Exists(script)) throw new IOException();
                        string pyExe = PlatformCompat.FindPythonExecutable(root);
                        var info = new System.Diagnostics.ProcessStartInfo
                        {
                            FileName = pyExe,
                            Arguments = "\"" + script + "\"", WorkingDirectory = root,
                            UseShellExecute = false, CreateNoWindow = true,
                            WindowStyle = System.Diagnostics.ProcessWindowStyle.Hidden
                        };
                        System.Diagnostics.Process.Start(info);
                        for (int n = 0; n < 30 && !ready; n++) { Thread.Sleep(500); ready = ProbeService(); }
                    }
                    if (!ready) throw new IOException();
                    pendingConfig = HudPanel.Http("GET", Orchestrator + "/api/config", null);
                    pendingState = HudPanel.Http("GET", Orchestrator + "/api/state", null);
                    pendingNote = "准备就绪。确认上方选手后，点“开始 AI 比赛”。";
                }
                catch (Exception)
                {
                    pendingDisconnected = true;
                    pendingActionError = "赛场未能启动。请点“重试连接”；仍失败可运行根目录的 " + PlatformCompat.LauncherHintName + "。普通游戏可继续玩。";
                }
                finally { Interlocked.Exchange(ref connecting, 0); }
            });
        }

        static bool ProbeService()
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(Orchestrator + "/api/state"); req.Timeout = 1200;
                using (var response = req.GetResponse()) using (var reader = new StreamReader(response.GetResponseStream()))
                    return UiJson.Member(reader.ReadToEnd(), "canStart").Length > 0;
            }
            catch (Exception) { return false; }
        }

        void LeaveMatch()
        {
            if (actionBusy || !Arena.SessionActive) return;
            actionBusy = leaving = true; saveNote.text = "正在退出 AI 赛场，返回游戏主菜单…"; RefreshHome();
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string result = HudPanel.Http("POST", Orchestrator + "/api/match/leave", "{}");
                    if (Pick(result, "ok") != "true") { pendingActionError = "退出未完成，请重试。"; return; }
                    closeAfterLeave = true;
                }
                catch (Exception) { pendingActionError = "赛场连接中断，正在恢复普通游戏。"; closeAfterLeave = true; }
                finally { finishAction = true; }
            });
        }

        void ApplyHumanCoplayPreset()
        {
            if (!settingsLoaded || running || actionBusy) return;
            playModeValue = "simultaneous";
            if (playModeLabel != null) playModeLabel.text = "同场共玩";
            jevNextMatch = false;
            if (seats[0] != null)
            {
                seats[0].provider = "human";
                seats[0].providerLabel.text = "真人玩家";
                if (string.IsNullOrWhiteSpace(seats[0].name.text) || seats[0].name.text.Equals("deepseek", StringComparison.OrdinalIgnoreCase))
                    seats[0].name.text = "玩家1";
                ApplyProviderDefaults(seats[0]);
                RefreshSeat(seats[0]);
            }
            for (int i = 1; i < seats.Length; i++)
            {
                if (seats[i] == null) continue;
                if (seats[i].provider == "human" || seats[i].provider == "off")
                {
                    seats[i].provider = "fake";
                    seats[i].providerLabel.text = "本地 AI";
                    ApplyProviderDefaults(seats[i]);
                    RefreshSeat(seats[i]);
                }
            }
            saveNote.text = "已切换为「我 + AI 同场共玩」：1 号位由你控制，点下方按钮直接开玩！";
            Save();
            RefreshHome();
        }

        void ApplyMultiAiPreset()
        {
            if (!settingsLoaded || running || actionBusy) return;
            playModeValue = "simultaneous";
            if (playModeLabel != null) playModeLabel.text = "同场共玩";
            jevNextMatch = false;
            string[] fallbackNames = { "deepseek", "GLM", "kimi", "doubao" };
            for (int i = 0; i < seats.Length; i++)
            {
                if (seats[i] == null) continue;
                if (seats[i].provider == "human" || seats[i].provider == "off")
                {
                    seats[i].provider = "fake";
                    seats[i].providerLabel.text = "本地 AI";
                    if (seats[i].name.text == "玩家1" || seats[i].name.text == "我" || string.IsNullOrWhiteSpace(seats[i].name.text))
                        seats[i].name.text = fallbackNames[i];
                    ApplyProviderDefaults(seats[i]);
                    RefreshSeat(seats[i]);
                }
            }
            saveNote.text = "已切换为「多 AI 同场共玩」：4 位 AI 同时抢道具、同时起跑混战！";
            Save();
            RefreshHome();
        }

        void UpdateEntry()
        {
            if (curtain == null) return;
            if (pendingDisconnected) { pendingDisconnected = false; serviceReady = false; RefreshHome(); }
            if (pendingActionError != null)
            {
                saveNote.text = pendingActionError; pendingActionError = null;
                actionBusy = false; RefreshHome();
            }
            if (finishAction)
            {
                finishAction = false; actionBusy = leaving = false; confirmEntry = false;
                if (closeAfterStart || closeAfterLeave)
                {
                    if (closeAfterLeave && Arena.SessionActive) Arena.Instance?.LeaveSession();
                    saveNote.text = closeAfterLeave ? "已恢复普通游戏。想看 AI 比赛时再来开赛。" : "比赛已开始，按 F8 管理比赛。";
                    closeAfterStart = closeAfterLeave = false;
                    if (HudPanel.Open) Toggle();
                }
                RefreshHome();
            }
        }
    }
}
