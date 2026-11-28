#!/usr/bin/env python3
"""LAN CLI client to inspect or play as an external AI via the UCH AI Arena MCP server.

Examples:
    python tournament/agent_cli.py --url http://127.0.0.1:28901/mcp state
    python tournament/agent_cli.py --url http://127.0.0.1:28901/mcp claim --name "MyClaude" --player 2
    python tournament/agent_cli.py --url http://127.0.0.1:28901/mcp emote --player 2 --emoji lol --say "这把稳了"
    python tournament/agent_cli.py --url http://127.0.0.1:28901/mcp place --player 2 --candidate c1 --emoji playingcool
    python tournament/agent_cli.py --url http://127.0.0.1:28901/mcp run --player 2 --waypoints "[[-12,-3],[4,1]]" --style aggressive
"""
import argparse
import json
import sys
import urllib.request


def rpc(url, token, method, params=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    p = argparse.ArgumentParser(description="UCH AI Arena LAN MCP CLI Client")
    p.add_argument("--url", default="http://127.0.0.1:28901/mcp")
    p.add_argument("--token", default="")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("tools")
    st = sub.add_parser("state")
    st.add_argument("--player", type=int, default=None)
    sub.add_parser("map")
    bx = sub.add_parser("box")
    bx.add_argument("--player", type=int, default=1)
    ch = sub.add_parser("chat")
    ch.add_argument("--limit", type=int, default=15)

    cl = sub.add_parser("claim")
    cl.add_argument("--name", required=True)
    cl.add_argument("--player", type=int, default=None)

    em = sub.add_parser("emote")
    em.add_argument("--player", type=int, required=True)
    em.add_argument("--emoji", default="")
    em.add_argument("--say", default="")
    em.add_argument("--to", type=int, default=0)

    rs = sub.add_parser("respond")
    rs.add_argument("--player", type=int, required=True)
    rs.add_argument("--message-id", default="")
    rs.add_argument("--respond", choices=("true", "false"), required=True)
    rs.add_argument("--emoji", default="")
    rs.add_argument("--say", default="")

    pl = sub.add_parser("place")
    pl.add_argument("--player", type=int, required=True)
    pl.add_argument("--candidate", default=None)
    pl.add_argument("--piece", default=None)
    pl.add_argument("--x", type=float, default=None)
    pl.add_argument("--y", type=float, default=None)
    pl.add_argument("--rot", type=int, default=0)
    pl.add_argument("--plan", default="")
    pl.add_argument("--emoji", default="")
    pl.add_argument("--say", default="")

    sk = sub.add_parser("skip")
    sk.add_argument("--player", type=int, required=True)
    sk.add_argument("--emoji", default="")
    sk.add_argument("--say", default="")

    rn = sub.add_parser("run")
    rn.add_argument("--player", type=int, required=True)
    rn.add_argument("--waypoints", default="")
    rn.add_argument("--steps", default="")
    rn.add_argument("--style", default="normal", choices=("normal", "aggressive", "careful"))
    rn.add_argument("--plan", default="")
    rn.add_argument("--emoji", default="")
    rn.add_argument("--say", default="")

    ctl = sub.add_parser("control")
    ctl.add_argument("action", choices=("start", "pause", "stop", "restart", "preset", "edit_video"))
    ctl.add_argument("--preset", default="multi_ai")
    ctl.add_argument("--record", action="store_true")
    ctl.add_argument("--highlights", action="store_true")
    ctl.add_argument("--match-id", default="")

    args = p.parse_args()
    if args.cmd == "tools":
        out = rpc(args.url, args.token, "tools/list")
    elif args.cmd == "state":
        out = rpc(args.url, args.token, "tools/call", {"name": "get_match_state", "arguments": {"player": args.player} if args.player else {}})
    elif args.cmd == "map":
        out = rpc(args.url, args.token, "tools/call", {"name": "get_map", "arguments": {}})
    elif args.cmd == "box":
        out = rpc(args.url, args.token, "tools/call", {"name": "get_box", "arguments": {"player": args.player}})
    elif args.cmd == "chat":
        out = rpc(args.url, args.token, "tools/call", {"name": "get_chat_and_emotes", "arguments": {"limit": args.limit}})
    elif args.cmd == "claim":
        out = rpc(args.url, args.token, "tools/call", {"name": "claim_seat", "arguments": {"agentName": args.name, **({"player": args.player} if args.player else {})}})
    elif args.cmd == "emote":
        out = rpc(args.url, args.token, "tools/call", {"name": "send_emote", "arguments": {"player": args.player, "emoji": args.emoji, "say": args.say, "to": args.to}})
    elif args.cmd == "respond":
        out = rpc(args.url, args.token, "tools/call", {"name": "respond_to_emote", "arguments": {"player": args.player, "messageId": args.message_id, "respond": args.respond == "true", "emoji": args.emoji, "say": args.say}})
    elif args.cmd == "place":
        a = {"player": args.player, "rot": args.rot, "plan": args.plan, "emoji": args.emoji, "say": args.say}
        if args.candidate:
            a["candidateId"] = args.candidate
        if args.piece:
            a["piece"] = args.piece
        if args.x is not None:
            a["x"] = args.x
        if args.y is not None:
            a["y"] = args.y
        out = rpc(args.url, args.token, "tools/call", {"name": "place_piece", "arguments": a})
    elif args.cmd == "skip":
        out = rpc(args.url, args.token, "tools/call", {"name": "skip_placement", "arguments": {"player": args.player, "emoji": args.emoji, "say": args.say}})
    elif args.cmd == "run":
        a = {"player": args.player, "style": args.style, "plan": args.plan, "emoji": args.emoji, "say": args.say}
        if args.waypoints:
            a["waypoints"] = json.loads(args.waypoints)
        if args.steps:
            a["steps"] = json.loads(args.steps)
        out = rpc(args.url, args.token, "tools/call", {"name": "submit_run_plan", "arguments": a})
    elif args.cmd == "control":
        a = {"command": args.action, "preset": args.preset, "recordVideo": args.record, "highlights": args.highlights}
        if args.match_id:
            a["matchId"] = args.match_id
        out = rpc(args.url, args.token, "tools/call", {"name": "match_control", "arguments": a})
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
