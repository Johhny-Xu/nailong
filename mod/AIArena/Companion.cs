using System;
using System.Collections;
using System.Reflection;
using UnityEngine;

namespace AIArena
{
    /// <summary>
    /// Local player 2. Joins the treehouse on its own controller, follows the
    /// human onto a portal, then places and runs the level with them.
    /// </summary>
    internal class Companion : MonoBehaviour
    {
        public static string Status = "booting";

        private BotController bot;
        private Player me;
        private bool joining;
        private float joinCooldown;
        private float acceptCooldown;
        private string lastLoggedStatus;
        private string phaseSeen = "";
        private float phaseEntered;
        private int placeToken;
        private bool placed;
        private bool placing;
        private float jumpTimer;
        private float jumpCd;
        private bool jumpHeld;
        private float stillTime;
        private Vector3 lastSteerPos;
        private Character steerTarget;

        private void Update()
        {
            try
            {
                Tick();
            }
            catch (Exception ex)
            {
                Status = "error: " + ex.Message;
                Plugin.Log.LogError("[buddy] " + ex);
            }

            if (Status != lastLoggedStatus)
            {
                lastLoggedStatus = Status;
                Plugin.Log.LogInfo("[buddy] " + Status);
            }
        }

        static float buddyChecked;
        static bool buddyOn;

        static bool BuddyWanted()
        {
            // This legacy helper must never join an ordinary human lobby.
            if (!Arena.SessionActive) return false;
            if (Time.unscaledTime < buddyChecked) return buddyOn;
            buddyChecked = Time.unscaledTime + 2f;
            try
            {
                string root = PlatformCompat.GameRoot();
                string path = System.IO.Path.Combine(root, "tournament", "config.json");
                string text = System.IO.File.ReadAllText(path);
                int mark = text.IndexOf("\"buddy\"", System.StringComparison.Ordinal);
                if (mark < 0) { buddyOn = true; return true; }
                int colon = text.IndexOf(':', mark);
                string rest = text.Substring(colon + 1, System.Math.Min(16, text.Length - colon - 1)).TrimStart();
                buddyOn = !rest.StartsWith("false", System.StringComparison.OrdinalIgnoreCase);
            }
            catch (System.Exception)
            {
                buddyOn = true;
            }
            return buddyOn;
        }

        private void Tick()
        {
            if (!BuddyWanted())
            {
                Status = "benched";
                return;
            }
            if (joinCooldown > 0f) joinCooldown -= Time.unscaledDeltaTime;
            string scene = UnityEngine.SceneManagement.SceneManager.GetActiveScene().name;
            me = FindMe();

            if (me == null && !joining && joinCooldown <= 0f && scene == "TreeHouseLobby" && Human() != null)
            {
                StartJoin();
            }

            if (me != null && me.AssociatedLobbyPlayer != null && me.AssociatedLobbyPlayer.playerName != "蛐蛐")
            {
                me.AssociatedLobbyPlayer.NetworkplayerName = "蛐蛐";
            }

            GameControl gc = GameApi.CurrentGame();
            if (gc != null)
            {
                PlayMatch(gc);
                return;
            }

            if (me == null)
            {
                Status = scene == "TreeHouseLobby" ? "waiting to join" : "waiting in " + scene;
                return;
            }
            if (me.AssociatedLobbyPlayer == null)
            {
                Status = "joining lobby slot";
                return;
            }

            Character body = LobbyBody();
            if (body != null && body.Picked)
            {
                LobbyRun(body);
            }
            else
            {
                Status = "picking a character";
                if (body != null) Release(body);
            }
        }

        private void LateUpdate()
        {
            if (!Arena.SessionActive) return;
            try
            {
                DriveCursor();
            }
            catch (Exception ex)
            {
                Plugin.Log.LogWarning("[buddy] cursor: " + ex.Message);
            }
        }

        private void StartJoin()
        {
            LevelSelectController lsc = FindObjectOfType<LevelSelectController>();
            if (lsc == null)
            {
                Status = "lobby not ready";
                return;
            }
            EnsureBot();
            joining = true;
            try
            {
                MethodInfo add = typeof(LevelSelectController).GetMethod("AddLocalPlayer", BindingFlags.Instance | BindingFlags.NonPublic);
                add.Invoke(lsc, new object[] { bot });
                me = FindMe();
                Status = me != null ? "joined as p" + me.Number : "join produced no player";
                Plugin.Log.LogInfo("[buddy] " + Status);
                if (me == null) joinCooldown = 2f;
            }
            catch (Exception ex)
            {
                Status = "join failed";
                joinCooldown = 2f;
                Plugin.Log.LogError("[buddy] join failed: " + (ex.InnerException ?? ex));
            }
            finally
            {
                joining = false;
            }
        }

        private void EnsureBot()
        {
            if (bot != null) return;
            var go = new GameObject("AIArenaBuddy");
            DontDestroyOnLoad(go);
            bot = go.AddComponent<BotController>();
        }

        private void DriveCursor()
        {
            if (GameApi.CurrentGame() != null || me == null) return;
            Character body = LobbyBody();
            if (body != null && body.Picked) return;

            LobbyCursor cursor = MyCursor();
            if (cursor == null || !cursor.Enabled || cursor.Picked != null) return;

            Character want = PickTarget();
            if (want == null)
            {
                Status = "no free character";
                return;
            }

            Vector3 to = want.transform.position;
            to.z = cursor.transform.position.z;
            Rigidbody2D rb = cursor.GetComponent<Rigidbody2D>();
            Vector3 next = Vector3.MoveTowards(cursor.transform.position, to, 16f * Time.unscaledDeltaTime);
            next.z = to.z;
            if (rb != null) rb.position = next;
            cursor.transform.position = next;

            acceptCooldown -= Time.unscaledDeltaTime;
            if (cursor.over == want && acceptCooldown <= 0f)
            {
                int mask = Mask();
                cursor.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Accept, true, true));
                cursor.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Accept, false, true));
                acceptCooldown = 0.7f;
                Status = "grabbing " + want.CharacterSprite;
            }
        }

        private Character PickTarget()
        {
            Character raccoon = null;
            Character any = null;
            foreach (LobbyStartPoint point in FindObjectsOfType<LobbyStartPoint>())
            {
                Character c = point.GetComponentInChildren<Character>();
                if (c == null || !c.gameObject.activeInHierarchy || c.Picked || HoveredByHuman(c)) continue;
                if (any == null) any = c;
                if (c.CharacterSprite == Character.Animals.RACCOON) raccoon = c;
            }
            return raccoon != null ? raccoon : any;
        }

        private bool HoveredByHuman(Character c)
        {
            foreach (LobbyCursor lc in FindObjectsOfType<LobbyCursor>())
            {
                if (lc.over == c && lc.LocalPlayer != me) return true;
            }
            return false;
        }

        private void LobbyRun(Character body)
        {
            LevelPortal portal = HumanPortal();
            if (portal != null)
            {
                if (portal.IsCharacterVoting(body))
                {
                    Status = "voting " + portal.TargetLevel;
                    Release(body);
                    return;
                }
                Status = "running to " + portal.TargetLevel;
                Steer(body, portal.transform.position + new Vector3(0.4f, 0.2f, 0f), 0.55f);
                return;
            }

            Character human = HumanBody();
            if (human != null && human.Picked)
            {
                Status = "following you";
                Vector3 beside = human.transform.position + new Vector3(-1.2f, 0f, 0f);
                if (Vector2.Distance(body.transform.position, human.transform.position) < 1.6f)
                {
                    Release(body);
                }
                else
                {
                    Steer(body, beside, 0.4f);
                }
                return;
            }

            Status = "character ready, waiting for you";
            Release(body);
        }

        private LevelPortal HumanPortal()
        {
            Character human = HumanBody();
            if (human == null) return null;
            foreach (LevelPortal portal in FindObjectsOfType<LevelPortal>())
            {
                if (portal.IsCharacterVoting(human)) return portal;
            }
            return null;
        }

        private void PlayMatch(GameControl gc)
        {
            if (Arena.Armed)
            {
                Status = "arena has the round";
                return;
            }
            string phase = gc.Phase.ToString();
            if (phase != phaseSeen)
            {
                phaseSeen = phase;
                phaseEntered = Time.unscaledTime;
                if (gc.Phase == GameControl.GamePhase.PLACE)
                {
                    placeToken++;
                    placed = false;
                    placing = false;
                }
                jumpHeld = false;
                jumpTimer = 0f;
            }

            Character body = MatchBody();
            if (gc.Phase == GameControl.GamePhase.PLACE)
            {
                if (body != null) Release(body);
                VersusControl vc = gc as VersusControl;
                bool box = vc == null || vc.PartyBoxStillActive;
                if (!placed && !placing && box && Time.unscaledTime - phaseEntered > 0.8f)
                {
                    placing = true;
                    int token = placeToken;
                    StartCoroutine(PlaceRoutine(token, NetNumber()));
                }
                Status = placed ? "placed, your turn" : (placing ? "choosing a piece" : "waiting for the box");
                return;
            }

            if (gc.Phase == GameControl.GamePhase.PLAY)
            {
                if (body == null)
                {
                    Status = "play, no body yet";
                    return;
                }
                if (body.Dead)
                {
                    Status = "dead";
                    Release(body);
                    return;
                }
                GoalBlock goal = FindObjectOfType<GoalBlock>();
                Vector3 target = goal != null
                    ? goal.transform.position
                    : body.transform.position + Vector3.right * 30f;
                Status = "running"
                    + (goal != null ? " to flag" : "");
                Steer(body, target, 0.3f);
                return;
            }

            if (body != null) Release(body);
            Status = "match " + phase;
        }

        private IEnumerator PlaceRoutine(int token, int net)
        {
            string pieceName = null;
            Vector3 avoid = Vector3.positiveInfinity;
            foreach (PartyPickCursor pc in FindObjectsOfType<PartyPickCursor>())
            {
                if (pc.AssociatedGamePlayer != null && pc.AssociatedGamePlayer.networkNumber != net)
                {
                    avoid = pc.transform.position;
                }
            }
            PickableBlock chosen = null;
            float best = -1f;
            foreach (PickableBlock pb in FindObjectsOfType<PickableBlock>())
            {
                if (pb.netId.Value == 0 || !pb.gameObject.activeInHierarchy || pb.placeablePrefab == null) continue;
                float d = float.IsPositiveInfinity(avoid.x) ? 1f : Vector3.Distance(pb.transform.position, avoid);
                if (chosen == null || d > best)
                {
                    chosen = pb;
                    best = d;
                    Placeable prefab = pb.placeablePrefab.GetComponent<Placeable>();
                    pieceName = prefab != null ? prefab.UsefulName : null;
                }
            }
            if (string.IsNullOrEmpty(pieceName) || placeToken != token)
            {
                if (placeToken == token) { placing = false; Status = "box empty"; }
                yield break;
            }

            GoalBlock goal = FindObjectOfType<GoalBlock>();
            Character body = MatchBody() ?? LobbyBody();
            float sx = body != null ? body.transform.position.x : -16f;
            float sy = body != null ? body.transform.position.y : -6f;
            float gx = goal != null ? goal.transform.position.x : sx + 14f;
            float gy = goal != null ? goal.transform.position.y : sy;
            float[] along = { 0.4f, 0.55f, 0.28f, 0.7f, 0.48f };
            float[] lift = { 2f, 3.5f, 1f, 5f, 0.6f };
            string result = null;
            for (int i = 0; i < along.Length; i++)
            {
                if (placeToken != token) yield break;
                float x = Mathf.Lerp(sx, gx, along[i]);
                float y = Mathf.Lerp(sy, gy, along[i]) + lift[i];
                result = null;
                yield return GameApi.PlacePieceOfficial(net, pieceName, x, y, 0f, -1, r => result = r);
                Plugin.Log.LogInfo("[buddy] place try " + pieceName + " @ " + x.ToString("F1") + "," + y.ToString("F1") + " -> " + result);
                if (result != null && result.Contains("\"ok\":true"))
                {
                    if (placeToken == token) { placed = true; placing = false; Status = "placed " + pieceName; }
                    yield break;
                }
                if (result != null && result.Contains("not in PLACE")) break;
            }
            if (placeToken == token)
            {
                GameApi.SkipPlacement(net);
                placed = true;
                placing = false;
                Status = "could not place, skipped";
                Plugin.Log.LogWarning("[buddy] skipped placement: " + result);
            }
        }

        private void Steer(Character ch, Vector3 target, float stopRadius)
        {
            if (steerTarget != ch)
            {
                steerTarget = ch;
                stillTime = 0f;
                lastSteerPos = ch.transform.position;
            }
            Vector3 pos = ch.transform.position;
            float dx = target.x - pos.x;
            float dy = target.y - pos.y;
            bool close = Mathf.Abs(dx) < stopRadius && dy < stopRadius + 0.4f;
            float dir = 0f;
            if (!close && Mathf.Abs(dx) > 0.3f) dir = Mathf.Sign(dx);

            bool blocked = false;
            if (dir != 0f)
            {
                RaycastHit2D hit = Physics2D.Raycast((Vector2)pos + Vector2.up * 0.45f, new Vector2(dir, 0f), 0.75f);
                if (hit.collider != null && !hit.collider.isTrigger && hit.collider.GetComponentInParent<Character>() == null)
                {
                    blocked = true;
                }
            }
            bool gap = false;
            if (dir != 0f && ch.OnGround)
            {
                RaycastHit2D ground = Physics2D.Raycast((Vector2)pos + new Vector2(dir * 1.15f, 0.25f), Vector2.down, 2.4f);
                if (ground.collider == null) gap = true;
            }
            bool wantUp = dy > 1.15f && Mathf.Abs(dx) < 4f;
            if ((pos - lastSteerPos).sqrMagnitude < 0.003f && Mathf.Abs(dir) > 0f) stillTime += Time.deltaTime;
            else stillTime = 0f;
            lastSteerPos = pos;

            bool wantJump = jumpCd <= 0f && jumpTimer <= 0f && (blocked || gap || wantUp || stillTime > 0.4f);
            ApplyMove(ch, dir, wantJump && (ch.OnGround || stillTime > 0.4f));
        }

        private void ApplyMove(Character ch, float dir, bool startJump)
        {
            int mask = Mask();
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, dir < 0f ? 1f : 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, dir > 0f ? 1f : 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, dir != 0f, false));
            if (startJump && !jumpHeld)
            {
                jumpHeld = true;
                jumpTimer = 0.2f;
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, true, true));
            }
            if (jumpTimer > 0f)
            {
                jumpTimer -= Time.deltaTime;
                if (jumpTimer <= 0f && jumpHeld)
                {
                    jumpHeld = false;
                    jumpCd = 0.3f;
                    ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, false, true));
                }
            }
            else if (jumpCd > 0f)
            {
                jumpCd -= Time.deltaTime;
            }
            if (bot != null)
            {
                bot.Notify(new InputEvent(0, InputEvent.InputKey.NoKey, false, false));
            }
        }

        private void Release(Character ch)
        {
            if (ch == null) return;
            int mask = Mask();
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Left, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Right, 0f, false));
            ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Sprint, false, true));
            if (jumpHeld)
            {
                jumpHeld = false;
                jumpTimer = 0f;
                ch.ReceiveEvent(new InputEvent(mask, InputEvent.InputKey.Jump, false, true));
            }
            stillTime = 0f;
        }

        private int Mask()
        {
            int n = me != null ? me.Number : 2;
            return 1 << (n - 1);
        }

        private int NetNumber()
        {
            if (me != null && me.AssociatedGamePlayer != null) return me.AssociatedGamePlayer.networkNumber;
            if (me != null && me.AssociatedLobbyPlayer != null) return me.AssociatedLobbyPlayer.networkNumber;
            return me != null ? me.Number : 2;
        }

        private Character LobbyBody()
        {
            if (me == null) return null;
            if (me.PlayerCharacter != null) return me.PlayerCharacter;
            if (me.AssociatedLobbyPlayer != null) return me.AssociatedLobbyPlayer.CharacterInstance;
            return null;
        }

        private Character MatchBody()
        {
            GamePlayer gp = GameApi.FindPlayer(NetNumber());
            return gp != null ? gp.CharacterInstance : null;
        }

        private Character HumanBody()
        {
            Player human = Human();
            if (human == null) return null;
            if (human.PlayerCharacter != null) return human.PlayerCharacter;
            if (human.AssociatedLobbyPlayer != null) return human.AssociatedLobbyPlayer.CharacterInstance;
            if (human.AssociatedGamePlayer != null) return human.AssociatedGamePlayer.CharacterInstance;
            return null;
        }

        private LobbyCursor MyCursor()
        {
            if (me == null) return null;
            if (me.PlayerCursor is LobbyCursor a) return a;
            if (me.AssociatedLobbyPlayer != null && me.AssociatedLobbyPlayer.CursorInstance is LobbyCursor b) return b;
            return null;
        }

        private Player FindMe()
        {
            if (bot == null) return null;
            PlayerManager pm = PlayerManager.GetInstance();
            for (int i = 1; i <= 4; i++)
            {
                Player p = pm.GetPlayer(i);
                if (p != null && p.UseController == bot) return p;
            }
            return null;
        }

        private static Player Human()
        {
            PlayerManager pm = PlayerManager.GetInstance();
            if (pm == null) return null;
            for (int i = 1; i <= 4; i++)
            {
                Player p = pm.GetPlayer(i);
                if (p != null && !(p.UseController is BotController)) return p;
            }
            return null;
        }
    }

    internal class BotController : Controller
    {
        public override void Awake()
        {
            base.Awake();
        }

        public override bool IsUsingPosition()
        {
            return false;
        }

        public override Vector2 GetVector(bool absolute = false)
        {
            return Vector2.zero;
        }

        public override void Reset()
        {
        }

        public override ControllerType GetControllerType()
        {
            return ControllerType.GENERIC;
        }
    }
}
