# MinePace

MinePace is a language-model controller for Minecraft Java 1.16.5 survival. Its hierarchical mode proposes observable milestones and selects bounded strategies. The game client verifies outcomes from inventory and game events. The program mode provides a baseline that generates action programs.

## Quick start

Install Python 3.10+, Node.js 22+ with npm, and Java 8 for local worlds. Set the model credential through the process environment as `MINEPACE_API_KEY`. Read the [Minecraft EULA](https://www.minecraft.net/eula) before starting a server.

```sh
python portable.py --local --accept-eula --goal chest --steps 100 --calls 12
```

The launcher installs locked Node dependencies and fetches the Minecraft server from Mojang. It writes logs to `runs/`. On a Java 1.16.5 server you operate, use `--host` and `--port` instead of `--local`. For other compatible model endpoints pass `--model` and `--base-url`. Run `python portable.py --help` for options and see [the portable guide](PORTABLE.md) for details.

## Tests

```sh
python -m unittest discover -s survival -t .
node --test binding/game/craft-plan.test.js
```

New local worlds use Peaceful difficulty. The hierarchical controller checks early survival inventory goals against a resource budget for workbenches, tools, fuel and downstream ingredients. It records both the proposed milestones and the executable route. Known gathering, crafting and smelting steps run locally. The model selects mining strategies and handles unfamiliar routes. Each game command counts toward the step limit, including local operations.

The default hierarchical controller asks the model for a validated program of one to six game commands when a strategy fails. It records the executed prefix only after an observed checkpoint or terminal goal. Matching failures can retrieve that program in later episodes. A cached stick recipe can bind its plank conversion to a new wood species. Empty scans invalidate target-dependent commands. Excavation checks visible faces and dry landings. Two consecutive repairs without additional target units or mining descent trigger a fresh decomposition from the current world state. Four invalid planning responses also trigger a restart. An episode allows two restarts and shares its original step and call budgets throughout.

Pass `--skill-db PATH` to isolate an experiment. The default library is `~/.minepace/skills.sqlite3`. Run `python -m survival.test_repair` to emit the deterministic recovery experiment as JSON.
