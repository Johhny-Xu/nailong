using System.Collections.Generic;
using UnityEngine;
using UnityEngine.UI;

namespace AIArena
{
    /// <summary>Render-only masks for human hints; their timers, state and input remain native.</summary>
    internal static class SpectatorControls
    {
        static readonly Dictionary<Renderer, bool> Renderers = new Dictionary<Renderer, bool>();
        static readonly Dictionary<Graphic, float> Graphics = new Dictionary<Graphic, float>();
        static readonly HashSet<ReadyMessage> Ready = new HashSet<ReadyMessage>();
        static readonly HashSet<SuicideNote> SuicideNotes = new HashSet<SuicideNote>();
        static readonly List<Renderer> GoneRenderers = new List<Renderer>();
        static readonly List<Graphic> GoneGraphics = new List<Graphic>();
        static readonly List<ReadyMessage> GoneReady = new List<ReadyMessage>();
        static readonly List<SuicideNote> GoneNotes = new List<SuicideNote>();
        static bool hiding;
        static float nextScan;
        internal static int HiddenCount => Renderers.Count + Graphics.Count;
        internal static int ReadyHintCount => Ready.Count;
        internal static int SuicideNoteCount => SuicideNotes.Count;
        internal static bool SuicideNoteVisible { get { foreach (var note in SuicideNotes) if (note != null && note.NoteCanvas != null && note.NoteCanvas.enabled) return true; return false; } }
        internal static bool SuicideNoteRequested { get { foreach (var note in SuicideNotes) if (note != null && note.Visible) return true; return false; } }
        internal static float SuicideNoteDelay { get { float delay = 0; foreach (var note in SuicideNotes) if (note != null) delay = Mathf.Max(delay, note.MaxRunTime); return delay; } }
        internal static float ReadyHintAlpha
        {
            get
            {
                foreach (var item in Renderers) if (item.Key != null && item.Key.enabled && item.Key.gameObject.activeInHierarchy && !item.Key.forceRenderingOff) return 1;
                foreach (var item in Graphics) if (item.Key != null && item.Key.isActiveAndEnabled && item.Key.canvasRenderer.GetAlpha() > .01f) return item.Key.canvasRenderer.GetAlpha();
                return 0;
            }
        }
        static void Cache(Graphic graphic)
        {
            if (graphic != null && !Graphics.ContainsKey(graphic)) Graphics.Add(graphic, graphic.canvasRenderer.GetAlpha());
        }
        static void CacheRoot(Component root)
        {
            if (root == null) return;
            foreach (var renderer in root.GetComponentsInChildren<Renderer>(true))
                if (!Renderers.ContainsKey(renderer)) Renderers.Add(renderer, renderer.forceRenderingOff);
            foreach (var graphic in root.GetComponentsInChildren<Graphic>(true)) Cache(graphic);
        }
        static void CacheButtons(CursorControlHintButton[] buttons)
        {
            if (buttons != null) foreach (var button in buttons) CacheRoot(button);
        }
        internal static void Tick(bool hide)
        {
            hiding = hide;
            if (!hide)
            {
                foreach (var item in Renderers) if (item.Key != null) item.Key.forceRenderingOff = item.Value;
                foreach (var item in Graphics) if (item.Key != null) item.Key.canvasRenderer.SetAlpha(item.Value);
                foreach (var note in SuicideNotes) if (note != null && note.NoteCanvas != null) note.NoteCanvas.enabled = note.Visible;
                SuicideNotes.Clear();
                Renderers.Clear(); Graphics.Clear(); Ready.Clear(); nextScan = 0;
                return;
            }
            if (Time.unscaledTime >= nextScan)
            {
                nextScan = Time.unscaledTime + 1;
                GoneRenderers.Clear(); GoneGraphics.Clear(); GoneReady.Clear();
                foreach (var item in Renderers) if (item.Key == null) GoneRenderers.Add(item.Key);
                foreach (var item in Graphics) if (item.Key == null) GoneGraphics.Add(item.Key);
                foreach (var item in Ready) if (item == null) GoneReady.Add(item);
                foreach (var item in GoneRenderers) Renderers.Remove(item);
                foreach (var item in GoneGraphics) Graphics.Remove(item);
                foreach (var item in GoneReady) Ready.Remove(item);
                GoneNotes.Clear(); foreach (var note in SuicideNotes) if (note == null) GoneNotes.Add(note);
                foreach (var note in GoneNotes) SuicideNotes.Remove(note);
                foreach (var hint in Object.FindObjectsOfType<HoldBToGiveUp>())
                {
                    CacheRoot(hint); Cache(hint.text); Cache(hint.buttonImage); Cache(hint.buttonbackground); CacheRoot(hint.multiControllerButton);
                }
                foreach (var ready in Object.FindObjectsOfType<ReadyMessage>())
                {
                    Ready.Add(ready); CacheRoot(ready);
                }
                foreach (var note in Object.FindObjectsOfType<SuicideNote>()) { SuicideNotes.Add(note); CacheRoot(note); }
                foreach (var cursor in Object.FindObjectsOfType<CursorControlHints>())
                {
                    CacheButtons(cursor.hintButtons); CacheButtons(cursor.altHintButtons); CacheButtons(cursor.crossButtons); CacheButtons(cursor.circleButtons);
                }
            }
            Enforce();
        }
        internal static void Enforce()
        {
            if (!hiding) return;
            foreach (var item in Renderers) if (item.Key != null) item.Key.forceRenderingOff = true;
            foreach (var item in Graphics) if (item.Key != null) item.Key.canvasRenderer.SetAlpha(0);
            // SuicideNote uses unscaled time and can Show even while Arena is
            // frozen. Mask its dedicated canvas without resetting that timer.
            foreach (var note in SuicideNotes) if (note != null && note.NoteCanvas != null) note.NoteCanvas.enabled = false;
        }
    }
}
