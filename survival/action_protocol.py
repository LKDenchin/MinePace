"""Validate the bounded action program before any command reaches the game."""
import re

FIELDS = {
    "inspect": {}, "retreat": {}, "stair": {}, "probe": {}, "recipes": {"item":"string"},
    "smelt": {"item":"string","fuel":"string","count":"integer"}, "explore": {}, "mine": {}, "interact": {}, "use": {}, "place": {}, "pickup": {},
    "look": {"yaw":"number", "pitch":"number"},
    "move": {"ticks":"integer", "jump":"boolean"},
    "equip": {"item":"string"}, "attack": {"target":"integer"},
    "craft": {"item":"string", "table":"boolean"}, "scan": {"block":"string"},
    "navigate": {"target":"string"}, "dig": {"target":"string"}, "clear": {"target":"string"},
}


REPAIR_FIELDS = {**FIELDS, "excavate": {"target": "string", "level": "integer"}}


def checked_actions(value, schema=FIELDS):
    if not isinstance(value,list) or not 1 <= len(value) <= 6:
        raise ValueError("actions must be a list of one to six objects")
    for index, action in enumerate(value,1):
        op = action.get("op") if isinstance(action,dict) else None
        if not isinstance(op,str) or op not in schema:
            raise ValueError(f"action {index}: unknown op")
        fields = schema[op]
        if set(action) != {"op", *fields}:
            raise ValueError(f"action {index} ({op}): expected fields {', '.join(fields) or 'none'}")
        for name, kind in fields.items():
            arg = action[name]
            if kind == "number":
                bound = 180 if name == "yaw" else 85
                valid = type(arg) in (int,float) and -bound <= arg <= bound
            elif kind == "integer":
                valid = type(arg) is int and (1 <= arg <= 20 if name == "ticks" else 1 <= arg <= 64 if name == "count" else 0 <= arg <= 2147483647)
            elif kind == "boolean":
                valid = type(arg) is bool
            else:
                valid = isinstance(arg,str) and bool(re.fullmatch(r"[a-z0-9_]{1,64}",arg))
            if name == "level":
                valid = type(arg) is int and 5 <= arg <= 250
            if not valid:
                raise ValueError(f"action {index} ({op}): invalid {name}")
    return value
