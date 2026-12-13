import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .action_protocol import REPAIR_FIELDS, checked_actions
from .grounding import resource_plan, milestone
from .repair import bind_materials, execute_repair, RepairLibrary
from .strategy import run_strategy


class GroundingTests(unittest.TestCase):
    def test_resource_accounting(self):
        proposal = [milestone("cobblestone", 8), milestone("chest")]
        self.assertEqual(resource_plan("chest", {"inventory": {}}, proposal),
                         [milestone("any_log", 3), milestone("chest")])
        self.assertEqual(resource_plan("chest", {"inventory": {"birch_log": 2}}, proposal)[0],
                         milestone("any_log", 3))
        self.assertEqual(resource_plan("stick", {"inventory": {"spruce_planks": 2}}, proposal),
                         [milestone("stick")])
        self.assertEqual(resource_plan("diamond", {"inventory": {"iron_pickaxe": 1}}, proposal),
                         [milestone("diamond")])
        self.assertIs(resource_plan("dimension:the_nether", {"inventory": {}}, proposal), proposal)

    def test_tool_chain_reserves_furnace_after_pick_consumption(self):
        route = resource_plan("bucket", {"inventory": {}}, [])
        self.assertLess(route.index(milestone("stone_pickaxe")), route.index(milestone("iron_ore", 3)))
        self.assertLess(route.index(milestone("cobblestone", 8)), route.index(milestone("furnace")))
        self.assertEqual(route[-2:], [milestone("iron_ingot", 3), milestone("bucket")])

    def test_incompatible_log_is_rebound_only_for_interchangeable_wood(self):
        program = [dict(op="craft", item="birch_planks", table=True)]
        state = {"inventory": {"spruce_log": 1}}
        self.assertEqual(bind_materials(program, state, milestone("stick"))[0]["item"], "spruce_planks")
        self.assertEqual(bind_materials(program, state, milestone("birch_planks")), program)
        self.assertEqual(program[0]["item"], "birch_planks")

    def test_scan_stops_stale_target_before_dispatch(self):
        class EmptyScan:
            def atomic(self, command):
                if command["op"] != "scan":
                    raise AssertionError("Unobserved target dispatched")
                return dict(inventory={}, matches=0, targets=[], steps=1, status="success")
        for op in ("navigate", "dig", "clear"):
            actions = [dict(op="scan", block="stone"), dict(op=op, target="nearest")]
            _, used, receipts, _ = execute_repair(EmptyScan(), {"inventory": {}}, actions,
                                                   6, lambda state: False, None, set())
            self.assertEqual((used, len(receipts)), (1, 1))

    def test_excavation_bounds_and_baseline_schema(self):
        for level in (-1, 4, 251, True):
            with self.assertRaises(ValueError):
                checked_actions([dict(op="excavate", target="stone", level=level)], REPAIR_FIELDS)
        with self.assertRaises(ValueError):
            checked_actions([dict(op="excavate", target="stone", level=11)])

    def test_descent_and_partial_receipts_preserve_plan(self):
        class Planner:
            ground_recipes = True

            def milestones(self, ctx):
                return {"milestones": [milestone("wooden_pickaxe")]}

            def strategy(self, ctx):
                return dict(strategy="harvest", target="stone", milestone_index=0,
                            reflection="Collect visible stone")

            def repair(self, ctx):
                return {"actions": [dict(op="excavate", target="stone", level=11)]}

        class Quarry:
            depth = 64
            count = 0

            def observe(self):
                return dict(inventory={"wooden_pickaxe": 1, "cobblestone": self.count},
                            position={"y": self.depth}, targets=[], health=20)

            def atomic(self, command):
                if command["op"] == "excavate":
                    self.depth -= 1
                    if self.depth < 62:
                        self.count += 1
                return dict(self.observe(), steps=1, matches=0, status="success")

        with TemporaryDirectory() as folder:
            library = RepairLibrary(Path(folder) / "skills.db")
            for expected in ("model", "library"):
                report = run_strategy(Quarry(), Planner(), "cobblestone", 8, 8, library=library)
                self.assertEqual((report["status"], report["restarts"]), ("success", 0))
                sources = [e["source"] for e in report["trace"] if "source" in e]
                self.assertEqual(sources[0], expected)
                self.assertEqual(report["trace"][-1]["exit"], "repair_verified")

    def test_local_execution_at_last_model_call(self):
        class Planner:
            ground_recipes = True

            def milestones(self, ctx):
                return {"milestones": [milestone("cobblestone", 8)]}

        class Workbench:
            def observe(self):
                return {"inventory": {"oak_planks": 8}}

            def atomic(self, command):
                assert command == {"op": "craft", "item": "chest", "table": True}
                return dict(inventory={"chest": 1}, status="success", steps=1)

        report = run_strategy(Workbench(), Planner(), "chest", 1, 1)
        self.assertEqual((report["status"], report["planner_calls"], report["steps"]), ("success", 1, 1))
        self.assertEqual(report["trace"][0]["proposal"], [milestone("cobblestone", 8)])
        self.assertEqual(report["trace"][0]["milestones"], [milestone("chest")])

    def test_first_repair_can_use_a_new_site_after_blocked_descent(self):
        from .planner import MilestonePlanner

        class Capture(MilestonePlanner):
            def _request(self, system, prompt, *args, **kwargs):
                return prompt

        model = Capture("local", "http://localhost")
        context = dict(milestone=milestone("cobblestone", 3),
                       state={"tools": [{"name": "wooden_pickaxe"}]},
                       failure={"target": "stone", "reason": "blocked",
                                "last_repair": "No safe stair direction here"})
        prompt = model.repair(context)
        self.assertIn("explore first", prompt["mining_hint"])
        self.assertIn("excavate", prompt["action_schema"])
        self.assertNotIn("dig", prompt["action_schema"])

    def test_do_not_dispatch_dig_on_supporting_block(self):
        from .repair import valid_target
        state = {"position": dict(x=-169.7, y=59, z=207.7),
                 "targets": [{"id": "b12", "position": dict(x=-170, y=58, z=207)}]}
        self.assertFalse(valid_target(dict(op="dig", target="nearest"), state))
        self.assertTrue(valid_target(dict(op="navigate", target="b12"), state))
        state["position"]["x"] += 2
        self.assertTrue(valid_target(dict(op="dig", target="b12"), state))

    def test_productive_replay_can_continue_once(self):
        class Planner:
            def milestones(self, context):
                return {"milestones": [milestone("cobblestone", 2)]}

            def strategy(self, context):
                return dict(milestone_index=0, strategy="harvest", target="stone", reflection="mine")

            def repair(self, context):
                raise AssertionError("call budget exhausted")

        class Stack:
            count = 0

            def observe(self):
                return {"inventory": {"cobblestone": self.count}, "targets": []}

            def atomic(self, command):
                if command["op"] == "excavate":
                    self.count += 1
                return dict(self.observe(), matches=0, steps=1, status="success")

        class Library:
            def find(self, key):
                return [dict(op="excavate", target="stone", level=11)]

        result = run_strategy(Stack(), Planner(), "inventory:cobblestone:2", 3, 2, library=Library())
        self.assertEqual((result["status"], result["steps"], result["planner_calls"]), ("success", 3, 2))
        self.assertEqual(result["trace"][-1]["source"], "library")

    def test_spare_tool_budget_uses_leftovers(self):
        from .grounding import spare_tools
        self.assertEqual(spare_tools({"inventory": {"cobblestone": 15}}), 0)
        self.assertEqual(spare_tools({"inventory": {"cobblestone": 6, "birch_log": 1}}), 2)
        self.assertEqual(spare_tools({"inventory": {"stone_pickaxe": 3, "stick": 4, "cobblestone": 8}}), 1)

    def test_horizontal_search_resumes_only_on_new_landings(self):
        class Search:
            ground_recipes = True

            def milestones(self, context):
                return {"milestones": [milestone("diamond")]}

            def strategy(self, context):
                return dict(milestone_index=0, strategy="harvest", target="diamond_ore",
                            reflection="Find visible ore")

            def repair(self, context):
                return {"actions": [dict(op="excavate", target="diamond_ore", level=11)]}

        class Tunnel:
            x = 0

            def observe(self):
                inv = {"iron_pickaxe": 1}
                if self.x == 4:
                    inv["diamond"] = 1
                return dict(inventory=inv, position=dict(x=self.x, y=11, z=0),
                            tools=[dict(name="iron_pickaxe", remaining=80)], dimension="overworld")

            def atomic(self, command):
                if command["op"] == "excavate":
                    self.x += 1
                return dict(self.observe(), steps=1, status="success", matches=0,
                            detail="Extended horizontal tunnel one block")

        report = run_strategy(Tunnel(), Search(), "diamond", 8, 8)
        self.assertEqual((report["status"], report["steps"], report["restarts"]), ("success", 5, 0))
