using HarmonyLib;

namespace AIArena
{
    // Disable(false) also hides the sprite. Hotseat spectators must stay visible
    // without re-enabling their physics, input, or participation in the round.
    [HarmonyPatch(typeof(Character), "LateUpdate")]
    internal static class ArenaCharacterDisplay
    {
        static void Postfix(Character __instance)
        {
            if (GoalCelebration.MaskOriginal(__instance)) return;
            if (!Arena.Armed || __instance.Enabled || __instance.Visible || __instance.isExtraCorpse) return;
            var player = __instance.AssociatedGamePlayer;
            if (player == null || player.CharacterInstance != __instance) return;
            var sprite = __instance.SpriteRenderer;
            if (sprite != null && !__instance.bodyHidden) sprite.enabled = true;
        }
    }
}
