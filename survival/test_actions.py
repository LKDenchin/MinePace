import unittest
from .actions import _mining_action, run_actions


class StaticWorld:
    def __init__(self):
        self.executed = []

    def observe(self):
        return {"inventory": {}, "position": {"x": 0, "y": 64, "z": 0},
                "dimension": "overworld", "crosshair": None}

    def atomic(self, action):
        self.executed.append(action)
        return {"status": "failed", "steps": 1, "detail": "No mineable block",
                **self.observe()}


class Planner:
    def __init__(self, response):
        self.response = response

    def program(self, context):
        if context["need_search"] and "search" not in self.response:
            return {**self.response, "search":{"options":[
                {"place":"local","method":"retry","tradeoff":"fixture has no available alternative"}],"choice":0}}
        return self.response


class ActionRecoveryTests(unittest.TestCase):
    def test_unlimited_run_stops_after_consecutive_bad_programs(self):
        world = StaticWorld()
        report = run_actions(world, Planner({}), "wood", None, None)
        self.assertEqual(report["status"], "invalid_program_stall")
        self.assertEqual(report["planner_calls"], 3)
        self.assertEqual(world.executed, [])

    def test_replays_until_inventory_delta_without_model_calls(self):
        world = StaticWorld()
        def collect(action):
            world.executed.append(action)
            return {"status":"success","steps":1,**world.observe(),
                    "inventory":{"oak_log":len(world.executed)}}
        world.atomic = collect
        planner = Planner({"objective":{"kind":"gain","target":"any_log","count":3},
                           "actions":[{"op":"pickup"}]})
        report = run_actions(world, planner, "never", None, 1)
        self.assertEqual(report["planner_calls"],1)
        self.assertEqual(report["inventory"]["oak_log"],3)
        self.assertEqual(report["trace"][0]["result"]["status"],"achieved")

    def test_empty_scan_supplies_route_and_requests_search_alternatives(self):
        world = StaticWorld()
        def scan(action):
            return {**world.observe(), "status":"success", "steps":1,
                    "detail":"Observed 0 matching targets"}
        world.atomic = scan
        contexts = []
        class RoutePlanner:
            def program(self, context):
                contexts.append(context)
                result = dict(objective={"kind":"gain","target":"cobblestone"},
                              actions=[{"op":"scan","block":"stone"}])
                if context["need_route"]:
                    result["route"] = [
                        {"kind":"inventory","target":"cobblestone","count":1},
                        {"kind":"event","target":"nether_entered","count":1},
                        {"kind":"event","target":"end_entered","count":1},
                        {"kind":"event","target":"dragon_defeated","count":1},
                    ]
                else:
                    result["search"] = {"options":[
                        {"place":"cliff","method":"follow slope","tradeoff":"open exposure"},
                        {"place":"ground","method":"dig staircase","tradeoff":"more work"}],
                        "choice":0}
                return result
        result = run_actions(world, RoutePlanner(), "dragon", None, 2)
        self.assertTrue(contexts[0]["need_route"])
        self.assertTrue(contexts[1]["need_search"])
        self.assertEqual(contexts[1]["stage"]["target"],"cobblestone")
        self.assertEqual(next(row["search"]["choice"] for row in result["trace"] if "search" in row),0)

    def test_recovery_keeps_world_failure_after_invalid_model_output(self):
        world = StaticWorld()
        contexts, updates = [], []
        class RepairPlanner:
            def program(self, context):
                contexts.append(context)
                if len(contexts) == 2:
                    return {}
                return {"objective":{"kind":"gain","target":"any_log","count":1},
                        "actions":[{"op":"mine"}],
                        "search":{"options":[{"place":"shore","method":"walk inland",
                                              "tradeoff":"uses time"}],"choice":0}}
        report = run_actions(world, RepairPlanner(), "wood", None, 3, on_update=updates.append)
        self.assertEqual(contexts[2]["previous_result"]["status"], "replan")
        self.assertIn("No mineable block", contexts[2]["previous_result"]["recent_failures"])
        self.assertTrue(contexts[2]["protocol_error"])
        self.assertEqual(updates[-1]["phase"], "finished")
        self.assertEqual(updates[-1]["terminal"], report["status"])

    def test_rejects_bad_argument_before_game_dispatch(self):
        world = StaticWorld()
        planner = Planner({"objective":{"kind":"gain","target":"any_log","count":1},
                           "actions":[{"op":"move","ticks":True,"jump":False}]})
        report = run_actions(world, planner, "wood", None, 1)
        self.assertIn("invalid ticks",report["trace"][0]["result"]["detail"])
        self.assertEqual(world.executed, [])

    def test_empty_scan_explores_and_rescans_in_one_model_call(self):
        world = StaticWorld()
        def act(action):
            world.executed.append(action["op"])
            moved = "explore" in world.executed
            state = world.observe()
            if moved:
                state["position"]["x"] = 4
            if action["op"] == "scan":
                state.update(matches=int(moved), targets=[{"kind":"oak_log"}] if moved else [])
            return dict(status="success",steps=1,**state)
        world.atomic = act
        planner = Planner({"objective":{"kind":"discover","target":"any_log","count":1},
                           "actions":[{"op":"scan","block":"any_log"}]})
        result = run_actions(world,planner,"wood",None,1)
        self.assertEqual(world.executed,["scan","explore","scan"])
        self.assertEqual(result["planner_calls"],1)
        self.assertEqual(result["trace"][0]["result"]["status"],"achieved")

    def test_operator_interrupts_batch_and_reaches_next_request(self):
        world = StaticWorld()
        contexts = []
        delivered = False
        def hint():
            nonlocal delivered
            if world.executed and not delivered:
                delivered = True
                return "Reach the shore first"
        def act(action):
            world.executed.append(action["op"])
            return {"status":"success","steps":1,**world.observe()}
        world.atomic = act
        class InteractivePlanner:
            def program(self, context):
                contexts.append(context)
                actions = [{"op":"inspect"},{"op":"mine"}] if len(contexts)==1 else [{"op":"inspect"}]
                return {"objective":{"kind":"gain","target":"any_log","count":1},"actions":actions}
        result = run_actions(world,InteractivePlanner(),"wood",None,2,read_hint=hint)
        self.assertEqual(contexts[1]["operator_instruction"],"Reach the shore first")
        self.assertEqual(result["trace"][0]["result"]["status"],"operator_replan")
        self.assertNotIn("mine",world.executed)

    def test_diamond_route_uses_inventory_terminal_and_depth_objective(self):
        from .actions import _route
        from .objectives import Goal
        world = StaticWorld()
        stages = [{"kind":"inventory","target":item,"count":1}
                  for item in ("any_log","stone_pickaxe","iron_pickaxe","diamond")]
        self.assertEqual(_route(stages,"diamond")[-1],
                         {"kind":"inventory","target":"diamond","count":1})
        goal = Goal.from_program({"objective":{"kind":"depth","target":"11"}},world.observe())
        self.assertFalse(goal.complete(world.observe()))
        self.assertTrue(goal.complete({"position":{"y":11}}))

    def test_recipe_checkpoint_dispatch_is_generic(self):
        world = StaticWorld()
        items = {"oak_planks": 6}
        world.observe = lambda: {"inventory":dict(items)}
        def atomic(action):
            world.executed.append(action["op"])
            result = dict(status="success", steps=1)
            if action["op"] == "recipes":
                if action["item"] == "chest":
                    result.update(result="chest",requiresTable=True)
                else:
                    result.update(recipeUnavailable=True)
            if action["op"] == "craft":
                self.assertEqual(action["item"],"chest")
                self.assertTrue(action["table"])
                items["chest"] = 1
            return dict(result,inventory=dict(items))
        world.atomic = atomic
        planner = Planner(dict(route=[
            {"kind":"inventory","target":"chest","count":1},
            {"kind":"inventory","target":"torch","count":1},
            {"kind":"event","target":"nether_entered","count":1},
            {"kind":"event","target":"dragon_defeated","count":1}],
            objective={"kind":"gain","target":"chest","count":1},actions=[{"op":"inspect"}]))
        report = run_actions(world,planner,"dragon",None,1)
        self.assertEqual(report["planner_calls"],1)
        self.assertIn("craft",world.executed)
        self.assertEqual(report["stages_completed"],1)
        self.assertTrue(any(row.get("source")=="recipe_checkpoint" for row in report["trace"]))

    def test_same_failed_action_is_not_replayed_in_same_state(self):
        world = StaticWorld()
        planner = Planner({"objective":{"kind":"gain","target":"any_log","count":1},"actions":[{"op":"mine"}]})
        report = run_actions(world, planner, "wood", None, None)
        self.assertEqual(report["status"], "no_progress_stall")
        self.assertEqual(world.executed, [{"op":"mine"}] * 8)


class MiningCheckpointTests(unittest.TestCase):
    def test_excavation_requires_the_relevant_tool_and_stays_above_danger_floor(self):
        def action(target, tool, **overrides):
            state = {"dimension": "overworld", "inventory": {tool: 1}, **overrides}
            return _mining_action(target, 3, state)

        self.assertEqual(action("cobblestone", "wooden_pickaxe")["target"], "stone")
        self.assertIsNone(action("iron_ore", "wooden_pickaxe"))
        self.assertEqual(action("iron_ore", "stone_pickaxe")["target"], "iron_ore")
        self.assertIsNone(action("diamond", "stone_pickaxe"))
        self.assertEqual(action("diamond", "iron_pickaxe"),
                         {"op": "excavate", "target": "diamond_ore", "level": 11})
        self.assertIsNone(action("diamond", "iron_pickaxe", inWater=True))

    def test_smelting_uses_remaining_count_and_can_resume_after_loading_input(self):
        state = {"dimension": "overworld", "inventory": {"iron_ingot": 2, "spruce_planks": 3}}
        self.assertEqual(_mining_action("iron_ingot", 3, state),
                         {"op": "smelt", "item": "iron_ore", "fuel": "spruce_planks", "count": 1})

    def test_diamond_route_passes_the_next_recipe_to_furnace(self):
        world = StaticWorld()
        counts = {"oak_log": 7, "crafting_table": 1, "wooden_pickaxe": 1,
                  "cobblestone": 8, "stone_pickaxe": 1, "stick": 2,
                  "iron_ore": 3, "furnace": 1, "coal": 1}
        world.observe = lambda: {"inventory":dict(counts), "dimension":"overworld"}

        def atomic(action):
            world.executed.append(action)
            meta = {}
            if action["op"] == "recipes":
                if action["item"] == "iron_pickaxe":
                    meta.update(result="iron_pickaxe", requiresTable=True)
                else:
                    meta["recipeUnavailable"] = True
            elif action["op"] == "smelt":
                counts["iron_ingot"] = 3
            elif action["op"] == "craft":
                counts["iron_pickaxe"] = 1
            elif action["op"] == "excavate":
                counts["diamond"] = 1
            return {**world.observe(), "status":"success", "steps":1, **meta}

        world.atomic = atomic
        result = run_actions(world, Planner({}), "diamond", 12, 0)
        self.assertEqual(result["status"], "success")
        smelt = next(action for action in world.executed if action["op"] == "smelt")
        self.assertEqual(smelt["reserve"], {"item":"iron_pickaxe", "count":1})
        self.assertEqual(smelt["credit"], {"item":"iron_ingot", "count":3})
