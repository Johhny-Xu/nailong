using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Live engine piece audit & controlled sandbox lab for extracting 100% ground-truth
    /// collider geometry, Q/E directional vectors, gameplay parameters, and probe supportability
    /// for every UCH prefab, plus deterministic piece placement/clearing for physics self-tests.
    /// </summary>
    internal static class PieceAuditLab
    {
        private static readonly CultureInfo Ci = CultureInfo.InvariantCulture;
        private static readonly Assembly GameAsm = typeof(Placeable).Assembly;
        private static readonly FieldInfo IdCounterField =
            typeof(Placeable).GetField("idCount", BindingFlags.Static | BindingFlags.NonPublic);
        private static readonly List<GameObject> LabSpawned = new List<GameObject>();

        private static readonly KeyValuePair<TagComparer.Tag, string>[] NamedTags =
        {
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Solid, "Solid"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Hazard, "Hazard"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Goal, "Goal"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.NoPlace, "NoPlace"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.NotWall, "NotWall"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.SolidNotWall, "SolidNotWall"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.PlacementIndicator, "PlacementIndicator"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Attachment, "Attachment"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Body, "Body"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.AttachedPiece, "AttachedPiece"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.NoAttach, "NoAttach"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Deathpit, "Deathpit"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.OneWay, "OneWay"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Attachable, "Attachable"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Start, "Start"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.NoPhysicModifier, "NoPhysicModifier"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.StartProtection, "StartProtection"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.BlockProjectiles, "BlockProjectiles"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.SpecialButton, "SpecialButton"),
            new KeyValuePair<TagComparer.Tag, string>(TagComparer.Tag.Impulse, "Impulse"),
        };

        internal static List<string> DecodeTagFlags(TagComparer.Tag mask)
        {
            var list = new List<string>();
            int raw = (int)mask;
            if (raw == 0) return list;
            for (int i = 0; i < NamedTags.Length; i++)
            {
                int bit = (int)NamedTags[i].Key;
                if (bit != 0 && (raw & bit) == bit)
                    list.Add(NamedTags[i].Value);
            }
            return list;
        }

        internal static string DecodeTagCsv(TagComparer.Tag mask)
        {
            var list = DecodeTagFlags(mask);
            return list.Count > 0 ? string.Join(",", list) : "";
        }

        private static bool TryComputeColliderBounds(Collider2D col, out Bounds worldBounds, out List<Vector2> polyWorld)
        {
            worldBounds = new Bounds();
            polyWorld = null;
            if (col == null) return false;
            Transform tr = col.transform;
            var pts = new List<Vector2>(8);

            if (col is BoxCollider2D box)
            {
                Vector2 half = box.size * 0.5f;
                Vector2 c = box.offset;
                pts.Add(tr.TransformPoint(new Vector3(c.x - half.x, c.y - half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x + half.x, c.y - half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x + half.x, c.y + half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x - half.x, c.y + half.y, 0f)));
            }
            else if (col is PolygonCollider2D poly)
            {
                polyWorld = new List<Vector2>();
                int paths = Mathf.Max(1, poly.pathCount);
                for (int p = 0; p < paths; p++)
                {
                    Vector2[] path = poly.GetPath(p);
                    if (path == null) continue;
                    for (int i = 0; i < path.Length; i++)
                    {
                        Vector3 wp = tr.TransformPoint(path[i] + poly.offset);
                        Vector2 w2 = new Vector2(wp.x, wp.y);
                        pts.Add(w2);
                        if (p == 0) polyWorld.Add(w2);
                    }
                }
            }
            else if (col is EdgeCollider2D edge)
            {
                polyWorld = new List<Vector2>();
                Vector2[] ep = edge.points;
                if (ep != null)
                {
                    for (int i = 0; i < ep.Length; i++)
                    {
                        Vector3 wp = tr.TransformPoint(ep[i] + edge.offset);
                        Vector2 w2 = new Vector2(wp.x, wp.y);
                        pts.Add(w2);
                        polyWorld.Add(w2);
                    }
                }
            }
            else if (col is CircleCollider2D circle)
            {
                Vector3 center = tr.TransformPoint(circle.offset);
                Vector3 ls = tr.lossyScale;
                float r = circle.radius * Mathf.Max(Mathf.Abs(ls.x), Mathf.Abs(ls.y));
                if (r < 0.001f) return false;
                worldBounds = new Bounds(new Vector3(center.x, center.y, 0f), new Vector3(r * 2f, r * 2f, 0.1f));
                return true;
            }
            else if (col is CapsuleCollider2D cap)
            {
                Vector2 half = cap.size * 0.5f;
                Vector2 c = cap.offset;
                pts.Add(tr.TransformPoint(new Vector3(c.x - half.x, c.y - half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x + half.x, c.y - half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x + half.x, c.y + half.y, 0f)));
                pts.Add(tr.TransformPoint(new Vector3(c.x - half.x, c.y + half.y, 0f)));
            }
            else
            {
                Bounds b = col.bounds;
                if (b.size.x < 0.001f && b.size.y < 0.001f) return false;
                worldBounds = b;
                return true;
            }

            if (pts.Count == 0) return false;
            float minX = float.PositiveInfinity, minY = float.PositiveInfinity;
            float maxX = float.NegativeInfinity, maxY = float.NegativeInfinity;
            for (int i = 0; i < pts.Count; i++)
            {
                if (float.IsNaN(pts[i].x) || float.IsNaN(pts[i].y)) continue;
                if (pts[i].x < minX) minX = pts[i].x;
                if (pts[i].y < minY) minY = pts[i].y;
                if (pts[i].x > maxX) maxX = pts[i].x;
                if (pts[i].y > maxY) maxY = pts[i].y;
            }
            if (float.IsInfinity(minX)) return false;
            worldBounds = new Bounds(
                new Vector3((minX + maxX) * 0.5f, (minY + maxY) * 0.5f, 0f),
                new Vector3(Mathf.Max(0.01f, maxX - minX), Mathf.Max(0.01f, maxY - minY), 0.1f));
            return true;
        }

        private static bool PointInPoly(Vector2 pt, List<Vector2> poly)
        {
            if (poly == null || poly.Count < 3) return true;
            bool inside = false;
            for (int i = 0, j = poly.Count - 1; i < poly.Count; j = i++)
            {
                Vector2 a = poly[i], b = poly[j];
                if (((a.y > pt.y) != (b.y > pt.y)) &&
                    (pt.x < (b.x - a.x) * (pt.y - a.y) / ((b.y - a.y) + 1e-6f) + a.x))
                    inside = !inside;
            }
            return inside;
        }

        private struct ShapeEntry
        {
            public Bounds bounds;
            public List<Vector2> poly;
        }

        private static float EstimateEmptyInteriorRatio(Bounds occ, List<ShapeEntry> solids)
        {
            if (solids == null || solids.Count == 0) return 0f;
            float w = occ.size.x, h = occ.size.y;
            if (w < 0.25f || h < 0.25f) return 0f;
            const int nx = 16, ny = 16;
            int filled = 0, total = nx * ny;
            for (int ix = 0; ix < nx; ix++)
            {
                float x = occ.min.x + (ix + 0.5f) * (w / nx);
                for (int iy = 0; iy < ny; iy++)
                {
                    float y = occ.min.y + (iy + 0.5f) * (h / ny);
                    Vector2 p = new Vector2(x, y);
                    bool hit = false;
                    for (int s = 0; s < solids.Count; s++)
                    {
                        Bounds b = solids[s].bounds;
                        if (x >= b.min.x && x <= b.max.x && y >= b.min.y && y <= b.max.y)
                        {
                            if (solids[s].poly == null || PointInPoly(p, solids[s].poly))
                            {
                                hit = true;
                                break;
                            }
                        }
                    }
                    if (hit) filled++;
                }
            }
            return Mathf.Clamp01(1f - (filled / (float)total));
        }

        private static bool IsLikelyHazardName(string s)
        {
            if (string.IsNullOrEmpty(s)) return false;
            string low = s.ToLowerInvariant();
            return low.Contains("hazard") || low.Contains("kill") || low.Contains("death")
                || low.Contains("spike") || low.Contains("saw") || low.Contains("blade")
                || low.Contains("fire") || low.Contains("flame") || low.Contains("barb")
                || low.Contains("laser") || low.Contains("bee") || low.Contains("blackhole")
                || low.Contains("axe") || low.Contains("anvil");
        }

        private static bool IsPlacementCollider(Collider2D col, int placementLayer)
        {
            if (col == null) return true;
            if (placementLayer >= 0 && col.gameObject.layer == placementLayer) return true;
            var check = col.GetComponent<CheckColliding>();
            if (check != null && check.PlacementPhase && !check.dontTurnOffOnPlay) return true;
            string n = (col.gameObject.name ?? "").ToLowerInvariant();
            if (n.Contains("placementcollider") || n.Contains("placementcheck") || n.Contains("placecheck")) return true;
            return false;
        }

        private static void AppendBounds(StringBuilder sb, Bounds b)
        {
            sb.Append('[').Append(b.min.x.ToString("F3", Ci)).Append(',')
              .Append(b.min.y.ToString("F3", Ci)).Append(',')
              .Append(b.max.x.ToString("F3", Ci)).Append(',')
              .Append(b.max.y.ToString("F3", Ci)).Append(']');
        }

        private static void AppendStringArray(StringBuilder sb, IList<string> items)
        {
            sb.Append('[');
            for (int i = 0; i < items.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append('"').Append(HudPanel.Escape(items[i])).Append('"');
            }
            sb.Append(']');
        }

        private static string CheckProbeSupport(Placeable root, out bool needsContact)
        {
            needsContact = false;
            if (root == null) return "null_placeable";
            if (root is Bomb) return "";
            foreach (var p in root.GetComponentsInChildren<Placeable>(true))
            {
                if (p.ConstrainX || p.ConstrainY)
                    return "constrain_axis:" + (p.ConstrainX ? "X" : "") + (p.ConstrainY ? "Y" : "");
            }
            foreach (var check in root.GetComponentsInChildren<CheckColliding>(true))
            {
                if (check.PlacementPhase && check.Required && !check.ReverseAttach)
                    needsContact = true;
                var tag = check.GetComponent<CollisionTag>();
                if (tag == null) return "missing_collision_tag:" + check.name;
                if (!check.PlacementPhase) continue;
                foreach (var col in check.GetComponents<Collider2D>())
                {
                    if (!(col is BoxCollider2D) && !(col is CircleCollider2D) && !(col is CapsuleCollider2D) && !(col is PolygonCollider2D))
                        return "unsupported_placement_collider:" + col.GetType().Name;
                    if (col is BoxCollider2D box && box.edgeRadius > 0.001f)
                        return "edge_radius:" + box.edgeRadius.ToString("F3", Ci);
                }
            }
            return "";
        }

        private static void AppendGameplayParameters(StringBuilder sb, Placeable root)
        {
            sb.Append('[');
            bool first = true;
            var seen = new HashSet<string>();
            foreach (var script in root.GetComponentsInChildren<MonoBehaviour>(true))
            {
                if (script == null) continue;
                Type t = script.GetType();
                if (t.Assembly != GameAsm) continue;
                if (t == typeof(Placeable) || t == typeof(CollisionTag) || t == typeof(CheckColliding) ||
                    t == typeof(TagComparer) || t.Name.Contains("Sprite") || t.Name.Contains("Sound") ||
                    t.Name.Contains("Audio") || t.Name.Contains("Particle") || t.Name.Contains("Anim") ||
                    t.Name.Contains("Tint") || t.Name.Contains("Visual") || t.Name.Contains("Art"))
                    continue;
                foreach (var field in t.GetFields(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                {
                    if (field.Name.IndexOf("Sound", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        field.Name.IndexOf("SFX", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        field.Name.IndexOf("Color", StringComparison.OrdinalIgnoreCase) >= 0)
                        continue;
                    object val;
                    try { val = field.GetValue(script); }
                    catch { continue; }
                    string text = null;
                    if (val is float f) { if (!float.IsNaN(f) && !float.IsInfinity(f)) text = f.ToString("G5", Ci); }
                    else if (val is int iv) text = iv.ToString(Ci);
                    else if (val is bool bv) text = bv ? "true" : "false";
                    else if (val is Vector2 v2) text = v2.x.ToString("G4", Ci) + "," + v2.y.ToString("G4", Ci);
                    else if (val is string sv && sv.Length > 0 && sv.Length <= 48) text = sv;
                    if (text == null) continue;
                    string key = t.Name + "." + field.Name;
                    if (!seen.Add(key)) continue;
                    if (!first) sb.Append(',');
                    first = false;
                    sb.Append("{\"component\":\"").Append(HudPanel.Escape(t.Name))
                      .Append("\",\"field\":\"").Append(HudPanel.Escape(field.Name))
                      .Append("\",\"value\":\"").Append(HudPanel.Escape(text)).Append("\"}");
                }
            }
            sb.Append(']');
        }

        public static string AuditAllPieces()
        {
            var meta = PlaceableMetadataList.Instance;
            if (meta == null || meta.allBlockPrefabs == null)
                return GameApi.Error("PlaceableMetadataList not initialized");

            var prefabs = new List<GameObject>();
            var seenPrefabs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            void AddList(GameObject[] arr)
            {
                if (arr == null) return;
                for (int i = 0; i < arr.Length; i++)
                {
                    if (arr[i] == null) continue;
                    if (arr[i].GetComponent<Placeable>() == null) continue;
                    if (seenPrefabs.Add(arr[i].name)) prefabs.Add(arr[i]);
                }
            }
            AddList(meta.allBlockPrefabs);
            AddList(meta.extraBlocks);

            int placementLayer = LayerMask.NameToLayer("Placement");
            int allCountBefore = Placeable.AllPlaceables.Count;
            object idBefore = IdCounterField?.GetValue(null);

            var holder = new GameObject("AI_全道具真相审计容器");
            holder.hideFlags = HideFlags.HideAndDontSave;
            holder.SetActive(false);

            var sb = new StringBuilder(65536);
            sb.Append("{\"ok\":true,\"count\":").Append(prefabs.Count).Append(",\"pieces\":[");
            bool firstPiece = true;
            try
            {
                foreach (var prefab in prefabs)
                {
                    GameObject copy = null;
                    try
                    {
                        copy = UnityEngine.Object.Instantiate(prefab, holder.transform, false);
                        Placeable root = copy.GetComponent<Placeable>();
                        if (root == null) continue;

                        if (!firstPiece) sb.Append(',');
                        firstPiece = false;

                        string probeErr = CheckProbeSupport(root, out bool needsContact);
                        bool isBomb = root is Bomb;
                        bool isSpray = root is Spraypaint;
                        bool isMulti = root is MultipieceBlock;
                        int partCount = (root is MultipieceBlock mb && mb.Parts != null) ? mb.Parts.Length : 0;

                        sb.Append("{\"name\":\"").Append(HudPanel.Escape(root.Name ?? ""))
                          .Append("\",\"usefulName\":\"").Append(HudPanel.Escape(root.UsefulName ?? ""))
                          .Append("\",\"display\":\"").Append(HudPanel.Escape(GameApi.Label(root)))
                          .Append("\",\"prefab\":\"").Append(HudPanel.Escape(prefab.name))
                          .Append("\",\"category\":\"").Append(root.Category)
                          .Append("\",\"killType\":\"").Append(HudPanel.Escape(root.KillType ?? ""))
                          .Append("\",\"orientation\":\"").Append(root.Orientation)
                          .Append("\",\"orientationAlt\":\"").Append(root.OrientationAlt)
                          .Append("\",\"ignoresBounds\":").Append(root.IgnoreBounds ? "true" : "false")
                          .Append(",\"ignoresRules\":").Append(root.IgnorePlacementRules ? "true" : "false")
                          .Append(",\"constrainX\":").Append(root.ConstrainX ? "true" : "false")
                          .Append(",\"constrainY\":").Append(root.ConstrainY ? "true" : "false")
                          .Append(",\"needsContact\":").Append(needsContact ? "true" : "false")
                          .Append(",\"isSetPiece\":").Append(root.isSetPiece ? "true" : "false")
                          .Append(",\"isBomb\":").Append(isBomb ? "true" : "false")
                          .Append(",\"isSpraypaint\":").Append(isSpray ? "true" : "false")
                          .Append(",\"isMultipiece\":").Append(isMulti ? "true" : "false")
                          .Append(",\"multipieceParts\":").Append(partCount)
                          .Append(",\"probeSupported\":").Append(string.IsNullOrEmpty(probeErr) ? "true" : "false")
                          .Append(",\"probeUnsupportedReason\":\"").Append(HudPanel.Escape(probeErr)).Append('"');

                        if (root is Bomb bomb && bomb.Killzone != null)
                        {
                            var kz = bomb.Killzone.GetComponent<BoxCollider2D>();
                            if (kz != null)
                            {
                                sb.Append(",\"bombKillzone\":{\"size\":[")
                                  .Append(kz.size.x.ToString("F3", Ci)).Append(',').Append(kz.size.y.ToString("F3", Ci))
                                  .Append("],\"offset\":[").Append(kz.offset.x.ToString("F3", Ci)).Append(',').Append(kz.offset.y.ToString("F3", Ci))
                                  .Append("],\"detectAttachments\":").Append(bomb.Killzone.DetectAttachments ? "true" : "false").Append('}');
                            }
                        }

                        // Components
                        var compNames = new List<string>();
                        var compSet = new HashSet<string>();
                        foreach (var m in root.GetComponentsInChildren<MonoBehaviour>(true))
                        {
                            if (m != null && compSet.Add(m.GetType().Name)) compNames.Add(m.GetType().Name);
                        }
                        compNames.Sort(StringComparer.Ordinal);
                        sb.Append(",\"components\":");
                        AppendStringArray(sb, compNames);

                        sb.Append(",\"parameters\":");
                        AppendGameplayParameters(sb, root);

                        // Orientations 0/90/180/270
                        int[] legalRots = PieceDirections.LegalRots(root);
                        sb.Append(",\"orientations\":[");
                        for (int ri = 0; ri < legalRots.Length; ri++)
                        {
                            int rot = legalRots[ri];
                            if (ri > 0) sb.Append(',');
                            root.transform.position = Vector3.zero;
                            PieceDirections.ApplyOrientation(root, rot, callFlip: false);
                            Vector3 pOff = root.GetTransformedPlacementOffset();

                            var solidShapes = new List<ShapeEntry>();
                            var solidJson = new StringBuilder();
                            var hazardJson = new StringBuilder();
                            var triggerJson = new StringBuilder();
                            var allColsJson = new StringBuilder();
                            Bounds occSolid = new Bounds();
                            Bounds occAny = new Bounds();
                            bool hasSolid = false, hasAny = false;
                            bool firstSolid = true, firstHaz = true, firstTrig = true, firstCol = true;
                            bool hasOneWay = false, hasPlatformEffector = false;

                            var allCols = new List<Collider2D>();
                            var seenCols = new HashSet<Collider2D>();
                            foreach (var c in root.GetComponentsInChildren<Collider2D>(true))
                                if (c != null && seenCols.Add(c)) allCols.Add(c);
                            if (root is MultipieceBlock mb2 && mb2.Parts != null)
                            {
                                foreach (var part in mb2.Parts)
                                    if (part != null)
                                        foreach (var c in part.GetComponentsInChildren<Collider2D>(true))
                                            if (c != null && seenCols.Add(c)) allCols.Add(c);
                            }

                            foreach (var col in allCols)
                            {
                                if (col.GetComponent<BombKillzone>() != null) continue;
                                if (!TryComputeColliderBounds(col, out Bounds cb, out List<Vector2> poly)) continue;
                                bool isPlaceOnly = IsPlacementCollider(col, placementLayer);
                                var tagComp = col.GetComponent<CollisionTag>() ?? col.GetComponentInParent<CollisionTag>();
                                TagComparer.Tag tmask = tagComp != null ? tagComp.bitMask : TagComparer.Tag.None;
                                var tagList = DecodeTagFlags(tmask);
                                bool colHazard = ((tmask & (TagComparer.Tag.Hazard | TagComparer.Tag.Deathpit)) != 0)
                                    || IsLikelyHazardName(col.gameObject.name);
                                var pe = col.GetComponent<PlatformEffector2D>();
                                bool colOneWay = ((tmask & TagComparer.Tag.OneWay) != 0) || pe != null;
                                if (!isPlaceOnly && colOneWay) hasOneWay = true;
                                if (!isPlaceOnly && pe != null) hasPlatformEffector = true;
                                bool colSolid = !isPlaceOnly && !col.isTrigger && (
                                    ((tmask & (TagComparer.Tag.Solid | TagComparer.Tag.SolidNotWall | TagComparer.Tag.OneWay | TagComparer.Tag.Attachable)) != 0)
                                    || (!colHazard && col.enabled && col.gameObject.activeSelf));
                                bool colTrig = !isPlaceOnly && col.isTrigger;

                                string layerName = LayerMask.LayerToName(col.gameObject.layer) ?? col.gameObject.layer.ToString(Ci);

                                var entrySb = new StringBuilder(160);
                                entrySb.Append("{\"obj\":\"").Append(HudPanel.Escape(col.gameObject.name))
                                    .Append("\",\"shape\":\"").Append(col.GetType().Name)
                                    .Append("\",\"layer\":\"").Append(HudPanel.Escape(layerName))
                                    .Append("\",\"trigger\":").Append(col.isTrigger ? "true" : "false")
                                    .Append(",\"enabled\":").Append(col.enabled ? "true" : "false")
                                    .Append(",\"activeSelf\":").Append(col.gameObject.activeSelf ? "true" : "false")
                                    .Append(",\"placementOnly\":").Append(isPlaceOnly ? "true" : "false")
                                    .Append(",\"oneWay\":").Append(colOneWay ? "true" : "false")
                                    .Append(",\"hazard\":").Append(colHazard ? "true" : "false")
                                    .Append(",\"angle\":").Append(col.transform.eulerAngles.z.ToString("F1", Ci))
                                    .Append(",\"tagMask\":").Append((int)tmask)
                                    .Append(",\"tags\":");
                                AppendStringArray(entrySb, tagList);
                                entrySb.Append(",\"bounds\":");
                                AppendBounds(entrySb, cb);
                                if (pe != null)
                                {
                                    entrySb.Append(",\"effectorRotOffset\":").Append(pe.rotationalOffset.ToString("F1", Ci))
                                           .Append(",\"effectorArc\":").Append(pe.surfaceArc.ToString("F1", Ci));
                                }
                                if (poly != null && poly.Count > 0 && poly.Count <= 24)
                                {
                                    entrySb.Append(",\"polygon\":[");
                                    for (int pi = 0; pi < poly.Count; pi++)
                                    {
                                        if (pi > 0) entrySb.Append(',');
                                        entrySb.Append('[').Append(poly[pi].x.ToString("F3", Ci)).Append(',').Append(poly[pi].y.ToString("F3", Ci)).Append(']');
                                    }
                                    entrySb.Append(']');
                                }
                                entrySb.Append('}');
                                string entryStr = entrySb.ToString();

                                if (!firstCol) allColsJson.Append(',');
                                firstCol = false;
                                allColsJson.Append(entryStr);

                                if (!isPlaceOnly)
                                {
                                    if (colSolid)
                                    {
                                        if (!firstSolid) solidJson.Append(',');
                                        firstSolid = false;
                                        solidJson.Append(entryStr);
                                        solidShapes.Add(new ShapeEntry { bounds = cb, poly = poly });
                                        if (hasSolid) occSolid.Encapsulate(cb);
                                        else { occSolid = cb; hasSolid = true; }
                                    }
                                    if (colHazard)
                                    {
                                        if (!firstHaz) hazardJson.Append(',');
                                        firstHaz = false;
                                        hazardJson.Append(entryStr);
                                    }
                                    if (colTrig)
                                    {
                                        if (!firstTrig) triggerJson.Append(',');
                                        firstTrig = false;
                                        triggerJson.Append(entryStr);
                                    }
                                    if (cb.size.x <= 16f && cb.size.y <= 16f)
                                    {
                                        if (hasAny) occAny.Encapsulate(cb);
                                        else { occAny = cb; hasAny = true; }
                                    }
                                }
                            }

                            Bounds finalOcc = hasSolid ? occSolid : occAny;
                            bool hasOcc = hasSolid || hasAny;
                            float emptyRatio = hasSolid ? EstimateEmptyInteriorRatio(occSolid, solidShapes) : 0f;

                            sb.Append("{\"rot\":").Append(rot)
                              .Append(",\"qeHint\":\"").Append(HudPanel.Escape(PieceDirections.QeHint(root, rot)))
                              .Append("\",\"placementOffset\":[").Append(pOff.x.ToString("F2", Ci)).Append(',').Append(pOff.y.ToString("F2", Ci)).Append(']')
                              .Append(",\"hasOneWay\":").Append(hasOneWay ? "true" : "false")
                              .Append(",\"hasPlatformEffector\":").Append(hasPlatformEffector ? "true" : "false")
                              .Append(",\"emptyInteriorRatio\":").Append(emptyRatio.ToString("F3", Ci))
                              .Append(",\"occupiedBounds\":");
                            if (hasOcc) AppendBounds(sb, finalOcc);
                            else sb.Append("null");
                            sb.Append(",\"effects\":").Append(PieceDirections.At(root, rot))
                              .Append(",\"solidSubBoxes\":[").Append(solidJson).Append(']')
                              .Append(",\"hazardSubBoxes\":[").Append(hazardJson).Append(']')
                              .Append(",\"triggerSubBoxes\":[").Append(triggerJson).Append(']')
                              .Append(",\"allColliders\":[").Append(allColsJson).Append("]}");
                        }
                        sb.Append("]}");
                    }
                    finally
                    {
                        if (copy != null) UnityEngine.Object.DestroyImmediate(copy);
                    }
                }
            }
            finally
            {
                UnityEngine.Object.DestroyImmediate(holder);
                if (IdCounterField != null && idBefore != null)
                {
                    try { IdCounterField.SetValue(null, idBefore); } catch { }
                }
            }

            sb.Append("],\"allPlaceablesBefore\":").Append(allCountBefore)
              .Append(",\"allPlaceablesAfter\":").Append(Placeable.AllPlaceables.Count).Append('}');
            return sb.ToString();
        }

        private static GameObject FindPrefabByName(string name)
        {
            if (string.IsNullOrWhiteSpace(name) || PlaceableMetadataList.Instance == null) return null;
            string wanted = name.Trim().ToLowerInvariant();
            GameObject best = null;
            foreach (GameObject go in PlaceableMetadataList.Instance.allBlockPrefabs)
            {
                if (go == null) continue;
                Placeable p = go.GetComponent<Placeable>();
                if (p == null) continue;
                if (string.Equals(p.Name, name, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(p.UsefulName, name, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(go.name, name, StringComparison.OrdinalIgnoreCase))
                    return go;
                if (best == null && ((p.Name ?? "").ToLowerInvariant().Contains(wanted) ||
                    (p.UsefulName ?? "").ToLowerInvariant().Contains(wanted) ||
                    go.name.ToLowerInvariant().Contains(wanted)))
                    best = go;
            }
            return best;
        }

        /// <summary>
        /// Deterministically spawn & place any prefab onto the live level for Stage 2 physics self-testing.
        /// </summary>
        public static IEnumerator LabPlacePiece(string json, Action<string> onDone)
        {
            string pieceName = UiJson.Pick(json, "piece");
            float x = 0f, y = 0f, rot = 0f;
            float.TryParse(UiJson.Pick(json, "x"), NumberStyles.Float, Ci, out x);
            float.TryParse(UiJson.Pick(json, "y"), NumberStyles.Float, Ci, out y);
            float.TryParse(UiJson.Pick(json, "rot"), NumberStyles.Float, Ci, out rot);
            int player = 1;
            int.TryParse(UiJson.Pick(json, "player"), out player);
            if (player < 1) player = 1;
            bool snap = UiJson.Pick(json, "snap") != "false";

            GameObject prefab = FindPrefabByName(pieceName);
            if (prefab == null) { onDone(GameApi.Error("unknown piece: " + pieceName)); yield break; }

            GameObject obj = UnityEngine.Object.Instantiate(prefab, new Vector3(x, y, 0f), Quaternion.identity);
            Placeable piece = obj.GetComponent<Placeable>();
            if (piece == null) { UnityEngine.Object.Destroy(obj); onDone(GameApi.Error("prefab has no Placeable")); yield break; }

            int canonRot = PieceDirections.ApplyOrientation(piece, rot, callFlip: true);
            Vector3 off = piece.GetTransformedPlacementOffset();
            Vector3 targetPos = snap
                ? new Vector3(Mathf.Round(x - off.x) + off.x, Mathf.Round(y - off.y) + off.y, 0f)
                : new Vector3(x, y, 0f);
            obj.transform.position = targetPos;
            yield return new WaitForFixedUpdate();

            Bomb bomb = piece as Bomb;
            int blastCount = 0;
            if (bomb != null)
            {
                bomb.EnablePlacement(true);
                yield return new WaitForFixedUpdate();
                if (bomb.Killzone != null)
                {
                    bool prevHit = Physics2D.queriesHitTriggers, prevStart = Physics2D.queriesStartInColliders;
                    try
                    {
                        Physics2D.queriesHitTriggers = true;
                        Physics2D.queriesStartInColliders = true;
                        bomb.Killzone.RecalculateBlocks();
                    }
                    finally
                    {
                        Physics2D.queriesHitTriggers = prevHit;
                        Physics2D.queriesStartInColliders = prevStart;
                    }
                    blastCount = bomb.Killzone.InBlastZone != null ? bomb.Killzone.InBlastZone.Count : 0;
                }
            }

            piece.Place(player, sendEvent: false, force: true);
            LabSpawned.Add(obj);
            yield return new WaitForFixedUpdate();
            yield return new WaitForFixedUpdate();
            if (bomb != null && blastCount > 0)
            {
                float settle = 0f;
                while (settle < 0.75f) { settle += Time.unscaledDeltaTime; yield return null; }
            }

            string geom = piece != null ? PieceGeometry.Json(piece) : "null";
            string fx = piece != null ? PieceDirections.Current(piece) : "[]";
            Vector3 finalPos = piece != null ? piece.transform.position : targetPos;
            onDone("{\"ok\":true,\"piece\":\"" + HudPanel.Escape(piece != null ? piece.Name : pieceName)
                + "\",\"id\":" + (piece != null ? piece.ID : 0)
                + ",\"pos\":[" + finalPos.x.ToString("F2", Ci) + "," + finalPos.y.ToString("F2", Ci) + "]"
                + ",\"rot\":" + canonRot
                + (bomb != null ? (",\"detonated\":true,\"blastTargets\":" + blastCount) : "")
                + ",\"effects\":" + fx
                + ",\"geometry\":" + geom + "}");
        }

        /// <summary>
        /// Cleanly remove all non-setPiece placed pieces on the live map for deterministic back-to-back lab scenarios.
        /// </summary>
        public static string LabClearPieces()
        {
            int removed = 0;
            var snapshot = new List<Placeable>(Placeable.AllPlaceables);
            foreach (var p in snapshot)
            {
                if (p == null || p.isSetPiece) continue;
                if (!p.Placed && !LabSpawned.Contains(p.gameObject)) continue;
                try
                {
                    if (p is MultipieceBlock mb && mb.Parts != null)
                    {
                        foreach (var part in mb.Parts)
                            if (part != null && part.gameObject != null) UnityEngine.Object.Destroy(part.gameObject);
                    }
                    p.DestroySelf(destroyChildren: true, useSmoke: false, sendNetworkSignal: false);
                    if (p != null && p.gameObject != null) UnityEngine.Object.Destroy(p.gameObject);
                    removed++;
                }
                catch
                {
                    if (p != null && p.gameObject != null) UnityEngine.Object.Destroy(p.gameObject);
                    removed++;
                }
            }
            for (int i = 0; i < LabSpawned.Count; i++)
            {
                if (LabSpawned[i] != null) UnityEngine.Object.Destroy(LabSpawned[i]);
            }
            LabSpawned.Clear();
            return "{\"ok\":true,\"removed\":" + removed + "}";
        }
    }
}
