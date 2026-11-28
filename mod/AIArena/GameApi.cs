using System;
using System.Collections;
using System.Collections.Generic;
using System.Text;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Gameplay-facing API: piece placement, bot input injection, map export,
    /// screenshots. Everything here runs on the Unity main thread (dispatched
    /// from ApiHost).
    /// </summary>
    internal static class GameApi
    {
        private static readonly System.Reflection.FieldInfo playerQueueField =
            typeof(GameControl).GetField("PlayerQueue",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public);

        private static readonly System.Reflection.FieldInfo cursorDisabledField =
            typeof(Cursor).GetField("disabled",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);

        private static readonly System.Reflection.FieldInfo boxPiecesField =
            typeof(PartyBox).GetField("pieces",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);

        private static readonly System.Reflection.FieldInfo bombExplodedField =
            typeof(Bomb).GetField("bombExploded",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public);

        public static GameControl CurrentGame()
        {
            LobbyManager lobby = LobbyManager.instance;
            return lobby != null ? lobby.CurrentGameController : null;
        }

        public static bool HasFinishedThisBox(int networkNumber)
        {
            GameControl gc = CurrentGame();
            if (gc == null || gc.Phase != GameControl.GamePhase.PLACE) return true;
            VersusControl vc = gc as VersusControl;
            if (vc == null || networkNumber < 1) return false;
            object raw = typeof(VersusControl).GetField("RemainingPlacements",
                System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)?.GetValue(vc);
            if (!(raw is int[] remaining) || networkNumber > remaining.Length) return false;
            PiecePlacementCursor cursor = null;
            foreach (GamePlayer gp in GetPlayers(gc))
            {
                if (gp != null && gp.networkNumber == networkNumber)
                {
                    cursor = gp.CursorInstance as PiecePlacementCursor;
                    break;
                }
            }
            if (cursor != null && cursor.Piece != null && !cursor.Piece.Placed) return false;
            bool anyAssigned = false;
            for (int i = 0; i < remaining.Length; i++)
            {
                if (remaining[i] > 0) { anyAssigned = true; break; }
            }
            // All zeros while the box is open means the counters have not been dealt.
            if (!anyAssigned && vc.PartyBoxStillActive) return false;
            return remaining[networkNumber - 1] <= 0;
        }

        public static List<GamePlayer> GetPlayers(GameControl gc)
        {
            if (gc != null && playerQueueField?.GetValue(gc) is IEnumerable<GamePlayer> players)
            {
                return new List<GamePlayer>(players);
            }
            return new List<GamePlayer>();
        }

        public static GamePlayer FindPlayer(int networkNumber)
        {
            foreach (GamePlayer gp in GetPlayers(CurrentGame()))
            {
                if (gp != null && gp.networkNumber == networkNumber) return gp;
            }
            return null;
        }

        // ---------------- placement ----------------

        /// <summary>
        /// Place a piece using the game's own network flow: pick from the
        /// party box (MsgPiecePicked), then place on the map (MsgPiecePlaced).
        /// Everything downstream (box closing, remaining-placement tracking,
        /// phase advance) then works exactly as if a human did it.
        /// </summary>
        public static IEnumerator PlacePieceOfficial(int playerNumber, string pieceName, float x, float y, float rotation, int slot, Action<string> onDone, uint netId = 0)
        {
            GameControl gc = CurrentGame();
            if (gc == null) { onDone(Error("no active game")); yield break; }
            if (gc.Phase != GameControl.GamePhase.PLACE) { onDone(Error("not in PLACE phase (current: " + gc.Phase + ")")); yield break; }
            GamePlayer gp = FindPlayer(playerNumber);
            if (gp == null) { onDone(Error("no such player: " + playerNumber)); yield break; }
            PiecePlacementCursor cursor = gp.CursorInstance as PiecePlacementCursor;
            if (cursor == null) { onDone(Error("player " + playerNumber + " has no placement cursor")); yield break; }

            VersusControl vc = gc as VersusControl;
            bool partyMode = GameSettings.GetInstance().GameMode == GameState.GameMode.PARTY && vc != null;

            // ---- step 1: pick from the party box if we don't hold a piece yet ----
            if (partyMode && cursor.Piece == null && vc.PartyBoxStillActive)
            {
                PickableBlock pickable = FindPartyBoxPickable(pieceName, slot, netId);
                if (pickable == null)
                {
                    onDone("{\"ok\":false,\"error\":\"piece not available in this box: " + Esc(pieceName) + " (see /box)\",\"reasonCode\":\"piece_unavailable\",\"reason\":\"这件道具已被领取或不属于当前箱子，请重新查看可选道具。\"}");
                    yield break;
                }

                // Host-local pick: the placement cursor listens for PickBlockEvent
                // and hands itself the piece. Firing it directly is exactly what
                // the server's network handler would do (PartyBox.OnPiecePicked).
                pickable.Disable();
                foreach (PartyPickCursor pc in UnityEngine.Object.FindObjectsOfType<PartyPickCursor>())
                {
                    if (pc.AssociatedGamePlayer != null && pc.AssociatedGamePlayer.networkNumber == playerNumber)
                    {
                        pc.Freeze();
                        pc.Disable();
                    }
                }
                GameEvent.GameEventManager.SendEvent(new GameEvent.PickBlockEvent(playerNumber, pickable));

                float waited = 0f;
                while (cursor.Piece == null && waited < 10f)
                {
                    waited += Time.unscaledDeltaTime;
                    yield return null;
                }
                if (cursor.Piece == null) { onDone(Error("pick timed out — cursor never received the piece")); yield break; }
            }

            // ---- creative/freeplay fallback: no box, spawn directly ----
            if (cursor.Piece == null && !partyMode)
            {
                GameObject prefab = FindPiecePrefab(pieceName);
                if (prefab == null) { onDone(Error("unknown piece: " + pieceName + " (see /pieces)")); yield break; }
                GameObject obj = UnityEngine.Object.Instantiate(prefab, new Vector3(x, y, 0f), Quaternion.Euler(0f, 0f, rotation));
                Placeable direct = obj.GetComponent<Placeable>();
                GameState.GetInstance().IncrementPieceCount(direct.Name);
                direct.Place(playerNumber, sendEvent: true, false);
                Rigidbody2D rb = obj.GetComponent<Rigidbody2D>();
                if (rb != null) rb.isKinematic = true;
                obj.layer = 9;
                direct.Tint();
                onDone("{\"ok\":true,\"piece\":\"" + Esc(direct.Name) + "\",\"id\":" + direct.ID + ",\"mode\":\"direct\"}");
                yield break;
            }

            if (cursor.Piece == null) { onDone(Error("no piece in hand and party box already closed")); yield break; }

            // The box closing is not required: a disabled cursor is enabled
            // below. Wait only briefly so a box that is already closing can
            // finish the official path. Do not block the HTTP call for the
            // old 30s — clients time out and the piece still lands.
            float boxWait = 0f;
            while (partyMode && vc.PartyBoxStillActive && boxWait < 4f)
            {
                boxWait += Time.unscaledDeltaTime;
                yield return null;
            }

            // While the party box is open the placement cursor is disabled, and
            // a disabled cursor's FixedUpdate never steers the piece — it would
            // stay wherever the box spawned it. Other players can keep the box
            // open indefinitely, so enable the cursor ourselves. Enable() also
            // unfreezes, so Freeze() must come after.
            if (cursorDisabledField != null && (bool)cursorDisabledField.GetValue(cursor))
            {
                Plugin.Log.LogInfo("[place] cursor disabled (box still open) — enabling forcibly");
                cursor.Enable();
            }

            // Freeze the cursor while aiming: Cursor.Update/LateUpdate drags it
            // toward the mouse every frame, which used to fling pieces to wherever
            // the pointer sat. PiecePlacementCursor.FixedUpdate only checks
            // disabled/waitingForFixedUpdate, so it still snaps the piece to the
            // frozen cursor. heldPositionOffset must be zeroed too: the piece
            // snaps to Round(cursor + heldPositionOffset) + pieceOffset.
            cursor.Freeze();
            cursor.NetworkheldPositionOffset = Vector3.zero;

            Placeable piece = cursor.Piece;
            int appliedRot = PieceDirections.ApplyOrientation(piece, rotation, callFlip: true);
            Vector3 offset = piece.GetTransformedPlacementOffset();
            Plugin.Log.LogInfo("[place] piece=" + Label(piece) + " ori=" + piece.Orientation + " req=(" + x + "," + y + ") rot=" + appliedRot + " scale=" + piece.transform.localScale + " offset=(" + offset.x.ToString("F2") + "," + offset.y.ToString("F2") + ") cursorBefore=" + cursor.transform.position + " frozen=" + cursor.Frozen);
            // The cursor overwrites the piece position every physics step,
            // snapping to Round(cursor) + the piece's own offset.
            cursor.transform.position = new Vector3(x - offset.x, y - offset.y, cursor.transform.position.z);
            yield return new WaitForFixedUpdate();
            yield return new WaitForFixedUpdate();

            Bomb bomb = piece as Bomb;
            int bombTargetsBefore = 0;
            if (bomb != null)
            {
                if (!bomb.bombArmed)
                {
                    bomb.EnablePlacement(true);
                    yield return new WaitForFixedUpdate();
                }
                if (bomb.Killzone != null)
                {
                    bool prevHitTriggers = Physics2D.queriesHitTriggers;
                    bool prevStartInside = Physics2D.queriesStartInColliders;
                    try
                    {
                        Physics2D.queriesHitTriggers = true;
                        Physics2D.queriesStartInColliders = true;
                        bomb.Killzone.RecalculateBlocks();
                    }
                    finally
                    {
                        Physics2D.queriesHitTriggers = prevHitTriggers;
                        Physics2D.queriesStartInColliders = prevStartInside;
                    }
                    bombTargetsBefore = bomb.Killzone.InBlastZone != null ? bomb.Killzone.InBlastZone.Count : 0;
                }
                Plugin.Log.LogInfo("[place] bomb pre-detonate: armed=" + bomb.bombArmed + " killzoneTargets=" + bombTargetsBefore + " pos=" + piece.transform.position);
            }

            Plugin.Log.LogInfo("[place] after snap: cursor=" + cursor.transform.position + " piece=" + piece.transform.position + " heldOff=" + cursor.NetworkheldPositionOffset + " canPlace=" + piece.CanPlace());
            if (!piece.CanPlace())
            {
                Vector3 at = piece.transform.position;
                cursor.Unfreeze();
                onDone(PlacementFeedback.Describe("cannot place " + Label(piece) + " at snapped (" + at.x.ToString("F2") + "," + at.y.ToString("F2") + "); requested (" + x + "," + y + "). Piece still in hand", piece, x, y, appliedRot));
                yield break;
            }

            // Snapshot metadata before sending PiecePlaced: Bombs self-destruct inside FinishExplode -> DestroySelf -> Disable (which resets Placed=false!).
            string pieceNameSnap = piece.Name;
            string pieceLabelSnap = Label(piece);
            int pieceIdSnap = piece.ID;
            Vector3 snapPos = piece.transform.position;
            Vector3 snapScale = piece.transform.localScale;
            int snapCanonRot = PieceDirections.CurrentCanonicalRot(piece);
            string snapOrientation = piece.Orientation.ToString();
            string snapEffects = PieceDirections.Current(piece);
            string snapBounds = BoundsJson(piece);

            MsgPiecePlaced placeMsg = new MsgPiecePlaced
            {
                PlayerNumber = playerNumber,
                PiecePosition = snapPos,
                PieceScale = snapScale,
                PieceRotation = piece.transform.rotation,
                PieceID = pieceIdSnap,
                PieceWasMoved = piece.Placed
            };
            UnityEngine.Networking.NetworkManager.singleton.client.Send(NetMsgTypes.PiecePlaced, placeMsg);

            float placeWait = 0f;
            bool confirmed = false;
            if (bomb != null)
            {
                // WaitForPlacement runs 3 FixedUpdates before calling Bomb.Place(); keep killzone populated and confirm on detonation/destruction.
                bool recalcDone = false;
                while (placeWait < 6.5f)
                {
                    bool goneOrMarked = (piece == null) || piece.MarkedForDestruction || piece.Placed;
                    bool exploded = false;
                    if (!goneOrMarked && bombExplodedField != null)
                    {
                        try { exploded = (bool)bombExplodedField.GetValue(bomb); } catch { }
                    }
                    if (!recalcDone && !goneOrMarked && !exploded && placeWait >= 0.04f && bomb.Killzone != null &&
                        (bomb.Killzone.InBlastZone == null || bomb.Killzone.InBlastZone.Count == 0))
                    {
                        recalcDone = true;
                        bool prevHit = Physics2D.queriesHitTriggers;
                        bool prevStart = Physics2D.queriesStartInColliders;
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
                        if (bomb.Killzone.InBlastZone != null && bomb.Killzone.InBlastZone.Count > bombTargetsBefore)
                            bombTargetsBefore = bomb.Killzone.InBlastZone.Count;
                    }
                    if (goneOrMarked || (exploded && cursor.Piece != piece))
                    {
                        confirmed = true;
                        break;
                    }
                    placeWait += Time.unscaledDeltaTime;
                    yield return null;
                }
                // Let DestroySelfIn(0..0.6s) finish removing blasted targets before returning so /map reflects the cleared board.
                if (confirmed && bombTargetsBefore > 0)
                {
                    float settle = 0f;
                    while (settle < 0.8f)
                    {
                        settle += Time.unscaledDeltaTime;
                        yield return null;
                    }
                }
            }
            else
            {
                while (piece != null && !piece.Placed && placeWait < 10f)
                {
                    placeWait += Time.unscaledDeltaTime;
                    yield return null;
                }
                confirmed = piece != null && piece.Placed;
            }
            cursor.Unfreeze();
            if (!confirmed) { onDone(Error("placement not confirmed by server")); yield break; }

            var ci = System.Globalization.CultureInfo.InvariantCulture;
            Vector3 finalPos = piece != null ? piece.transform.position : snapPos;
            int finalCanonRot = piece != null ? PieceDirections.CurrentCanonicalRot(piece) : snapCanonRot;
            Vector3 finalScale = piece != null ? piece.transform.localScale : snapScale;
            string finalEffects = piece != null ? PieceDirections.Current(piece) : snapEffects;
            string finalBounds = piece != null ? BoundsJson(piece) : snapBounds;
            Plugin.Log.LogInfo("[place] confirmed: " + pieceLabelSnap + " at " + finalPos + " rot=" + finalCanonRot + " scale=" + finalScale + (bomb != null ? (" detonated=True blastTargets=" + bombTargetsBefore) : ""));
            onDone("{\"ok\":true,\"piece\":\"" + Esc(pieceNameSnap) + "\",\"id\":" + pieceIdSnap +
                   ",\"requested\":[" + x.ToString("F2", ci) + "," + y.ToString("F2", ci) + "]" +
                   ",\"pos\":[" + finalPos.x.ToString("F2", ci) + "," + finalPos.y.ToString("F2", ci) + "]" +
                   ",\"rot\":" + finalCanonRot +
                   ",\"orientation\":\"" + snapOrientation + "\"" +
                   ",\"flipX\":" + (finalScale.x < 0f ? "true" : "false") +
                   ",\"flipY\":" + (finalScale.y < 0f ? "true" : "false") +
                   (bomb != null ? (",\"detonated\":true,\"blastTargets\":" + bombTargetsBefore) : "") +
                   ",\"effects\":" + finalEffects +
                   finalBounds + "}");
        }

        public static void SkipPlacement(int playerNumber)
        {
            GamePlayer gp = FindPlayer(playerNumber);
            PiecePlacementCursor cursor = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
            if (cursor != null && cursor.Piece != null)
            {
                UnityEngine.Object.Destroy(cursor.Piece.gameObject);
                cursor.SetPiece(null);
            }
            CloseBoxIfStillPicking(playerNumber);
            MsgPiecePlaced skip = new MsgPiecePlaced
            {
                PlayerNumber = playerNumber,
                PiecePosition = Vector3.zero,
                PieceScale = Vector3.zero,
                PieceRotation = Quaternion.identity,
                PieceID = 0
            };
            if (UnityEngine.Networking.NetworkManager.singleton != null && UnityEngine.Networking.NetworkManager.singleton.client != null)
            {
                UnityEngine.Networking.NetworkManager.singleton.client.Send(NetMsgTypes.PiecePlaced, skip);
            }
        }

        private static void CloseBoxIfStillPicking(int playerNumber)
        {
            VersusControl vc = CurrentGame() as VersusControl;
            PartyBox box = vc != null ? vc.PartyBox : null;
            if (box == null || !box.IsStillActive) return;
            foreach (PartyPickCursor pc in UnityEngine.Object.FindObjectsOfType<PartyPickCursor>())
            {
                if (pc.AssociatedGamePlayer == null || pc.AssociatedGamePlayer.networkNumber != playerNumber) continue;
                if (!pc.Picking) return;
                pc.Freeze();
                pc.Disable();
                var field = typeof(PartyBox).GetField("remainingPickingCursor",
                    System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
                int left = 0;
                if (field != null && field.GetValue(box) is int cur) left = cur - 1;
                if (field != null) field.SetValue(box, left);
                if (left <= 0)
                {
                    var msg = new MsgPartyBoxOpen { IsOpen = false };
                    UnityEngine.Networking.NetworkServer.SendToAll(NetMsgTypes.PartyBoxOpen, msg);
                    box.Hide();
                }
                return;
            }
        }

        internal static IList<PickableBlock> CurrentBoxPieces()
        {
            var vc = CurrentGame() as VersusControl;
            var box = vc != null ? vc.PartyBox : null;
            return box != null && box.IsStillActive ? boxPiecesField?.GetValue(box) as IList<PickableBlock> : null;
        }

        internal static bool CanPick(PickableBlock pb)
        {
            // Disable() hides an already claimed object without deactivating it.
            return pb != null && pb.netId.Value != 0 && pb.gameObject.activeInHierarchy &&
                pb.NetworkVisible && pb.InPartybox && pb.placeablePrefab != null &&
                pb.placeablePrefab.GetComponent<Placeable>() != null;
        }

        internal static PickableBlock FindPartyBoxPickable(string name, int slot, uint netId)
        {
            var pieces = CurrentBoxPieces();
            if (pieces == null) return null;
            string wanted = (name ?? "").ToLowerInvariant();
            PickableBlock best = null;
            for (int index = 0; index < pieces.Count; index++)
            {
                PickableBlock pb = pieces[index];
                if (netId != 0 && (pb == null || pb.netId.Value != netId)) continue;
                if (slot >= 0 && index != slot) continue;
                if (!CanPick(pb)) continue;
                Placeable p = pb.placeablePrefab.GetComponent<Placeable>();
                if (netId != 0 || slot >= 0)
                {
                    if (wanted.Length > 0 && !NameMatches(p, wanted)) return null;
                    return pb;
                }
                if (string.Equals(p.Name, name, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(p.UsefulName, name, StringComparison.OrdinalIgnoreCase))
                {
                    return pb;
                }
                if (wanted.Length > 0 && best == null &&
                    ((p.Name ?? "").ToLowerInvariant().Contains(wanted) || (p.UsefulName ?? "").ToLowerInvariant().Contains(wanted)))
                {
                    best = pb;
                }
            }
            return best;
        }

        private static bool NameMatches(Placeable p, string wantedLower)
        {
            string n = (p.Name ?? "").ToLowerInvariant();
            string u = (p.UsefulName ?? "").ToLowerInvariant();
            if (n == wantedLower || u == wantedLower) return true;
            if (n.Length > 0 && (n.Contains(wantedLower) || wantedLower.Contains(n))) return true;
            if (u.Length > 0 && (u.Contains(wantedLower) || wantedLower.Contains(u))) return true;
            return false;
        }

        public static string ListBoxOfferings()
        {
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            var sb = new StringBuilder("{\"box\":[");
            bool first = true;
            var pieces = CurrentBoxPieces();
            for (int slot = 0; pieces != null && slot < pieces.Count; slot++)
            {
                PickableBlock pb = pieces[slot];
                if (!CanPick(pb)) continue;
                Placeable p = pb.placeablePrefab.GetComponent<Placeable>();
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"slot\":").Append(slot)
                  .Append(",\"netId\":").Append(pb.netId.Value)
                  .Append(",\"name\":\"").Append(Esc(p.Name))
                  .Append("\",\"display\":\"").Append(Esc(Label(p))).Append("\"")
                  .Append(BoundsJson(p)).Append(",\"metadata\":").Append(PieceMetadata.Json(p)).Append('}');
            }
            sb.Append(']');
            VersusControl vc = CurrentGame() as VersusControl;
            bool open = vc != null && vc.PartyBoxStillActive;
            int left = 0;
            if (vc != null)
            {
                object v = typeof(VersusControl).GetField("remainingPartyBoxes",
                    System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)?.GetValue(vc);
                if (v is int n) left = n;
            }
            sb.Append(",\"open\":").Append(open ? "true" : "false");
            sb.Append(",\"boxesLeft\":").Append(left);
            sb.Append(",\"holding\":[");
            bool hf = true;
            foreach (GamePlayer gp in GetPlayers(CurrentGame()))
            {
                PiecePlacementCursor cur = gp != null ? gp.CursorInstance as PiecePlacementCursor : null;
                if (cur == null || cur.Piece == null) continue;
                if (!hf) sb.Append(',');
                hf = false;
                Vector3 hp = cur.Piece.transform.position;
                sb.Append("{\"player\":").Append(gp.networkNumber)
                  .Append(",\"piece\":\"").Append(Esc(cur.Piece.Name)).Append("\"")
                  .Append(",\"x\":").Append(hp.x.ToString("F2", ci))
                  .Append(",\"y\":").Append(hp.y.ToString("F2", ci)).Append('}');
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private static GameObject FindPiecePrefab(string name)
        {
            string wanted = name.ToLowerInvariant();
            GameObject best = null;
            foreach (GameObject go in PlaceableMetadataList.Instance.allBlockPrefabs)
            {
                Placeable p = go.GetComponent<Placeable>();
                if (p == null) continue;
                if (string.Equals(p.Name, name, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(p.UsefulName, name, StringComparison.OrdinalIgnoreCase))
                {
                    return go;
                }
                if (best == null && (p.Name.ToLowerInvariant().Contains(wanted) || p.UsefulName.ToLowerInvariant().Contains(wanted)))
                {
                    best = go;
                }
            }
            return best;
        }

        public static string ListPieces()
        {
            var sb = new StringBuilder("{\"pieces\":[");
            bool first = true;
            foreach (GameObject go in PlaceableMetadataList.Instance.allBlockPrefabs)
            {
                Placeable p = go.GetComponent<Placeable>();
                if (p == null) continue;
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"name\":\"").Append(Esc(p.Name)).Append("\",\"display\":\"").Append(Esc(Label(p))).Append("\"")
                    .Append(BoundsJson(p)).Append(",\"metadata\":").Append(PieceMetadata.Json(p)).Append('}');
            }
            sb.Append("]}");
            return sb.ToString();
        }

        // ---------------- bot input ----------------

        private static readonly Dictionary<int, Dictionary<string, bool>> heldKeys = new Dictionary<int, Dictionary<string, bool>>();

        public static string SendInput(int playerNumber, string key, bool pressed)
        {
            GamePlayer gp = FindPlayer(playerNumber);
            if (gp == null) return Error("no such player: " + playerNumber);
            Character ch = gp.CharacterInstance;
            if (ch == null) return Error("player " + playerNumber + " has no character yet");

            InputEvent.InputKey k;
            switch (key.ToLowerInvariant())
            {
                case "left": k = InputEvent.InputKey.Left; break;
                case "right": k = InputEvent.InputKey.Right; break;
                case "up": k = InputEvent.InputKey.Up; break;
                case "down": k = InputEvent.InputKey.Down; break;
                case "jump": k = InputEvent.InputKey.Jump; break;
                case "sprint": k = InputEvent.InputKey.Sprint; break;
                case "suicide": k = InputEvent.InputKey.Suicide; break;
                default: return Error("unknown key: " + key + " (left/right/up/down/jump/sprint/suicide)");
            }

            int mask = 1 << (playerNumber - 1);
            ch.ReceiveEvent(new InputEvent(mask, k, pressed, true));
            ch.ReceiveEvent(new InputEvent(mask, k, pressed, false));

            if (!heldKeys.TryGetValue(playerNumber, out var held))
            {
                held = new Dictionary<string, bool>();
                heldKeys[playerNumber] = held;
            }
            held[key.ToLowerInvariant()] = pressed;
            return "{\"ok\":true,\"player\":" + playerNumber + ",\"key\":\"" + key + "\",\"pressed\":" + (pressed ? "true" : "false") + "}";
        }

        public static string StopAll(int playerNumber)
        {
            foreach (string key in new[] { "left", "right", "up", "down", "jump", "sprint" })
            {
                SendInput(playerNumber, key, false);
            }
            return "{\"ok\":true,\"player\":" + playerNumber + ",\"stopped\":true}";
        }

        // ---------------- map export ----------------

        public static string ExportMap()
        {
            GameControl gc = CurrentGame();
            if (gc == null) return Error("no active game");
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            var sb = new StringBuilder(4096);
            sb.Append("{\"level\":\"").Append(UnityEngine.SceneManagement.SceneManager.GetActiveScene().name).Append("\"");
            sb.Append(",\"phase\":\"").Append(gc.Phase).Append("\"");

            int fixedLayer = LayerMask.NameToLayer("Fixed");
            sb.Append(",\"terrain\":[");
            bool first = true;
            foreach (Collider2D col in UnityEngine.Object.FindObjectsOfType<Collider2D>())
            {
                if (col.gameObject.layer != fixedLayer || !col.isActiveAndEnabled) continue;
                Bounds b = col.bounds;
                if (b.size.x > 200f || b.size.y > 200f) continue; // skip giant catch-all colliders
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"x\":").Append(b.center.x.ToString("F2", ci))
                  .Append(",\"name\":\"").Append(Esc(col.gameObject.name)).Append('"')
                  .Append(",\"y\":").Append(b.center.y.ToString("F2", ci))
                  .Append(",\"w\":").Append(b.size.x.ToString("F2", ci))
                  .Append(",\"h\":").Append(b.size.y.ToString("F2", ci))
                  .Append(",\"occupiedBounds\":[").Append(b.min.x.ToString("F2", ci)).Append(',')
                  .Append(b.min.y.ToString("F2", ci)).Append(',')
                  .Append(b.max.x.ToString("F2", ci)).Append(',')
                  .Append(b.max.y.ToString("F2", ci)).Append(']')
                  .Append(",\"rot\":").Append(col.transform.eulerAngles.z.ToString("F1", ci))
                  .Append(",\"type\":\"").Append(col.GetType().Name).Append('"')
                  .Append(",\"isTrigger\":").Append(col.isTrigger ? "true" : "false")
                  .Append(",\"collisionTags\":\"").Append(Esc(col.GetComponent<CollisionTag>() is CollisionTag tag ? PieceAuditLab.DecodeTagCsv(tag.bitMask) : "")).Append("\"}");
            }
            sb.Append(']');

            sb.Append(",\"pieces\":[");
            first = true;
            foreach (Placeable p in Placeable.AllPlaceables)
            {
                if (p == null || !p.Placed) continue;
                Vector3 pos = p.transform.position;
                if (IsJunkMapPiece(p, pos)) continue;
                if (!first) sb.Append(',');
                first = false;
                int canonRot = PieceDirections.CurrentCanonicalRot(p);
                sb.Append("{\"name\":\"").Append(Esc(Label(p))).Append("\"")
                  .Append(",\"sourceName\":\"").Append(Esc(p.Name)).Append("\"")
                  .Append(",\"category\":\"").Append(p.Category).Append("\"")
                  .Append(",\"killType\":\"").Append(Esc(p.KillType ?? "")).Append("\"")
                  .Append(",\"x\":").Append(pos.x.ToString("F2", ci))
                  .Append(",\"y\":").Append(pos.y.ToString("F2", ci))
                  .Append(",\"rot\":").Append(canonRot)
                  .Append(",\"orientation\":\"").Append(p.Orientation).Append("\"")
                  .Append(",\"flipX\":").Append(p.transform.localScale.x < 0f ? "true" : "false")
                  .Append(",\"flipY\":").Append(p.transform.localScale.y < 0f ? "true" : "false")
                  .Append(",\"effects\":").Append(PieceDirections.Current(p))
                  .Append(BoundsJson(p)).Append(",\"geometry\":").Append(PieceGeometry.Json(p));
                AppendPieceMechanics(sb, p, ci);
                sb.Append('}');
            }
            sb.Append(']');

            if (TryGoal(gc, out Vector3 goalPos))
            {
                sb.Append(",\"goal\":{\"x\":").Append(goalPos.x.ToString("F2", ci)).Append(",\"y\":").Append(goalPos.y.ToString("F2", ci)).Append('}');
            }
            AppendBody(sb, gc, ci);
            AppendPhysics(sb, gc, ci);
            if (gc.LevelLayout != null)
            {
                Vector3 spawn = gc.LevelLayout.GetSpawnPosition(0f);
                sb.Append(",\"spawn\":{\"x\":").Append(spawn.x.ToString("F2", ci))
                  .Append(",\"y\":").Append(spawn.y.ToString("F2", ci)).Append('}');
            }

            sb.Append(",\"players\":[");
            first = true;
            foreach (GamePlayer gp in GetPlayers(gc))
            {
                if (gp == null) continue;
                if (!first) sb.Append(',');
                first = false;
                sb.Append("{\"num\":").Append(gp.networkNumber);
                if (gp.CharacterInstance != null)
                {
                    Vector3 cp = gp.CharacterInstance.transform.position;
                    if (cp.sqrMagnitude > 40000f)
                    {
                        sb.Append(",\"parked\":true");
                    }
                    else
                    {
                        sb.Append(",\"x\":").Append(cp.x.ToString("F2", ci)).Append(",\"y\":").Append(cp.y.ToString("F2", ci));
                        sb.Append(",\"dead\":").Append(gp.CharacterInstance.Dead ? "true" : "false");
                    }
                }
                sb.Append('}');
            }
            sb.Append("]}");
            return sb.ToString();
        }

        // ---------------- screenshot ----------------

        public static byte[] lastScreenshot;
        public static string lastScreenshotInfo = "{}";
        public static string lastScreenshotMime = "image/png";
        public static bool screenshotRequested;
        public static string shotView = "level";
        public static int shotLong = 0;
        public static string shotFormat = "png";
        public static int shotQuality = 78;
        public static readonly System.Threading.ManualResetEventSlim screenshotDone = new System.Threading.ManualResetEventSlim(false);
        public const float GridSpacing = 5f;
        static byte[] cleanGameScreenshot;
        static string cleanGameScreenshotInfo = "{}";
        static string cleanGameScreenshotMime = "image/png";
        public static bool screenshotHeld;

        public static IEnumerator CaptureScreenshot()
        {
            bool gameView = shotView == "game";
            yield return new WaitForEndOfFrame();
            try
            {
                screenshotHeld = gameView && (HudPanel.Open || HudPanel.CaptureBlocked);
                if (screenshotHeld)
                {
                    // Hold a clean frame instead of blinking the operator panel at capture rate.
                    lastScreenshot = cleanGameScreenshot;
                    lastScreenshotInfo = cleanGameScreenshotInfo;
                    lastScreenshotMime = cleanGameScreenshotMime;
                }
                else if (gameView)
                {
                    CaptureGameView();
                    cleanGameScreenshot = lastScreenshot;
                    cleanGameScreenshotInfo = lastScreenshotInfo;
                    cleanGameScreenshotMime = lastScreenshotMime;
                }
                else CaptureLevelView();
            }
            catch (Exception ex)
            {
                lastScreenshot = null;
                lastScreenshotInfo = Error("screenshot failed: " + ex.Message);
            }
            finally
            {
                HudPanel.HideForCapture = false;
                screenshotDone.Set();
            }
        }

        private static void CaptureGameView()
        {
            try
            {
                Texture2D tex = ScreenCapture.CaptureScreenshotAsTexture();
                if (tex != null && shotLong >= 256)
                {
                    int maxDim = Mathf.Max(tex.width, tex.height);
                    if (maxDim > shotLong)
                    {
                        float scale = shotLong / (float)maxDim;
                        int dstW = Mathf.Max(2, Mathf.RoundToInt(tex.width * scale));
                        int dstH = Mathf.Max(2, Mathf.RoundToInt(tex.height * scale));
                        RenderTexture rt = RenderTexture.GetTemporary(dstW, dstH, 0, RenderTextureFormat.ARGB32);
                        RenderTexture prev = RenderTexture.active;
                        try
                        {
                            Graphics.Blit(tex, rt);
                            RenderTexture.active = rt;
                            var resized = new Texture2D(dstW, dstH, TextureFormat.RGB24, false);
                            resized.ReadPixels(new Rect(0, 0, dstW, dstH), 0, 0);
                            resized.Apply(false, false);
                            UnityEngine.Object.Destroy(tex);
                            tex = resized;
                        }
                        finally
                        {
                            RenderTexture.active = prev;
                            RenderTexture.ReleaseTemporary(rt);
                        }
                    }
                }
                Camera cam = ZoomCamera.CurrentZoomCamera != null ? ZoomCamera.CurrentZoomCamera : Camera.main;
                var ci = System.Globalization.CultureInfo.InvariantCulture;
                if (cam != null)
                {
                    // The live game camera is perspective; orthographicSize is
                    // only valid for our separate level overview camera.
                    var plane = new Plane(Vector3.forward, Vector3.zero);
                    var lowerRay = cam.ViewportPointToRay(Vector3.zero);
                    var upperRay = cam.ViewportPointToRay(Vector3.one);
                    plane.Raycast(lowerRay, out float lowerDistance);
                    plane.Raycast(upperRay, out float upperDistance);
                    Vector3 lower = lowerRay.GetPoint(lowerDistance), upper = upperRay.GetPoint(upperDistance);
                    float left = lower.x, right = upper.x, bottom = lower.y, top = upper.y;

                    lastScreenshotInfo = "{\"view\":\"game\",\"left\":" + left.ToString("F2", ci) + ",\"right\":" + right.ToString("F2", ci)
                        + ",\"bottom\":" + bottom.ToString("F2", ci) + ",\"top\":" + top.ToString("F2", ci)
                        + ",\"gridSpacing\":0"
                        + ",\"width\":" + tex.width + ",\"height\":" + tex.height + "}";
                    var positions = new StringBuilder();
                    positions.Append(",\"positions\":[");
                    bool first = true;
                    foreach (var gp in GetPlayers(CurrentGame()))
                    {
                        if (gp == null || gp.CharacterInstance == null) continue;
                        var pos = gp.CharacterInstance.transform.position;
                        if (!first) positions.Append(',');
                        first = false;
                        positions.Append('[').Append(gp.networkNumber).Append(',').Append(pos.x.ToString("F3", ci)).Append(',').Append(pos.y.ToString("F3", ci)).Append(']');
                    }
                    var origin = cam.WorldToViewportPoint(Vector3.zero);
                    var axisX = cam.WorldToViewportPoint(Vector3.right) - origin;
                    var axisY = cam.WorldToViewportPoint(Vector3.up) - origin;
                    positions.Append("],\"projection\":[").Append(origin.x.ToString("F6", ci)).Append(',')
                        .Append(axisX.x.ToString("F6", ci)).Append(',').Append(axisY.x.ToString("F6", ci)).Append(',')
                        .Append((1 - origin.y).ToString("F6", ci)).Append(',').Append((-axisX.y).ToString("F6", ci)).Append(',')
                        .Append((-axisY.y).ToString("F6", ci)).Append("]}");
                    lastScreenshotInfo = lastScreenshotInfo.Substring(0, lastScreenshotInfo.Length - 1) + positions;
                }
                bool wantJpg = string.Equals(shotFormat, "jpg", StringComparison.OrdinalIgnoreCase)
                    || string.Equals(shotFormat, "jpeg", StringComparison.OrdinalIgnoreCase);
                lastScreenshot = wantJpg ? tex.EncodeToJPG(Mathf.Clamp(shotQuality, 40, 95)) : tex.EncodeToPNG();
                lastScreenshotMime = wantJpg ? "image/jpeg" : "image/png";
                UnityEngine.Object.Destroy(tex);
            }
            catch (Exception ex)
            {
                lastScreenshot = null;
                lastScreenshotInfo = Error("screenshot failed: " + ex.Message);
            }
        }

        private static void CaptureLevelView()
        {
            Bounds bounds = LevelBounds();
            Camera src = ZoomCamera.CurrentZoomCamera != null ? ZoomCamera.CurrentZoomCamera : Camera.main;
            int width = 1600;
            int height = 900;
            if (shotLong >= 256 && shotLong < width)
            {
                height = Mathf.Max(144, Mathf.RoundToInt(height * (shotLong / (float)width)));
                width = shotLong;
            }
            float aspect = width / (float)height;
            Vector3 center = bounds.center;
            float halfH = Mathf.Max(bounds.extents.y + 2f, (bounds.extents.x + 2f) / aspect);
            float halfW = halfH * aspect;
            float left = center.x - halfW, right = center.x + halfW;
            float bottom = center.y - halfH, top = center.y + halfH;

            var go = new GameObject("AIArenaShotCam");
            var cam = go.AddComponent<Camera>();
            cam.enabled = false;
            cam.orthographic = true;
            cam.orthographicSize = halfH;
            cam.clearFlags = CameraClearFlags.SolidColor;
            cam.backgroundColor = new Color(0.53f, 0.81f, 0.98f, 1f);
            cam.nearClipPlane = src != null ? src.nearClipPlane : 0.3f;
            cam.farClipPlane = src != null ? src.farClipPlane : 100f;
            if (src != null)
            {
                cam.cullingMask = src.cullingMask;
                cam.transform.rotation = src.transform.rotation;
                cam.transform.position = new Vector3(center.x, center.y, src.transform.position.z);
            }
            else
            {
                cam.transform.position = new Vector3(center.x, center.y, -20f);
            }

            var rt = new RenderTexture(width, height, 24);
            cam.targetTexture = rt;
            cam.Render();
            RenderTexture.active = rt;
            var tex = new Texture2D(width, height, TextureFormat.RGB24, false);
            tex.ReadPixels(new Rect(0, 0, width, height), 0, 0);
            RenderTexture.active = null;
            cam.targetTexture = null;
            UnityEngine.Object.Destroy(rt);
            UnityEngine.Object.Destroy(go);

            Color minor = new Color(1f, 1f, 1f, 0.55f);
            Color major = new Color(1f, 0.25f, 0.25f, 0.9f);
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            for (float wx = Mathf.Ceil(left / GridSpacing) * GridSpacing; wx <= right; wx += GridSpacing)
            {
                int px = Mathf.RoundToInt((wx - left) / (right - left) * (width - 1));
                bool isMajor = Mathf.Abs(wx % (GridSpacing * 2f)) < 0.01f;
                DrawVLine(tex, px, isMajor ? major : minor);
            }
            for (float wy = Mathf.Ceil(bottom / GridSpacing) * GridSpacing; wy <= top; wy += GridSpacing)
            {
                int py = Mathf.RoundToInt((wy - bottom) / (top - bottom) * (height - 1));
                bool isMajor = Mathf.Abs(wy % (GridSpacing * 2f)) < 0.01f;
                DrawHLine(tex, py, isMajor ? major : minor);
            }
            tex.Apply();
            bool wantJpg = string.Equals(shotFormat, "jpg", StringComparison.OrdinalIgnoreCase)
                || string.Equals(shotFormat, "jpeg", StringComparison.OrdinalIgnoreCase);
            lastScreenshot = wantJpg ? tex.EncodeToJPG(Mathf.Clamp(shotQuality, 40, 95)) : tex.EncodeToPNG();
            lastScreenshotMime = wantJpg ? "image/jpeg" : "image/png";
            UnityEngine.Object.Destroy(tex);
            lastScreenshotInfo = "{\"view\":\"level\",\"left\":" + left.ToString("F2", ci)
                + ",\"right\":" + right.ToString("F2", ci)
                + ",\"bottom\":" + bottom.ToString("F2", ci)
                + ",\"top\":" + top.ToString("F2", ci)
                + ",\"gridSpacing\":" + GridSpacing.ToString("F1", ci)
                + ",\"width\":" + width + ",\"height\":" + height + "}";
        }

        private static Bounds LevelBounds()
        {
            bool any = false;
            Bounds bounds = new Bounds(Vector3.zero, Vector3.one);
            int fixedLayer = LayerMask.NameToLayer("Fixed");
            void Encapsulate(Vector3 p)
            {
                if (!any) { bounds = new Bounds(p, Vector3.zero); any = true; }
                else bounds.Encapsulate(p);
            }
            foreach (Collider2D col in UnityEngine.Object.FindObjectsOfType<Collider2D>())
            {
                if (col.gameObject.layer != fixedLayer || !col.isActiveAndEnabled) continue;
                if (col.bounds.size.x > 80f || col.bounds.size.y > 20f) continue;
                Encapsulate(col.bounds.min);
                Encapsulate(col.bounds.max);
            }
            GameControl gc = CurrentGame();
            if (gc != null && TryGoal(gc, out Vector3 goal)) Encapsulate(goal);
            if (gc != null)
            {
                foreach (GamePlayer gp in GetPlayers(gc))
                {
                    if (gp != null && gp.CharacterInstance != null && gp.CharacterInstance.transform.position.sqrMagnitude < 40000f)
                    {
                        Encapsulate(gp.CharacterInstance.transform.position);
                    }
                }
            }
            foreach (Placeable p in Placeable.AllPlaceables)
            {
                if (p != null && p.Placed && !IsJunkMapPiece(p, p.transform.position)) Encapsulate(p.transform.position);
            }
            if (!any) bounds = new Bounds(Vector3.zero, new Vector3(40f, 20f, 0f));
            return bounds;
        }

        internal static bool TryGoal(GameControl gc, out Vector3 pos)
        {
            pos = Vector3.zero;
            if (gc != null && gc.LevelLayout != null && gc.LevelLayout.Goal != null)
            {
                pos = gc.LevelLayout.Goal.position;
                return true;
            }
            GoalBlock block = UnityEngine.Object.FindObjectOfType<GoalBlock>();
            if (block != null)
            {
                pos = block.transform.position;
                return true;
            }
            return false;
        }

        private static void AppendBody(StringBuilder sb, GameControl gc, System.Globalization.CultureInfo ci)
        {
            Character body = null;
            foreach (GamePlayer gp in GetPlayers(gc))
            {
                if (gp != null && gp.CharacterInstance != null) { body = gp.CharacterInstance; break; }
            }
            Modifiers mods = Modifiers.GetInstance();
            sb.Append(",\"body\":{");
            bool wrote = false;
            if (body != null)
            {
                sb.Append("\"runSpeed\":").Append(body.RunSpeed.ToString("F2", ci));
                wrote = true;
            }
            if (mods != null)
            {
                if (wrote) sb.Append(',');
                sb.Append("\"jumpSpeed\":").Append(mods.JumpSpeed.ToString("F2", ci));
                float sprint = 0f;
                sb.Append(",\"sprintMultiplier\":").Append(mods.SprintSpeed.ToString("F2", ci));
                if (body != null)
                {
                    sprint = body.RunSpeed * mods.SprintSpeed * mods.CharacterSizeSpeedMultiplier * (1f + mods.DefaultSprintExtraSpeed);
                    sb.Append(",\"sprintSpeed\":").Append(sprint.ToString("F2", ci));
                }
                sb.Append(",\"gravityScale\":").Append(mods.GravityScale.ToString("F2", ci));
                sb.Append(",\"gravity\":").Append(mods.Gravity.ToString("F2", ci));
                wrote = true;
            }
            if (gc != null && gc.LevelLayout != null)
            {
                if (wrote) sb.Append(',');
                sb.Append("\"killY\":").Append(gc.LevelLayout.MinimumCharacterPosition.ToString("F2", ci));
            }
            sb.Append('}');
        }

        private static readonly System.Reflection.FieldInfo hmpVelocityField =
            typeof(HorizontalMovingPlatform).GetField("velocity", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo mpVelocityField =
            typeof(MovingPlatform).GetField("velocity", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo flipTimerField =
            typeof(FlippingBlock).GetField("timer", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo flipSolidField =
            typeof(FlippingBlock).GetField("solid", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo lighterTimerField =
            typeof(Lighter).GetField("timer", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo lighterOnField =
            typeof(Lighter).GetField("lighterOn", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo axeAnimField =
            typeof(SwingingAxe).GetField("anim", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
        private static readonly System.Reflection.FieldInfo linearSawAnimField =
            typeof(LinearSaw).GetField("anim", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);

        private static float MeasureSweepRadius(Placeable p, Vector2 pivot)
        {
            float maxR = 0f;
            int placementLayer = LayerMask.NameToLayer("Placement");
            foreach (Collider2D col in PieceGeometry.CollectColliders(p, includeInactive: false))
            {
                if (col == null || !col.enabled || !col.gameObject.activeInHierarchy) continue;
                if (placementLayer >= 0 && col.gameObject.layer == placementLayer) continue;
                if (PieceGeometry.IsInternalCrushCollider(col)) continue;
                var chk = col.GetComponent<CheckColliding>();
                if (chk != null && chk.PlacementPhase) continue;
                if (col.isTrigger)
                {
                    var ct = col.GetComponent<CollisionTag>() ?? col.GetComponentInParent<CollisionTag>();
                    if (ct == null || (ct.bitMask & TagComparer.Tag.Hazard) == 0) continue;
                }
                Bounds b = col.bounds;
                if (b.size.x < 0.01f || b.size.y < 0.01f || b.size.x > 25f || b.size.y > 25f) continue;
                float r1 = Vector2.Distance(pivot, new Vector2(b.min.x, b.min.y));
                float r2 = Vector2.Distance(pivot, new Vector2(b.max.x, b.min.y));
                float r3 = Vector2.Distance(pivot, new Vector2(b.min.x, b.max.y));
                float r4 = Vector2.Distance(pivot, new Vector2(b.max.x, b.max.y));
                float r = Mathf.Max(Mathf.Max(r1, r2), Mathf.Max(r3, r4));
                if (r > maxR) maxR = r;
            }
            return maxR;
        }

        private static float ReadAnimClipDuration(Animator anim, float fallback)
        {
            if (anim == null || anim.runtimeAnimatorController == null) return fallback;
            AnimationClip[] clips = anim.runtimeAnimatorController.animationClips;
            if (clips == null || clips.Length == 0) return fallback;
            float best = 0f;
            for (int i = 0; i < clips.Length; i++)
            {
                if (clips[i] != null && clips[i].length > best) best = clips[i].length;
            }
            return best > 0.1f ? best : fallback;
        }

        private static void AppendBoundsArray(StringBuilder sb, float minX, float minY, float maxX, float maxY, System.Globalization.CultureInfo ci)
        {
            AppendNamedBoundsArray(sb, "bounds", minX, minY, maxX, maxY, ci);
        }

        private static void AppendNamedBoundsArray(StringBuilder sb, string key, float minX, float minY, float maxX, float maxY, System.Globalization.CultureInfo ci)
        {
            sb.Append(",\"").Append(key).Append("\":[").Append(minX.ToString("F2", ci)).Append(',')
              .Append(minY.ToString("F2", ci)).Append(',')
              .Append(maxX.ToString("F2", ci)).Append(',')
              .Append(maxY.ToString("F2", ci)).Append(']');
        }

        private static bool TryCollectTriggerEnvelope(Placeable p, out Bounds env)
        {
            env = new Bounds();
            bool has = false;
            int placementLayer = LayerMask.NameToLayer("Placement");
            foreach (Collider2D col in PieceGeometry.CollectColliders(p, includeInactive: true))
            {
                if (col == null || !col.isTrigger) continue;
                if (placementLayer >= 0 && col.gameObject.layer == placementLayer) continue;
                if (col.GetComponent<BombKillzone>() != null) continue;
                var chk = col.GetComponent<CheckColliding>();
                if (chk != null && chk.PlacementPhase) continue;
                if (!PieceGeometry.TryWorldBounds(col, out Bounds b)) continue;
                if (b.max.y < -40f || b.size.x > 16f || b.size.y > 16f) continue;
                if (!has) { env = b; has = true; }
                else env.Encapsulate(b);
            }
            return has;
        }

        private static void AppendPieceMechanics(StringBuilder sb, Placeable p, System.Globalization.CultureInfo ci)
        {
            if (p == null) return;
            // 1. Surface modifier metadata
            string surface = null;
            if (p.GetComponentInChildren<Ice>(true) != null) surface = "ice";
            else if (p.GetComponentInChildren<Honey>(true) != null || p.GetComponentInChildren<HoneyPiece>(true) != null) surface = "honey";
            else if (p.GetComponentInChildren<CrumblingBlock>(true) != null || p.GetComponentInChildren<CollapsingBlock>(true) != null) surface = "crumble";
            else if (p.GetComponentInChildren<Treadmill>(true) != null) surface = "conveyor";
            if (!string.IsNullOrEmpty(surface))
            {
                sb.Append(",\"surface\":\"").Append(surface).Append('"');
            }

            // 2. Dynamic motion / rotation / periodic trap metadata
            Modifiers mods = Modifiers.GetInstance();
            float rotMult = mods != null && mods.RotatorSpeed > 0.05f ? mods.RotatorSpeed : 1f;
            float platMult = mods != null && mods.PlatformMoveSpeed > 0.05f ? mods.PlatformMoveSpeed : 1f;
            float rofMult = mods != null && mods.RateOfFire > 0.05f ? mods.RateOfFire : 1f;

            var fw = p.GetComponentInChildren<FerrisWheel>(true);
            if (fw != null)
            {
                Vector2 pivot = p.transform.position;
                float effSpeed = Mathf.Max(1f, fw.RotateSpeed * rotMult);
                float signedVel = (fw.Clockwise ? -1f : 1f) * effSpeed;
                float period = 360f / effSpeed;
                float angleDeg = Mathf.Repeat(fw.SpinnerNew != null ? fw.SpinnerNew.eulerAngles.z : p.transform.eulerAngles.z, 360f);
                float sweepR = Mathf.Max(3.6f, MeasureSweepRadius(p, pivot));
                sb.Append(",\"motion\":{\"motionType\":\"ferris\"")
                  .Append(",\"pivotX\":").Append(pivot.x.ToString("F2", ci))
                  .Append(",\"pivotY\":").Append(pivot.y.ToString("F2", ci))
                  .Append(",\"sweepRadius\":").Append(sweepR.ToString("F2", ci))
                  .Append(",\"angleDeg\":").Append(angleDeg.ToString("F1", ci))
                  .Append(",\"angularVelDegPerSec\":").Append(signedVel.ToString("F1", ci))
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci));
                AppendBoundsArray(sb, pivot.x - sweepR, pivot.y - sweepR, pivot.x + sweepR, pivot.y + sweepR, ci);
                sb.Append('}');
                return;
            }

            var rb = p.GetComponentInChildren<RotateBlock>(true);
            if (rb != null)
            {
                Vector2 pivot = rb.Spinner != null ? (Vector2)rb.Spinner.position : (Vector2)p.transform.position;
                float effSpeed = Mathf.Max(1f, rb.RotateSpeed * rotMult);
                float signedVel = (rb.Clockwise ? -1f : 1f) * effSpeed;
                bool stepped = rb.Interval > 0.01f && rb.Degrees > 1f && rb.Degrees < 359f;
                float period = stepped ? (360f / rb.Degrees) * (rb.Degrees / effSpeed + rb.Interval) : (360f / effSpeed);
                float angleDeg = Mathf.Repeat(rb.Spinner != null ? rb.Spinner.eulerAngles.z : p.transform.eulerAngles.z, 360f);
                float sweepR = Mathf.Max(1.2f, MeasureSweepRadius(p, pivot));
                sb.Append(",\"motion\":{\"motionType\":\"").Append(stepped ? "rotate_step" : "rotate").Append('"')
                  .Append(",\"pivotX\":").Append(pivot.x.ToString("F2", ci))
                  .Append(",\"pivotY\":").Append(pivot.y.ToString("F2", ci))
                  .Append(",\"sweepRadius\":").Append(sweepR.ToString("F2", ci))
                  .Append(",\"angleDeg\":").Append(angleDeg.ToString("F1", ci))
                  .Append(",\"angularVelDegPerSec\":").Append(signedVel.ToString("F1", ci))
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci));
                AppendBoundsArray(sb, pivot.x - sweepR, pivot.y - sweepR, pivot.x + sweepR, pivot.y + sweepR, ci);
                sb.Append('}');
                return;
            }

            var axe = p.GetComponentInChildren<SwingingAxe>(true);
            if (axe != null)
            {
                Vector2 pivot = p.transform.position;
                float effSpeed = Mathf.Max(0.1f, axe.SawMoveSpeed * platMult);
                float clipDur = ReadAnimClipDuration(axeAnimField?.GetValue(axe) as Animator, 2.0f);
                float period = clipDur / effSpeed;
                float sweepR = Mathf.Max(3.8f, MeasureSweepRadius(p, pivot));
                float angleDeg = Mathf.Repeat(p.transform.eulerAngles.z, 360f);
                sb.Append(",\"motion\":{\"motionType\":\"pendulum\"")
                  .Append(",\"pivotX\":").Append(pivot.x.ToString("F2", ci))
                  .Append(",\"pivotY\":").Append(pivot.y.ToString("F2", ci))
                  .Append(",\"sweepRadius\":").Append(sweepR.ToString("F2", ci))
                  .Append(",\"angleDeg\":").Append(angleDeg.ToString("F1", ci))
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci));
                AppendBoundsArray(sb, pivot.x - sweepR, pivot.y - sweepR, pivot.x + sweepR, pivot.y + sweepR, ci);
                sb.Append('}');
                return;
            }

            var ls = p.GetComponentInChildren<LinearSaw>(true);
            if (ls != null)
            {
                float effSpeed = Mathf.Max(0.1f, ls.SawMoveSpeed * platMult);
                float clipDur = ReadAnimClipDuration(linearSawAnimField?.GetValue(ls) as Animator, 2.0f);
                float period = clipDur / effSpeed;
                Bounds occ;
                if (!PieceGeometry.TryOccupiedBounds(p, out occ))
                    occ = new Bounds(p.transform.position, new Vector3(6f, 2f, 0f));
                sb.Append(",\"motion\":{\"motionType\":\"oscillate\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci));
                if (ls.sawBlade != null && PieceGeometry.TryWorldBounds(ls.sawBlade, out Bounds bcb))
                {
                    Vector3 bc = bcb.center;
                    sb.Append(",\"bladeX\":").Append(bc.x.ToString("F2", ci))
                      .Append(",\"bladeY\":").Append(bc.y.ToString("F2", ci));
                }
                AppendBoundsArray(sb, occ.min.x, occ.min.y, occ.max.x, occ.max.y, ci);
                sb.Append('}');
                return;
            }

            var hmp = p.GetComponentInChildren<HorizontalMovingPlatform>(true);
            if (hmp != null)
            {
                float effSpeed = Mathf.Max(0.2f, hmp.moveSpeed * platMult);
                float period = 2f * Mathf.Max(0.5f, hmp.maxDistance) / effSpeed;
                Vector2 vel = hmpVelocityField?.GetValue(hmp) is Vector2 hv ? hv : Vector2.zero;
                Bounds occ;
                if (!PieceGeometry.TryOccupiedBounds(p, out occ))
                    occ = new Bounds(p.transform.position, new Vector3(3f, 1f, 0f));
                Vector3 dir = hmp.moveDir.sqrMagnitude > 0.01f ? hmp.moveDir.normalized : (p.transform.rotation * (Quaternion.Euler(0, 0, hmp.moveAngle) * Vector3.right));
                Vector3 halfSize = occ.extents;
                Vector3 p0 = hmp.startPos.sqrMagnitude > 0.001f ? hmp.startPos : p.transform.position;
                Vector3 p1 = p0 + dir * hmp.maxDistance;
                float minX = Mathf.Min(occ.min.x, Mathf.Min(p0.x, p1.x) - halfSize.x);
                float maxX = Mathf.Max(occ.max.x, Mathf.Max(p0.x, p1.x) + halfSize.x);
                float minY = Mathf.Min(occ.min.y, Mathf.Min(p0.y, p1.y) - halfSize.y);
                float maxY = Mathf.Max(occ.max.y, Mathf.Max(p0.y, p1.y) + halfSize.y);
                sb.Append(",\"motion\":{\"motionType\":\"oscillate\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci))
                  .Append(",\"vx\":").Append(vel.x.ToString("F2", ci))
                  .Append(",\"vy\":").Append(vel.y.ToString("F2", ci));
                AppendBoundsArray(sb, minX, minY, maxX, maxY, ci);
                sb.Append('}');
                return;
            }

            var mp = p.GetComponentInChildren<MovingPlatform>(true);
            if (mp != null)
            {
                float effSpeed = Mathf.Max(0.2f, mp.moveSpeed * platMult);
                float period = 2f * Mathf.Max(0.5f, mp.maxDistance) / effSpeed;
                Vector2 vel = mpVelocityField?.GetValue(mp) is Vector2 mv ? mv : Vector2.zero;
                Bounds occ;
                if (!PieceGeometry.TryOccupiedBounds(p, out occ))
                    occ = new Bounds(p.transform.position, new Vector3(3f, 1f, 0f));
                Vector3 dir = mp.moveDir.sqrMagnitude > 0.01f ? mp.moveDir.normalized : (Quaternion.Euler(0, 0, mp.transform.eulerAngles.z + mp.moveAngle) * Vector3.right);
                Vector3 halfSize = occ.extents;
                Vector3 p0 = mp.startPos.sqrMagnitude > 0.001f ? mp.startPos : p.transform.position;
                Vector3 p1 = p0 + dir * mp.maxDistance;
                float minX = Mathf.Min(occ.min.x, Mathf.Min(p0.x, p1.x) - halfSize.x);
                float maxX = Mathf.Max(occ.max.x, Mathf.Max(p0.x, p1.x) + halfSize.x);
                float minY = Mathf.Min(occ.min.y, Mathf.Min(p0.y, p1.y) - halfSize.y);
                float maxY = Mathf.Max(occ.max.y, Mathf.Max(p0.y, p1.y) + halfSize.y);
                sb.Append(",\"motion\":{\"motionType\":\"oscillate\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci))
                  .Append(",\"vx\":").Append(vel.x.ToString("F2", ci))
                  .Append(",\"vy\":").Append(vel.y.ToString("F2", ci));
                AppendBoundsArray(sb, minX, minY, maxX, maxY, ci);
                sb.Append('}');
                return;
            }

            var fb = p.GetComponentInChildren<FlippingBlock>(true);
            if (fb != null)
            {
                float halfPeriod = fb.Interval / platMult;
                float phase = flipTimerField?.GetValue(fb) is float ft ? ft : 0f;
                bool isSolid = flipSolidField?.GetValue(fb) is bool fs ? fs : true;
                sb.Append(",\"motion\":{\"motionType\":\"periodic_flip\"")
                  .Append(",\"periodSec\":").Append((halfPeriod * 2f).ToString("F2", ci))
                  .Append(",\"phaseSec\":").Append(phase.ToString("F2", ci))
                  .Append(",\"active\":").Append(!isSolid ? "true" : "false").Append('}');
                return;
            }

            var lt = p.GetComponentInChildren<Lighter>(true);
            if (lt != null)
            {
                float halfPeriod = lt.interval / platMult;
                float phase = lighterTimerField?.GetValue(lt) is float ltm ? ltm : 0f;
                bool isOn = lighterOnField?.GetValue(lt) is bool lon && lon;
                sb.Append(",\"motion\":{\"motionType\":\"periodic_flame\"")
                  .Append(",\"periodSec\":").Append((halfPeriod * 2f).ToString("F2", ci))
                  .Append(",\"phaseSec\":").Append(phase.ToString("F2", ci))
                  .Append(",\"active\":").Append(isOn ? "true" : "false");
                if (PieceGeometry.TryLighterFlameBounds(lt, out Bounds flb))
                {
                    AppendNamedBoundsArray(sb, "triggerDangerBox", flb.min.x, flb.min.y, flb.max.x, flb.max.y, ci);
                }
                sb.Append('}');
                return;
            }

            var pl = p.GetComponentInChildren<ProjectileLauncher>(true);
            if (pl != null)
            {
                float period = pl.interval / rofMult;
                sb.Append(",\"motion\":{\"motionType\":\"periodic_fire\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci))
                  .Append(",\"phaseSec\":").Append(pl.lastShot.ToString("F2", ci)).Append('}');
                return;
            }

            var hs = p.GetComponentInChildren<HockeyShooter>(true);
            if (hs != null)
            {
                float period = hs.interval / rofMult;
                sb.Append(",\"motion\":{\"motionType\":\"periodic_fire\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci))
                  .Append(",\"phaseSec\":").Append(hs.lastShot.ToString("F2", ci)).Append('}');
                return;
            }

            var fh = p.GetComponentInChildren<FireHydrant>(true);
            if (fh != null)
            {
                float period = 2f * (fh.Interval + fh.riseTime);
                sb.Append(",\"motion\":{\"motionType\":\"periodic_lift\"")
                  .Append(",\"periodSec\":").Append(period.ToString("F2", ci))
                  .Append(",\"phaseSec\":").Append(fh.timer.ToString("F2", ci))
                  .Append(",\"active\":").Append(fh.on ? "true" : "false").Append('}');
                return;
            }

            var bh = p.GetComponentInChildren<Blackhole>(true);
            if (bh != null)
            {
                Vector2 pivot = p.transform.position;
                float pullR = bh.cutoffDistanceSqr > 0.1f ? Mathf.Sqrt(bh.cutoffDistanceSqr) : 4.47f;
                sb.Append(",\"motion\":{\"motionType\":\"gravity_well\"")
                  .Append(",\"pivotX\":").Append(pivot.x.ToString("F2", ci))
                  .Append(",\"pivotY\":").Append(pivot.y.ToString("F2", ci))
                  .Append(",\"sweepRadius\":").Append(pullR.ToString("F2", ci))
                  .Append(",\"deathRadius\":").Append(bh.deathDistance.ToString("F2", ci)).Append('}');
                return;
            }

            var plant = p.GetComponentInChildren<PunchingPlant>(true);
            if (plant != null)
            {
                sb.Append(",\"motion\":{\"motionType\":\"triggered_trap\",\"periodSec\":")
                  .Append(plant.FearTime.ToString("F2", ci));
                Vector3 upDir = plant.transform.up.normalized;
                Vector3 rightDir = plant.transform.right.normalized;
                Vector3 basePos = plant.transform.position;
                Bounds env;
                if (TryCollectTriggerEnvelope(p, out env))
                {
                    // Extend slightly along vine strike reach so overhead/lateral bite envelope is fully captured
                    env.Encapsulate(basePos + upDir * 2.6f);
                    env.Encapsulate(basePos + rightDir * 2.2f);
                    env.Encapsulate(basePos - rightDir * 2.2f);
                    env.Expand(new Vector3(0.30f, 0.30f, 0f));
                }
                else
                {
                    env = new Bounds(basePos, new Vector3(1.2f, 1.2f, 0f));
                    env.Encapsulate(basePos + upDir * 2.8f + rightDir * 2.2f);
                    env.Encapsulate(basePos + upDir * 2.8f - rightDir * 2.2f);
                }
                AppendNamedBoundsArray(sb, "triggerDangerBox", env.min.x, env.min.y, env.max.x, env.max.y, ci);
                sb.Append('}');
                return;
            }

            var thw = p.GetComponentInChildren<Thwomp>(true);
            if (thw != null)
            {
                sb.Append(",\"motion\":{\"motionType\":\"triggered_trap\",\"periodSec\":")
                  .Append(thw.restDuration.ToString("F2", ci));
                Vector3 dropDir = (-thw.transform.up).normalized;
                Vector3 p0 = thw.transform.position;
                Vector3 p1 = p0 + dropDir * 8.0f;
                Bounds env = new Bounds(p0, new Vector3(1.9f, 1.9f, 0f));
                env.Encapsulate(p1 + new Vector3(0.95f, 0.95f, 0f));
                env.Encapsulate(p1 - new Vector3(0.95f, 0.95f, 0f));
                AppendNamedBoundsArray(sb, "triggerDangerBox", env.min.x, env.min.y, env.max.x, env.max.y, ci);
                sb.Append('}');
                return;
            }

            var pblk = p.GetComponentInChildren<PunchingBlock>(true);
            if (pblk != null)
            {
                sb.Append(",\"motion\":{\"motionType\":\"triggered_trap\"");
                Vector3 punchDir = pblk.transform.up.normalized;
                Vector3 p0 = pblk.transform.position;
                Vector3 p1 = p0 + punchDir * 3.8f;
                Bounds env;
                if (!TryCollectTriggerEnvelope(p, out env))
                    env = new Bounds(p0, new Vector3(1.2f, 1.2f, 0f));
                env.Encapsulate(p1 + new Vector3(0.65f, 0.65f, 0f));
                env.Encapsulate(p1 - new Vector3(0.65f, 0.65f, 0f));
                AppendNamedBoundsArray(sb, "triggerDangerBox", env.min.x, env.min.y, env.max.x, env.max.y, ci);
                sb.Append('}');
            }
        }

        private static void AppendPhysics(StringBuilder sb, GameControl gc, System.Globalization.CultureInfo ci)
        {
            Character body = null;
            foreach (GamePlayer gp in GetPlayers(gc))
            {
                if (gp != null && gp.CharacterInstance != null) { body = gp.CharacterInstance; break; }
            }
            Modifiers mods = Modifiers.GetInstance();
            float walkSpeed = 8.0f;
            float sprintSpeed = 12.8f;
            float runAccelFactor = 3.60f;
            float groundDecel = 32.00f;
            float airInertia = 0.60f;
            float loGravMod = 0.525f;
            float gravity = 64.80f;
            float jumpInitialVy = 19.00f;
            float maxFallSpeed = 20.00f;
            float wallSlideSpeed = 7.00f;
            float crouchHitboxH = 0.80f;
            if (mods != null)
            {
                if (mods.Gravity > 1f) gravity = mods.Gravity;
                if (mods.JumpSpeed > 1f) jumpInitialVy = mods.JumpSpeed;
            }
            if (body != null)
            {
                if (body.RunSpeed > 1.0f && body.RunSpeed < 40.0f)
                {
                    walkSpeed = body.RunSpeed;
                    if (mods != null)
                    {
                        float calc = body.RunSpeed * mods.SprintSpeed * mods.CharacterSizeSpeedMultiplier * (1f + mods.DefaultSprintExtraSpeed);
                        if (calc > walkSpeed && calc < 45.0f) sprintSpeed = calc;
                    }
                }
                if (body.RunAccel > 0.5f && body.RunAccel < 30.0f) runAccelFactor = body.RunAccel;
                if (body.GroundFrictionForce > 5.0f && body.GroundFrictionForce < 200.0f) groundDecel = body.GroundFrictionForce;
                if (body.AirInertia > 0.05f && body.AirInertia < 5.0f) airInertia = body.AirInertia;
                if (body.loGravityMod > 0.1f && body.loGravityMod < 2.0f) loGravMod = body.loGravityMod;
                if (body.FallTerminalVelocity > 5.0f && body.FallTerminalVelocity < 60.0f) maxFallSpeed = body.FallTerminalVelocity;
                if (body.SlideTerminalVelocity > 1.0f && body.SlideTerminalVelocity < 30.0f) wallSlideSpeed = body.SlideTerminalVelocity;
                if (body.LowerBodyCollider != null && body.LowerBodyCollider.mainColliders != null && body.LowerBodyCollider.mainColliders.Length > 0)
                {
                    Bounds lb = new Bounds();
                    bool hasLb = false;
                    for (int i = 0; i < body.LowerBodyCollider.mainColliders.Length; i++)
                    {
                        Collider2D c = body.LowerBodyCollider.mainColliders[i];
                        if (c == null) continue;
                        Bounds cb = c.bounds;
                        if (cb.size.y > 0.05f && cb.size.y < 2.0f)
                        {
                            if (!hasLb) { lb = cb; hasLb = true; }
                            else lb.Encapsulate(cb);
                        }
                    }
                    if (hasLb) crouchHitboxH = Mathf.Clamp(lb.size.y, 0.55f, 1.05f);
                }
            }
            float groundAccel = runAccelFactor * sprintSpeed;
            float walkGroundAccel = runAccelFactor * walkSpeed;
            float airAccel = groundAccel * airInertia;
            float jumpAscentGravity = gravity * loGravMod;
            float sprintAccelTimeSec = 1f / Mathf.Max(0.5f, runAccelFactor);
            sb.Append(",\"physics\":{")
              .Append("\"hitboxW\":0.85")
              .Append(",\"hitboxH\":1.50")
              .Append(",\"crouchHitboxH\":").Append(crouchHitboxH.ToString("F2", ci))
              .Append(",\"crouchSpeed\":0.00")
              .Append(",\"crouchCrawlSpeed\":1.54")
              .Append(",\"crouchIceSlide\":true")
              .Append(",\"safeGapH\":1.80")
              .Append(",\"walkSpeed\":").Append(walkSpeed.ToString("F2", ci))
              .Append(",\"sprintSpeed\":").Append(sprintSpeed.ToString("F2", ci))
              .Append(",\"groundAccel\":").Append(groundAccel.ToString("F2", ci))
              .Append(",\"walkGroundAccel\":").Append(walkGroundAccel.ToString("F2", ci))
              .Append(",\"groundDecel\":").Append(groundDecel.ToString("F2", ci))
              .Append(",\"crouchDecel\":").Append((groundDecel * 5f).ToString("F2", ci))
              .Append(",\"airAccel\":").Append(airAccel.ToString("F2", ci))
              .Append(",\"sprintAccelTimeSec\":").Append(sprintAccelTimeSec.ToString("F2", ci))
              .Append(",\"gravity\":").Append(gravity.ToString("F2", ci))
              .Append(",\"jumpAscentGravity\":").Append(jumpAscentGravity.ToString("F2", ci))
              .Append(",\"fallGravity\":").Append(gravity.ToString("F2", ci))
              .Append(",\"jumpCutGravity\":155.00")
              .Append(",\"jumpInitialVy\":").Append(jumpInitialVy.ToString("F2", ci))
              .Append(",\"maxVy\":19.46")
              .Append(",\"maxFallSpeed\":").Append(maxFallSpeed.ToString("F2", ci))
              .Append(",\"wallSlideSpeed\":").Append(wallSlideSpeed.ToString("F2", ci))
              .Append(",\"standCenterOffsetY\":0.44")
              .Append(",\"shortJumpHoldSec\":0.10")
              .Append(",\"shortJumpHeight\":2.15")
              .Append(",\"midJumpHoldSec\":0.22")
              .Append(",\"midJumpHeight\":3.55")
              .Append(",\"fullJumpHoldSec\":0.42")
              .Append(",\"fullJumpHeight\":5.10")
              .Append(",\"standingJumpSpan\":6.50")
              .Append(",\"sprintJumpSpan\":12.00")
              .Append(",\"dropJumpMaxSpan\":13.00")
              .Append(",\"wallKickClimb\":3.00")
              .Append(",\"minRunupX\":2.00")
              .Append(",\"jumpProfiles\":{")
                .Append("\"short\":{\"holdSec\":0.10,\"jumpHold\":0.24,\"apexH\":2.15,\"airTime\":0.56,\"sprintSpan\":7.00,\"walkSpan\":4.40},")
                .Append("\"medium\":{\"holdSec\":0.22,\"jumpHold\":0.52,\"apexH\":3.55,\"airTime\":0.74,\"sprintSpan\":9.40,\"walkSpan\":5.90},")
                .Append("\"full\":{\"holdSec\":0.42,\"jumpHold\":1.00,\"apexH\":5.10,\"airTime\":0.96,\"sprintSpan\":12.00,\"walkSpan\":7.50}")
              .Append('}')
              .Append('}');
        }

        internal static bool IsJunkMapPiece(Placeable p, Vector3 pos)
        {
            if (p == null || p.MarkedForDestruction) return true;
            if (string.Equals(p.Name, "UnLockBox", StringComparison.OrdinalIgnoreCase)) return true;
            // Skip child sub-elements of MultipieceBlock (e.g. HoneyPiece duplicating Honey, Treadmill belt parts)
            if (p.IsSubElement) return true;
            if (p is MultipiecePart && p.transform.parent != null && p.transform.parent.GetComponentInParent<MultipieceBlock>() != null)
                return true;
            // Skip empty or abyss-fallen MultipieceBlock shells whose detached Parts were all destroyed or fell below y=-40
            if (p is MultipieceBlock mb && mb.Parts != null && mb.Parts.Length > 0)
            {
                bool anyAlive = false;
                foreach (MultipiecePart part in mb.Parts)
                {
                    if (part == null || part.MarkedForDestruction) continue;
                    Vector3 pp = part.transform.position;
                    if (!float.IsNaN(pp.x) && !float.IsNaN(pp.y) && pp.y >= -40f) { anyAlive = true; break; }
                }
                if (!anyAlive) return true;
            }
            // Filter abyss-fallen debris (e.g. collapsed CrumbleBlockA resting at y < -40)
            if (float.IsNaN(pos.x) || float.IsNaN(pos.y) || pos.y < -40f) return true;
            // Filter ghost pieces whose root stayed in corridor while all active play colliders fell into the abyss
            if (PieceGeometry.HasOnlyFallenBounds(p)) return true;
            string label = Label(p);
            if (string.IsNullOrWhiteSpace(label))
            {
                // Filter unnamed sub-placeables such as Treadmill tiny belt segments (0.2 x 0.2)
                MeasureBounds(p, out float bw, out float bh);
                if (string.IsNullOrWhiteSpace(p.Name) || (bw <= 0.35f && bh <= 0.35f)) return true;
            }
            return false;
        }

        private static void MeasureBounds(Placeable p, out float w, out float h)
        {
            w = 0f;
            h = 0f;
            bool hasUnion = false;
            Bounds union = new Bounds();
            int placementLayer = LayerMask.NameToLayer("Placement");
            foreach (Collider2D col in PieceGeometry.CollectColliders(p, includeInactive: true))
            {
                if (col == null) continue;
                Vector2 size = Vector2.zero;
                BoxCollider2D box = col as BoxCollider2D;
                CircleCollider2D circle = col as CircleCollider2D;
                if (box != null)
                {
                    Vector3 s = col.transform.lossyScale;
                    size = new Vector2(Mathf.Abs(box.size.x * s.x), Mathf.Abs(box.size.y * s.y));
                }
                else if (circle != null)
                {
                    float d = circle.radius * 2f * Mathf.Max(Mathf.Abs(col.transform.lossyScale.x), Mathf.Abs(col.transform.lossyScale.y));
                    size = new Vector2(d, d);
                }
                else if (col.bounds.size.sqrMagnitude > 0.01f)
                {
                    size = col.bounds.size;
                }
                if (size.x > w) w = size.x;
                if (size.y > h) h = size.y;
                // For placed MultipieceBlock (e.g. Double Ice / Barbed Wire x2/x3), union active part bounds so w/h reflect full span.
                if (p.Placed && col.enabled && col.gameObject.activeInHierarchy &&
                    !(placementLayer >= 0 && col.gameObject.layer == placementLayer))
                {
                    var check = col.GetComponent<CheckColliding>();
                    if (check == null || !check.PlacementPhase)
                    {
                        Bounds cb = col.bounds;
                        if (!float.IsNaN(cb.max.y) && cb.max.y >= -40f && cb.size.x > 0.01f && cb.size.y > 0.01f && cb.size.x <= 12f && cb.size.y <= 12f)
                        {
                            if (!hasUnion) { union = cb; hasUnion = true; }
                            else union.Encapsulate(cb);
                        }
                    }
                }
            }
            if (hasUnion)
            {
                if (union.size.x > w) w = union.size.x;
                if (union.size.y > h) h = union.size.y;
            }
        }

        private static string BoundsJson(Placeable p)
        {
            MeasureBounds(p, out float w, out float h);
            if (w < 0.05f && h < 0.05f) return "";
            var ci = System.Globalization.CultureInfo.InvariantCulture;
            return ",\"w\":" + w.ToString("F2", ci) + ",\"h\":" + h.ToString("F2", ci);
        }

        internal static string Label(Placeable p)
        {
            if (p == null) return "";
            if (!string.IsNullOrEmpty(p.UsefulName)) return p.UsefulName;
            return p.Name ?? "";
        }

        private static void DrawVLine(Texture2D tex, int x, Color col)
        {
            if (x < 0 || x >= tex.width) return;
            for (int y = 0; y < tex.height; y += 2) tex.SetPixel(x, y, col);
        }

        private static void DrawHLine(Texture2D tex, int y, Color col)
        {
            if (y < 0 || y >= tex.height) return;
            for (int x = 0; x < tex.width; x += 2) tex.SetPixel(x, y, col);
        }

        // ---------------- identity, camera, score ----------------

        public static string SetPlayerName(int playerNumber, string name)
        {
            if (string.IsNullOrWhiteSpace(name)) return Error("empty name");
            GamePlayer gp = FindPlayer(playerNumber);
            if (gp == null) return Error("no such player: " + playerNumber);
            gp.NetworkplayerName = name;
            if (gp.LocalPlayer != null && gp.LocalPlayer.AssociatedLobbyPlayer != null)
                gp.LocalPlayer.AssociatedLobbyPlayer.NetworkplayerName = name;
            return "{\"ok\":true,\"player\":" + playerNumber + ",\"name\":\"" + Esc(name) + "\"}";
        }

        public static string SetPlayerColor(int playerNumber, string hex)
        {
            GamePlayer gp = FindPlayer(playerNumber);
            if (gp == null) return Error("no such player: " + playerNumber);
            if (string.IsNullOrWhiteSpace(hex)) return Error("empty color");
            if (hex[0] != '#') hex = "#" + hex;
            Color parsed;
            if (!ColorUtility.TryParseHtmlString(hex, out parsed)) return Error("bad color");
            gp.NetworkPlayerColor = parsed;
            return "{\"ok\":true,\"player\":" + playerNumber + "}";
        }

        public static string FocusPlayer(int playerNumber)
        {
            GameControl gc = CurrentGame();
            if (gc == null || gc.MainCamera == null) return Error("no camera");
            GamePlayer gp = FindPlayer(playerNumber);
            if (gp == null || gp.CharacterInstance == null) return Error("no character");
            gc.MainCamera.ClearTargets();
            gc.MainCamera.AllowFollow(true);
            gc.MainCamera.AddTarget(gp.CharacterInstance);
            return "{\"ok\":true,\"player\":" + playerNumber + "}";
        }

        public static string AddScore(int playerNumber, int points)
        {
            GameState gs = GameState.GetInstance();
            if (gs != null && gs.PlayerScores != null && playerNumber >= 1 && playerNumber <= gs.PlayerScores.Length)
                gs.PlayerScores[playerNumber - 1] += points;
            GamePlayer gp = FindPlayer(playerNumber);
            ScoreKeeper keeper = ScoreKeeper.Instance;
            if (keeper != null && gp != null)
                keeper.AddPointsDirectly(gp, points);
            return "{\"ok\":true,\"player\":" + playerNumber + ",\"points\":" + points + "}";
        }

        // ---------------- helpers ----------------

        public static string Error(string msg)
        {
            return "{\"ok\":false,\"error\":\"" + Esc(msg) + "\"}";
        }

        private static string Esc(string s)
        {
            return (s ?? "").Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\n", "\\n").Replace("\r", "");
        }
    }
}
