"""Survival progression and observation predicates."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Milestone:
    items: tuple[str, ...] = ()
    count: int = 1
    events: tuple[str, ...] = ()
    requires: tuple[tuple[str, ...], ...] = ((),)


MILESTONES = {
    "wood": Milestone(("wood", "*_log", "*_stem", "*_planks")),
    "crafting_table": Milestone(("crafting_table",), events=("crafting_table_available",), requires=(("wood",),)),
    "stone_tools": Milestone(("stone_pickaxe", "iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe"), requires=(("wood", "crafting_table"),)),
    "food": Milestone((
        "bread", "apple", "golden_apple", "carrot", "baked_potato", "cooked_*",
        "beef", "porkchop", "chicken", "mutton", "rabbit", "cod", "salmon",
    )),
    "iron_gear": Milestone(("iron_pickaxe", "diamond_pickaxe", "netherite_pickaxe"), requires=(("stone_tools", "food"),)),
    "diamond_pickaxe": Milestone(("diamond_pickaxe", "netherite_pickaxe"), requires=(("iron_gear", "crafting_table"),)),
    "obsidian": Milestone(("obsidian",), 10, requires=(("diamond_pickaxe",),)),
    "nether": Milestone(events=("nether", "nether_entered"), requires=(("obsidian", "food"), ("nether_portal", "food"))),
    "blaze_rods": Milestone(("blaze_rod",), 6, requires=(("nether", "iron_gear", "food"),)),
    "ender_pearls": Milestone(("ender_pearl",), 12, requires=(("iron_gear", "food"),)),
    "eyes": Milestone(("ender_eye", "eye_of_ender"), 12, requires=(("blaze_rods", "ender_pearls", "crafting_table"),)),
    "return_overworld": Milestone(events=("currently_overworld",), requires=(("eyes",),)),
    "stronghold": Milestone(events=("stronghold", "stronghold_located"), requires=(("eyes", "return_overworld", "food"),)),
    "end": Milestone(events=("end", "end_entered"), requires=(("stronghold", "eyes", "food"), ("end_portal", "food"))),
    "dragon": Milestone(events=("dragon", "dragon_defeated", "ender_dragon_defeated"), requires=(("end", "iron_gear", "food"),)),
}

# These optional routes require prior direct observation of an accessible portal.
CONDITIONS = {
    "nether_portal": ("nether_portal", "nether_portal_available"),
    "end_portal": ("end_portal", "end_portal_active"),
}
