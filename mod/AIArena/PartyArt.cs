using UnityEngine;
using UnityEngine.UI;
using I2.Loc;

namespace AIArena
{
    /// <summary>The level HUD borrows inventory paper, rather than a tablet colour scheme.</summary>
    internal static class PartyArt
    {
        internal static readonly Color Ink = new Color(.18f, .16f, .13f);
        internal static readonly Color Paper = new Color(1f, .99f, .95f);
        internal static readonly Color Pencil = new Color(.43f, .39f, .31f);
        internal static Sprite PaperSprite, ButtonSprite;
        internal static Font Font;
        internal static string FontSource = "游戏名牌字体";

        internal static bool Load()
        {
            if (PaperSprite != null && ButtonSprite != null && Font != null) return true;
            if (Font == null)
            {
                Font = HudPanel.GameFont();
                try
                {
                    foreach (string term in LocalizationManager.GetTermsList())
                    {
                        if (LocalizationManager.GetTermData(term)?.TermType != eTermType.Font) continue;
                        string english = LocalizationManager.GetTranslation(term, FixForRTL: false, overrideLanguage: "English");
                        if (string.IsNullOrEmpty(english) || !english.EndsWith(Font.name, System.StringComparison.OrdinalIgnoreCase)) continue;
                        string translated = LocalizationManager.GetTranslation(term, FixForRTL: false, overrideLanguage: "Chinese (Simplified)");
                        var localized = string.IsNullOrEmpty(translated) ? null : LocalizationManager.GetTranslatedObject<Font>(translated);
                        if (localized != null && localized.HasCharacter('赛')) { Font = localized; FontSource = term; break; }
                    }
                }
                catch (System.Exception) { }
            }
            foreach (var page in Resources.FindObjectsOfTypeAll<InventoryPage>())
                if (page.pagePaper != null && page.pagePaper.sprite != null) { PaperSprite = page.pagePaper.sprite; break; }
            foreach (var button in Resources.FindObjectsOfTypeAll<TabletButton>())
                if (button.background != null && button.background.sprite != null) { ButtonSprite = button.background.sprite; break; }
            return PaperSprite != null && ButtonSprite != null && Font != null;
        }

        internal static Image Sheet(Transform parent, string name, Vector2 anchor, Vector2 pos, Vector2 size, float angle = 0)
        {
            var go = new GameObject(name, typeof(RectTransform), typeof(Image)); go.transform.SetParent(parent, false);
            var image = go.GetComponent<Image>(); image.sprite = PaperSprite; image.type = Image.Type.Sliced; image.color = Paper; image.raycastTarget = false;
            var rect = image.rectTransform; rect.anchorMin = rect.anchorMax = anchor; rect.anchoredPosition = pos; rect.sizeDelta = size; rect.localEulerAngles = new Vector3(0, 0, angle);
            var shadow = go.AddComponent<Shadow>(); shadow.effectColor = new Color(.12f, .10f, .06f, .22f); shadow.effectDistance = new Vector2(2, -3);
            return image;
        }

        internal static Image Tape(Transform parent, Color color, Vector2 pos, Vector2 size, float angle = 0)
        {
            var go = new GameObject("选手贴纸", typeof(RectTransform), typeof(Image)); go.transform.SetParent(parent, false);
            var image = go.GetComponent<Image>(); image.sprite = ButtonSprite; image.type = Image.Type.Sliced; image.color = Color.Lerp(Color.white, color, .58f); image.raycastTarget = false;
            image.rectTransform.anchoredPosition = pos; image.rectTransform.sizeDelta = size; image.rectTransform.localEulerAngles = new Vector3(0, 0, angle);
            return image;
        }
    }
}
