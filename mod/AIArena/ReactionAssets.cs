using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    /// <summary>User-supplied PNGs, embedded unchanged so deployed games need no asset paths.</summary>
    internal static class ReactionAssets
    {
        static readonly Dictionary<string, Sprite> Sprites = new Dictionary<string, Sprite>();
        static readonly Dictionary<string, string> Aliases = new Dictionary<string, string> {
            { "laugh", "lol" }, { "smug", "playingcool" }, { "shock", "scared" }, { "cry", "sad" },
            { "angry", "dying" }, { "heart", "thanks" }, { "clap", "respect" }, { "party", "happy" }
        };
        static bool loaded;
        internal static int Count => Sprites.Count;
        internal static string Resolve(string mood) => mood != null && Aliases.TryGetValue(mood, out var canonical) ? canonical : mood ?? "";
        internal static void Load()
        {
            if (loaded) return;
            loaded = true;
            var assembly = Assembly.GetExecutingAssembly();
            foreach (string resource in assembly.GetManifestResourceNames())
            {
                if (!resource.StartsWith("AIArena.Reactions.", StringComparison.Ordinal) || !resource.EndsWith(".png", StringComparison.OrdinalIgnoreCase)) continue;
                string key = resource.Substring(resource.LastIndexOf('_') + 1);
                key = key.Substring(0, key.Length - 4);
                using (var stream = assembly.GetManifestResourceStream(resource))
                using (var bytes = new MemoryStream())
                {
                    stream.CopyTo(bytes);
                    var texture = new Texture2D(2, 2, TextureFormat.RGBA32, false) { name = "派对表情_" + key, filterMode = FilterMode.Bilinear, wrapMode = TextureWrapMode.Clamp, hideFlags = HideFlags.HideAndDontSave };
                    if (!ImageConversion.LoadImage(texture, bytes.ToArray(), true)) { UnityEngine.Object.Destroy(texture); continue; }
                    var sprite = Sprite.Create(texture, new Rect(0, 0, texture.width, texture.height), new Vector2(.5f, .5f), 100);
                    sprite.name = key; sprite.hideFlags = HideFlags.HideAndDontSave;
                    Sprites[key] = sprite;
                }
            }
        }
        internal static Sprite Get(string mood) { Load(); Sprites.TryGetValue(Resolve(mood), out var sprite); return sprite; }
    }
}
