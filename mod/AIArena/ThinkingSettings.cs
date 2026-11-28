using System;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    internal partial class SettingsUi
    {
        static readonly string[] ThinkingModes = { "default", "enabled", "disabled" };
        static readonly string[] ThinkingLabels = { "默认", "开启", "关闭" };
        static readonly string[] DeepSeekEfforts = { "", "low", "high", "max" };
        static readonly string[] DeepSeekEffortLabels = { "默认", "低", "高", "最高" };
        static readonly string[] GeneralEfforts = { "", "minimal", "low", "medium", "high", "xhigh", "max" };
        static readonly string[] GeneralEffortLabels = { "默认", "最低", "低", "中", "高", "更高", "最高" };

        void AddThinkingControls(Transform row, Seat seat)
        {
            Label(row, "思考模式", 64, 14, FontStyle.Normal);
            seat.thinkingLabel = MakeButton(row, "默认", 84, () => OpenList(seat.thinkingLabel.rectTransform, ThinkingLabels, label =>
            {
                string mode = ThinkingModes[Array.IndexOf(ThinkingLabels, label)];
                seat.thinkingJson = mode == "default" ? "null" : "{\"type\":\"" + mode + "\"}";
                if (mode != "disabled" && seat.reasoningEffort == "none") seat.reasoningEffort = "";
                RefreshThinking(seat);
            }));
            Label(row, "强度", 40, 14, FontStyle.Normal);
            seat.effortLabel = MakeButton(row, "默认", 88, () =>
            {
                string[] choices = DeepSeekSeat(seat) ? DeepSeekEffortLabels : GeneralEffortLabels;
                string[] values = DeepSeekSeat(seat) ? DeepSeekEfforts : GeneralEfforts;
                OpenList(seat.effortLabel.rectTransform, choices, label => { seat.reasoningEffort = values[Array.IndexOf(choices, label)]; RefreshThinking(seat); });
            });
        }

        static bool DeepSeekSeat(Seat seat)
        {
            if (seat.model != null && seat.model.text.Trim().StartsWith("deepseek-", StringComparison.OrdinalIgnoreCase)) return true;
            return seat.url != null && Uri.TryCreate(seat.url.text, UriKind.Absolute, out Uri uri) && uri.Host.Equals("api.deepseek.com", StringComparison.OrdinalIgnoreCase);
        }

        void RefreshThinking(Seat seat)
        {
            if (seat.thinkingLabel == null || seat.effortLabel == null) return;
            bool supported = seat.provider != "fake" && seat.provider != "human" && seat.provider != "mcp" && seat.provider != "off" && seat.provider != "anthropic";
            string mode = UiJson.Pick(seat.thinkingJson, "type");
            if (mode.Length == 0 && seat.reasoningEffort == "none") mode = "disabled";
            int index = Array.IndexOf(ThinkingModes, mode); if (index < 0) index = 0;
            seat.thinkingLabel.text = supported ? ThinkingLabels[index] : "默认";
            string effort = seat.reasoningEffort ?? "";
            if (DeepSeekSeat(seat))
            {
                if (effort == "minimal") effort = "low";
                if (effort == "medium" || effort == "xhigh") effort = "high";
                if (effort == "ultra") effort = "max";
            }
            seat.effortLabel.text = DisplayValue(effort, GeneralEfforts, GeneralEffortLabels);
            if (effort == "none") seat.effortLabel.text = "不推理";
            seat.thinkingLabel.GetComponentInParent<Button>(true).interactable = supported;
            seat.effortLabel.GetComponentInParent<Button>(true).interactable = supported && mode != "disabled";
            if (seat.hint == null) return;
            seat.hint.text = seat.provider == "human" ? "由你使用键盘/鼠标或手柄亲自操控（F1~F6 发快捷表情），自动启用同场共玩。"
                : seat.provider == "mcp" ? "由局域网 CLI 或其他 Agent 通过 MCP（端口 28901）作为 AI 实时操控。"
                : seat.provider == "off" ? "空席本场不上场（全队至少保留 2 位活跃选手）。"
                : seat.provider == "fake" ? "本地智能 AI（无需 Key），同场共玩模式下全地图实时跑图与摆放。"
                : seat.provider == "anthropic" ? "Anthropic 的 thinking 需专用预算参数；本页暂不提供控制，保留原有配置。"
                : mode == "disabled" ? "thinking 已关闭，强度暂不生效。先切换为“开启”，再选择强度。"
                : DeepSeekSeat(seat) ? "DeepSeek 支持低 / 高 / 最高；默认开启 thinking，强度默认高。越高通常越慢。"
                : "强度档位取决于模型。关闭仅适用于支持关闭推理的接口；不确定时选默认。";
        }
    }
}
