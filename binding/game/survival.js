#!/usr/bin/env node
'use strict';

// Use cursor rays, visible entities and client inventory/position updates.
const readline = require('node:readline');
const mineflayer = require('mineflayer');
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder');
const { Vec3 } = require('vec3');
const { planCraft, canSpendAfterReserve } = require('./craft-plan');
const faceOffsets = [[0,-1,0],[0,1,0],[0,0,-1],[0,0,1],[-1,0,0],[1,0,0]];

const [host, port, username] = process.argv.slice(2);
if (!/^[A-Za-z0-9_]{1,16}$/.test(username || '')) {
  throw new Error('Minecraft username must contain 1 to 16 letters, digits or underscores');
}
const bot = mineflayer.createBot({ host, port: Number(port), username, auth: 'offline' });
bot.loadPlugin(pathfinder);
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const events = new Set();
let ready = false;
let tick = 0;
let direction = 0;
const exploredCells = new Map();
let miningTarget;
let pendingPickup;
let excavationHeading;
let gatheringTarget;
let gatheringMisses = 0;
let blockedMovementCell;
const tunnelLandings = new Set();
const excavationTrails = new Map();
const rejectedPlacements = new Map();
const airBlocks = new Set(['air', 'cave_air', 'void_air']);
let observedTargets = [];
let targetSequence = 0;
const inaccessibleTargets = new Map();
const furnaceInputs = new Map();
const workstations = new Map();
const targetKey = target => dimension() + ':' + target.position;
let died = false;
let idleSurfacing = false;
let acting = false;
let lastIdleCheck = 0;
const liquid = block => Boolean(block && /^(water|lava|bubble_column)$/.test(block.name));
const adjacentOffsets = [[1,0,0],[-1,0,0],[0,0,1],[0,0,-1],[0,1,0],[0,-1,0]];
let portalPlan;
let eyeHeading;
let netherArrival;
const chatOperator = process.env.MINEPACE_CHAT_OPERATOR;
let chatHint = null;
bot.on('chat', (sender, message) => {
  if (!chatOperator || sender === username || sender !== chatOperator) return;
  if (!message.startsWith('!mp ')) return;
  const text = message.slice(4).trim();
  if (text && text.length <= 1000) chatHint = text;
});

bot.on('physicsTick', () => {
  tick++;
  if (!ready || died || acting || tick - lastIdleCheck < 4) return;
  lastIdleCheck = tick;
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const eyeBlock = bot.blockAt(eye);
  const submerged = bot.entity.isInWater &&
    (liquid(eyeBlock) || eyeBlock?.getProperties()?.waterlogged || bot.oxygenLevel < 17);
  if (submerged && !idleSurfacing) events.add('emergency_surfacing');
  if (submerged || idleSurfacing) bot.setControlState('jump', submerged);
  idleSurfacing = submerged;
});
bot.on('death', () => { died = true; bot.clearControlStates(); bot.pathfinder.setGoal(null); });
bot.on('error', error => process.stderr.write(error.message + '\n'));
bot.on('kicked', reason => process.stderr.write(JSON.stringify(reason) + '\n'));
bot.on('end', () => process.exit(0));
// Natural blocks the search may tunnel through when no walkable route exists.
const softBlocks = new Set(['dirt', 'coarse_dirt', 'podzol', 'rooted_dirt', 'grass_block',
  'mycelium', 'sand', 'red_sand', 'gravel', 'clay', 'snow', 'snow_block', 'mud',
  'short_grass', 'grass', 'fern', 'large_fern', 'tall_grass', 'dead_bush', 'vine',
  'cactus', 'sugar_cane', 'wheat', 'moss_carpet', 'hanging_roots', 'cave_vines',
  'cave_vines_plant', 'glow_lichen', 'brown_mushroom', 'red_mushroom']);

function createMovements(canDig) {
  const movements = new Movements(bot);
  movements.canDig = canDig;
  movements.allowParkour = false;
  movements.allow1by1towers = false;
  movements.scafoldingBlocks = [];
  movements.liquidCost = 8;
  movements.maxDropDown = 1;
  movements.canOpenDoors = false;
  if (canDig) {
    // Break only loose natural blocks; stone, ores and logs stay off limits.
    movements.dontMineUnderFallingBlock = true;
    movements.exclusionAreasBreak = [block => {
      if (!block || block.name === 'air') return 0;
      return softBlocks.has(block.name) || /_leaves$/.test(block.name) ? 0 : 100;
    }];
  }
  return movements;
}

let walkMovements;
let digMovements;
let digging = false;

function useMovements(canDig) {
  if (canDig === digging) return;
  digging = canDig;
  bot.pathfinder.setMovements(canDig ? digMovements : walkMovements);
}

bot.once('spawn', () => {
  walkMovements = createMovements(false);
  digMovements = createMovements(true);
  bot.pathfinder.setMovements(walkMovements);
  bot.pathfinder.thinkTimeout = 900;
  bot.pathfinder.searchRadius = 48;
  if (process.env.MINEPACE_VIEWER_MODULE) {
    try {
      const viewer = require(process.env.MINEPACE_VIEWER_MODULE);
      viewer.mineflayer(bot, { port: Number(process.env.MINEPACE_VIEWER_PORT || 3007), firstPerson: true, viewDistance: Number(process.env.MINEPACE_VIEW_DISTANCE || 3) });
    } catch (error) {
      process.stderr.write('viewer unavailable: ' + error.message + '\n');
    }
  }
  ready = true;
  emit({ event: 'ready' });
});
bot.on('entityDead', entity => {
  if (entity.name === 'ender_dragon' && dimension() === 'the_end') events.add('dragon_defeated');
});

function inventory() {
  const counts = {};
  for (const { name, count } of bot.inventory.items()) counts[name] = (counts[name] || 0) + count;
  return counts;
}

function dimension() {
  return String(bot.game.dimension).replace(/^minecraft:/, '');
}

function observe() {
  const { x, y, z } = bot.entity.position;
  const local = [];
  const block = ray();
  if (block?.name === 'crafting_table') local.push('crafting_table_available');
  if (block?.name === 'nether_portal') local.push('nether_portal_available');
  if (block?.name === 'end_portal') local.push('end_portal_active');
  return { tick, inventory: inventory(), events: [...events, ...local], dimension: dimension(),
    position: { x, y, z }, facing: { yaw: bot.entity.yaw * 180 / Math.PI, pitch: -bot.entity.pitch * 180 / Math.PI },
    crosshair: block?.name ?? null,
    craftable: ['crafting_table','stick','wooden_pickaxe','stone_pickaxe','furnace',
      ...Object.keys(inventory()).filter(logName).map(name => name.replace(/_(log|stem)$/,'_planks'))]
      .filter((name,index,all) => all.indexOf(name) === index && bot.registry.itemsByName[name] &&
        bot.recipesFor(bot.registry.itemsByName[name].id, null, 1, null).length > 0),
    targets: observedTargets.filter(target => target.dimension === dimension()).map(target => ({
      id: target.id, kind: target.kind,
      distance: Math.round(bot.entity.position.distanceTo(target.position) * 10) / 10,
      position: { x: target.position.x, y: target.position.y, z: target.position.z }
    })),
    furnaceWorking: [...furnaceInputs.keys()].some(key => key.startsWith(dimension() + ':')),
    oxygen: bot.oxygenLevel, inWater: Boolean(bot.entity.isInWater),
    feetBlock: bot.blockAt(bot.entity.position)?.name ?? null,
    below: bot.blockAt(bot.entity.position.offset(0,-1,0))?.name ?? null,
    nearbyEntities: Object.values(bot.entities).filter(entity => entity !== bot.entity &&
      ['mob', 'animal', 'hostile'].includes(entity.type) && entityVisible(entity)).slice(0, 12)
      .map(entity => ({ id: entity.id, kind: entity.name,
        distance: Math.round(bot.entity.position.distanceTo(entity.position) * 10) / 10 })),
    pickaxeHP: Math.max(0, ...bot.inventory.items().filter(item => item.name.endsWith('_pickaxe'))
      .map(item => item.maxDurability - item.durabilityUsed)),
    tools: bot.inventory.items().filter(item => item.maxDurability).map(item =>
      ({name:item.name, remaining:item.maxDurability-item.durabilityUsed})),
    health: bot.health, food: bot.food, died };
}

function ray(distance = 4.5, yaw = bot.entity.yaw, pitch = bot.entity.pitch) {
  const { position, eyeHeight } = bot.entity;
  return cast(position.offset(0, eyeHeight || 1.62, 0),
    new Vec3(-Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch)), distance);
}

function cast(eye, direction, distance) {
  return bot.world.raycast(eye, direction, distance, (block, iterator) => {
    if (block.name.endsWith('_portal')) return true;
    const hit = iterator.intersect(block.shapes, block.position);
    if (!hit) return false;
    block.face = hit.face;
    block.intersect = hit.pos;
    return true;
  });
}

function visibleHit(position, eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0), range = 4.5) {
  const center = position.offset(.5, .5, .5);
  // A corner can be visible when the center is covered by a partial block.
  const points = [center, ...faceOffsets.map(offset => center.offset(...offset.map(axis => axis * .35)))];
  for (const point of points) {
    const direction = point.minus(eye);
    if (direction.norm() < .01) continue;
    const hit = cast(eye, direction.normalize(), range);
    if (hit?.position.equals(position)) return hit;
  }
  return null;
}

async function aimAt(position) {
  const hit = visibleHit(position);
  if (!hit?.intersect) return null;
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const inside = hit.intersect.plus(hit.intersect.minus(eye).normalize().scaled(.005));
  await bot.lookAt(inside, true);
  const confirmed = ray();
  return confirmed?.position.equals(position) ? confirmed : null;
}

async function breakVisible(position) {
  const hit = ray();
  const face = hit?.position.equals(position) && faceOffsets[hit.face];
  if (!face || !bot.canDigBlock(hit)) throw new Error('Block outside visible digging reach');
  // Use the verified face. Mineflayer's raycast mode independently tests only
  // face centers, which can reject an already verified visible hit.
  const client = bot._client;
  const samePosition = point => point?.x === position.x && point.y === position.y && point.z === position.z;
  let serverState;
  const onChange = packet => {
    if (samePosition(packet.location)) serverState = packet.type;
  };
  const onAck = packet => {
    if (packet.status === 2 && samePosition(packet.location)) serverState = packet.block;
  };
  client.on('block_change', onChange);
  client.on('acknowledge_player_digging', onAck);
  try {
    await bot.dig(hit, true, new Vec3(...face));
    // Mineflayer predicts air when its timer finishes. Use the Java 1.16
    // server's single-block update or digging acknowledgement to verify it.
    for (let i = 0; serverState === undefined && i < 15; i++) await delay(100);
    if (serverState === undefined || !bot.registry.blocksByStateId[serverState] ||
        bot.registry.blocksByStateId[serverState].id === hit.type) {
      if (serverState !== undefined) bot._updateBlockState(position, serverState);
      throw new Error('Server did not confirm removal of ' + hit.name);
    }
    const after = bot.blockAt(position);
    if (!after || after.type === hit.type) throw new Error('Block removal was not observed');
    inaccessibleTargets.clear();
    observedTargets = observedTargets.filter(target =>
      target.dimension !== dimension() || !target.position.equals(position));
    furnaceInputs.delete(targetKey(hit));
  } finally {
    client.removeListener('block_change', onChange);
    client.removeListener('acknowledge_player_digging', onAck);
  }
}

async function scan(predicate, distance = 4.5) {
  const { yaw, position } = bot.entity;
  const bearings = distance > 10 ? 40 : 16;
  let target;
  let nearest = Infinity;
  for (const pitch of [0, -.20, .20, -.42, .42, -.65, .65, -1, 1, -1.4, 1.4]) {
    for (let i = 0; i < bearings; i++) {
      const block = ray(distance, yaw + i * 2 * Math.PI / bearings, pitch);
      if (!block || !predicate(block)) continue;
      const separation = position.distanceTo(block.position);
      if (separation >= nearest) continue;
      target = block;
      nearest = separation;
    }
    if (nearest < 3) break;
  }
  if (target) await bot.lookAt(target.intersect || target.position.offset(.5,.5,.5), true);
  return target;
}

async function equip(names) {
  const item = names.map(name => bot.inventory.items().find(candidate => candidate.name === name))
    .find(Boolean);
  if (!item) return false;
  await bot.equip(item, 'hand');
  return bot.heldItem?.name === item.name;
}

function terrainAhead(position, yaw, distance) {
  const point = position.offset(-Math.sin(yaw) * distance, 0, -Math.cos(yaw) * distance);
  const feet = bot.blockAt(point);
  const below = bot.blockAt(point.offset(0, -1, 0));
  if (!feet || !below) return 'unknown';
  const liquid = block => block.name === 'water' || block.name === 'lava';
  if (liquid(feet) || (feet.boundingBox === 'empty' && liquid(below))) return 'liquid';
  if (feet.boundingBox === 'empty' && below.boundingBox === 'empty' &&
      bot.blockAt(point.offset(0, -2, 0))?.boundingBox === 'empty') return 'drop';
  return 'land';
}

async function walk(ticks = 12, allowJump = true, allowSprint = true) {
  const start = bot.entity.position.clone();
  try {
    bot.setControlState('forward', true);
    for (let remaining = ticks; remaining > 0; remaining -= 2) {
      const { position, yaw } = bot.entity;
      if (!bot.entity.isInWater && [0.65, 1.05].some(distance =>
        ['liquid', 'drop'].includes(terrainAhead(position, yaw, distance)))) break;
      const at = distance => position.offset(-Math.sin(yaw)*distance, 0, -Math.cos(yaw)*distance).floored();
      const front = at(.75);
      const foot = bot.blockAt(front);
      const head = bot.blockAt(front.offset(0,1,0));
      const above = bot.blockAt(front.offset(0,2,0));
      const wet = Boolean(bot.entity.isInWater);
      const step = foot?.boundingBox === 'block' && head?.boundingBox === 'empty' &&
                   above?.boundingBox === 'empty';
      const flat = [1, 2].every(distance => {
        const point = at(distance);
        const floor = bot.blockAt(point.offset(0,-1,0));
        return floor?.boundingBox === 'block' && bot.blockAt(point)?.boundingBox === 'empty' &&
               terrainAhead(position,yaw,distance) === 'land';
      });
      bot.setControlState('jump', wet || (allowJump && step));
      bot.setControlState('sprint', allowSprint && !wet && !step && flat && bot.food > 6);
      await delay(Math.min(remaining, 2) * 50);
    }
  } finally {
    bot.clearControlStates();
  }
  return Math.hypot(bot.entity.position.x - start.x, bot.entity.position.z - start.z);
}

function navigationAllowance(distance) {
  return Math.round(Math.min(9000, Math.max(1500, 1400 + distance * 350)));
}

async function approach(position, radius = 2, interaction = false, { canDig = false, budget = null } = {}) {
  const start = bot.entity.position.clone();
  const distance = start.distanceTo(position);
  useMovements(canDig);
  // Scale the search window with the distance instead of a fixed 700 ms / 32 blocks.
  bot.pathfinder.thinkTimeout = Math.round(Math.min(4000, Math.max(700, 650 + distance * 45)));
  bot.pathfinder.searchRadius = Math.round(Math.min(96, Math.max(32, distance + 24)));
  const goal = interaction
    ? new goals.GoalLookAtBlock(position, bot.world, { reach: 3.8, entityHeight: 1.62 })
    : new goals.GoalNear(position.x, position.y, position.z, radius);
  let timedOut = false;
  let timer;
  const settled = bot.pathfinder.goto(goal).catch(() => {});
  try {
    await Promise.race([settled, new Promise(resolve => {
      timer = setTimeout(() => { timedOut = true; resolve(); },
        budget ?? navigationAllowance(distance));
    })]);
  } finally {
    clearTimeout(timer);
    bot.pathfinder.setGoal(null);
    bot.clearControlStates();
  }
  return { moved: start.distanceTo(bot.entity.position), distance,
    remaining: bot.entity.position.distanceTo(position), timedOut };
}

async function unstick() {
  const { yaw } = bot.entity;
  await bot.look(yaw + Math.PI / 2, 0, true);
  await walk(8, true);
  await bot.look(yaw, 0, true);
  return 'Sidestepped an obstruction';
}

async function reach(target) {
  const before = bot.entity.position.distanceTo(target.position);
  // One navigate call must answer inside the 45 s line-protocol timeout.
  const deadline = Date.now() + 24000;
  const leg = async (position, radius, interaction, options = {}) => {
    const budget = Math.min(Math.max(0, deadline - Date.now()),
      options.budget ?? navigationAllowance(bot.entity.position.distanceTo(position)));
    if (budget < 400) return { moved: 0, remaining: bot.entity.position.distanceTo(position) };
    return approach(position, radius, interaction, { ...options, budget });
  };
  if (await aimAt(target.position)) return { detail: 'Target in reach' };
  let result = await leg(target.position, 2, true, { budget: 7000 });
  if (await aimAt(target.position)) return { detail: 'Target in reach' };
  const candidates = [];
  for (const dy of [0, -1, -2, 1]) {
    for (const [dx, dz] of [[2,0],[-2,0],[0,2],[0,-2],[2,2],[-2,2],[2,-2],[-2,-2]]) {
      const point = standableWaypoint(target.position.offset(dx, dy, dz));
      if (point && visibleHit(target.position, point.offset(.5, bot.entity.eyeHeight || 1.62, .5))) {
        candidates.push(point);
      }
    }
  }
  candidates.sort((a, b) => bot.entity.position.distanceTo(a) - bot.entity.position.distanceTo(b));
  for (const point of candidates.slice(0, 3)) {
    await leg(point, .8, false, { budget: 3500 });
    if (await aimAt(target.position)) return { detail: 'Target in reach after repositioning' };
  }
  if (Date.now() < deadline - 4500) {
    try {
      await clearObstacle(target);
    } catch {
      result = await leg(target.position, 2, true, { canDig: true, budget: 3800 });
    }
    if (await aimAt(target.position)) return { detail: 'Target in reach after clearing route' };
  }
  const after = bot.entity.position.distanceTo(target.position);
  throw new Error('No visible interaction position for ' + target.kind + ' at ' +
    after.toFixed(1) + ' blocks; ' + (after < before - .1 || result.moved > .2
      ? 'moved closer but still obstructed' : 'try another scanned target or clear the obstruction'));
}

function standableWaypoint(point) {
  for (const vertical of [0, 1, -1]) {
    const feet = point.offset(0, vertical, 0).floored();
    const body = bot.blockAt(feet);
    const head = bot.blockAt(feet.offset(0, 1, 0));
    const ground = bot.blockAt(feet.offset(0, -1, 0));
    if (!body || !head || !ground) continue;
    if (body.boundingBox === 'empty' && head.boundingBox === 'empty' &&
        ![body, head, ground].some(block => /^(water|lava|powder_snow)$/.test(block.name)) &&
        ground.boundingBox === 'block') return feet;
  }
  return null;
}

async function explore(preferredHeading = null) {
  if (preferredHeading !== null) direction = preferredHeading;
  if (direction === 0) direction = bot.entity.yaw || 0.01;
  if (bot.entity.isInWater) {
    // Prefer the nearest sampled shore over the direction of open water.
    const origin = bot.entity.position;
    for (let distance = 2; distance <= 24; distance += 2) {
      const shore = Array.from({ length: 16 }, (_, i) => direction + i * Math.PI / 8)
        .map(yaw => standableWaypoint(origin.offset(-Math.sin(yaw) * distance, 0, -Math.cos(yaw) * distance)))
        .find(Boolean);
      if (shore) {
        await bot.lookAt(shore.offset(0.5, 1.6, 0.5), true);
        direction = bot.entity.yaw;
        if ((await approach(shore, 1, false, { budget: 4000 })).moved > 0.5) return 'Moved toward shore';
        break;
      }
    }
  }
  const cell = (position, yaw = 0, distance = 0) =>
    [dimension(), Math.floor((position.x - Math.sin(yaw) * distance) / 4),
      Math.floor((position.z - Math.cos(yaw) * distance) / 4)].join(':');
  const origin = bot.entity.position.clone();
  const visited = cell(origin);
  exploredCells.set(visited, (exploredCells.get(visited) || 0) + 1);
  const score = heading => [2, 4, 7, 10, 14].reduce((sum, distance) => {
    const terrain = terrainAhead(origin, heading, distance);
    const risk = { land: 2, unknown: 0, liquid: -4, drop: -5 }[terrain];
    return sum + risk - Math.min(3, exploredCells.get(cell(origin, heading, distance)) || 0);
  }, 0);
  const headings = [0, 0.55, -0.55, 1.1, -1.1, 1.7, -1.7, Math.PI]
    .map(offset => ({heading: direction + offset, score: score(direction + offset) + (offset === 0 ? (preferredHeading === null ? 5 : 10) : 0)}))
    .sort((a, b) => b.score - a.score)
    .map(entry => entry.heading);
  for (const heading of headings) {
    await bot.look(heading, 0, true);
    if (await walk(34) > 0.5) {
      direction = heading;
      blockedMovementCell = null;
      const arrived = cell(bot.entity.position);
      exploredCells.set(arrived, (exploredCells.get(arrived) || 0) + 1);
      return 'Moved while searching';
    }
  }
  for (const heading of headings.slice(0, 3)) {
    const waypoint = [7, 4].map(distance => standableWaypoint(origin.offset(
      -Math.sin(heading) * distance, 0, -Math.cos(heading) * distance)))
      .find(Boolean);
    if (!waypoint || (await approach(waypoint, 1, false, { budget: 4000 })).moved <= 0.5) continue;
    direction = heading;
    blockedMovementCell = null;
    const arrived = cell(bot.entity.position);
    exploredCells.set(arrived, (exploredCells.get(arrived) || 0) + 1);
    return 'Routed around obstruction while searching';
  }
  return recoverBlockedMovement(headings.slice(0, 3));
}

async function recoverBlockedMovement(headings) {
  const cell = dimension() + ':' + bot.entity.position.floored();
  if (blockedMovementCell !== cell) {
    blockedMovementCell = cell;
    return 'Movement blocked; will retry before clearing';
  }
  if (bot.entity.isInWater || !bot.entity.onGround) return 'Movement was obstructed';
  for (const heading of headings) {
    for (const pitch of [0, -.37]) {
      await bot.look(heading, pitch, true);
      const block = ray(1.8);
      if (!block || !bot.canDigBlock(block)) continue;
      try {
        await removeObstruction(block);
        direction = heading;
        blockedMovementCell = null;
        return 'Cleared ' + block.name + ' from the blocked route';
      } catch {
        // Try a different face or heading when this obstruction is unsafe.
      }
    }
  }
  return 'Movement was obstructed';
}

async function dig(predicate, tools) {
  if (tools && !await equip(tools)) return 'Required tool unavailable';
  let block;
  if (miningTarget?.dimension === dimension()) {
    const target = bot.blockAt(miningTarget.position);
    if (target && predicate(target) && bot.entity.position.distanceTo(target.position) < 20) {
      await bot.lookAt(target.position.offset(0.5, 0.5, 0.5), true);
      const hit = ray(20);
      if (hit?.position.equals(target.position)) block = hit;
    }
  }
  block ||= await scan(predicate, 20);
  miningTarget = block ? { position: block.position.clone(), dimension: dimension() } : null;
  if (!block) return explore();
  if (!bot.canDigBlock(block)) {
    await bot.lookAt(block.position.offset(0.5, 0.5, 0.5), true);
    const moved = (await approach(block.position, 2, true)).moved;
    return moved > 0.5 ? 'Approached visible ' + block.name : 'Movement was obstructed';
  }
  const before = inventory();
  if (bot.digTime(block) > 15000) return 'Visible block takes too long with the equipped tool';
  if (!await aimAt(block.position)) return 'Block outside visible digging reach';
  await breakVisible(block.position);
  const remaining = bot.blockAt(block.position);
  if (!remaining || remaining.type === block.type) return 'Block change was not observed';
  await bot.lookAt(block.position.offset(0.5, 0.5, 0.5), true);
  await delay(500);
  const dropped = bot.nearestEntity(entity => entity.name === 'item' &&
    entity.position.distanceTo(block.position.offset(0.5, 0.5, 0.5)) < 3);
  const drop = dropped?.position || block.position.offset(0.5, 0.5, 0.5);
  const pickup = new Vec3(drop.x, bot.entity.position.y, drop.z);
  await bot.lookAt(pickup.offset(0, bot.entity.eyeHeight || 1.62, 0), true);
  const distance = pickup.distanceTo(bot.entity.position);
  await walk(Math.min(28, Math.ceil(distance / 0.17) + 2), false);
  await delay(650);
  const after = inventory();
  const gained = Object.keys(after).filter(name => after[name] > (before[name] || 0));
  return gained.length ? 'Collected ' + gained.join(', ') : 'Mined ' + block.name + ' without an observed pickup';
}

const logName = name => /_(log|stem)$/.test(name);
const pickaxes = ['diamond_pickaxe', 'iron_pickaxe', 'stone_pickaxe', 'wooden_pickaxe'];
const named = (...names) => block => names.includes(block.name);

const naturalObstruction = /^(grass_block|dirt|coarse_dirt|podzol|gravel|sand|red_sand|snow|snow_block|stone|cobblestone|tuff|andesite|diorite|granite|deepslate|cobbled_deepslate|[a-z_]+_leaves)$/;

function placementAllowed(position) {
  return airBlocks.has(bot.blockAt(position)?.name) && !placementOverlapsPlayer(position);
}

function placementOverlapsPlayer(position) {
  const p = bot.entity.position;
  return (p.x + .31 > position.x && p.x - .31 < position.x + 1 &&
    p.z + .31 > position.z && p.z - .31 < position.z + 1 &&
    p.y + 1.8 > position.y && p.y < position.y + 1);
}

async function placeVerified(support, face) {
  const position = support.position.plus(face);
  if (!placementAllowed(position)) throw new Error('Placement cell is occupied or overlaps the player');
  const name = bot.heldItem.name;
  const key = targetKey({position}) + ':' + name;
  if ((rejectedPlacements.get(key) || 0) > Date.now()) {
    throw new Error('This placement was recently rejected; choose another visible cell');
  }
  try {
    await bot.placeBlock(support, face);
  } catch (error) {
    rejectedPlacements.set(key, Date.now() + 45000);
    throw error;
  }
  const placed = bot.blockAt(position);
  if (!placed || airBlocks.has(placed.name)) throw new Error('Block placement was not observed');
  if (placed.name === 'crafting_table' || placed.name === 'furnace') {
    workstations.set(dimension() + ':' + placed.name, position.clone());
  }
  return placed;
}

async function placeUtility(name, reposition = true) {
  if (!await equip([name])) return null;
  const origin = bot.entity.position.floored();
  const candidates = [];
  for (let x = -3; x <= 3; x++) {
    for (let z = -3; z <= 3; z++) {
      for (const y of [0, 1, -1]) {
        const position = origin.offset(x,y,z);
        if (placementOverlapsPlayer(position) || position.distanceTo(origin) > 3.3) continue;
        const occupant = bot.blockAt(position);
        if (!occupant) continue;
        const occupied = !airBlocks.has(occupant.name);
        if (occupied && (!naturalObstruction.test(occupant.name) || !visibleHit(position))) continue;
        const key = targetKey({position}) + ':' + name;
        if ((rejectedPlacements.get(key) || 0) > Date.now()) continue;
        for (const offset of [faceOffsets[1], ...faceOffsets.slice(2)]) {
          const face = new Vec3(...offset);
          const support = bot.blockAt(position.minus(face));
          if (support?.boundingBox !== 'block' || liquid(support)) continue;
          const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
          const point = support.position.offset(.5,.5,.5).plus(face.scaled(.495));
          const direction = point.minus(eye);
          const hit = cast(eye, direction.normalize(), 4);
          if (occupied ? hit?.position.equals(position) :
              hit?.position.equals(support.position) && faceOffsets[hit.face]?.every((axis, i) => axis === offset[i])) {
            candidates.push({ support, face, point, position, occupied,
              score: direction.norm() - (face.y ? .4 : 0) + (occupied ? 10 : 0) });
          }
        }
      }
    }
  }
  candidates.sort((a,b) => a.score - b.score);
  const attempted = new Set();
  for (const candidate of candidates) {
    const cell = candidate.position.toString();
    if (attempted.has(cell)) continue;
    if (attempted.size === 3) break;
    attempted.add(cell);
    try {
      if (candidate.occupied) {
        const hit = await aimAt(candidate.position);
        if (!hit) continue;
        await removeObstruction(hit);
        if (!await equip([name])) return null;
      }
      await bot.lookAt(candidate.point, true);
      const block = await placeVerified(candidate.support, candidate.face);
      if (block.name === name) return block;
    } catch {
      // A rejected face is tracked; probe another confirmed face/cell.
    }
  }
  if (reposition) {
    for (const [x,z] of [[1,0],[-1,0],[0,1],[0,-1]]) {
      const waypoint = standableWaypoint(origin.offset(x,0,z));
      if (!waypoint) continue;
      const moved = await approach(waypoint.offset(.5,0,.5), 0, false, {budget:1400});
      if (moved.moved > .55) return placeUtility(name, false);
    }
  }
  return null;
}

async function findUtility(name, revisit = false) {
  const key = dimension() + ':' + name;
  const nearby = await scan(named(name), 3.2);
  if (nearby) {
    workstations.set(key, nearby.position.clone());
    return nearby;
  }
  const position = workstations.get(key);
  if (!revisit || !position || bot.entity.position.distanceTo(position) > 40) return null;
  const block = bot.blockAt(position);
  if (block?.name !== name) return null;
  await approach(position, 2, true, { budget: 6500 });
  return await aimAt(position) ? bot.blockAt(position) : null;
}

async function utility(name) {
  return await findUtility(name) || await placeUtility(name) || await findUtility(name, true);
}

async function craft(name, times = 1, outputUnits = false) {
  const item = bot.registry.itemsByName[name];
  if (!item) return 'Item unavailable in this Minecraft version';
  const variants = bot.recipesAll(item.id, null, true);
  if (!variants.length) return 'No crafting recipe for ' + name;
  const native = bot.recipesFor(item.id, null, 1, true)[0] || variants[0];
  const quantity = outputUnits ? times : times * native.result.count;
  const stock = new Map(Object.entries(inventory()).map(([key, count]) => [bot.registry.itemsByName[key].id, count]));
  let table = await findUtility('crafting_table');
  const tableId = bot.registry.itemsByName.crafting_table.id;
  const recipes = id => bot.recipesAll(id, null, true);
  let plan = planCraft(item.id, quantity, stock, recipes);
  if (!plan.missing && !table && plan.actions.some(step => step.recipe.requiresTable)) {
    const withNewTable = planCraft(item.id, quantity, stock, recipes, [tableId]);
    if (withNewTable.missing) table = await findUtility('crafting_table', true);
    if (!table) plan = withNewTable;
  }
  if (plan.missing) {
    const deficits = [...plan.missing].map(([id, count]) => bot.registry.items[id].name + ' x' + count);
    return 'Missing ingredients for ' + name + ': ' + deficits.join(', ');
  }
  if (plan.actions.reduce((total, step) => total + step.batches, 0) > 64) return 'Craft exceeds local batch budget';
  const before = inventory()[name] || 0;
  for (const {recipe, batches} of plan.actions) {
    if (recipe.requiresTable && !table) table = await placeUtility('crafting_table');
    if (recipe.requiresTable && !table) return 'No safe reachable placement for crafting table';
    const resultName = bot.registry.items[recipe.result.id].name;
    const previous = inventory()[resultName] || 0;
    await bot.craft(recipe, batches, recipe.requiresTable ? table : null);
    if ((inventory()[resultName] || 0) < previous + batches * recipe.result.count) {
      return 'Incomplete craft output for ' + resultName;
    }
  }
  return (inventory()[name] || 0) >= before + quantity ? 'Crafted ' + name : 'Craft output was incomplete';
}

async function prepareWood(counts) {
  const log = Object.keys(counts).find(logName);
  if (!log) return dig(block => logName(block.name));
  return craft(log.replace(/_(log|stem)$/, '_planks'));
}

async function stoneTools(counts) {
  if (!(counts.stick >= 2)) {
    const planks = Object.keys(counts).filter(name => name.endsWith('_planks'))
      .reduce((total, name) => total + counts[name], 0);
    return planks >= 2 ? craft('stick') : prepareWood(counts);
  }
  if ((counts.cobblestone || 0) >= 3) return craft('stone_pickaxe');
  if (counts.wooden_pickaxe) return dig(named('stone', 'cobblestone'), pickaxes);
  const planks = Object.keys(counts).filter(name => name.endsWith('_planks'))
    .reduce((total, name) => total + counts[name], 0);
  return planks >= 3 ? craft('wooden_pickaxe') : prepareWood(counts);
}

async function smeltIron(counts) {
  if (!counts.furnace && !await scan(named('furnace'), 3.2)) {
    return (counts.cobblestone || 0) >= 8 ?
      craft('furnace') : dig(named('stone', 'cobblestone'), pickaxes);
  }
  const fuel = ['coal', 'charcoal', ...Object.keys(counts).filter(name => name.endsWith('_planks'))]
    .find(name => counts[name]);
  if (!fuel) return prepareWood(counts);
  const block = await utility('furnace');
  if (!block) return 'A reachable furnace is required';
  const furnace = await bot.openFurnace(block);
  const input = counts.raw_iron ? 'raw_iron' : 'iron_ore';
  try {
    if (furnace.outputItem()?.name === 'iron_ingot') {
      await furnace.takeOutput();
      return 'Collected furnace output';
    }
    if (furnace.inputItem() && furnace.inputItem().name !== input) return 'Furnace contains another input';
    if (!furnace.fuelItem()) await furnace.putFuel(bot.registry.itemsByName[fuel].id, null, 1);
    if (!furnace.inputItem()) await furnace.putInput(bot.registry.itemsByName[input].id, null, 1);
    for (let i = 0; i < 30; i++) {
      await delay(400);
      if (furnace.outputItem()?.name === 'iron_ingot') {
        await furnace.takeOutput();
        return 'Collected iron ingot';
      }
    }
    return 'Iron smelting has not finished';
  } finally {
    furnace.close();
  }
}

function entityVisible(entity) {
  if (bot.entity.position.distanceTo(entity.position) > 12) return false;
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const line = entity.position.offset(0, entity.height * 0.55, 0).minus(eye);
  return !bot.world.raycast(eye, line.normalize(), Math.max(0, line.norm() - 0.2));
}

function visibleEntity(names) {
  return bot.nearestEntity(entity => names.includes(entity.name) && entityVisible(entity));
}

async function fight(names) {
  const target = visibleEntity(names);
  if (!target) return explore();
  await equip(['netherite_sword', 'diamond_sword', 'iron_sword', 'stone_sword', 'wooden_sword', ...pickaxes]);
  await bot.lookAt(target.position.offset(0, target.height * 0.55, 0), true);
  if (bot.entity.position.distanceTo(target.position) > 3.2) {
    const moved = (await approach(target.position, 2)).moved;
    return moved > 0.5 ? 'Approached ' + target.name : 'Approach was obstructed';
  }
  if (visibleEntity(names)?.id !== target.id || bot.entity.position.distanceTo(target.position) > 3.2)
    return 'Target moved out of melee range';
  bot.attack(target);
  if (bot.entity.position.distanceTo(target.position) > 1.3) await walk(7, false);
  await delay(650);
  return 'Attacked ' + target.name;
}

async function eatIfNeeded(counts) {
  if (bot.food > 14) return false;
  const foods = ['bread', 'cooked_beef', 'cooked_porkchop', 'baked_potato', 'apple',
    'cooked_mutton', 'cooked_chicken', 'carrot', 'cooked_salmon', 'cooked_cod'];
  const food = foods.find(name => counts[name] > 1);
  if (!food || !await equip([food])) return false;
  await bot.consume();
  return true;
}

async function followEye() {
  const frame = await scan(named('end_portal_frame', 'end_portal'), 8);
  if (frame) {
    events.add('stronghold');
    return 'Observed an End portal structure';
  }
  if (eyeHeading && eyeHeading.remaining > 0 &&
      bot.entity.position.distanceTo(eyeHeading.position) > 2) {
    await bot.lookAt(eyeHeading.position, true);
    const moved = await walk(18);
    eyeHeading.remaining--;
    if (moved > 0.5) return 'Moved in the observed Eye of Ender direction';
    return explore();
  }
  if (!await equip(['ender_eye'])) return 'An Eye of Ender is required to locate the stronghold';
  const origin = bot.entity.position.clone();
  let eye;
  function identify(entity) {
    if (!eye && entity.name === 'eye_of_ender' && entity.position.distanceTo(origin) <= 4) eye = entity;
  }
  bot.on('entitySpawn', identify);
  try {
    bot.activateItem();
    for (let i = 0; i < 12; i++) {
      await delay(150);
      if (eye && eye.position.distanceTo(origin) > 3) {
        const trajectory = eye.position.minus(origin);
        eyeHeading = { position: origin.plus(trajectory.scaled(5)), remaining: 10 };
        return 'Observed the Eye of Ender trajectory';
      }
    }
  } finally {
    bot.removeListener('entitySpawn', identify);
  }
  return 'Eye of Ender flight was not observed';
}

async function enterPortal(name, expectedDimension) {
  const block = await scan(named(name), 6);
  if (!block && expectedDimension === 'overworld' && netherArrival &&
      bot.entity.position.distanceTo(netherArrival) > 3) {
    await bot.lookAt(netherArrival, true);
    const moved = await walk(18);
    return moved > 0.5 ? 'Approached the remembered Nether arrival point' : explore();
  }
  if (!block && name === 'end_portal') {
    const frame = await scan(candidate => candidate.name === 'end_portal_frame' &&
      !candidate.getProperties().eye);
    if (frame && await equip(['ender_eye'])) {
      await bot.activateBlock(frame);
      await delay(250);
      return bot.blockAt(frame.position)?.getProperties().eye ?
        'Inserted an Eye of Ender' : 'Eye insertion was not observed';
    }
  }
  if (!block) return explore();
  await bot.lookAt(block.position.offset(0.5, 0.5, 0.5), true);
  try {
    bot.setControlState('forward', true);
    for (let i = 0; i < 32 && dimension() !== expectedDimension; i++) {
      const position = bot.entity.position;
      if ([position, position.offset(0, 0.7, 0)].some(point => bot.blockAt(point)?.name === name)) break;
      await delay(50);
    }
  } finally {
    bot.clearControlStates();
  }
  for (let i = 0; i < 12 && dimension() !== expectedDimension; i++) await delay(450);
  if (dimension() === 'the_nether' && expectedDimension === 'the_nether') {
    netherArrival = bot.entity.position.clone();
  }
  return dimension() === expectedDimension ? 'Entered ' + expectedDimension : 'Dimension change was not observed';
}

async function dragonCombat() {
  const crystal = visibleEntity(['end_crystal', 'ender_crystal']);
  const dragon = visibleEntity(['ender_dragon']);
  if (!crystal && !dragon) return explore();
  const target = crystal || dragon;
  const distance = bot.entity.position.distanceTo(target.position);
  if (distance > 3.2 && await equip(['bow'])) {
    if (!inventory().arrow) return 'Arrows are required for ranged combat';
    await bot.lookAt(target.position.offset(0, target.height * 0.55 + distance * 0.025, 0), true);
    try {
      bot.activateItem();
      await delay(1050);
    } finally {
      bot.deactivateItem();
    }
    await delay(500);
    return 'Fired at ' + target.name;
  }
  if (crystal) return 'A bow and arrows are required to attack a visible crystal from a distance';
  return fight(['ender_dragon']);
}

async function buildPortal(counts) {
  const active = await scan(named('nether_portal'), 6);
  if (active) return enterPortal('nether_portal', 'the_nether');
  if (!counts.flint_and_steel) {
    if (!counts.flint) return dig(named('gravel'));
    if (!counts.iron_ingot) {
      return counts.raw_iron || counts.iron_ore ? smeltIron(counts) :
        dig(named('iron_ore', 'deepslate_iron_ore'), pickaxes.slice(0, 3));
    }
    return craft('flint_and_steel');
  }
  if (!portalPlan) {
    const ground = await scan(block => block.boundingBox === 'block' && block.intersect?.y > block.position.y + 0.99 &&
      bot.entity.position.distanceTo(block.position.offset(0.5, 1, 0.5)) >= 2);
    if (!ground) return explore();
    const delta = ground.position.minus(bot.entity.position);
    const lateral = Math.abs(delta.z) >= Math.abs(delta.x) ? new Vec3(1, 0, 0) : new Vec3(0, 0, 1);
    const origin = ground.position.offset(0, 1, 0).minus(lateral);
    const at = (x, y) => origin.plus(lateral.scaled(x)).offset(0, y, 0);
    const scaffold = ['cobblestone', 'dirt', 'netherrack'].find(name => counts[name] >= 3);
    if (!scaffold) return dig(named('dirt', 'grass_block'));
    const plan = [];
    const add = (x, y, name, sx = x, sy = y - 1) => {
      const position = at(x, y);
      const support = at(sx, sy);
      plan.push({ position, support, face: position.minus(support), name });
    };
    add(0, 0, scaffold);
    add(3, 0, scaffold);
    for (const x of [1, 2]) add(x, 0, 'obsidian');
    for (const x of [0, 3]) {
      for (let y = 1; y <= 3; y++) add(x, y, 'obsidian');
    }
    add(0, 4, scaffold);
    add(1, 4, 'obsidian', 0, 4);
    add(2, 4, 'obsidian', 1, 4);
    const clearance = [];
    for (const x of [1, 2]) {
      for (let y = 1; y <= 3; y++) clearance.push(at(x, y));
    }
    if ([...clearance, ...plan.map(item => item.position)].some(position =>
      !bot.blockAt(position)?.name.endsWith('air')) ||
      plan.slice(0, 4).some(item => bot.blockAt(item.support)?.boundingBox !== 'block')) {
      return explore();
    }
    portalPlan = { plan, base: at(1, 0) };
  }
  const piece = portalPlan.plan.find(item => bot.blockAt(item.position)?.name !== item.name);
  if (piece) {
    const support = bot.blockAt(piece.support);
    if (!support || !await equip([piece.name])) return 'Portal placement requires ' + piece.name;
    if (bot.entity.position.offset(0, 1.62, 0).distanceTo(piece.position.offset(0.5, 0.5, 0.5)) > 4.5) {
      await bot.lookAt(portalPlan.base.offset(0.5, 0.5, 0.5), true);
      const moved = await walk(5, false);
      return moved > 0.25 ? 'Approached the portal frame' : 'Portal frame is out of reach';
    }
    await bot.placeBlock(support, piece.face);
    return bot.blockAt(piece.position)?.name === piece.name ?
      'Placed ' + piece.name + ' for the portal' : 'Portal block placement was not observed';
  }
  if (!await equip(['flint_and_steel'])) return 'Flint and steel are required to light the portal';
  await bot.activateBlock(bot.blockAt(portalPlan.base), new Vec3(0, 1, 0));
  await delay(500);
  return await scan(named('nether_portal'), 6) ? 'Lit the Nether portal' : 'Portal activation was not observed';
}

const thresholds = { obsidian: 10, blaze_rods: 6, ender_pearls: 12, eyes: 12 };
const outputs = { crafting_table: 'crafting_table', stone_tools: 'stone_pickaxe',
  iron_gear: 'iron_pickaxe', diamond_pickaxe: 'diamond_pickaxe', obsidian: 'obsidian',
  blaze_rods: 'blaze_rod', ender_pearls: 'ender_pearl', eyes: 'ender_eye' };
const foodNames = ['apple', 'golden_apple', 'bread', 'carrot', 'beef', 'porkchop', 'chicken',
  'mutton', 'rabbit', 'cod', 'salmon', 'baked_potato'];

function evidence(skill, counts) {
  if (outputs[skill]) return (counts[outputs[skill]] || 0) >= (thresholds[skill] || 1);
  if (skill === 'wood') return Object.keys(counts).some(name => logName(name) || name.endsWith('_planks'));
  if (skill === 'food') return Object.keys(counts).some(name =>
    foodNames.includes(name) || name.startsWith('cooked_'));
  if (skill === 'nether') return dimension() === 'the_nether' || dimension() === 'nether';
  if (skill === 'return_overworld') return dimension() === 'overworld';
  if (skill === 'end') return dimension() === 'the_end' || dimension() === 'end';
  if (skill === 'dragon') return events.has('dragon_defeated');
  return events.has(skill);
}

const actions = {
  wood: () => dig(block => logName(block.name)),
  crafting_table: c => Object.keys(c).some(name => name.endsWith('_planks') && c[name] >= 4) ?
    craft('crafting_table') : prepareWood(c),
  stone_tools: stoneTools,
  food: () => fight(['cow', 'pig', 'chicken', 'sheep', 'rabbit']),
  iron_gear: c => {
    if ((c.iron_ingot || 0) >= 3) return c.stick >= 2 ? craft('iron_pickaxe') :
      Object.keys(c).some(name => name.endsWith('_planks') && c[name] >= 2) ? craft('stick') : prepareWood(c);
    if (c.raw_iron || c.iron_ore) return smeltIron(c);
    return dig(named('iron_ore', 'deepslate_iron_ore'), pickaxes.slice(0, 3));
  },
  diamond_pickaxe: c => {
    if ((c.diamond || 0) >= 3) return c.stick >= 2 ? craft('diamond_pickaxe') :
      Object.keys(c).some(name => name.endsWith('_planks') && c[name] >= 2) ? craft('stick') : prepareWood(c);
    return dig(named('diamond_ore', 'deepslate_diamond_ore'), pickaxes.slice(0, 2));
  },
  obsidian: () => dig(named('obsidian'), pickaxes.slice(0, 1)),
  nether: buildPortal,
  return_overworld: () => enterPortal('nether_portal', 'overworld'),
  blaze_rods: () => fight(['blaze']),
  ender_pearls: () => fight(['enderman']),
  eyes: c => c.blaze_powder && c.ender_pearl ? craft('ender_eye') : craft('blaze_powder'),
  stronghold: followEye,
  end: () => enterPortal('end_portal', 'the_end'),
  dragon: dragonCombat,
  explore,
};

async function execute(skill) {
  const action = Object.hasOwn(actions, skill) ? actions[skill] : null;
  if (!action) return { status: 'unsupported', steps: 1, detail: 'Skill is unavailable', ...observe() };
  if (evidence(skill, inventory())) return { status: 'success', steps: 1, detail: 'Goal already observed', ...observe() };
  const initialInventory = JSON.stringify(inventory());
  const deadline = Date.now() + 16000;
  const details = [];
  do {
    try {
      const counts = inventory();
      details.push(await eatIfNeeded(counts) ? 'Ate food' : await action(counts));
    } catch (error) {
      bot.clearControlStates();
      details.push(error.message);
      return { status: 'failed', steps: details.length, detail: details.join('. '), ...observe() };
    }
  } while (!evidence(skill, inventory()) && Date.now() < deadline && details.length < 8 &&
    (details.length < 2 || details.at(-1) !== details.at(-2) ||
      /^(Moved|Attacked|Approached|Fired|Placed|Collected)/.test(details.at(-1))));
  const complete = evidence(skill, inventory());
  const progress = initialInventory !== JSON.stringify(inventory()) || details.some(detail =>
    /^(Moved toward shore|Moved while searching|Moved in the observed|Observed the Eye|Attacked|Approached|Fired)/.test(detail));
  return { status: complete ? 'success' : progress ? 'progress' : 'blocked',
    steps: details.length, detail: details.join('. '), ...observe() };
}

function scanTargets(kind) {
  const found = new Map();
  const origin = bot.entity.position;
  for (const pitch of [0, -.2, .2, -.42, .42, -.65, .65, -1, 1]) {
    for (let i = 0; i < 40; i++) {
      const block = ray(20, i * Math.PI / 20, pitch);
      if (!block || !(kind === 'any_log' ? logName(block.name) : block.name === kind)) continue;
      found.set(block.position.toString(), block);
    }
  }
  // Rays are fast for broad surfaces; explicit candidate rays catch small
  // visible gaps and targets that fall between fixed angular samples.
  if (found.size < 6) {
    const matches = block => kind === 'any_log' ? logName(block.name) : block.name === kind;
    const eye = origin.offset(0, bot.entity.eyeHeight || 1.62, 0);
    for (const point of bot.findBlocks({matching: matches, maxDistance: 48, count: 128})) {
      if (found.has(point.toString()) || inaccessibleTargets.has(targetKey({position: point}))) continue;
      const hit = visibleHit(point, eye, 48);
      if (hit) found.set(point.toString(), hit);
      if (found.size >= 12) break;
    }
  }
  const now = Date.now();
  for (const [key, expires] of inaccessibleTargets) {
    if (expires <= now) inaccessibleTargets.delete(key);
  }
  const previous = new Map(observedTargets.filter(target => target.dimension === dimension())
    .map(target => [target.position.toString(), target]));
  observedTargets = [...found.values()].filter(block => !inaccessibleTargets.has(targetKey(block))).sort((a,b) =>
    origin.distanceTo(a.position) - origin.distanceTo(b.position)).slice(0, 6)
    .map(block => {
      const prior = previous.get(block.position.toString());
      return {id: prior?.kind === block.name ? prior.id : 'b' + (++targetSequence),
        kind: block.name, dimension: dimension(), position: block.position.clone()};
    });
  return observedTargets.length;
}

function visibleCanopy() {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const positions = bot.findBlocks({
    matching: block => /_leaves$/.test(block.name), maxDistance: 48, count: 64
  });
  return positions.find(point => visibleHit(point, eye, 48));
}

function resolveTarget(id) {
  if (id === 'nearest') {
    observedTargets = observedTargets.filter(item => item.dimension === dimension() &&
      bot.blockAt(item.position)?.name === item.kind);
  }
  const target = id === 'nearest' ? observedTargets[0] : observedTargets.find(item => item.id === id);
  if (!target || target.dimension !== dimension())
    throw new Error('No target with that id in this dimension; scan again');
  if (bot.blockAt(target.position)?.name !== target.kind)
    throw new Error('Target is no longer a ' + target.kind + ' block; scan again for a current target');
  return target;
}

async function clearObstacle(target) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const center = target.position.offset(.5,.5,.5);
  if (eye.distanceTo(center) > 8) throw new Error('No nearby target to clear a route toward');
  await bot.lookAt(center, true);
  const block = ray(4.5);
  if (!block || block.position.equals(target.position)) throw new Error('No obstruction in line to target');
  await removeObstruction(block);
  return 'Cleared ' + block.name + ' toward ' + target.kind;
}

async function removeObstruction(block) {
  if (!naturalObstruction.test(block.name) || !bot.canDigBlock(block))
    throw new Error('No reachable removable obstruction in line to target');
  const feet = bot.entity.position.floored();
  if (block.position.x === feet.x && block.position.z === feet.z && block.position.y < feet.y)
    throw new Error('Refusing to clear the block supporting the player');
  for (const offset of [[1,0,0],[-1,0,0],[0,0,1],[0,0,-1],[0,1,0],[0,-1,0]]) {
    const neighbor = bot.blockAt(block.position.offset(...offset));
    if (!neighbor || liquid(neighbor) || neighbor.getProperties()?.waterlogged)
      throw new Error('Obstruction borders liquid or unknown terrain');
    if (offset[1] === 1 && /^(sand|red_sand|gravel)$/.test(neighbor.name))
      throw new Error('Obstruction supports a falling block');
  }
  await selectHarvestTool(block);
  if (bot.digTime(block) > 4000) throw new Error('Obstruction requires a faster tool');
  await breakVisible(block.position);
  const after = bot.blockAt(block.position);
  if (!after || after.type === block.type) throw new Error('Obstruction removal was not observed');
}

async function selectHarvestTool(block) {
  const allowed = bot.registry.blocks[block.type]?.harvestTools;
  if (!allowed) return;
  // Save the last high-tier tool for blocks that require it.
  if (bot.heldItem?.name !== 'stone_pickaxe' && bot.inventory.items().some(item => item.name === 'iron_pickaxe')) {
    const spare = bot.inventory.items().find(item => item.name === 'stone_pickaxe' && allowed[item.type]);
    if (spare) return bot.equip(spare, 'hand');
  }
  if (allowed[bot.heldItem?.type]) return;
  const usable = bot.inventory.items().filter(item => allowed[item.type]);
  if (!usable.length) {
    const names = Object.keys(allowed).map(id => bot.registry.items[id]?.name).filter(Boolean);
    throw new Error(block.name + ' needs a compatible tool to produce drops: ' + names.join(', '));
  }
  await bot.equip(usable[0], 'hand');
}

function supportsPlayer(block) {
  const p = bot.entity.position;
  return Math.abs(p.y - (block.position.y + 1)) < .2 &&
    p.x + .29 > block.position.x && p.x - .29 < block.position.x + 1 &&
    p.z + .29 > block.position.z && p.z - .29 < block.position.z + 1;
}

async function excavate({ horizontal = false, continuous = false, headingOverride = null } = {}) {
  const feet = bot.entity.position.floored();
  if (feet.y <= 5 || bot.entity.isInWater || !bot.entity.onGround) {
    throw new Error('Stair requires stable dry ground above Y=5; move to shore or solid ground');
  }
  const current = Math.round(bot.entity.yaw / (Math.PI/2)) * Math.PI/2;
  const yaw = headingOverride !== null ? headingOverride : continuous && excavationHeading?.dimension === dimension()
    ? excavationHeading.yaw : current;
  const diggable = /^(stone|andesite|diorite|granite|dirt|coarse_dirt|grass_block|gravel|sand|cobblestone)$/;
  const stages = (headingOverride !== null ? [0] : horizontal ? [0, 1, -1] : [0, 1, -1, 2]).map(turn => {
    const heading = yaw + turn * Math.PI / 2;
    const front = feet.offset(Math.round(-Math.sin(heading)), 0, Math.round(-Math.cos(heading)));
    const destination = horizontal ? front : front.offset(0,-1,0);
    const positions = horizontal ? [front.offset(0,1,0),front] : [front.offset(0,1,0),front,destination];
    return {front, positions, destination, heading};
  });
  const route = stages.find(({destination, positions}) => {
    const landing = bot.blockAt(destination.offset(0,-1,0));
    if (landing?.boundingBox !== 'block' || liquid(landing) ||
        (horizontal && headingOverride === null && tunnelLandings.has(dimension() + ':' + destination))) return false;
    return positions.every(point => {
      const block = bot.blockAt(point);
      const tools = block && bot.registry.blocks[block.type]?.harvestTools;
      const hasTool = !tools || bot.inventory.items().some(item => tools[item.type]);
      return block && hasTool &&
        (block.boundingBox === 'empty' || diggable.test(block.name) || /_ore$/.test(block.name)) &&
        [[0,0,0], ...adjacentOffsets].every(delta => {
          const adjacent = bot.blockAt(point.offset(...delta));
          return adjacent && !liquid(adjacent) && !adjacent.getProperties()?.waterlogged &&
            adjacent.name !== 'powder_snow';
        });
    });
  });
  // A shaft can end above a cave or water. Try a dry lateral landing with
  // the same clearance checks before asking the planner to abandon the site.
  if (!route && continuous && !horizontal && headingOverride === null) {
    return excavate({horizontal: true, continuous: true});
  }
  if (!route) throw new Error('No safe ' + (horizontal ? 'horizontal tunnel' : 'stair') +
    ' direction here; move to a new dry excavation site');
  const {front, positions, destination, heading} = route;
  if (continuous) tunnelLandings.add(dimension() + ':' + feet);
  for (const point of positions) {
    const block = bot.blockAt(point);
    if (block.boundingBox === 'empty') continue;
    await selectHarvestTool(block);
    if (!bot.canDigBlock(block) || bot.digTime(block) > 6000) throw new Error('Equip a suitable tool for staircase');
    if (!await aimAt(point)) throw new Error('Stair block is obstructed');
    await breakVisible(point);
    if (bot.blockAt(point)?.boundingBox !== 'empty') throw new Error('Stair excavation was not observed');
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    await bot.lookAt(front.offset(.5, bot.entity.position.y - front.y + 1.62, .5), true);
    const center = front.offset(.5, bot.entity.position.y - front.y, .5);
    const distance = center.distanceTo(bot.entity.position);
    if (distance > .18) await walk(Math.max(2, Math.min(8, Math.ceil(distance / .16))), false, false);
    await delay(300);
    const now = bot.entity.position;
    if (now.floored().equals(destination)) break;
  }
  if (!bot.entity.position.floored().equals(destination)) {
    throw new Error('Excavation is open but arrival on the intended landing was not observed');
  }
  if (continuous) {
    excavationHeading = { dimension: dimension(), yaw: heading };
    const trail = excavationTrails.get(dimension()) || [];
    if (!trail.length || !trail.at(-1).equals(feet)) trail.push(feet);
    trail.push(destination);
    excavationTrails.set(dimension(), trail);
  }
  return horizontal ? 'Extended horizontal tunnel one block' : 'Descended one stair step';
}

function fuelPreservesRecipe(stock, fuelId, reserve, credit) {
  const item = reserve && bot.registry.itemsByName[reserve.item];
  if (!item) return true;
  const credited = credit && bot.registry.itemsByName[credit.item];
  const projected = credited ? { id: credited.id, count: credit.count } : null;
  if (/^(coal|charcoal|coal_block|lava_bucket|blaze_rod|dried_kelp_block)$/.test(bot.registry.items[fuelId]?.name || '')) {
    // A dedicated fuel can still be a recipe ingredient, e.g. coal in torches.
    const before = new Map(stock);
    if (projected) before.set(projected.id, Math.max(before.get(projected.id) || 0, projected.count));
    if (planCraft(item.id, reserve.count, before, id => bot.recipesAll(id, null, true)).missing) return true;
  }
  return canSpendAfterReserve(stock, fuelId, item.id, reserve.count,
    id => bot.recipesAll(id, null, true), projected);
}

async function retreatFromExcavation() {
  const trail = excavationTrails.get(dimension());
  const current = bot.entity.position.floored();
  if (!trail?.length || current.y >= trail[0].y - 1) return null;
  const nearest = trail.reduce((best, point, index) =>
    point.distanceTo(current) < trail[best].distanceTo(current) ? index : best, 0);
  const destination = trail[Math.max(0, nearest - 5)];
  const destinationCenter = destination.offset(.5,0,.5);
  await approach(destinationCenter, 1, false, { budget: 9000 });
  if (bot.entity.position.distanceTo(destinationCenter) > 2) {
    const next = trail[Math.max(0, nearest - 1)];
    await approach(next.offset(.5,0,.5), 1, false, { budget: 5000 });
    if (bot.entity.position.floored().equals(current)) {
      throw new Error('Cannot backtrack to the recorded excavation route');
    }
  }
  return 'Backtracked along excavation route toward entry';
}

async function atomic(command) {
  const { op } = command;
  switch (op) {
    case 'strategy_tunnel': {
      const angles = {north:0, east:-Math.PI/2, south:Math.PI, west:Math.PI/2};
      if (!(command.direction in angles)) throw new Error('Unknown tunnel direction');
      return excavate({horizontal: command.horizontal, continuous:true, headingOverride:angles[command.direction]});
    }
    case 'cave': {
      const origin = bot.entity.position;
      const candidates = [];
      for (const distance of [4,8,12]) {
        for (let i=0;i<16;i++) {
          const angle = i*Math.PI/8;
          const feet = standableWaypoint(origin.offset(Math.sin(angle)*distance,-1,Math.cos(angle)*distance));
          if (!feet || bot.blockAt(feet)?.skyLight > 8) continue;
          const line = feet.offset(.5,1,.5).minus(origin.offset(0,1.62,0));
          if (cast(origin.offset(0,1.62,0),line.normalize(),line.norm()-.2)) continue;
          candidates.push(feet);
        }
      }
      if (!candidates.length) throw new Error('No visible dry shaded passage');
      const target = candidates.at(-1);
      const result = await approach(target,1,false,{budget:5000});
      if (result.moved < 1) throw new Error('Passage obstructed');
      return 'Explored shaded passage';
    }
    case 'portal': {
      const counts = inventory();
      if (!portalPlan && !await scan(named('nether_portal'), 6) &&
          ((counts.obsidian || 0) < 10 || !counts.flint_and_steel)) {
        throw new Error('Portal needs 10 obsidian and flint and steel, or a nearby active portal');
      }
      return buildPortal(counts);
    }
    case 'stair':
      return excavate();
    case 'excavate': {
      if (command.target && scanTargets(command.target)) {
        // Only divert for ore already within interaction range. Distant
        // exposed veins can be handled by normal scan/navigation on recovery.
        for (const target of observedTargets.slice()) {
          if (supportsPlayer(target) || !visibleHit(target.position)) continue;
          try {
            const detail = await atomic({ op: 'dig', target: target.id });
            try {
              await atomic({ op: 'pickup' });
            } catch (error) {
              return { detail: detail + '; ' + error.message };
            }
            return detail + '; collected drop';
          } catch {
            // A visible vein can still be underfoot or border fluid.
            // Proceed with safe excavation if another face isn't viable.
          }
        }
      }
      return excavate({horizontal: bot.entity.position.y <= command.level, continuous: true});
    }
    case 'retreat':
      return await retreatFromExcavation() || 'Already at excavation entry';
    case 'gather': {
      if (command.target === 'any_log') {
        const backtrack = await retreatFromExcavation();
        if (backtrack) return backtrack;
      }
      if (scanTargets(command.target)) {
        const target = observedTargets.find(candidate => targetKey(candidate) === gatheringTarget)
          || resolveTarget('nearest');
        const key = targetKey(target);
        if (gatheringTarget !== key) gatheringMisses = 0;
        gatheringTarget = key;
        const start = bot.entity.position;
        const before = start.distanceTo(target.position);
        if (before > 16) {
          const horizontal = point => Math.hypot(point.x - target.position.x, point.z - target.position.z);
          const previousDistance = horizontal(start);
          const heading = Math.atan2(start.x - target.position.x, start.z - target.position.z);
          await approach(target.position, 2, true, { budget: 6500 });
          if (previousDistance - horizontal(bot.entity.position) < .5) {
            await bot.look(heading, 0, true);
            if (await walk(12) < .45) await explore(heading);
          }
          const progress = previousDistance - horizontal(bot.entity.position);
          if (progress >= .5) {
            gatheringMisses = 0;
            return 'Moved ' + progress.toFixed(1) + ' blocks closer to visible ' + target.kind;
          }
          gatheringMisses++;
          if (gatheringMisses >= 2) {
            inaccessibleTargets.set(key, Date.now() + 90000);
            gatheringTarget = null;
            return 'No progress toward visible ' + target.kind + '; switching candidates';
          }
          return 'Attempted detour toward visible ' + target.kind + '; approach not yet confirmed';
        }
        try {
          await atomic({op:'navigate', target:target.id});
          const detail = await atomic({op:'dig', target:target.id});
          gatheringTarget = null;
          try {
            await atomic({op:'pickup'});
            return detail + '; verified pickup';
          } catch (error) {
            return detail + '; drop not collected, continue gathering: ' + error.message;
          }
        } catch (error) {
          inaccessibleTargets.set(targetKey(target), Date.now() + 90000);
          gatheringTarget = null;
          throw error;
        }
      }
      const point = command.target === 'any_log' && visibleCanopy();
      const heading = point ? Math.atan2(bot.entity.position.x - point.x,
        bot.entity.position.z - point.z) : null;
      const detail = await explore(heading);
      if (detail === 'Movement was obstructed') throw new Error(detail);
      return point ? 'Advanced toward visible canopy; trunk still unconfirmed' : detail;
    }
    case 'inspect':
      return 'Observation refreshed';
    case 'probe': {
      // Names of the blocks at feet-relative offsets, used by the descent skill
      // to stop above lava or water before digging.
      const feet = bot.entity.position.floored();
      const offsets = Array.isArray(command.offsets) ? command.offsets.slice(0, 6) : [[0, -1, 0], [0, -2, 0]];
      const blocks = offsets.map(offset => {
        const block = bot.blockAt(feet.offset(offset[0] | 0, offset[1] | 0, offset[2] | 0));
        return block ? block.name : null;
      });
      return { detail: 'Below: ' + blocks.join(', '), blocks };
    }
    case 'recipes': {
      // Ingredient tree straight from the game registry: the planner supplies
      // the counts, the engine never hardcodes a recipe.
      const item = bot.registry.itemsByName[command.item];
      if (!item) return {detail: 'Unknown item ' + command.item, recipeUnavailable: true};
      const available = bot.recipesFor(item.id, null, 1, true);
      const [recipe] = available.length ? available : bot.recipesAll(item.id, null, true);
      if (!recipe) return {detail: 'No crafting recipe for ' + command.item, recipeUnavailable: true};
      const inventoryOnly = bot.recipesAll(item.id, null, null).length > 0;
      const ingredients = recipe.delta.filter(entry => entry.count < 0)
        .map(entry => ({ name: bot.registry.items[entry.id].name, count: -entry.count }));
      return { detail: 'Recipe for ' + command.item, ingredients,
        requiresTable: !inventoryOnly, result: command.item,
        resultCount: recipe.result.count };
    }
    case 'smelt': {
      // Generic furnace use: the plan names the input, the fuel and the count.
      const input = bot.registry.itemsByName[command.item];
      const fuel = bot.registry.itemsByName[command.fuel];
      if (!input || !fuel) throw new Error('Unknown smelting item');
      const count = command.count;
      if (!Number.isInteger(count) || count < 1 || count > 64) throw new Error('Invalid smelting count');
      const actionDeadline = Date.now() + 39000;
      const block = await utility('furnace');
      if (!block) throw new Error('A reachable furnace is required');
      const furnace = await bot.openFurnace(block);
      const before = inventory();
      const outputs = new Set();
      const countInWindow = id => furnace.items().filter(item => item.type === id)
        .reduce((total, item) => total + item.count, 0);
      let collected = 0;
      let problem = '';
      const deadline = Math.min(actionDeadline, Date.now() + 27000);
      try {
        const existing = furnace.inputItem();
        if (existing && existing.type !== input.id) throw new Error('Furnace contains a different input');
        const key = targetKey(block);
        if (furnace.outputItem() && furnaceInputs.get(key) !== input.id) {
          throw new Error('Furnace has unbound output; clear it before starting another batch');
        }
        furnaceInputs.set(key, input.id);
        while (Date.now() < deadline && collected < count && !died) {
          const output = furnace.outputItem();
          if (output) {
            outputs.add(output.name);
            const previous = countInWindow(output.type);
            await furnace.takeOutput();
            collected += Math.max(0, countInWindow(output.type) - previous);
            if (collected >= count) break;
          }
          if (!furnace.inputItem() && !furnace.outputItem()) {
            const available = countInWindow(input.id);
            if (!available) break;
            await furnace.putInput(input.id, null, Math.min(available, count - collected));
          }
          if (!furnace.fuelItem() && !(furnace.fuelSeconds > 0) && countInWindow(fuel.id)) {
            const stock = new Map(furnace.items().map(item => [item.type, countInWindow(item.type)]));
            if (fuelPreservesRecipe(stock, fuel.id, command.reserve, command.credit)) {
              await furnace.putFuel(fuel.id, null, 1);
            } else {
              problem = 'Fuel is reserved for a later recipe; use another fuel';
              break;
            }
          }
          await delay(400);
        }
      } catch (error) {
        problem = error.message;
      } finally {
        if (bot.currentWindow === furnace) await bot._syncWindow(furnace).catch(() => {});
        furnace.close();
      }
      await delay(250);
      const after = inventory();
      const verified = [...outputs].reduce((sum, name) =>
        sum + Math.max(0, (after[name] || 0) - (before[name] || 0)), 0);
      if (!verified) throw new Error(problem || 'No furnace output collected within this attempt');
      return { detail: 'Collected ' + verified + ' furnace output; requested ' + count,
        collected: verified };

    }
    case 'scan':
      if (typeof command.block !== 'string') throw new Error('Provide a block name to scan');
      const matches = scanTargets(command.block);
      return { detail: 'Observed ' + matches + ' matching targets', matches };
    case 'explore': {
      const detail = await explore();
      if (detail === 'Movement was obstructed') throw new Error(detail);
      return detail;
    }
    case 'navigate': {
      const target = resolveTarget(command.target);
      try {
        return (await reach(target)).detail;
      } catch (error) {
        inaccessibleTargets.set(targetKey(target), Date.now() + 90000);
        observedTargets = observedTargets.filter(candidate => candidate.id !== target.id);
        throw error;
      }
    }
    case 'clear': {
      const result = await clearObstacle(resolveTarget(command.target));
      inaccessibleTargets.clear();
      return result;
    }
    case 'dig': {
      const target = resolveTarget(command.target);
      if (!await aimAt(target.position)) throw new Error('Target outside visible digging reach');
      return atomic({op:'mine'});
    }
    case 'pickup': {
      const source = pendingPickup?.dimension === dimension() && Date.now() - pendingPickup.time < 15000
        ? pendingPickup : null;
      const before = source?.inventory || inventory();
      const gained = () => Object.entries(inventory()).some(([name,count]) => count > (before[name] || 0));
      const confirmed = () => {
        if (!gained()) return false;
        pendingPickup = null;
        return true;
      };
      await delay(450);
      if (confirmed()) return 'Verified inventory change';
      const drop = bot.nearestEntity(entity => entity.name === 'item' && entityVisible(entity) &&
        (!source || entity.position.distanceTo(source.position) < 5));
      if (!drop) throw new Error('No visible drop nearby');
      const point = drop.position.clone();
      await approach(point, 1);
      if (!gained()) {
        await bot.lookAt(point.offset(0, bot.entity.eyeHeight || 1.62, 0), true);
        if (bot.entity.position.distanceTo(point) <= 3) await walk(8, false);
        await delay(500);
      }
      if (!confirmed()) throw new Error('Pickup has not been observed');
      return 'Verified inventory change';
    }
    case 'look': {
      const { yaw, pitch } = command;
      if (!Number.isFinite(yaw) || Math.abs(yaw) > 180 ||
          !Number.isFinite(pitch) || Math.abs(pitch) > 85) throw new Error('Invalid look angles');
      await bot.look(bot.entity.yaw + yaw * Math.PI / 180, -pitch * Math.PI / 180, true);
      return 'Turned';
    }
    case 'move':
      if (!Number.isInteger(command.ticks) || command.ticks < 1 || command.ticks > 20 ||
          typeof command.jump !== 'boolean') throw new Error('Invalid movement');
      const heading = bot.entity.yaw;
      if (await walk(command.ticks, command.jump) < 0.1) {
        const detail = await recoverBlockedMovement([heading]);
        if (detail === 'Movement was obstructed') throw new Error(detail);
        return detail;
      }
      blockedMovementCell = null;
      return 'Moved';
    case 'equip':
      if (typeof command.item !== 'string' || !await equip([command.item]))
        throw new Error('Item unavailable');
      return 'Equipped ' + command.item;
    case 'craft':
      if (typeof command.item !== 'string' || typeof command.table !== 'boolean')
        throw new Error('Invalid recipe request');
      const before = inventory()[command.item] || 0;
      const detail = await craft(command.item, command.count || 1, command.outputUnits === true);
      if ((inventory()[command.item] || 0) <= before || !detail.startsWith('Crafted ')) throw new Error(detail);
      return detail;
    case 'mine': {
      const block = ray();
      if (!block || !bot.canDigBlock(block)) throw new Error('No mineable block at crosshair');
      if (bot.entity.isInWater) throw new Error('Move to shore or surface before dry-land mining');
      if (supportsPlayer(block)) throw new Error('Use a stair or move off the block before mining the floor');
      if (adjacentOffsets.some(delta => {
        const neighbor = bot.blockAt(block.position.offset(...delta));
        return !neighbor || liquid(neighbor) || neighbor.getProperties()?.waterlogged;
      })) throw new Error('Block borders liquid or unknown terrain; excavate from another position');
      await selectHarvestTool(block);
      if (bot.digTime(block) > 15000) throw new Error('Block takes too long to mine with the available tool');
      const before = inventory();
      await breakVisible(block.position);
      pendingPickup = { dimension: dimension(), time: Date.now(), inventory: before,
        position: block.position.offset(.5,.5,.5) };
      return 'Broke ' + block.name;
    }
    case 'attack': {
      if (!Number.isInteger(command.target)) throw new Error('Invalid target ID');
      const target = bot.entities[command.target];
      if (!target || !entityVisible(target) || bot.entity.position.distanceTo(target.position) > 3.2)
        throw new Error('Target outside visible melee range');
      await bot.lookAt(target.position.offset(0, target.height * 0.55, 0), true);
      if (!bot.entities[target.id] || !entityVisible(target) ||
          bot.entity.position.distanceTo(target.position) > 3.2) throw new Error('Target moved out of reach');
      bot.attack(target);
      await delay(650);
      return 'Attack sent to ' + target.name + '; hit not confirmed';
    }
    case 'place_near': {
      if (!bot.registry.blocksByName[command.item]) throw new Error('Expected a placeable block');
      const after = await placeUtility(command.item);
      if (!after) throw new Error('No safe placement after trying alternative cells and clearing natural obstructions');
      return 'Placed ' + after.name;
    }
    case 'place': {
      const support = ray();
      const offset = faceOffsets[support?.face];
      if (!offset || !bot.heldItem) throw new Error('Placement requires a held block and a visible face');
      const face = new Vec3(...offset);
      const position = support.position.plus(face);
      const name = bot.heldItem.name;
      const occupant = bot.blockAt(position);
      if (occupant && !airBlocks.has(occupant.name) && !placementOverlapsPlayer(position)) {
        const hit = await aimAt(position);
        if (!hit) throw new Error('Placement obstruction is not visible');
        await removeObstruction(hit);
        if (!await equip([name])) throw new Error('Placement item unavailable after clearing');
      }
      const after = await placeVerified(support, face);
      return 'Placed ' + after.name;
    }
    case 'interact': {
      const block = ray();
      if (!block) throw new Error('No block in reach');
      await bot.activateBlock(block);
      return 'Interaction sent to ' + block.name + '; effect not confirmed';
    }
    case 'use':
      if (!bot.heldItem) throw new Error('No held item');
      bot.activateItem();
      try { await delay(400); } finally { bot.deactivateItem(); }
      return 'Use sent; effect not confirmed';
    default:
      throw new Error('Unknown atomic action');
  }
}

const lines = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
async function run() {
  for await (const line of lines) {
    let request;
    try {
      request = JSON.parse(line);
      if (!ready) throw new Error('Minecraft bot has not spawned');
      if (request.op === 'observe') emit(observe());
      else if (request.op === 'chat_hint') {
        emit({instruction: chatHint});
        chatHint = null;
      }
      else if (died) emit({status:'failed',steps:0,detail:'Episode ended on player death',...observe()});
      else if (request.op === 'atomic') {
        acting = true;
        if (idleSurfacing) bot.setControlState('jump', false);
        idleSurfacing = false;
        const receipt = await atomic(request.command);
        emit({ status: 'success', steps: 1, ...observe(),
          ...(typeof receipt === 'string' ? {detail: receipt} : receipt) });
      }
      else if (request.op === 'execute') emit(await execute(request.skill));
      else emit({ error: 'Unknown operation' });
    } catch (error) {
      bot.clearControlStates();
      if (['execute', 'atomic'].includes(request?.op)) emit({ status: 'failed', steps: 1, detail: error.message, ...observe() });
      else emit({ error: error.message });
    } finally {
      acting = false;
    }
  }
  bot.clearControlStates();
  bot.quit();
}
run().catch(error => {
  process.stderr.write(error.message + '\n');
  process.exitCode = 1;
});


