"""Observable predicates for model-authored local objectives."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Goal:
    kind: str
    target: str
    count: int

    @property
    def label(self):
        return f"{self.kind} {self.target} ×{self.count}"

    @classmethod
    def from_program(cls, program, state):
        spec = program["objective"]
        kind, target = spec["kind"], spec["target"]
        if isinstance(target,str):
            target = target.removeprefix("minecraft:")
        if kind not in ("gain","dimension","discover","depth") or not isinstance(target,str) or not re.fullmatch(
                r"[a-z0-9_]{1,50}", target):
            raise ValueError("objective requires kind gain/dimension/discover and an item, dimension or block name")
        count = spec.get("count", 1)
        if type(count) is not int or not 1 <= count <= 64 or (kind != "gain" and count != 1):
            raise ValueError("invalid objective count")
        if kind == "depth" and (not target.isdecimal() or not 5 <= int(target) <= 255):
            raise ValueError("depth target must be a Y coordinate from 5 to 255")
        goal = cls(kind,target,count)
        if kind == "gain":
            return cls(kind,target,count + goal.progress(state))
        if goal.complete(state):
            raise ValueError("objective is already satisfied")
        return goal

    def progress(self, state):
        if self.kind == "gain":
            inventory = state["inventory"]
            if self.target == "any_log":
                return sum(count for item,count in inventory.items() if item.endswith(("_log","_stem")))
            return inventory.get(self.target,0)
        if self.kind == "depth":
            height = (state.get("position") or {}).get("y")
            return 0 if height is None else 1 if height <= int(self.target) else -height
        if self.kind == "dimension":
            aliases = {"the_nether":"nether", "the_end":"end"}
            current = state.get("dimension")
            return int(aliases.get(current,current) == aliases.get(self.target,self.target))
        targets = state.get("targets") or []
        return int(any(target.get("kind") == self.target or
                       (self.target == "any_log" and target.get("kind","").endswith(("_log","_stem")))
                       for target in targets))

    def complete(self,state):
        return self.progress(state) >= self.count
