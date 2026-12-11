import unittest
from survival.strategy import run_strategy, branch_heading, decision

class World:
    def __init__(self):
        self.ops=[]
        self.inventory={}
    def observe(self):
        return dict(inventory=self.inventory.copy(),position=dict(x=0,y=11,z=0),
                    pickaxeHP=60,tools=[dict(name="iron_pickaxe",remaining=3)])
    def atomic(self,cmd):
        self.ops.append(cmd["op"])
        if cmd["op"]=="gather": self.inventory["oak_log"]=1
        return dict(self.observe(),status="success",steps=1,matches=0)

class Planner:
    def __init__(self,*plans): self.plans=iter(plans)
    def strategy(self,ctx): return dict(next(self.plans),reflection="fixture evidence")

class StrategyTests(unittest.TestCase):
    def test_interrupt_and_switch(self):
        w=World()
        p=Planner(dict(strategy="branch",target="diamond_ore"),dict(strategy="gather",target="any_log"))
        r=run_strategy(w,p,"wood",20,2)
        self.assertEqual((r["status"],r["trace"][0]["exit"],w.ops),("success","tool_reserve",["gather"]))
    def test_local_budget_returns_control(self):
        r=run_strategy(World(),Planner(dict(strategy="survey",budget=2)),"wood",20,1)
        self.assertEqual((r["steps"],r["trace"][0]["exit"],r["status"]),(4,"strategy_budget","call_limit"))
    def test_branch_geometry(self):
        d=decision(dict(strategy="branch",spacing=2,length=2,direction="north",reflection="open rock"))
        self.assertEqual([branch_heading(d,i) for i in range(9)],
                         ["north","north","east","east","west","west","north","north","west"])
    def test_refuse_invalid_budget(self):
        with self.assertRaises(ValueError): decision(dict(strategy="branch",budget=999,reflection="rock"))

    def test_goal_watch_ignores_excess_stone(self):
        from survival.strategy import GoalWatch
        w=GoalWatch({"inventory":{"cobblestone":11}})
        w.observe({"inventory":{"cobblestone":86}},40)
        self.assertTrue(w.overdue(40))
        w.observe({"inventory":{"iron_ore":1}},41)
        self.assertFalse(w.overdue(41))

    def test_planner_recovers_after_network_failure(self):
        class Retry:
            def strategy(self, ctx):
                if not ctx.get("retry"):
                    raise ValueError("Provider request failed (TimeoutError)")
                return dict(strategy="gather",target="any_log",reflection="resume")
        report=run_strategy(World(),Retry(),"wood",20,3)
        self.assertEqual((report["status"], report["planner_calls"]),("success",2))

    def test_milestone_stays_active_until_inventory_confirms(self):
        w = World()
        contexts = []
        def gather(command):
            w.ops.append(command["op"])
            if len(w.ops) >= 2:
                w.inventory["oak_log"] = 2
            if len(w.ops) == 3:
                w.inventory["chest"] = 1
            return dict(w.observe(), status="success", steps=1)
        w.atomic = gather
        class Plan:
            def milestones(self, context):
                return {"milestones":[{"kind":"inventory","target":"any_log","count":2}]}
            def strategy(self, context):
                contexts.append(context["milestone"])
                return dict(milestone_index=context["milestone_index"], strategy="gather", budget=1, target="any_log", reflection="collect")
        report = run_strategy(w, Plan(), "chest", 10, 5)
        self.assertEqual(report["status"], "success")
        self.assertEqual([item["target"] if item else None for item in contexts],
                         ["any_log", "any_log", None])
