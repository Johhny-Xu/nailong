using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text;
using UnityEngine;

namespace AIArena
{
    /// <summary>Read-only placement probes. Inactive copies never join physics, networking or the event bus.</summary>
    internal static class PlacementHints
    {
        const BindingFlags Fields = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
        static readonly FieldInfo Checks = typeof(Placeable).GetField("PlacementCollidersNew", Fields);
        static readonly FieldInfo Cached = typeof(Placeable).GetField("CanPlaceCheckThisFixedUpdate", Fields);
        static readonly FieldInfo BoundsField = typeof(Cursor).GetField("boundingCollider", Fields);
        static readonly MethodInfo Collision = typeof(CheckColliding).GetMethod("handleCollision", Fields);
        static readonly FieldInfo IdCounter = typeof(Placeable).GetField("idCount", BindingFlags.Static | BindingFlags.NonPublic);
        static readonly CultureInfo Ci = CultureInfo.InvariantCulture;

        sealed class Source { internal Placeable piece; internal uint netId; internal int slot; }
        sealed class Probe : IDisposable
        {
            readonly GameObject holder;
            internal readonly Placeable root;
            readonly Placeable[] pieces;
            readonly CheckColliding[] checks;
            readonly Collider2D boundary;
            readonly Collider2D[] hits = new Collider2D[256];
            readonly RaycastHit2D[] blastHits = new RaycastHit2D[256];
            internal string unsupported;
            internal string diagnostics;
            internal string uncertainty;
            internal bool isBomb;
            internal bool isDestructiveBomb;

            internal Probe(Placeable source, Collider2D bounds)
            {
                holder = new GameObject("AI_只读落点预检");
                holder.hideFlags = HideFlags.HideAndDontSave;
                holder.SetActive(false);
                int registered = Placeable.AllPlaceables.Count;
                object id = IdCounter?.GetValue(null);
                try
                {
                // Passing the inactive parent to Instantiate prevents Awake/OnEnable,
                // including Placeable's ID allocation and event registrations.
                var copy = UnityEngine.Object.Instantiate(source.gameObject, holder.transform, false);
                root = copy.GetComponent<Placeable>();
                isBomb = root is Bomb;
                isDestructiveBomb = isBomb && !(root is Spraypaint);
                Vector3 scale = source.transform.lossyScale;
                root.transform.localScale = new Vector3(Mathf.Sign(scale.x), Mathf.Sign(scale.y), 1);
                pieces = root.GetComponentsInChildren<Placeable>(true);
                checks = root.GetComponentsInChildren<CheckColliding>(true);
                boundary = bounds;
                if (boundary == null) unsupported = "当前光标没有放置边界，无法确认合法位置";
                foreach (var p in pieces)
                {
                    var list = new List<CheckColliding>();
                    if (!isBomb && p.AllColliderControls != null) foreach (var control in p.AllColliderControls)
                        if (control is CheckColliding check && check.PlacementPhase) list.Add(check);
                    Checks.SetValue(p, list);
                    if (p.ConstrainX || p.ConstrainY) unsupported = "此道具带固定轴约束，暂不提供落点候选";
                }
                if (!isBomb)
                {
                    foreach (var check in checks)
                    {
                        var tag = check.GetComponent<CollisionTag>();
                        if (tag == null) { unsupported = "预制件缺少碰撞标签，无法完整预检"; continue; }
                        if (!tag.ContainsAnyTag(TagComparer.Tag.Start)) check.ignoreTagMask |= TagComparer.Tag.StartProtection;
                        check.reInitializeTags();
                        check.attachedTo = check.GetComponentInParent<Placeable>();
                        check.CheckBounds = boundary;
                        check.Enabled = check.PlacementPhase;
                        if (!check.PlacementPhase) continue;
                        foreach (var col in check.GetComponents<Collider2D>())
                        {
                            if (!(col is BoxCollider2D) && !(col is CircleCollider2D) && !(col is CapsuleCollider2D) && !(col is PolygonCollider2D))
                                unsupported = "此道具含暂不支持精确查询的碰撞形状：" + col.GetType().Name;
                            if (col is BoxCollider2D box && box.edgeRadius > .001f)
                                unsupported = "此道具使用圆角碰撞体，暂不将近似检查作为合法候选";
                        }
                    }
                }
                if (Placeable.AllPlaceables.Count != registered || (IdCounter != null && !Equals(id, IdCounter.GetValue(null))))
                    throw new InvalidOperationException("预检副本意外触发了游戏初始化，已中止辅助");
                }
                catch { UnityEngine.Object.DestroyImmediate(holder); throw; }
            }

            int Overlap(Collider2D col)
            {
                bool hitTriggers = Physics2D.queriesHitTriggers, startInside = Physics2D.queriesStartInColliders;
                try
                {
                // CharacterRaycaster leaves trigger queries disabled. Placement bounds
                // are triggers; use the same explicit query flags as the native cursor.
                Physics2D.queriesHitTriggers = true;
                Physics2D.queriesStartInColliders = true;
                var filter = new ContactFilter2D { useTriggers = true, useLayerMask = true };
                filter.SetLayerMask(Physics2D.GetLayerCollisionMask(col.gameObject.layer));
                Vector2 center = col.transform.TransformPoint(col.offset);
                Vector3 scale = col.transform.lossyScale;
                float angle = col.transform.eulerAngles.z;
                if (col is BoxCollider2D box)
                    return Physics2D.OverlapBox(center, new Vector2(Mathf.Abs(box.size.x * scale.x), Mathf.Abs(box.size.y * scale.y)), angle, filter, hits);
                if (col is CircleCollider2D circle)
                    return Physics2D.OverlapCircle(center, circle.radius * Mathf.Max(Mathf.Abs(scale.x), Mathf.Abs(scale.y)), filter, hits);
                if (col is CapsuleCollider2D capsule)
                    return Physics2D.OverlapCapsule(center, new Vector2(Mathf.Abs(capsule.size.x * scale.x), Mathf.Abs(capsule.size.y * scale.y)), capsule.direction, angle, filter, hits);
                if (col is PolygonCollider2D poly && poly.pathCount > 0)
                {
                    Vector2[] pts = poly.GetPath(0);
                    if (pts != null && pts.Length > 0)
                    {
                        float minX = float.PositiveInfinity, minY = float.PositiveInfinity;
                        float maxX = float.NegativeInfinity, maxY = float.NegativeInfinity;
                        for (int i = 0; i < pts.Length; i++)
                        {
                            Vector3 wp = col.transform.TransformPoint(pts[i] + poly.offset);
                            if (wp.x < minX) minX = wp.x;
                            if (wp.y < minY) minY = wp.y;
                            if (wp.x > maxX) maxX = wp.x;
                            if (wp.y > maxY) maxY = wp.y;
                        }
                        if (!float.IsInfinity(minX))
                            return Physics2D.OverlapBox(new Vector2((minX + maxX) * 0.5f, (minY + maxY) * 0.5f), new Vector2(Mathf.Max(0.05f, maxX - minX), Mathf.Max(0.05f, maxY - minY)), 0f, filter, hits);
                    }
                }
                return -1;
                }
                finally { Physics2D.queriesHitTriggers = hitTriggers; Physics2D.queriesStartInColliders = startInside; }
            }

            internal List<string> BombBlastTargets(out Vector2 killzoneSize)
            {
                var names = new List<string>();
                killzoneSize = Vector2.zero;
                if (!isDestructiveBomb) return names;
                var bomb = root as Bomb;
                if (bomb == null || bomb.Killzone == null) return names;
                var kzCol = bomb.Killzone.GetComponent<BoxCollider2D>();
                if (kzCol == null) return names;
                killzoneSize = kzCol.size;
                Vector2 center = (Vector2)bomb.Killzone.transform.position + kzCol.offset;
                bool prevHit = Physics2D.queriesHitTriggers, prevStart = Physics2D.queriesStartInColliders;
                try
                {
                    // Exact match to BombKillzone.RecalculateBlocks() -> Physics2D.BoxCastNonAlloc
                    Physics2D.queriesHitTriggers = true;
                    Physics2D.queriesStartInColliders = true;
                    int count = Physics2D.BoxCastNonAlloc(center, kzCol.size, 0f, Vector2.zero, blastHits);
                    var seenIds = new HashSet<int>();
                    for (int i = 0; i < count; i++)
                    {
                        var tr = blastHits[i].transform;
                        if (tr == null || tr.IsChildOf(holder.transform)) continue;
                        var p = tr.GetComponentInParent<Placeable>();
                        if (p == null || !p.Placed || p.PickedUp || p.inDestructible || p.Protected || p.MarkedForDestruction || !p.InteractableInCurrentMode) continue;
                        Vector3 pp = p.transform.position;
                        if (float.IsNaN(pp.x) || float.IsNaN(pp.y) || pp.y < -40f) continue;
                        if (!p.IsSubElement && GameApi.IsJunkMapPiece(p, pp)) continue;
                        if (!seenIds.Add(p.ID)) continue;
                        string lbl = GameApi.Label(p);
                        if (!string.IsNullOrWhiteSpace(lbl)) names.Add(lbl);
                    }
                }
                finally
                {
                    Physics2D.queriesHitTriggers = prevHit;
                    Physics2D.queriesStartInColliders = prevStart;
                }
                return names;
            }

            internal bool Check(float x, float y, int rotation, out Vector3 snapped)
            {
                uncertainty = null;
                root.transform.position = Vector3.zero;
                PieceDirections.ApplyOrientation(root, rotation, callFlip: false);
                Vector3 offset = root.GetTransformedPlacementOffset();
                snapped = new Vector3(Mathf.Round(x - offset.x) + offset.x, Mathf.Round(y - offset.y) + offset.y, 0);
                root.transform.position = snapped;
                if (unsupported != null) return false;
                // Native UCH Bomb.EnablePlacement() disables all PlacementCollidersNew so bombs can be dropped directly onto traps/blocks inside boundary.
                if (isBomb)
                {
                    bool inBounds = boundary == null || boundary.OverlapPoint(new Vector2(snapped.x, snapped.y)) ||
                        boundary.bounds.Contains(new Vector3(snapped.x, snapped.y, boundary.bounds.center.z));
                    diagnostics = "bomb=true inBounds=" + inBounds + " at=" + snapped;
                    return inBounds;
                }
                var debug = new StringBuilder("边界=").Append(boundary.name).Append(" type=").Append(boundary.GetType().Name).Append(" layer=").Append(boundary.gameObject.layer).Append(" enabled=").Append(boundary.enabled).Append(" bounds=").Append(boundary.bounds);
                foreach (var check in checks)
                {
                    check.Colliding = false; check.CollidingObject = null;
                    check.InBounds = check.CheckBounds == null;
                    if (!check.PlacementPhase) continue;
                    bool blocked = false;
                    GameObject requiredTarget = null;
                    foreach (var col in check.GetComponents<Collider2D>())
                    {
                        int count = Overlap(col);
                        debug.Append("; ").Append(check.name).Append(" layer=").Append(col.gameObject.layer).Append(" mask=").Append(Physics2D.GetLayerCollisionMask(col.gameObject.layer)).Append(" hits=").Append(count).Append(" at=").Append(col.transform.TransformPoint(col.offset)).Append(" scale=").Append(col.transform.lossyScale);
                        if (count < 0 || count == hits.Length) { unsupported = "碰撞查询无法完整覆盖，暂不推荐此位置"; return false; }
                        for (int i = 0; i < count; i++)
                        {
                            var hit = hits[i];
                            if (hit == null || !hit.isActiveAndEnabled) continue;
                            if (hit == boundary) check.InBounds = true;
                            // This is the original tag, picked-up and attachment filter,
                            // operating only on the inactive probe's check state.
                            Collision.Invoke(check, new object[] { hit.gameObject });
                            if (check.Required && check.CollidingObject != null)
                            {
                                if (requiredTarget != null && requiredTarget != check.CollidingObject)
                                {
                                    uncertainty = "附着面同时接触多个目标，辅助检查未能完整确认，实际放置仍交由游戏判断";
                                    return false;
                                }
                                requiredTarget = check.CollidingObject;
                            }
                            if (check.Colliding && !check.Required && !check.AntiRequired && check.CollidingObject != null)
                            {
                                var tag = check.CollidingObject.GetComponent<CollisionTag>();
                                if (tag == null || !tag.ContainsAnyTag(Placeable.canPlaceAttachmentMask)) { blocked = true; break; }
                            }
                        }
                        if (blocked) break;
                    }
                }
                foreach (var p in pieces) Cached.SetValue(p, false);
                diagnostics = debug.ToString();
                return root.CanPlace();
            }

            public void Dispose() { if (holder != null) UnityEngine.Object.DestroyImmediate(holder); }
        }

        static List<Source> Sources(int player, out PiecePlacementCursor cursor)
        {
            var gp = GameApi.FindPlayer(player);
            cursor = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
            var sources = new List<Source>();
            if (cursor == null) return sources;
            if (cursor.Piece != null && !cursor.Piece.Placed)
            {
                sources.Add(new Source { piece = cursor.Piece, slot = -1 });
                return sources;
            }
            var pieces = GameApi.CurrentBoxPieces();
            for (int i = 0; pieces != null && i < pieces.Count; i++)
                if (GameApi.CanPick(pieces[i])) sources.Add(new Source { piece = pieces[i].placeablePrefab, netId = pieces[i].netId.Value, slot = i });
            return sources;
        }

        static List<Vector2> Seeds(Collider2D boundary, out bool hasEnvelope, out float envMinX, out float envMaxX, out float envMinY, out float envMaxY)
        {
            var result = new List<Vector2>();
            hasEnvelope = false;
            envMinX = -60f; envMaxX = 60f; envMinY = -25f; envMaxY = 30f;
            if (boundary == null) return result;
            var bounds = boundary.bounds;
            var game = GameApi.CurrentGame();
            Vector3 spawn = Vector3.zero, goal = Vector3.zero;
            if (game != null && game.LevelLayout != null && GameApi.TryGoal(game, out goal))
            {
                spawn = game.LevelLayout.GetSpawnPosition(0);
                hasEnvelope = true;
                envMinX = Mathf.Min(spawn.x, goal.x) - 1.0f;
                envMaxX = Mathf.Max(spawn.x, goal.x) + 1.0f;
                envMinY = Mathf.Min(spawn.y, goal.y) - 2.2f;
                envMaxY = Mathf.Max(spawn.y, goal.y) + 8.5f;
            }

            var surfaces = new List<Bounds>();
            var placedBridges = new List<Bounds>();
            foreach (var col in UnityEngine.Object.FindObjectsOfType<Collider2D>())
            {
                if (!col.isActiveAndEnabled || col == boundary) continue;
                var tag = col.GetComponent<CollisionTag>();
                if (tag == null || !tag.ContainsAnyTag(TagComparer.Tag.Solid | TagComparer.Tag.Attachable | TagComparer.Tag.SolidNotWall)) continue;
                var b = col.bounds;
                if (b.size.x < .2f || b.size.x > 100 || b.size.y > 70 || !bounds.Intersects(b)) continue;
                var placeable = col.GetComponentInParent<Placeable>();
                if (placeable != null && !placeable.Placed) continue;
                // Strictly stay inside the spawn-to-goal main corridor & flight envelope!
                if (hasEnvelope)
                {
                    if (b.max.x < envMinX || b.min.x > envMaxX) continue;
                    if (b.max.y < envMinY - 0.5f || b.min.y > envMaxY) continue;
                }
                surfaces.Add(b);
                if (placeable != null) placedBridges.Add(b);
            }
            surfaces.Sort((a, b) => a.center.x.CompareTo(b.center.x));
            placedBridges.Sort((a, b) => a.center.x.CompareTo(b.center.x));

            bool clip = hasEnvelope;
            float cMinX = envMinX, cMaxX = envMaxX, cMinY = envMinY, cMaxY = envMaxY;
            void AddInEnvelope(float px, float py)
            {
                if (clip && (px < cMinX || px > cMaxX || py < cMinY || py > cMaxY)) return;
                result.Add(new Vector2(px, py));
            }

            if (hasEnvelope)
            {
                float dir = goal.x >= spawn.x ? 1f : -1f;
                float baseY = 0.5f * (spawn.y + goal.y);

                // 1) Gap midpoints along spawn -> existing bridges -> goal (for filling bridge gaps cleanly)
                var spans = new List<Vector2>();
                spans.Add(new Vector2(spawn.x - 1.5f, spawn.x + 1.5f));
                foreach (var b in placedBridges)
                    if (b.max.y >= envMinY) spans.Add(new Vector2(b.min.x, b.max.x));
                spans.Add(new Vector2(goal.x - 1.5f, goal.x + 1.5f));
                spans.Sort((a, b) => a.x.CompareTo(b.x));
                for (int i = 0; i + 1 < spans.Count; i++)
                {
                    float gap = spans[i + 1].x - spans[i].y;
                    if (gap >= 3.0f)
                    {
                        float midX = 0.5f * (spans[i].y + spans[i + 1].x);
                        AddInEnvelope(midX, baseY);
                        AddInEnvelope(midX, baseY + 2.5f);
                        AddInEnvelope(midX, baseY + 4.8f);
                        AddInEnvelope(midX, baseY - 0.8f);
                        if (gap >= 10.0f)
                        {
                            AddInEnvelope(spans[i].y + gap * 0.33f, baseY);
                            AddInEnvelope(spans[i].y + gap * 0.33f, baseY + 3.0f);
                            AddInEnvelope(spans[i].y + gap * 0.67f, baseY);
                            AddInEnvelope(spans[i].y + gap * 0.67f, baseY + 3.0f);
                        }
                    }
                }

                // 2) Multi-elevation above existing placed bridges (low + mid + high overhead traps/sky-bridges)
                foreach (var b in placedBridges)
                {
                    foreach (float rise in new[] { 1.0f, 2.8f, 4.8f, 6.8f })
                        AddInEnvelope(b.center.x, b.max.y + rise);
                    AddInEnvelope(b.min.x + 0.5f, b.max.y + 1.5f);
                    AddInEnvelope(b.max.x - 0.5f, b.max.y + 3.5f);
                }

                // 3) Goal approach zone (multi-elevation traps & final jump platforms)
                foreach (float lead in new[] { 2.5f, 5.5f, 8.5f })
                    foreach (float dy in new[] { 0f, 2.2f, 4.5f, 6.8f })
                        AddInEnvelope(goal.x - dir * lead, goal.y + dy);

                // 4) True 2D multi-tier lateral sweep (interleaving low/mid/upper Y so high routes & overhead traps ALWAYS appear!)
                for (float x = envMinX + 2.5f; x <= envMaxX - 2.5f; x += 4.0f)
                {
                    AddInEnvelope(x, baseY + 3.2f);
                    AddInEnvelope(x, baseY + 5.8f);
                    AddInEnvelope(x, baseY);
                    AddInEnvelope(x, baseY + 7.5f);
                    AddInEnvelope(x, baseY + 1.5f);
                }
            }

            // 5) Corridor surfaces (interleaved) strictly clamped to main corridor envelope
            for (int i = 0; i < surfaces.Count; i++)
            {
                int index = i % 2 == 0 ? i / 2 : surfaces.Count - 1 - i / 2;
                var b = surfaces[index];
                foreach (float x in new[] { b.center.x, Mathf.Clamp(b.min.x, envMinX, envMaxX), Mathf.Clamp(b.max.x, envMinX, envMaxX) })
                    foreach (float rise in new[] { 0.8f, 2.0f, 3.5f, 4.5f })
                        AddInEnvelope(x, b.max.y + rise);
            }

            // 6) Bounded corridor grid (never behind spawn, never below abyss floor!)
            float xMin = hasEnvelope ? Mathf.Max(bounds.min.x + 1, envMinX) : Mathf.Max(bounds.min.x + 1, -60);
            float xMax = hasEnvelope ? Mathf.Min(bounds.max.x - 1, envMaxX) : Mathf.Min(bounds.max.x - 1, 60);
            float yMin = hasEnvelope ? Mathf.Max(bounds.min.y + 1, envMinY) : Mathf.Max(bounds.min.y + 1, -25);
            float yMax = hasEnvelope ? Mathf.Min(bounds.max.y - 1, envMaxY) : Mathf.Min(bounds.max.y - 1, 30);
            for (float y = yMin; y <= yMax; y += 2.2f)
                for (float x = xMin; x <= xMax; x += 3.5f) AddInEnvelope(x, y);
            return result;
        }

        public static IEnumerator Build(int player, Action<string> done)
        {
            var routine = BuildCore(player, done);
            try
            {
                while (true)
                {
                    bool next;
                    try { next = routine.MoveNext(); }
                    catch (Exception ex) { done(GameApi.Error("落点辅助未能完成：" + ex.GetType().Name)); yield break; }
                    if (!next) yield break;
                    yield return routine.Current;
                }
            }
            finally { (routine as IDisposable)?.Dispose(); }
        }

        static void AppendBlastJson(StringBuilder sb, List<string> targets, Vector2 kzSize)
        {
            sb.Append(",\"blastVerified\":true,\"blastTargets\":[");
            for (int i = 0; targets != null && i < targets.Count && i < 8; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append('"').Append(HudPanel.Escape(targets[i])).Append('"');
            }
            sb.Append(']');
            if (kzSize.x > 0.01f && kzSize.y > 0.01f)
            {
                sb.Append(",\"blastSize\":[").Append(kzSize.x.ToString("F2", Ci))
                  .Append(',').Append(kzSize.y.ToString("F2", Ci)).Append(']');
            }
        }

        static IEnumerator BuildCore(int player, Action<string> done)
        {
            var gc = GameApi.CurrentGame();
            if (gc == null || gc.Phase != GameControl.GamePhase.PLACE) { done(GameApi.Error("落点辅助仅在放置阶段可用")); yield break; }
            var sources = Sources(player, out PiecePlacementCursor cursor);
            if (cursor == null) { done(GameApi.Error("当前选手没有放置光标")); yield break; }
            var boundary = BoundsField.GetValue(cursor) as Collider2D;
            var seeds = Seeds(boundary, out bool hasEnvelope, out float envMinX, out float envMaxX, out float envMinY, out float envMaxY);
            var output = new StringBuilder("{\"ok\":true,\"player\":").Append(player).Append(",\"candidates\":[");
            var notes = new List<string>(); bool first = true;
            float started = Time.realtimeSinceStartup, slice = started;
            int tested = 0;
            float totalBudget = 6.0f;
            float perSourceBudget = Mathf.Max(0.85f, 4.8f / Mathf.Max(1, sources.Count));
            foreach (var source in sources)
            {
                Probe probe = null;
                try { probe = new Probe(source.piece, boundary); }
                catch (Exception ex) { notes.Add(source.piece.Name + "：预检初始化失败（" + ex.GetType().Name + "）"); }
                if (probe == null) continue;
                float sourceStarted = Time.realtimeSinceStartup;
                using (probe)
                {
                    if (probe.unsupported != null) { notes.Add(source.piece.Name + "：" + probe.unsupported); continue; }
                    int found = 0, checks = 0, emptyAirBombs = 0;
                    var regions = new HashSet<string>();
                    int[] legalRots = PieceDirections.LegalRots(source.piece);
                    // For Bombs, seed directly onto existing placed corridor pieces (traps/attachments first!) with exact center + +-1u offsets.
                    IEnumerable<Vector2> sourceSeeds = seeds;
                    if (probe.isBomb)
                    {
                        var bombCenters = new List<Vector2>();
                        var bombOffsets = new List<Vector2>();
                        var floorCenters = new List<Vector2>();
                        void AddTargetSeeds(List<Vector2> cDst, List<Vector2> oDst, Placeable placed, Vector3 pp)
                        {
                            Vector2 c = new Vector2(pp.x, pp.y);
                            if (PieceGeometry.TryOccupiedBounds(placed, out Bounds ob))
                            {
                                Vector2 oc = new Vector2(ob.center.x, ob.center.y);
                                cDst.Add(oc);
                                if ((oc - c).sqrMagnitude > 0.04f) cDst.Add(c);
                                c = oc;
                            }
                            else
                            {
                                cDst.Add(c);
                            }
                            if (oDst != null)
                            {
                                oDst.Add(new Vector2(c.x, c.y + 1f));
                                oDst.Add(new Vector2(c.x - 1f, c.y));
                                oDst.Add(new Vector2(c.x + 1f, c.y));
                                oDst.Add(new Vector2(c.x, c.y - 1f));
                            }
                        }
                        foreach (Placeable placed in Placeable.AllPlaceables)
                        {
                            if (placed == null || !placed.Placed || placed.IsSubElement || placed.MarkedForDestruction || placed.inDestructible) continue;
                            Vector3 pp = placed.transform.position;
                            if (GameApi.IsJunkMapPiece(placed, pp)) continue;
                            if (hasEnvelope && (pp.x < envMinX - 3.5f || pp.x > envMaxX + 3.5f || pp.y < envMinY - 1.5f || pp.y > envMaxY + 1.5f)) continue;
                            bool isTallOrBlocker = false;
                            if (PieceGeometry.TryOccupiedBounds(placed, out Bounds tb) && tb.size.y >= 1.5f)
                                isTallOrBlocker = true;
                            if (placed.Category == Placeable.PieceCategory.TRAP || placed.Category == Placeable.PieceCategory.ATTACHMENT || placed.Category == Placeable.PieceCategory.SPECIAL || isTallOrBlocker)
                                AddTargetSeeds(bombCenters, bombOffsets, placed, pp);
                            else
                                AddTargetSeeds(floorCenters, null, placed, pp);
                        }
                        var bombSeeds = new List<Vector2>(bombCenters.Count + bombOffsets.Count + floorCenters.Count + seeds.Count);
                        bombSeeds.AddRange(bombCenters);
                        bombSeeds.AddRange(bombOffsets);
                        bombSeeds.AddRange(floorCenters);
                        bombSeeds.AddRange(seeds);
                        sourceSeeds = bombSeeds;
                    }
                    int maxFoundForSource = probe.isBomb ? 28 : 20;
                    foreach (var seed in sourceSeeds)
                    {
                        foreach (int rotation in legalRots)
                        {
                            bool valid = false; Vector3 at = Vector3.zero;
                            try { valid = probe.Check(seed.x, seed.y, rotation, out at); }
                            catch (Exception ex) { probe.unsupported = "预检不能完整确认（" + ex.GetType().Name + "）"; }
                            tested++; checks++;
                            List<string> blastTargets = null;
                            Vector2 kzSize = Vector2.zero;
                            if (valid && probe.isBomb)
                            {
                                blastTargets = probe.BombBlastTargets(out kzSize);
                                bool hitsAny = blastTargets.Count > 0;
                                if (hasEnvelope)
                                {
                                    float xPad = hitsAny ? 3.5f : 0f;
                                    float yPad = hitsAny ? 1.5f : 0f;
                                    if (at.x < envMinX - xPad || at.x > envMaxX + xPad || at.y < envMinY - yPad || at.y > envMaxY + yPad)
                                        valid = false;
                                }
                                if (valid && !hitsAny && emptyAirBombs >= 4)
                                    valid = false;
                            }
                            else if (valid && hasEnvelope && (at.x < envMinX || at.x > envMaxX || at.y < envMinY || at.y > envMaxY))
                            {
                                valid = false;
                            }
                            string region = (probe.isBomb && blastTargets != null && blastTargets.Count > 0)
                                ? ("b:" + Mathf.RoundToInt(at.x) + ":" + Mathf.RoundToInt(at.y))
                                : (Mathf.RoundToInt(at.x / 3f) + ":" + Mathf.RoundToInt(at.y / 2f));
                            if (valid && regions.Add(region + ":" + rotation))
                            {
                                if (probe.isBomb && (blastTargets == null || blastTargets.Count == 0)) emptyAirBombs++;
                                if (!first) output.Append(','); first = false;
                                string id = (source.netId == 0 ? "held" : source.netId.ToString()) + "_" + rotation + "_" + found;
                                output.Append("{\"id\":\"").Append(id).Append("\",\"piece\":\"").Append(HudPanel.Escape(source.piece.Name)).Append("\",\"x\":").Append(at.x.ToString("F3", Ci))
                                    .Append(",\"y\":").Append(at.y.ToString("F3", Ci)).Append(",\"rot\":").Append(rotation)
                                    .Append(",\"orientation\":\"").Append(source.piece.Orientation).Append("\"")
                                    .Append(",\"qeHint\":\"").Append(HudPanel.Escape(PieceDirections.QeHint(source.piece, rotation))).Append("\"")
                                    .Append(",\"checked\":true");
                                if (source.netId != 0) output.Append(",\"netId\":").Append(source.netId).Append(",\"slot\":").Append(source.slot);
                                if (probe.isBomb) AppendBlastJson(output, blastTargets, kzSize);
                                output.Append(",\"effects\":").Append(PieceDirections.Current(probe.root)).Append('}'); found++;
                            }
                            if (Time.realtimeSinceStartup - slice > .004f) { yield return null; slice = Time.realtimeSinceStartup; }
                            if (probe.unsupported != null || found >= maxFoundForSource || checks >= 360 || (Time.realtimeSinceStartup - sourceStarted > perSourceBudget && found >= 2) || Time.realtimeSinceStartup - sourceStarted > perSourceBudget * 1.45f || Time.realtimeSinceStartup - started > totalBudget) break;
                        }
                        if (probe.unsupported != null || found >= maxFoundForSource || checks >= 360 || (Time.realtimeSinceStartup - sourceStarted > perSourceBudget && found >= 2) || Time.realtimeSinceStartup - sourceStarted > perSourceBudget * 1.45f || Time.realtimeSinceStartup - started > totalBudget) break;
                    }
                    if (probe.unsupported != null) notes.Add(source.piece.Name + "：" + probe.unsupported);
                    else if (found == 0) notes.Add(source.piece.Name + "：主走廊有限采样未找到合法落点，不代表地图上没有可放位置");
                }
                if (Time.realtimeSinceStartup - started > totalBudget) { notes.Add("本次预检达到时间预算，未列出的道具仍可自行选择坐标"); break; }
            }
            output.Append("],\"tested\":").Append(tested).Append(",\"notes\":[");
            for (int i = 0; i < notes.Count; i++) { if (i > 0) output.Append(','); output.Append('"').Append(HudPanel.Escape(notes[i])).Append('"'); }
            done(output.Append("],\"notice\":\"候选按当前碰撞状态和原版放置判定预检；不代表路线可达或战术有效，动态场景与实际提交仍以游戏检查为准。\"}").ToString());
        }

        public static string Check(int player, string name, uint netId, float x, float y, int rotation)
        {
            if (float.IsNaN(x) || float.IsInfinity(x) || float.IsNaN(y) || float.IsInfinity(y) || rotation < 0 || rotation > 270 || rotation % 90 != 0)
                return GameApi.Error("预检坐标必须是有限数字，rot 只能是 0/90/180/270");
            if (GameApi.CurrentGame()?.Phase != GameControl.GamePhase.PLACE) return GameApi.Error("落点预检仅在放置阶段可用");
            var sources = Sources(player, out PiecePlacementCursor cursor);
            var source = sources.Find(s => (netId == 0 || s.netId == netId) && (string.IsNullOrEmpty(name) || s.piece.Name == name));
            if (source == null) return GameApi.Error("所选道具不在当前箱子或手中");
            using (var probe = new Probe(source.piece, BoundsField.GetValue(cursor) as Collider2D))
            {
                int canonRot = PieceDirections.CanonicalRot(source.piece, rotation);
                bool valid = probe.Check(x, y, canonRot, out Vector3 at);
                bool confirmed = probe.unsupported == null && probe.uncertainty == null;
                string feedback = valid || !confirmed ? "null" : PlacementFeedback.Describe("落点未通过放置预检", probe.root, x, y, canonRot);
                var sb = new StringBuilder();
                sb.Append("{\"ok\":true,\"checked\":").Append(confirmed ? "true" : "false")
                  .Append(",\"canPlace\":").Append(valid ? "true" : "false")
                  .Append(",\"snapped\":[").Append(at.x.ToString("F3", Ci)).Append(',').Append(at.y.ToString("F3", Ci))
                  .Append("],\"rot\":").Append(canonRot)
                  .Append(",\"orientation\":\"").Append(source.piece.Orientation)
                  .Append("\",\"qeHint\":\"").Append(HudPanel.Escape(PieceDirections.QeHint(source.piece, canonRot)))
                  .Append("\",\"effects\":").Append(PieceDirections.Current(probe.root));
                if (valid && probe.isBomb)
                {
                    var targets = probe.BombBlastTargets(out Vector2 kzSize);
                    AppendBlastJson(sb, targets, kzSize);
                }
                sb.Append(",\"note\":\"").Append(HudPanel.Escape(probe.unsupported ?? probe.uncertainty ?? ""))
                  .Append("\",\"feedback\":").Append(feedback)
                  .Append(",\"diagnostics\":\"").Append(HudPanel.Escape(probe.diagnostics)).Append("\"}");
                return sb.ToString();
            }
        }
    }
}
