"""Interruptible strategies selected by the backbone at each decision boundary."""
import re
from time import monotonic

from .action_protocol import REPAIR_FIELDS, checked_actions
from .grounding import DROPS, resource_plan, bind_strategy, spare_tools
from .repair import bind_materials, execute_repair, repair_key, valid_target

MENU = {
    "gather": "Collect visible block drops. Use any_log for wood; target is the source block.",
    "survey": "Scan for the target block, explore until detected.",
    "harvest": "Scan, approach, dig the target block and pick up drops.",
    "descent": "Excavate a dry staircase toward target ore; level is the stopping Y.",
    "branch": "Cut horizontal main tunnel and alternating side branches at current Y. Set direction, spacing, length.",
    "explore": "Walk toward open terrain, updating visible hazards; use survey to find exposed resources.",
    "cave": "Inspect visible dry shaded passages for exposed target blocks.",
    "portal": "Enter a nearby active Nether portal, or assemble and light a frame from at least 10 obsidian, scaffold blocks and flint and steel.",
    "retreat": "Backtrack toward recorded excavation entry.",
    "craft": "Craft target item from inventory; registry resolves prerequisites.",
    "smelt": "Smelt target input with fuel. Set output to expected item.",
    "place": "Place the target block in a safe nearby cell. The executor can clear terrain or reposition.",
}
IDENT = re.compile(r"[a-z0-9_]{1,64}")
DIRECTIONS = ("north","east","south","west")


def decision(raw):
    if not isinstance(raw, dict) or raw.get("strategy") not in MENU:
        raise ValueError("choose a strategy from menu")
    d = dict(raw)
    d.pop("excavate_visible", None)
    d.pop("batch", None)
    for name, default in (("target","stone"),("fuel","coal"),("output","iron_ingot")):
        d.setdefault(name, default)
        if not isinstance(d[name], str) or not IDENT.fullmatch(d[name]):
            raise ValueError("invalid " + name)
    for key, lo, hi, default in (("budget",1,80,8),("seconds",1,240,60),("level",5,250,11),
                                ("spacing",2,8,3),("length",1,12,4),("reserve_hp",1,32,6),("count",1,64,1)):
        d.setdefault(key, default)
        if type(d[key]) is not int or not lo <= d[key] <= hi:
            raise ValueError("invalid " + key)
    d.setdefault("direction","north")
    if d["direction"] not in DIRECTIONS:
        raise ValueError("invalid direction")
    if not isinstance(d.get("reflection"),str) or not d["reflection"].strip():
        raise ValueError("summarize observations motivating the decision")
    return d


def branch_heading(d, i):
    cycle = d["spacing"] + 2*d["length"]
    leg = i % cycle
    side = 1 if i // cycle % 2 == 0 else -1
    offset = 0 if leg < d["spacing"] else side if leg < d["spacing"]+d["length"] else -side
    return DIRECTIONS[(DIRECTIONS.index(d["direction"]) + offset) % 4]


def commands(d,i):
    s,t = d["strategy"],d["target"]
    if s == "harvest" and d.get("excavate_visible"):
        # Probe once before entering a short extraction loop. The game client
        # re-scans and selects a reachable, unsupported face on every iteration.
        probe = [{"op": "scan", "block": t}] if i == 0 else []
        return probe + [{"op": "excavate", "target": t, "level": d["level"]}]
    if s == "harvest":
        return [{"op":"scan","block":t},{"op":"navigate","target":"nearest"},
                {"op":"dig","target":"nearest"},{"op":"pickup"}]
    if s in ("survey","cave"):
        return [{"op":"scan","block":t},{"op":"cave" if s=="cave" else "explore"}]
    if s in ("descent","branch"):
        return [{"op":"scan","block":t},{"op":"strategy_tunnel","horizontal":s=="branch",
                 "direction":branch_heading(d,i) if s=="branch" else d["direction"]}]
    if s == "place":
        return [{"op":"place_near","item":t}]
    if s == "craft":
        return [{"op":"craft","item":t,"table":True}]
    if s == "smelt":
        return [{"op":"smelt","item":t,"fuel":d["fuel"],"count":d.get("batch", 1)}]
    if s == "gather":
        return [{"op":"gather","target":t}]
    return [{"op":s}]


def checked_milestones(raw):
    items = raw.get("milestones") if isinstance(raw, dict) else None
    if not isinstance(items, list) or len(items) > 24:
        raise ValueError("expected at most 24 milestones")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("invalid milestone")
        kind, target, count = item.get("kind"), item.get("target"), item.get("count")
        if (kind not in ("inventory","dimension","event","place") or
                not isinstance(target,str) or not IDENT.fullmatch(target) or
                type(count) is not int or not 1 <= count <= 64 or
                (kind != "inventory" and count != 1)):
            raise ValueError("invalid milestone")
    return items


def milestone_met(item, state, verified):
    target = item["target"]
    if item["kind"] == "inventory":
        counts = state["inventory"]
        amount = (sum(n for k,n in counts.items() if k.endswith(("_log","_stem")))
                  if target == "any_log" else counts.get(target,0))
        return amount >= item["count"]
    if item["kind"] == "dimension":
        return state.get("dimension") in {target, target.removeprefix("the_")}
    if item["kind"] == "place":
        return "place:" + target in verified
    return target in state.get("events",())


class GoalWatch:
    """Evidence thresholds trigger review; they never prescribe the next strategy."""
    limits = {"wood":7,"crafting_table":1,"wooden_pickaxe":1,"cobblestone":11,
              "stone_pickaxe":1,"furnace":1,"iron_ore":3,"iron_ingot":3,
              "iron_pickaxe":1,"diamond":1,"descent":64}

    def __init__(self, state):
        self.entry = state.get("position", {}).get("y", 64)
        self.best = {}
        self.reset(0)
        self.observe(state, 0)

    def reset(self, steps):
        self.time = monotonic()
        self.steps = steps

    def observe(self, state, steps):
        inv = state["inventory"]
        evidence = dict(inv)
        evidence["wood"] = sum(n for k,n in inv.items() if k.endswith(("_log","_stem")))
        evidence["descent"] = max(0,self.entry-max(11,state.get("position",{}).get("y",self.entry)))
        gains = {k:min(limit,evidence.get(k,0)) for k,limit in self.limits.items()
                 if evidence.get(k,0)>self.best.get(k,0) and self.best.get(k,0)<limit}
        if gains:
            self.best.update(gains)
            self.reset(steps)

    def overdue(self, steps):
        return steps-self.steps >= 40 or monotonic()-self.time >= 120


def repair_progress(before, after, item, actions):
    """An acquired unit or productive descent can justify another short script."""
    if not actions or not item or item["kind"] != "inventory":
        return False
    target = item["target"]
    if after["inventory"].get(target, 0) > before["inventory"].get(target, 0):
        return True
    if target not in ("cobblestone", "iron_ore", "diamond", "coal"):
        return False
    old_y = before.get("position", {}).get("y", 0)
    new_y = after.get("position", {}).get("y", old_y)
    return new_y >= 5 and new_y < old_y and any(a["op"] in ("stair", "excavate") for a in actions)


def run_strategy(world, planner, goal, step_limit, call_limit, on_update=None, read_hint=None, library=None):
    state = world.observe()
    history = []
    grounded = getattr(planner, "ground_recipes", False)
    constrained = False
    steps = calls = failures = 0
    hint = None
    verified = set()
    milestones = None if hasattr(planner,"milestones") else []
    current = 0
    watch = GoalWatch(state) if goal=="diamond" else None
    recovery = None
    retries = 0
    repeated = 0
    last_failure = None
    item_goal = re.fullmatch(r"inventory:([a-z0-9_]+):([1-9][0-9]*)", goal)

    def achieved(observation=None):
        observation = state if observation is None else observation
        inv = observation["inventory"]
        if item_goal:
            return inv.get(item_goal[1],0) >= int(item_goal[2])
        if goal.startswith("event:"):
            return goal.partition(":")[2] in observation.get("events",())
        if goal == "wood":
            return any(n.endswith(("_log","_stem")) and c for n,c in inv.items())
        if goal.startswith("dimension:"):
            return observation.get("dimension") in {goal.partition(":")[2], goal.partition(":")[2].removeprefix("the_")}
        return bool(inv.get(goal) or goal in verified or goal in observation.get("events",())
                    or (goal=="dragon" and "dragon_defeated" in observation.get("events",())))

    def emit(phase, stage, detail):
        if on_update:
            on_update(dict(phase=phase,stage=stage,detail=detail,steps=steps,
                           planner_calls=calls,inventory=state["inventory"]))

    restarts = 0
    pending = None
    repair_failures = 0
    restart_context = None
    skipped_keys = set()
    tunnel_cells = set()

    def restart(reason):
        nonlocal restarts, milestones, current, retries, pending, repair_failures
        nonlocal recovery, repeated, failures, last_failure, restart_context
        if restarts >= 2 or not hasattr(planner, "milestones"):
            return False
        restarts += 1
        restart_context = {"reason": reason, "abandoned": milestones, "recent": history[-3:]}
        history.append({"exit": "restart", "reason": reason, "steps_so_far": steps})
        milestones, current, retries, pending, repair_failures = None, 0, 0, None, 0
        recovery, repeated, failures, last_failure = None, 0, 0, None
        if watch:
            watch.reset(steps)
        emit("retrying", goal, "Restarting from observed state")
        return True

    while True:
        if achieved(): status="success"; break
        if state.get("died"): status="died"; break
        if step_limit is not None and steps >= step_limit: status="step_limit"; break
        if milestones is None and call_limit is not None and calls >= call_limit:
            status = "call_limit"
            break
        hint = (read_hint() if read_hint else None) or hint
        summary = {k:state[k] for k in ("position","inventory","dimension","health","food","oxygen",
                   "inWater","targets","tools","nearbyEntities","crosshair","below","craftable","events")
                   if k in state}
        if milestones is None:
            calls += 1
            emit("waiting_for_model",goal,"拆解总任务")
            try:
                milestones = checked_milestones(planner.milestones({"goal":goal,"state":summary,"restart":restart_context,"retry":retries}))
            except (ValueError, TypeError) as error:
                retries += 1
                emit("retrying",goal,str(error))
                if retries >= 4 and not restart("invalid_plan"): status="plan_unavailable"; break
            else:
                retries = 0
                proposal = milestones
                if grounded:
                    milestones = resource_plan(goal, state, proposal)
                    constrained = milestones is not proposal
                history.append({"milestones": milestones, "proposal": proposal})
            state = world.observe()
            continue
        while current < len(milestones) and milestone_met(milestones[current],state,verified):
            current += 1
            pending, repair_failures = None, 0
            failures = repeated = 0
            last_failure = None
        milestone = milestones[current] if current < len(milestones) else None
        if (constrained and milestones[-1]["target"] == "torch" and state["inventory"].get("coal")
                and milestone and milestone["target"] in ("furnace", "charcoal", "cobblestone")):
            milestones = milestones[:current] + [milestones[-1]]
            milestone = milestones[current]
            pending, repair_failures = None, 0
        context = {"milestone":milestone,"milestone_index":current,"goal":goal,"state":summary,"recent":history[-6:],"operator":hint,"menu":MENU}
        if constrained:
            context["remaining_route"] = milestones[current:]
        if hint and pending is not None:
            pending, repair_failures = None, 0
            continue
        if pending is not None:
            failure = pending
            key = repair_key(goal, milestone, state, failure)
            actions = library.find(key) if library and key not in skipped_keys else None
            actions = bind_materials(actions, state, milestone)
            before_repair = state
            source = "library" if actions else "model"
            receipts = []
            used = 0
            if source == "model" and call_limit is not None and calls >= call_limit:
                status = "call_limit"
                break
            if source == "model":
                calls += 1
                try:
                    raw = planner.repair(dict(context, failure=failure))
                    actions = checked_actions(raw.get("actions") if isinstance(raw, dict) else None, REPAIR_FIELDS)
                except (ValueError, TypeError) as error:
                    detail = str(error)
            def complete(observation):
                return achieved(observation) or bool(milestone and milestone_met(milestone, observation, verified))
            if actions:
                state, used, receipts, hint = execute_repair(
                    world, state, actions, None if step_limit is None else step_limit - steps,
                    complete, read_hint, verified)
                steps += used
                if watch:
                    watch.observe(state, steps)
                detail = receipts[-1]["detail"] if receipts else "interrupted"
                if len(receipts) < len(actions) and not valid_target(actions[len(receipts)], state):
                    detail = "Target absent or supporting player. Choose a new face or use a safe stair."
            verified_repair = bool(receipts and receipts[-1]["status"] == "success"
                                   and not state.get("died") and complete(state))
            advanced = repair_progress(before_repair, state, milestone, actions[:len(receipts)] if actions else [])
            if (milestone and milestone["target"] in ("iron_ore", "diamond", "coal")
                    and any(r["detail"] == "Extended horizontal tunnel one block" for r in receipts)):
                position = state.get("position", {})
                cell = (state.get("dimension"), *(position.get(axis) for axis in "xyz"))
                if cell not in tunnel_cells and position != before_repair.get("position"):
                    tunnel_cells.add(cell)
                    advanced = True
            history.append({"exit": "repair_verified" if verified_repair else "repair_failed",
                            "source": source, "progress": advanced, "failure": failure.copy(), "actions": actions,
                            "receipts": receipts, "steps": used, "detail": detail})
            if verified_repair:
                if library and source == "model" and (not milestone or milestone_met(milestone, state, verified)):
                    library.remember(key, actions[:len(receipts)])
                    skipped_keys.discard(key)
                pending, repair_failures = None, 0
            elif hint or state.get("died") or (step_limit is not None and steps >= step_limit):
                pending = None
            else:
                # A prefix can produce only part of a requested stack. Permit a
                # single continuation if it added material without a failed action.
                gained = (milestone and milestone["kind"] == "inventory" and
                          state["inventory"].get(milestone["target"], 0) >
                          before_repair["inventory"].get(milestone["target"], 0))
                repeat = (source == "library" and gained and len(receipts) == len(actions)
                          and receipts[-1]["status"] == "success" and not failure.get("continued"))
                if not repeat:
                    skipped_keys.add(key)
                repair_failures = 0 if advanced else repair_failures + 1
                pending = dict(failure, last_repair=detail, progress=advanced)
                if repeat:
                    pending["continued"] = True
                if repair_failures >= 2:
                    if not restart("two_failed_repairs"):
                        status = "no_progress_stall"
                        break
                    state = world.observe()
            continue
        if recovery:
            context["recovery"] = recovery
        if retries:
            context["retry"] = retries
        # A grounded inventory conversion needs no second model decision.
        # Mining and unfamiliar goals still need an observed-state proposal.
        local = constrained and milestone and milestone["target"] not in DROPS and not hint
        if not local and call_limit is not None and calls >= call_limit:
            status = "call_limit"
            break
        try:
            if local:
                response = bind_strategy({"milestone_index": current, "strategy": "gather",
                                          "target": "any_log", "reflection": "Resolve resource deficit",
                                          "source": "resource_plan"}, milestone, state)
            else:
                calls += 1
                emit("waiting_for_model", goal, "选择策略")
                response = planner.strategy(context)
            d = decision(response)
            if local and d["strategy"] == "smelt":
                d["batch"] = min(2, d["count"])
            if hasattr(planner,"milestones") and (
                type(d.get("milestone_index")) is not int or d["milestone_index"] != current
            ):
                raise ValueError("echo the active milestone_index; later milestones are locked")
        except (ValueError,TypeError) as error:
            history.append({"exit":"invalid_decision","detail":str(error)})
            retries += 1
            emit("retrying",goal,"规划请求重试 " + str(retries) + " · " + str(error))
            state = world.observe()
            if retries >= 4 and not restart("invalid_plan"): status="plan_unavailable"; break
            continue
        if constrained and not hint and milestone and not local:
            bound = bind_strategy(d, milestone, state)
            if (d["strategy"], d["target"]) != (bound["strategy"], bound["target"]):
                bound["proposal"] = {"strategy": d["strategy"], "target": d["target"]}
            d = bound
        retries = 0
        recovery = None
        hint = None
        state = world.observe()
        initial = dict(state["inventory"])
        start = monotonic()
        first = steps
        start_pos = state.get("position")
        reason = "strategy_budget"
        source = d["target"]
        def source_count(inv):
            return sum(n for k,n in inv.items() if k.endswith(("_log","_stem"))) if source=="any_log" else inv.get(source,0)
        detail = ""
        idle = 0
        for i in range(min(d["budget"], 12) if milestone else d["budget"]):
            prior_inventory = state["inventory"].copy()
            prior_position = state.get("position")
            for cmd in commands(d,i):
                hint = read_hint() if read_hint else None
                if hint: reason="operator"; break
                if milestone and milestone_met(milestone,state,verified):
                    reason="milestone_complete"; break
                if state.get("died") or achieved(): reason="terminal"; break
                if step_limit is not None and steps >= step_limit: reason="step_limit"; break
                if watch and watch.overdue(steps):
                    reason="goal_progress_review"; break
                if monotonic()-start >= d["seconds"]: reason="time_budget"; break
                if d["strategy"] in ("descent","branch","harvest"):
                    if (state.get("inWater") or state.get("health",20)<8 or
                        any(e.get("kind") in ("creeper","zombie","skeleton","spider") and
                            e.get("distance",100)<4 for e in state.get("nearbyEntities",[]))):
                        reason="risk"; break
                    tools = state.get("tools", [])
                    required = {"diamond_ore": ("iron_pickaxe","diamond_pickaxe","netherite_pickaxe"),
                                "iron_ore": ("stone_pickaxe","iron_pickaxe","diamond_pickaxe","netherite_pickaxe")}
                    hp = max((t["remaining"] for t in tools if t["name"] in required[d["target"]]), default=0) if d["target"] in required and d["strategy"]=="harvest" else state.get("pickaxeHP",0)
                    if d["strategy"]=="branch" and d["target"]=="diamond_ore":
                        hp = max((t["remaining"] for t in tools if t["name"] in required["diamond_ore"]), default=0)
                    if (d["strategy"] in ("descent","branch") or d["target"] in required) and hp<=d["reserve_hp"]:
                        reason="tool_reserve"; break
                    if d["strategy"]=="descent" and state["position"]["y"]<=d["level"]:
                        reason="depth_reached"; break
                result = world.atomic(cmd)
                steps += result["steps"]
                state = result if "inventory" in result else world.observe()
                if watch: watch.observe(state,steps)
                detail = result.get("detail","")
                emit("executing",d["strategy"],detail)
                if result["status"]!="success":
                    if cmd["op"]=="pickup" and d["strategy"]=="harvest":
                        continue
                    reason="blocked"; break
                if d["strategy"]=="gather" and source_count(state["inventory"])-source_count(initial)>=d["count"]:
                    reason="quantity_reached"; break
                if cmd["op"]=="place_near" and detail.startswith("Placed "):
                    verified.add("place:"+detail[7:])
                if cmd["op"]=="scan":
                    if result.get("matches",0) and d["strategy"]!="harvest": reason="target_visible"; break
                    if not result.get("matches") and d["strategy"]=="harvest": reason="target_absent"; break
                if d["strategy"] in ("craft","place","smelt") and cmd["op"] in ("craft","place_near","smelt"):
                    reason="operation_complete"; break
            if reason!="strategy_budget" or achieved(): break
            if state.get("position")==prior_position and state["inventory"]==prior_inventory:
                idle += 1
                if idle >= 3:
                    reason="no_local_progress"; break
            else:
                idle = 0
        delta = {k:state["inventory"].get(k,0)-initial.get(k,0)
                 for k in set(initial)|set(state["inventory"]) if initial.get(k,0)!=state["inventory"].get(k,0)}
        if (local or (constrained and d["strategy"] == "cave")) and reason == "strategy_budget" and not delta:
            reason = "no_local_progress"
        history.append(dict(strategy=d,milestone=milestone,exit=reason,detail=detail,steps=steps-first,
                            seconds=round(monotonic()-start,1),origin=start_pos,
                            destination=state.get("position"),inventory_delta=delta))
        # Carry spare low-tier picks before leaving the workbench. Every craft
        # consumes one command. A failed optional craft never blocks the route.
        if (constrained and d["strategy"] == "craft" and delta.get("iron_pickaxe", 0) > 0
                and milestones[-1]["target"] == "diamond" and not achieved()):
            for _ in range(spare_tools(state)):
                if state.get("died") or (step_limit is not None and steps >= step_limit):
                    break
                if read_hint:
                    hint = read_hint()
                    if hint:
                        break
                tool = {"op": "craft", "item": "stone_pickaxe", "table": True}
                receipt = world.atomic(tool)
                steps += receipt["steps"]
                state = receipt if "inventory" in receipt else world.observe()
                history.append({"exit": "tool_reserve_craft", "steps": receipt["steps"],
                                "status": receipt["status"], "detail": receipt.get("detail", "")})
                if receipt["status"] != "success" or not receipt["steps"]:
                    break
        if hasattr(planner, "repair") and (reason in {
            "blocked", "tool_reserve", "target_absent", "no_local_progress", "risk",
            "goal_progress_review", "time_budget"
        } or (reason in {"strategy_budget", "operation_complete", "depth_reached"} and
              not delta and start_pos == state.get("position") and not achieved() and
              not (milestone and milestone_met(milestone, state, verified)))):
            pending = {"strategy": d["strategy"], "target": d["target"], "reason": reason, "detail": detail}
            continue
        signature = (d["strategy"], d["target"], reason, detail)
        repeated = repeated + 1 if not delta and signature == last_failure and reason in (
            "blocked","tool_reserve","target_absent","no_local_progress") else 0
        last_failure = signature
        if reason=="goal_progress_review" or repeated==2 or failures==3:
            recovery = {"reason":reason,"previous_strategy":d["strategy"],"target":d["target"],
                        "detail":detail,"goal":goal,"best_evidence":watch.best.copy() if watch else {}}
            if watch: watch.reset(steps)
            emit("retrying",goal,"重新评估总目标与当前策略")
        if repeated >= 4:
            status="no_progress_stall"; break
        failures = failures+1 if steps==first and not hint else 0
        if failures>=6 and not restart("stalled_decisions"): status="no_progress_stall"; break
    return dict(status=status,inventory=state["inventory"],steps=steps,planner_calls=calls,restarts=restarts,trace=history)
