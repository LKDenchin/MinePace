const assert = require('node:assert/strict');
const { test } = require('node:test');
const { planCraft, canSpendAfterReserve } = require('./craft-plan');
const registry = require('./node_modules/prismarine-registry')('1.16.5');
const { Recipe } = require('./node_modules/prismarine-recipe')(registry);
const id = name => registry.itemsByName[name].id;
const stock = counts => new Map(Object.entries(counts).map(([name, count]) => [id(name), count]));
const plan = (name, count, counts, table = false) =>
  planCraft(id(name), count, stock(counts), ingredient => Recipe.find(ingredient, null),
    table ? [id('crafting_table')] : []);

test('wooden pickaxe reserves planks before allocating sticks', () => {
  assert.ok(plan('wooden_pickaxe', 1, { oak_planks: 4 }).missing);
  const result = plan('wooden_pickaxe', 1, { oak_planks: 4, oak_log: 1 });
  assert.deepEqual(result.actions.map(({recipe}) => recipe.result.id),
    ['oak_planks', 'stick', 'wooden_pickaxe'].map(id));
});

test('a failed plan leaves inventory intact and reserves the workstation', () => {
  const counts = { oak_log: 2 };
  assert.ok(plan('wooden_pickaxe', 1, counts, true).missing);
  assert.deepEqual(counts, { oak_log: 2 });
  const result = plan('wooden_pickaxe', 1, { oak_log: 3 }, true);
  assert.ok(result.actions.some(({recipe}) => recipe.result.id === id('crafting_table')));
});

test('chest and torches use the same recipe planner and batch accounting', () => {
  assert.ok(plan('chest', 1, { birch_log: 3 }, true).actions);
  const result = plan('torch', 9, { charcoal: 3, oak_log: 1 });
  assert.equal(result.actions.at(-1).batches, 3);
});

test('compression cycles terminate and do not introduce materials', () => {
  assert.ok(plan('iron_ingot', 3, {}).missing);
  assert.equal(plan('iron_ingot', 3, { iron_block: 1 }).actions.length, 1);
});

test('fuel spending keeps materials for the downstream tool', () => {
  const lookup = ingredient => Recipe.find(ingredient, null);
  const credit = {id: id('iron_ingot'), count: 3};
  const spend = (fuel, counts) => canSpendAfterReserve(stock(counts), id(fuel),
    id('iron_pickaxe'), 1, lookup, credit);
  assert.equal(spend('oak_planks', {oak_planks: 2}), false);
  assert.equal(spend('oak_planks', {oak_planks: 3}), true);
  assert.equal(spend('stick', {stick: 2}), false);
  assert.equal(spend('coal', {coal: 1, stick: 2}), true);
});
