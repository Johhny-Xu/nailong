using System;
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using System.Text;
using UnityEngine;

namespace AIArena
{
    // Read-only prefab facts. Values come from serialized game assets, not
    // guessed defaults from the decompiled class declarations.
    internal static class PieceMetadata
    {
        [Serializable] class Fact { public string component, field, value; }
        [Serializable] class Placement { public string orientation, orientationAlt; public bool ignoresBounds, ignoresRules, needsContact; public float[] offset; }
        [Serializable] class Info { public string category, killType; public bool setPiece; public string[] components; public Placement placement; public List<Fact> parameters = new List<Fact>(); }
        static readonly HashSet<string> ParameterTypes = new HashSet<string> { "Spring", "AutoDoor", "FireHydrant", "Stopwatch", "Teleporter", "ProjectileLauncher", "Projectile", "BlowerPusher", "Ice", "Honey", "JetpackDispenser", "CrumblingBlock", "PunchingPlant", "PunchingBlock", "PunchingBlockHazard", "Treadmill", "TreadmillPart", "RotateBlock", "FerrisWheel", "FlippingBlock", "AnimalCannon", "Blackhole", "AttractorRepulsor", "LinearSaw", "MoveBlock", "MovingBlock", "MovingPlatform", "HorizontalMovingPlatform", "CollapsingBlock", "Lighter", "PressureTriggerSpikes", "SwingingAxe", "Beehive", "Jetpack", "Thwomp", "Anvil", "HoneyPiece", "Coin", "FallingPlatform", "DancingMoverRecordPlayer", "HockeyShooter" };
        static readonly HashSet<string> ParameterNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "Strength", "Direction", "Interval", "initialDelay", "firstShotDelay", "Angle", "Speed", "RotateSpeed", "Degrees", "Clockwise", "timed", "DoorHazardDelay", "riseTime", "fallTime", "riseHeight", "SlowRampTime", "SlowDuration", "SlowSpeed", "CoolDownTime", "TeleportTargetRange", "Slickness", "Stickiness", "JumpStickiness", "Delay", "fallDelay", "colliderOffDelay", "PunchStrength", "FearTime", "innerRadius", "fullRevolutionTime", "TimeToLaunch", "LaunchAnticipation", "boostCharacterStrength", "boostAngle", "PullStrength", "deathDistance", "cutoffDistanceSqr", "maxAirSpeed", "strength", "restDuration", "beeSpeed", "MoveSpeed", "Distance", "MoveDistance", "TravelDistance", "StartDelay", "Offset", "Fuel", "FuelTime", "BurnTime", "pushCharacterStrength", "teleportDist", "fallSpeed", "fallMaxDistance", "returnSpeed", "radius", "pushAccel", "SawMoveSpeed" };
        public static string Json(Placeable piece)
        {
            var names = new HashSet<string>();
            var offset = piece.PlacementOffset;
            ParameterNames.UnionWith(new[] { "moveSpeed", "moveAngle", "maxDistance", "JetpacksPerRound", "InfiniteJetpacks", "JetpackCooldown", "movementSpeed", "returningDelaySeconds", "lockOutTime" });
            var info = new Info { category = piece.Category.ToString(), killType = piece.KillType ?? "", setPiece = piece.isSetPiece,
                placement = new Placement { orientation = piece.Orientation.ToString(), orientationAlt = piece.OrientationAlt.ToString(), ignoresBounds = piece.IgnoreBounds, ignoresRules = piece.IgnorePlacementRules, offset = new[] { offset.x, offset.y } } };
            foreach (var script in piece.GetComponentsInChildren<MonoBehaviour>(true))
            {
                if (script == null) continue;
                var type = script.GetType(); names.Add(type.Name);
                if (script is CheckColliding check && check.PlacementPhase && check.Required && !check.ReverseAttach) info.placement.needsContact = true;
                if (!ParameterTypes.Contains(type.Name)) continue;
                foreach (var field in type.GetFields(BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly))
                {
                    if (!ParameterNames.Contains(field.Name)) continue;
                    object value = field.GetValue(script); string text = null;
                    if (value is float number) { if (!float.IsNaN(number) && !float.IsInfinity(number)) text = number.ToString("G6", CultureInfo.InvariantCulture); }
                    else if (value is int integer) text = integer.ToString(CultureInfo.InvariantCulture);
                    else if (value is bool flag) text = flag ? "true" : "false";
                    else if (value is Vector2 vector) text = vector.x.ToString("G6", CultureInfo.InvariantCulture) + "," + vector.y.ToString("G6", CultureInfo.InvariantCulture);
                    if (text != null) info.parameters.Add(new Fact { component = type.Name, field = field.Name, value = text });
                }
            }
            info.components = new List<string>(names).ToArray(); Array.Sort(info.components, StringComparer.Ordinal);
            // Unity's runtime serializer omits nested types from mod assemblies.
            // Serialize the flat records separately, preserving the JSON schema.
            string basic = JsonUtility.ToJson(info);
            var json = new StringBuilder(basic.Substring(0, basic.Length - 1));
            json.Append(",\"placement\":").Append(JsonUtility.ToJson(info.placement)).Append(",\"parameters\":[");
            for (int i = 0; i < info.parameters.Count; i++) { if (i > 0) json.Append(','); json.Append(JsonUtility.ToJson(info.parameters[i])); }
            return json.Append("],\"directions\":").Append(PieceDirections.Rotations(piece)).Append(",\"prefab\":\"").Append(HudPanel.Escape(piece.gameObject.name.Replace("(Clone)", ""))).Append("\"}").ToString();
        }
    }
}
