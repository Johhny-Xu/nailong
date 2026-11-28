using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Vendor logos and chibi portraits for the seat cards, embedded at build
    /// time. Vendor is inferred from the contestant's model/name text.
    /// </summary>
    internal static class PortraitAssets
    {
        static readonly Dictionary<string, Sprite> Logos = new Dictionary<string, Sprite>();
        static readonly Dictionary<string, Sprite> Chibi = new Dictionary<string, Sprite>();
        static readonly Dictionary<string, string> LogoFiles = new Dictionary<string, string> {
            { "deepseek", "deepseek-color" }, { "doubao", "doubao-color" }, { "gemini", "gemini-color" },
            { "glm", "glm-cut" }, { "grok", "grok" }, { "kimi", "kimi-color" },
            { "longcat", "longcat-color" }, { "openai", "openai" }
        };
        static readonly Dictionary<string, string> ChibiNames = new Dictionary<string, string> {
            { "deepseek", "ds" }, { "openai", "gpt" }, { "gemini", "gemini" }, { "glm", "glm" },
            { "grok", "grok" }, { "kimi", "kimi" }, { "longcat", "longcat" }, { "doubao", "doubao" }
        };
        static bool loaded;

        internal static int LogoCount { get { Load(); return Logos.Count; } }
        internal static int ChibiCount { get { Load(); return Chibi.Count; } }

        internal static void Load()
        {
            if (loaded) return;
            loaded = true;
            var assembly = Assembly.GetExecutingAssembly();
            foreach (string resource in assembly.GetManifestResourceNames())
            {
                string key = null; Dictionary<string, Sprite> target = null;
                if (resource.StartsWith("AIArena.Logos.", StringComparison.Ordinal) && resource.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
                {
                    key = resource.Substring("AIArena.Logos.".Length);
                    key = key.Substring(0, key.Length - 4);
                    target = Logos;
                }
                else if (resource.StartsWith("AIArena.Chibi.", StringComparison.Ordinal) && resource.EndsWith("avatar.png", StringComparison.OrdinalIgnoreCase))
                {
                    // Logical name carries the character folder: AIArena.Chibi.ds\avatar.png
                    string rest = resource.Substring("AIArena.Chibi.".Length);
                    int cut = rest.IndexOfAny(new[] { '\\', '/' });
                    if (cut < 0) continue;
                    key = rest.Substring(0, cut);
                    target = Chibi;
                }
                if (key == null) continue;
                using (var stream = assembly.GetManifestResourceStream(resource))
                using (var bytes = new MemoryStream())
                {
                    if (stream == null) continue;
                    stream.CopyTo(bytes);
                    var texture = new Texture2D(2, 2, TextureFormat.RGBA32, false) { name = "头像_" + key, filterMode = FilterMode.Bilinear, wrapMode = TextureWrapMode.Clamp, hideFlags = HideFlags.HideAndDontSave };
                    if (!ImageConversion.LoadImage(texture, bytes.ToArray(), true)) { UnityEngine.Object.Destroy(texture); continue; }
                    var sprite = Sprite.Create(texture, new Rect(0, 0, texture.width, texture.height), new Vector2(.5f, .5f), 100);
                    sprite.name = key; sprite.hideFlags = HideFlags.HideAndDontSave;
                    target[key] = sprite;
                }
            }
            Plugin.Log.LogInfo("[AIArena] portrait assets: " + Logos.Count + " logos, " + Chibi.Count + " chibi");
        }

        /// <summary>Guess the vendor from the contestant's model and display name.</summary>
        internal static string Vendor(string model, string name)
        {
            string text = ((model ?? "") + " " + (name ?? "")).ToLowerInvariant();
            if (text.Contains("deepseek")) return "deepseek";
            if (text.Contains("glm") || text.Contains("zhipu") || text.Contains("chatglm")) return "glm";
            if (text.Contains("kimi") || text.Contains("moonshot")) return "kimi";
            if (text.Contains("doubao") || text.Contains("seed-") || text.Contains("ark-")) return "doubao";
            if (text.Contains("longcat")) return "longcat";
            if (text.Contains("gemini")) return "gemini";
            if (text.Contains("grok")) return "grok";
            if (text.Contains("gpt") || text.Contains("openai") || text.Contains("o4-")) return "openai";
            return null;
        }

        internal static Sprite Logo(string vendor)
        {
            Load();
            string file;
            if (vendor == null || !LogoFiles.TryGetValue(vendor, out file)) return null;
            Sprite sprite;
            return Logos.TryGetValue(file, out sprite) ? sprite : null;
        }

        internal static Sprite ChibiPortrait(string vendor)
        {
            Load();
            string folder;
            if (vendor == null || !ChibiNames.TryGetValue(vendor, out folder)) return null;
            Sprite sprite;
            return Chibi.TryGetValue(folder, out sprite) ? sprite : null;
        }
    }
}
