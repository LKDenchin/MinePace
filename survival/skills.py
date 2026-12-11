"""Parameterized capability layer - the only way the executor touches the game.

Every quantity comes from the plan. A capability knows *how* to gather, craft,
mine or smelt; it never knows *how many*, *which depth* or *which recipe step*.
Recipe trees are read from the game registry at run time (``recipes`` op), and
missing intermediates are crafted recursively, so "3 planks + 2 sticks" is
never written down here.

A capability is an attempt, not a plan. The planner decides the order, the
counts and the alternatives; the executor charges each dispatched command and
moves on.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from fnmatch import fnmatchcase


class PlayerDied(Exception):
    pass


class SkillTimeout(Exception):
    """A capability used up its share of the stage budget."""


def count(state, *patterns):
    inventory = state.get("inventory") or {}
    return sum(number for item, number in inventory.items()
               if any(fnmatchcase(item, pattern) for pattern in patterns))


@dataclass(frozen=True)
class Outcome:
    status: str          # success | progress | blocked | failed
    detail: str
    state: dict


class SkillRunner:
    """Dispatch game commands for one attempt and charge their cost."""

    def __init__(self, world, seconds=45, on_receipt=None):
        self.world = world
        self.steps = 0
        self.latest = None
        self.on_receipt = on_receipt
        self.deadline = None if seconds is None else time.monotonic() + seconds

    def _charge(self, receipt):
        self.steps += int(receipt.get("steps", 1))
        self.latest = receipt if "inventory" in receipt else self.latest
        if self.on_receipt:
            self.on_receipt(self.steps, receipt)
        if receipt.get("died"):
            raise PlayerDied()
        return receipt

    def atomic(self, command):
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise SkillTimeout("attempt time budget exhausted")
        return self._charge(self.world.atomic(command))

    def execute(self, name, goal):
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise SkillTimeout("attempt time budget exhausted")
        return self._charge(self.world.execute(name, goal))

    def observe(self):
        state = self.world.observe()
        self.latest = state
        if state.get("died"):
            raise PlayerDied()
        return state


# --- generic helpers ------------------------------------------------------

def _position(state):
    return state.get("position") or {}


def equip_pickaxe(runner, state):
    """Equip the best pickaxe the player owns, whatever tier that is."""
    picks = [name for name in (state.get("inventory") or {}) if name.endswith("_pickaxe")]
    if not picks:
        return None
    order = ["netherite", "diamond", "iron", "stone", "wooden", "golden"]
    picks.sort(key=lambda name: next((i for i, tier in enumerate(order) if name.startswith(tier)), 99))
    runner.atomic({"op": "equip", "item": picks[0]})
    return picks[0]


def descend(runner):
    """Dig one block straight down and let gravity drop the player into it."""
    probe = runner.atomic({"op": "probe"})
    names = [name for name in (probe.get("blocks") or []) if name]
    if len(names) < 2:
        raise SkillTimeout("unknown terrain below")
    if any(liquid in name for name in names for liquid in ("water", "lava")):
        raise SkillTimeout("liquid below: " + ", ".join(names))
    if not names or names[0] in ("air", "cave_air", "void_air"):
        raise SkillTimeout("no floor to dig through")
    runner.atomic({"op": "look", "yaw": 0, "pitch": 85})
    receipt = runner.atomic({"op": "mine"})
    if receipt.get("status") != "success":
        raise SkillTimeout(str(receipt.get("detail"))[:120])
    time.sleep(0.35)
    runner.atomic({"op": "pickup"})
    return runner.observe()


def tunnel(runner, length):
    """Mine a two-high corridor forward and step into it."""
    for _ in range(max(1, length)):
        runner.atomic({"op": "look", "yaw": 0, "pitch": 0})
        runner.atomic({"op": "mine"})
        runner.atomic({"op": "look", "yaw": 0, "pitch": 35})
        runner.atomic({"op": "mine"})
        runner.atomic({"op": "move", "ticks": 5, "jump": False})
    return runner.observe()


# --- capabilities ---------------------------------------------------------

def gather(runner, state, args):
    """Break ``count`` blocks named in the plan, approaching and picking up."""
    block, target = args["block"], args["count"]
    collected = 0
    for _ in range(target * 4 + 8):
        found = runner.atomic({"op": "scan", "block": block})
        if found.get("matches"):
            runner.atomic({"op": "navigate", "target": "nearest"})
            receipt = runner.atomic({"op": "dig", "target": "nearest"})
            runner.atomic({"op": "pickup"})
            if receipt.get("status") == "success":
                collected += 1
                state = receipt
                if collected >= target:
                    break
                continue
        state = runner.atomic({"op": "explore"})
    status = "success" if collected >= target else "blocked"
    return Outcome(status, f"{collected}/{target} {block}", state)


def _craft_once(runner, item, amount, depth=0):
    """Craft ``amount`` of ``item``, crafting missing intermediates first.

    Intermediates are re-checked after every craft: one log gives several
    planks, and spending them on sticks can leave the target recipe short
    again. The loop stops as soon as every ingredient is covered.
    """
    if depth > 4:
        return Outcome("blocked", "recipe nesting too deep at " + item, runner.observe())
    recipe = runner.atomic({"op": "recipes", "item": item})
    if recipe.get("status") != "success":
        return Outcome("blocked", "no recipe for " + item, runner.observe())
    snapshot = recipe
    result_count = max(1, int(recipe.get("resultCount") or 1))
    times = max(1, -(-amount // result_count))
    for _ in range(4):
        missing = []
        for ingredient in recipe.get("ingredients") or []:
            need = ingredient["count"] * times
            have = (snapshot.get("inventory") or {}).get(ingredient["name"], 0)
            if have < need:
                missing.append((ingredient["name"], need - have))
        if not missing:
            break
        progressed = False
        for name, short in missing:
            sub = runner.atomic({"op": "recipes", "item": name})
            if sub.get("status") != "success":
                return Outcome("blocked", "needs raw material " + name, runner.observe())
            result = _craft_once(runner, name, short, depth + 1)
            if result.status not in ("success", "progress"):
                return result
            snapshot = runner.observe()
            progressed = True
        if not progressed:
            break
    receipt = runner.atomic({"op": "craft", "item": item,
                             "table": bool(recipe.get("requiresTable")), "count": times})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def craft(runner, state, args):
    return _craft_once(runner, args["item"], args["count"])


def mine(runner, state, args):
    """Reach ``depth`` by digging down, then mine ``count`` of ``block``."""
    block, target, depth = args["block"], args["count"], args["depth"]
    if equip_pickaxe(runner, state) is None:
        return Outcome("failed", "a pickaxe is required to mine", state)
    collected = 0
    for _ in range(target * 10 + 30):
        y = _position(state).get("y")
        if y is None:
            return Outcome("failed", "no position in observation", state)
        if y > depth:
            try:
                state = descend(runner)
            except SkillTimeout as error:
                return Outcome("blocked", "descent stopped: " + str(error), state)
            continue
        found = runner.atomic({"op": "scan", "block": block})
        if found.get("matches"):
            runner.atomic({"op": "navigate", "target": "nearest"})
            receipt = runner.atomic({"op": "dig", "target": "nearest"})
            runner.atomic({"op": "pickup"})
            if receipt.get("status") == "success":
                collected += 1
                state = receipt
                if collected >= target:
                    break
                continue
        state = tunnel(runner, 3)
    status = "success" if collected >= target else "blocked"
    return Outcome(status, f"{collected}/{target} {block} at y={_position(state).get('y')}", state)


def smelt(runner, state, args):
    receipt = runner.atomic({"op": "smelt", "item": args["item"],
                             "fuel": args["fuel"], "count": args["count"]})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def attack(runner, state, args):
    receipt = runner.atomic({"op": "attack_entity", "entity": args["entity"],
                             "count": args["count"]})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def enter(runner, state, args):
    receipt = runner.atomic({"op": "enter_block", "block": args["block"],
                             "dimension": args["dimension"]})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def throw_eye(runner, state, args):
    receipt = runner.atomic({"op": "throw_eye"})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def explore(runner, state, args):
    receipt = runner.atomic({"op": "explore"})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


def place(runner, state, args):
    if not runner.atomic({"op": "equip", "item": args["block"]}).get("status") == "success":
        return Outcome("failed", "item unavailable: " + args["block"], state)
    receipt = runner.atomic({"op": "place"})
    status = "success" if receipt.get("status") == "success" else "failed"
    return Outcome(status, str(receipt.get("detail"))[:160], receipt)


@dataclass(frozen=True)
class Capability:
    name: str
    params: dict          # name -> ("int", low, high) | ("item",) | ("text",)
    description: str
    handler: object


CAPABILITIES = {capability.name: capability for capability in (
    Capability("gather", {"block": ("text",), "count": ("int", 1, 64)},
               "break and pick up `count` blocks named `block` (any_log matches every log)",
               gather),
    Capability("craft", {"item": ("item",), "count": ("int", 1, 64)},
               "craft `count` of `item`; missing intermediates are crafted from the recipe tree",
               craft),
    Capability("mine", {"block": ("text",), "count": ("int", 1, 64), "depth": ("int", -64, 320)},
               "dig down to y=depth, then tunnel and mine `count` of `block`",
               mine),
    Capability("smelt", {"item": ("item",), "fuel": ("item",), "count": ("int", 1, 64)},
               "smelt `count` of `item` in a furnace using `fuel`", smelt),
    Capability("attack", {"entity": ("text",), "count": ("int", 1, 64)},
               "attack `count` entities named `entity`", attack),
    Capability("enter", {"block": ("text",), "dimension": ("text",)},
               "walk into the portal block `block` and wait for `dimension`", enter),
    Capability("throw_eye", {}, "throw an eye of ender and report its heading", throw_eye),
    Capability("explore", {}, "walk into terrain that has not been visited", explore),
    Capability("place", {"block": ("text",)}, "place the held block `block` on the aimed face", place),
)}

SKILLS = {name: capability for name, capability in CAPABILITIES.items()}
SKILL_DESCRIPTIONS = {name: capability.description for name, capability in CAPABILITIES.items()}
CAPABILITY_SIGNATURES = {
    name: {param: spec for param, spec in capability.params.items()}
    for name, capability in CAPABILITIES.items()
}


def validate_args(name, args):
    """Check a planned argument map against the capability signature."""
    capability = CAPABILITIES.get(name)
    if capability is None:
        raise ValueError(f"unknown capability {name!r}")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError(f"{name}: args must be an object")
    unknown = set(args) - set(capability.params)
    if unknown:
        raise ValueError(f"{name}: unknown parameters {sorted(unknown)}")
    normalized = {}
    for param, spec in capability.params.items():
        if param not in args:
            raise ValueError(f"{name}: missing parameter {param}")
        value = args[param]
        if spec[0] == "int":
            if type(value) is not int or not spec[1] <= value <= spec[2]:
                raise ValueError(f"{name}: {param} must be an integer in {spec[1]}..{spec[2]}")
            normalized[param] = value
        else:
            if not isinstance(value, str) or not 1 <= len(value) <= 60:
                raise ValueError(f"{name}: {param} must be a short string")
            normalized[param] = value
    return normalized


def run_skill(runner, name, state, args=None):
    """Run one attempt of a capability with plan-supplied arguments."""
    capability = CAPABILITIES.get(name)
    if capability is None:
        return Outcome("failed", "unknown capability " + str(name), state)
    try:
        return capability.handler(runner, state, args or {})
    except PlayerDied:
        return Outcome("died", "player death observed", runner.latest or state)
    except SkillTimeout as error:
        return Outcome("blocked", "attempt stopped: " + str(error), runner.latest or state)
    except Exception as error:                 # a broken attempt must not end the run
        return Outcome("failed", f"{type(error).__name__}: {error}", runner.latest or state)
