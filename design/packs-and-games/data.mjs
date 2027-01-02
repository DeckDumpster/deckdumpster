// The invented drafts: real Innistrad boosters dealt by a fixed seed, drafted by players who each lean to two colours.
const LANDS = { W: "Plains", U: "Island", B: "Swamp", R: "Mountain", G: "Forest" };
function dice(seed) { let s = seed; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 2 ** 32); }
function deal(cards, boosters, roll) {
  const pool = {};
  for (const c of cards) (pool[c.rarity] ??= []).push(...Array(["common", "uncommon"].includes(c.rarity) ? 2 : 1).fill(c));
  const take = (r) => pool[r].splice(Math.floor(roll() * pool[r].length), 1)[0];
  const many = (r, n) => Array.from({ length: n }, () => take(r));
  return Array.from({ length: boosters }, () => [...many("common", 11), ...many("uncommon", 3), take(roll() < 1 / 8 ? "mythic" : "rare")]);
}
function draft(cards, seed, leans, each, picks) {
  const roll = dice(seed), n = leans.length, packs = deal(cards, n * each, roll).map((list, i) => ({ id: i + 1, round: Math.floor(i / n) + 1, seat: i % n, cards: list.map((c) => ({ ...c, by: null, pick: null })) }));
  const held = leans.map(() => []);
  for (let round = 0; round < each; round++) for (let turn = 0, pick = 1; turn * picks < 15; turn++, pick++) for (let s = 0; s < n; s++) {
    const at = (((s + (round % 2 ? 1 : -1) * turn) % n) + n) % n, pack = packs[round * n + at];
    const left = pack.cards.filter((c) => c.by === null), score = (c) => (c.colors.every((x) => leans[s].includes(x)) ? 10 : 0) + { common: 0, uncommon: 1, rare: 3, mythic: 4 }[c.rarity];
    for (const c of left.sort((x, y) => score(y) - score(x)).slice(0, picks)) { c.by = s; c.pick = pick; held[s].push(c); }
  }
  const decks = held.map((list, s) => {
    const fits = (c) => (c.colors.every((x) => leans[s].includes(x)) ? 10 : 0) + (c.type.includes("Creature") ? 1 : 0) + (c.rarity === "common" ? 0 : 0.5);
    const sorted = [...list].sort((x, y) => fits(y) - fits(x)), main = sorted.slice(0, 23), side = sorted.slice(23);
    const pips = [...leans[s]].map((x) => [x, main.reduce((t, c) => t + c.cost.split(x).length - 1, 0)]), all = pips.reduce((t, [, k]) => t + k, 0) || 1, first = Math.round((17 * pips[0][1]) / all);
    return { main, side, lands: [[LANDS[leans[s][0]], first], [LANDS[leans[s][1]], 17 - first]], colors: leans[s] };
  });
  return { packs, decks };
}
export function invent(cards) {
  const one = draft(cards, 7, ["GW", "UB"], 3, 2), two = draft(cards, 11, ["BR", "GU", "WR", "WB"], 3, 1);
  const art = (pattern) => cards.find((c) => c.name.startsWith(pattern));
  return { one, two, art: { ritual: art("Bloodline Keeper")?.picture, fang: art("Vampire Interloper")?.picture } };
}
