import unittest

from .core import run


class World:
    def __init__(self, inventory=None, events=(), actions=None, dimension=None):
        self.inventory = inventory or {}
        self.events = list(events)
        self.actions = actions or []
        self.dimension = dimension
        self.executed = []

    def observe(self):
        events, self.events = self.events, []
        return {"inventory": self.inventory, "events": events, "dimension": self.dimension}

    def execute(self, skill, goal):
        self.executed.append((skill, goal))
        status, inventory, events = self.actions.pop(0)
        self.inventory.update(inventory)
        self.events.extend(events)
        return {"status": status, "steps": 1}


class Planner:
    def __init__(self, *choices):
        self.choices = list(choices)
        self.contexts = []

    def choose(self, context):
        self.contexts.append(context)
        return self.choices.pop(0)


class ProgressionTests(unittest.TestCase):
    def test_local_repair_preserves_choice(self):
        world = World(actions=[
            ("failed", {}, ()),
            ("success", {"oak_log": 1}, ()),
        ])
        planner = Planner("wood")
        result = run(world, planner, goal="iron_gear", step_limit=2)
        self.assertEqual(result["status"], "step_limit")
        self.assertEqual(result["planner_calls"], 1)
        self.assertEqual(planner.contexts[0]["candidates"], ["wood", "food"])
        self.assertEqual(world.executed, [("wood", "wood")] * 2)

    def test_spent_inventory_requires_repair_before_next_stage(self):
        world = World(
            {"oak_log": 1},
            actions=[
                ("success", {"oak_log": 0, "crafting_table": 1}, ()),
                ("success", {"oak_log": 1}, ()),
                ("success", {"stone_pickaxe": 1}, ()),
            ],
        )
        result = run(world, Planner(), goal="stone_tools", call_limit=0)
        self.assertEqual(result["status"], "success")
        self.assertEqual([row["candidates"] for row in result["trace"] if row["type"] == "choice"],
                         [["crafting_table"], ["wood"], ["stone_tools"]])

    def test_observed_accessible_portal_offers_alternate_route(self):
        world = World(
            {"bread": 1}, events=("nether_portal_available",),
            actions=[("success", {}, ({"type": "nether_entered"},))],
        )
        planner = Planner("nether")
        result = run(world, planner, goal="nether", call_limit=0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["trace"][0]["candidates"], ["nether"])

    def test_dragon_requires_observed_defeat(self):
        inventory = {"iron_pickaxe": 1, "bread": 1}
        world = World(inventory, events=("end_entered",), actions=[
            ("success", {}, ()), ("success", {}, ()), ("success", {}, ()),
        ])
        result = run(world, Planner("dragon"))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["planner_calls"], 0)
        self.assertEqual(len(world.executed), 3)

    def test_unready_choice_is_rejected(self):
        world = World()
        result = run(world, Planner("dragon"), goal="iron_gear")
        self.assertEqual(result["status"], "invalid_choice")
        self.assertEqual(world.executed, [])

    def test_observed_dragon_event_is_terminal(self):
        result = run(World(events=({"type": "dragon_defeated"},)), Planner(), call_limit=0)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["planner_calls"], 0)

    def test_local_portal_observation_can_expire(self):
        world = World(
            {"bread": 1}, events=("nether_portal_available",),
            actions=[("failed", {}, ()), ("unsupported", {}, ())],
        )
        result = run(world, Planner(), goal="nether")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(world.executed, [("nether", "nether"), ("wood", "wood")])
        self.assertNotIn("nether_portal_available", result["events"])
        self.assertEqual(result["trace"][-1]["status"], "unsupported")

    def test_step_limit_prevents_another_invocation(self):
        world = World(actions=[("failed", {}, ())])
        result = run(world, Planner("wood"), goal="wood", step_limit=1)
        self.assertEqual(result["status"], "step_limit")
        self.assertEqual(len(world.executed), 1)


if __name__ == "__main__":
    unittest.main()
