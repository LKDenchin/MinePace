"""Resource accounting for early survival. Leave unfamiliar recipes to the planner."""
from math import ceil

# Direct inputs, in inventory units. The client resolves intermediate crafting
# from the game registry, including temporary workbenches and leftover sticks.
RECIPES = {
    "stick": {"planks": 2},
    "crafting_table": {"planks": 4},
    "chest": {"planks": 8},
    "furnace": {"cobblestone": 8},
    "shield": {"planks": 6, "iron_ingot": 1},
    "bucket": {"iron_ingot": 3},
    "torch": {"stick": 1, "fuel": 1},
    "lever": {"stick": 1, "cobblestone": 1},
    "ladder": {"stick": 7},
    "bowl": {"planks": 3},
}
for tier, material in (("wooden", "planks"), ("stone", "cobblestone"), ("iron", "iron_ingot")):
    for tool, units in (("pickaxe", 3), ("shovel", 1), ("axe", 3), ("hoe", 2)):
        RECIPES[tier + "_" + tool] = {material: units, "stick": 2}

DROPS = {"cobblestone": "stone", "diamond": "diamond_ore", "iron_ore": "iron_ore",
         "coal": "coal_ore"}
PICKS = ("wooden_pickaxe", "stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe")


def milestone(target, count=1):
    return {"kind": "inventory", "target": target, "count": count}


def resource_plan(goal, state, proposal):
    """Prune unrelated dependencies and reserve consumables across tool tiers."""
    if goal.startswith("inventory:") and goal.endswith(":1"):
        goal = goal.split(":")[1]
    stock = state["inventory"]
    if goal.endswith("_planks") and goal.removesuffix("_planks") in (
            "oak", "birch", "spruce", "dark_oak", "jungle", "acacia"):
        return [milestone(goal.removesuffix("_planks") + "_log"), milestone(goal)]
    if goal not in RECIPES and goal not in DROPS and goal not in ("iron_ingot", "charcoal"):
        return proposal

    logs = sum(n for k, n in stock.items() if k.endswith(("_log", "_stem")))
    planks = sum(n for k, n in stock.items() if k.endswith("_planks"))
    fuel = stock.get("coal", 0) + stock.get("charcoal", 0)
    available = dict(stock, planks=planks, fuel=fuel)
    recipe = RECIPES.get(goal, {goal: 1})
    if all(available.get(k, 0) >= n for k, n in recipe.items()):
        return [milestone(goal)]

    tier = max((i for i, name in enumerate(PICKS) if stock.get(name)), default=-1)
    required_tier = {"diamond": 2, "iron_ore": 1, "coal": 0, "cobblestone": 0}
    if goal in required_tier and tier >= required_tier[goal]:
        return [milestone(goal)]
    need_iron_pick = goal == "diamond" and tier < 2
    ingots = recipe.get("iron_ingot", 0) + 3 * need_iron_pick
    to_smelt = max(0, ingots - stock.get("iron_ingot", 0))
    charcoal = goal == "charcoal" or (goal == "torch" and not fuel)
    if goal == "torch" and not fuel and tier >= 0 and any(
            entry["target"] in ("coal", "coal_ore") for entry in proposal):
        charcoal = False
    furnace = bool(charcoal or to_smelt) and not (stock.get("furnace") or state.get("furnaceWorking"))
    ore = max(0, to_smelt - stock.get("iron_ore", 0))
    need_stone_pick = tier < 1 and (ore > 0 or goal == "iron_ore")
    cobble = recipe.get("cobblestone", 0) + 8 * furnace + 3 * need_stone_pick
    mining = cobble > stock.get("cobblestone", 0) or goal == "coal"
    need_wood_pick = tier < 0 and mining
    sticks = recipe.get("stick", 0) + 2 * (need_wood_pick + need_stone_pick + need_iron_pick)
    boards = recipe.get("planks", 0) + 3 * need_wood_pick
    boards += 2 * ceil(max(0, sticks - stock.get("stick", 0)) / 4)
    if "crafting_table_available" not in state.get("events", ()):
        needs_table = goal in RECIPES and goal not in ("stick", "crafting_table", "torch", "lever")
        tables = int(needs_table or furnace or need_wood_pick or need_stone_pick or need_iron_pick)
        if need_wood_pick and (furnace or goal in RECIPES or need_stone_pick):
            tables += 1  # A second workbench may be needed below the surface.
        if ore and need_stone_pick and furnace:
            tables += 1  # Smelting can require another station at the ore vein.
        boards += 4 * max(0, tables - stock.get("crafting_table", 0))
    if not fuel and (to_smelt or charcoal):
        boards += ceil((to_smelt + int(charcoal)) / 1.5)
    wood = int(charcoal) + ceil(max(0, boards - planks) / 4)

    plan = []
    def require(name, count=1):
        if count > available.get(name, 0):
            plan.append(milestone(name, count))

    if wood > logs:
        plan.append(milestone("any_log", wood))
    if need_wood_pick:
        require("wooden_pickaxe")
    if need_stone_pick:
        require("cobblestone", 3)
        require("stone_pickaxe")
    if ore:
        require("iron_ore", to_smelt)
    if furnace:
        # Excavation for iron can supply the furnace stone. Check stock again
        # after the stone pickaxe has consumed its three blocks.
        plan.append(milestone("cobblestone", 8))
        require("furnace")
    elif not need_stone_pick:
        require("cobblestone", cobble)
    if to_smelt:
        require("iron_ingot", ingots)
    if need_iron_pick:
        require("iron_pickaxe")
    if charcoal:
        require("charcoal")
    elif goal == "torch" and not fuel:
        require("coal")
    if not plan or plan[-1]["target"] != goal:
        plan.append(milestone(goal))
    return plan


def bind_strategy(choice, item, state):
    """Bind a proposal to the required source block or inventory operation."""
    if not item or item["kind"] != "inventory":
        return choice
    stock = state["inventory"]
    target = item["target"]
    result = choice.copy()
    if target == "any_log" or target.endswith("_log"):
        held = sum(n for k, n in stock.items() if k.endswith(("_log", "_stem"))) if target == "any_log" else stock.get(target, 0)
        result.update(strategy="gather", target=target, count=max(1, item["count"] - held), budget=12, seconds=120)
    elif target in RECIPES or target.endswith("_planks"):
        result.update(strategy="craft", target=target)
    elif target in DROPS:
        if target == "diamond":
            result.update(strategy="harvest", target="diamond_ore", budget=4)
        elif target == "iron_ore" and choice["strategy"] == "cave" and state.get("position", {}).get("y", 0) > 60:
            result.update(target="iron_ore", budget=1)
        else:
            level = 32 if target == "iron_ore" else 11
            result.update(strategy="harvest", target=DROPS[target], budget=8, level=level,
                          excavate_visible=True)
    elif target in ("charcoal", "iron_ingot"):
        logs = [k for k in stock if k.endswith("_log")]
        if target == "charcoal" and not logs:
            result.update(strategy="gather", target="any_log", count=1)
            return result
        source = "iron_ore" if target == "iron_ingot" else max(logs, key=stock.get)
        fuel = next((k for k in ("coal", "charcoal", *stock) if stock.get(k) and
                     (k in ("coal", "charcoal") or k.endswith("_planks"))), None)
        if not fuel and logs:
            log = max(logs, key=stock.get)
            result.update(strategy="craft", target=log.removesuffix("_log") + "_planks")
        elif fuel:
            remaining = max(1, item["count"] - stock.get(target, 0))
            result.update(strategy="smelt", target=source, output=target, fuel=fuel, count=min(remaining, 2))
    return result

def spare_tools(state):
    """Use leftover material while a freshly used workbench is within reach."""
    stock = state["inventory"]
    planks = sum(n for k, n in stock.items() if k.endswith("_planks"))
    logs = sum(n for k, n in stock.items() if k.endswith(("_log", "_stem")))
    sticks = stock.get("stick", 0) + 4 * ((planks + 4 * logs) // 2)
    held = stock.get("stone_pickaxe", 0)
    return min(max(0, 4 - held), stock.get("cobblestone", 0) // 3, sticks // 2)
