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
