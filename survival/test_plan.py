"""Plan schema and executor tests: the model plans, the engine executes."""
import unittest
from unittest import mock

from . import plan_run
from .route import parse_route
from .skills import Outcome

PLAN = [
    {"title": "wood", "kind": "inventory", "target": "any_log", "count": 4,
     "skill": "gather", "args": {"block": "any_log", "count": 4},
     "alternatives": [{"skill": "explore", "args": {}}], "note": "a"},
    {"title": "table", "kind": "inventory", "target": "crafting_table", "count": 1,
     "skill": "craft", "args": {"item": "crafting_table", "count": 1},
     "alternatives": [], "note": "b"},
    {"title": "pickaxe", "kind": "inventory", "target": "wooden_pickaxe", "count": 1,
     "skill": "craft", "args": {"item": "wooden_pickaxe", "count": 1},
     "alternatives": [], "note": "c"},
    {"title": "cobble", "kind": "inventory", "target": "cobblestone", "count": 12,
     "skill": "gather", "args": {"block": "stone", "count": 12},
     "alternatives": [], "note": "d"},
    {"title": "stone pickaxe", "kind": "inventory", "target": "stone_pickaxe", "count": 1,
     "skill": "craft", "args": {"item": "stone_pickaxe", "count": 1},
     "alternatives": [], "note": "e"},
    {"title": "furnace", "kind": "inventory", "target": "furnace", "count": 1,
     "skill": "craft", "args": {"item": "furnace", "count": 1},
     "alternatives": [], "note": "f"},
    {"title": "iron", "kind": "inventory", "target": "raw_iron", "count": 3,
     "skill": "mine", "args": {"block": "iron_ore", "count": 3, "depth": 16},
     "alternatives": [{"skill": "explore", "args": {}}], "note": "g"},
]


class FakeWorld:
    def __init__(self):
        self.state = {"inventory": {}, "events": [], "dimension": "overworld",
                      "position": {"x": 0, "y": 64, "z": 0}, "health": 20}

    def observe(self):
        return dict(self.state)


class FakePlanner:
    def __init__(self, plan=None, error=None, skill="gather", args=None):
        self.plan_value = PLAN if plan is None else plan
        self.error = error
        self.skill, self.args = skill, args or {"block": "any_log", "count": 4}
        self.plans, self.recovers = [], []

    def plan(self, context):
        self.plans.append(context)
        if self.error:
            raise ValueError(self.error)
        return self.plan_value

    def recover(self, context):
        self.recovers.append(context)
        return {"skill": self.skill, "args": self.args, "reason": "test"}


def granted(name, args, state):
    """Apply the effect the plan asked for, so the checkpoint can be observed."""
    new = {**state, "inventory": dict(state["inventory"]), "events": list(state.get("events") or [])}
    if name == "gather":
        item = {"any_log": "oak_log", "stone": "cobblestone"}.get(args["block"], args["block"])
        new["inventory"][item] = new["inventory"].get(item, 0) + args["count"]
    elif name in ("craft", "mine"):
        item = args.get("item") or {"iron_ore": "raw_iron"}.get(args.get("block"), args.get("block"))
        amount = args.get("count", 1)
        new["inventory"][item] = new["inventory"].get(item, 0) + amount
    elif name == "smelt":
        new["inventory"][args["item"]] = new["inventory"].get(args["item"], 0) + args["count"]
    return new


def fake_run_skill(fail_first=0):
    remaining = {"n": fail_first}

    def run(runner, name, state, args=None):
        runner.steps += 1
        if remaining["n"] > 0:
            remaining["n"] -= 1
            return Outcome("failed", "scripted failure", state)
        return Outcome("success", "granted " + name, granted(name, args or {}, state))
    return run


class SchemaTests(unittest.TestCase):
    def test_valid_plan_parses_into_stages(self):
        stages = parse_route(PLAN)
        self.assertEqual(len(stages), len(PLAN))
        self.assertEqual(stages[0].capability, "gather")
        self.assertEqual(stages[0].args["count"], 4)
        self.assertEqual(stages[-1].args["depth"], 16)

    def test_unknown_capability_is_rejected(self):
        plan = [dict(item) for item in PLAN]
        plan[0] = dict(plan[0], skill="teleport")
        with self.assertRaises(ValueError):
            parse_route(plan)

    def test_missing_parameter_is_rejected(self):
        plan = [dict(item) for item in PLAN]
        plan[0] = dict(plan[0], args={"block": "any_log"})
        with self.assertRaises(ValueError):
            parse_route(plan)

    def test_short_plan_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_route(PLAN[:3])

    def test_count_outside_range_is_rejected(self):
        plan = [dict(item) for item in PLAN]
        plan[0] = dict(plan[0], count=99)
        with self.assertRaises(ValueError):
            parse_route(plan)


class ExecutorTests(unittest.TestCase):
    def test_model_plan_runs_with_one_call(self):
        planner = FakePlanner()
        with mock.patch.object(plan_run, "run_skill", fake_run_skill()):
            report = plan_run.run_plan(FakeWorld(), planner, call_limit=20)
        self.assertEqual(report["plan_source"], "model")
        self.assertEqual(report["status"], "plan_complete")
        self.assertEqual(report["planner_calls"], 1)
        self.assertEqual(report["stages_completed"], len(PLAN))
        self.assertEqual(planner.recovers, [])

    def test_blocked_stage_asks_for_one_capability_switch(self):
        planner = FakePlanner()
        local = len(parse_route(PLAN)[0].attempts)  # one local pass, then no-progress recovery
        with mock.patch.object(plan_run, "run_skill", fake_run_skill(fail_first=local)):
            report = plan_run.run_plan(FakeWorld(), planner, call_limit=20)
        self.assertEqual(report["trace"][0]["status"], "recovered")
        self.assertEqual(report["planner_calls"], 2)
        self.assertIn("capabilities", planner.recovers[0])

    def test_invalid_plan_ends_the_episode_without_a_hidden_fallback(self):
        planner = FakePlanner(error="no json")
        report = plan_run.run_plan(FakeWorld(), planner, call_limit=20)
        self.assertEqual(report["status"], "plan_unavailable")
        self.assertEqual(report["plan_source"], "none")
        self.assertEqual(report["stages_total"], 0)
        self.assertIn("no json", report["plan_error"])

    def test_zero_call_budget_cannot_plan(self):
        report = plan_run.run_plan(FakeWorld(), FakePlanner(), call_limit=0)
        self.assertEqual(report["status"], "call_limit")
        self.assertEqual(report["planner_calls"], 0)

    def test_progress_updates_carry_the_stage(self):
        seen = []
        with mock.patch.object(plan_run, "run_skill", fake_run_skill()):
            plan_run.run_plan(FakeWorld(), FakePlanner(), call_limit=20, on_update=seen.append)
        self.assertEqual(seen[0]["phase"], "started")
        self.assertEqual(seen[-1]["phase"], "finished")
        self.assertIn("/", seen[0]["stage"])


if __name__ == "__main__":
    unittest.main()
