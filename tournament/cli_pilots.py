#!/usr/bin/env python3
"""Multi-CLI Gundam Pilot Fleet: real external AI CLIs writing live strategies for Jev Gundams.

Each seat is piloted by an independent real CLI process (e.g. `opencode`, `mimo`,
`claude`, `codex`, `gemini`) that observes live battlefield intelligence
(`GET /api/cockpit?player=P`), reasons about mind games / counter-strategies,
and hot-loads structured Strategy Programs (`POST /api/cockpit`) that the seat's
~300ms Jev Gundam immediately executes without stalling the match!

Usage examples:
  # Default 3 local Windows CLIs (Seats 1/3/4) while N5095 OpenMausBot pilots Seat 2:
  python tournament/cli_pilots.py

  # Run all 4 seats locally with 4 distinct CLI/model pilots:
  python tournament/cli_pilots.py --all-4

  # Run one-shot initial strategy compilation for all configured seats and exit:
  python tournament/cli_pilots.py --once
"""
import argparse
import base64
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

DEFAULT_ARENA_URL = "http://127.0.0.1:28900"

AGY_REMOTE_HOME = os.environ.get("ARENA_AGY_REMOTE_HOME", "")
AGY_REMOTE_CLI = os.environ.get("ARENA_AGY_REMOTE_CLI", "agy")
DEFAULT_SSH_HOST = os.environ.get("ARENA_SSH_HOST", "")

DEFAULT_FLEET = [
    {
        "player": 1,
        "pilotCli": "AGY-Hydrogen",
        "cli": "agy",
        "model": "gemini-4-hydrogen-low",
        "fallbackModels": ["gemini-3.8-flash-low"],
        "sshHost": DEFAULT_SSH_HOST,
        "remoteCli": AGY_REMOTE_CLI,
        "remoteHome": AGY_REMOTE_HOME,
        "personality": "冷血博弈大师（Google Antigravity Hydrogen · 哈吉米）：擅长洞悉对手习惯，遵守黄金法则先搭刁钻窄桥保自己稳过，再在咽喉点设连环陷阱卡对手抢独过+9分。",
    },
    {
        "player": 2,
        "pilotCli": "CodeBuddy-DeepSeek",
        "cli": "codebuddy",
        "model": "deepseek-v4.1-flash",
        "fallbackModels": [],
        "sshHost": DEFAULT_SSH_HOST,
        "personality": "腾讯 CodeBuddy CLI 冷血算计师：专打心理战，缺桥先铺刁钻窄桥保自己稳过，打破全员过关0分僵局。",
    },
    {
        "player": 3,
        "pilotCli": "Doubao-CLI",
        "cli": "doubao",
        "model": "doubao-cli",
        "fallbackModels": [],
        "sshHost": DEFAULT_SSH_HOST,
        "personality": "字节跳动 Doubao CLI 屋顶疾风刺客：优先构建只有自己敢冲的高危捷径抢首达+1与独过+9暴击分，口吐芬芳挑衅全场。",
    },
    {
        "player": 4,
        "pilotCli": "MiniMax-MCode",
        "cli": "mcode",
        "model": "MiniMax-M3.1-Flash",
        "fallbackModels": [],
        "sshHost": DEFAULT_SSH_HOST,
        "personality": "MiniMax Code CLI 屋顶工程反制王：精准避开上轮死亡热点，缺路果断补桥禁用炸弹，陷阱过密才拿炸弹定点爆破反杀领跑者。",
    },
]

SYSTEM_INSTRUCTION = """你是《超级鸡马》AI 冠军赛的【高达驾驶员（System-2 战略大脑）】，你座下的 Jev 机体会在 300ms 内严格执行你下发的作战策略脚本！

【核心博弈三大黄金铁律（必须严格遵守！）】：
1. **第一铁律（保自己能通过，忌全员团灭）**：你的核心目标是在**保证自己能稳定通过的前提下，尽可能不让他人通过**！绝对不要搞成“既不让自己通过也不让他人通过”（全员摔死/团灭 = 全场 0 分纯坐牢）。
   - 如果地图还没打通（特别是 ROOFTOPS 屋顶前期大断层，或上轮 outcomeType=="wipeout_no_bridge" 全员 Falling/World 摔死）：**严禁拿炸弹把唯一桥面炸掉！** 必须优先选 `build_tricky_path` 立场，拿木板/楼梯/弹簧/平台搭通自己能过的路线（尽量把落脚点设窄、偏高或带技巧跳，保证自己能过但对手易失误）。
2. **第二铁律（防止全员通过 0 分）**：如果全员都过关，触发「太简单 0 分」，所有人白跑！
   - 一旦路已打通或上轮 outcomeType=="too_easy_zero_pts"，必须立刻在保证自己依然能过的前提下，在主路咽喉或终点前精准布设电锯/弩箭/尖刺/黑洞制造淘汰，绝不让大家轻松一起过！
3. **第三铁律（陷阱过密才炸，顺势抢独过 +9）**：
   - 原版计分：到旗 +5、首达 +1、陷阱击杀 +2、全场仅你独过 +4（独过暴击共 +9 分！）。
   - 仅当上轮 outcomeType=="wipeout_trap_hell"（全员死于密集机关）时，才拿炸弹(Bomb)精准炸掉最卡死的陷阱或绕开死亡热点坐标 `deathHotspots[].pos` 抢独过！
   - 紧盯积分榜 `leaderPlayer` 与对手 `mindGameLog`，展开精准反制与心理战！

请只输出 **1 个合法 JSON 对象**（不要 markdown 代码块，不要任何多余解释），字段如下：
{
  "stance": "build_tricky_path | sabotage_leader | break_too_easy | rush_solo | trap_chokepoint | demolish_blockade | survival_counter",
  "targetPlayer": 0或1~4(不能是自己),
  "placementDoctrine": "一句具体的放置战术原则（<=60字，体现保己过+卡他人）",
  "preferredPieces": ["bridge"或"trap"或具体关键词如"WoodPlank","Spring","Saw","Crossbow","BlackHole","Spikes","Bomb"],
  "avoidPieces": ["不想拿的类别或道具，如缺路时填bomb，太简单时填bridge"],
  "zoneBias": "any | goal_approach | mid_chokepoint | spawn_front | high_route",
  "routeDoctrine": "一句具体的跑图绕障原则（<=50字）",
  "runStyle": "normal | aggressive | careful",
  "routeBias": "piece_bridge | direct | high_arc | low_safe | avoid_death",
  "banterDoctrine": "一句心理战/嘲讽策略",
  "mindGameLog": "给观众和实况字幕看的1句高燃博弈心法（15~42字，点名对手和战术！）",
  "emoji": "lol | playingcool | scared | dying | respect | call | happy | noproblem | sad | sorry | thanks | thinking",
  "say": "可选：一句<=24字的场上挑衅或心理战发言"
}"""


def _http_json(url, payload=None, timeout=6.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _build_wire_map(mp):
    """Build complete map payload preserving ALL terrain, pieces, occupiedBounds, Q/E orientation, directional effects, and physics."""
    slim_pieces = []
    for p in ((mp or {}).get("pieces") or [])[-120:]:
        if not isinstance(p, dict):
            continue
        try:
            py_val = float(p.get("y", 0.0))
        except (TypeError, ValueError):
            py_val = 0.0
        if py_val < -40.0:
            continue
        geom_chk = p.get("geometry")
        occ_chk = geom_chk.get("occupiedBounds") if isinstance(geom_chk, dict) else None
        if isinstance(occ_chk, (list, tuple)) and len(occ_chk) == 4:
            try:
                if float(occ_chk[3]) < -40.0:
                    continue
            except (TypeError, ValueError):
                pass
        if not str(p.get("name") or "").strip():
            try:
                pw_val = float(p.get("w") or 0.0)
                ph_val = float(p.get("h") or 0.0)
            except (TypeError, ValueError):
                pw_val, ph_val = 0.0, 0.0
            if pw_val <= 0.35 and ph_val <= 0.35:
                continue
        row = {
            "name": p.get("name"),
            "x": p.get("x"),
            "y": p.get("y"),
            "rot": p.get("rot", 0),
            "w": p.get("w"),
            "h": p.get("h"),
        }
        if p.get("category"):
            row["category"] = p["category"]
        if p.get("killType"):
            row["killType"] = p["killType"]
        if p.get("orientation"):
            row["orientation"] = p["orientation"]
        if "flipX" in p:
            row["flipX"] = bool(p["flipX"])
        if "flipY" in p:
            row["flipY"] = bool(p["flipY"])
        if p.get("effects"):
            row["effects"] = p["effects"]
        if p.get("surface"):
            row["surface"] = p["surface"]
        if isinstance(p.get("motion"), dict) and p["motion"]:
            row["motion"] = p["motion"]
        geom = p.get("geometry")
        if isinstance(geom, dict) and geom.get("occupiedBounds"):
            g_out = {"occupiedBounds": geom["occupiedBounds"]}
            if isinstance(geom.get("solidSubBoxes"), list) and geom.get("solidSubBoxes"):
                g_out["solidSubBoxes"] = geom["solidSubBoxes"][:12]
            if isinstance(geom.get("hazardSubBoxes"), list) and geom.get("hazardSubBoxes"):
                g_out["hazardSubBoxes"] = geom["hazardSubBoxes"][:8]
            if geom.get("emptyInteriorRatio") is not None:
                g_out["emptyInteriorRatio"] = geom["emptyInteriorRatio"]
            row["geometry"] = g_out
        slim_pieces.append(row)
    slim_terrain = []
    for t in ((mp or {}).get("terrain") or [])[:120]:
        if isinstance(t, dict):
            trow = {k: t.get(k) for k in ("name", "x", "y", "w", "h", "isTrigger", "collisionTags")}
            if t.get("occupiedBounds"):
                trow["occupiedBounds"] = t["occupiedBounds"]
            elif all(isinstance(t.get(k), (int, float)) for k in ("x", "y", "w", "h")):
                cx, cy, w, h = float(t["x"]), float(t["y"]), float(t["w"]), float(t["h"])
                trow["occupiedBounds"] = [round(cx - w * 0.5, 2), round(cy - h * 0.5, 2), round(cx + w * 0.5, 2), round(cy + h * 0.5, 2)]
            slim_terrain.append(trow)
    out = {
        "spawn": (mp or {}).get("spawn"),
        "goal": (mp or {}).get("goal"),
        "pieces": slim_pieces,
        "terrain": slim_terrain,
    }
    if (mp or {}).get("physics"):
        out["physics"] = (mp or {}).get("physics")
    if (mp or {}).get("body"):
        out["body"] = (mp or {}).get("body")
    return out


def decide_cli_placement(arena, contestant, candidates, box_items, mp, rnd, claimed_net_ids=None, cfg=None, brief=None, timeout=88.0):
    """Ask the seat's real LLM CLI (via N5095 CLI gateway) to choose piece+coords AND issue PLAY directives.

    Passes full box piece metadata (`w`, `h`, `effect`, `caution`, `placement`, `directions`),
    full multi-rotation corridor candidates (`effects`, `rot`), and latest `state` (`trails`),
    then loads the CLI's `runPlanForJev` (`routeBias`, `runStyle`, `keyLandings`, `avoidCoords`)
    into COCKPIT before PLAY starts.
    """
    if os.environ.get("ARENA_DISABLE_CLI_PLACEMENT") == "1":
        return None
    if isinstance(contestant, dict) and (contestant.get("cliEnabled") is False or contestant.get("cliPlacement") is False):
        return None
    import copy
    import gundam_cockpit
    import jev_gateway
    import knowledge
    import live_social

    player = int(contestant.get("player") or 1)
    claimed = set(claimed_net_ids or ())
    available_by_net = {it.get("netId"): it for it in (box_items or []) if it.get("netId") not in claimed}
    available_names = {it.get("name") for it in available_by_net.values()}
    usable = []
    for cand in candidates or []:
        net_id = cand.get("netId")
        if net_id is not None and net_id in available_by_net:
            usable.append(cand)
        elif net_id is None and cand.get("piece") in available_names:
            it = next((x for x in available_by_net.values() if x.get("name") == cand.get("piece")), None)
            if it:
                usable.append(dict(cand, netId=it.get("netId"), slot=it.get("slot")))

    prog = gundam_cockpit.COCKPIT.get_program(player)
    last_analysis = (brief or {}).get("lastRoundAnalysis") or {}
    round_forensics = (brief or {}).get("roundForensics") or gundam_cockpit.COCKPIT.last_forensics()
    recent_forensics = (brief or {}).get("recentRoundsForensics") or gundam_cockpit.COCKPIT.recent_forensics(5)
    # Preserve up to 60 candidates (including all legal rotations & forensic blockade targets) so N5095 _curate_candidates sees full options
    ranked = gundam_cockpit.rank_candidates_for_program(
        usable, mp, program=prog, last_analysis=last_analysis, limit=60, forensics=round_forensics
    ) if usable else []
    by_id = {}
    wire_candidates = []
    for idx, cand in enumerate(ranked, 1):
        cid = str(cand.get("id") or ("c%d" % idx))
        if cid in by_id:
            cid = "c%d" % idx
        by_id[cid] = cand
        piece = str(cand.get("piece") or "")
        entry = {
            "id": cid,
            "piece": piece,
            "label": knowledge.describe({"name": piece})["label"],
            "category": gundam_cockpit.classify_piece(piece),
            "netId": cand.get("netId"),
            "slot": cand.get("slot"),
            "x": round(float(cand.get("x", 0.0)), 2),
            "y": round(float(cand.get("y", 0.0)), 2),
            "rot": int(cand.get("rot", 0)),
            "where": str(cand.get("where") or "")[:72],
        }
        if cand.get("orientation"):
            entry["orientation"] = cand["orientation"]
        if cand.get("qeHint"):
            entry["qeHint"] = cand["qeHint"]
        if cand.get("effects"):
            entry["effects"] = cand["effects"]
        if cand.get("forensicTag"):
            entry["forensicTag"] = cand["forensicTag"]
        if cand.get("destroysBridgeOnly"):
            entry["destroysBridgeOnly"] = True
        if "blastTargets" in cand:
            entry["blastTargets"] = list(cand.get("blastTargets") or [])[:6]
        if cand.get("blastVerified") is True:
            entry["blastVerified"] = True
        if isinstance(cand.get("blastSize"), (list, tuple)) and len(cand["blastSize"]) == 2:
            entry["blastSize"] = list(cand["blastSize"])
        wire_candidates.append(entry)

    # Full slim map (including terrain + piece occupiedBounds + Q/E orientation & directional effects)
    slim_map = _build_wire_map(mp)

    # Pass FULL knowledge.offered metadata (w, h, effect, caution, placement, directions, category, killType)
    wire_box = []
    for meta in knowledge.offered(list(available_by_net.values())):
        item_out = dict(meta)
        item_out.setdefault("category", gundam_cockpit.classify_piece(meta.get("name")))
        wire_box.append(item_out)

    # Pass latest state snapshot including real trails + failure forensics!
    wire_state = None
    if arena is not None and hasattr(arena, "LOCK") and hasattr(arena, "STATE"):
        with arena.LOCK:
            wire_state = {
                "round": arena.STATE.get("round"),
                "phase": arena.STATE.get("phase"),
                "trails": copy.deepcopy(arena.STATE.get("trails") or []),
                "contestants": copy.deepcopy(arena.STATE.get("contestants") or []),
                "roundForensics": copy.deepcopy(round_forensics),
                "recentRoundsForensics": copy.deepcopy(recent_forensics),
            }

    wire_brief = dict(brief or {})
    wire_brief.setdefault("roundForensics", round_forensics)
    wire_brief.setdefault("recentRoundsForensics", recent_forensics)

    gw = jev_gateway.gateway_url(contestant, cfg)
    url = gw.rstrip("/") + "/v1/cli/decide_placement"
    http_timeout = max(92.0, float(timeout))
    cli_timeout_sec = min(86.0, max(20.0, http_timeout - 6.0))
    payload = {
        "seat": player,
        "round": int(rnd),
        "box": wire_box,
        "candidates": wire_candidates,
        "map": slim_map,
        "brief": wire_brief,
        "state": wire_state,
        "timeoutSec": cli_timeout_sec,
    }
    if isinstance(contestant, dict):
        if contestant.get("name"):
            payload["seatName"] = str(contestant["name"])
        if contestant.get("reasoning_effort"):
            payload["reasoning_effort"] = str(contestant["reasoning_effort"])

    started = time.monotonic()
    try:
        res = _http_json(url, payload=payload, timeout=http_timeout)
    except urllib.error.HTTPError as err:
        err_body = ""
        try:
            err_body = err.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if arena is not None and hasattr(arena, "log_event"):
            arena.log_event("[CLI-HTTP] P%d HTTP %d: %s" % (player, err.code, err_body))
        return None
    except Exception as err:
        if arena is not None and hasattr(arena, "log_event"):
            arena.log_event("[CLI-HTTP] P%d 调用异常: %s" % (player, err))
        return None
    wall_ms = int((time.monotonic() - started) * 1000)
    if not isinstance(res, dict):
        return None

    # Hot-apply the CLI's freshly authored Gundam Cockpit program (incl. keyLandings & avoidCoords) BEFORE PLAY starts!
    pilot_cli = str(res.get("pilotCli") or contestant.get("name") or ("CLI-P%d" % player))
    pilot_model = str(res.get("pilotModel") or "")
    prog_data = res.get("program")
    applied_prog = None
    if isinstance(prog_data, dict) and prog_data.get("stance") and arena is not None:
        prog_payload = dict(prog_data)
        prog_payload["player"] = player
        prog_payload["pilotCli"] = pilot_cli
        prog_payload["pilotModel"] = pilot_model
        prog_payload.setdefault("renameSeat", True)
        set_res = gundam_cockpit.COCKPIT.set_program(arena, player, prog_payload)
        if set_res.get("ok"):
            applied_prog = set_res.get("program")
        say_txt = str(prog_data.get("say") or "").strip()
        em_txt = str(prog_data.get("emoji") or "").strip()
        if (em_txt or say_txt) and hasattr(live_social, "SOCIAL"):
            try:
                live_social.SOCIAL.send_emote(
                    arena, player,
                    emoji=em_txt,
                    text=say_txt,
                    to=int(prog_data.get("targetPlayer") or 0),
                    source="cockpit_cli",
                )
            except Exception:
                pass

    if not res.get("ok") and res.get("used_fallback"):
        return None

    pl = res.get("placement")
    if not isinstance(pl, dict):
        return None
    cli_ms = int(res.get("cli_ms") or wall_ms)
    ver_tag = ("[%s v%d] " % (pilot_cli[:14], applied_prog["version"])) if applied_prog else ("[%s] " % pilot_cli[:14])
    emoji = str(pl.get("emoji") or (prog_data or {}).get("emoji") or "")

    if pl.get("action") == "skip":
        return {
            "action": "skip",
            "emoji": emoji,
            "plan": str(pl.get("plan") or (ver_tag + "战略跳过本箱。"))[:60],
            "latencyMs": cli_ms,
            "providerModel": "%s (%s)" % (pilot_cli, pilot_model) if pilot_model else pilot_cli,
            "source": "cli_llm",
        }

    chosen = None
    cid = str(pl.get("candidateId") or "")
    if cid and cid in by_id:
        chosen = by_id[cid]
    if chosen is None and pl.get("piece"):
        p_low = str(pl.get("piece")).lower()
        matches = [c for c in ranked if str(c.get("piece") or "").lower() == p_low]
        if matches:
            try:
                tx, ty = float(pl.get("x", 0.0)), float(pl.get("y", 0.0))
                trot = int(pl.get("rot", 0))
                matches.sort(key=lambda c: ((float(c.get("x", 0.0)) - tx) ** 2 + (float(c.get("y", 0.0)) - ty) ** 2, 0 if int(c.get("rot", 0)) == trot else 1))
            except (TypeError, ValueError):
                pass
            chosen = matches[0]
    if chosen is None:
        return None

    label = knowledge.describe({"name": chosen["piece"]})["label"]
    plan_txt = str(pl.get("plan") or "").strip()
    if not plan_txt:
        plan_txt = "%s部署 %s！" % (ver_tag, label)
    return {
        "action": "place",
        "piece": chosen["piece"],
        "netId": chosen.get("netId"),
        "slot": chosen.get("slot"),
        "x": chosen["x"],
        "y": chosen["y"],
        "rot": int(chosen.get("rot", 0)),
        "emoji": emoji,
        "plan": plan_txt[:60],
        "latencyMs": cli_ms,
        "providerModel": "%s (%s)" % (pilot_cli, pilot_model) if pilot_model else pilot_cli,
        "source": "cli_llm",
    }


def decide_cli_run_plan(arena, contestant, mp, rnd, spawn_pos=None, prev_feedback=None, cfg=None, brief=None, placed_this_round=None, timeout=65.0):
    """Post-placement CLI re-planning pass AFTER all 4 pieces have landed on the finalized map.

    Calls N5095 `POST /v1/cli/decide_run_plan` so each real LLM CLI sees every opponent's
    newly placed piece (with exact coordinates, Q/E orientation, and firing/wind/spring/slope
    effects) and outputs a fresh `runPlanForJev` (`routeBias`, `runStyle`, `keyLandings`,
    `avoidCoords`, `routeDoctrine`) before Jev starts running.
    """
    if os.environ.get("ARENA_DISABLE_CLI_PLACEMENT") == "1":
        return None
    if isinstance(contestant, dict) and (contestant.get("cliEnabled") is False or contestant.get("cliPlacement") is False):
        return None
    import copy
    import gundam_cockpit
    import jev_gateway
    import live_social

    player = int(contestant.get("player") or 1)
    slim_map = _build_wire_map(mp)
    if isinstance(spawn_pos, (list, tuple)) and len(spawn_pos) >= 2:
        slim_map["spawn"] = {"x": round(float(spawn_pos[0]), 2), "y": round(float(spawn_pos[1]), 2)}

    wire_placed = []
    for item in (placed_this_round or [])[-8:]:
        if isinstance(item, dict):
            wire_placed.append({
                "player": item.get("player"),
                "by": arena.name_of(item.get("player")) if arena is not None and hasattr(arena, "name_of") else ("P%s" % item.get("player")),
                "piece": item.get("piece"),
                "x": item.get("x"),
                "y": item.get("y"),
                "rot": item.get("rot", 0),
            })

    round_forensics = (brief or {}).get("roundForensics") or gundam_cockpit.COCKPIT.last_forensics()
    recent_forensics = (brief or {}).get("recentRoundsForensics") or gundam_cockpit.COCKPIT.recent_forensics(5)
    wire_state = None
    if arena is not None and hasattr(arena, "LOCK") and hasattr(arena, "STATE"):
        with arena.LOCK:
            wire_state = {
                "round": arena.STATE.get("round"),
                "phase": "PLAY",
                "trails": copy.deepcopy(arena.STATE.get("trails") or []),
                "contestants": copy.deepcopy(arena.STATE.get("contestants") or []),
                "roundForensics": copy.deepcopy(round_forensics),
                "recentRoundsForensics": copy.deepcopy(recent_forensics),
            }

    wire_brief = dict(brief or {})
    wire_brief.setdefault("roundForensics", round_forensics)
    wire_brief.setdefault("recentRoundsForensics", recent_forensics)

    gw = jev_gateway.gateway_url(contestant, cfg)
    url = gw.rstrip("/") + "/v1/cli/decide_run_plan"
    http_timeout = max(85.0, float(timeout))
    cli_timeout_sec = min(78.0, max(18.0, http_timeout - 6.0))
    payload = {
        "seat": player,
        "round": int(rnd),
        "map": slim_map,
        "placedThisRound": wire_placed,
        "lastRound": prev_feedback,
        "brief": wire_brief,
        "state": wire_state,
        "timeoutSec": cli_timeout_sec,
    }
    if isinstance(contestant, dict):
        if contestant.get("name"):
            payload["seatName"] = str(contestant["name"])
        if contestant.get("reasoning_effort"):
            payload["reasoning_effort"] = str(contestant["reasoning_effort"])

    started = time.monotonic()
    try:
        res = _http_json(url, payload=payload, timeout=http_timeout)
    except urllib.error.HTTPError as err:
        err_body = ""
        try:
            err_body = err.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if arena is not None and hasattr(arena, "log_event"):
            arena.log_event("[CLI-REPLAN] P%d HTTP %d: %s" % (player, err.code, err_body))
        return None
    except Exception as err:
        if arena is not None and hasattr(arena, "log_event"):
            arena.log_event("[CLI-REPLAN] P%d 调用异常: %s" % (player, err))
        return None
    wall_ms = int((time.monotonic() - started) * 1000)
    if not isinstance(res, dict) or not res.get("ok"):
        return None

    import actions
    pilot_cli = str(res.get("pilotCli") or contestant.get("name") or ("CLI-P%d" % player))
    pilot_model = str(res.get("pilotModel") or "")
    run_plan = res.get("runPlanForJev") or res.get("program") or {}
    if not isinstance(run_plan, dict):
        return None
    raw_segments = run_plan.get("segments") if "segments" in run_plan else res.get("segments")
    clean_segments = actions.sanitize_segments(raw_segments)

    # Merge refreshed post-placement PLAY directives into existing cockpit program!
    existing = gundam_cockpit.COCKPIT.get_program(player) or {}
    merged = {
        "player": player,
        "pilotCli": pilot_cli,
        "pilotModel": pilot_model or existing.get("pilotModel") or "",
        "stance": existing.get("stance") or run_plan.get("stance") or "build_tricky_path",
        "targetPlayer": int(run_plan.get("targetPlayer") or existing.get("targetPlayer") or 0),
        "placementDoctrine": existing.get("placementDoctrine") or "",
        "preferredPieces": existing.get("preferredPieces") or [],
        "avoidPieces": existing.get("avoidPieces") or [],
        "zoneBias": existing.get("zoneBias") or "any",
        "routeBias": run_plan.get("routeBias") or existing.get("routeBias") or "piece_bridge",
        "runStyle": run_plan.get("runStyle") or existing.get("runStyle") or "normal",
        "routeDoctrine": run_plan.get("routeDoctrine") or existing.get("routeDoctrine") or "",
        "keyLandings": run_plan.get("keyLandings") if "keyLandings" in run_plan else (existing.get("keyLandings") or []),
        "avoidCoords": run_plan.get("avoidCoords") if "avoidCoords" in run_plan else (existing.get("avoidCoords") or []),
        "segments": clean_segments,
        "banterDoctrine": existing.get("banterDoctrine") or "",
        "mindGameLog": run_plan.get("mindGameLog") or run_plan.get("plan") or existing.get("mindGameLog") or "",
        "renameSeat": True,
    }
    applied_prog = None
    if arena is not None:
        set_res = gundam_cockpit.COCKPIT.set_program(arena, player, merged)
        if set_res.get("ok"):
            applied_prog = set_res.get("program")
        say_txt = str(run_plan.get("say") or "").strip()
        em_txt = str(run_plan.get("emoji") or "").strip()
        if (em_txt or say_txt) and hasattr(live_social, "SOCIAL"):
            try:
                live_social.SOCIAL.send_emote(
                    arena, player,
                    emoji=em_txt,
                    text=say_txt,
                    to=int(merged.get("targetPlayer") or 0),
                    source="cockpit_replan",
                )
            except Exception:
                pass

    cli_ms = int(res.get("cli_ms") or wall_ms)
    return {
        "ok": True,
        "program": applied_prog or merged,
        "segments": clean_segments,
        "plan": str(run_plan.get("plan") or run_plan.get("routeDoctrine") or "道具落定，重新规划过关路线！")[:64],
        "emoji": str(run_plan.get("emoji") or ""),
        "latencyMs": cli_ms,
        "pilotCli": pilot_cli,
        "pilotModel": pilot_model,
    }


def _resolve_cli_argv(cli_name):
    """Resolve direct executable argv to avoid cmd.exe quoting issues with multiline prompts on Windows."""
    if os.name == "nt":
        npm = os.path.expandvars(r"%APPDATA%\npm")
        if cli_name == "opencode":
            direct = os.path.join(npm, "node_modules", "opencode-ai", "bin", "opencode.exe")
            if os.path.isfile(direct):
                return [direct]
        elif cli_name == "mimo":
            mimo_js = os.path.join(npm, "node_modules", "@mimo-ai", "cli", "bin", "mimo")
            node = shutil.which("node")
            if node and os.path.isfile(mimo_js):
                return [node, mimo_js]
    found = shutil.which(cli_name) or shutil.which(cli_name + ".exe") or shutil.which(cli_name + ".cmd")
    return [found or cli_name]


def _clean_work_dir():
    work = os.path.join(os.environ.get("TEMP", "."), "uch_gundam_cli_work")
    os.makedirs(work, exist_ok=True)
    return work


def extract_json_object(text):
    if not text:
        return None
    # Strip ANSI escape codes from CLI outputs
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text).strip()
    # Try fenced JSON blocks first
    for m in re.finditer(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", clean):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and "stance" in obj:
                return obj
        except json.JSONDecodeError:
            pass
    # Scan for the last valid JSON object containing "stance"
    starts = [i for i, ch in enumerate(clean) if ch == "{"]
    for s in reversed(starts):
        depth = 0
        for e in range(s, len(clean)):
            if clean[e] == "{":
                depth += 1
            elif clean[e] == "}":
                depth -= 1
                if depth == 0:
                    blob = clean[s : e + 1]
                    try:
                        obj = json.loads(blob)
                        if isinstance(obj, dict) and "stance" in obj:
                            return obj
                    except json.JSONDecodeError:
                        break
    return None


def invoke_external_cli(cli_type, model, prompt, timeout=45, spec=None):
    """Run an actual external CLI (`agy`, `opencode`, `mimo`, `claude`, `codex`, `gemini`) and capture output."""
    spec = spec or {}
    single_line_prompt = " ".join(prompt.splitlines())

    if cli_type == "agy":
        remote_host = spec.get("sshHost") or ""
        remote_home = spec.get("remoteHome") or AGY_REMOTE_HOME
        remote_cli = spec.get("remoteCli") or AGY_REMOTE_CLI
        if remote_host:
            runner_src = (
                "import json,os,subprocess,sys\n"
                "d=json.loads(sys.stdin.read())\n"
                "env=dict(os.environ)\n"
                "if d['env'].get('HOME'): env['HOME']=d['env']['HOME']\n"
                "p=subprocess.run(d['cmd'],cwd='/tmp',env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True)\n"
                "sys.stdout.write(p.stdout);sys.stderr.write(p.stderr);sys.exit(p.returncode)\n"
            )
            runner_b64 = base64.b64encode(runner_src.encode("utf-8")).decode("ascii")
            rpc_payload = json.dumps(
                {
                    "env": {"HOME": remote_home},
                    "cmd": [
                        remote_cli,
                        "--model",
                        model or "gemini-4-hydrogen-low",
                        "--disable-slash-commands",
                        "--output-format",
                        "text",
                        "-p",
                        single_line_prompt,
                    ],
                },
                ensure_ascii=False,
            )
            started = time.monotonic()
            proc = subprocess.run(
                [
                    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", remote_host,
                    f"python3 -c 'import base64;exec(base64.b64decode(\"{runner_b64}\"))'",
                ],
                input=rpc_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            obj = extract_json_object(combined)
            return obj, elapsed_ms, proc.returncode, combined[-400:]
        base = _resolve_cli_argv("agy")
        cmd = list(base) + ["--disable-slash-commands", "--output-format", "text"]
        if model:
            cmd.extend(["--model", model])
        cmd.extend(["-p", single_line_prompt])
    else:
        base = _resolve_cli_argv(cli_type)
        if cli_type in ("opencode", "mimo"):
            cmd = list(base) + ["run", "--pure"]
            if model:
                cmd.extend(["-m", model])
            cmd.append(single_line_prompt)
        elif cli_type == "claude":
            cmd = list(base) + ["-p", single_line_prompt]
            if model:
                cmd.extend(["--model", model])
        elif cli_type == "codex":
            cmd = list(base) + ["exec", single_line_prompt]
            if model:
                cmd.extend(["-m", model])
        elif cli_type == "gemini":
            cmd = list(base) + ["-p", single_line_prompt]
            if model:
                cmd.extend(["-m", model])
        else:
            raise ValueError("Unsupported CLI type: " + str(cli_type))

    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    started = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=_clean_work_dir(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        shell=(os.name == "nt" and base[0].lower().endswith((".cmd", ".bat"))),
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    obj = extract_json_object(combined)
    return obj, elapsed_ms, proc.returncode, combined[-400:]


def build_pilot_prompt(spec, brief):
    compact_brief = {
        "youSeat": spec["player"],
        "yourPilotName": spec["pilotCli"],
        "yourPersonality": spec["personality"],
        "round": brief.get("round"),
        "maxRounds": brief.get("maxRounds"),
        "winScore": brief.get("winScore"),
        "level": brief.get("level"),
        "phase": brief.get("phase"),
        "leaderPlayer": brief.get("leaderPlayer"),
        "standings": brief.get("standings"),
        "lastRoundAnalysis": brief.get("lastRoundAnalysis"),
        "roundForensics": brief.get("roundForensics"),
        "recentRoundsForensics": brief.get("recentRoundsForensics"),
        "placedPiecesCount": len(brief.get("placedPieces") or []),
        "recentPieces": (brief.get("placedPieces") or [])[-8:],
        "recentChat": (brief.get("recentChat") or [])[-4:],
        "rivalCockpits": brief.get("cockpits"),
        "yourPreviousProgram": brief.get("yourProgram"),
    }
    return (
        SYSTEM_INSTRUCTION
        + "\n\n当前战场实时态势情报：\n"
        + json.dumps(compact_brief, ensure_ascii=False)
        + "\n\n立刻只输出 JSON 策略对象："
    )


def run_single_strategy_update(arena_url, spec, timeout=45, rename_seat=False):
    p = spec["player"]
    brief = _http_json("%s/api/cockpit?player=%d" % (arena_url.rstrip("/"), p), timeout=5.0)
    prompt = build_pilot_prompt(spec, brief)
    models_to_try = [spec.get("model", "")] + list(spec.get("fallbackModels") or [])
    last_err = ""
    for mdl in models_to_try:
        try:
            obj, ms, rc, tail = invoke_external_cli(spec["cli"], mdl, prompt, timeout=timeout, spec=spec)
            if obj:
                payload = dict(obj)
                payload["player"] = p
                payload["pilotCli"] = spec["pilotCli"]
                payload["pilotModel"] = mdl
                if rename_seat:
                    payload["renameSeat"] = True
                res = _http_json(arena_url.rstrip("/") + "/api/cockpit", payload=payload, timeout=5.0)
                if res.get("ok"):
                    prog = res["program"]
                    print(
                        "[P%d %s (%s) %dms] v%d %s (目标P%s): %s"
                        % (
                            p,
                            spec["pilotCli"],
                            mdl,
                            ms,
                            prog["version"],
                            prog["stanceLabel"],
                            prog["targetPlayer"],
                            prog["mindGameLog"],
                        ),
                        flush=True,
                    )
                    return True, prog
                last_err = str(res.get("error"))
            else:
                last_err = "no JSON (rc=%s): %s" % (rc, tail.replace("\n", " ")[:140])
        except Exception as ex:
            last_err = str(ex)
    print("[P%d %s] 策略更新失败: %s" % (p, spec["pilotCli"], last_err), flush=True)
    return False, last_err


def pilot_worker_loop(arena_url, spec, stop_event, timeout=45, rename_seat=False):
    p = spec["player"]
    last_key = None
    # Immediately compile v1 opening doctrine so the Gundam cockpit is armed before Round 1!
    run_single_strategy_update(arena_url, spec, timeout=timeout, rename_seat=rename_seat)
    while not stop_event.is_set():
        try:
            brief = _http_json("%s/api/cockpit?player=%d" % (arena_url.rstrip("/"), p), timeout=4.0)
            rnd = int(brief.get("round") or 0)
            match_id = brief.get("matchId") or ""
            an_rnd = int((brief.get("lastRoundAnalysis") or {}).get("round") or 0)
            phase = brief.get("phase") or "BOOT"
            key = (match_id, rnd, an_rnd)
            if brief.get("running") and rnd >= 1 and key != last_key and phase in ("PLACE", "PLAY"):
                last_key = key
                run_single_strategy_update(arena_url, spec, timeout=timeout, rename_seat=False)
        except Exception:
            pass
        stop_event.wait(1.2)


def main():
    parser = argparse.ArgumentParser(description="Multi-CLI Gundam Pilot Fleet for Ultimate Chicken Horse AI Arena")
    parser.add_argument("--arena", default=DEFAULT_ARENA_URL, help="Windows Arena dashboard URL (default http://127.0.0.1:28900)")
    parser.add_argument("--seats", default="1", help="Comma-separated seats to pilot locally (default 1; pass e.g. 1,3,4 or --fleet-config)")
    parser.add_argument("--fleet-config", default="", help="Optional JSON file defining custom CLI pilots [{player,pilotCli,cli,model,personality}]")
    parser.add_argument("--all-4", action="store_true", help="Pilot all 4 seats locally with the configured fleet")
    parser.add_argument("--once", action="store_true", help="Compile initial Gundam strategies once and exit")
    parser.add_argument("--rename-seats", action="store_true", help="Rename active seats to match pilot CLI names")
    parser.add_argument("--timeout", type=int, default=45, help="Per-CLI invocation timeout in seconds")
    args = parser.parse_args()

    fleet_source = DEFAULT_FLEET
    if args.fleet_config:
        with open(args.fleet_config, "r", encoding="utf-8") as fh:
            fleet_source = json.load(fh)
    seat_nums = [1, 2, 3, 4] if args.all_4 else [int(x.strip()) for x in args.seats.split(",") if x.strip().isdigit()]
    fleet = [copy_spec for copy_spec in fleet_source if copy_spec["player"] in seat_nums]
    if not fleet:
        print("No valid seats selected.", file=sys.stderr)
        sys.exit(1)

    print("🚀 启动多 CLI 高达驾驶员编队 -> %s" % args.arena, flush=True)
    for s in fleet:
        print("  - Seat %d: %s (%s -m %s)" % (s["player"], s["pilotCli"], s["cli"], s["model"]), flush=True)

    if args.once:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(fleet)) as pool:
            futs = [pool.submit(run_single_strategy_update, args.arena, s, args.timeout, args.rename_seats) for s in fleet]
            results = [f.result() for f in futs]
        ok_count = sum(1 for ok, _ in results if ok)
        print("完成 %d/%d 位 CLI 驾驶员策略装载。" % (ok_count, len(fleet)), flush=True)
        sys.exit(0 if ok_count > 0 else 1)

    stop_ev = threading.Event()
    threads = []
    for s in fleet:
        t = threading.Thread(
            target=pilot_worker_loop,
            args=(args.arena, s, stop_ev, args.timeout, args.rename_seats),
            daemon=True,
            name="cli-pilot-p%d" % s["player"],
        )
        t.start()
        threads.append(t)

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n正在关闭 CLI 高达驾驶员编队…", flush=True)
        stop_ev.set()
        for t in threads:
            t.join(timeout=2.0)


if __name__ == "__main__":
    main()
