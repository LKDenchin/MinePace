"""Deterministic fault-injection environment for the hierarchical controller."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from .repair import RepairLibrary
from .strategy import run_strategy


class PickupWorld:
    """A dropped item requires the prescribed prefix before pickup can succeed."""
    def __init__(self, route):
        self.route = route
        self.cursor = 0
        self.inventory = {}
        self.operations = []

    def observe(self):
        return {"inventory": self.inventory.copy(), "dimension": "overworld", "health": 20}

    def atomic(self, command):
        op = command["op"]
        self.operations.append(op)
        success = self.cursor < len(self.route) and command == self.route[self.cursor]
        if success:
            self.cursor += 1
            if self.cursor == len(self.route):
                self.inventory["oak_log"] = 1
        return dict(self.observe(), steps=1, status="success" if success else "failed",
                    detail="collected" if self.inventory else ("advanced" if success else "path blocked"))


class FixedPlanner:
    def __init__(self, route, fault):
        self.route = route
        self.fault = fault
        self.plans = 0
        self.scripts = 0

    def milestones(self, context):
        self.plans += 1
        return {"milestones": [{"kind": "inventory", "target": "any_log", "count": 1}]}

    def strategy(self, context):
        return {"strategy": "gather", "target": "any_log", "milestone_index": 0,
                "reflection": "collect the missing log"}

    def repair(self, context):
        self.scripts += 1
        if self.fault == "permanent" or (self.fault == "restart" and self.plans == 1):
            return {"actions": [{"op": "inspect"}]}
        if self.fault == "retry" and self.scripts == 1:
            return {"actions": [{"op": "unknown"}]}
        return {"actions": self.route}


def route_for(length):
    route = [{"op": "scan", "block": "oak_log"}, {"op": "navigate", "target": "nearest"},
             {"op": "dig", "target": "nearest"}, {"op": "pickup"}]
    return route[-length:]


def episode(length, fault, library=None, calls=24, steps=40):
    route = route_for(length)
    return run_strategy(PickupWorld(route), FixedPlanner(route, fault), "wood", steps, calls,
                        library=library)


class RecoveryTests(unittest.TestCase):
    def test_cross_episode_reuse_at_call_limit(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "skills.db"
            cold = episode(4, "retry", RepairLibrary(path))
            warm = episode(4, "permanent", RepairLibrary(path), calls=2)
            self.assertEqual((cold["status"], warm["status"]), ("success", "success"))
            self.assertEqual((warm["planner_calls"], warm["trace"][-1]["source"]), (2, "library"))
            self.assertEqual(cold["trace"][-2]["steps"], 0)

    def test_failed_cached_program_is_replaced(self):
        with TemporaryDirectory() as folder:
            lib = RepairLibrary(Path(folder) / "skills.db")
            episode(1, "clean", lib)
            r = episode(4, "clean", lib)
            self.assertEqual([e["source"] for e in r["trace"] if "source" in e], ["library", "model"])
            self.assertEqual(r["status"], "success")
            self.assertEqual(episode(4, "permanent", lib)["trace"][-1]["source"], "library")

    def test_bounded_restart_and_steps(self):
        self.assertEqual(episode(2, "restart")["restarts"], 1)
        stalled = episode(2, "permanent")
        self.assertEqual((stalled["status"], stalled["restarts"]), ("no_progress_stall", 2))
        limited = episode(4, "clean", steps=3)
        self.assertEqual((limited["steps"], limited["status"]), (3, "step_limit"))
        self.assertFalse(any(e.get("exit") == "repair_verified" for e in limited["trace"]))

    def test_placement_receipt_stops_repair_at_verified_prefix(self):
        from .repair import execute_repair
        class Builder:
            def atomic(self, cmd):
                return dict(inventory={}, status="success", steps=1, detail="Placed furnace")
        evidence = set()
        _, used, _, _ = execute_repair(Builder(), {"inventory": {}}, [{"op":"place"}, {"op":"inspect"}],
                4, lambda _: "place:furnace" in evidence, None, evidence)
        self.assertEqual(used, 1)

    def test_invalid_decompositions_are_bounded(self):
        planner = FixedPlanner(route_for(1), "clean")
        planner.milestones = lambda _: {}
        r = run_strategy(PickupWorld(route_for(1)), planner, "wood", None, None)
        self.assertEqual((r["status"], r["planner_calls"], r["restarts"]), ("plan_unavailable", 12, 2))


if __name__ == "__main__":
    rows = []
    for length in range(1, 5):
        for fault in ("clean", "retry", "restart", "permanent"):
            with TemporaryDirectory() as folder:
                lib = RepairLibrary(Path(folder) / "skills.db")
                for condition in ("cold", "repeat"):
                    r = episode(length, fault, lib)
                    rows.append(dict(length=length, fault=fault, condition=condition, **r))
    print(json.dumps(rows, indent=2))
