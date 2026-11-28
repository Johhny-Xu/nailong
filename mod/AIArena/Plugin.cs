using BepInEx;
using BepInEx.Logging;
using HarmonyLib;
using UnityEngine;

namespace AIArena
{
    [BepInPlugin("com.aiarena.uch", "AI Arena", "0.1.0")]
    public class Plugin : BaseUnityPlugin
    {
        internal static ManualLogSource Log;

        private void Awake()
        {
            Log = base.Logger;
            EventLog.Init();
            var harmony = new Harmony("com.aiarena.uch");
            harmony.PatchAll(typeof(TimerFreezePatch));
            harmony.PatchAll(typeof(EventSniffPatch));
            harmony.PatchAll(typeof(PortalInfoFixPatch));
            harmony.PatchAll(typeof(SaveDataRepairPatch));
            harmony.PatchAll(typeof(LaunchLevelDiagPatch));
            harmony.PatchAll(typeof(LobbyAwakeFixPatch));
            harmony.PatchAll(typeof(PlacePhaseFreezePatch));
            harmony.PatchAll(typeof(ArenaScorePatch));
            harmony.PatchAll(typeof(ArenaBoxTruthPatch));
            harmony.PatchAll(typeof(ArenaBombPatch));
            harmony.PatchAll(typeof(ArenaTimerPatch));
            harmony.PatchAll(typeof(ArenaSuddenDeathPatch));
            harmony.PatchAll(typeof(PanelCursorBlock));
            harmony.PatchAll(typeof(ArenaCharacterDisplay));
            harmony.PatchAll(typeof(ArenaScorePiecePresentation));
            harmony.PatchAll(typeof(ArenaScorePieceSilentRestore));
            harmony.PatchAll(typeof(ReplayBoxPatch));
            gameObject.AddComponent<RuntimePerf>();
            gameObject.AddComponent<ApiHost>();
            gameObject.AddComponent<Companion>();
            gameObject.AddComponent<Arena>();
            gameObject.AddComponent<HudPanel>();
            gameObject.AddComponent<NativeArenaUi>();
            gameObject.AddComponent<PartyPresentation>();
            gameObject.AddComponent<ReplayViewer>();
            gameObject.AddComponent<NativeRecording>();
            gameObject.AddComponent<GoalCelebration>();
            gameObject.AddComponent<NativeScoreboard>();
            gameObject.AddComponent<SettingsUi>();
            Log.LogInfo("[AIArena] AI Arena 0.1.0 loaded | GPU=" + SystemInfo.graphicsDeviceName + " (" + SystemInfo.graphicsDeviceType + ", VRAM=" + SystemInfo.graphicsMemorySize + "MB)");
        }
    }

    /// <summary>
    /// Force the placement timer off by rewriting the ruleset every time
    /// anything reads it. UsePlaceTimer is a plain field, so this is the
    /// cheapest reliable freeze point.
    /// </summary>
    [HarmonyPatch(typeof(GameSettings), "GetInstance")]
    internal static class TimerFreezePatch
    {
        static GameSettings ownedSettings;
        static bool originalTimer;
        internal static void Restore()
        {
            if (ownedSettings != null) ownedSettings.UsePlaceTimer = originalTimer;
            ownedSettings = null;
        }
        private static void Postfix(GameSettings __instance)
        {
            // GetInstance() can return null very early in startup
            // (Resources.Load not ready) — never touch it then.
            if (Arena.SessionActive && __instance != null)
            {
                if (ownedSettings != __instance) { ownedSettings = __instance; originalTimer = __instance.UsePlaceTimer; }
                __instance.UsePlaceTimer = false;
            }
        }
    }

    /// <summary>
    /// Observe every game event flowing through the game's event bus.
    /// </summary>
    [HarmonyPatch(typeof(GameEvent.GameEventManager), "SendEvent")]
    internal static class EventSniffPatch
    {
        private static void Postfix(GameEvent.GameEvent e)
        {
            EventLog.Write(e);
        }
    }

    /// <summary>
    /// When Steam/backend is unavailable, RestoreCustomPortalInfo throws
    /// mid-initialization and the lobby never finishes loading (black fade
    /// stuck on screen). Swallow the exception so the setup flow completes.
    /// Custom-level portal restore is irrelevant offline anyway.
    /// </summary>
    [HarmonyPatch(typeof(LevelSelectController), "RestoreCustomPortalInfo")]
    internal static class PortalInfoFixPatch
    {
        private static System.Exception Finalizer(System.Exception __exception)
        {
            if (__exception != null)
            {
                Plugin.Log.LogWarning("[AIArena] suppressed RestoreCustomPortalInfo error (offline): " + __exception.Message);
                return null;
            }
            return null;
        }
    }

    /// <summary>
    /// Offline/broken saves can deserialize with null lists. Repair the
    /// main user's save data whenever anything asks for it.
    /// </summary>
    [HarmonyPatch(typeof(StatTracker), "GetSaveFileDataForMainUser")]
    internal static class SaveDataRepairPatch
    {
        private static void Postfix(SaveFileData __result)
        {
            if (__result != null && __result.portalSnapshotEntries == null)
            {
                Plugin.Log.LogWarning("[AIArena] repaired null portalSnapshotEntries in save data");
                __result.portalSnapshotEntries = new System.Collections.Generic.List<SaveFileData.PortalSnapshotEntry>();
            }
        }
    }

    /// <summary>
    /// Diagnostics: figure out exactly what is null when LaunchLevel
    /// fails offline.
    /// </summary>
    [HarmonyPatch(typeof(LevelSelectController), "LaunchLevel")]
    internal static class LaunchLevelDiagPatch
    {
        private static void Prefix(LevelSelectController __instance)
        {
            try
            {
                var flags = System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public;
                object snapshotPortals = typeof(LevelSelectController).GetField("snapshotPortals", flags)?.GetValue(__instance);
                Plugin.Log.LogInfo("[AIArena] LaunchLevel diag: hasAuthority=" + __instance.hasAuthority
                    + " snapshotPortals=" + (snapshotPortals == null ? "NULL" : "ok")
                    + " snapshotPortalInfo=" + (LevelSelectController.snapshotPortalInfo == null ? "NULL" : "ok")
                    + " statTracker=" + (StatTracker.Instance == null ? "NULL" : "ok"));
            }
            catch (System.Exception ex)
            {
                Plugin.Log.LogWarning("[AIArena] diag failed: " + ex.Message);
            }
        }

        private static System.Exception Finalizer(System.Exception __exception)
        {
            if (__exception != null)
            {
                Plugin.Log.LogError("[AIArena] LaunchLevel threw: " + __exception);
            }
            return __exception;
        }
    }

    /// <summary>
    /// Belt-and-braces placement freeze: the UsePlaceTimer flag alone did not
    /// stop the pick countdown in every code path. DoPlaceMode runs every
    /// frame during PLACE, so we top up placementTimer and reset the
    /// force-continue failsafe after each tick. The phase still advances
    /// normally once everyone has placed.
    /// </summary>
    [HarmonyPatch(typeof(VersusControl), "DoPlaceMode")]
    internal static class PlacePhaseFreezePatch
    {
        private static readonly System.Reflection.FieldInfo placementTimerField =
            typeof(VersusControl).GetField("placementTimer",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo forceContinueField =
            typeof(VersusControl).GetField("forcePlacePhaseContinueTimer",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);

        private static void Postfix(VersusControl __instance)
        {
            if (!Arena.SessionActive) return;
            placementTimerField?.SetValue(__instance, 999f);
            forceContinueField?.SetValue(__instance, 0f);
        }
    }

    /// <summary>
    /// LevelSelectController.Awake() returns early when Steam is offline,
    /// skipping essential initialization (snapshotPortalInfo, unlock arrays,
    /// lastInstance). Replay exactly those steps so the lobby works offline.
    /// </summary>
    [HarmonyPatch(typeof(LevelSelectController), "Awake")]
    internal static class LobbyAwakeFixPatch
    {
        private static readonly System.Reflection.BindingFlags Flags =
            System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance |
            System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Static;

        private static void Postfix(LevelSelectController __instance)
        {
            try
            {
                if (SteamManager.Initialized)
                {
                    return; // The original Awake completed its Steam path.
                }
                Plugin.Log.LogWarning("[AIArena] LevelSelectController.Awake cut short (Steam offline) — replaying skipped init");
                var t = typeof(LevelSelectController);

                object portals = t.GetField("snapshotPortals", Flags)?.GetValue(__instance);
                // The static portal cache survives scene changes. It cannot
                // tell us whether this new controller finished Awake.
                if (LevelSelectController.snapshotPortalInfo == null && portals is System.Array portalArray)
                {
                    LevelSelectController.snapshotPortalInfo = new CustomLevelPortal.SnapshotInfo[portalArray.Length];
                }

                t.GetField("lastInstance", Flags)?.SetValue(null, __instance);

                if (LoadingInterstitialSplash.Instance != null)
                {
                    LoadingInterstitialSplash.Instance.FadeOutAutomatically = false;
                    t.GetField("FadeOut", Flags)?.SetValue(__instance, LoadingInterstitialSplash.Instance);
                }

                InitUnlockArray(__instance, t, "OutfitUnlocks", UnlockInfoLibrary.Instance.AllOutfitUnlocks);
                InitUnlockArray(__instance, t, "CharacterUnlocks", UnlockInfoLibrary.Instance.AllCharacterUnlocks);
                InitUnlockArray(__instance, t, "LevelUnlocks", UnlockInfoLibrary.Instance.AllLevelUnlocks);

                t.GetMethod("GetFreeFormCamEnabled", Flags)?.Invoke(__instance, null);
            }
            catch (System.Exception ex)
            {
                Plugin.Log.LogError("[AIArena] LobbyAwakeFix failed: " + ex);
            }
        }

        private static void InitUnlockArray(LevelSelectController instance, System.Type t, string fieldName, UnLockInfo[] source)
        {
            if (source == null) return;
            var field = t.GetField(fieldName, Flags);
            if (field == null) return;
            if (field.GetValue(instance) is UnLockInfo[] existing && existing.Length == source.Length) return;
            var copy = new UnLockInfo[source.Length];
            source.CopyTo(copy, 0);
            field.SetValue(instance, copy);
        }
    }
}
