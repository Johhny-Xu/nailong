using System;
using System.IO;
using UnityEngine;
using UnityEngine.UI;
using UnityEngine.Video;

namespace AIArena
{
    // Playback uses captured game frames: it cannot change a score or drift in physics.
    internal sealed class ReplayViewer : MonoBehaviour
    {
        static ReplayViewer self;
        GameObject canvas;
        VideoPlayer player;
        RenderTexture texture;
        Text hint;
        internal static bool Active => self != null && self.canvas != null;
        [Serializable] sealed class Request { public string path = ""; }
        void Awake() { self = this; }
        internal static string Watch(string json)
        {
            if (self == null) return GameApi.Error("回放播放器尚未就绪");
            if (!Arena.SessionActive && UnityEngine.SceneManagement.SceneManager.GetActiveScene().name != "MainMenu")
                return GameApi.Error("请先回到主菜单再看回放，避免影响普通对局");
            string root = Path.GetFullPath(Path.Combine(PlatformCompat.GameRoot(), "logs")) + Path.DirectorySeparatorChar;
            string path = Path.GetFullPath(JsonUtility.FromJson<Request>(json)?.path ?? "");
            string fileName = Path.GetFileName(path);
            bool allowed = fileName == "playback.mp4" || fileName == "broadcast_edit.mp4" || fileName == "highlights.mp4";
            if (!path.StartsWith(root, StringComparison.OrdinalIgnoreCase) || !allowed || !File.Exists(path))
                return GameApi.Error("未找到本地完整回放");
            self.Begin(path); return "{\"ok\":true}";
        }
        void Begin(string path)
        {
            Close();
            SettingsUi.CloseForReplay();
            canvas = new GameObject("原场回放", typeof(Canvas), typeof(CanvasScaler), typeof(GraphicRaycaster));
            canvas.transform.SetParent(transform, false);
            canvas.GetComponent<Canvas>().renderMode = RenderMode.ScreenSpaceOverlay;
            canvas.GetComponent<Canvas>().sortingOrder = 31000;
            var shade = new GameObject("回放底色", typeof(RectTransform), typeof(Image)); shade.transform.SetParent(canvas.transform, false);
            var shadeRect = shade.GetComponent<RectTransform>(); shadeRect.anchorMin = Vector2.zero; shadeRect.anchorMax = Vector2.one; shadeRect.offsetMin = shadeRect.offsetMax = Vector2.zero;
            shade.GetComponent<Image>().color = Color.black;
            var background = new GameObject("回放画面", typeof(RectTransform), typeof(RawImage)); background.transform.SetParent(canvas.transform, false);
            var rect = background.GetComponent<RectTransform>(); rect.anchorMin = Vector2.zero; rect.anchorMax = Vector2.one; rect.offsetMin = rect.offsetMax = Vector2.zero;
            texture = new RenderTexture(1920, 1080, 0, RenderTextureFormat.ARGB32); texture.Create();
            var raw = background.GetComponent<RawImage>(); raw.texture = texture; raw.color = Color.white;
            var fit = background.AddComponent<AspectRatioFitter>(); fit.aspectMode = AspectRatioFitter.AspectMode.FitInParent; fit.aspectRatio = 16f / 9;
            player = canvas.AddComponent<VideoPlayer>(); player.playOnAwake = false; player.source = VideoSource.Url; player.url = path;
            player.renderMode = VideoRenderMode.RenderTexture; player.targetTexture = texture; player.audioOutputMode = VideoAudioOutputMode.Direct;
            player.isLooping = false; player.skipOnDrop = false;
            var label = new GameObject("回放操作提示", typeof(RectTransform), typeof(Text), typeof(Outline)); label.transform.SetParent(canvas.transform, false);
            hint = label.GetComponent<Text>(); hint.font = PlatformCompat.CreateUiFont(20); hint.fontSize = 20;
            hint.text = "原场回放 · 已跳过思考等待     空格 暂停 / 继续     Esc 退出"; hint.alignment = TextAnchor.MiddleCenter; hint.raycastTarget = false;
            var r = hint.rectTransform; r.anchorMin = new Vector2(0, 0); r.anchorMax = new Vector2(1, 0); r.sizeDelta = new Vector2(0, 42); r.anchoredPosition = new Vector2(0, 24);
            player.errorReceived += (_, message) => { hint.text = "回放播放失败：" + message + "   Esc 返回"; };
            player.loopPointReached += _ => { hint.text = "本场回放结束 · Esc 返回游戏"; };
            player.Play();
        }
        void Update()
        {
            if (canvas == null) return;
            if (Input.GetKeyDown(KeyCode.Escape)) { Close(); return; }
            if (player != null && Input.GetKeyDown(KeyCode.Space)) { if (player.isPlaying) player.Pause(); else player.Play(); }
        }
        void Close()
        {
            if (player != null) player.Stop(); player = null;
            if (canvas != null) Destroy(canvas); canvas = null;
            if (texture != null) { texture.Release(); Destroy(texture); } texture = null;
        }
        void OnDestroy() { Close(); if (self == this) self = null; }
    }
}
