#!/usr/bin/env python3
"""Stdio-to-LAN-HTTP MCP bridge for stdio-only MCP clients (e.g. Claude Desktop / CLI agents).

Usage:
    python tournament/mcp_stdio.py --url http://192.168.x.x:28901/mcp [--token YOUR_TOKEN]
"""
import argparse
import json
import sys
import urllib.error
import urllib.request


def forward(url, token, session_id, line):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    req = urllib.request.Request(url, data=line.encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        new_sid = resp.headers.get("Mcp-Session-Id") or session_id
        body = resp.read().decode("utf-8").strip()
        return new_sid, body


def main():
    parser = argparse.ArgumentParser(description="Stdio MCP bridge to UCH AI Arena LAN MCP server")
    parser.add_argument("--url", default="http://127.0.0.1:28901/mcp", help="Remote LAN MCP HTTP endpoint")
    parser.add_argument("--token", default="", help="Optional Bearer token")
    args = parser.parse_args()

    session_id = ""
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            session_id, reply = forward(args.url, args.token, session_id, line)
            if reply:
                sys.stdout.write(reply + "\n")
                sys.stdout.flush()
        except Exception as ex:
            try:
                req_id = json.loads(line).get("id")
            except Exception:
                req_id = None
            err = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(ex)}}
            sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
