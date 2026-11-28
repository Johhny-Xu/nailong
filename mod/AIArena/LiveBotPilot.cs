using System;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    internal sealed class RouteSegment
    {
        public string op = "";          // "run_to" | "jump_at" | "wall_jump" | "wait_safe" | "crouch"
        public float targetX;
        public float targetY;
        public bool hasTargetY;
        public float takeoffX;
        public int dir = 1;
        public bool hasDir;
        public bool sprint = true;
        public bool crouch;
        public float holdSec = 0.36f;
        public bool hasExplicitHold;
        public string jumpPower = "";   // "short" | "medium" | "full" | ""
        public float landX;
        public float landY;
        public bool hasLandX;
        public bool hasLandY;
        public float wallX;
        public int exitDir = 1;
        public int maxKicks = 4;
        public float holdX;
        public bool hasHoldX;
        public float watchX;
        public bool hasWatchX;
        public float watchY;
        public bool hasWatchY;
        public float windowSec = 0.55f;
        public bool waitForPlatform;
        public float durationSec = 0.8f;
        public float maxWaitSec = 2.2f;
        public string hazardDir = "right";
    }

    /// <summary>
    /// 60fps real-time platforming pilot for simultaneous AI play.
    /// Executes coordinate closed-loop LLM segments (run_to / jump_at / wall_jump / wait_safe / crouch)
    /// when provided, with resync & graceful reactive fallback to Physics2D sensing.
    /// When segments is empty (e.g. P3/P4 jev-pure control group), runs pure reactive baseline.
    /// </summary>
    internal sealed class LiveBotPilot
    {
        private static readonly FieldInfo OnWallField =
            typeof(Character).GetField("onWall", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
        private static readonly FieldInfo LighterTimerField =
            typeof(Lighter).GetField("timer", BindingFlags.Instance | BindingFlags.NonPublic);
        private static readonly FieldInfo LighterOnField =
            typeof(Lighter).GetField("lighterOn", BindingFlags.Instance | BindingFlags.NonPublic);
        private static readonly FieldInfo FlipTimerField =
            typeof(FlippingBlock).GetField("timer", BindingFlags.Instance | BindingFlags.NonPublic);
        private static readonly FieldInfo FlipSolidField =
            typeof(FlippingBlock).GetField("solid", BindingFlags.Instance | BindingFlags.NonPublic);

        private static readonly string[] LethalKeywords =
        {
            "spike", "saw", "barb", "blackhole", "flame", "fire", "laser",
            "hazard", "kill", "death", "projectile", "arrow", "wrecking",
            "puck", "crossbow", "flamethrower", "mine", "thwomp", "anvil",
            "beehive", "bee", "swingingaxe", "pendulum", "punching",
            "hockey", "ball launcher", "tennis", "spinning death", "deathpit"
        };

        private readonly int playerNumber;
        private readonly string style;
        private readonly float jitter;
        private readonly Vector2[] waypoints;
        private readonly RouteSegment[] segments;
        private readonly bool hadSegments;
        private int waypointIndex;
        private float waypointTimer;

        // Closed-loop SegmentExecutor state
        private int segIndex;
        private int segMaxReached;
        private float segElapsed;
        private int segResyncs;
        private bool segCompleted;
        private bool segFallback;
        private bool syncedWaypointsOnHandoff;
        private string segFallbackReason = "";
        private string segLastOp = "";
        private bool segJumpLaunched;
        private bool segLeftGround;
        private int segLaunchRetries;
        private float segWallSlideElapsed;
        private int segWallKicks;
        private int segRescueKicks;
        private int segWallJumps;
        private int segWallStuckFrames;
        private float segCeilStepOutTimer;
        private int segCeilStepOuts;
        private float segRunupBackTimer;
        private bool segDidRunupBackstep;
        private bool segJustFinishedWait;
        private float segLastGroundDir;
        private float segDirHoldTimer;
        private float segLastRescueY;
        private bool hasSegLastRescueY;
        private bool segWaitApproached;
        private float segTakeoffY;
        private bool hasSegTakeoffY;
        private float segWaitElapsed;
        private float segClearHold;

        private bool jumpHeld;
        private float jumpHoldLeft;
        private float jumpCooldown;
        private float wallClimbCooldown;
        private float wallKickTimer;
        private float wallKickDir;
        private float wallLoopAnchorX;
        private float wallLoopMaxY;
        private int wallLoopStallKicks;
        private bool hasWallLoopAnchor;

        private Vector3 progressAnchor;
        private bool hasAnchor;
        private float stuckTimer;
        private float totalStuckTimer;
        private float retreatTimer;
        private float retreatDir;
        private float lastDir = 1f;

        private readonly RaycastHit2D[] hitBuffer = new RaycastHit2D[16];
        private readonly Collider2D[] overlapBuffer = new Collider2D[32];
        private readonly Dictionary<int, Vector2> prevHazardPos = new Dictionary<int, Vector2>();

        public float TotalStuckSeconds => totalStuckTimer;
        public bool IsIntentionallyWaiting => hadSegments && !segFallback && segIndex < segments.Length
            && (segments[segIndex].op == "wait_safe" || segments[segIndex].op == "crouch")
            && segWaitApproached && segWaitElapsed < segments[segIndex].maxWaitSec;

        public LiveBotPilot(int playerNumber, string style, Vector2[] waypoints, int seedOffset = 0, RouteSegment[] segments = null)
        {
            this.playerNumber = playerNumber;
            this.style = string.IsNullOrEmpty(style) ? "normal" : style.ToLowerInvariant();
            this.waypoints = waypoints ?? new Vector2[0];
            this.segments = segments ?? new RouteSegment[0];
            this.hadSegments = this.segments.Length > 0;
            if (this.hadSegments) this.segLastOp = this.segments[0].op;
            // Small per-seat personality offset so multiple local AIs don't move identically.
            int hash = (playerNumber * 31 + seedOffset * 17) & 0x7fffffff;
            this.jitter = ((hash % 11) - 5) * 0.015f;
        }

        public string SegmentStatsJson()
        {
            return "{\"enabled\":" + (hadSegments ? "true" : "false")
                + ",\"total\":" + segments.Length
                + ",\"reached\":" + segMaxReached
                + ",\"completed\":" + (segCompleted ? "true" : "false")
                + ",\"fallbackTriggered\":" + (segFallback ? "true" : "false")
                + ",\"fallbackReason\":\"" + EscapeJson(segFallbackReason) + "\""
                + ",\"resyncs\":" + segResyncs
                + ",\"lastOp\":\"" + EscapeJson(segLastOp) + "\"}";
        }

        private static string EscapeJson(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "").Replace("\r", "");
        }

        public void Tick(Character ch, Vector3 goalPos, float dt)
        {
            if (ch == null || ch.Dead || ch.LocallyDead || ch.Dying || ch.Success)
            {
                Release(ch);
                return;
            }

            Vector3 pos = ch.transform.position;
            Rigidbody2D rb = ch.GetComponent<Rigidbody2D>();
            Vector2 vel = rb != null ? rb.velocity : Vector2.zero;

            if (!hasAnchor)
            {
                progressAnchor = pos;
                hasAnchor = true;
            }

            if ((pos - progressAnchor).sqrMagnitude > 0.36f)
            {
                progressAnchor = pos;
                stuckTimer = 0f;
                totalStuckTimer = 0f;
            }
            else if (!IsIntentionallyWaiting)
            {
                stuckTimer += dt;
                totalStuckTimer += dt;
            }

            bool onGround = ch.OnGround;
            bool onWall = IsOnWall(ch);
            if (onGround)
            {
                hasWallLoopAnchor = false;
                wallLoopStallKicks = 0;
            }

            // Decrement shared timers
            if (jumpCooldown > 0f) jumpCooldown -= dt;
            if (wallClimbCooldown > 0f) wallClimbCooldown -= dt;
            if (wallKickTimer > 0f) wallKickTimer -= dt;
            if (retreatTimer > 0f) retreatTimer -= dt;
            if (segDirHoldTimer > 0f) segDirHoldTimer -= dt;

            // Execute coordinate closed-loop segments if active
            if (hadSegments && !segFallback && segIndex < segments.Length)
            {
                if (TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, dt))
                    return;
            }

            if (hadSegments && !syncedWaypointsOnHandoff)
            {
                syncedWaypointsOnHandoff = true;
                FastForwardWaypointsAfterSegments(pos, goalPos, segCompleted);
            }

            TickReactivePilot(ch, pos, vel, onGround, onWall, goalPos, dt);
        }

        private void FastForwardWaypointsAfterSegments(Vector3 pos, Vector3 goalPos, bool completedAll)
        {
            if (completedAll)
            {
                // All LLM segments completed cleanly (e.g. landed on goal roof after final jump_at):
                // never turn around to chase stale baseline waypoints[0..k] behind us — sprint straight to goal!
                waypointIndex = waypoints.Length;
                waypointTimer = 0f;
                return;
            }
            float gdir = Mathf.Abs(goalPos.x - pos.x) > 0.25f ? Mathf.Sign(goalPos.x - pos.x) : 1f;
            while (waypointIndex < waypoints.Length)
            {
                Vector2 wp = waypoints[waypointIndex];
                float alongToWp = (wp.x - pos.x) * gdir;
                float posToGoalX = Mathf.Abs(goalPos.x - pos.x);
                float wpToGoalX = Mathf.Abs(goalPos.x - wp.x);
                if (alongToWp <= 1.2f || posToGoalX + 1.0f < wpToGoalX)
                {
                    waypointIndex++;
                    waypointTimer = 0f;
                    continue;
                }
                break;
            }
        }

        private void ResetSegLocalState()
        {
            segElapsed = 0f;
            segJumpLaunched = false;
            segLeftGround = false;
            segLaunchRetries = 0;
            segWallSlideElapsed = 0f;
            segWallKicks = 0;
            segRescueKicks = 0;
            segWallJumps = 0;
            segWallStuckFrames = 0;
            segCeilStepOutTimer = 0f;
            segCeilStepOuts = 0;
            segRunupBackTimer = 0f;
            segDidRunupBackstep = false;
            segLastGroundDir = 0f;
            segDirHoldTimer = 0f;
            segLastRescueY = 0f;
            hasSegLastRescueY = false;
            segWaitApproached = false;
            segTakeoffY = 0f;
            hasSegTakeoffY = false;
            segWaitElapsed = 0f;
            segClearHold = 0f;
            stuckTimer = 0f;
            hasAnchor = false;
            prevHazardPos.Clear();
            if (segIndex < segments.Length)
            {
                segLastOp = segments[segIndex].op;
                if (segIndex + 1 > segMaxReached) segMaxReached = segIndex + 1;
            }
        }

        private void AdvanceSegment()
        {
            string prevOp = (segIndex >= 0 && segIndex < segments.Length) ? segments[segIndex].op : "";
            segJustFinishedWait = (prevOp == "wait_safe" || prevOp == "crouch");
            segIndex++;
            if (segIndex > segMaxReached) segMaxReached = segIndex;
            if (segIndex >= segments.Length)
            {
                segCompleted = true;
                segElapsed = 0f;
                return;
            }
            ResetSegLocalState();
        }

        private float SegmentAnchorX(RouteSegment s)
        {
            if (s.op == "run_to") return s.targetX;
            if (s.op == "jump_at") return s.takeoffX;
            if (s.op == "wall_jump") return s.wallX;
            if (s.op == "wait_safe" || s.op == "crouch") return s.hasHoldX ? s.holdX : 0f;
            return 0f;
        }

        private bool TryResyncOrFallback(Vector3 pos, string reason)
        {
            if (segResyncs < 3)
            {
                int bestIdx = -1;
                float bestDist = 4.5f;
                for (int i = segIndex + 1; i < segments.Length; i++)
                {
                    RouteSegment cand = segments[i];
                    if ((cand.op == "wait_safe" || cand.op == "crouch") && !cand.hasHoldX) continue;
                    float ax = SegmentAnchorX(cand);
                    if (segLeftGround && lastDir != 0f && (ax - pos.x) * lastDir < -0.8f) continue;
                    float dx = Mathf.Abs(ax - pos.x);
                    float dy = cand.hasTargetY ? Mathf.Abs(cand.targetY - pos.y) : (cand.hasLandY ? Mathf.Abs(cand.landY - pos.y) : 0f);
                    if (dx <= bestDist && dy <= 4.0f)
                    {
                        bestDist = dx;
                        bestIdx = i;
                    }
                }
                if (bestIdx >= 0)
                {
                    segIndex = bestIdx;
                    segResyncs++;
                    ResetSegLocalState();
                    jumpHeld = false;
                    jumpHoldLeft = 0f;
                    return true;
                }
            }
            segFallback = true;
            segFallbackReason = reason;
            jumpHeld = false;
            jumpHoldLeft = 0f;
            stuckTimer = 0f;
            return false;
        }

        private bool HasForwardHazard3Ray(Character ch, Vector3 pos, float moveDir, float dist)
        {
            if (moveDir == 0f) return false;
            float groundDist = Mathf.Max(dist, 2.2f);
            return HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(moveDir, 0f), dist)
                || HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.65f), new Vector2(moveDir, 0f), dist * 0.9f)
                || HasHazardHit(ch, (Vector2)pos + new Vector2(0f, -0.28f), new Vector2(moveDir, 0f), groundDist)
                || HasHazardHit(ch, (Vector2)pos + new Vector2(moveDir * 0.5f, 0.45f), new Vector2(moveDir, -0.45f).normalized, dist)
                || HasHazardHit(ch, (Vector2)pos + new Vector2(moveDir * 1.15f, 0.15f), Vector2.down, 0.95f)
                || HasHazardHit(ch, (Vector2)pos + new Vector2(moveDir * 1.90f, 0.15f), Vector2.down, 0.95f);
        }

        private float RaycastSolidDistance(Character self, Vector2 origin, Vector2 direction, float distance)
        {
            int count = Physics2D.RaycastNonAlloc(origin, direction, hitBuffer, distance);
            float nearest = distance + 1f;
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null || col.isTrigger) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                if (hitBuffer[i].distance < nearest) nearest = hitBuffer[i].distance;
            }
            return nearest;
        }

        private float MeasureCeilingClearance(Character ch, Vector3 pos, float forwardDir, float maxDist)
        {
            Vector2 upOrigin = (Vector2)pos + new Vector2(0f, 0.75f);
            float best = RaycastSolidDistance(ch, upOrigin, Vector2.up, maxDist);
            if (forwardDir != 0f)
            {
                float fwd = RaycastSolidDistance(ch, upOrigin + new Vector2(forwardDir * 0.45f, 0f), Vector2.up, maxDist);
                if (fwd < best) best = fwd;
            }
            return best;
        }

        private bool HasSolidCeilingAbove(Character ch, Vector3 pos, float forwardDir, float dist)
        {
            return MeasureCeilingClearance(ch, pos, forwardDir, dist) <= dist;
        }

        private bool HasSafeSolidBelow(Character ch, Vector2 origin, float distance)
        {
            return !IsGapOrHazardBelow(ch, origin, distance);
        }

        private bool HasSafeNonTrapFloorBelow(Character ch, Vector2 origin, float distance)
        {
            int count = Physics2D.RaycastNonAlloc(origin, Vector2.down, hitBuffer, distance);
            float nearestSolid = float.PositiveInfinity;
            float nearestHazard = float.PositiveInfinity;
            Collider2D solidCol = null;
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                float d = hitBuffer[i].distance;
                if (IsHazardCollider(col))
                {
                    if (d < nearestHazard) nearestHazard = d;
                    continue;
                }
                if (!col.isTrigger && d < nearestSolid)
                {
                    nearestSolid = d;
                    solidCol = col;
                }
            }
            if (solidCol == null || float.IsPositiveInfinity(nearestSolid)) return false;
            if (nearestHazard <= nearestSolid + 0.45f) return false;
            Placeable pl = solidCol.GetComponentInParent<Placeable>();
            if (pl != null && pl.Category == Placeable.PieceCategory.TRAP)
            {
                string pname = ((pl.Name ?? "") + " " + (pl.UsefulName ?? "")).ToLowerInvariant();
                bool safeTopPiece = pname.Contains("seesaw") || pname.Contains("spinning tire") || pname.Contains("hydrant")
                    || pname.Contains("paperairplane") || pname.Contains("trap door");
                if (!safeTopPiece) return false;
            }
            return true;
        }

        /// <summary>
        /// True when stepping off a high platform edge toward a significantly lower destination (e.g. a 5-Block roof
        /// overhanging the Goal Flag or a lower safe platform) has solid non-trap floor directly below and no hazard
        /// blocking the step-off or descent corridor. Prevents the fixed 3.4u cliff-edge gap ray from mistaking a safe
        /// high-to-low drop for an abyss and triggering an endless sky-jump loop.
        /// </summary>
        private bool IsSafeStepDown(Character ch, Vector3 pos, float moveDir, float checkX, float destY)
        {
            if (moveDir == 0f || pos.y <= destY + 1.6f) return false;
            float dropProbe = Mathf.Clamp((pos.y - destY) + 2.5f, 3.4f, 14.0f);
            float probeX = Mathf.Max(1.15f, checkX);
            Vector2 stepOrigin = (Vector2)pos + new Vector2(moveDir * probeX, 0.2f);
            if (!HasSafeNonTrapFloorBelow(ch, stepOrigin, dropProbe)) return false;
            if (HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(moveDir, 0f), 1.6f)) return false;
            if (HasHazardHit(ch, stepOrigin, Vector2.down, dropProbe)) return false;
            return true;
        }

        private static bool IsActiveLethalCollider(Collider2D col)
        {
            if (col == null || PieceGeometry.IsInternalCrushCollider(col)) return false;
            if (col.GetComponentInParent<Projectile>() != null) return true;
            LinearSaw ls = col.GetComponentInParent<LinearSaw>();
            if (ls != null)
            {
                if (ls.sawBlade != null) return col == ls.sawBlade;
                CollisionTag ltag = col.GetComponent<CollisionTag>();
                return ltag != null && (ltag.bitMask & (TagComparer.Tag.Hazard | TagComparer.Tag.Deathpit)) != 0;
            }
            Lighter lt = col.GetComponentInParent<Lighter>();
            if (lt != null)
            {
                return lt.fireHazard != null && col == lt.fireHazard && col.enabled;
            }
            CollisionTag tag = col.GetComponent<CollisionTag>() ?? col.GetComponentInParent<CollisionTag>();
            if (tag != null)
            {
                if ((tag.bitMask & (TagComparer.Tag.Hazard | TagComparer.Tag.Deathpit)) != 0)
                    return true;
                if ((tag.bitMask & TagComparer.Tag.Solid) != 0)
                    return false;
            }
            return IsHazardCollider(col);
        }

        private float MeasureWallHeight(Character ch, Vector3 pos, float moveDir)
        {
            if (moveDir == 0f) return 0f;
            bool lowHit = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.20f), new Vector2(moveDir, 0f), 1.05f)
                || HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.70f), new Vector2(moveDir, 0f), 1.05f)
                || HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 1.15f), new Vector2(moveDir, 0f), 1.05f);
            if (!lowHit) return 0f;
            float maxHitH = 0.20f;
            float[] heights = { 0.20f, 0.70f, 1.15f, 1.65f, 2.25f, 2.85f, 3.45f, 4.05f, 4.65f, 5.15f };
            for (int i = 0; i < heights.Length; i++)
            {
                if (HasSolidHit(ch, (Vector2)pos + new Vector2(0f, heights[i]), new Vector2(moveDir, 0f), 1.10f))
                    maxHitH = heights[i];
                else if (heights[i] > maxHitH + 0.35f)
                    return maxHitH + 0.35f;
            }
            return 5.5f;
        }

        private static float HoldSecForWallHeight(float wallH)
        {
            if (wallH <= 1.65f) return 0.14f;
            if (wallH <= 2.95f) return 0.24f;
            if (wallH <= 4.10f) return 0.34f;
            return 0.42f;
        }

        private bool IsStandingOnIce(Character ch, Vector3 pos)
        {
            int count = Physics2D.RaycastNonAlloc((Vector2)pos + new Vector2(0f, 0.15f), Vector2.down, hitBuffer, 1.2f);
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<Ice>() != null) return true;
                Placeable pl = col.GetComponentInParent<Placeable>();
                if (pl != null && ((pl.Name ?? "").IndexOf("ice", StringComparison.OrdinalIgnoreCase) >= 0))
                    return true;
            }
            return false;
        }

        private static float PredictLandingX(Vector3 pos, Vector2 vel, float targetY, float holdLeftSec)
        {
            float y = pos.y;
            float vy = vel.y;
            float t = 0f;
            const float step = 0.02f;
            while (t < 1.8f)
            {
                float g;
                if (t < holdLeftSec && vy > 3.0f) g = 34.0f;
                else if (vy > 0f) g = 135.0f;
                else g = 64.8f;
                vy = Mathf.Max(-20.0f, vy - g * step);
                float nextY = y + vy * step;
                t += step;
                if (vy <= 0f && nextY <= targetY)
                {
                    float frac = (y - targetY) / Mathf.Max(0.001f, y - nextY);
                    t = (t - step) + Mathf.Clamp01(frac) * step;
                    break;
                }
                y = nextY;
            }
            return pos.x + vel.x * t;
        }

        /// <summary>
        /// High-air descent predicted-spike auto-brake (D09/D17): when descending toward a ground hazard (Barbed Wire /
        /// Spikes) at predLandX while verified safe non-trap floor exists directly before the hazard (and directly
        /// ahead of current pos so we never back into an open abyss), trigger midair air-brake to land short of spikes.
        /// </summary>
        private bool ShouldMidairBrakeForLandingHazard(Character ch, Vector3 pos, Vector2 vel, float moveDir, float floorRefY, float holdLeftSec)
        {
            if (moveDir == 0f || vel.y > 2.0f) return false;
            float fwdSpeed = vel.x * moveDir;
            if (fwdSpeed <= 2.2f) return false;
            float predX = PredictLandingX(pos, vel, floorRefY, holdLeftSec);
            float probeDepth = Mathf.Clamp((pos.y - floorRefY) + 3.0f, 3.0f, 14.0f);
            bool predHitsHazard = HasHazardHit(ch, new Vector2(predX, pos.y + 0.2f), Vector2.down, probeDepth)
                || HasHazardHit(ch, new Vector2(predX - moveDir * 0.45f, pos.y + 0.2f), Vector2.down, probeDepth);
            if (!predHitsHazard) return false;
            bool safeHereOrAhead = HasSafeNonTrapFloorBelow(ch, new Vector2(pos.x, pos.y + 0.2f), probeDepth)
                || HasSafeNonTrapFloorBelow(ch, new Vector2(pos.x + moveDir * 0.75f, pos.y + 0.2f), probeDepth);
            if (!safeHereOrAhead) return false;
            float spanToPred = (predX - pos.x) * moveDir;
            bool safeBeforeHazard = HasSafeNonTrapFloorBelow(ch, new Vector2(predX - moveDir * 1.8f, pos.y + 0.2f), probeDepth)
                || HasSafeNonTrapFloorBelow(ch, new Vector2(pos.x + moveDir * Mathf.Max(0.5f, spanToPred * 0.35f), pos.y + 0.2f), probeDepth);
            return safeBeforeHazard;
        }

        private bool IsWatchZoneSafeForWindow(Character ch, Vector3 pos, RouteSegment seg, float dt)
        {
            float wx = seg.hasWatchX ? seg.watchX : (pos.x + (seg.hazardDir == "left" ? -2.5f : 2.5f));
            float wy = seg.hasWatchY ? seg.watchY : (pos.y + 0.75f);
            float boxMinX = Mathf.Min(pos.x, wx) - 0.80f;
            float boxMaxX = Mathf.Max(pos.x, wx) + 1.20f;
            float boxMinY = Mathf.Min(pos.y, wy) - 1.00f;
            float boxMaxY = Mathf.Max(pos.y, wy) + 2.20f;
            float winSec = Mathf.Clamp(seg.windowSec, 0.25f, 1.50f);
            float invDt = 1f / Mathf.Max(dt, 0.008f);

            Modifiers mods = Modifiers.GetInstance();
            float rotMult = mods != null && mods.RotatorSpeed > 0.05f ? mods.RotatorSpeed : 1f;
            float platMult = mods != null && mods.PlatformMoveSpeed > 0.05f ? mods.PlatformMoveSpeed : 1f;

            Vector2 center = new Vector2(wx, wy);
            int count = Physics2D.OverlapCircleNonAlloc(center, 7.5f, overlapBuffer);
            bool safe = true;

            for (int i = 0; i < count; i++)
            {
                Collider2D col = overlapBuffer[i];
                if (col == null || !col.enabled || !col.gameObject.activeInHierarchy) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                if (PieceGeometry.IsInternalCrushCollider(col)) continue;

                // Periodic flamethrower / flipping spikes lookahead (even while currently OFF / disabled collider!)
                Lighter lt = col.GetComponentInParent<Lighter>();
                if (lt != null && PieceGeometry.TryLighterFlameBounds(lt, out Bounds fb))
                {
                    if (fb.max.x >= boxMinX && fb.min.x <= boxMaxX && fb.max.y >= boxMinY && fb.min.y <= boxMaxY)
                    {
                        bool isOn = LighterOnField?.GetValue(lt) is bool lon && lon;
                        float timer = LighterTimerField?.GetValue(lt) is float ltm ? ltm : 0f;
                        float halfP = lt.interval / platMult;
                        if (isOn || (halfP - timer) < winSec) safe = false;
                    }
                }
                FlippingBlock fblk = col.GetComponentInParent<FlippingBlock>();
                if (fblk != null)
                {
                    Bounds flipB = PieceGeometry.TryWorldBounds(col, out Bounds wb) ? wb : col.bounds;
                    if (flipB.max.x >= boxMinX && flipB.min.x <= boxMaxX && flipB.max.y >= boxMinY && flipB.min.y <= boxMaxY)
                    {
                        bool isSolid = FlipSolidField?.GetValue(fblk) is bool fs ? fs : true;
                        float timer = FlipTimerField?.GetValue(fblk) is float ft ? ft : 0f;
                        float halfP = fblk.Interval / platMult;
                        if (!isSolid || (halfP - timer) < winSec) safe = false;
                    }
                }

                if (!IsActiveLethalCollider(col)) continue;

                Bounds b = col.bounds;
                Vector2 curC = b.center;
                Vector2 ext = new Vector2(Mathf.Min(b.extents.x, 3.0f), Mathf.Min(b.extents.y, 3.0f));
                int id = col.GetInstanceID();
                Vector2 velEst = Vector2.zero;
                if (prevHazardPos.TryGetValue(id, out Vector2 prevC))
                {
                    velEst = (curC - prevC) * invDt;
                }
                else
                {
                    Rigidbody2D hrb = col.attachedRigidbody;
                    if (hrb != null) velEst = hrb.velocity;
                }
                prevHazardPos[id] = curC;

                // Rule A: Currently overlapping watch box
                if (curC.x + ext.x >= boxMinX && curC.x - ext.x <= boxMaxX &&
                    curC.y + ext.y >= boxMinY && curC.y - ext.y <= boxMaxY)
                {
                    safe = false;
                    continue;
                }

                // Rule B: Rotating trap circular-arc lookahead over [0, winSec]
                RotateBlock rblk = col.GetComponentInParent<RotateBlock>();
                if (rblk != null && rblk.RotateSpeed > 1f)
                {
                    Vector2 pivot = rblk.Spinner != null ? (Vector2)rblk.Spinner.position : (Vector2)rblk.transform.position;
                    float signedDegPerSec = (rblk.Clockwise ? -1f : 1f) * rblk.RotateSpeed * rotMult;
                    Vector2 arm = curC - pivot;
                    if (arm.sqrMagnitude > 0.04f)
                    {
                        const int steps = 5;
                        for (int s = 1; s <= steps; s++)
                        {
                            float tFut = winSec * (s / (float)steps);
                            float rad = signedDegPerSec * tFut * Mathf.Deg2Rad;
                            float cos = Mathf.Cos(rad);
                            float sin = Mathf.Sin(rad);
                            Vector2 futC = pivot + new Vector2(arm.x * cos - arm.y * sin, arm.x * sin + arm.y * cos);
                            if (futC.x + ext.x >= boxMinX && futC.x - ext.x <= boxMaxX &&
                                futC.y + ext.y >= boxMinY && futC.y - ext.y <= boxMaxY)
                            {
                                safe = false;
                                break;
                            }
                        }
                        continue;
                    }
                }

                // Rule C: Linear velocity sweep (SwingingAxe blade, LinearSaw, projectiles, moving hazards)
                if (velEst.sqrMagnitude > 0.09f)
                {
                    const int steps = 4;
                    for (int s = 1; s <= steps; s++)
                    {
                        float tFut = winSec * (s / (float)steps);
                        Vector2 futC = curC + velEst * tFut;
                        if (futC.x + ext.x >= boxMinX && futC.x - ext.x <= boxMaxX &&
                            futC.y + ext.y >= boxMinY && futC.y - ext.y <= boxMaxY)
                        {
                            safe = false;
                            break;
                        }
                    }
                }
            }

            if (safe && !seg.hasWatchX && ProbeWaitHazard(ch, pos, seg.hazardDir))
                safe = false;
            return safe;
        }

        private bool IsMovingPlatformInWindow(Character ch, Vector3 pos, RouteSegment seg)
        {
            float wx = seg.hasWatchX ? seg.watchX : (pos.x + 4.5f);
            float wy = seg.hasWatchY ? seg.watchY : pos.y;
            Vector2 center = new Vector2(wx, wy);
            int count = Physics2D.OverlapCircleNonAlloc(center, 3.0f, overlapBuffer);
            for (int i = 0; i < count; i++)
            {
                Collider2D col = overlapBuffer[i];
                if (col == null || col.isTrigger || !col.enabled || !col.gameObject.activeInHierarchy) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (IsHazardCollider(col)) continue;
                bool isMover = col.GetComponentInParent<HorizontalMovingPlatform>() != null
                    || col.GetComponentInParent<MovingPlatform>() != null
                    || col.GetComponentInParent<DancingMovingMultipiecePlatform>() != null
                    || col.GetComponentInParent<FerrisWheel>() != null;
                if (!isMover) continue;
                Bounds b = col.bounds;
                if (b.max.x >= wx - 1.8f && b.min.x <= wx + 1.8f &&
                    b.max.y >= wy - 1.5f && b.max.y <= wy + 2.2f)
                {
                    return true;
                }
            }
            return false;
        }

        private bool HasCannonOrOverhangBlockingWallTop(Character ch, Vector3 pos, float wallDir)
        {
            if (HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.75f), Vector2.up, 2.2f))
                return true;
            Vector2 probeCenter = (Vector2)pos + new Vector2(wallDir * 0.4f, 1.9f);
            int count = Physics2D.OverlapCircleNonAlloc(probeCenter, 1.75f, overlapBuffer);
            for (int i = 0; i < count; i++)
            {
                Collider2D c = overlapBuffer[i];
                if (c == null) continue;
                AnimalCannon cannon = c.GetComponentInParent<AnimalCannon>();
                if (cannon != null)
                {
                    float cy = cannon.transform.position.y;
                    if (cy >= pos.y + 0.5f && cy <= pos.y + 3.4f)
                        return true;
                }
            }
            return false;
        }

        private bool TryMidairWallKickRescue(Character ch, Vector3 pos, Vector2 vel, bool onWall, float moveDir,
            bool hasTargetY, float targetY,
            ref float dir, ref bool sprint, ref bool startJump, ref float holdDuration)
        {
            if (wallKickTimer > 0f)
            {
                dir = wallKickDir;
                sprint = wallKickDir != 0f;
                return true;
            }
            float probeDir = moveDir != 0f ? moveDir : lastDir;
            bool wallRight = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.55f), Vector2.right, 0.62f);
            bool wallLeft = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.55f), Vector2.left, 0.62f);
            bool wallAhead = probeDir > 0f ? wallRight : wallLeft;
            bool anyWall = wallRight || wallLeft;
            bool overAbyss = !HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), 3.0f);
            // Wait 1 physics tick pressed into the wall if close (ahead OR back-wall over abyss) so UCH locks onWall=true cleanly!
            if (!onWall && (wallAhead || (anyWall && overAbyss)) && Mathf.Abs(vel.x) < 1.2f && vel.y < 1.5f)
            {
                dir = wallRight && !wallLeft ? 1f : (wallLeft && !wallRight ? -1f : probeDir);
                sprint = true;
                return true;
            }
            bool earlyClimbKick = onWall && hasTargetY && pos.y < targetY - 0.5f && vel.y < 2.0f;
            bool needClimb = !hasTargetY || pos.y < targetY + 0.6f || overAbyss;
            bool fallKick = onWall && needClimb && vel.y <= 0.5f;
            bool pitBackWallKick = onWall && overAbyss && vel.y <= 1.0f;
            if ((earlyClimbKick || fallKick || pitBackWallKick) && wallClimbCooldown <= 0f)
            {
                if (jumpHeld)
                {
                    // Release jump for 1 tick so UCH sees a clean wall-kick rising edge on the next frame
                    jumpHeld = false;
                    jumpHoldLeft = 0f;
                    dir = 0f;
                    sprint = false;
                    return true;
                }
                float activeWallDir = wallRight && !wallLeft ? 1f : (wallLeft && !wallRight ? -1f : (probeDir != 0f ? Mathf.Sign(probeDir) : 1f));
                if (!hasWallLoopAnchor || Mathf.Abs(pos.x - wallLoopAnchorX) > 3.5f)
                {
                    wallLoopAnchorX = pos.x;
                    wallLoopMaxY = pos.y;
                    wallLoopStallKicks = 0;
                    hasWallLoopAnchor = true;
                }
                else if (pos.y > wallLoopMaxY + 0.55f)
                {
                    wallLoopMaxY = pos.y;
                    wallLoopStallKicks = 0;
                }
                else
                {
                    wallLoopStallKicks++;
                }
                bool cannonOrOverhangTop = HasCannonOrOverhangBlockingWallTop(ch, pos, activeWallDir);
                bool needEscapeKick = (cannonOrOverhangTop && wallLoopStallKicks >= 1) || wallLoopStallKicks >= 4;
                if (needEscapeKick)
                {
                    // Wide outward escape kick to clear roof-corner Cannon / overhang instead of looping 38s (D05/D06)
                    startJump = true;
                    holdDuration = 0.42f;
                    wallClimbCooldown = 0.24f;
                    wallKickDir = -activeWallDir;
                    wallKickTimer = 0.18f;
                    dir = wallKickDir;
                    sprint = true;
                    wallLoopStallKicks = 0;
                    segRescueKicks++;
                    segWallSlideElapsed = 0f;
                    return true;
                }
                // Pro UCH single-wall climb (verified against Character.fullUpdate IL):
                // 1) sprint=false cuts horizontal wall push from 12.8 -> 8.0 u/s with ZERO loss of vertical WallJumpVerticalPush!
                // 2) dir=0f for 0.04s keeps right/left==0 on the wall-jump tick so airInertiaModifier stays 0.0f (no return drag!),
                //    allowing immediate full-sprint return right back over the ledge (+3.0u+ net climb per kick)!
                startJump = true;
                holdDuration = 0.40f;
                wallClimbCooldown = 0.22f;
                wallKickDir = 0f;
                wallKickTimer = 0.04f;
                dir = 0f;
                sprint = false;
                segRescueKicks++;
                segWallSlideElapsed = 0f;
                return true;
            }
            return false;
        }

        private bool TickSegmentExecutor(Character ch, Vector3 pos, Vector2 vel, bool onGround, bool onWall, Vector3 goalPos, float dt)
        {
            RouteSegment seg = segments[segIndex];
            segLastOp = seg.op;
            if (segIndex + 1 > segMaxReached) segMaxReached = segIndex + 1;
            segElapsed += dt;

            float dir = 0f;
            bool sprint = seg.sprint;
            bool crouch = false;
            bool startJump = false;
            float holdDuration = seg.holdSec;
            bool hazardOverhead = HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.7f), Vector2.up, 2.0f);

            if (!onGround || Mathf.Abs(vel.x) >= 0.40f)
                segWallStuckFrames = 0;

            if (seg.op == "run_to")
            {
                float dx = seg.targetX - pos.x;
                bool yOk = !seg.hasTargetY || Mathf.Abs(pos.y - seg.targetY) <= 2.4f;
                if (Mathf.Abs(dx) <= 0.65f && yOk)
                {
                    AdvanceSegment();
                    if (segIndex >= segments.Length) return false;
                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                }
                // Anti-statue-freeze when horizontally at targetX but vertically off targetY
                if (Mathf.Abs(dx) <= 0.65f && !yOk)
                {
                    if (segIndex == segments.Length - 1 && onGround
                        && Mathf.Abs(pos.x - goalPos.x) <= 12.0f && Mathf.Abs(pos.y - goalPos.y) <= 2.8f)
                    {
                        AdvanceSegment();
                        if (segIndex >= segments.Length) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }
                    if (onGround && seg.hasTargetY && seg.targetY > pos.y + 1.2f
                        && !HasSolidCeilingAbove(ch, pos, lastDir, 2.1f) && !jumpHeld && jumpCooldown <= 0f && segWallJumps < 2)
                    {
                        segWallJumps++;
                        startJump = true;
                        holdDuration = hazardOverhead ? 0.14f : HoldSecForWallHeight(seg.targetY - pos.y);
                    }
                    else if (stuckTimer > 0.35f)
                    {
                        if (!TryResyncOrFallback(pos, "run_to_timeout")) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }
                }
                if (segElapsed > 2.6f || stuckTimer > 0.95f)
                {
                    if (!TryResyncOrFallback(pos, "run_to_timeout")) return false;
                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                }
                dir = Mathf.Abs(dx) > 0.15f ? Mathf.Sign(dx) : 0f;
                if (dir != 0f) lastDir = dir;

                // Keep sprint momentum through takeoff so run_to NEVER starves next jump_at speed!
                bool nextIsSameDirFlow = false;
                bool bigJumpNext = false;
                if (segIndex + 1 < segments.Length)
                {
                    RouteSegment ns = segments[segIndex + 1];
                    if (ns.op == "jump_at")
                    {
                        float nd = ns.hasDir ? Mathf.Sign(ns.dir)
                            : (ns.hasLandX && Mathf.Abs(ns.landX - ns.takeoffX) > 0.2f ? Mathf.Sign(ns.landX - ns.takeoffX) : 1f);
                        nextIsSameDirFlow = dir == 0f || nd * dir > 0f;
                        bigJumpNext = ns.hasLandX && Mathf.Abs(ns.landX - ns.takeoffX) > 6.5f;
                    }
                    else if (ns.op == "run_to")
                    {
                        nextIsSameDirFlow = dir == 0f || (ns.targetX - pos.x) * dir > 0f;
                    }
                }
                sprint = (seg.sprint || bigJumpNext) && (Mathf.Abs(dx) > 1.0f || bigJumpNext || nextIsSameDirFlow);

                // Optional crouch-crawl / ice crouch-slide during run_to
                if (seg.crouch && onGround)
                {
                    bool lowOver = HasSolidCeilingAbove(ch, pos, dir, 1.45f)
                        || HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 1.15f), new Vector2(dir != 0f ? dir : lastDir, 0f), 2.4f)
                        || HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.95f), Vector2.up, 1.25f);
                    bool onIce = IsStandingOnIce(ch, pos);
                    if (lowOver || onIce || (Mathf.Abs(vel.x) > 3.5f && Mathf.Abs(dx) <= 2.2f))
                    {
                        crouch = true;
                        sprint = onIce;
                    }
                }

                if (onGround && dir != 0f && !crouch && Mathf.Abs(vel.x) < 0.35f)
                    segWallStuckFrames++;

                // Fly-by-Wire Guardrail #3: Midair wall-kick rescue if knocked airborne during run_to
                if (!onGround && TryMidairWallKickRescue(ch, pos, vel, onWall, dir, seg.hasTargetY, seg.targetY, ref dir, ref sprint, ref startJump, ref holdDuration))
                {
                    // wall-kick rescue active
                }
                else if (!onGround && dir != 0f)
                {
                    float estFloorY = seg.hasTargetY ? seg.targetY : goalPos.y;
                    if (ShouldMidairBrakeForLandingHazard(ch, pos, vel, dir, estFloorY, jumpHeld ? Mathf.Max(0f, jumpHoldLeft) : 0f))
                    {
                        float fwdSpd = vel.x * dir;
                        dir = -dir;
                        sprint = fwdSpd > 5.0f;
                    }
                    else if (!HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), 4.5f)
                        && dir * vel.x < 0f && Mathf.Abs(vel.x) > 1.0f)
                    {
                        // Never reverse horizontal chasm-crossing momentum over open abyss after a midair resync
                        dir = Mathf.Sign(vel.x);
                        sprint = true;
                    }
                }
                // Fly-by-Wire Guardrails #1 (Unconditional Cliff-Edge), #2 (3-Ray Hazard Reflex) & Anti-Wall-Stuck Auto-Vault during run_to
                else if (onGround && !crouch && !jumpHeld && jumpCooldown <= 0f && dir != 0f)
                {
                    bool lowWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(dir, 0f), 0.95f);
                    bool midWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.70f), new Vector2(dir, 0f), 0.95f);
                    bool wallAhead = lowWall || midWall;
                    bool highWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 1.65f), new Vector2(dir, 0f), 1.2f);
                    bool ceilingBlocked = HasSolidCeilingAbove(ch, pos, dir, 2.1f);
                    bool gap = IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(dir * 0.95f, 0.2f), 3.4f);
                    bool hazardAhead = HasForwardHazard3Ray(ch, pos, dir, 1.85f);
                    bool nextIsJump = segIndex + 1 < segments.Length && segments[segIndex + 1].op == "jump_at";
                    bool allowStepDown = !nextIsJump && (seg.hasTargetY || segIndex == segments.Length - 1 || Mathf.Abs(pos.x - goalPos.x) <= 8.0f);
                    float stepDestY = seg.hasTargetY ? seg.targetY : goalPos.y;
                    float stepDestX = seg.hasTargetY ? seg.targetX : goalPos.x;
                    if (gap && allowStepDown && IsSafeStepDown(ch, pos, dir, 0.95f, stepDestY))
                    {
                        gap = false;
                        if (Mathf.Abs(stepDestX - pos.x) <= 3.2f) sprint = false;
                    }

                    if (gap || hazardAhead)
                    {
                        // Smooth handoff: NEVER let run_to fire a wild unguided 0.36s reflex jump when the next segment is
                        // already a planned same-direction jump_at within 3.0u! Hand off cleanly so planned jumpPower & landX execute.
                        if (segIndex + 1 < segments.Length && segments[segIndex + 1].op == "jump_at")
                        {
                            RouteSegment nextSeg = segments[segIndex + 1];
                            float nextDir = nextSeg.hasDir ? Mathf.Sign(nextSeg.dir)
                                : (nextSeg.hasLandX && Mathf.Abs(nextSeg.landX - nextSeg.takeoffX) > 0.2f ? Mathf.Sign(nextSeg.landX - nextSeg.takeoffX) : 1f);
                            if (nextDir * dir > 0f && Mathf.Abs(pos.x - nextSeg.takeoffX) <= 3.0f)
                            {
                                AdvanceSegment();
                                return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                            }
                        }
                        startJump = true;
                        sprint = true;
                        holdDuration = hazardOverhead ? (gap ? 0.14f : 0.11f) : (gap ? 0.38f : 0.36f);
                    }
                    else if (wallAhead || highWall || segWallStuckFrames >= 10)
                    {
                        float wallH = MeasureWallHeight(ch, pos, dir);
                        if (wallH > 0.05f && wallH <= 5.05f && !ceilingBlocked && segWallJumps < 3)
                        {
                            segWallJumps++;
                            segWallStuckFrames = 0;
                            startJump = true;
                            sprint = true;
                            holdDuration = hazardOverhead ? Mathf.Min(0.14f, HoldSecForWallHeight(wallH)) : HoldSecForWallHeight(wallH);
                        }
                        else if (wallH > 5.05f && !ceilingBlocked && seg.hasTargetY && seg.targetY > pos.y + 1.0f && segWallJumps < 1)
                        {
                            // Launch toward tall climbable wall so Guardrail #3 wall-kick rescue can climb smoothly
                            segWallJumps++;
                            segWallStuckFrames = 0;
                            startJump = true;
                            sprint = true;
                            holdDuration = hazardOverhead ? 0.14f : 0.42f;
                        }
                        else if (segWallStuckFrames >= 14 || stuckTimer > 0.35f || (ceilingBlocked && stuckTimer > 0.20f) || segWallJumps >= 3)
                        {
                            if (!TryResyncOrFallback(pos, "run_to_blocked")) return false;
                            return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                        }
                    }
                }
            }
            else if (seg.op == "jump_at")
            {
                float jdir = seg.hasDir ? Mathf.Sign(seg.dir)
                    : (seg.hasLandX && Mathf.Abs(seg.landX - seg.takeoffX) > 0.2f ? Mathf.Sign(seg.landX - seg.takeoffX) : 1f);
                if (jdir == 0f) jdir = 1f;
                bool isBigSpan = seg.hasLandX && Mathf.Abs(seg.landX - seg.takeoffX) > 6.5f;

                if (!segJumpLaunched)
                {
                    if (segElapsed > 2.6f || stuckTimer > 0.95f)
                    {
                        if (!TryResyncOrFallback(pos, "jump_at_approach_timeout")) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }
                    float dxTo = seg.takeoffX - pos.x;
                    float pastAlong = (pos.x - seg.takeoffX) * jdir;
                    // Anti-hyperactivity: if we already landed at/past this jump's target landX (e.g. already on RightBuilding!),
                    // advance immediately instead of turning backward toward a stale takeoffX and jumping off the cliff!
                    bool alreadyAtOrPastLand = onGround && seg.hasLandX
                        && ((pos.x - seg.landX) * jdir >= -0.75f)
                        && (!seg.hasLandY || Mathf.Abs(pos.y - seg.landY) <= 2.6f);
                    if (alreadyAtOrPastLand)
                    {
                        AdvanceSegment();
                        if (segIndex >= segments.Length) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }
                    bool gapForward = onGround && IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(jdir * 0.95f, 0.2f), 3.4f);
                    bool gapBehind = onGround && IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(-jdir * 0.95f, 0.2f), 3.4f);
                    bool hazardForward = onGround && HasForwardHazard3Ray(ch, pos, jdir, 1.85f);

                    // Calm pre-jump runup step-back ONLY after stationary wait_safe/crouch right against a cliff with a huge >=8.5u gap!
                    if (segRunupBackTimer > 0f)
                    {
                        segRunupBackTimer -= dt;
                        bool wallBehind = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.45f), new Vector2(-jdir, 0f), 0.95f);
                        bool levelFloorBehind = HasSafeSolidBelow(ch, (Vector2)pos + new Vector2(-jdir * 0.85f, 0.2f), 1.05f);
                        if (!onGround || gapBehind || wallBehind || !levelFloorBehind)
                        {
                            segRunupBackTimer = 0f;
                        }
                        else
                        {
                            dir = -jdir;
                            sprint = false;
                            ApplyControls(ch, dir, sprint, false, false);
                            return true;
                        }
                    }

                    // Committed step-out from under low overhang (prevents 60Hz ping-pong at +/-0.55u window edge!)
                    if (segCeilStepOutTimer > 0f)
                    {
                        segCeilStepOutTimer -= dt;
                        if (!onGround || gapBehind || !HasSolidCeilingAbove(ch, pos, jdir, 2.1f))
                        {
                            segCeilStepOutTimer = 0f;
                        }
                        else
                        {
                            dir = -jdir;
                            sprint = false;
                            ApplyControls(ch, dir, sprint, false, false);
                            return true;
                        }
                    }

                    // Fly-by-Wire Guardrail #1 + Anti-Hyperactivity:
                    // Once past takeoffX (pastAlong > 0) on the same platform, launch smoothly forward instead of turning backward!
                    bool mustJumpEdge = gapForward && (Mathf.Abs(dxTo) <= 1.45f || dxTo * jdir > 0f || pastAlong > 0f);
                    bool mustJumpHazard = hazardForward && (Mathf.Abs(dxTo) <= 3.0f || pastAlong > 0f);
                    bool inTakeoffWindow = Mathf.Abs(dxTo) <= 0.55f
                        || (pastAlong > 0f && pastAlong <= 3.5f)
                        || mustJumpEdge
                        || mustJumpHazard
                        || (gapBehind && pastAlong > 0f && pastAlong <= 4.0f);

                    float plannedSpan = seg.hasLandX ? Mathf.Abs(seg.landX - seg.takeoffX) : 0f;
                    bool needsSprintRunup = segJustFinishedWait && onGround && inTakeoffWindow && !segDidRunupBackstep
                        && gapForward && (seg.sprint || isBigSpan) && plannedSpan >= 8.5f
                        && (vel.x * jdir < 3.5f) && !gapBehind && !mustJumpHazard
                        && !HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.45f), new Vector2(-jdir, 0f), 1.6f)
                        && HasSafeSolidBelow(ch, (Vector2)pos + new Vector2(-jdir * 0.85f, 0.2f), 1.05f)
                        && HasSafeSolidBelow(ch, (Vector2)pos + new Vector2(-jdir * 1.6f, 0.2f), 1.05f);
                    if (needsSprintRunup)
                    {
                        segDidRunupBackstep = true;
                        segRunupBackTimer = 0.26f;
                        dir = -jdir;
                        sprint = false;
                        ApplyControls(ch, dir, sprint, false, false);
                        return true;
                    }

                    if (!onGround && pastAlong > 0f && !HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), 4.0f))
                    {
                        // Already airborne past takeoffX over open chasm (e.g. midair segment handoff/resync):
                        // engage airborne landX steering & full forward commitment immediately instead of stalling pre-launch!
                        segJumpLaunched = true;
                        segLeftGround = true;
                        segTakeoffY = pos.y;
                        hasSegTakeoffY = true;
                        segElapsed = 0f;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }

                    if (inTakeoffWindow)
                    {
                        dir = jdir;
                        sprint = seg.sprint || isBigSpan || mustJumpEdge;
                        if (onGround)
                        {
                            // Fly-by-Wire Guardrail #5: Ceiling / overhang head-bonk protection.
                            // Distinguish true overhanging ceilings from flush-lip ceilings (open sky just past takeoff lip!):
                            // never backstep deeper under a flush ceiling or chop wantHold to 0.12s when launching into open sky!
                            float ceilProbe = 2.1f;
                            float ceilClearance = MeasureCeilingClearance(ch, pos, jdir, ceilProbe);
                            bool ceilingAbove = ceilClearance <= ceilProbe;

                            if (ceilingAbove)
                            {
                                Vector2 ceilUpOrigin = (Vector2)pos + new Vector2(0f, 0.75f);
                                float straightUp = RaycastSolidDistance(ch, ceilUpOrigin, Vector2.up, ceilProbe);
                                float fwdClearClose = RaycastSolidDistance(ch, ceilUpOrigin + new Vector2(jdir * 0.55f, 0f), Vector2.up, 3.8f);
                                float fwdClearLip = RaycastSolidDistance(ch, ceilUpOrigin + new Vector2(jdir * 1.15f, 0f), Vector2.up, 3.8f);
                                bool skyOpenClose = fwdClearClose > 3.8f;
                                bool skyOpenNearLip = fwdClearLip > 3.8f;
                                bool headroomOkForLip = straightUp >= 1.05f;
                                if (headroomOkForLip && (skyOpenClose || skyOpenNearLip))
                                {
                                    bool hasLipRunway = HasSafeSolidBelow(ch, (Vector2)pos + new Vector2(jdir * 0.30f, 0.2f), 1.05f);
                                    bool blockedAheadLip = hazardForward || HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.45f), new Vector2(jdir, 0f), 0.95f);
                                    if (hasLipRunway && !blockedAheadLip && (!skyOpenClose || (vel.x * jdir < 6.0f && segElapsed < 0.8f)))
                                    {
                                        // Sprint cleanly out to the lip before jumping into open sky (never step backward under ceiling!)
                                        dir = jdir;
                                        sprint = true;
                                        ApplyControls(ch, dir, sprint, false, false);
                                        return true;
                                    }
                                    if (skyOpenClose)
                                    {
                                        // At the flush lip with open sky <= 0.55u ahead: clear ceiling clamp & preserve full wantHold!
                                        ceilingAbove = false;
                                    }
                                }
                            }

                            bool deliberateShortOrMid = seg.jumpPower == "short" || seg.jumpPower == "medium"
                                || (seg.hasExplicitHold && seg.holdSec < 0.28f && !isBigSpan);
                            float wantHold = Mathf.Clamp(
                                (mustJumpEdge && !ceilingAbove) ? Mathf.Max(seg.holdSec, 0.36f) : seg.holdSec,
                                0.06f, 0.48f);
                            if (deliberateShortOrMid && !(mustJumpEdge && isBigSpan))
                                wantHold = Mathf.Clamp(seg.holdSec, 0.06f, 0.48f);
                            if (hazardOverhead && !mustJumpEdge) wantHold = Mathf.Min(wantHold, 0.12f);

                            if (ceilingAbove)
                            {
                                bool wantsUpperClimb = seg.hasLandY && seg.landY > pos.y + 1.5f;
                                bool veryTightCeiling = ceilClearance < 1.80f;
                                bool needsWideHighArc = isBigSpan || seg.holdSec >= 0.30f;
                                if (wantsUpperClimb && !gapBehind && segElapsed < 1.2f && segCeilStepOuts < 2)
                                {
                                    // Commit to stepping cleanly out from under the overhang before jumping up onto it (capped at 2 step-outs)
                                    segCeilStepOuts++;
                                    segCeilStepOutTimer = 0.26f;
                                    dir = -jdir;
                                    sprint = false;
                                }
                                else if (mustJumpEdge && veryTightCeiling && needsWideHighArc && !gapBehind)
                                {
                                    // True low-clearance pinch (<1.80u headroom) right over a wide pit cannot safely skim:
                                    // hand off cleanly to reactive recovery while still grounded.
                                    if (!TryResyncOrFallback(pos, "jump_at_ceiling_over_gap")) return false;
                                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                                }
                                else if (wantsUpperClimb)
                                {
                                    if (!TryResyncOrFallback(pos, "jump_at_ceiling_blocked")) return false;
                                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                                }
                                else
                                {
                                    // Controlled low-arc sprint pass under overhang: cap holdSec by measured headroom so we skim cleanly across!
                                    float maxSafeHold = veryTightCeiling ? 0.12f : 0.18f;
                                    wantHold = Mathf.Clamp(Mathf.Min(wantHold, maxSafeHold), 0.06f, maxSafeHold);
                                    if (jumpHeld)
                                    {
                                        jumpHeld = false;
                                        jumpHoldLeft = 0f;
                                    }
                                    else
                                    {
                                        startJump = true;
                                        holdDuration = wantHold;
                                        segJumpLaunched = true;
                                        segLeftGround = false;
                                        segTakeoffY = pos.y;
                                        hasSegTakeoffY = true;
                                        segElapsed = 0f;
                                    }
                                }
                            }
                            else if (jumpHeld)
                            {
                                // Release jump for 1 tick so UCH sees a clean rising edge
                                jumpHeld = false;
                                jumpHoldLeft = 0f;
                            }
                            else
                            {
                                startJump = true;
                                holdDuration = wantHold;
                                segJumpLaunched = true;
                                segLeftGround = false;
                                segTakeoffY = pos.y;
                                hasSegTakeoffY = true;
                                segElapsed = 0f;
                            }
                        }
                    }
                    else
                    {
                        // Anti-hyperactivity: NEVER turn around backward when already past takeoffX (pastAlong > 0)!
                        // Flow smoothly forward in jdir right to the platform edge/hazard and launch cleanly!
                        dir = pastAlong > 0f ? jdir : Mathf.Sign(dxTo);
                        lastDir = dir;
                        // Walk carefully if stepping backwards toward takeoffX; NEVER starve forward sprint right before takeoff!
                        bool steppingBack = dir * jdir < 0f;
                        sprint = (seg.sprint || isBigSpan) && !steppingBack;
                        if (!onGround && steppingBack && vel.x * jdir > 1.0f
                            && !HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), 4.5f))
                        {
                            dir = jdir;
                            sprint = true;
                        }

                        if (onGround && dir != 0f && Mathf.Abs(vel.x) < 0.35f)
                            segWallStuckFrames++;

                        // Guardrail #1 (never step backwards off a rear cliff while adjusting to takeoffX)
                        if (onGround && steppingBack && IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(dir * 0.95f, 0.2f), 3.4f))
                        {
                            dir = jdir;
                            sprint = true;
                            if (!jumpHeld)
                            {
                                startJump = true;
                                holdDuration = Mathf.Clamp(Mathf.Max(seg.holdSec, 0.34f), 0.12f, 0.46f);
                                segJumpLaunched = true;
                                segLeftGround = false;
                                segTakeoffY = pos.y;
                                hasSegTakeoffY = true;
                                segElapsed = 0f;
                            }
                        }
                        // Handle hazards & walls while approaching takeoffX (Anti-Wall-Stuck Auto-Vault!)
                        else if (onGround && dir != 0f)
                        {
                            bool lowWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(dir, 0f), 0.95f);
                            bool midWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.70f), new Vector2(dir, 0f), 0.95f);
                            bool highWall = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 1.65f), new Vector2(dir, 0f), 1.15f);
                            bool ceilingBlocked = HasSolidCeilingAbove(ch, pos, dir, 2.1f);
                            bool hazardAhead = HasForwardHazard3Ray(ch, pos, dir, 1.85f);
                            bool gapAheadMove = IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(dir * 0.95f, 0.2f), 3.4f);

                            // Guardrail #1 & #2 during approach: if near planned takeoffX in jdir, launch THE PLANNED jump_at
                            // (preserving planned jumpPower & landX tracking) instead of hijacking with an unguided 0.36s hop!
                            if ((gapAheadMove || hazardAhead) && !jumpHeld && jumpCooldown <= 0f)
                            {
                                startJump = true;
                                sprint = seg.sprint || isBigSpan || gapAheadMove;
                                if (dir * jdir > 0f && Mathf.Abs(dxTo) <= 3.2f)
                                {
                                    holdDuration = hazardOverhead ? Mathf.Min(0.12f, seg.holdSec) : Mathf.Clamp(seg.holdSec, 0.06f, 0.48f);
                                    segJumpLaunched = true;
                                    segLeftGround = false;
                                    segTakeoffY = pos.y;
                                    hasSegTakeoffY = true;
                                    segElapsed = 0f;
                                }
                                else
                                {
                                    holdDuration = hazardOverhead ? 0.11f : 0.36f;
                                }
                            }
                            else if ((lowWall || midWall || highWall || segWallStuckFrames >= 10) && !hazardAhead && !jumpHeld && jumpCooldown <= 0f)
                            {
                                float wallH = MeasureWallHeight(ch, pos, dir);
                                if (wallH > 0.05f && wallH <= 5.05f && !ceilingBlocked && segWallJumps < 3)
                                {
                                    segWallJumps++;
                                    segWallStuckFrames = 0;
                                    startJump = true;
                                    sprint = true;
                                    holdDuration = hazardOverhead ? Mathf.Min(0.14f, HoldSecForWallHeight(wallH)) : HoldSecForWallHeight(wallH);
                                }
                                else if (wallH > 5.05f && !ceilingBlocked && seg.hasLandY && seg.landY > pos.y + 1.0f && segWallJumps < 1)
                                {
                                    segWallJumps++;
                                    segWallStuckFrames = 0;
                                    startJump = true;
                                    sprint = true;
                                    holdDuration = hazardOverhead ? 0.14f : 0.42f;
                                }
                                else if (segWallStuckFrames >= 14 || stuckTimer > 0.35f || (ceilingBlocked && stuckTimer > 0.20f) || segWallJumps >= 3)
                                {
                                    if (!TryResyncOrFallback(pos, "jump_at_approach_blocked")) return false;
                                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                                }
                            }
                        }
                    }
                }
                else
                {
                    if (!onGround) segLeftGround = true;

                    // If jump input rising-edge was swallowed while still grounded, re-arm once instead of stalling.
                    if (!segLeftGround && onGround && segElapsed > 0.22f)
                    {
                        if (segLaunchRetries < 1)
                        {
                            segLaunchRetries++;
                            segJumpLaunched = false;
                            segElapsed = 0f;
                            jumpHeld = false;
                            jumpHoldLeft = 0f;
                            ApplyControls(ch, jdir, seg.sprint || isBigSpan, false, false);
                            return true;
                        }
                        if (!TryResyncOrFallback(pos, "jump_at_no_liftoff")) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }

                    bool landed = segLeftGround && onGround;
                    // If we bonked an overhang and landed well below the intended landY shelf, hand off cleanly!
                    if (landed && seg.hasLandY && pos.y < seg.landY - 2.6f)
                    {
                        jumpHeld = false;
                        jumpHoldLeft = 0f;
                        if (!TryResyncOrFallback(pos, "jump_at_missed_landing")) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }
                    bool nearLandShelf = seg.hasLandX && seg.hasLandY
                        && Mathf.Abs(pos.x - seg.landX) <= 1.20f
                        && pos.y >= seg.landY - 0.65f && pos.y <= seg.landY + 0.95f
                        && vel.y <= 0.4f
                        && (onGround || (segLeftGround && vel.y >= -6.0f && HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), 1.35f)));
                    bool passedLandOnGround = onGround && seg.hasLandX
                        && ((pos.x - seg.landX) * jdir >= -0.45f)
                        && (!seg.hasLandY || Mathf.Abs(pos.y - seg.landY) <= 2.6f);
                    bool wallHandoff = segLeftGround && onWall && segIndex + 1 < segments.Length
                        && segments[segIndex + 1].op == "wall_jump";

                    if (landed || nearLandShelf || passedLandOnGround || wallHandoff)
                    {
                        jumpHeld = false;
                        jumpHoldLeft = 0f;
                        AdvanceSegment();
                        if (segIndex >= segments.Length) return false;
                        return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                    }

                    // Fly-by-Wire Guardrail #3 (Instant Midair Wall-Kick Rescue) & #6 (Earlier fallback before irrecoverable drop)
                    if (segLeftGround && !onGround)
                    {
                        int kicksBefore = segRescueKicks;
                        bool rescuedByWallKick = TryMidairWallKickRescue(ch, pos, vel, onWall, jdir, seg.hasLandY, seg.landY, ref dir, ref sprint, ref startJump, ref holdDuration);
                        if (rescuedByWallKick)
                        {
                            if (segRescueKicks > kicksBefore)
                            {
                                bool noGain = hasSegLastRescueY && pos.y <= segLastRescueY + 0.40f;
                                segLastRescueY = pos.y;
                                hasSegLastRescueY = true;
                                if ((segRescueKicks >= 2 && noGain) || segRescueKicks >= 7)
                                {
                                    if (!TryResyncOrFallback(pos, "jump_at_wall_rescue_handoff")) return false;
                                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                                }
                            }
                        }
                        else
                        {
                            if (seg.hasLandY && onWall && wallClimbCooldown <= 0f && !jumpHeld && pos.y < seg.landY - 0.5f && vel.y < -0.8f)
                            {
                                segWallSlideElapsed += dt;
                                if (segWallSlideElapsed > 0.65f)
                                {
                                    if (!TryResyncOrFallback(pos, "jump_at_wall_slide")) return false;
                                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                                }
                            }
                            else
                            {
                                segWallSlideElapsed = 0f;
                            }
                            float refY = hasSegTakeoffY ? Mathf.Min(seg.landY, segTakeoffY) : seg.landY;
                            bool climbingWallAhead = segRescueKicks > 0
                                && pos.y > refY - 14.0f
                                && (HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.55f), new Vector2(jdir, 0f), 2.2f)
                                    || HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.55f), new Vector2(-jdir, 0f), 2.2f));
                            if (!climbingWallAhead && seg.hasLandY && segElapsed > 0.55f && vel.y < -3.2f && pos.y < refY - 2.2f)
                            {
                                if (!TryResyncOrFallback(pos, "jump_at_missed_landing")) return false;
                                return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                            }

                            if (segElapsed > (climbingWallAhead ? 5.2f : 2.4f))
                            {
                                if (!TryResyncOrFallback(pos, "jump_at_air_timeout")) return false;
                                return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                            }

                            // Fly-by-Wire Guardrail #4 + Pinpoint Air Steering (landX +/- 0.25u):
                            // NEVER brake during initial ascent or while still over the takeoff ledge or open pit!
                            // Only trim overshoot once past takeoff ledge, near/past apex (vel.y <= 3.0), and safely over landing ground!
                            if (seg.hasLandX)
                            {
                                float targetLandY = seg.hasLandY ? seg.landY : (hasSegTakeoffY ? segTakeoffY : pos.y - 1.0f);
                                float holdLeft = jumpHeld ? Mathf.Max(0f, jumpHoldLeft) : 0f;
                                float predLandX = PredictLandingX(pos, vel, targetLandY, holdLeft);
                                float errAlong = (seg.landX - predLandX) * jdir;
                                float jumpSpan = Mathf.Abs(seg.landX - seg.takeoffX);
                                float distFromTakeoff = (pos.x - seg.takeoffX) * jdir;
                                float alongFromLand = (pos.x - seg.landX) * jdir;
                                float dropToLandY = pos.y - targetLandY;
                                float floorProbeDist = Mathf.Clamp(Mathf.Max(2.8f, dropToLandY + 2.2f), 2.8f, 14.0f);
                                bool clearedTakeoffLedge = distFromTakeoff >= Mathf.Min(2.2f, jumpSpan * 0.45f);
                                bool nearLandZone = alongFromLand >= -1.6f;
                                bool pastLandCenter = alongFromLand > 0.15f;
                                bool safeFloorBelow = HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(0f, 0.1f), floorProbeDist);
                                bool safeBackBelow = HasSafeNonTrapFloorBelow(ch, (Vector2)pos + new Vector2(-jdir * 0.45f, 0.1f), floorProbeDist);
                                bool safeAtLand = HasSafeNonTrapFloorBelow(ch, new Vector2(seg.landX, targetLandY + 0.6f), 2.2f);
                                bool safeLandLeft = HasSafeNonTrapFloorBelow(ch, new Vector2(seg.landX - 0.65f, targetLandY + 0.6f), 2.2f);
                                bool safeLandRight = HasSafeNonTrapFloorBelow(ch, new Vector2(seg.landX + 0.65f, targetLandY + 0.6f), 2.2f);
                                bool narrowLandPad = !(safeLandLeft && safeLandRight);
                                bool predSafe = HasSafeNonTrapFloorBelow(ch, new Vector2(predLandX, targetLandY + 0.6f), 2.2f);
                                bool highDropApproach = nearLandZone && safeAtLand && dropToLandY > 2.0f;
                                bool pastPit = clearedTakeoffLedge && (safeFloorBelow || highDropApproach || ((alongFromLand >= -0.45f) && safeAtLand));
                                float fwdSpeed = vel.x * jdir;

                                if (clearedTakeoffLedge && ShouldMidairBrakeForLandingHazard(ch, pos, vel, jdir, targetLandY, holdLeft))
                                {
                                    // High-air predicted-spike auto-brake (D09): land safely before roof BarbedWire/Spikes
                                    dir = -jdir;
                                    sprint = fwdSpeed > 5.0f;
                                }
                                else if (!pastPit || vel.y > 3.0f)
                                {
                                    // Still ascending or crossing pit: full forward commitment!
                                    dir = jdir;
                                    sprint = seg.sprint || isBigSpan;
                                }
                                else if (errAlong > 0.25f)
                                {
                                    dir = jdir;
                                    sprint = seg.sprint || isBigSpan || errAlong > 1.2f;
                                }
                                else if (errAlong < -0.25f)
                                {
                                    // Critically-damped overshoot control:
                                    // 1) Past landX (> +0.15u) over verified safe landing -> clamped pull-back (never full-sprint off rear edge!)
                                    if (pastLandCenter && safeAtLand)
                                    {
                                        float maxPullSpeed = Mathf.Clamp(alongFromLand * 2.2f, 1.8f, 3.5f);
                                        if (narrowLandPad) maxPullSpeed = Mathf.Min(maxPullSpeed, 0.9f);
                                        if (fwdSpeed > -maxPullSpeed)
                                        {
                                            dir = -jdir;
                                            sprint = !narrowLandPad && fwdSpeed > 4.0f;
                                        }
                                        else
                                        {
                                            dir = 0f;
                                            sprint = false;
                                        }
                                    }
                                    // 2) Before/at landX (alongFromLand <= 0.15u): NEVER brake vx negative (no backing off front cliff!)
                                    else if (nearLandZone && (safeAtLand || (safeFloorBelow && safeBackBelow)) && fwdSpeed > 1.5f)
                                    {
                                        if (narrowLandPad && fwdSpeed <= 2.6f)
                                        {
                                            dir = 0f;
                                            sprint = false;
                                        }
                                        else
                                        {
                                            dir = -jdir;
                                            sprint = !narrowLandPad && errAlong < -2.8f && fwdSpeed > 6.5f;
                                        }
                                    }
                                    // 3) Near landing zone with safe floor or gentle forward drift -> coast smoothly onto landX
                                    else if (nearLandZone && (safeFloorBelow || (safeAtLand && fwdSpeed > 0.2f)))
                                    {
                                        dir = 0f;
                                        sprint = false;
                                    }
                                    else
                                    {
                                        dir = jdir;
                                        sprint = false;
                                    }
                                }
                                else
                                {
                                    // Locked inside landX +/- 0.25u (guard rear edge if drifting backward over unsafe rear drop!)
                                    if (fwdSpeed < -0.5f && !predSafe && safeAtLand)
                                    {
                                        dir = jdir;
                                        sprint = false;
                                    }
                                    else
                                    {
                                        dir = 0f;
                                        sprint = false;
                                    }
                                }
                            }
                            else
                            {
                                dir = jdir;
                                sprint = true;
                            }
                        }
                    }
                    else
                    {
                        dir = jdir;
                        sprint = seg.sprint || isBigSpan;
                    }
                }
            }
            else if (seg.op == "wall_jump")
            {
                float exitD = seg.exitDir != 0 ? Mathf.Sign(seg.exitDir) : 1f;
                float dxWall = seg.wallX - pos.x;
                float wallDir = Mathf.Abs(dxWall) > 0.45f ? Mathf.Sign(dxWall) : -exitD;
                float tgtY = seg.hasTargetY ? seg.targetY : (pos.y + 3.0f);

                bool reachedTop = pos.y >= tgtY - 0.35f;
                bool clearedExit = reachedTop && (((pos.x - seg.wallX) * exitD > 0.7f) || onGround || (segWallKicks > 0 && vel.y <= 0.5f));
                if (clearedExit || (segWallKicks >= seg.maxKicks && (onGround || pos.y >= tgtY - 1.0f)))
                {
                    AdvanceSegment();
                    if (segIndex >= segments.Length) return false;
                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                }
                if ((segElapsed > 2.6f && segWallKicks == 0 && !reachedTop) || segElapsed > 5.0f)
                {
                    if (!TryResyncOrFallback(pos, "wall_jump_timeout")) return false;
                    return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                }

                bool wallAhead = HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.55f), new Vector2(wallDir, 0f), 1.15f);
                if (reachedTop)
                {
                    dir = exitD;
                    sprint = true;
                }
                else if (onGround)
                {
                    dir = wallDir;
                    sprint = true;
                    bool gapBeforeWall = IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(wallDir * 0.95f, 0.2f), 3.4f);
                    bool hazardBeforeWall = HasForwardHazard3Ray(ch, pos, wallDir, 1.85f);
                    if ((Mathf.Abs(dxWall) <= 2.3f || wallAhead || gapBeforeWall || hazardBeforeWall) && !jumpHeld && jumpCooldown <= 0f)
                    {
                        startJump = true;
                        holdDuration = 0.38f;
                    }
                }
                else
                {
                    // Reuse unified Pro UCH tight-arc zero-inertia single-wall climb (never wastes jump in midair or holds jumpHeld stuck!)
                    int kicksBefore = segRescueKicks;
                    bool wallClimbActive = segWallKicks < seg.maxKicks
                        && TryMidairWallKickRescue(ch, pos, vel, onWall, wallDir, true, tgtY, ref dir, ref sprint, ref startJump, ref holdDuration);
                    if (wallClimbActive)
                    {
                        if (segRescueKicks > kicksBefore) segWallKicks++;
                    }
                    else
                    {
                        dir = wallDir;
                        sprint = true;
                    }
                }
            }
            else if (seg.op == "wait_safe" || seg.op == "crouch")
            {
                bool isCrouchOp = seg.op == "crouch";
                float effectiveHoldX = seg.holdX;
                if (seg.hasHoldX && !isCrouchOp && segIndex + 1 < segments.Length && segments[segIndex + 1].op == "jump_at")
                {
                    RouteSegment ns = segments[segIndex + 1];
                    float nd = ns.hasDir ? Mathf.Sign(ns.dir)
                        : (ns.hasLandX && Mathf.Abs(ns.landX - ns.takeoffX) > 0.2f ? Mathf.Sign(ns.landX - ns.takeoffX) : 1f);
                    float nspan = ns.hasLandX ? Mathf.Abs(ns.landX - ns.takeoffX) : 0f;
                    if (nd != 0f && ns.sprint && nspan >= 5.5f)
                    {
                        float runway = (ns.takeoffX - effectiveHoldX) * nd;
                        if (runway >= -0.5f && runway < 2.2f)
                        {
                            float pulledBackX = ns.takeoffX - nd * 2.2f;
                            float midBackX = ns.takeoffX - nd * 1.1f;
                            if (HasSafeSolidBelow(ch, new Vector2(midBackX, pos.y + 0.2f), 1.05f)
                                && HasSafeSolidBelow(ch, new Vector2(pulledBackX, pos.y + 0.2f), 1.05f))
                                effectiveHoldX = pulledBackX;
                        }
                    }
                }
                if (!segWaitApproached && (!seg.hasHoldX || Mathf.Abs(effectiveHoldX - pos.x) <= 0.70f || segWaitElapsed > 0f))
                    segWaitApproached = true;

                if (!segWaitApproached)
                {
                    if (segElapsed > 2.2f)
                    {
                        segWaitApproached = true;
                    }
                    else
                    {
                        float dxh = effectiveHoldX - pos.x;
                        dir = Mathf.Sign(dxh);
                        if (onGround && Mathf.Abs(vel.x) < 0.35f)
                            segWallStuckFrames++;

                        // Fly-by-Wire Guardrail #1, #2 & Anti-Wall-Stuck during wait_safe/crouch approach
                        bool gapBeforeHold = onGround && IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(dir * 0.85f, 0.2f), 3.4f);
                        bool hazardBeforeHold = onGround && HasForwardHazard3Ray(ch, pos, dir, 1.65f);
                        bool wallBeforeHold = onGround && (HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.20f), new Vector2(dir, 0f), 0.90f)
                            || HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.70f), new Vector2(dir, 0f), 0.90f));
                        if (gapBeforeHold || hazardBeforeHold)
                        {
                            segWaitApproached = true;
                        }
                        else if ((wallBeforeHold || segWallStuckFrames >= 10) && onGround && !jumpHeld && jumpCooldown <= 0f)
                        {
                            float wallH = MeasureWallHeight(ch, pos, dir);
                            bool ceilBlk = HasSolidCeilingAbove(ch, pos, dir, 2.1f);
                            if (wallH > 0.05f && wallH <= 3.1f && !ceilBlk && segWallJumps < 2)
                            {
                                segWallJumps++;
                                segWallStuckFrames = 0;
                                startJump = true;
                                holdDuration = HoldSecForWallHeight(wallH);
                                sprint = false;
                            }
                            else
                            {
                                // Hold safely right here instead of timing out and aborting the segment plan!
                                segWaitApproached = true;
                            }
                        }
                        else if (stuckTimer > 0.35f)
                        {
                            segWaitApproached = true;
                        }
                        else
                        {
                            sprint = Mathf.Abs(dxh) > 1.8f;
                        }
                    }
                }
                if (segWaitApproached)
                {
                    dir = 0f;
                    sprint = false;
                    crouch = (isCrouchOp || seg.crouch) && onGround;
                    segWaitElapsed += dt;

                    // Defensive reflex if a ground-level projectile/hazard arrives right at our feet while standing
                    if (!crouch)
                    {
                        bool immediateDanger = onGround && !jumpHeld && jumpCooldown <= 0f
                            && (HasForwardHazard3Ray(ch, pos, 1f, 1.25f) || HasForwardHazard3Ray(ch, pos, -1f, 1.25f));
                        if (immediateDanger)
                        {
                            startJump = true;
                            holdDuration = hazardOverhead ? 0.11f : 0.32f;
                        }
                    }

                    if (isCrouchOp && !seg.hasWatchX)
                    {
                        if (segWaitElapsed >= seg.durationSec)
                        {
                            AdvanceSegment();
                            if (segIndex >= segments.Length) return false;
                            return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                        }
                    }
                    else if (seg.waitForPlatform)
                    {
                        bool platReady = IsMovingPlatformInWindow(ch, pos, seg);
                        if (platReady) segClearHold += dt;
                        else segClearHold = 0f;
                        if (segClearHold >= 0.04f || segWaitElapsed >= seg.maxWaitSec)
                        {
                            AdvanceSegment();
                            if (segIndex >= segments.Length) return false;
                            return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                        }
                    }
                    else if (seg.hasWatchX)
                    {
                        bool windowSafe = IsWatchZoneSafeForWindow(ch, pos, seg, dt);
                        if (windowSafe) segClearHold += dt;
                        else segClearHold = 0f;
                        bool minDurMet = !isCrouchOp || segWaitElapsed >= seg.durationSec;
                        if ((minDurMet && segClearHold >= 0.06f) || segWaitElapsed >= seg.maxWaitSec)
                        {
                            AdvanceSegment();
                            if (segIndex >= segments.Length) return false;
                            return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                        }
                    }
                    else
                    {
                        bool hazardNow = ProbeWaitHazard(ch, pos, seg.hazardDir);
                        if (!hazardNow) segClearHold += dt;
                        else segClearHold = 0f;
                        if (segClearHold >= 0.10f || segWaitElapsed >= seg.maxWaitSec)
                        {
                            AdvanceSegment();
                            if (segIndex >= segments.Length) return false;
                            return TickSegmentExecutor(ch, pos, vel, onGround, onWall, goalPos, 0f);
                        }
                    }
                }
            }

            // Manage held jump state cleanly
            if (startJump)
            {
                jumpHeld = true;
                jumpHoldLeft = holdDuration;
            }
            else if (jumpHeld)
            {
                jumpHoldLeft -= dt;
                if (jumpHoldLeft <= 0f || (vel.y < -0.9f && !onGround && wallKickTimer <= 0f))
                {
                    jumpHeld = false;
                    jumpHoldLeft = 0f;
                    jumpCooldown = 0.08f;
                }
            }

            // Ground directional anti-chatter smoothing (suppress 2-3 frame left-right shudders on non-urgent ground motion)
            if (onGround && !startJump && !crouch && segRunupBackTimer <= 0f && segCeilStepOutTimer <= 0f
                && seg.op != "wait_safe" && seg.op != "crouch" && dir != 0f)
            {
                if (segLastGroundDir != 0f && dir * segLastGroundDir < 0f && segDirHoldTimer > 0f)
                {
                    bool dangerInHeldDir = IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(segLastGroundDir * 0.95f, 0.2f), 3.4f)
                        || HasForwardHazard3Ray(ch, pos, segLastGroundDir, 1.85f);
                    if (!dangerInHeldDir)
                        dir = segLastGroundDir;
                }
                if (dir != segLastGroundDir)
                {
                    segLastGroundDir = dir;
                    segDirHoldTimer = 0.14f;
                }
            }

            ApplyControls(ch, dir, sprint, startJump, crouch);
            return true;
        }

        private bool ProbeWaitHazard(Character ch, Vector3 pos, string hdir)
        {
            Vector2 o1 = (Vector2)pos + new Vector2(0f, 0.35f);
            Vector2 o2 = (Vector2)pos + new Vector2(0f, 0.95f);
            const float dist = 5.5f;
            if (hdir == "left")
                return HasHazardHit(ch, o1, Vector2.left, dist) || HasHazardHit(ch, o2, Vector2.left, dist);
            if (hdir == "up")
                return HasHazardHit(ch, o2, Vector2.up, dist) || HasHazardHit(ch, o2 + new Vector2(0.8f, 0f), Vector2.up, dist);
            if (hdir == "down")
                return HasHazardHit(ch, o1, Vector2.down, dist);
            if (hdir == "any")
                return HasHazardHit(ch, o1, Vector2.right, dist) || HasHazardHit(ch, o2, Vector2.up, 3.5f)
                    || HasHazardHit(ch, o1, new Vector2(1f, 0.45f).normalized, dist);
            // default: "right"
            return HasHazardHit(ch, o1, Vector2.right, dist) || HasHazardHit(ch, o2, Vector2.right, dist);
        }

        private void TickReactivePilot(Character ch, Vector3 pos, Vector2 vel, bool onGround, bool onWall, Vector3 goalPos, float dt)
        {
            Vector3 target = ResolveTarget(pos, goalPos, dt);
            float dx = target.x - pos.x;
            float dy = target.y - pos.y;

            // Choose horizontal direction
            float dir = 0f;
            if (wallKickTimer > 0f)
            {
                dir = wallKickDir;
            }
            else if (retreatTimer > 0f)
            {
                dir = retreatDir;
            }
            else if (Mathf.Abs(dx) > 0.35f)
            {
                dir = Mathf.Sign(dx);
            }
            else if (dy > 1.2f)
            {
                dir = lastDir;
            }
            if (dir != 0f) lastDir = dir;

            // Sense environment
            bool aggressive = style == "aggressive";
            bool careful = style == "careful";

            float wallProbeDist = aggressive ? 0.95f : (careful ? 1.25f : 1.08f);
            bool lowWallAhead = dir != 0f && HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(dir, 0f), wallProbeDist);
            bool midWallAhead = dir != 0f && HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 0.7f), new Vector2(dir, 0f), wallProbeDist);
            bool wallAhead = lowWallAhead || midWallAhead;
            bool highWallAhead = dir != 0f && HasSolidHit(ch, (Vector2)pos + new Vector2(0f, 1.65f), new Vector2(dir, 0f), wallProbeDist + 0.25f);

            float gapAheadX = aggressive ? (hadSegments ? 1.15f : 0.95f) : (careful ? 1.35f : 1.15f);
            bool gapAhead = false;
            bool calmStepDown = false;
            if (dir != 0f && onGround)
            {
                gapAhead = IsGapOrHazardBelow(ch, (Vector2)pos + new Vector2(dir * gapAheadX, 0.2f), 3.4f);
                if (gapAhead && IsSafeStepDown(ch, pos, dir, gapAheadX, target.y))
                {
                    gapAhead = false;
                    if (Mathf.Abs(dx) <= 3.2f) calmStepDown = true;
                }
            }

            float hazardDist = careful ? 2.5f : (aggressive ? (hadSegments ? 2.15f : 1.75f) : 2.15f);
            bool hazardAhead = dir != 0f && (
                HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.15f), new Vector2(dir, 0f), hazardDist) ||
                HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.65f), new Vector2(dir, 0f), hazardDist * 0.9f) ||
                HasHazardHit(ch, (Vector2)pos + new Vector2(dir * 0.5f, 0.45f), new Vector2(dir, -0.45f).normalized, hazardDist) ||
                (hadSegments && (
                    HasHazardHit(ch, (Vector2)pos + new Vector2(0f, -0.28f), new Vector2(dir, 0f), hazardDist) ||
                    HasHazardHit(ch, (Vector2)pos + new Vector2(dir * 1.15f, 0.15f), Vector2.down, 0.95f)
                ))
            );
            bool hazardOverhead = HasHazardHit(ch, (Vector2)pos + new Vector2(0f, 0.7f), Vector2.up, 2.0f);

            // Stuck recovery: preserve pure-Jev 0.48s baseline when hadSegments=false; calm 0.55s retreat on post-segment rescue
            if (stuckTimer > 1.35f && retreatTimer <= 0f)
            {
                retreatDir = dir != 0f ? -dir : -lastDir;
                retreatTimer = hadSegments ? 0.55f : 0.48f;
                stuckTimer = 0f;
            }

            // Decide jump & hold duration
            bool startJump = false;
            float holdDuration = 0.28f;
            bool sprintOverride = false;
            bool reactiveWallSprint = true;

            // 1. Universal Pro UCH tight-arc zero-inertia wall-climb for ALL seats (P1/P2/P3):
            //    reuses TryMidairWallKickRescue (presses into wall before kicking, cleanly releases jumpHeld for 1 tick,
            //    sprint=false + dir=0f for 0.04s -> +3.0u+ net vertical climb per kick, plus back-wall pit self-rescue!).
            if (!onGround && TryMidairWallKickRescue(ch, pos, vel, onWall, dir != 0f ? dir : lastDir, true, target.y, ref dir, ref reactiveWallSprint, ref startJump, ref holdDuration))
            {
                sprintOverride = true;
            }
            // 1b. High-air predicted-spike auto-brake (D17): pull short onto safe floor ahead of roof BarbedWire/Spikes
            else if (!onGround && dir != 0f && ShouldMidairBrakeForLandingHazard(ch, pos, vel, dir, target.y, jumpHeld ? Mathf.Max(0f, jumpHoldLeft) : 0f))
            {
                float fwdSpd = vel.x * dir;
                dir = -dir;
                reactiveWallSprint = fwdSpd > 5.0f;
                sprintOverride = true;
            }
            // 2. Ground jump for gaps, hazards, walls, higher target, or stuck
            else if (onGround && !jumpHeld && jumpCooldown <= 0f)
            {
                bool wantHigh = dy > 1.25f && Mathf.Abs(dx) < 5.5f;
                bool wantStep = wallAhead;
                bool stuckJump = stuckTimer > 0.42f;
                if (gapAhead || hazardAhead || wantStep || wantHigh || stuckJump)
                {
                    startJump = true;
                    if (hazardOverhead && !gapAhead)
                    {
                        holdDuration = 0.11f;
                    }
                    else if (gapAhead || hazardAhead || highWallAhead || dy > 2.4f)
                    {
                        holdDuration = Mathf.Clamp(0.38f + jitter, 0.30f, 0.44f);
                    }
                    else
                    {
                        holdDuration = Mathf.Clamp(0.24f + jitter, 0.16f, 0.32f);
                    }
                }
            }

            // Manage held jump state (must release before next jump)
            if (startJump)
            {
                jumpHeld = true;
                jumpHoldLeft = holdDuration;
            }
            else if (jumpHeld)
            {
                jumpHoldLeft -= dt;
                // Release early once falling or hitting ceiling so jump is re-armed on landing (protect 0.04s wall-kick launch!)
                if (jumpHoldLeft <= 0f || (vel.y < -0.8f && !onGround && wallKickTimer <= 0f) || (hazardOverhead && vel.y > 1.5f))
                {
                    jumpHeld = false;
                    jumpHoldLeft = 0f;
                    jumpCooldown = aggressive ? 0.08f : 0.12f;
                }
            }

            // Sprint unless careful and close to target or walking into hazard (or during 0.04s tight-arc wall-kick / calm high-to-low step-down!)
            bool sprint = sprintOverride ? reactiveWallSprint : (dir != 0f && !calmStepDown && !(wallKickTimer > 0f && wallKickDir == 0f));
            if (!sprintOverride && !hadSegments && careful && onGround && !gapAhead && Mathf.Abs(dx) < 2.2f) sprint = false;
            if (!sprintOverride && hazardAhead && !jumpHeld && !onGround) sprint = false;

            ApplyControls(ch, dir, sprint, startJump);
        }

        private Vector3 ResolveTarget(Vector3 pos, Vector3 goalPos, float dt)
        {
            if (hadSegments && segCompleted)
                return goalPos;
            if (waypoints.Length == 0 || waypointIndex >= waypoints.Length)
                return goalPos;

            if (hadSegments)
            {
                float gdir = Mathf.Abs(goalPos.x - pos.x) > 0.25f ? Mathf.Sign(goalPos.x - pos.x) : 1f;
                while (waypointIndex < waypoints.Length)
                {
                    Vector2 curWp = waypoints[waypointIndex];
                    float along = (curWp.x - pos.x) * gdir;
                    if (along <= 1.2f && Vector2.Distance(pos, goalPos) < Vector2.Distance(curWp, goalPos))
                    {
                        waypointIndex++;
                        waypointTimer = 0f;
                        continue;
                    }
                    break;
                }
                if (waypointIndex >= waypoints.Length)
                    return goalPos;
            }

            waypointTimer += dt;
            Vector2 wp = waypoints[waypointIndex];
            float dist = Vector2.Distance(pos, wp);
            bool close = dist < 1.65f;
            bool timedOut = waypointTimer > 3.6f;

            // Also advance if we are already closer to the goal than the remaining waypoint is
            bool alreadyPast = waypointIndex + 1 < waypoints.Length &&
                Vector2.Distance(pos, waypoints[waypointIndex + 1]) < dist * 0.85f;

            if (close || timedOut || alreadyPast)
            {
                waypointIndex++;
                waypointTimer = 0f;
                if (waypointIndex >= waypoints.Length) return goalPos;
                wp = waypoints[waypointIndex];
            }
            return new Vector3(wp.x, wp.y, pos.z);
        }

        private bool HasSolidHit(Character self, Vector2 origin, Vector2 direction, float distance)
        {
            int count = Physics2D.RaycastNonAlloc(origin, direction, hitBuffer, distance);
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null || col.isTrigger) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                return true;
            }
            return false;
        }

        private bool IsGapOrHazardBelow(Character self, Vector2 origin, float distance)
        {
            int count = Physics2D.RaycastNonAlloc(origin, Vector2.down, hitBuffer, distance);
            float nearestSolid = float.PositiveInfinity;
            float nearestHazard = float.PositiveInfinity;
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                float d = hitBuffer[i].distance;
                if (IsHazardCollider(col))
                {
                    if (d < nearestHazard) nearestHazard = d;
                    continue;
                }
                if (!col.isTrigger && d < nearestSolid) nearestSolid = d;
            }
            if (float.IsPositiveInfinity(nearestSolid)) return true;
            return nearestHazard <= nearestSolid + 0.35f;
        }

        private bool HasHazardHit(Character self, Vector2 origin, Vector2 direction, float distance)
        {
            int count = Physics2D.RaycastNonAlloc(origin, direction, hitBuffer, distance);
            float nearestSolid = float.PositiveInfinity;
            float nearestHazard = float.PositiveInfinity;
            for (int i = 0; i < count; i++)
            {
                Collider2D col = hitBuffer[i].collider;
                if (col == null) continue;
                if (col.GetComponentInParent<Character>() != null) continue;
                if (col.GetComponentInParent<GoalBlock>() != null) continue;
                if (PieceGeometry.IsInternalCrushCollider(col)) continue;
                float d = hitBuffer[i].distance;
                if (IsHazardCollider(col))
                {
                    if (d < nearestHazard) nearestHazard = d;
                    continue;
                }
                if (!col.isTrigger && d < nearestSolid) nearestSolid = d;
            }
            return !float.IsPositiveInfinity(nearestHazard) && nearestHazard <= nearestSolid + 0.15f;
        }

        private static bool IsHazardCollider(Collider2D col)
        {
            if (col == null) return false;
            if (PieceGeometry.IsInternalCrushCollider(col)) return false;
            CollisionTag tag = col.GetComponent<CollisionTag>();
            if (tag != null)
            {
                // Bitwise check! TagComparer.Tag lacks [Flags], so .ToString() returns decimal integers for multi-tag colliders.
                if ((tag.bitMask & (TagComparer.Tag.Hazard | TagComparer.Tag.Deathpit)) != 0)
                    return true;
            }
            string objName = (col.gameObject.name ?? "").ToLowerInvariant();
            if (objName.Contains("seesaw") || objName.Contains("fire hydrant") || objName.Contains("hydrant"))
                return false;
            for (int i = 0; i < LethalKeywords.Length; i++)
            {
                if (objName.Contains(LethalKeywords[i])) return true;
            }
            Placeable placeable = col.GetComponentInParent<Placeable>();
            if (placeable != null)
            {
                string pname = ((placeable.Name ?? "") + " " + (placeable.UsefulName ?? "")).ToLowerInvariant();
                if (pname.Contains("seesaw") || pname.Contains("spinning tire") || pname.Contains("hydrant") || pname.Contains("paperairplane") || pname.Contains("trap door"))
                    return false;
                if (placeable.Category == Placeable.PieceCategory.TRAP)
                    return true;
                for (int i = 0; i < LethalKeywords.Length; i++)
                {
                    if (pname.Contains(LethalKeywords[i])) return true;
                }
            }
            return false;
        }

        private static bool IsOnWall(Character ch)
        {
            if (ch == null || OnWallField == null) return false;
            object val = OnWallField.GetValue(ch);
            return val is bool b && b;
        }

        private bool lastJumpSent;

        private void ApplyControls(Character ch, float dir, bool sprint, bool justStartedJump)
        {
            ApplyControls(ch, dir, sprint, justStartedJump, false);
        }

        private void ApplyControls(Character ch, float dir, bool sprint, bool justStartedJump, bool crouch)
        {
            int mask = 1 << (playerNumber - 1);
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, dir < -0.1f ? 1f : 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, dir > 0.1f ? 1f : 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Down, crouch ? 1f : 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, sprint, false));
            if (jumpHeld != lastJumpSent || justStartedJump)
            {
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, jumpHeld, true));
                lastJumpSent = jumpHeld;
            }
            else if (jumpHeld)
            {
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, true, false));
            }
        }

        public void Release(Character ch)
        {
            jumpHeld = false;
            jumpHoldLeft = 0f;
            lastJumpSent = false;
            if (ch == null) return;
            int mask = 1 << (playerNumber - 1);
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Up, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Down, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, false, true));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, false, true));
        }
    }
}
