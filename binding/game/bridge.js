#!/usr/bin/env node
/*
 * Local Mineflayer adapter. Its perception boundary is bot.blockAtCursor():
 * no chunk enumeration, world scans, map APIs, or server-side coordinate queries.
 * stdin/stdout are newline-delimited JSON; diagnostics go to stderr.
 */
'use strict';

const readline = require('node:readline');
const mineflayer = require('mineflayer');
const { Vec3 } = require('vec3');

const [host = '127.0.0.1', rawPort = '25565', username = 'minepace'] = process.argv.slice(2);
const bot = mineflayer.createBot({ host, port: Number(rawPort), username, version: false });
let tick = 0;
let ready = false;
let busy = Promise.resolve();
const ids = new Map();
let nextId = 1;

bot.on('physicsTick', () => { tick += 1; });
bot.on('error', e => process.stderr.write(`[minepace] ${e.message}\n`));
bot.on('kicked', reason => process.stderr.write(`[minepace] kicked: ${JSON.stringify(reason)}\n`));
bot.once('spawn', () => { ready = true; emit({ event: 'ready', tick }); });

function inventory() {
  const out = {};
  for (const item of bot.inventory.items()) out[item.name] = (out[item.name] || 0) + item.count;
  return out;
}

function localId(block) {
  const key = `${block.position.x},${block.position.y},${block.position.z}`;
  if (!ids.has(key)) ids.set(key, `b${nextId++}`);
  return ids.get(key);
}

function rayBlock() {
  const { position, eyeHeight, yaw, pitch } = bot.entity;
  const cp = Math.cos(pitch);
  const direction = new Vec3(-Math.sin(yaw) * cp, Math.sin(pitch), -Math.cos(yaw) * cp);
  return bot.world.raycast(position.offset(0, eyeHeight, 0), direction, 4.5);
}

function visibleTrack() {
  const block = rayBlock();
  if (!block || block.name === 'air' || block.boundingBox === 'empty') return [];
  const p = bot.entity.position;
  const dist = p.distanceTo(block.position.offset(0.5, 0.5, 0.5));
  return [{ identifier: localId(block), kind: block.name, seen_at: tick,
    reachable: dist <= 4.5, distance: Number(dist.toFixed(2)) }];
}

function observe() {
  return { tick, inventory: inventory(), position: {
    x: Number(bot.entity.position.x.toFixed(2)), y: Number(bot.entity.position.y.toFixed(2)),
    z: Number(bot.entity.position.z.toFixed(2)) }, tracks: visibleTrack() };
}

function emit(value) { process.stdout.write(`${JSON.stringify(value)}\n`); }
function waitTicks(n) { return new Promise(resolve => {
  const target = tick + Math.max(1, Math.min(40, Number(n) || 1));
  const check = () => tick >= target ? resolve() : setTimeout(check, 10);
  check();
}); }

async function handle(msg) {
  if (!ready) throw new Error('bot is not spawned yet');
  if (msg.op === 'observe') return { ok: true, ...observe() };
  if (msg.op === 'wait') { await waitTicks(msg.ticks); return { ok: true, ...observe() }; }
  if (msg.op === 'explore') {
    const yaw = Number.isFinite(msg.yaw) ? msg.yaw : bot.entity.yaw + Math.PI / 3;
    const pitch = Number.isFinite(msg.pitch) ? msg.pitch : 0;
    await bot.look(yaw, Math.max(-1.45, Math.min(1.45, pitch)), true);
    const duration = Math.max(1, Math.min(12, Number(msg.ticks) || 4));
    bot.setControlState('forward', true);
    await waitTicks(duration);
    bot.setControlState('forward', false);
    await waitTicks(1);
    return { ok: true, ...observe() };
  }
  if (msg.op === 'mine') {
    const tracks = visibleTrack();
    const target = tracks.find(t => t.identifier === msg.track_id && t.seen_at === tick && t.reachable);
    if (!target) return { ok: false, error: 'track is not currently visible and reachable', ...observe() };
    const block = rayBlock();
    if (!block || localId(block) !== target.identifier) return { ok: false, error: 'ray target changed', ...observe() };
    await bot.dig(block);
    await waitTicks(1);
    return { ok: true, mined: target.identifier, kind: target.kind, ...observe() };
  }
  if (msg.op === 'stop') { bot.quit('adapter stopped'); return { ok: true }; }
  throw new Error(`unknown operation: ${msg.op}`);
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', line => {
  let msg;
  try { msg = JSON.parse(line); } catch { emit({ ok: false, error: 'invalid JSON' }); return; }
  busy = busy.then(async () => {
    try { emit(await handle(msg)); }
    catch (e) { bot.clearControlStates(); emit({ ok: false, error: e.message, ...((ready && bot.entity) ? observe() : {}) }); }
  });
});
rl.on('close', () => { bot.clearControlStates(); bot.quit('stdin closed'); });
