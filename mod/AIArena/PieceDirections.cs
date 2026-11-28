using System;
using System.Collections.Generic;
using UnityEngine;

namespace AIArena
{
    // Read the serialized targets and the same vectors used by each native mechanic,
    // honoring Placeable.OrientMode (ROTATE / FLIPX / FLIPY / FLIPXANDY / NONE)
    // exactly like UCH's native Q (PerformLeftRotation) and E (PerformRightRotation) keys.
    internal static class PieceDirections
    {
        [Serializable] sealed class Effect
        {
            public string kind, directionLabel, source, note;
            public float[] direction, originOffset, area;
            public float length, halfWidth;
            public bool straight;
        }

        static float[] XY(Vector3 v) => new[] { (float)Math.Round(v.x, 4), (float)Math.Round(v.y, 4) };

        static string Label(Vector3 v)
        {
            if (v.sqrMagnitude < .0001f) return "未知";
            float angle = Mathf.Atan2(v.y, v.x) * Mathf.Rad2Deg;
            string[] names = { "右", "右上", "上", "左上", "左", "左下", "下", "右下" };
            return names[(Mathf.RoundToInt(angle / 45) + 8) % 8];
        }

        internal static int CanonicalRot(Placeable piece, float rawRot)
        {
            int r = ((Mathf.RoundToInt(rawRot / 90f) % 4) + 4) % 4 * 90;
            if (piece == null) return r;
            switch (piece.Orientation)
            {
                case Placeable.OrientMode.NONE:
                    return 0;
                case Placeable.OrientMode.FLIPX:
                case Placeable.OrientMode.FLIPY:
                    return r == 0 ? 0 : 180;
                case Placeable.OrientMode.FLIPXANDY:
                case Placeable.OrientMode.ROTATE:
                default:
                    return r;
            }
        }

        internal static int[] LegalRots(Placeable piece)
        {
            if (piece == null) return new[] { 0, 90, 180, 270 };
            switch (piece.Orientation)
            {
                case Placeable.OrientMode.NONE:
                    return new[] { 0 };
                case Placeable.OrientMode.FLIPX:
                case Placeable.OrientMode.FLIPY:
                    return new[] { 0, 180 };
                case Placeable.OrientMode.FLIPXANDY:
                case Placeable.OrientMode.ROTATE:
                default:
                    return new[] { 0, 90, 180, 270 };
            }
        }

        internal static string QeHint(Placeable piece, int canonicalRot)
        {
            if (piece == null) return "默认(0次Q/E)";
            switch (piece.Orientation)
            {
                case Placeable.OrientMode.NONE:
                    return "固定方向(按Q/E不变)";
                case Placeable.OrientMode.FLIPX:
                    return canonicalRot == 0 ? "默认朝向(0次Q/E)" : "按1次Q/E水平翻转";
                case Placeable.OrientMode.FLIPY:
                    return canonicalRot == 0 ? "默认朝向(0次Q/E)" : "按1次Q/E垂直翻转";
                case Placeable.OrientMode.FLIPXANDY:
                    switch (canonicalRot)
                    {
                        case 90: return "按1次Q翻向左上";
                        case 180: return "按2次Q/E翻向左下";
                        case 270: return "按1次E翻向右下";
                        default: return "默认右上(0次Q/E)";
                    }
                case Placeable.OrientMode.ROTATE:
                default:
                    switch (canonicalRot)
                    {
                        case 90: return "按1次Q(逆时针90°)";
                        case 180: return "按2次Q/E(旋转180°)";
                        case 270: return "按1次E(顺时针90°)";
                        default: return "默认0°(0次Q/E)";
                    }
            }
        }

        internal static void TargetTransform(Placeable piece, int canonicalRot, out float zAngle, out Vector3 scale)
        {
            zAngle = 0f;
            scale = Vector3.one;
            if (piece == null) { zAngle = canonicalRot; return; }
            switch (piece.Orientation)
            {
                case Placeable.OrientMode.NONE:
                    zAngle = 0f; scale = Vector3.one;
                    break;
                case Placeable.OrientMode.FLIPX:
                    zAngle = 0f; scale = new Vector3(canonicalRot == 0 ? 1f : -1f, 1f, 1f);
                    break;
                case Placeable.OrientMode.FLIPY:
                    zAngle = 0f; scale = new Vector3(1f, canonicalRot == 0 ? 1f : -1f, 1f);
                    break;
                case Placeable.OrientMode.FLIPXANDY:
                    zAngle = 0f;
                    switch (canonicalRot)
                    {
                        case 90: scale = new Vector3(-1f, 1f, 1f); break;
                        case 180: scale = new Vector3(-1f, -1f, 1f); break;
                        case 270: scale = new Vector3(1f, -1f, 1f); break;
                        default: scale = new Vector3(1f, 1f, 1f); break;
                    }
                    break;
                case Placeable.OrientMode.ROTATE:
                default:
                    zAngle = canonicalRot; scale = Vector3.one;
                    break;
            }
        }

        internal static int CurrentCanonicalRot(Placeable piece)
        {
            if (piece == null) return 0;
            Vector3 s = piece.transform.localScale;
            switch (piece.Orientation)
            {
                case Placeable.OrientMode.NONE:
                    return 0;
                case Placeable.OrientMode.FLIPX:
                    return s.x < 0f ? 180 : 0;
                case Placeable.OrientMode.FLIPY:
                    return s.y < 0f ? 180 : 0;
                case Placeable.OrientMode.FLIPXANDY:
                    if (s.x >= 0f && s.y >= 0f) return 0;
                    if (s.x < 0f && s.y >= 0f) return 90;
                    if (s.x < 0f && s.y < 0f) return 180;
                    return 270;
                case Placeable.OrientMode.ROTATE:
                default:
                    return ((Mathf.RoundToInt(piece.transform.eulerAngles.z / 90f) % 4) + 4) % 4 * 90;
            }
        }

        /// <summary>
        /// Apply the exact Q/E orientation state to a live piece or read-only probe.
        /// </summary>
        internal static int ApplyOrientation(Placeable piece, float rawRot, bool callFlip)
        {
            int canon = CanonicalRot(piece, rawRot);
            TargetTransform(piece, canon, out float zAngle, out Vector3 targetScale);
            if (piece == null) return canon;
            bool isSpinFlip = piece.Orientation == Placeable.OrientMode.FLIPX &&
                (piece is FerrisWheel || piece.GetComponent<RotateBlock>() != null);
            if (isSpinFlip)
            {
                piece.transform.rotation = Quaternion.identity;
                piece.transform.localScale = Vector3.one;
                if (callFlip && canon != 0)
                {
                    piece.Flip(false);
                }
                return canon;
            }
            piece.transform.rotation = Quaternion.Euler(0f, 0f, zAngle);
            piece.transform.localScale = targetScale;
            if (callFlip && canon != 0 &&
                (piece.Orientation == Placeable.OrientMode.FLIPX ||
                 piece.Orientation == Placeable.OrientMode.FLIPY ||
                 piece.Orientation == Placeable.OrientMode.FLIPXANDY))
            {
                piece.Flip(false);
            }
            return canon;
        }

        internal static string Current(Placeable placed)
        {
            if (placed == null) return "[]";
            return At(placed, CurrentCanonicalRot(placed));
        }

        internal static string At(Placeable root, float angle)
        {
            if (root == null) return "[]";
            int canon = CanonicalRot(root, angle);
            TargetTransform(root, canon, out float zAngle, out Vector3 targetScale);
            Quaternion targetRot = Quaternion.Euler(0f, 0f, zAngle);
            Quaternion invCurRot = Quaternion.Inverse(root.transform.rotation);
            Vector3 curScale = root.transform.lossyScale;
            float curSx = curScale.x < 0f ? -1f : 1f;
            float curSy = curScale.y < 0f ? -1f : 1f;

            Vector3 ToTargetVector(Vector3 worldVec)
            {
                Vector3 local = invCurRot * worldVec;
                local.x *= curSx * targetScale.x;
                local.y *= curSy * targetScale.y;
                return targetRot * local;
            }

            Vector3 ToTargetPoint(Vector3 worldPt)
            {
                return ToTargetVector(worldPt - root.transform.position);
            }

            var result = new List<string>();
            void Add(string kind, Vector3 worldDir, Vector3 worldOrigin, string source, string note, float length = 0, float width = 0, Collider2D area = null, bool straight = false, string labelOverride = null)
            {
                Vector3 d = ToTargetVector(worldDir);
                if (d.sqrMagnitude > .0001f) d.Normalize();
                var effect = new Effect
                {
                    kind = kind,
                    direction = XY(d),
                    directionLabel = !string.IsNullOrEmpty(labelOverride) ? labelOverride : Label(d),
                    originOffset = XY(ToTargetPoint(worldOrigin)),
                    source = source,
                    note = note,
                    length = length,
                    halfWidth = width,
                    area = Array.Empty<float>(),
                    straight = straight
                };
                if (area is BoxCollider2D box)
                {
                    var points = new List<float>();
                    foreach (var corner in new[] { new Vector2(-1, -1), new Vector2(1, -1), new Vector2(1, 1), new Vector2(-1, 1) })
                    {
                        Vector3 p = ToTargetPoint(box.transform.TransformPoint(box.offset + Vector2.Scale(corner, box.size) * .5f));
                        points.Add((float)Math.Round(p.x, 4));
                        points.Add((float)Math.Round(p.y, 4));
                    }
                    effect.area = points.ToArray();
                }
                result.Add(JsonUtility.ToJson(effect));
            }

            foreach (var blower in root.GetComponentsInChildren<BlowerPusher>(true))
                if (!blower.projectilePusher && blower.BlowerBase != null && blower.BlowerDirectionTarget != null)
                {
                    Vector3 axis = blower.BlowerDirectionTarget.position - blower.BlowerBase.position;
                    float width = blower.BlowerPerpendicular != null ? (blower.BlowerPerpendicular.position - blower.BlowerBase.position).magnitude : 0;
                    Add("wind", axis, blower.BlowerBase.position, "BlowerPusher.FixedUpdate", "只有进入风区才受推力；风扇背后不吹，按Q/E可改变吹风方向。", axis.magnitude, width, blower.GetComponent<Collider2D>());
                }

            foreach (var launcher in root.GetComponentsInChildren<ProjectileLauncher>(true))
            {
                float a = launcher.transform.lossyScale.x < 0 ? 360 - launcher.Angle : launcher.transform.lossyScale.y < 0 ? 180 - launcher.Angle : launcher.Angle;
                Vector3 offset = launcher.LaunchPoint;
                if (launcher.transform.localScale.x < 0) offset.x *= -1;
                var ammoBody = launcher.Ammo != null ? launcher.Ammo.GetComponent<Rigidbody2D>() : null;
                float speedSign = launcher.Ammo != null ? Mathf.Sign(launcher.Ammo.Speed) : 1;
                Add("projectile", launcher.transform.rotation * Quaternion.Euler(0, 0, a) * Vector3.up * speedSign,
                    launcher.transform.position + launcher.transform.rotation * offset, "ProjectileLauncher.Act / Projectile.Launch",
                    "弹道初始发射方向；按Q/E改变射向，弹道前方沿线危险，背后相对安全。",
                    length: 14f,
                    straight: ammoBody != null && Mathf.Abs(ammoBody.gravityScale) < .0001f);
            }

            foreach (var cannon in root.GetComponentsInChildren<AnimalCannon>(true))
                if (cannon.LaunchTarget != null)
                    Add("transport", cannon.LaunchTarget.position - cannon.transform.position, cannon.transform.position,
                        "AnimalCannon.LaunchChrFromCannon", "必须先进入炮口才会沿此方向发射；按Q/E可切换四个斜向象限。", length: 12f);

            foreach (var spring in root.GetComponentsInChildren<Spring>(true))
            {
                Vector3 basePush = spring.transform.rotation * spring.Direction;
                Add("spring", basePush, spring.transform.position, "Spring.OnTriggerStay2D",
                    "弹簧弹射方向；按Q/E旋转改变弹面朝向，朝上/朝终点助跳，朝起点会把人弹回深渊。", length: 6f);
            }

            foreach (var shooter in root.GetComponentsInChildren<HockeyShooter>(true))
                if (shooter.RayStart != null && shooter.RayEnd != null)
                    Add("projectile", shooter.RayEnd.position - shooter.RayStart.position,
                        shooter.RayStart.position, "HockeyShooter.ThrowPuck",
                        "冰球发射射线方向；按Q/E水平翻转左右射向，射向来敌最致命。", length: 16f, straight: true);

            foreach (var lighter in root.GetComponentsInChildren<Lighter>(true))
                if (lighter.fireHazard != null)
                {
                    Vector3 flameDir = Vector3.zero;
                    if (lighter.fireHazard is PolygonCollider2D poly && poly.points != null && poly.points.Length > 0)
                    {
                        Vector3 sum = Vector3.zero;
                        foreach (var pt in poly.points) sum += poly.transform.TransformPoint(pt);
                        flameDir = (sum / poly.points.Length) - lighter.transform.position;
                    }
                    else if (lighter.fireHazard is BoxCollider2D box && box.offset.sqrMagnitude > .001f)
                    {
                        flameDir = box.transform.TransformPoint(box.offset) - lighter.transform.position;
                    }
                    else if (lighter.fireHazard is CapsuleCollider2D cap && cap.offset.sqrMagnitude > .001f)
                    {
                        flameDir = cap.transform.TransformPoint(cap.offset) - lighter.transform.position;
                    }
                    if (flameDir.sqrMagnitude < .01f)
                    {
                        Vector3 fhPos = lighter.fireHazard.transform.position - lighter.transform.position;
                        if (fhPos.sqrMagnitude >= .01f) flameDir = fhPos;
                    }
                    if (flameDir.sqrMagnitude < .01f)
                    {
                        // UCH Flamethrower is a 45° diagonal hazard: default rot=0 shoots UP-LEFT (-1,+1);
                        // rot=90 (1xQ) shoots DOWN-LEFT (-1,-1, into ground); rot=180 shoots DOWN-RIGHT; rot=270 (1xE) shoots UP-RIGHT!
                        flameDir = lighter.transform.rotation * new Vector3(-0.7071f, 0.7071f, 0f);
                    }
                    Add("flame", flameDir, lighter.transform.position, "Lighter.SetLighterHazardState",
                        "斜向45°周期喷火！rot=0朝左上斜喷、rot=90(按1次Q)朝左下往地面喷、rot=180朝右下往地面喷、rot=270(按1次E)朝右上斜喷；放桥顶应选朝左上/右上拦截跳跃，放高空悬梁才选朝左下俯喷！",
                        length: 5.0f, area: lighter.fireHazard);
                }

            foreach (var platform in root.GetComponentsInChildren<HorizontalMovingPlatform>(true))
            {
                Vector3 d = Quaternion.Euler(0, 0, platform.moveAngle) * Vector3.right;
                d.x *= platform.transform.localScale.x;
                Add("motion", platform.transform.rotation * d, platform.transform.position,
                    "HorizontalMovingPlatform.UpdateMoveDir", "先沿此方向运动后往返；按Q/E改变移动轴向。", platform.maxDistance);
            }

            foreach (var platform in root.GetComponentsInChildren<MovingPlatform>(true))
                Add("motion", Quaternion.Euler(0, 0, platform.transform.eulerAngles.z + platform.moveAngle) * Vector3.right,
                    platform.transform.position, "MovingPlatform.Reset", "初始运动方向后往返；按Q/E改变轴向。", platform.maxDistance);

            foreach (var hydrant in root.GetComponentsInChildren<FireHydrant>(true))
                if (hydrant.Geyser != null)
                    Add("lift", hydrant.Geyser.transform.parent != null ? hydrant.Geyser.transform.parent.TransformVector(Vector3.up) : hydrant.transform.up,
                        hydrant.transform.position, "FireHydrant.Act", "水柱周期升降方向；按Q/E旋转喷水方向。", hydrant.riseHeight);

            foreach (var door in root.GetComponentsInChildren<AutoDoor>(true))
            {
                Vector3 passDir = Vector3.zero;
                if (door.movementDetector != null && door.DoorCollider != null)
                {
                    Collider2D detCol = door.movementDetector.GetComponent<Collider2D>();
                    if (detCol != null && PieceGeometry.TryWorldBounds(detCol, out Bounds detB)
                        && PieceGeometry.TryWorldBounds(door.DoorCollider, out Bounds doorB))
                    {
                        passDir = doorB.center - detB.center;
                    }
                }
                if (passDir.sqrMagnitude <= .001f)
                {
                    passDir = (door.pushOutPointLeft != null && (door.pushOutPointLeft.position - door.transform.position).sqrMagnitude > .001f)
                        ? (door.pushOutPointLeft.position - door.transform.position)
                        : door.transform.right;
                }
                Add("oneway", passDir, door.transform.position, "AutoDoor",
                    "单向门：顺此方向可通过，反方向为实心墙阻挡；按Q/E旋转通行方向。", length: 2f);
            }

            if (root.GetComponentInChildren<Treadmill>(true) != null)
                Add("conveyor", root.transform.rotation * new Vector3(curSx, 0f, 0f), root.transform.position, "Treadmill",
                    "传送带顶面推动方向；按Q/E水平翻转推送方向（顺向加速，逆向拖慢）。", length: 3f);

            string lowerName = ((root.Name ?? "") + " " + (root.UsefulName ?? "")).ToLowerInvariant();
            if (lowerName.Contains("stair"))
                Add("slope", root.transform.rotation * new Vector3(curSx, 1f, 0f), root.transform.position, "Stairs",
                    "楼梯爬升方向（顺向斜坡可跑上，反侧为竖直陡墙）；按Q/E左右翻转。", length: 3f);

            foreach (var plant in root.GetComponentsInChildren<PunchingPlant>(true))
                Add("punch", plant.transform.rotation * Vector3.right, plant.transform.position, "PunchingPlant.punch",
                    "拳击花出拳击飞方向；按Q/E旋转朝向。", length: 3f);

            foreach (var pb in root.GetComponentsInChildren<PunchingBlock>(true))
                Add("punch", pb.transform.up, pb.transform.position, "PunchingBlock.Punch",
                    "拳套方块出拳方向；按Q/E旋转朝向。", length: 4f);

            foreach (var thwomp in root.GetComponentsInChildren<Thwomp>(true))
                Add("drop", -thwomp.transform.up, thwomp.transform.position, "Thwomp.Falling",
                    "砸石/铁砧感应后猛砸方向；按Q/E旋转下落方向。", length: 8f);

            if (root.GetComponentInChildren<PressureTriggerSpikes>(true) != null ||
                root.GetComponentInChildren<FlippingBlock>(true) != null ||
                lowerName.Contains("barbed"))
                Add("hazard_face", root.transform.up, root.transform.position, "HazardSurface",
                    "尖刺/致命面朝向；按Q/E旋转改变致命面方向，贴桥顶应朝上。", length: 1.5f);

            var rotBlock = root.GetComponentInChildren<RotateBlock>(true);
            var ferris = root.GetComponentInChildren<FerrisWheel>(true);
            if (rotBlock != null || ferris != null)
            {
                bool baseCw = rotBlock != null ? rotBlock.Clockwise : ferris.Clockwise;
                bool flipsSpin = root.Orientation == Placeable.OrientMode.FLIPX || root.Orientation == Placeable.OrientMode.FLIPY;
                bool effCw = (flipsSpin && canon != 0) ? !baseCw : baseCw;
                Add("spin", root.transform.right, root.transform.position, "SpinDirection",
                    flipsSpin ? "旋转方向；按Q/E切换顺时针/逆时针。" : "旋转方向（固定顺/逆时针，按Q/E改变初始角度）。",
                    labelOverride: effCw ? "顺时针" : "逆时针");
            }

            if (root.GetComponentInChildren<LinearSaw>(true) != null)
            {
                Add("saw_rail", root.transform.up, root.transform.position, "LinearSaw",
                    "往复锯锯片凸出方向（6格导轨沿垂直轴往返）；rot=0朝上、90朝左、180朝下、270朝右。", length: 6f);
            }

            return "[" + string.Join(",", result) + "]";
        }

        internal static string Rotations(Placeable piece)
        {
            if (piece == null) return "[]";
            int[] rots = LegalRots(piece);
            if (At(piece, 0) == "[]" && rots.Length <= 1) return "[]";
            var rows = new List<string>();
            foreach (int r in rots)
            {
                string fx = At(piece, r);
                if (fx == "[]" && piece.Orientation == Placeable.OrientMode.NONE) continue;
                rows.Add("{\"rot\":" + r + ",\"qeHint\":\"" + HudPanel.Escape(QeHint(piece, r)) + "\",\"effects\":" + fx + "}");
            }
            return "[" + string.Join(",", rows) + "]";
        }
    }
}
