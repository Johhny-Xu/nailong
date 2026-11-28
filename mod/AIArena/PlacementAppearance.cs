using System;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    /// <summary>Read the native neutral appearance without changing a piece's tint or hover state.</summary>
    internal static class PlacementAppearance
    {
        static readonly FieldInfo InitialColors = typeof(Placeable).GetField("initialColors", BindingFlags.Instance | BindingFlags.NonPublic);

        internal static bool IsVisibleArt(SpriteRenderer sprite, Placeable piece)
        {
            return sprite != null && sprite.sprite != null && sprite.enabled && sprite.gameObject.activeInHierarchy
                && Array.IndexOf(piece.PlacementGuides ?? Array.Empty<SpriteRenderer>(), sprite) < 0;
        }

        internal static Color NeutralColor(SpriteRenderer sprite)
        {
            var owner = sprite.GetComponentInParent<Placeable>();
            int index = owner != null ? Array.IndexOf(owner.ArtSprites ?? Array.Empty<SpriteRenderer>(), sprite) : -1;
            if (index < 0) return sprite.color;
            if (owner.noneDefaultColors)
            {
                var colors = InitialColors?.GetValue(owner) as Color[];
                return colors != null && index < colors.Length ? colors[index] : sprite.color;
            }
            var settings = GameSettings.GetInstance();
            return settings != null ? settings.neutralColor : sprite.color;
        }

        internal static void Copy(SpriteRenderer source, SpriteRenderer target)
        {
            target.sprite = source.sprite;
            target.sharedMaterials = source.sharedMaterials;
            var properties = new MaterialPropertyBlock();
            source.GetPropertyBlock(properties); target.SetPropertyBlock(properties);
            target.color = NeutralColor(source);
            target.flipX = source.flipX; target.flipY = source.flipY;
            target.drawMode = source.drawMode; target.size = source.size; target.tileMode = source.tileMode;
            target.maskInteraction = source.maskInteraction; target.spriteSortPoint = source.spriteSortPoint;
            target.sortingLayerID = source.sortingLayerID; target.sortingOrder = source.sortingOrder + 2;
        }

        [Serializable] sealed class SpriteInfo
        {
            public string name, sprite, shader; public bool enabled, active, art, guide, propertyOverrides;
            public Color color, neutral; public Vector3 size;
        }
        [Serializable] sealed class PieceInfo
        {
            public string name; public int id, hoverCount; public bool placed, inScene, customColors; public SpriteInfo[] sprites;
        }
        internal static string Describe(string name)
        {
            var pieces = new List<PieceInfo>();
            foreach (var piece in Resources.FindObjectsOfTypeAll<Placeable>())
            {
                if (piece.Name != name) continue;
                var sprites = new List<SpriteInfo>();
                foreach (var sprite in piece.GetComponentsInChildren<SpriteRenderer>(true))
                {
                    var properties = new MaterialPropertyBlock(); sprite.GetPropertyBlock(properties);
                    sprites.Add(new SpriteInfo { name = sprite.name, sprite = sprite.sprite != null ? sprite.sprite.name : "",
                        shader = sprite.sharedMaterial != null && sprite.sharedMaterial.shader != null ? sprite.sharedMaterial.shader.name : "",
                        enabled = sprite.enabled, active = sprite.gameObject.activeInHierarchy,
                        art = Array.IndexOf(piece.ArtSprites ?? Array.Empty<SpriteRenderer>(), sprite) >= 0,
                        guide = Array.IndexOf(piece.PlacementGuides ?? Array.Empty<SpriteRenderer>(), sprite) >= 0,
                        propertyOverrides = !properties.isEmpty, color = sprite.color, neutral = NeutralColor(sprite), size = sprite.bounds.size });
                }
                pieces.Add(new PieceInfo { name = piece.Name, id = piece.ID, hoverCount = piece.HoveredCursors?.Count ?? 0,
                    placed = piece.Placed, inScene = piece.gameObject.scene.IsValid(), customColors = piece.noneDefaultColors, sprites = sprites.ToArray() });
            }
            return "{\"pieces\":[" + string.Join(",", pieces.ConvertAll(piece => "{\"name\":\"" + HudPanel.Escape(piece.name)
                + "\",\"id\":" + piece.id + ",\"hoverCount\":" + piece.hoverCount + ",\"placed\":" + (piece.placed ? "true" : "false")
                + ",\"inScene\":" + (piece.inScene ? "true" : "false") + ",\"customColors\":" + (piece.customColors ? "true" : "false")
                + ",\"sprites\":[" + string.Join(",", Array.ConvertAll(piece.sprites, sprite => JsonUtility.ToJson(sprite))) + "]}")) + "]}";
        }
    }
}
