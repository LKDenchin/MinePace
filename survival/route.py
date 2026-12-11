"""Plan schema and validation - the constraint layer.

The model owns the plan: order, targets, counts, the capability that executes
each stage, its parameters, and the alternatives. This module only refuses
plans that are structurally impossible:

* 6-24 stages, numbered, each with an observable checkpoint,
* every capability exists and every parameter matches its signature,
* counts and depths are inside the engine's supported ranges,
* at least one attempt per stage, at most three alternatives.

No stage, count, depth or recipe is defined here. The previous built-in route
was removed on purpose: a fallback script would hide planning failures.
"""
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase

from .skills import CAPABILITIES, validate_args


@dataclass(frozen=True)
class Checkpoint:
    """An observable condition, checked against a fresh world observation."""

    items: tuple[str, ...] = ()
    count: int = 1
    events: tuple[str, ...] = ()

    def met(self, state) -> bool:
        inventory = state.get("inventory") or {}
        events = set(state.get("events") or ())
        if self.events and not events.isdisjoint(self.events):
            return True
        if not self.items:
            return False
        total = sum(number for item, number in inventory.items()
                    if any(fnmatchcase(item, pattern) for pattern in self.items))
        return total >= self.count


@dataclass(frozen=True)
class Stage:
    """One planned step: a checkpoint plus the capability calls that may reach it."""

    number: int
    key: str
    title: str
    checkpoint: Checkpoint
    attempts: tuple[dict, ...]          # [{"skill": name, "args": {...}}, ...]
    budget: int = 3
    optional: bool = False
    note: str = ""

    @property
    def capability(self):
        return self.attempts[0]["skill"]

    @property
    def args(self):
        return self.attempts[0]["args"]


class RouteError(ValueError):
    """A model-authored plan does not satisfy the plan schema."""


# Checkpoint aliases: naming conventions for the observation, not quantities.
ALIASES = {
    "any_log": ("any_log", "*_log", "*_stem"),
    "log": ("*_log", "*_stem"),
    "planks": ("*_planks",),
    "food": ("bread", "apple", "golden_apple", "carrot", "beef", "porkchop", "chicken",
             "mutton", "rabbit", "cod", "salmon", "cooked_*", "baked_potato"),
}


def _items(target):
    return ALIASES.get(target, (target,))


def _attempts(item, number):
    skill = item.get("skill")
    if not isinstance(skill, str) or skill not in CAPABILITIES:
        raise RouteError(f"stage {number}: unknown capability {skill!r}")
    primary = {"skill": skill, "args": validate_args(skill, item.get("args"))}
    alternatives = []
    for index, alternative in enumerate(item.get("alternatives") or [], 1):
        if not isinstance(alternative, dict):
            raise RouteError(f"stage {number}: alternative {index} is not an object")
        name = alternative.get("skill")
        if name not in CAPABILITIES:
            raise RouteError(f"stage {number}: unknown alternative capability {name!r}")
        alternatives.append({"skill": name, "args": validate_args(name, alternative.get("args"))})
    if len(alternatives) > 3:
        raise RouteError(f"stage {number}: at most three alternatives")
    return tuple([primary, *alternatives])


def parse_route(value, limit=24):
    """Validate a model-authored plan and turn it into executable stages."""
    if not isinstance(value, list) or not 6 <= len(value) <= limit:
        raise RouteError(f"plan needs 6 to {limit} stages")
    stages = []
    for number, item in enumerate(value, 1):
        if not isinstance(item, dict):
            raise RouteError(f"stage {number} is not an object")
        kind, target = item.get("kind"), item.get("target")
        count = item.get("count", 1)
        if kind not in ("inventory", "event"):
            raise RouteError(f"stage {number}: kind must be inventory or event")
        if not isinstance(target, str) or not 1 <= len(target) <= 60:
            raise RouteError(f"stage {number}: invalid target")
        if type(count) is not int or not 1 <= count <= 64:
            raise RouteError(f"stage {number}: count must be 1..64")
        title = item.get("title") if isinstance(item.get("title"), str) else target
        note = item.get("note") if isinstance(item.get("note"), str) else ""
        attempts = _attempts(item, number)
        checkpoint = (Checkpoint(events=(target,), count=1) if kind == "event"
                      else Checkpoint(items=_items(target), count=count))
        stages.append(Stage(number=number, key=f"s{number}-{attempts[0]['skill']}",
                            title=title[:40], checkpoint=checkpoint, attempts=attempts,
                            budget=3, optional=bool(item.get("optional", False)),
                            note=note[:200]))
    return tuple(stages)


def renumber(stages):
    """Keep labels consistent after a re-planned suffix."""
    return tuple(replace(stage, number=index) for index, stage in enumerate(stages, 1))


def checkpoint_met(stage: Stage, state) -> bool:
    return stage.checkpoint.met(state)
