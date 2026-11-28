using System.Collections.Generic;
using System.Globalization;
using System.Text;
using UnityEngine;

namespace AIArena
{
    internal static class PieceGeometry
    {
        internal static List<Collider2D> CollectColliders(Placeable piece, bool includeInactive = false)
        {
            var list = new List<Collider2D>();
            if (piece == null) return list;
            var seen = new HashSet<Collider2D>();
            void AddFrom(Component comp)
            {
                if (comp == null) return;
                foreach (Collider2D col in comp.GetComponentsInChildren<Collider2D>(includeInactive))
                {
                    if (col != null && seen.Add(col)) list.Add(col);
                }
            }
            AddFrom(piece);
            // MultipieceBlock (Barbed Wire x1/x2/x3, Double Ice, Honey, Treadmill) reparents its Parts[] onto host blocks on Place().
            if (piece is MultipieceBlock mb && mb.Parts != null)
            {
                foreach (MultipiecePart part in mb.Parts)
                {
                    if (part == null || part.MarkedForDestruction) continue;
                    Vector3 pp = part.transform.position;
                    if (float.IsNaN(pp.x) || float.IsNaN(pp.y) || pp.y < -40f) continue;
                    AddFrom(part);
                }
            }
            return list;
        }

        internal static bool TryWorldBounds(Collider2D col, out Bounds b)
        {
            b = new Bounds();
            if (col == null) return false;
            if (col.enabled && col.gameObject.activeInHierarchy)
            {
                Bounds live = col.bounds;
                if (!float.IsNaN(live.min.x) && !float.IsNaN(live.min.y) && live.size.x >= 0.001f && live.size.y >= 0.001f)
                {
                    b = live;
                    return true;
                }
            }
            Transform tr = col.transform;
            if (tr == null) return false;
            if (col is BoxCollider2D box)
            {
                Vector2 half = box.size * 0.5f;
                if (half.x < 0.0005f || half.y < 0.0005f) return false;
                Vector2 off = box.offset;
                Vector3 p0 = tr.TransformPoint(new Vector3(off.x - half.x, off.y - half.y, 0f));
                Vector3 p1 = tr.TransformPoint(new Vector3(off.x + half.x, off.y - half.y, 0f));
                Vector3 p2 = tr.TransformPoint(new Vector3(off.x + half.x, off.y + half.y, 0f));
                Vector3 p3 = tr.TransformPoint(new Vector3(off.x - half.x, off.y + half.y, 0f));
                b = new Bounds(p0, Vector3.zero);
                b.Encapsulate(p1); b.Encapsulate(p2); b.Encapsulate(p3);
                return !float.IsNaN(b.min.x) && !float.IsNaN(b.min.y) && b.size.x >= 0.001f && b.size.y >= 0.001f;
            }
            if (col is CircleCollider2D circ)
            {
                Vector3 ls = tr.lossyScale;
                float r = circ.radius * Mathf.Max(Mathf.Abs(ls.x), Mathf.Abs(ls.y));
                if (r < 0.0005f) return false;
                Vector3 c = tr.TransformPoint(new Vector3(circ.offset.x, circ.offset.y, 0f));
                b = new Bounds(c, new Vector3(r * 2f, r * 2f, 0f));
                return !float.IsNaN(b.min.x) && !float.IsNaN(b.min.y);
            }
            if (col is CapsuleCollider2D cap)
            {
                Vector2 half = cap.size * 0.5f;
                if (half.x < 0.0005f || half.y < 0.0005f) return false;
                Vector2 off = cap.offset;
                Vector3 p0 = tr.TransformPoint(new Vector3(off.x - half.x, off.y - half.y, 0f));
                Vector3 p1 = tr.TransformPoint(new Vector3(off.x + half.x, off.y - half.y, 0f));
                Vector3 p2 = tr.TransformPoint(new Vector3(off.x + half.x, off.y + half.y, 0f));
                Vector3 p3 = tr.TransformPoint(new Vector3(off.x - half.x, off.y + half.y, 0f));
                b = new Bounds(p0, Vector3.zero);
                b.Encapsulate(p1); b.Encapsulate(p2); b.Encapsulate(p3);
                return !float.IsNaN(b.min.x) && !float.IsNaN(b.min.y) && b.size.x >= 0.001f && b.size.y >= 0.001f;
            }
            if (col is PolygonCollider2D poly)
            {
                Vector2[] pts = poly.points;
                if (pts == null || pts.Length == 0) return false;
                Vector2 off = poly.offset;
                Vector3 p0 = tr.TransformPoint(new Vector3(pts[0].x + off.x, pts[0].y + off.y, 0f));
                b = new Bounds(p0, Vector3.zero);
                for (int i = 1; i < pts.Length; i++)
                    b.Encapsulate(tr.TransformPoint(new Vector3(pts[i].x + off.x, pts[i].y + off.y, 0f)));
                return !float.IsNaN(b.min.x) && !float.IsNaN(b.min.y) && b.size.x >= 0.001f && b.size.y >= 0.001f;
            }
            if (col is EdgeCollider2D edge)
            {
                Vector2[] pts = edge.points;
                if (pts == null || pts.Length == 0) return false;
                Vector2 off = edge.offset;
                Vector3 p0 = tr.TransformPoint(new Vector3(pts[0].x + off.x, pts[0].y + off.y, 0f));
                b = new Bounds(p0, Vector3.zero);
                for (int i = 1; i < pts.Length; i++)
                    b.Encapsulate(tr.TransformPoint(new Vector3(pts[i].x + off.x, pts[i].y + off.y, 0f)));
                return !float.IsNaN(b.min.x) && !float.IsNaN(b.min.y) && (b.size.x >= 0.001f || b.size.y >= 0.001f);
            }
            return false;
        }

        /// <summary>
        /// Full world-space danger envelope for a Lighter (Flamethrower) regardless of whether fireHazard is currently
        /// active or scaled down to its off-cycle nozzle size. Unions the collider bounds with the directional 4.5u
        /// 45-degree flame cone along local (-0.7071, +0.7071) so both /map and LiveBotPilot wait_safe see the true jet.
        /// </summary>
        internal static bool TryLighterFlameBounds(Lighter lt, out Bounds env)
        {
            env = new Bounds();
            if (lt == null) return false;
            Vector3 fdir = lt.transform.TransformVector(new Vector3(-0.7071f, 0.7071f, 0f));
            if (fdir.sqrMagnitude < 0.0001f) fdir = new Vector3(-0.7071f, 0.7071f, 0f);
            else fdir.Normalize();
            Vector3 p0 = lt.transform.position;
            Vector3 p1 = p0 + fdir * 4.5f;
            Vector3 min = new Vector3(Mathf.Min(p0.x, p1.x) - 0.6f, Mathf.Min(p0.y, p1.y) - 0.6f, -0.5f);
            Vector3 max = new Vector3(Mathf.Max(p0.x, p1.x) + 0.6f, Mathf.Max(p0.y, p1.y) + 0.6f, 0.5f);
            env.SetMinMax(min, max);
            if (lt.fireHazard != null && TryWorldBounds(lt.fireHazard, out Bounds flb))
            {
                env.Encapsulate(flb);
            }
            return true;
        }

        internal static bool IsPlayPhaseCollider(Collider2D collider, int placementLayer)
        {
            if (collider == null) return false;
            if (placementLayer >= 0 && collider.gameObject.layer == placementLayer) return false;
            if (collider.GetComponent<BombKillzone>() != null) return false;
            if (IsInternalCrushCollider(collider)) return false;
            var check = collider.GetComponent<CheckColliding>();
            if (check != null && check.PlacementPhase) return false;

            var cmc = collider.GetComponent<ColliderModeControl>() ?? collider.GetComponentInParent<ColliderModeControl>();
            if (cmc != null)
            {
                // During PLACE phase, UCH switches RunPhase-only hazard colliders (Barbed Wire, LinearSaw blade, Spikes)
                // to PlacedPhase (enabled=false). Include RunPhase colliders so /map always exports accurate hazard geometry!
                return cmc.RunPhase;
            }
            if (collider.enabled && collider.gameObject.activeInHierarchy) return true;
            var lt = collider.GetComponentInParent<Lighter>();
            if (lt != null && lt.fireHazard == collider) return true;
            var ls = collider.GetComponentInParent<LinearSaw>();
            if (ls != null && ls.sawBlade == collider) return true;
            return false;
        }

        internal static bool TryOccupiedBounds(Placeable piece, out Bounds occupied)
        {
            occupied = new Bounds();
            if (piece == null) return false;
            Bounds solid = new Bounds();
            Bounds triggerBounds = new Bounds();
            bool hasSolid = false, hasTrigger = false;
            int placementLayer = LayerMask.NameToLayer("Placement");
            foreach (Collider2D collider in CollectColliders(piece, includeInactive: true))
            {
                if (!IsPlayPhaseCollider(collider, placementLayer)) continue;
                if (!TryWorldBounds(collider, out Bounds b)) continue;
                if (b.max.y < -40f) continue;
                if (!collider.isTrigger)
                {
                    if (hasSolid) solid.Encapsulate(b);
                    else { solid = b; hasSolid = true; }
                }
                else if (b.size.x <= 8f && b.size.y <= 8f)
                {
                    if (hasTrigger) triggerBounds.Encapsulate(b);
                    else { triggerBounds = b; hasTrigger = true; }
                }
            }
            if (hasSolid) { occupied = solid; return true; }
            if (hasTrigger) { occupied = triggerBounds; return true; }
            return false;
        }

        internal static bool HasOnlyFallenBounds(Placeable piece)
        {
            if (piece == null) return false;
            int placementLayer = LayerMask.NameToLayer("Placement");
            bool sawFallen = false;
            bool sawValid = false;
            void Scan(Component comp)
            {
                if (comp == null) return;
                foreach (Collider2D collider in comp.GetComponentsInChildren<Collider2D>(false))
                {
                    if (collider == null || !collider.enabled || !collider.gameObject.activeInHierarchy) continue;
                    if (placementLayer >= 0 && collider.gameObject.layer == placementLayer) continue;
                    var check = collider.GetComponent<CheckColliding>();
                    if (check != null && check.PlacementPhase) continue;
                    Bounds b = collider.bounds;
                    if (b.size.x < .001f || b.size.y < .001f) continue;
                    if (float.IsNaN(b.min.y) || float.IsNaN(b.max.y) || b.max.y < -40f) sawFallen = true;
                    else sawValid = true;
                }
            }
            Scan(piece);
            if (piece is MultipieceBlock mb && mb.Parts != null)
            {
                foreach (MultipiecePart part in mb.Parts)
                {
                    if (part == null || part.MarkedForDestruction) continue;
                    if (float.IsNaN(part.transform.position.y) || part.transform.position.y < -40f) sawFallen = true;
                    else Scan(part);
                }
            }
            return sawFallen && !sawValid;
        }

        internal static bool IsInternalCrushCollider(Collider2D collider)
        {
            if (collider == null) return false;
            string n = (collider.gameObject.name ?? "").ToLowerInvariant();
            return n == "innerhazard" || n == "innerharzard" || n.Contains("innerhazard") || n.Contains("innerharzard");
        }

        // Read-only world-space geometry. Legacy w/h describes the largest
        // individual collider and is retained for older clients.
        internal static string Json(Placeable piece)
        {
            var ci = CultureInfo.InvariantCulture;
            var parts = new StringBuilder();
            var solidBoxes = new StringBuilder();
            var hazardBoxes = new StringBuilder();
            var solidList = new List<Bounds>();
            Bounds occupied = new Bounds();
            Bounds triggerBounds = new Bounds();
            bool hasOccupied = false, hasTrigger = false, first = true, firstSolid = true, firstHazard = true;
            int placementLayer = LayerMask.NameToLayer("Placement");
            int hazardLayer = LayerMask.NameToLayer("Hazard");
            string pieceLower = ((piece.Name ?? "") + " " + (piece.UsefulName ?? "")).ToLowerInvariant();
            bool isHazardOnlyPiece = pieceLower.Contains("barbed") || pieceLower.Contains("spike");
            foreach (Collider2D collider in CollectColliders(piece, includeInactive: true))
            {
                if (!IsPlayPhaseCollider(collider, placementLayer)) continue;
                if (!TryWorldBounds(collider, out Bounds b)) continue;
                if (b.max.y < -40f) continue;
                if (!first) parts.Append(','); first = false;
                var tag = collider.GetComponent<CollisionTag>() ?? collider.GetComponentInParent<CollisionTag>();
                TagComparer.Tag tmask = tag != null ? tag.bitMask : TagComparer.Tag.None;
                string tagCsv = PieceAuditLab.DecodeTagCsv(tmask);
                bool isHaz = ((tmask & (TagComparer.Tag.Hazard | TagComparer.Tag.Deathpit)) != 0)
                    || (hazardLayer >= 0 && collider.gameObject.layer == hazardLayer)
                    || (isHazardOnlyPiece && (collider.isTrigger || (tmask & TagComparer.Tag.Solid) == 0));
                parts.Append("{\"shape\":\"").Append(collider.GetType().Name)
                    .Append("\",\"angle\":").Append(collider.transform.eulerAngles.z.ToString("F2", ci))
                    .Append(",\"trigger\":").Append(collider.isTrigger ? "true" : "false")
                    .Append(",\"collisionTags\":\"").Append(HudPanel.Escape(tagCsv))
                    .Append("\",\"bounds\":").Append(Rect(b, ci)).Append('}');
                if (!collider.isTrigger)
                {
                    if (hasOccupied) occupied.Encapsulate(b);
                    else { occupied = b; hasOccupied = true; }
                    if (!firstSolid) solidBoxes.Append(','); firstSolid = false;
                    solidBoxes.Append(Rect(b, ci));
                    solidList.Add(b);
                }
                else if (b.size.x <= 8f && b.size.y <= 8f)
                {
                    if (hasTrigger) triggerBounds.Encapsulate(b);
                    else { triggerBounds = b; hasTrigger = true; }
                }
                if (isHaz && b.size.x <= 12f && b.size.y <= 12f)
                {
                    if (!firstHazard) hazardBoxes.Append(','); firstHazard = false;
                    hazardBoxes.Append(Rect(b, ci));
                }
            }
            float emptyRatio = 0f;
            if (hasOccupied && solidList.Count > 1 && occupied.size.x > 0.25f && occupied.size.y > 0.25f)
            {
                const int nGrid = 12;
                int filled = 0;
                for (int ix = 0; ix < nGrid; ix++)
                {
                    float gx = occupied.min.x + (ix + 0.5f) * (occupied.size.x / nGrid);
                    for (int iy = 0; iy < nGrid; iy++)
                    {
                        float gy = occupied.min.y + (iy + 0.5f) * (occupied.size.y / nGrid);
                        for (int s = 0; s < solidList.Count; s++)
                        {
                            Bounds sb = solidList[s];
                            if (gx >= sb.min.x && gx <= sb.max.x && gy >= sb.min.y && gy <= sb.max.y)
                            {
                                filled++;
                                break;
                            }
                        }
                    }
                }
                emptyRatio = Mathf.Clamp01(1f - filled / (float)(nGrid * nGrid));
            }
            // Trigger-only interactive pieces (e.g. AnimalCannon mouth) fall back to their compact trigger bounds so occupiedBounds is never null.
            string occJson = hasOccupied ? Rect(occupied, ci) : (hasTrigger ? Rect(triggerBounds, ci) : "null");
            return "{\"boundsOrder\":\"left,bottom,right,top\",\"approximation\":\"world_axis_aligned_boxes\",\"occupiedBounds\":"
                + occJson + ",\"emptyInteriorRatio\":" + emptyRatio.ToString("F3", ci)
                + ",\"solidSubBoxes\":[" + solidBoxes + "],\"hazardSubBoxes\":[" + hazardBoxes
                + "],\"colliders\":[" + parts + "]}";
        }

        static string Rect(Bounds b, CultureInfo ci) => "[" + b.min.x.ToString("F3", ci) + "," + b.min.y.ToString("F3", ci)
            + "," + b.max.x.ToString("F3", ci) + "," + b.max.y.ToString("F3", ci) + "]";
    }
}
