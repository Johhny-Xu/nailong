using System;
using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    internal static class UiTextLayout
    {
        internal static void Single(Text text, TextAnchor alignment = TextAnchor.MiddleCenter)
        {
            Configure(text, alignment, 1f, true);
        }

        internal static void Multiline(Text text, TextAnchor alignment = TextAnchor.UpperLeft)
        {
            Configure(text, alignment, 1.08f, false);
        }

        static void Configure(Text text, TextAnchor alignment, float spacing, bool geometry)
        {
            text.alignment = alignment;
            text.alignByGeometry = geometry;
            text.lineSpacing = spacing;
            text.horizontalOverflow = HorizontalWrapMode.Wrap;
            text.verticalOverflow = VerticalWrapMode.Truncate;
            text.resizeTextForBestFit = true;
            text.resizeTextMaxSize = text.fontSize;
            text.resizeTextMinSize = Mathf.Max(10, text.fontSize - 4);
        }

        [Serializable] class LabelInfo
        {
            public string region, text, alignment;
            public int lines, fontSize;
            public float x, y, width, height;
        }

        // Called on demand by /hud/info, never while drawing. Input values are
        // excluded, including password fields and custom endpoint addresses.
        internal static string Describe(Transform root)
        {
            var labels = new List<string>();
            if (root == null) return "[]";
            Canvas.ForceUpdateCanvases();
            foreach (var text in root.GetComponentsInChildren<Text>())
            {
                if (!text.isActiveAndEnabled || string.IsNullOrEmpty(text.text) || text.GetComponentInParent<InputField>() != null) continue;
                bool visible = true;
                foreach (var group in text.GetComponentsInParent<CanvasGroup>()) if (group.alpha < .01f) { visible = false; break; }
                if (!visible) continue;
                var corners = new Vector3[4]; text.rectTransform.GetWorldCorners(corners);
                labels.Add(JsonUtility.ToJson(new LabelInfo {
                    region = text.transform.parent.name, text = text.text, alignment = text.alignment.ToString(),
                    lines = text.cachedTextGenerator.lineCount, fontSize = text.resizeTextForBestFit ? text.cachedTextGenerator.fontSizeUsedForBestFit : text.fontSize,
                    x = corners[0].x, y = Screen.height - corners[1].y, width = corners[2].x - corners[0].x, height = corners[2].y - corners[0].y
                }));
            }
            return "[" + string.Join(",", labels) + "]";
        }
    }
}
