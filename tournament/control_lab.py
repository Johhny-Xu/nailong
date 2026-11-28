"""Standalone experimental controller; production matches retain scripted input."""
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import time
import urllib.request

import brain
import jev_controller as control

ROOT = Path(__file__).resolve().parents[1]


class DiagnosticSelector:
    """A named test driver, not an AI and never a silent Jev fallback."""
    def choose(self, state, checkpoint=lambda: None):
        checkpoint()
        runner = state["runner"]
        right = state["targetRelation"]["horizontal"] != "left"
        direction = "right" if right else "left"
        if runner.get("onGround") and not runner.get("jumpHeld"):
            action = direction+"_jump"
        elif runner.get("onGround"):
            action = direction+"_walk"
        elif runner["velocity"][1] > 0 and runner.get("jumpHeld"):
            action = direction+"_jump"
        else:
            action = direction+"_run"
        return {"action": action, "selector": "diagnostic", "notice": "固定测试驱动，非 Jev 模型"}


def config():
    return json.loads((ROOT / "tournament/config.json").read_text(encoding="utf-8"))


def require_idle():
    try:
        with urllib.request.urlopen("http://127.0.0.1:28900/api/state", timeout=2) as r: state = json.load(r)
    except OSError: return
    if state.get("running"): raise control.ControlError("busy", "正式比赛进行中，请先结束比赛再做实验")


def main():
    parser = argparse.ArgumentParser(description="Jev 短动作实验台；不会修改正式比赛配置")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="只读检查实验接口与 Jev 配置")
    run = sub.add_parser("run", help="为当前跑图选手执行一次实验尝试")
    run.add_argument("--player", type=int, required=True)
    run.add_argument("--seconds", type=float, default=12)
    run.add_argument("--diagnostic", action="store_true", help="使用固定测试驱动，不调用 Jev")
    run.add_argument("--plan", type=Path, help="提供带 plan/waypoints 的路线 JSON")
    run.add_argument("--seat", type=int, choices=range(1, 5), help="让对应席位的真实模型规划一次路线")
    run.add_argument("--motor", choices=("raw", "skills"), default="raw", help="raw 为短按键基线，skills 为测量特征与短动作片段")
    run.add_argument("--allow-uncertain", action="store_true", help="仅本次实验继续执行低置信度选择，不修改已保存门槛")
    play = sub.add_parser("replay", help="用引擎记录的实际按键重放，不再调用模型")
    play.add_argument("trace", type=Path)
    play.add_argument("--player", type=int, required=True)
    args = parser.parse_args()
    cfg = config(); settings = control.Settings.from_config(cfg); game = control.LocalGame()
    if args.command == "status":
        status=game("/control")
        print(json.dumps({"正式比赛": "原脚本模式", "实验接口版本": status.get("version"), "实验正在运行": bool(status.get("session") and not status.get("finished")), "Jev已配置": bool(settings.api_key), "Jev模型": settings.model}, ensure_ascii=False))
        return
    require_idle()
    if args.command == "run" and args.allow_uncertain:
        settings = replace(settings, min_confidence=0)
    arena = game("/arena")
    if not arena.get("armed") or arena.get("busy") or arena.get("turn") != args.player:
        raise control.ControlError("phase", "须先进入 AI 跑图阶段，并轮到指定选手且没有尝试正在执行")
    if args.command == "replay":
        rows = [json.loads(line) for line in args.trace.read_text(encoding="utf-8").splitlines() if line.strip()]
        script = control.playback_script(rows, args.player)
        # Replay is one normal scored attempt, not a free checkpoint probe.
        req = urllib.request.Request(game.url+"/attempt", data=json.dumps(script).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as r: result=json.load(r)
        print(json.dumps({"重放结果": result}, ensure_ascii=False))
        return
    if args.plan and args.seat: raise control.ControlError("config", "路线文件与模型规划只能选一种")
    if args.diagnostic and args.motor != "raw": raise control.ControlError("config", "固定测试驱动仅用于原始按键基线")
    selector = DiagnosticSelector() if args.diagnostic else control.JevSelector(settings)
    mp = game("/map")
    goal = [(mp.get("goal") or {}).get(k) for k in ("x", "y")]
    raw = {"plan": "接近旗子", "waypoints": [goal]}
    if args.plan:
        raw = json.loads(args.plan.read_text(encoding="utf-8"))
    elif args.seat:
        spec = next((s for s in cfg.get("contestants", []) if s.get("player") == args.seat), None)
        if not spec or not spec.get("apiKey"): raise control.ControlError("config", "指定席位尚未配置真实模型")
        spawn=next(([p['x'],p['y']] for p in arena.get('spawns',[]) if p.get('player')==args.player),None)
        with urllib.request.urlopen(game.url+'/screenshot?view=level&long=1024',timeout=12) as response:image=response.read()
        raw, _ = control.plan_with_model(spec,mp,args.player,spawn,image_png=image)
    plan = control.route_plan(raw, goal)
    directory = ROOT / "logs" / ("control_"+time.strftime("%Y%m%d_%H%M%S")+"_"+str(time.time_ns())[-6:])
    directory.mkdir(parents=True)
    secrets = [s.get("apiKey") for s in cfg.get("contestants", [])]+[(cfg.get("controller") or {}).get("apiKey"),(cfg.get("commentator") or {}).get("apiKey")]
    def record(row):
        text=json.dumps(row,ensure_ascii=False)
        for key in secrets:
            if key: text=text.replace(key,"••••")
        with (directory/"control.jsonl").open("a",encoding="utf-8") as stream:stream.write(text+"\n")
    record({"kind":"provenance","selector":"diagnostic" if args.diagnostic else "jev","motor":args.motor,"minConfidence":settings.min_confidence,"strategySource":"seat" if args.seat else "file" if args.plan else "goal_only"})
    if args.motor == "skills":
        import jev_skills
        runner = jev_skills.run_attempt
    else: runner = control.run_attempt
    extra = {"refresh_map": lambda: game("/map")} if args.motor == "skills" else {}
    result=runner(game,selector,settings,args.player,mp,plan,timeout=args.seconds,record=record,**extra)
    print(json.dumps({"结果":result.get("result"),"决策次数":(result.get("control") or {}).get("decisions"),"记录":str(directory/"control.jsonl")},ensure_ascii=False))


if __name__ == "__main__":
    try: main()
    except control.ControlError as error:
        print("实验未完成："+str(error),file=sys.stderr);sys.exit(1)
    except brain.ModelError:
        print("实验未完成：路线规划模型请求失败，请检查对应席位的连接设置。",file=sys.stderr);sys.exit(1)
    except KeyboardInterrupt:
        print("实验已取消。",file=sys.stderr);sys.exit(130)
    except (OSError,ValueError):
        print("实验未完成：本地接口或文件无法读取，请检查游戏和参数后重试。",file=sys.stderr);sys.exit(1)
