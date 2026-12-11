"""Verified repair programs indexed by the failed operation and active objective."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .action_protocol import checked_actions


class RepairLibrary:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS skills (context TEXT PRIMARY KEY, actions TEXT NOT NULL)")

    def find(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT actions FROM skills WHERE context=?", (key,)).fetchone()
        return checked_actions(json.loads(row[0])) if row else None

    def remember(self, key, actions):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO skills VALUES (?,?)", (key, json.dumps(checked_actions(actions))))


def repair_key(goal, milestone, state, failure):
    return json.dumps([milestone or goal, state.get("dimension"), failure["strategy"],
                       failure["target"], failure["reason"]], sort_keys=True)


def execute_repair(world, state, actions, remaining, complete, read_hint, verified):
    receipts = []
    used = 0
    hint = None
    for command in checked_actions(actions):
        if state.get("died") or complete(state) or (remaining is not None and used >= remaining):
            break
        hint = read_hint() if read_hint else None
        if hint:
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
