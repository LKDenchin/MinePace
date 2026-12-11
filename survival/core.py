"""Bounded milestone selection and local execution for a survival episode."""

from fnmatch import fnmatchcase

from .graph import CONDITIONS, MILESTONES


def _short_name(name):
    return name.removeprefix("minecraft:")


def _read(world, durable_events):
    observation = world.observe()
    transient_names = {"crafting_table_available", "currently_overworld"}
    for names in CONDITIONS.values():
        transient_names.update(names)
    transient_events = set()
    for event in observation.get("events", ()):
        name = event.get("type") if isinstance(event, dict) else event
        if isinstance(name, str):
            target = transient_events if name in transient_names else durable_events
            target.add(name)
    dimension = _short_name(observation.get("dimension") or "")
    if dimension == "overworld":
        transient_events.add("currently_overworld")
    if dimension in ("nether", "the_nether"):
        durable_events.add("nether_entered")
    elif dimension in ("end", "the_end"):
        durable_events.add("end_entered")
    inventory = {_short_name(name): count for name, count in observation.get("inventory", {}).items()}
    return inventory, durable_events | transient_events


def _met(name, inventory, events):
    if name in CONDITIONS:
        return not events.isdisjoint(CONDITIONS[name])
    milestone = MILESTONES[name]
    return bool(
        (milestone.events and not events.isdisjoint(milestone.events))
        or (milestone.items and sum(
            count for item, count in inventory.items()
            if any(fnmatchcase(item, pattern) for pattern in milestone.items)
        ) >= milestone.count)
    )


def _viable(name, inventory, events, exhausted):
    if name in CONDITIONS:
        return _met(name, inventory, events)
    return _met(name, inventory, events) or (name not in exhausted and any(
        all(_viable(dependency, inventory, events, exhausted) for dependency in route)
        for route in MILESTONES[name].requires
    ))


def _ready(name, inventory, events, exhausted):
    if name in exhausted or name in CONDITIONS or _met(name, inventory, events):
        return set()
    ready = set()
    for route in MILESTONES[name].requires:
        if not all(_viable(dependency, inventory, events, exhausted) for dependency in route):
            continue
        unmet = [dependency for dependency in route if not _met(dependency, inventory, events)]
        if not unmet:
            return {name}
        for dependency in unmet:
            ready.update(_ready(dependency, inventory, events, exhausted))
    return ready


def run(world, planner, goal="dragon", step_limit=1200, call_limit=16, repair_limit=2):
    """Select a ready milestone, retaining it through bounded local retries.

    Every claimed outcome is checked against a new observation. Inventory is
    read fresh. Episode events persist, while local availability is read fresh.
    The step limit prevents further dispatch once reported cost reaches the
    limit. An atomic dispatch can report cost above its remaining allowance.
    """
    if goal not in MILESTONES:
        raise ValueError(f"Unknown goal {goal!r}")
    if min(step_limit, call_limit, repair_limit) < 0:
        raise ValueError("Run limits must be nonnegative")

    durable_events = set()
    inventory, events = _read(world, durable_events)
    steps = calls = 0
    trace = []
    exhausted = set()
    recent_failures = []
    status = "success"
    while not _met(goal, inventory, events):
        if steps >= step_limit:
            status = "step_limit"
            break
        candidates = _ready(goal, inventory, events, exhausted)
        if not candidates:
            status = "blocked"
            break
        available = [name for name in MILESTONES if name in candidates]
        planner_called = len(available) > 1
        if planner_called:
            if calls >= call_limit:
                status = "call_limit"
                break
            context = {
                "goal": goal, "candidates": available.copy(), "inventory": inventory.copy(),
                "events": sorted(events), "steps": steps,
                "remaining_dispatches": step_limit - steps, "recent_failures": recent_failures[-3:],
            }
            selection = planner.choose(context)
            calls += 1
        else:
            selection = available[0]
        trace.append({
            "type": "choice", "candidates": available, "selected": selection,
            "planner_called": planner_called,
        })
        if not isinstance(selection, str) or selection not in candidates:
            status = "invalid_choice"
            break

        attempt = 0
        stalls = 0
        while stalls <= repair_limit:
            attempt += 1
            outcome = world.execute(selection, selection)
            used_steps = outcome.get("steps")
            if type(used_steps) is not int or used_steps <= 0:
                raise ValueError("world.execute must report a positive integer step count")
            steps += used_steps
            previous_inventory = inventory
            previous_events = events.copy()
            inventory, events = _read(world, durable_events)
            confirmed = _met(selection, inventory, events)
            trace.append({
                "type": "execution", "milestone": selection, "attempt": attempt,
                "status": outcome.get("status"), "steps": used_steps,
                "confirmed": confirmed, "detail": outcome.get("detail"),
            })
            if inventory != previous_inventory or events != previous_events:
                exhausted.clear()
                stalls = 0
            elif outcome.get("status") == "progress":
                stalls = 0
            else:
                stalls += 1
            if confirmed or _met(goal, inventory, events) or steps >= step_limit:
                break
            if outcome.get("status") == "unsupported":
                break
            if selection not in _ready(goal, inventory, events, exhausted):
                break
        if not confirmed and selection in _ready(goal, inventory, events, exhausted):
            exhausted.add(selection)
            recent_failures.append({"milestone":selection,"outcome":outcome.get("status"),
                                    "detail":str(outcome.get("detail",""))[:200]})

    return {
        "status": status, "goal": goal, "inventory": inventory, "events": sorted(events),
        "steps": steps, "planner_calls": calls, "trace": trace,
    }
