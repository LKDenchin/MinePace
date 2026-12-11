"""Exercise the line protocol and client lifecycle without a game server."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .world import SurvivalWorld


BRIDGE = """
const readline = require('node:readline');
const emit = value => console.log(JSON.stringify(value));
const [host, port, username] = process.argv.slice(2);
const inventory = {};
emit({event: 'ready'});
readline.createInterface({input: process.stdin}).on('line', line => {
  const request = JSON.parse(line);
  if (request.op === 'observe') {
    emit({inventory, events: [], dimension: 'overworld', endpoint: [host, port, username]});
  } else if (request.skill === 'wood' && request.goal === 'wood') {
    inventory.oak_log = 1;
    emit({status: 'success', steps: 1});
  } else {
    emit({status: 'unsupported', steps: 1});
  }
});
"""


class WorldContractTests(unittest.TestCase):
    def test_endpoint_observation_action_and_close(self):
        with TemporaryDirectory() as directory:
            game = Path(directory)
            (game / "survival.js").write_text(BRIDGE, encoding="utf-8")
            with patch("survival.world.GAME", game):
                world = SurvivalWorld("localhost", 25566, "Contract")
            try:
                initial = world.observe()
                self.assertEqual(initial["endpoint"], ["localhost", "25566", "Contract"])
                self.assertEqual(initial["inventory"], {})
                self.assertEqual(world.execute("wood", "wood"), {"status": "success", "steps": 1})
                self.assertEqual(world.observe()["inventory"], {"oak_log": 1})
                self.assertEqual(world.execute("bogus", "wood")["status"], "unsupported")
            finally:
                world.close()
            world.close()
            with self.assertRaisesRegex(RuntimeError, "closed"):
                world.observe()
