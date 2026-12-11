"""Run model-authored local programs until observed completion or recovery."""
import json
from time import monotonic

from .action_protocol import checked_actions
from .objectives import Goal


def run_actions(world, planner, goal, step_limit, call_limit, seconds=None, on_update=None, read_hint=None):
    if not goal or any(value is not None and value < 0
                       for value in (step_limit, call_limit, seconds)):
        raise ValueError("invalid goal or budget")
    started = monotonic()
    state = world.observe()
    steps = calls = invalid = stalled = 0
    events = _state_events(state)
    trace = []
    active = None
    route = ([{"kind":"inventory","target":item,"count":count} for item,count in (
        ("any_log",7),("crafting_table",1),("wooden_pickaxe",1),
        ("cobblestone",3),("stone_pickaxe",1),("stick",2),("iron_ore",3),("cobblestone",8),("furnace",1),
        ("iron_ingot",3),("iron_pickaxe",1),("diamond",1),
    )] if goal == "diamond" else [])
    stage = 0
    need_search = False
    previous_result = None
    protocol_error = None
    search_positions = []
    empty_scans = set()
    hint = None
    craft_attempts = set()
    recipes = {}
    blocked_work = set()
    gather_steps = 0
    restock = None

    def cutoff():
        if state.get("died"):
            return "died"
        if _achieved(goal, state["inventory"], events):
            return "success"
        if seconds is not None and monotonic() - started >= seconds:
            return "time_limit"
        if step_limit is not None and steps >= step_limit:
            return "step_limit"
        return None

    def update(phase, terminal=None):
        if on_update:
            on_update(dict(phase=phase, steps=steps, planner_calls=calls,
                           inventory=state["inventory"], last_round=trace[-1] if trace else None,
                           stage=route[stage]["target"] if stage < len(route) else None,
                           detail=latest_detail,
                           local_goal=active.label if active else None, terminal=terminal))

    def execute(action, receipts):
        nonlocal steps, state, latest_detail
        if action["op"] == "smelt" and stage < len(route):
            current = route[stage]
            later = next((checkpoint for checkpoint in route[stage + 1:]
                          if checkpoint["kind"] == "inventory"), None)
            if current["kind"] == "inventory" and later:
                action = {**action, "reserve": {"item":later["target"],"count":later["count"]},
                          "credit": {"item":current["target"],"count":current["count"]}}
        outcome = world.atomic(action)
        steps += outcome["steps"]
        state = outcome if "inventory" in outcome else world.observe()
        events.update(_state_events(state))
        receipts.append({key:outcome.get(key) for key in ("status","detail","crosshair","matches")})
        latest_detail = outcome.get("detail")
        update("executing")
        return outcome

    def check_hint():
        nonlocal hint
        if read_hint:
            current = read_hint()
            if current:
                hint = current
        return hint is not None

    latest_detail = None
    while not (status := cutoff()):
        check_hint()
        while stage < len(route) and _checkpoint_met(route[stage],state,events):
            stage += 1
        if stage < len(route) and route[stage]["kind"] == "inventory" and not hint:
            checkpoint = route[stage]
            item = checkpoint["target"]
            position = state.get("position") or {}
            cell = tuple(int(position.get(axis, 0) // 1) for axis in ("x", "y", "z"))
            key = (stage, cell, tuple(sorted(state["inventory"].items())))
            if key not in craft_attempts and item not in ("any_log", "any_planks"):
                craft_attempts.add(key)
                receipts = []
                if item not in recipes:
                    recipe = execute({"op":"recipes","item":item},receipts)
                    if recipe.get("recipeUnavailable"):
                        recipes[item] = None
                    elif recipe["status"] == "success" and recipe.get("result") == item:
                        recipes[item] = recipe
                recipe = recipes.get(item)
                if recipe and not cutoff() and not check_hint():
                    missing = checkpoint["count"] - state["inventory"].get(item, 0)
                    craft = execute({"op":"craft","item":item,"table":bool(recipe.get("requiresTable")),
                                     "count":min(64, missing),"outputUnits":True},receipts)
                    if _missing_wood(craft.get("detail")):
                        restock = (stage, _log_count(state["inventory"]))
                    completed = _checkpoint_met(checkpoint,state,events)
                    previous_result = {"status":"achieved" if completed else "replan",
                                       "objective":item,"last_actions":receipts}
                    trace.append({"objective":item,"source":"recipe_checkpoint",
                                  "passes":[receipts],"result":previous_result})
                    if completed or cutoff():
                        need_search = False
                        continue
                elif receipts:
                    trace.append({"objective":item,"source":"recipe_probe","passes":[receipts]})
                if cutoff():
                    continue
        if restock and (restock[0] != stage or _log_count(state["inventory"]) > restock[1]):
            restock = None
        if stage < len(route) and not hint and (goal == "diamond" or restock):
            item = route[stage]["target"]
            task = ({"op":"gather","target":"any_log"} if restock else
                    _mining_action(item, route[stage]["count"], state))
            pos = state.get("position") or {}
            location = tuple(round(pos.get(axis, 0)) for axis in ("x", "y", "z"))
            key = (stage, state.get("dimension"), location, tuple(sorted(state["inventory"].items())))
            gathering = task and task["op"] == "gather"
            if gathering and gather_steps >= 12:
                task = None
                gather_steps = 0
            if task and key not in blocked_work:
                if gathering:
                    gather_steps += 1
                receipts = []
                outcome = execute(task, receipts)
                trace.append({"objective": item, "source": "mining_checkpoint",
                              "actions": [task], "passes": [receipts]})
                if outcome["status"] == "success":
                    stalled = 0
                    continue
                if task["op"] == "smelt" and "Fuel is reserved" in (outcome.get("detail") or ""):
                    alternate = {"op":"excavate","target":"coal_ore","level":11}
                    result = execute(alternate, receipts)
                    trace[-1]["actions"].append(alternate)
                    if result["status"] == "success":
                        continue
                blocked_work.add(key)
                previous_result = {"status":"replan", "objective":item,
                                   "last_actions":receipts, "recent_failures":[outcome.get("detail")]}
                need_search = True
                if cutoff():
                    continue
        if call_limit is not None and calls >= call_limit:
            status = "call_limit"
            break
        calls += 1
        update("waiting_for_model")
        context = dict(goal=goal, inventory=state["inventory"], events=sorted(events),
                       observation={key:state.get(key) for key in (
                           "position", "dimension", "facing", "health", "food", "oxygen",
                           "inWater", "feetBlock", "below",
                           "crosshair", "nearbyEntities", "targets", "craftable")},
                       previous_result=previous_result, protocol_error=protocol_error,
                       operator_instruction=hint,
                       recent_search_positions=search_positions[-6:],
                       need_route=(goal in ("dragon","diamond") and not route), need_search=need_search,
                       stage=route[stage] if stage < len(route) else None,
                       stages_completed=stage)
        try:
            program = planner.program(context)
            if context["need_route"]:
                route = _route(program["route"], goal)
            search = _search_choice(program["search"]) if need_search else None
            active = Goal.from_program(program, state)
            actions = checked_actions(program["actions"])
        except (KeyError, TypeError, ValueError) as error:
            active = None
            protocol_error = str(error)[:180]
            trace.append({"result":{"status":"invalid_program","detail":protocol_error}})
            update("observed")
            invalid += 1
            if invalid >= 3:
                status = "invalid_program_stall"
                break
            continue
        invalid = 0
        protocol_error = None
        log = {"objective":active.label,"actions":actions,"passes":[]}
        if hint:
            log["operator_instruction"] = hint
            hint = None
        if search is not None:
            log["search"] = search
        trace.append(log)
        prior = active.progress(state)
        failed = set()
        for _ in range(12):
            start_pos = state.get("position")
            receipts = []
            log["passes"].append(receipts)
            for action in actions:
                if cutoff() or check_hint() or active.complete(state):
                    break
                signature = json.dumps([action, state.get("position"), state.get("facing"),
                                        state.get("crosshair"), state["inventory"],
                                        [(target.get("kind"), target.get("distance"))
                                         for target in state.get("targets") or []]], sort_keys=True)
                if signature in failed:
                    receipts.append({"status":"failed","detail":"Action already failed in this state"})
                    break
                if action["op"] == "scan":
                    for leg in range(5):
                        if cutoff() or check_hint():
                            break
                        scan_key = (state.get("dimension"), _area(state.get("position")), action["block"])
                        if leg == 0 or scan_key[1] is None or scan_key not in empty_scans:
                            outcome = execute(action, receipts)
                            if outcome["status"] != "success" or not _empty_scan(outcome):
                                break
                            if scan_key[1] is not None:
                                empty_scans.add(scan_key)
                        if cutoff() or leg == 4:
                            break
                        outcome = execute({"op":"explore"}, receipts)
                        if outcome["status"] != "success":
                            break
                    if cutoff() or hint:
                        break
                    if outcome["status"] == "success" and (not state.get("targets")):
                        receipts.append({"status":"failed","detail":"No target after local exploration"})
                        break
                else:
                    outcome = execute(action, receipts)
                if outcome["status"] == "success" and action["op"] in ("mine","dig","place","clear"):
                    empty_scans.clear()
                if outcome["status"] != "success":
                    failed.add(signature)
                    break
            if cutoff() or hint or active.complete(state):
                break
            progress = active.progress(state)
            if progress == prior and start_pos == state.get("position"):
                if 'unchanged' in log and log["unchanged"]:
                    break
                log["unchanged"] = True
            else:
                log["unchanged"] = False
                prior = progress
        complete = active.complete(state)
        log["result"] = {"status":"achieved" if complete else "replan",
                         "objective":active.label, "observed":active.progress(state),
                         "last_actions":log["passes"][-1]}
        scan_empty = any(_empty_scan(receipt)
                         for receipt in (item for batch in log["passes"] for item in batch))
        if hint:
            log["result"]["status"] = "operator_replan"
        need_search = not complete and not hint
        if need_search and state.get("position") is not None:
            search_positions.append(state["position"])
            del search_positions[:-6]
        elif complete:
            search_positions.clear()
            empty_scans.clear()
        log["result"]["target_not_found"] = scan_empty
        if not complete:
            log["result"]["recent_failures"] = [
                receipt["detail"] for batch in log["passes"] for receipt in batch
                if receipt.get("status") == "failed" and isinstance(receipt.get("detail"), str)
            ][-3:]
        previous_result = log["result"]
        update("observed")
        active = None
        if not cutoff():
            stalled = 0 if complete or hint else stalled + 1
            if stalled >= 8:
                status = "no_progress_stall"
                break
    while stage < len(route) and _checkpoint_met(route[stage],state,events):
        stage += 1
    update("finished", status)
    return dict(status=status, goal=goal, inventory=state["inventory"], events=sorted(events),
                steps=steps, planner_calls=calls, trace=trace, route=route, stages_completed=stage)


def _log_count(inventory):
    return sum(count for name, count in inventory.items() if name.endswith(("_log", "_stem")))


def _missing_wood(detail):
    if not detail or not detail.startswith("Missing ingredients"):
        return False
    return any(part.strip().split(" ")[0].endswith(("_log", "_stem", "_planks"))
               or part.strip().startswith("stick ")
               for part in detail.partition(":")[2].split(","))


def _mining_action(item, count, state):
    inventory = state["inventory"]
    if state.get("inWater") or state.get("dimension") != "overworld":
        return None
    if item == "any_log":
        return {"op":"gather", "target":"any_log"}
    if item == "cobblestone" and any(key.endswith("_pickaxe") for key in inventory):
        return {"op":"excavate", "target":"stone", "level":11}
    if item == "iron_ore" and inventory.get("stone_pickaxe"):
        return {"op":"excavate", "target":"iron_ore", "level":11}
    if item == "diamond" and inventory.get("iron_pickaxe"):
        return {"op":"excavate", "target":"diamond_ore", "level":11}
    if item == "iron_ingot" and (inventory.get("iron_ore") or inventory.get("iron_ingot") or
                                  state.get("furnaceWorking")):
        planks = [key for key in inventory if key.endswith("_planks") and inventory[key] > 0]
        fuels = ("coal", "charcoal", *planks, "stick")
        remaining = count - inventory.get(item, 0)
        if not (inventory.get("coal") or inventory.get("charcoal")):
            # A plank burns for 1.5 furnace operations in Java 1.16.5.
            suggested = (remaining * 2 + 2) // 3 + 1
            if sum(inventory[key] for key in planks) < suggested:
                log = next((name for name in inventory if name.endswith(("_log", "_stem"))
                            and inventory[name] > 0), None)
                if log:
                    return {"op":"craft", "item":log.rsplit("_", 1)[0] + "_planks", "table":False}
        fuel = next((kind for kind in fuels if inventory.get(kind)), None)
        if fuel:
            return {"op":"smelt", "item":"iron_ore", "fuel":fuel,
                    "count":count - inventory.get(item, 0)}
        return {"op":"excavate", "target":"coal_ore", "level":11}
    return None


def _achieved(goal, inventory, events):
    if goal == "dragon":
        return "dragon_defeated" in events
    if goal == "wood":
        return any(count > 0 and item.endswith(("_log","_stem")) for item,count in inventory.items())
    return inventory.get(goal, 0) > 0


def _route(value, goal="dragon"):
    if not isinstance(value, list) or not 4 <= len(value) <= 18:
        raise ValueError("route requires 4 to 18 checkpoints")
    for checkpoint in value:
        if (not isinstance(checkpoint, dict) or checkpoint.get("kind") not in ("inventory", "event")
                or not isinstance(checkpoint.get("target"), str) or not 1 <= len(checkpoint["target"]) <= 60
                or type(checkpoint.get("count")) is not int or not 1 <= checkpoint["count"] <= 64):
            raise ValueError("invalid route checkpoint")
    terminal = ({"kind":"inventory","target":"diamond","count":1} if goal == "diamond"
                else {"kind":"event","target":"dragon_defeated","count":1})
    # The task is fixed externally; model output only supplies intermediate milestones.
    prefix = [checkpoint for checkpoint in value
              if checkpoint["target"] not in ("dragon","ender_dragon","dragon_defeated",terminal["target"])]
    return prefix[:17] + [terminal]


def _checkpoint_met(checkpoint,state,events):
    if checkpoint["kind"] == "event":
        return checkpoint["target"] in events
    return Goal("gain",checkpoint["target"],checkpoint["count"]).complete(state)


def _search_choice(value):
    options, choice = value["options"], value["choice"]
    if (not isinstance(options,list) or not 1 <= len(options) <= 3 or type(choice) is not int or not 0 <= choice < len(options)
            or any(not isinstance(option,dict) or any(
                not isinstance(option.get(key),str) or not 1 <= len(option[key]) <= 200
                for key in ("place","method","tradeoff")) for option in options)
            or len({option["method"] for option in options}) != len(options)):
        raise ValueError("recovery requires one to three distinct approaches and a valid choice")
    return {"options":options,"choice":choice}


def _state_events(state):
    events = set(state.get("events", []))
    dimension = state.get("dimension")
    if dimension in ("nether", "the_nether"):
        events.add("nether_entered")
    if dimension in ("end", "the_end"):
        events.add("end_entered")
    return events


def _area(position):
    if not isinstance(position,dict) or not all(type(position.get(axis)) in (int,float) for axis in "xyz"):
        return None
    return tuple(round(position[axis]*2) for axis in "xyz")


def _empty_scan(receipt):
    return receipt.get("matches") == 0 or receipt.get("detail") == "Observed 0 matching targets"
