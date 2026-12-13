"""Single-backbone milestone selection using an OpenAI-compatible endpoint."""
import json
import os
import time
from urllib.error import HTTPError
from http.client import IncompleteRead
from urllib.request import Request, urlopen

from .action_protocol import FIELDS, REPAIR_FIELDS


class MilestonePlanner:
    ground_recipes = True

    def __init__(self, model, base_url, timeout=None):
        if not model:
            raise ValueError("a fixed model identifier is required")
        self.model = model
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        # Thinking responses can run past a minute; a short socket timeout used
        # to abort the whole episode mid-call.
        self.timeout = float(os.getenv("MINEPACE_TIMEOUT", timeout or 120))
        self.requests = []
        configured = os.getenv("MINEPACE_THINKING", "auto")
        if configured not in ("auto", "enabled", "disabled"):
            raise ValueError("MINEPACE_THINKING must be auto, enabled or disabled")
        self.thinking = ("enabled" if model.startswith("deepseek") else None) if configured == "auto" else configured

    def choose(self, context):
        options = context["candidates"]
        if not options:
            raise ValueError("empty milestone frontier")
        prompt = dict(context, candidates=dict(enumerate(options)))
        choice = self._request(
            "Choose one available Minecraft milestone for the goal. Reply with a JSON object containing only integer index.",
            prompt, 64,
        )["index"]
        if type(choice) is not int or not 0 <= choice < len(options):
            raise ValueError("model choice outside milestone frontier")
        return options[choice]

    def plan(self, context):
        """Write the whole route from spawn to the dragon in one call.

        The model owns the plan: stage order, checkpoints, counts, the
        capability for each stage and its parameters. The engine only checks
        the schema, so this is where all game decisions are made.
        """
        from .skills import CAPABILITY_SIGNATURES

        catalog = "\n".join(
            f"- {name}{sorted(signature)}" for name, signature in sorted(CAPABILITY_SIGNATURES.items()))
        instructions = (
            "Plan one complete Minecraft Java 1.16.5 survival run from spawn to the Ender Dragon. "
            'Return one JSON object {"route": [...]} and nothing else, with 6 to 24 ordered stages. '
            "Each stage: {\"title\": <short label>, \"kind\": \"inventory\"|\"event\", "
            "\"target\": <item id or event>, \"count\": <1..64>, \"skill\": <capability>, "
            "\"args\": {<parameters of that capability>}, "
            "\"alternatives\": [{\"skill\": ..., \"args\": {...}}], "
            "\"optional\": <bool>, \"note\": <one sentence>}. "
            "Decide yourself which tools and materials to gather or craft, in which order, and "
            "how many; every count you need goes into args and the checkpoint count. "
            "Capabilities (name[parameters]):\n" + catalog + "\n"
            "Events: nether_entered, stronghold, end_entered, dragon_defeated. "
            "Use any_log for generic logs. The checkpoint must be observable in the inventory "
            "or as an event, and every stage's count must fit the capability parameters. "
            "Reply with JSON only."
        )
        decision = self._request(instructions, context, 4096, thinking="disabled")
        route = decision.get("route") if isinstance(decision, dict) else None
        if not isinstance(route, list):
            raise ValueError("planner returned no route list")
        return route

    def recover(self, context):
        """Pick one capability (and its arguments) when a planned stage has stalled.

        Recovery is the only point where the plan-driven agent spends model
        tokens during execution, so the call stays small and does not use
        reasoning output.
        """
        instructions = (
            "A Minecraft survival stage from a fixed plan has stalled. "
            "Choose one capability from capabilities and the arguments that are most likely to "
            "unblock it. Prefer a different method than the one that just failed. "
            'Reply with one JSON object: {"skill": "<name>", "args": {<its parameters>}, '
            '"reason": "<one short sentence>"}.'
        )
        decision = self._request(instructions, context, 512, thinking="disabled")
        if not isinstance(decision, dict):
            raise ValueError("recovery response is not an object")
        return decision

    def program(self, context):
        # Reasoning tokens count against max_tokens, so a 2048 cap was consumed
        # by reasoning alone and truncated the JSON answer. Give thinking runs
        # the full output window; direct runs stay on the short budgets.
        limit = 8192 if self.thinking == "enabled" else (
            1024 if context.get("need_route") or context.get("need_search") else 384)
        route_instruction = ""
        if context.get("protocol_error"):
            route_instruction += (
                'Fix the exact protocol_error and keep the previous game result in mind. '
                'Use one or two actions and short fields. Objective example: '
                '{"kind":"discover","target":"any_log","count":1}. '
                'Do not invent objective kinds, item descriptions, or action parameters. ')
        if context.get("goal") == "diamond":
            route_instruction += (
                'Minecraft Java 1.16.5: plan checkpoints for logs, crafting, wooden pickaxe, '
                'cobblestone and stone pickaxe, furnace and fuel, iron ore and three iron ingots, '
                'iron pickaxe, and verified diamond pickup. Use safe stair excavation to expose '
                'stone, then iron ore. The runtime handles routine excavation and switches to horizontal '
                'mining at feet Y=11. On a reported obstruction, use an observed safe branch, reposition '
                'to dry ground, resupply tools or fuel, or return to a workstation as the failure requires. '
                'Advance the provided stage, returning the objective and actions unless asked for recovery. ')
        elif context.get("need_route"):
            route_instruction += (
                'Also return route: 4 to 18 ordered checkpoints from spawn to dragon. '
                'Each is {kind:"inventory"|"event",target:"minecraft identifier",count:integer}. '
                'Include wood, stone tools, iron gear, Nether access, blaze rods, pearls, eyes, stronghold, End and dragon. '
                'Available durable events: nether_entered, stronghold, end_entered, dragon_defeated. '
                'Use inventory item checkpoints where appropriate. Prefer any_log over species-specific wood for fungible recipes. '
                'End with {kind:"event",target:"dragon_defeated",count:1}. ')
        if context.get("need_search"):
            route_instruction += (
                'The previous local program stalled. Use its failure receipts and current observations. '
                'Return search:{options:[{place,method,tradeoff},...],choice:index}. '
                'Consider up to three distinct feasible approaches. If only one fits the evidence, '
                'explain its constraints in tradeoff. Depending on the failure, change location, '
                'target, required resources, or interaction method. Give actions for the option you choose. ')
        return self._request(
            route_instruction + 'Play Minecraft by committing to one small, observable objective per request. '
            'Reply JSON with objective {kind,target,count} and actions (one to six). '
            'Kinds: gain (increase inventory count, including any_log), dimension (enter target dimension), '
            'discover (see target block via scan), depth (feet Y at or below numeric string target). Use count 1 outside gain. '
            'Actions are replayed locally until the objective is verified or the program stalls. '
            'Work toward the current checkpoint or a necessary prerequisite. '
            'Choose inventory goals such as gain any_log count 3, then gain oak_planks count 4. '
            'After a failed objective change strategy using previous_result. '
            'When operator_instruction is present, use it to correct the current local plan. '
            'Use available inventory and craftable items before searching for substitutes. '
            'Craft can resolve registry prerequisites with existing materials. If craft reports missing ingredients, '
            'gather the reported materials before retrying. Prefer dig with a scanned target ID after navigate '
            'so the target is revalidated before breaking. If reach fails, use another scanned target or explore. '
            'Wood species are interchangeable for general tools: use any_log and the planks you already have. '
            'When a route stalls, move to a new position, choose a different target, or clear a specific obstruction. ' 
            'Actions: {"op":"look","yaw":relative degrees -180..180,"pitch":absolute degrees -85..85 (positive looks down)}; '
            '{"op":"move","ticks":1..20,"jump":true or false} (auto-detects steps and dry sprint); {"op":"stair"} cuts one verified downward stair along current heading; {"op":"inspect"}; {"op":"retreat"} follows the remembered excavation route back toward its entry; {"op":"explore"} advances into new terrain; '
            '{"op":"mine"} mines the block now under the crosshair; '
            '{"op":"attack","target":visible entity id}; '
            '{"op":"equip","item":inventory name}; {"op":"use"}; '
            '{"op":"craft","item":recipe name,"table":true or false}; '
            '{"op":"interact"} uses the block under the crosshair; {"op":"place"} places the held block on the aimed face; '
            '{"op":"scan","block":"any_log"} discovers visible targets (or use an exact block name); '
            '{"op":"navigate","target":block ID from scan or "nearest"}; '
            '{"op":"dig","target":block ID or "nearest"}; '
            '{"op":"clear","target":observed block ID or "nearest"} removes one obstruction on the way; ' 
            '{"op":"pickup"} collects a nearby visible drop; {"op":"probe"} reports blocks below; '
            '{"op":"recipes","item":recipe name} checks requirements; '
            '{"op":"smelt","item":input,"fuel":fuel item,"count":1..64} operates a furnace. ' 
            'For wood, try scan(any_log), navigate(nearest), dig(nearest), pickup. '
            'If inWater, prioritize explore toward shore before terrain excavation. '
            'To collect cobblestone, scan for stone, the source block. From stable dry ground, '
            'use stair for controlled excavation when stone is not exposed, and scan again after descent. '
            'Do not repeatedly mine the block supporting your feet. If missing wood underground, retreat toward the entry before scanning. '
            'Collect wood and establish tools before pursuing distant progression. ' 
            "Use inspect to refresh your observations. Change strategy when blocked.",
            context, limit, action_schema=os.getenv("MINEPACE_ACTION_SCHEMA") == "1" ,
        )

    def milestones(self, context):
        return self._request(
            'Decompose the Minecraft Java 1.16.5 objective. This call only plans milestones. '
            'Return JSON {"milestones":[{"kind":"inventory","target":"any_log","count":5}, ...]}. '
            'Each milestone is an observable inventory quantity, dimension, event or placement. '
            'Use kind inventory, dimension, event or place; for non-inventory use count 1. '
            'Order prerequisites before consuming them and use current inventory. The controller '
            'appends the final goal. For Nether access consider either finding usable portal blocks '
            'or gathering obsidian with suitable tools, obtaining ignition and activating a portal. '
            'The execution tools support placing and lighting a frame from obsidian and flint and steel. '
            'Return at most 24 milestones. Do not choose individual actions.',
            context, 1800, thinking="disabled", response_timeout=min(self.timeout,45), attempts=1)

    def repair(self, context):
        schema = REPAIR_FIELDS
        active = context.get("milestone") or {}
        source = context.get("failure", {}).get("target")
        if (active.get("target") in ("cobblestone", "iron_ore", "coal", "diamond")
                and source in ("stone", "iron_ore", "coal_ore", "diamond_ore")
                and context["failure"]["reason"] in ("target_absent", "blocked", "no_local_progress")
                and context["state"].get("tools")):
            schema = {name: REPAIR_FIELDS[name] for name in ("excavate", "retreat", "explore")}
            last = context["failure"].get("last_repair", context["failure"].get("detail", ""))
            if source in ("diamond_ore", "iron_ore") and any(
                    word in last for word in ("No safe", "stable dry", "obstructed", "arrival")):
                hint = "Retreat to a dry landing and explore for a different face before resuming excavation."
            elif "Pickup has not been observed" in last and source == "stone":
                schema = {"stair": REPAIR_FIELDS["stair"], "explore": REPAIR_FIELDS["explore"]}
                hint = "Use safe stair steps to break and collect stone while moving into the opened cells."
            elif any(phrase in last for phrase in ("No safe", "stable dry", "obstructed", "arrival")):
                hint = "Change sites with explore first. Then retry excavation from stable dry ground."
            else:
                hint = ("Choose a short sequence of excavate commands targeting " + source +
                        ". Each checks reachable faces before tunneling. Stop on completion.")
            context = dict(context, mining_hint=hint)
        return self._request(
            'Write a bounded Minecraft repair script for the active milestone. Use the '
            'failure detail, inventory and visible terrain. Return JSON {"actions":[...]} '
            'with one to six commands from the supplied action schema. Each command has '
            'an op and its required fields. Never address a target after an empty scan. '
            'When mining with a suitable pickaxe and no viable target, use up to six consecutive '
            'excavate actions. Each gathers a reachable matching block or cuts one safe stair '
            'towards level, then a horizontal tunnel. For cobblestone use target stone and level 11. '
            'For iron use iron_ore and level 32. For diamond use diamond_ore and level 11. '
            'Do not dig the supporting block. '
            'For logs and recipes check the actual wood species. Change approach after a stalled script.',
            dict(context, action_schema=schema), 1000, attempts=1)

    def strategy(self, context):
        return self._request(
            'Control Minecraft Java 1.16.5. Work only on the current milestone or its necessary prerequisites. Choose one bounded strategy from menu based on '
            'observations, cost and previous returns. Echo milestone_index exactly. State the direct '
            'link from this action to the active milestone in reflection. Do not work on later milestones. '
            'If a prerequisite is missing, choose a short action to obtain it. '
            'Output JSON with milestone_index, strategy, target, budget '
            '(integer iterations 1..80), seconds (1..240), reflection (short evidence for choice). '
            'Optional direction north/east/south/west, spacing 2..8, length 1..12, level 5..250, '
            'reserve_hp 1..32, count 1..64 (gather quantity), fuel and output. Seek visible ore or cave entrances when useful. '
            'Branch at diamond height near 11. Evaluate tool durability before mining. '
            'When recovery is present, reassess the main goal and choose a different feasible strategy, target or region. '
            'Choose prerequisites yourself. Never try to create a resource from its storage block '
            'unless the block exists in inventory. For gather use any_log; for specific ores use harvest. '
            'Use a new strategy or parameters following repeated unproductive attempts.',
            context, 900, thinking="disabled" if context.get("retry") else None,
            response_timeout=min(self.timeout, 45), attempts=1)

    def _request(self, system, prompt, max_tokens, action_schema=False, thinking=None, response_timeout=None, attempts=2):
        payload = dict(model=self.model, temperature=0, max_tokens=max_tokens,
                       messages=[{"role":"system","content":system},
                                 {"role":"user","content":json.dumps(prompt,ensure_ascii=False)}],
                       response_format={"type":"json_object"})
        if action_schema:
            options = []
            for op, fields in FIELDS.items():
                properties = {"op":{"const":op}, **{name:{"type":kind}
                                                    for name,kind in fields.items()}}
                options.append({"type":"object","properties":properties,
                                "required":list(properties),"additionalProperties":False})
            payload["response_format"]["schema"] = {
                "type":"object","properties":{
                    "objective":{"type":"object","properties":{
                        "kind":{"enum":["gain","dimension","discover","depth"]},
                        "target":{"type":"string"}, "count":{"type":"integer"}},
                        "required":["kind","target","count"],"additionalProperties":False},
                    "actions":{"type":"array","minItems":1,"maxItems":6,"items":{"anyOf":options}},
                },
                "required":["objective","actions"],"additionalProperties":False,
            }
            schema = payload["response_format"]["schema"]
            if prompt.get("need_route"):
                schema["properties"]["route"] = {"type":"array","minItems":4,"maxItems":18,"items":{
                    "type":"object","properties":{"kind":{"enum":["inventory","event"]},
                        "target":{"type":"string"},"count":{"type":"integer"}},
                    "required":["kind","target","count"],"additionalProperties":False}}
                schema["required"].append("route")
            if prompt.get("need_search"):
                schema["properties"]["search"] = {"type":"object","properties":{
                    "options":{"type":"array","minItems":1,"maxItems":3,"items":{
                        "type":"object","properties":{key:{"type":"string"} for key in ("place","method","tradeoff")},
                        "required":["place","method","tradeoff"],"additionalProperties":False}},
                    "choice":{"type":"integer"}},
                    "required":["options","choice"],"additionalProperties":False}
                schema["required"].append("search")
        mode = thinking or self.thinking
        if self.model.startswith("deepseek") and mode is not None:
            payload["thinking"] = {"type":mode}
        headers = {"Content-Type":"application/json"}
        key = os.getenv("MINEPACE_API_KEY")
        if key:
            headers["Authorization"] = "Bearer " + key

        def post(body):
            request = Request(self.endpoint, data=json.dumps(body).encode(), headers=headers)
            failure = None
            for attempt in range(attempts):
                try:
                    with urlopen(request, timeout=response_timeout or self.timeout) as response:
                        return json.load(response)
                except HTTPError as error:
                    raise ValueError("Provider returned HTTP " + str(error.code)) from error
                except (IncompleteRead, OSError, ValueError) as error:
                    # A provider hiccup must cost one planning attempt, not the
                    # whole uncapped episode.
                    failure = error
                    if attempt + 1 < attempts:
                        time.sleep(1.5)
            raise ValueError("Provider request failed (" + type(failure).__name__ + ")") from failure

        result = post(payload)
        choices = result.get("choices") if isinstance(result, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError("Provider response has no completion choice")
        if (choices[0].get("finish_reason") == "length"
                and isinstance(payload.get("thinking"), dict)
                and payload["thinking"].get("type") == "enabled"):
            # Reasoning alone can exhaust the budget. Answer directly instead of
            # losing the whole planning call to a truncation.
            payload["thinking"] = {"type":"disabled"}
            payload["max_tokens"] = min(max_tokens, 1024)
            result = post(payload)
            choices = result.get("choices") if isinstance(result, dict) else None
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ValueError("Provider response has no completion choice")
        choice = choices[0]
        finish = choice.get("finish_reason")
        record = {"requested_model":self.model}
        self.requests.append(record)
        record.update(model=result.get("model"), usage=result.get("usage"), finish_reason=finish)
        if finish == "length":
            raise ValueError("Model output truncated. Return one or two actions with short decision fields.")
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Model returned no executable JSON")
        return json.loads(content)

