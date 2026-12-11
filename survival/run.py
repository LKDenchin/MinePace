"""Launch a MinePace survival episode on the configured Minecraft server."""
import argparse
import json
import os
import time
from pathlib import Path
from .repair import RepairLibrary
from .strategy import run_strategy
from .actions import run_actions
from .operator_input import instruction_reader
from .plan_run import run_plan
from .planner import MilestonePlanner
from .world import SurvivalWorld

PHASES = {"started": "开始", "executing": "本地执行", "retrying": "重试",
          "waiting_for_model": "等待模型", "observed": "已更新", "finished": "回合已结束"}
TERMINALS = {"success": "目标完成", "died": "角色死亡", "stage_blocked": "计划阶段受阻",
             "invalid_program_stall": "连续规划无效", "no_progress_stall": "持续无进展",
             "call_limit": "达到调用预算", "step_limit": "达到动作预算",
             "time_limit": "达到时间预算", "stage_limit": "达到阶段预算", "error":"运行错误",
             "plan_unavailable":"未获得有效计划","goal_reached":"目标完成","plan_complete":"计划结束"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=25565)
    parser.add_argument("--username", default="MinePace")
    parser.add_argument("--model", default=os.getenv("MINEPACE_MODEL","deepseek-flash"))
    parser.add_argument("--base-url", default=os.getenv("MINEPACE_BASE_URL"))
    parser.add_argument("--skill-db", type=Path, default=Path.home() / ".minepace" / "skills.sqlite3")
    parser.add_argument("--goal", default="diamond")
    parser.add_argument("--mode", choices=["hierarchical","plan", "program"], default="hierarchical",
                        help="plan: fixed route + local skills, model only on stall; "
                             "program: model-authored action programs")
    parser.add_argument("--steps", default=None,
                        help="action budget for --mode program; 0 or unlimited removes the cap")
    parser.add_argument("--calls", default=None,
                        help="model call budget; default 20 for plan and 16 for program; "
                             "0 or unlimited removes the cap")
    parser.add_argument("--viewer", type=Path,
                        help="prismarine-viewer module path; serves a live 3D view of the bot")
    parser.add_argument("--viewer-port", type=int, default=3007)
    parser.add_argument("--operator-inbox",type=Path, help="Optional file for operator prompts")
    parser.add_argument("--chat-operator", help="Exact player name whose !mp chat instructions are accepted")
    parser.add_argument("--hud", type=Path, help="Optional viewer inventory JSON file")
    parser.add_argument("--progress", type=Path, help="Optional append-only JSONL state log")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "plan" and args.goal != "dragon":
        parser.error("the legacy plan benchmark requires --goal dragon")
    if args.chat_operator:
        if args.host not in ("127.0.0.1","localhost","::1"):
            parser.error("chat control requires a local Minecraft server")
        if args.chat_operator == args.username:
            parser.error("the human player and bot must have different names")
        os.environ["MINEPACE_CHAT_OPERATOR"] = args.chat_operator

    def budget(value, name):
        if value is None:
            return None
        text = str(value).strip().lower()
        if text in ("unlimited", "none", "inf", "infinite"):
            return None
        if not text.lstrip("+").isdigit():
            parser.error(f"{name} must be a non-negative integer or 'unlimited'")
        return int(text) or None

    default_calls = "20" if args.mode == "plan" else "16"
    steps = budget(args.steps, "--steps")
    calls = budget(args.calls if args.calls is not None else default_calls, "--calls")
    if args.mode == "program" and steps is None and args.steps is None:
        steps = 1200
    if args.viewer:
        os.environ["MINEPACE_VIEWER_MODULE"] = str(args.viewer.resolve())
        os.environ["MINEPACE_VIEWER_PORT"] = str(args.viewer_port)
    if not args.base_url and not args.model.startswith("deepseek"):
        parser.error("--base-url is required for models other than DeepSeek")
    base_url = args.base_url or "https://api.deepseek.com/v1"
    planner = MilestonePlanner(args.model,base_url)
    for path in (args.output,args.hud,args.progress):
        if path:
            path.parent.mkdir(exist_ok=True,parents=True)
    last_state = dict(steps=0,planner_calls=0,inventory={})

    def label(state):
        phase = PHASES.get(state["phase"], state["phase"])
        reason = TERMINALS.get(state.get("terminal"), state.get("terminal"))
        head = state.get("stage") or phase
        parts = (head, phase if state.get("stage") else None, reason,
                 f"调用 {state['planner_calls']} 次", f"动作 {state['steps']}", "库存")
        return "｜".join(part for part in parts if part)

    def update_hud(state):
        temp = args.hud.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(label=label(state), items=state["inventory"], updated_at=round(time.time()*1000),
                                             phase=state["phase"], terminal=state.get("terminal")),
                                   ensure_ascii=False), encoding="utf8")
        temp.replace(args.hud)

    def on_update(state):
        last_state.update(state)
        if args.progress:
            with args.progress.open("a",encoding="utf8") as stream:
                stream.write(json.dumps(dict(time=time.strftime("%Y-%m-%dT%H:%M:%S"),
                    phase=state["phase"], stage=state.get("stage"), steps=state["steps"],
                    planner_calls=state["planner_calls"], inventory=state["inventory"],
                    detail=state.get("detail"), terminal=state.get("terminal")),
                    ensure_ascii=False)+"\n")
        if args.hud:
            update_hud(state)

    with args.output.open("x",encoding="utf8") as stream:
        world = None
        try:
            world = SurvivalWorld(args.host,args.port,args.username)
            hint_reader = instruction_reader(args.operator_inbox) if args.operator_inbox else None
            if args.chat_operator:
                file_reader = hint_reader
                def hint_reader():
                    return world.read_chat_hint() or (file_reader() if file_reader else None)
            if args.mode == "hierarchical":
                report = run_strategy(world,planner,args.goal,steps,calls,on_update, hint_reader, RepairLibrary(args.skill_db))
            elif args.mode == "plan":
                report = run_plan(world,planner,goal=args.goal,call_limit=calls,
                                  on_update=on_update if (args.hud or args.progress) else None,
                                  read_hint=hint_reader)
            else:
                report = run_actions(world,planner,goal=args.goal,step_limit=steps,call_limit=calls,
                                     on_update=on_update if (args.hud or args.progress) else None,
                                     read_hint=hint_reader)
            if args.hud or args.progress:
                on_update(dict(phase="finished",terminal=report["status"],steps=report.get("steps",0),
                               planner_calls=report.get("planner_calls",0),inventory=report.get("inventory",{})))
            report["mode"] = args.mode
            report["model"] = planner.model
            report["requests"] = planner.requests
            report["budget"] = {"steps": steps, "calls": calls}
            json.dump(report,stream,ensure_ascii=False,indent=2)
            print(report["status"])
        except Exception as exc:
            if args.hud or args.progress:
                try:
                    on_update(dict(last_state,phase="finished",terminal="error",detail=type(exc).__name__))
                except OSError:
                    pass
            json.dump({"status":"error","error":type(exc).__name__,"requests":planner.requests},stream)
            raise
        finally:
            if world is not None:
                world.close()


if __name__ == "__main__":
    main()
