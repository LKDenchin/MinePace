'use strict';

// Plan against a copy of inventory. Failed alternatives never consume stock.
function planCraft(item, count, inventory, lookup, extra = []) {
  let budget = 1200;
  function produce(id, amount, stock, ancestors, suppliedRecipes) {
    if (--budget < 0 || ancestors.has(id) || ancestors.size >= 8) {
      return { missing: new Map([[id, amount]]) };
    }
    let best;
    for (const recipe of suppliedRecipes ?? lookup(id)) {
      if (--budget < 0) break;
      const batches = Math.ceil(amount / recipe.result.count);
      const next = new Map(stock);
      const actions = [];
      const shortages = [];
      const required = new Map();
      for (const entry of recipe.delta) {
        if (entry.count < 0) required.set(entry.id, (required.get(entry.id) || 0) - batches * entry.count);
      }
      for (const [ingredient, quantity] of required) {
        const available = next.get(ingredient) || 0;
        next.set(ingredient, Math.max(0, available - quantity));
        if (available < quantity) shortages.push([ingredient, quantity - available]);
      }
      const missing = new Map();
      for (const [ingredient, quantity] of shortages) {
        const result = produce(ingredient, quantity, next, new Set([...ancestors, id]));
        if (result.missing) {
          for (const [material, deficit] of result.missing) {
            missing.set(material, (missing.get(material) || 0) + deficit);
          }
        } else {
          for (const [material, remaining] of result.stock) next.set(material, remaining);
          actions.push(...result.actions);
        }
      }
      if (missing.size) {
        const deficit = [...missing.values()].reduce((sum, value) => sum + value, 0);
        if (!best || deficit < best.deficit) best = { missing, deficit };
        continue;
      }
      for (const entry of recipe.delta) {
        if (entry.count > 0) next.set(entry.id, (next.get(entry.id) || 0) + batches * entry.count);
      }
      next.set(id, (next.get(id) || 0) - amount);
      return { stock: next, actions: [...actions, { recipe, batches }] };
    }
    return best || { missing: new Map([[id, amount]]) };
  }

  let stock = new Map(inventory);
  const actions = [];
  for (const dependency of extra) {
    const available = stock.get(dependency) || 0;
    if (available) stock.set(dependency, available - 1);
    else {
      const result = produce(dependency, 1, stock, new Set(), lookup(dependency).filter(recipe => !recipe.requiresTable));
      if (result.missing) return result;
      stock = result.stock;
      actions.push(...result.actions);
    }
  }
  const result = produce(item, count, stock, new Set());
  if (result.missing) return result;
  return { actions: [...actions, ...result.actions] };
}

function canSpendAfterReserve(stock, spentId, reserveId, count, lookup, credit = null) {
  const projected = new Map(stock);
  if (credit) projected.set(credit.id, Math.max(projected.get(credit.id) || 0, credit.count));
  if ((projected.get(spentId) || 0) < 1) return false;
  projected.set(spentId, projected.get(spentId) - 1);
  return !planCraft(reserveId, count, projected, lookup).missing;
}

module.exports = { planCraft, canSpendAfterReserve };
