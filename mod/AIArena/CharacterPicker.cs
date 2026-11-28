using System;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    internal partial class SettingsUi
    {
        GameObject characterPicker;
        RectTransform characterSheet;
        Text characterTitle, characterNote;
        readonly Button[] characterButtons = new Button[Animals.Length];
        readonly Image[] characterPortraits = new Image[Animals.Length];
        readonly Text[] characterBadges = new Text[Animals.Length];
        Seat characterSeat;

        void BuildCharacterPicker()
        {
            var shade = Box(curtain.transform, "角色选择遮罩", new Color(0, 0, 0, .4f));
            shade.anchorMin = Vector2.zero; shade.anchorMax = Vector2.one; shade.offsetMin = shade.offsetMax = Vector2.zero;
            characterPicker = shade.gameObject;
            var dismiss = characterPicker.AddComponent<Button>();
            dismiss.targetGraphic = shade.GetComponent<Image>(); dismiss.transition = Selectable.Transition.None;
            dismiss.onClick.AddListener(() => characterPicker.SetActive(false));
            characterSheet = Box(shade, "角色选择", paper);
            Place(characterSheet, new Vector2(.5f, .5f), Vector2.zero,
                new Vector2(Mathf.Min(800, curtain.GetComponent<RectTransform>().rect.width - 32), 566));
            var shadow = characterSheet.gameObject.AddComponent<Shadow>(); shadow.effectColor = new Color(0, 0, 0, .3f); shadow.effectDistance = new Vector2(0, -6);
            var layout = characterSheet.gameObject.AddComponent<VerticalLayoutGroup>();
            layout.padding = new RectOffset(24, 24, 20, 20); layout.spacing = 12;
            layout.childForceExpandHeight = false; layout.childControlWidth = layout.childControlHeight = true;
            var header = Row(characterSheet, 40);
            characterTitle = Label(header, "选择角色", 530, 26, FontStyle.Normal);
            var close = MakeButton(header, "返回", 100, () => characterPicker.SetActive(false)); Quiet(close);
            Label(characterSheet, "AI 赛场可选全部基础角色。每位选手使用不同的动物。", 700, 17, FontStyle.Normal).GetComponent<LayoutElement>().preferredHeight = 28;
            var grid = new GameObject("角色头像网格", typeof(RectTransform), typeof(GridLayoutGroup), typeof(LayoutElement));
            grid.transform.SetParent(characterSheet, false); grid.GetComponent<LayoutElement>().preferredHeight = 334;
            var g = grid.GetComponent<GridLayoutGroup>(); g.constraint = GridLayoutGroup.Constraint.FixedColumnCount; g.constraintCount = 5;
            g.cellSize = new Vector2(140, 104); g.spacing = new Vector2(10, 10); g.childAlignment = TextAnchor.MiddleCenter;
            for (int i = 0; i < Animals.Length; i++)
            {
                int chosen = i;
                var tile = Box(grid.transform, "角色_" + Animals[i], Color.white);
                var button = tile.gameObject.AddComponent<Button>(); characterButtons[i] = button;
                button.targetGraphic = tile.GetComponent<Image>();
                button.onClick.AddListener(() => PickCharacter(chosen));
                var c = button.colors; c.highlightedColor = new Color(1, .91f, .62f); c.pressedColor = buttonColor; c.disabledColor = new Color(.92f, .93f, .91f); button.colors = c;
                var portrait = new GameObject("头像", typeof(RectTransform), typeof(Image)); portrait.transform.SetParent(tile, false);
                characterPortraits[i] = portrait.GetComponent<Image>(); characterPortraits[i].raycastTarget = false; characterPortraits[i].preserveAspect = true;
                Place(characterPortraits[i].rectTransform, new Vector2(.5f, 1), new Vector2(0, -34), new Vector2(58, 58));
                var name = Label(tile, AnimalLabels[i], 136, 18, FontStyle.Normal); UiTextLayout.Single(name);
                Place(name.rectTransform, new Vector2(.5f, 0), new Vector2(0, 29), new Vector2(136, 26));
                characterBadges[i] = Label(tile, "", 136, 12, FontStyle.Normal); UiTextLayout.Single(characterBadges[i]);
                Place(characterBadges[i].rectTransform, new Vector2(.5f, 0), new Vector2(0, 10), new Vector2(136, 18));
            }
            characterNote = Label(characterSheet, "", 700, 15, FontStyle.Normal);
            UiTextLayout.Multiline(characterNote); characterNote.GetComponent<LayoutElement>().preferredHeight = 54;
            characterPicker.SetActive(false);
        }

        void OpenCharacterPicker(Seat seat)
        {
            if (characterPicker == null) BuildCharacterPicker();
            characterSeat = seat;
            characterTitle.text = "给“" + seat.name.text + "”选择角色";
            if (rosterLibrary == null)
            { var libraries = Resources.FindObjectsOfTypeAll<CharacterSpriteManager>(); if (libraries.Length > 0) rosterLibrary = libraries[0]; }
            for (int i = 0; i < Animals.Length; i++)
            {
                bool used = false;
                foreach (var peer in seats) if (peer != seat && peer != null && peer.character == Animals[i]) { used = true; break; }
                bool current = seat.character == Animals[i];
                characterButtons[i].interactable = !used;
                characterBadges[i].text = current ? "当前角色" : used ? "其他选手已选" : "";
                characterBadges[i].color = current ? new Color(.3f, .45f, .25f) : new Color(.45f, .47f, .45f);
                characterButtons[i].GetComponent<Image>().color = current ? new Color(1, .91f, .62f) : Color.white;
                if (rosterLibrary != null && Enum.TryParse(Animals[i], out Character.Animals animal))
                    characterPortraits[i].sprite = rosterLibrary.GetCharacterSprites(animal)?.Portrait;
                characterPortraits[i].enabled = characterPortraits[i].sprite != null;
                characterPortraits[i].color = new Color(1, 1, 1, characterButtons[i].interactable ? 1 : .35f);
            }
            characterNote.text = "共 " + Animals.Length + " 种基础角色；不会修改原版存档的解锁进度。"
                + "\n换角色不会更换模型、名字和人设。选择后记得保存，下一场生效。";
            characterPicker.SetActive(true); characterPicker.transform.SetAsLastSibling();
        }

        void PickCharacter(int index)
        {
            if (characterSeat == null || !characterButtons[index].interactable) return;
            foreach (var peer in seats) if (peer != characterSeat && peer != null && peer.character == Animals[index]) { OpenCharacterPicker(characterSeat); return; }
            characterSeat.character = Animals[index]; characterSeat.characterLabel.text = AnimalLabels[index];
            characterPicker.SetActive(false);
            saveNote.text = "已选择“" + AnimalLabels[index] + "”。点“保存设置”，下一场使用这个角色。";
            RefreshHome();
        }
    }
}
