"""Verified repair programs indexed by the failed operation and active objective."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .action_protocol import REPAIR_FIELDS, checked_actions


class RepairLibrary:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS skills (context TEXT PRIMARY KEY, actions TEXT NOT NULL)")

    def find(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT actions FROM skills WHERE context=?", (key,)).fetchone()
        return checked_actions(json.loads(row[0]), REPAIR_FIELDS) if row else None

    def remember(self, key, actions):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO skills VALUES (?,?)", (key, json.dumps(checked_actions(actions, REPAIR_FIELDS))))


def repair_key(goal, milestone, state, failure):
    return json.dumps([milestone or goal, state.get("dimension"), failure["strategy"],
                       failure["target"], failure["reason"]], sort_keys=True)


def bind_materials(actions, state, milestone):
    """Specialize a cached plank conversion only when wood is interchangeable."""
    if not actions or not milestone or milestone["target"] != "stick":
        return actions
    logs = [name for name, count in state["inventory"].items() if count and name.endswith("_log")]
    if len(logs) != 1:
        return actions
    planks = logs[0].removesuffix("_log") + "_planks"
    return [dict(cmd, item=planks) if cmd["op"] == "craft" and cmd["item"].endswith("_planks")
            else cmd for cmd in actions]


def valid_target(command, state):
    if command["op"] not in ("navigate", "dig", "clear"):
        return True
    if "targets" not in state:
        return state.get("matches") != 0
    target = command["target"]
    candidate = next((obj for obj in state["targets"] if target in ("nearest", obj["id"])), None)
    if candidate is None:
        return False
    if command["op"] != "dig" or "position" not in state or "position" not in candidate:
        return True
    feet, block = state["position"], candidate["position"]
    # Mirror the client footprint before dispatch, including straddled blocks.
    supporting = (abs(feet["y"] - block["y"] - 1) < 0.2 and
                  all(-0.29 < feet[axis] - block[axis] < 1.29 for axis in ("x", "z")))
    return not supporting


def execute_repair(world, state, actions, remaining, complete, read_hint, verified):
    receipts = []
    used = 0
    hint = None
    for command in checked_actions(actions, REPAIR_FIELDS):
        if state.get("died") or complete(state) or (remaining is not None and used >= remaining):
            break
        hint = read_hint() if read_hint else None
        if hint:
            break
        if not valid_target(command, state):
            break
        result = world.atomic(command)
        used += result["steps"]
        state = result if "inventory" in result else world.observe()
        receipts.append({"op": command["op"], "status": result["status"], "detail": result.get("detail", "")})
        if command["op"] == "place" and result["status"] == "success":
            detail = result.get("detail", "")
            if detail.startswith("Placed "):
                verified.add("place:" + detail[7:])
        if result["status"] != "success":
            break
    return state, used, receipts, hint
