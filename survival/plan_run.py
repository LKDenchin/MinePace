"""Plan-first, act-second executor with model-owned routing.

The model writes the entire plan in one call: stages, checkpoints, counts,
the capability and its parameters for each stage, and the alternatives it
accepts. The executor then plays that plan through the parameterized
capability layer without asking the model anything. Model calls happen at
exactly three points:

1. the initial plan (one repair attempt at most),
2. a capability switch when a stage exhausts its local attempts,
3. a re-plan of the remaining suffix when two switches did not unblock it.

There is deliberately no built-in route: if planning fails, the episode ends
with ``plan_unavailable`` instead of silently running a hardcoded script.
"""
from __future__ import annotations

from time import monotonic

from .route import checkpoint_met, parse_route, renumber
from .skills import (CAPABILITY_SIGNATURES, SkillRunner, Outcome, run_skill,
                     validate_args)

RECOVERIES_PER_STAGE = 2
MAX_REPLANS = 2


def run_plan(world, planner, goal="dragon", call_limit=20, seconds=None,
             on_update=None, read_hint=None, stage_limit=None):
    """Plan, execute and recover autonomously; ``call_limit`` bounds model calls only."""
    if call_limit is not None and call_limit < 0:
        raise ValueError("call_limit must be non-negative or None")
    started = monotonic()
    state = world.observe()
    calls = steps = 0
    trace = []
    replans = 0
    hint = None

    def affordable():
        return call_limit is None or calls < call_limit

    def context(extra=None):
        data = dict(goal="defeat the Ender Dragon in Minecraft 1.16.5 survival, no cheats",
                    dimension=state.get("dimension"), inventory=state.get("inventory") or {},
                    health=state.get("health"), food=state.get("food"),
                    position=state.get("position"), capabilities=CAPABILITY_SIGNATURES)
        data.update(extra or {})
        return data

    def plan_now(extra=None):
        nonlocal calls
        calls += 1
        return parse_route(planner.plan(context(extra)))

    if not affordable():
        return _report("call_limit", "plan", None, [], 0, 0, 0, state, 0, "no call budget for planning")
    try:
        stages, plan_error = plan_now(), None
    except Exception as first:
        plan_error = f"{type(first).__name__}: {first}"[:240]
        stages = ()
        if affordable():
            try:
                stages, plan_error = plan_now({"repair": plan_error}), None
            except Exception as second:
                plan_error = f"{type(second).__name__}: {second}"[:240]
    if not stages:
        return _report("plan_unavailable", "none", plan_error, [], 0, 0, calls, state,
                       round(monotonic() - started, 1), plan_error)
    stage_index = 0

    def update(phase, terminal=None, detail=None):
        if on_update:
            stage = stages[min(stage_index, len(stages) - 1)]
            on_update(dict(phase=phase, stage=f"{stage.number}/{len(stages)} {stage.title}",
                           stage_key=stage.key, steps=steps, planner_calls=calls,
                           inventory=state.get("inventory") or {},
                           detail=detail, terminal=terminal))

    def live_receipt(used, receipt):
        if on_update:
            stage = stages[min(stage_index, len(stages)-1)]
            on_update(dict(phase="executing", stage=f"{stage.number}/{len(stages)} {stage.title}",
                           stage_key=stage.key, steps=steps+used, planner_calls=calls,
                           inventory=receipt.get("inventory",state.get("inventory",{})),
                           detail=receipt.get("detail"), terminal=None))

    update("started")
    status = "success"
    while True:
        if state.get("died"):
            status = "died"
            break
        if goal == "dragon" and "dragon_defeated" in (state.get("events") or []):
            status = "goal_reached"
            break
        if seconds is not None and monotonic() - started >= seconds:
            status = "time_limit"
            break
        if stage_limit is not None and stage_index >= stage_limit:
            status = "stage_limit"
            break
        if stage_index >= len(stages):
            status = "plan_complete"
            break
        stage = stages[stage_index]
        if checkpoint_met(stage, state):
            stage_index += 1
            continue
        if read_hint:
            hint = read_hint() or hint

        attempts = []
        for attempt in range(1, stage.budget + 1):
            before = state
            outcome, used, state = _attempt(world, stage, state, live_receipt)
            steps += used
            attempts.append({"attempt": attempt, "status": outcome.status,
                             "detail": outcome.detail[:180], "steps": used})
            update("executing" if attempt == 1 else "retrying", detail=outcome.detail[:120])
            if state.get("died") or checkpoint_met(stage, state) or not _changed(before, state):
                break

        if state.get("died"):
            status = "died"
            trace.append(_entry(stage, status, attempts))
            break
        if checkpoint_met(stage, state):
            trace.append(_entry(stage, "achieved", attempts))
            stage_index += 1
            continue

        recovered = False
        for _ in range(RECOVERIES_PER_STAGE):
            if not affordable():
                status = "call_limit"
                break
            calls += 1
            update("waiting_for_model")
            decision = _recover(planner, stage, state, attempts, hint)
            hint = None
            before = state
            outcome, used, state = _run_decision(world, state, decision, live_receipt)
            steps += used
            attempts.append({"attempt": "model", "skill": decision.get("skill"),
                             "args": decision.get("args"), "status": outcome.status,
                             "detail": outcome.detail[:180], "steps": used})
            update("executing", detail=outcome.detail[:120])
            if state.get("died"):
                status = "died"
                break
            if checkpoint_met(stage, state):
                recovered = True
                break
            if not _changed(before, state):
                break
        if status in ("call_limit","died"):
            break
        if recovered:
            trace.append(_entry(stage, "recovered", attempts))
            stage_index += 1
            continue

        if replans < MAX_REPLANS and affordable():
            calls += 1
            replans += 1
            update("waiting_for_model")
            try:
                remaining = parse_route(planner.plan(context({
                    "previous_plan": [_brief(s) for s in stages[stage_index:]],
                    "blocked_at": stage.title,
                    "failure": attempts[-1]["detail"] if attempts else "",
                    "instruction": "re-plan only the remaining run from the current inventory; "
                                   "change the method, the order or the count that just failed",
                })))
                stages = renumber(tuple(stages[:stage_index]) + remaining)
                trace.append(_entry(stage, "replanned", attempts))
                continue
            except Exception as error:
                attempts.append({"attempt": "replan", "status": "invalid",
                                 "detail": f"{type(error).__name__}: {error}"[:180], "steps": 0})
        trace.append(_entry(stage, "blocked", attempts))
        status = "stage_blocked"
        break

    update("finished", status)
    completed = sum(1 for item in trace if item["status"] in ("achieved", "recovered"))
    return _report(status, stages[min(stage_index, len(stages) - 1)].key, plan_error,
                   trace, steps, completed, calls, state, round(monotonic() - started, 1),
                   None, stages=stages, replans=replans, goal=goal)


def _report(status, stage, plan_error, trace, steps, completed, calls, state, seconds,
            detail=None, stages=(), replans=0, goal="dragon"):
    return dict(status=status, goal=goal, stage=stage, plan_error=plan_error,
                plan_source="model" if stages else "none",
                stages_total=len(stages), stages_completed=completed,
                steps=steps, planner_calls=calls, replans=replans,
                inventory=state.get("inventory") or {},
                events=sorted(state.get("events") or ()), trace=trace,
                route=[_brief(s) for s in stages], seconds=seconds, detail=detail)


def _brief(stage):
    return {"number": stage.number, "title": stage.title,
            "target": stage.checkpoint.items or stage.checkpoint.events,
            "count": stage.checkpoint.count,
            "attempts": [{"skill": a["skill"], "args": a["args"]} for a in stage.attempts],
            "optional": stage.optional, "note": stage.note}


def _entry(stage, status, attempts):
    return {"stage": stage.key, "number": stage.number, "title": stage.title,
            "status": status, "attempts": attempts,
            "planner_calls": sum(1 for attempt in attempts if attempt.get("attempt") in ("model", "replan"))}


def _attempt(world, stage, state, on_receipt=None):
    """Try the stage's planned calls in order and stop at the first usable outcome."""
    total = 0
    runner = SkillRunner(world, on_receipt=on_receipt)
    outcome = Outcome("failed", "no capability attempted", state)
    for call in stage.attempts:
        outcome = run_skill(runner, call["skill"], state, call["args"])
        total += runner.steps
        runner.steps = 0
        state = outcome.state or state
        if state.get("died") or checkpoint_met(stage, state) or outcome.status in ("success", "progress"):
            break
    return outcome, total, state


def _recover(planner, stage, state, attempts, hint):
    context = dict(
        stage=f"{stage.number} {stage.title}", checkpoint=stage.note or stage.title,
        inventory=state.get("inventory") or {}, position=state.get("position"),
        dimension=state.get("dimension"), health=state.get("health"),
        last_attempts=attempts[-4:], operator_instruction=hint,
        capabilities=CAPABILITY_SIGNATURES,
    )
    try:
        decision = planner.recover(context)
    except Exception as error:
        return {"skill": None, "error": f"{type(error).__name__}: {error}"}
    return decision if isinstance(decision, dict) else {"skill": None}


def _run_decision(world, state, decision, on_receipt=None):
    runner = SkillRunner(world, on_receipt=on_receipt)
    name = decision.get("skill")
    if isinstance(name, str) and name in CAPABILITY_SIGNATURES:
        try:
            args = validate_args(name, decision.get("args"))
        except ValueError as error:
            return Outcome("failed", str(error), state), 0, state
        outcome = run_skill(runner, name, state, args)
        return outcome, runner.steps, outcome.state or state
    return Outcome("failed", decision.get("error") or "model returned no usable capability",
                   state), 0, state


def _changed(before, after):
    return ((before.get("inventory") or {}) != (after.get("inventory") or {})
            or (before.get("position") or {}) != (after.get("position") or {}))
