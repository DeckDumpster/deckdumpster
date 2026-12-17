/* card-list-view.js — how the binder, box and batch pages sort a list of cards and group it
   into sections. */

// The deck builder's categories, in its order (crack_pack_server._categorize_card_type).
const CARD_TYPE_ORDER = ['Creatures', 'Planeswalkers', 'Instants', 'Sorceries',
                         'Enchantments', 'Artifacts', 'Lands', 'Other'];

function cardTypeGroup(typeLine) {
  const tl = (typeLine || '').toLowerCase();
  if (!tl) return 'Other';
  for (const [word, group] of [['creature', 'Creatures'], ['planeswalker', 'Planeswalkers'],
      ['instant', 'Instants'], ['sorcery', 'Sorceries'], ['enchantment', 'Enchantments'],
      ['artifact', 'Artifacts'], ['land', 'Lands']]) {
    if (tl.includes(word)) return group;
  }
  return 'Other';
}

/* ── Sorting and grouping a list of cards ──
   A card here is a cube line or deck card: name, cmc, rarity, colors (list), type_line,
   set_code and collector_number (null with no printing), price, and counts (cube, deck)
   or status (a binder's copy). */
const CARD_RARITY_RANK = { common: 0, uncommon: 1, rare: 2, mythic: 3 };
const cardByName = (a, b) => a.name.localeCompare(b.name);
const cardNum = (v, missing) => (v == null ? missing : v);
// A card's colour class: its one colour W U B R G, else M (several) or C (none).
function cardColorClass(c) {
  const colors = c.colors || [];
  return colors.length === 0 ? 'C' : colors.length > 1 ? 'M' : colors[0];
}
// W U B R G single-coloured (0-4), then multicoloured, then colourless.
const cardColorRank = c => 'WUBRGMC'.indexOf(cardColorClass(c));
// The numeric value of the leading digits, then the whole string: 9 < 10 < 10a.
function cardNumberCompare(a, b) {
  const lead = s => { const m = /^\d+/.exec(s); return m ? parseInt(m[0], 10) : Infinity; };
  const x = a || '', y = b || '';
  return lead(x) - lead(y) || (x < y ? -1 : x > y ? 1 : 0);
}
const cardBySetThenNumber = (a, b) => (a.set_code == null) - (b.set_code == null)
  || (a.set_code || '').localeCompare(b.set_code || '')
  || cardNumberCompare(a.collector_number, b.collector_number);

const CARD_SORTS = [['mv', 'Mana value'], ['name', 'Name'], ['type', 'Type'], ['rarity', 'Rarity'],
                    ['color', 'Colour'], ['set', 'Set'], ['cn', 'Collector number'],
                    ['price', 'Price'], ['status', 'Status']];
const CARD_COMPARE = {
  name: cardByName,
  mv: (a, b) => cardNum(a.cmc, 0) - cardNum(b.cmc, 0) || cardByName(a, b),
  type: (a, b) => CARD_TYPE_ORDER.indexOf(cardTypeGroup(a.type_line))
    - CARD_TYPE_ORDER.indexOf(cardTypeGroup(b.type_line)) || cardByName(a, b),
  rarity: (a, b) => cardNum(CARD_RARITY_RANK[a.rarity], -1) - cardNum(CARD_RARITY_RANK[b.rarity], -1)
    || cardByName(a, b),
  color: (a, b) => cardColorRank(a) - cardColorRank(b) || cardByName(a, b),
  set: (a, b) => cardBySetThenNumber(a, b) || cardByName(a, b),
  cn: (a, b) => cardNumberCompare(a.collector_number, b.collector_number) || cardByName(a, b),
  price: (a, b) => cardNum(b.price, -1) - cardNum(a.price, -1) || cardByName(a, b),
  status: (a, b) => cardNum(b.counts && b.counts.to_buy, 0) - cardNum(a.counts && a.counts.to_buy, 0)
    || cardNum(b.counts && b.counts.short, 0) - cardNum(a.counts && a.counts.short, 0)
    || (a.status || '').localeCompare(b.status || '') || cardByName(a, b),
  // Etched, foil, non-foil.
  fin: (a, b) => a.finish.localeCompare(b.finish) || cardByName(a, b),
  // A binder's copies: page then slot, those with no position last.
  position: (a, b) => (a.page == null) - (b.page == null) || a.page - b.page || a.slot - b.slot
    || cardByName(a, b),
};

/* ── Grouping ──
   A card here has colors (list), type_line, cmc, rarity and, for the status grouping,
   lineStatus: one of LINE_STATUSES' values. */
const LINE_STATUSES = [['missing', 'Missing'], ['on-order', 'On order'],
                       ['other-printing', 'Other printing'], ['held', 'Held']];
const CARD_COLOR_SECTIONS = [['W', 'White'], ['U', 'Blue'], ['B', 'Black'], ['R', 'Red'],
  ['G', 'Green'], ['M', 'Multicolour'], ['C', 'Colourless'], ['L', 'Lands']];

const isLand = c => (c.type_line || '').includes('Land');

// Set codes A-Z, with the cards of no printing last.
function cardSetSections(cards) {
  const codes = [...new Set(cards.map(c => c.set_code).filter(code => code != null))]
    .sort((a, b) => a.localeCompare(b));
  return [...codes.map(code => [code, code.toUpperCase()]), ['', 'No printing']];
}

/* `cards` (already in the chosen order) as [{key, label, cards}] sections, grouped by
   'set', 'color', 'type', 'mv', 'rarity' or 'status', in the grouping's own order; empty sections drop. */
function cardSections(cards, groupKey) {
  const [order, keyOf] = {
    set: () => [cardSetSections(cards), c => c.set_code ?? ''],
    color: () => [CARD_COLOR_SECTIONS, c => (isLand(c) ? 'L' : cardColorClass(c))],
    type: () => [CARD_TYPE_ORDER.map(t => [t, t]), c => cardTypeGroup(c.type_line)],
    mv: () => [[0, 1, 2, 3, 4, 5, 6, 7].map(n => [String(n), n === 7 ? 'MV 7+' : `MV ${n}`]),
               c => String(Math.min(Math.floor(c.cmc || 0), 7))],
    rarity: () => [[['mythic', 'Mythic'], ['rare', 'Rare'], ['uncommon', 'Uncommon'],
                    ['common', 'Common'], ['', 'Other']],
                   c => (c.rarity in CARD_RARITY_RANK ? c.rarity : '')],
    status: () => [LINE_STATUSES, c => c.lineStatus],
  }[groupKey]();
  return order.map(([key, label]) => ({ key, label, cards: cards.filter(c => keyOf(c) === key) }))
    .filter(s => s.cards.length);
}
