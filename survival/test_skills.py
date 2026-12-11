"""Capability layer tests: counts come from the plan, recipes from the registry."""
import unittest

from .skills import SkillRunner, craft, gather, mine, validate_args


class RecipeWorld:
    """A tiny crafting simulator driven by a recipe table, not by constants."""

    def __init__(self, recipes, inventory=None, drops=None):
        self.recipes = recipes
        self.inventory = dict(inventory or {})
        self.drops = drops or {}          # block -> item id
        self.ops = []
        self.position = {"x": 0, "y": 64, "z": 0}

    def observe(self):
        return dict(inventory=dict(self.inventory), position=dict(self.position),
                    events=[], dimension="overworld", health=20)

    def execute(self, skill, goal):
        raise AssertionError("capabilities must not fall back to closed-loop skills")

    def atomic(self, command):
        op = command["op"]
        self.ops.append(op)
        if op == "recipes":
            recipe = self.recipes.get(command["item"])
            if not recipe:
                return {"status": "failed", "steps": 1, "detail": "no recipe", **self.observe()}
            return {"status": "success", "steps": 1, **recipe, **self.observe()}
        if op == "craft":
            recipe = self.recipes[command["item"]]
            times = int(command.get("count") or 1)
            for ingredient in recipe["ingredients"]:
                have = self.inventory.get(ingredient["name"], 0)
                if have < ingredient["count"] * times:
                    return {"status": "failed", "steps": 1,
                            "detail": "Missing ingredients", **self.observe()}
            for ingredient in recipe["ingredients"]:
                self.inventory[ingredient["name"]] -= ingredient["count"] * times
            self.inventory[command["item"]] = (self.inventory.get(command["item"], 0)
                                               + recipe.get("resultCount", 1) * times)
            return {"status": "success", "steps": 1, "detail": "Crafted", **self.observe()}
        if op == "scan":
            block = command["block"]
            matches = 1 if block in self.drops else 0
            return {"status": "success", "steps": 1, "matches": matches, **self.observe()}
        if op == "dig":
            block = self.last_block
            item = self.drops.get(block)
            if item:
                self.inventory[item] = self.inventory.get(item, 0) + 1
            return {"status": "success", "steps": 1, **self.observe()}
        if op == "navigate":
            self.last_block = "any_log" if "any_log" in self.drops else "stone"
            return {"status": "success", "steps": 1, **self.observe()}
        if op == "mine":
            self.position = dict(self.position, y=self.position["y"] - 1)
            return {"status": "success", "steps": 1, **self.observe()}
        if op == "probe":
            return {"status": "success", "steps": 1, "blocks": ["stone", "stone"], **self.observe()}
        return {"status": "success", "steps": 1, **self.observe()}


PICKAXE_TREE = {
    "wooden_pickaxe": {"ingredients": [{"name": "oak_planks", "count": 3},
                                       {"name": "stick", "count": 2}],
                       "requiresTable": True, "resultCount": 1},
    "oak_planks": {"ingredients": [{"name": "oak_log", "count": 1}],
                   "requiresTable": False, "resultCount": 4},
    "stick": {"ingredients": [{"name": "oak_planks", "count": 2}],
              "requiresTable": False, "resultCount": 4},
}


class CraftTests(unittest.TestCase):
    def test_recursive_craft_uses_plan_count_and_registry_recipe(self):
        world = RecipeWorld(PICKAXE_TREE, {"oak_log": 2})
        outcome = craft(SkillRunner(world), world.observe(),
                        {"item": "wooden_pickaxe", "count": 1})
        self.assertEqual(outcome.status, "success", outcome.detail)
        self.assertEqual(outcome.state["inventory"]["wooden_pickaxe"], 1)

    def test_craft_reports_missing_raw_material(self):
        world = RecipeWorld(PICKAXE_TREE, {"oak_log": 1})
        outcome = craft(SkillRunner(world), world.observe(),
                        {"item": "wooden_pickaxe", "count": 1})
        self.assertEqual(outcome.status, "blocked")
        self.assertIn("raw material", outcome.detail)

    def test_craft_honours_a_larger_planned_count(self):
        world = RecipeWorld(PICKAXE_TREE, {"oak_log": 8})
        outcome = craft(SkillRunner(world), world.observe(),
                        {"item": "wooden_pickaxe", "count": 2})
        self.assertEqual(outcome.status, "success", outcome.detail)
        self.assertGreaterEqual(outcome.state["inventory"]["wooden_pickaxe"], 2)


class GatherTests(unittest.TestCase):
    def test_gather_breaks_the_planned_number_of_blocks(self):
        world = RecipeWorld({}, {}, drops={"any_log": "oak_log"})
        outcome = gather(SkillRunner(world), world.observe(),
                         {"block": "any_log", "count": 3})
        self.assertEqual(outcome.status, "success", outcome.detail)
        self.assertEqual(outcome.state["inventory"]["oak_log"], 3)
        self.assertEqual(world.ops.count("dig"), 3)

    def test_gather_reports_a_shortfall(self):
        world = RecipeWorld({}, {}, drops={})
        outcome = gather(SkillRunner(world), world.observe(),
                         {"block": "oak_log", "count": 2})
        self.assertEqual(outcome.status, "blocked")


class ArgumentValidationTests(unittest.TestCase):
    def test_count_is_required_and_bounded(self):
        with self.assertRaises(ValueError):
            validate_args("gather", {"block": "any_log"})
        with self.assertRaises(ValueError):
            validate_args("gather", {"block": "any_log", "count": 0})
        self.assertEqual(validate_args("gather", {"block": "any_log", "count": 5}),
                         {"block": "any_log", "count": 5})

    def test_unknown_parameters_are_rejected(self):
        with self.assertRaises(ValueError):
            validate_args("craft", {"item": "stick", "count": 1, "times": 2})

    def test_mine_depth_is_a_plan_parameter(self):
        args = validate_args("mine", {"block": "iron_ore", "count": 3, "depth": 16})
        self.assertEqual(args["depth"], 16)


if __name__ == "__main__":
    unittest.main()
