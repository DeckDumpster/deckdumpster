/* The deck page (/decks/:id), built from the shared parts.

   A deck is its assigned copies; the expected list is a plan. A line is one printing
   in one zone, and the difference between the two is each line's plan standing:
   to buy, on order, short, extra, or not in the plan. */
(function () {
  const $ = id => document.getElementById(id);
  const esc = DD.esc, money = DD.money, ctl = DD.ctable;
  const phone = matchMedia('(max-width: 599px)');
  const DECK_ID = +location.pathname.split('/').filter(Boolean)[1];
  const PARAMS = new URLSearchParams(location.search);

  // A deck's size: 60 in any named format but these two, and none in a format of its own.
  const deckSize = format => ({ commander: 100, jumpstart: 20 })[format] || (DD.DECK_KIND[format] ? 60 : null);
  const ZONES = [['commander', 'Commander'], ['mainboard', 'Mainboard'], ['sideboard', 'Sideboard']];
  const zoneName = z => ZONES.find(([k]) => k === z)[1];
  // What the plan still needs of a line, in the order it needs attention.
  const NEED = { tobuy: ['to buy', 'badge-danger-soft'], ordered: ['on order', 'badge-accent'], short: ['short', 'badge-warn'] };
  const COLOURS = [['W', 'White'], ['U', 'Blue'], ['B', 'Black'], ['R', 'Red'], ['G', 'Green'], ['M', 'Multicolour'], ['C', 'Colourless'], ['L', 'Lands']];
  const BASICS = ['Plains', 'Island', 'Swamp', 'Mountain', 'Forest', 'Wastes'];
  const TYPES = ['Creature', 'Planeswalker', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Battle', 'Land'];
  const front = c => (c.type_line || '').split(' // ')[0].split('—')[0];
  const typeOf = c => TYPES.find(t => front(c).includes(t)) || 'Other';
  const plural = t => t === 'Sorcery' ? 'Sorceries' : t + 's';
  const isBasic = c => BASICS.includes(c.name) || /^Basic Land/.test(c.type_line || '');
  const isLegend = c => /Legendary/.test(front(c)) && /Creature/.test(front(c));
  const colourOf = c => /\bLand\b/.test(front(c)) ? 'L' : !c.colors.length ? 'C' : c.colors.length > 1 ? 'M' : c.colors[0];
  const GROUPS = {
    type: { label: 'Type', key: typeOf, order: [...TYPES, 'Other'], name: plural },
    mv: { label: 'Mana value', key: c => /\bLand\b/.test(front(c)) ? 'Land' : c.cmc >= 7 ? '7+' : String(c.cmc), order: ['0', '1', '2', '3', '4', '5', '6', '7+', 'Land'], name: k => k === 'Land' ? 'Lands' : 'Mana value ' + k },
    colour: { label: 'Colour', key: colourOf, order: COLOURS.map(c => c[0]), name: k => COLOURS.find(c => c[0] === k)[1] },
    rarity: { label: 'Rarity', key: c => c.rarity, order: ['mythic', 'rare', 'uncommon', 'common', 'special', 'bonus'], name: r => r[0].toUpperCase() + r.slice(1) },
    none: { label: 'None', key: () => 'all', order: ['all'], name: () => 'All cards' },
  };
  const SORT_COL = { mv: ['cmc', 'asc', 'Mana value'], name: ['name', 'asc', 'Name'], price: ['price', 'desc', 'Price'], type: ['type', 'asc', 'Type'] };

  const S = {
    tab: PARAMS.get('tab') === 'stats' ? 'stats' : 'cards', view: localStorage.getItem('dd-deck-view') || 'list',
    group: 'type', sort: 'mv', lsort: 'cmc', ldir: 'asc', q: PARAMS.get('q') || '', edit: false, basics: false,
  };
  let DECK, ROWS = [], CARDS = [], EXPECTED = [], COMMANDER, MANA, VALID, COMPLETE, PLAY, EXPORT, COLW = null;
  const FIT = new WeakMap();
  let gridSize;
  // Until the first load ends the controls marked data-waits are disabled, and Add cards is kept.
  let loaded = false, wantsAdd = false;

  // ── Server ──
  async function api(url, method = 'GET', body) {
    let data;
    try {
      data = await DD.fetchJson(url, body === undefined ? { method } : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, 'that');
    } catch (e) {
      throw new Error([e.message, ...(e.data?.details || [])].join('\n'));
    }
    if (data.error) throw new Error([data.error, ...(data.details || [])].join('\n'));
    return data;
  }
  const act = fn => async (...args) => { try { await fn(...args); } catch (e) { DD.toast(e.message); } };
  const details = new Map();
  const detail = id => {
    if (!details.has(id)) {
      // A failed read is not kept: trying again asks again.
      details.set(id, DD.fetchJson(`/api/card/${id}`, undefined, 'this card').catch(e => { details.delete(id); throw e; }));
    }
    return details.get(id);
  };

  // ── Rows ──
  const arr = v => Array.isArray(v) ? v : JSON.parse(v || '[]');
  function toRow(l) {
    return {
      ...l, zone: l.deck_zone, colors: arr(l.colors), set: (l.set_code || '').toUpperCase(), set_code: l.set_code || '',
      cn: l.collector_number ?? '', tcg: l.tcg_price == null ? (l.price ?? null) : +l.tcg_price,
      ck: l.ck_price == null ? null : +l.ck_price, qty: l.quantity, owned: true, need: {}, offlist: false, unplanned: false,
    };
  }
  // One line per printing and zone, counting its copies.
  function byPrinting(list) {
    const rows = new Map();
    for (const c of list) {
      const key = c.printing_id + '|' + c.deck_zone;
      const row = rows.get(key) || { ...c, quantity: 0, copy_ids: [] };
      row.quantity += c.quantity ?? 1;
      row.mixed ||= c.finish !== row.finish;
      if (c.id != null) row.copy_ids.push(c.id);
      rows.set(key, row);
    }
    return [...rows.values()];
  }
  // The lines the deck page draws, from the deck's cards, its plan and its expected list.
  function buildRows(plan) {
    const constructed = DECK.state === 'constructed';
    if (!plan) return byPrinting(CARDS).map(toRow);
    const key = (c, zone) => c.oracle_id + '|' + zone;
    const lines = new Map(plan.lines.map(l => [key(l, l.zone), l]));
    let listed = CARDS;
    let off = plan.not_on_list.map(c => ({ ...c, id: c.copy_id, deck_zone: c.zone, quantity: 1 }));
    if (constructed) {
      // Its cards are its copies; one past its line's quantity, or with no line, is drawn apart.
      const extra = new Set(plan.not_on_list.map(c => c.copy_id));
      const copies = CARDS.filter(c => c.id != null);
      const isOff = c => extra.has(c.id) || !lines.has(key(c, c.deck_zone));
      listed = copies.filter(c => !isOff(c));
      off = copies.filter(isOff);
    }
    const rows = byPrinting(listed).map(toRow);
    if (constructed) {
      const filled = new Set(rows.map(c => key(c, c.zone)));
      for (const l of plan.lines) {
        if (!filled.has(key(l, l.zone))) rows.push(toRow({ ...l, deck_zone: l.zone, quantity: 0, copy_ids: [] }));
      }
    }
    // One of a card's lines says what the card lacks: the first by printing id among
    // those planned there, else the first by printing id.
    const planned = new Set(EXPECTED.map(e => e.printing_id + '|' + e.zone));
    for (const [k, line] of lines) {
      const mine = rows.filter(c => key(c, c.zone) === k).sort((a, b) => a.printing_id.localeCompare(b.printing_id));
      const says = mine.find(c => planned.has(c.printing_id + '|' + c.zone)) || mine[0];
      if (!says) continue;
      const n = line.counts;
      says.lacking = true;
      says.need = { tobuy: n.to_buy, ordered: n.ordered, short: n.short - n.ordered - n.to_buy };
    }
    // Past what the plan asks for, or a card the plan never names.
    const named = new Set(plan.lines.map(l => l.oracle_id));
    return rows.concat(byPrinting(off).map(c => ({ ...toRow(c), offlist: true, unplanned: !named.has(c.oracle_id) })));
  }

  const needOf = c => Object.keys(NEED).find(k => c.need[k] > 0);
  const inZones = () => ZONES.filter(([z]) => ROWS.some(c => c.zone === z));
  const total = () => CARDS.reduce((s, c) => s + (c.quantity ?? 1), 0);

  // The commander group: the commander zone's lines or, with none there, the recorded
  // commander (its own line, or the card alone). Sets COMMANDER, the card the header shows.
  function commanderRows(recorded) {
    const zone = ROWS.filter(c => c.zone === 'commander');
    if (zone.length) {
      const sorted = sortRows(zone);
      COMMANDER = sorted.find(c => c.oracle_id === DECK.commander_oracle_id) || sorted[0];
      return;
    }
    COMMANDER = null;
    if (!recorded) return;
    let row = ROWS.find(c => c.printing_id === recorded.printing_id) || ROWS.find(c => c.oracle_id === recorded.oracle_id);
    if (!row) {
      row = { ...toRow({ ...recorded, colors: recorded.color_identity, deck_zone: 'commander', quantity: 0, copy_ids: [] }), cardOnly: true, rarity: '', cmc: '' };
      ROWS.push(row);
    }
    row.promoted = true;
    COMMANDER = row;
  }

  async function load() {
    const [built, cards, expected, mana, valid, play] = await Promise.all([
      api(`/api/deck-builder/${DECK_ID}`), api(`/api/decks/${DECK_ID}/cards`), api(`/api/decks/${DECK_ID}/expected`),
      api(`/api/deck-builder/${DECK_ID}/mana-analysis`), api(`/api/decks/${DECK_ID}/validate`),
      api(`/api/decks/${DECK_ID}/play`),
    ]);
    DECK = built.deck; CARDS = cards; EXPECTED = expected; MANA = mana; VALID = valid; EXPORT = play; PLAY = play.link;
    COMPLETE = expected.length && DECK.state !== 'idea' ? await api(`/api/decks/${DECK_ID}/completeness`) : null;
    ROWS = buildRows(built.plan);
    // A planned line the deck holds no copy of carries only the plan's few facts.
    await Promise.all(ROWS.filter(c => c.finishes === undefined && c.printing_id).map(async c => {
      const d = await detail(c.printing_id);
      for (const k of ['oracle_text', 'keywords', 'flavor_text', 'faces', 'artist', 'power', 'toughness', 'loyalty', 'defense', 'face1_power', 'face1_toughness', 'face1_loyalty', 'face1_defense', 'finishes', 'rarity', 'set_name']) c[k] = d[k];
    }));
    commanderRows(built.commander);
    ROWS.forEach((c, i) => { c.i = i; });
    COLW = null;
    render();
  }

  // ── Header ──
  function renderHead() {
    const d = DECK, fmt = DD.DECK_KIND[d.format], size = deckSize(d.format), n = total();
    document.title = `${d.name} — deckdumpster`;
    const legal = !VALID.checked ? '' : VALID.valid ? `<span class="ok" title="Every card is legal in ${esc(fmt || d.format)}">✓ Legal</span>`
      : `<button type="button" class="linkbtn bad" data-tab="stats">${VALID.problems.length} not legal</button>`;
    const facts = `<span><b class="num">${n}</b>${size ? `<span class="not-phone"> of ${size}</span>` : ''} cards</span><span><b class="num">${money(d.total_value)}</b></span>
      ${legal}${d.deck_group && !(d.draft_id && d.deck_group_id === d.draft_group_id) ? `<a id="group" href="/deck-groups/${d.deck_group_id}">${esc(d.deck_group)}</a>` : ''}${
      !d.draft_id ? '' : d.draft_group_id ? `<a id="draft" href="/deck-groups/${d.draft_group_id}">From ${esc(d.draft_name)}</a>` : `<span id="draft">From ${esc(d.draft_name)}</span>`}${
      d.draft_id ? `<a id="pull" href="/drafts/${d.draft_id}">Pull list</a>` : ''}`;
    const led = d.format === 'commander';
    $('titles').innerHTML = DD.deckTitle({ deck: d, facts, open: led && COMMANDER ? `data-i="${COMMANDER.i}"` : '',
      commander: led && COMMANDER ? { ...COMMANDER, colors: arr(COMMANDER.color_identity) } : null,
      unset: led ? '<span class="unset">No commander set</span> <button type="button" class="btn btn-ghost" id="setcmd" aria-haspopup="menu">Set commander ▾</button>' : '' })
      + (!led && d.description ? `<p class="desc">${esc(d.description)}</p>` : '');
    $('tabs').innerHTML = [['cards', 'Cards', n], ['stats', 'Stats', null]].map(([k, l, c]) =>
      `<button type="button" role="tab" data-tab="${k}" aria-selected="${S.tab === k}">${l}${c != null ? `<span class="num">${c}</span>` : ''}</button>`).join('');
    // The link to the virtual table; on a phone the button is hidden and ⋯ holds it.
    $('play').hidden = !PLAY;
    if (PLAY) $('play').href = PLAY;
    $('edit').textContent = S.edit ? 'Done' : 'Edit';
    $('edit').className = S.edit ? 'btn btn-primary' : 'btn';
    const tobuy = ROWS.reduce((s, c) => s + (c.need.tobuy || 0), 0);
    const apart = unplanned => ROWS.filter(c => c.offlist && c.unplanned === unplanned).reduce((s, c) => s + c.qty, 0);
    const over = apart(false), stray = apart(true);
    $('banner').hidden = !tobuy && !over && !stray;
    $('banner').innerHTML = `${tobuy ? `<span><b class="num">${tobuy}</b> cards of the plan to buy</span>` : ''}${over ? `<span><b class="num">${over}</b> extra</span>` : ''}${stray ? `<span><b class="num">${stray}</b> not in the plan</span>` : ''}
      ${tobuy ? `<button type="button" class="btn btn-primary" id="buy" aria-haspopup="menu">Buy ${tobuy} ▾</button>` : ''}`;
  }

  // ── Toolbar ──
  function renderToolbar() {
    $('view').innerHTML = [['compact', '≡', 'Compact'], ['list', '☰', 'List'], ['images', '▦', 'Grid']].map(([k, icon, l]) =>
      `<button type="button" data-view="${k}" aria-pressed="${S.view === k}" aria-label="${l}" title="${l}">${icon}<span class="not-phone"> ${l}</span></button>`).join('');
    $('gridsize').hidden = S.view !== 'images';
    const n = S.q.trim() ? visible().reduce((s, c) => s + c.qty, 0) : null;
    $('tcount').innerHTML = n == null ? '' : `<b class="num">${n}</b> of ${total()}`;
    $('addbar').hidden = !S.edit;
    $('addzone').textContent = inZones().length > 1 ? 'to the mainboard' : '';
  }

  // ── Search: the deck's own terms, the terms a click writes, and words. ──
  function visible() {
    const terms = S.q.trim().toLowerCase().match(/(?:[a-z-]+[:=])?"[^"]*"|\S+/g) || [];
    const hit = (c, raw) => {
      const t = raw.replace(/"/g, '');
      let m;
      if ((m = t.match(/^is:(tobuy|ordered|short)$/))) return c.need[m[1]] > 0;
      if (t === 'is:extra') return c.offlist;
      if (t === 'is:held') return !needOf(c) && !c.offlist;
      if (t === 'is:foil') return c.finish === 'foil';
      if (t === 'is:etched') return c.finish === 'etched';
      if (t === 'is:basic') return isBasic(c);
      if (t === 'not:foil') return c.finish !== 'foil';
      if ((m = t.match(/^zone:(.+)/))) return c.zone.startsWith(m[1]);
      if ((m = t.match(/^c:([wubrgmcl]+)$/))) return m[1].includes(colourOf(c).toLowerCase());
      if ((m = t.match(/^t:(.+)/))) return (c.type_line || '').toLowerCase().includes(m[1]);
      if ((m = t.match(/^s:(.+)/))) return c.set_code === m[1];
      if ((m = t.match(/^cn:(.+)/))) return String(c.cn).toLowerCase() === m[1];
      if ((m = t.match(/^r:(.)/))) return (c.rarity || '')[0] === m[1];
      if ((m = t.match(/^mv(>?)=(\d+)/))) return m[1] ? c.cmc !== '' && c.cmc >= +m[2] : c.cmc === +m[2];
      if ((m = t.match(/^a:(.+)/))) return (c.artist || '').toLowerCase().includes(m[1]);
      if ((m = t.match(/^kw:(.+)/))) return arr(c.keywords).some(k => k.toLowerCase() === m[1]);
      if ((m = t.match(/^m:(.+)/))) return (c.mana_cost || '').toLowerCase() === m[1];
      if ((m = t.match(/^(pow|tou)=(.+)/))) return String(c[m[1] === 'pow' ? 'power' : 'toughness']) === m[2];
      return [c.name, c.type_line, c.oracle_text].some(v => (v || '').toLowerCase().includes(t));
    };
    return ROWS.filter(c => terms.every(t => hit(c, t)));
  }

  // ── The list: the shared table, grouped, with the deck's own columns ──
  const editable = c => !c.cardOnly && !c.basicsRow && !(c.offlist && DECK.state !== 'constructed');
  const swappable = c => DECK.state !== 'constructed' && !c.offlist && !c.cardOnly && !c.basicsRow;
  const standing = c => c.offlist ? `<span class="badge badge-warn">${c.unplanned ? 'not in the plan' : 'extra'}</span>`
    : Object.entries(NEED).filter(([k]) => c.need[k] > 0).map(([k, [label, cls]]) => `<span class="badge ${cls}">${c.need[k]} ${label}</span>`).join('');
  const qtyText = c => c.cardOnly ? '' : c.qty;
  const OWN_COLUMNS = {
    price: { w: '72px' },  // the mockup's width; the shared column is wider
    qty: { label: 'Qty', w: '40px', cell: c => `<span class="num">${qtyText(c)}</span>` },
    step: {
      label: 'Qty', w: '92px', nosort: true,
      cell: c => !editable(c) ? `<span class="num">${qtyText(c)}</span>`
        : `<span class="stepper"><button type="button" data-step="-1" aria-label="One fewer"${c.qty ? '' : ' disabled'}>−</button><span class="num">${c.qty}</span><button type="button" data-step="1" aria-label="One more">+</button></span>`,
    },
    standing: { label: 'Standing', w: '132px', wide: true, cell: c => standing(c) || '<span class="muted">Held</span>' },
    zone: { label: 'Zone', w: '88px', cell: c => esc(zoneName(c.zone)) },
    ctl: {
      label: '', w: '148px', nosort: true,
      cell: c => `<span class="c-ctl">${swappable(c) ? `<button type="button" class="btn btn-ghost" data-swap title="Another printing of ${esc(c.name)}">${esc(c.set)} ${esc(c.cn)} ▾</button>` : ''}${
        editable(c) ? `<button type="button" class="btn btn-icon btn-ghost" data-cut aria-label="Remove ${esc(c.name)}">✕</button>` : ''}</span>`,
    },
  };
  const OWN_SORTERS = {
    standing: c => needOf(c) ? Object.keys(NEED).indexOf(needOf(c)) : c.offlist ? 3 : 4,
    zone: c => ZONES.findIndex(([z]) => z === c.zone),
  };
  const sortRows = list => ctl.sort(list, S.lsort, S.ldir, OWN_SORTERS);
  function columns() {
    const planned = ROWS.some(c => needOf(c) || c.offlist);
    return ctl.resolve([S.edit ? 'step' : 'qty', 'name', 'type', 'mana', ...(planned ? ['standing'] : []), ...(inZones().length > 1 ? ['zone'] : []), 'set', 'cn', 'price',
      ...(S.edit && !phone.matches ? ['ctl'] : [])], OWN_COLUMNS);
  }
  const tags = c => (c.finish === 'foil' ? '<span class="tag foil" title="Foil" data-q="is:foil">F</span>' : c.finish === 'etched' ? '<span class="tag foil" title="Etched" data-q="is:etched">E</span>' : '');
  const sum = rows => rows.reduce((s, c) => s + c.qty, 0);

  // The commander first, then the mainboard by the chosen grouping, then the sideboard;
  // basic lands fold into one row unless fold is false.
  function groups(cards, fold = true) {
    const g = GROUPS[S.group], out = [];
    const isCmd = c => c.zone === 'commander' || c.promoted;
    const cmd = cards.filter(isCmd);
    if (cmd.length) out.push({ id: 'commander', name: 'Commander', n: cmd.every(c => c.cardOnly) ? cmd.length : sum(cmd), rows: sortRows(cmd) });
    const by = new Map();
    for (const c of cards.filter(c => c.zone === 'mainboard' && !isCmd(c))) {
      const k = g.key(c);
      if (!by.has(k)) by.set(k, []);
      by.get(k).push(c);
    }
    const keys = [...g.order.filter(k => by.has(k)), ...[...by.keys()].filter(k => !g.order.includes(k))];
    for (const k of keys) {
      let rows = sortRows(by.get(k));
      const basics = rows.filter(c => isBasic(c) && !needOf(c) && !c.offlist);
      if (fold && basics.length > 1 && !S.q.trim()) {
        const n = sum(basics);
        const names = Object.entries(basics.reduce((m, c) => (m[c.name] = (m[c.name] || 0) + c.qty, m), {})).map(([name, v]) => `${v} ${name}`).join(', ');
        const row = { ...basics[0], i: 'basics', name: 'Basic lands', peek: false, type_line: names, mana_cost: '', cmc: '', qty: n, tcg: basics.reduce((s, c) => s + (c.tcg || 0) * c.qty, 0) / (n || 1), ck: null, basicsRow: true, finish: 'nonfoil' };
        rows = [...rows.filter(c => !basics.includes(c)), row, ...(S.basics ? basics.map(c => ({ ...c, sub: true })) : [])];
      }
      out.push({ id: k, name: g.name(k), n: sum(by.get(k)), rows });
    }
    const side = cards.filter(c => c.zone === 'sideboard' && !c.promoted);
    if (side.length) out.push({ id: 'sideboard', name: 'Sideboard', n: sum(side), rows: sortRows(side) });
    return out;
  }
  // The row's standing mark (components.css): to buy wins over on order; short alone has none.
  const mark = c => c.offlist ? 'st-extra' : c.need.tobuy > 0 ? 'st-missing' : c.need.ordered > 0 ? 'st-ordered' : '';
  const rowClass = c => [needOf(c) ? 'need' : '', mark(c), c.basicsRow ? `basics${S.basics ? ' open' : ''}` : ''].join(' ');
  function renderList(cards) {
    return ctl.render({ groups: groups(cards), cols: columns(), fit: FIT.get(ROWS) || FIT.set(ROWS, ctl.measure(ROWS, columns())).get(ROWS), sort: S.lsort, dir: S.ldir, tags, phoneCol: 'mana', phoneEnd: 'auto', rowClass });
  }
  function renderCompact(cards) {
    const row = c => DD.cols.row(c, {
      cls: [rowClass(c), c.sub ? 'sub' : ''].join(' ').trim(),
      title: c.basicsRow ? c.type_line : c.name + (standing(c) ? ' — ' + standing(c).replace(/<[^>]+>/g, ' ').trim() : ''),
      qty: qtyText(c),
    });
    return DD.cols.render(groups(cards), row);
  }
  function layoutCompact() {
    const el = document.querySelector('#cards .colcards');
    if (!el) return;
    COLW ??= DD.cols.measure(ROWS.map(c => DD.cols.row(c)).join(''));
    DD.cols.layout(el, $('cards'), COLW);
  }
  function renderImages(cards) {
    return `<div class="tiles-wrap">${groups(cards, false).map(g => `<section class="group"><h2>${esc(g.name)}<span class="num">${g.n}</span></h2>
      <div class="tiles" style="--gcols:${gridSize.value}">${g.rows.map(c => `<div class="tile${needOf(c) ? ' dim' : ''}" tabindex="0" data-i="${c.i}" title="${esc(c.name)}">${DD.frame(c)}${DD.count(c.qty)}${standing(c) ? `<span class="stchip">${standing(c)}</span>` : ''}</div>`).join('')}</div></section>`).join('')}</div>`;
  }
  function renderCards() {
    // Steppers don't fit a decklist line, so editing draws the list.
    const view = S.edit && S.view === 'compact' ? 'list' : S.view;
    const cards = visible();
    $('cards').innerHTML = !ROWS.length ? '<div class="empty"><p>No cards yet.</p><button type="button" class="btn" data-add>Add Card</button></div>'
      : !cards.length ? `<div class="empty"><p>No cards match <b>${esc(S.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`
      : view === 'images' ? renderImages(cards) : view === 'compact' ? renderCompact(cards) : renderList(cards);
    if (view === 'compact') layoutCompact();
    document.documentElement.style.setProperty('--stickyh', $('stickybar').offsetHeight + 'px');
  }

  // ── Stats: mana analysis, legality, and the expected list ──
  function renderStats() {
    const m = MANA, ks = ['0', '1', '2', '3', '4', '5', '6', '7'];
    const at = (o, k) => o[k] || 0;
    const max = Math.max(1, ...ks.map(k => at(m.curve, k)), ...ks.map(k => at(m.typical_curve, k)));
    const fmt = DD.DECK_KIND[DECK.format] || DECK.format || 'no format';
    const plus = k => k === '7' ? '+' : '';
    const curve = `<div class="curve" role="img" aria-label="Mana curve: ${ks.map(k => `${k}: ${at(m.curve, k)}`).join(', ')}">${ks.map(k => {
      const v = at(m.curve, k), t = at(m.typical_curve, k);
      return `<div class="col" title="Mana value ${k}${plus(k)}: ${v} in this deck, ${t} typical"><span class="v">${v}</span><div class="bar" style="height:${v / max * 100}%"></div><div class="typ" style="bottom:${t / max * 100}%"></div></div>`;
    }).join('')}</div>
      <div class="curve-x">${ks.map(k => `<span data-q="mv${plus(k) && '>'}=${k}">${k}${plus(k)}</span>`).join('')}</div>
      <div class="key"><span><i class="key-deck"></i>This deck</span><span><i class="key-typical"></i>Typical ${esc(fmt)} deck</span></div>
      <details class="curve-table"><summary class="muted">Show as a table</summary><table class="table"><thead><tr><th>Mana value</th><th class="r">This deck</th><th class="r">Typical</th></tr></thead><tbody>${ks.map(k => `<tr><td>${k}${plus(k)}</td><td class="r num">${at(m.curve, k)}</td><td class="r num">${at(m.typical_curve, k)}</td></tr>`).join('')}</tbody></table></details>`;
    const pips = Object.entries(m.pip_counts);
    const types = {};
    for (const c of ROWS.filter(c => c.zone !== 'sideboard' && c.qty)) types[typeOf(c)] = (types[typeOf(c)] || 0) + c.qty;
    const dear = ROWS.filter(c => !c.cardOnly).sort((a, b) => (b.tcg || 0) - (a.tcg || 0)).slice(0, 5);
    const legality = !VALID.checked ? `<p class="muted flush">Not checked: ${esc(VALID.reason)}.</p>`
      : VALID.valid ? `<p class="flush"><span class="ok">✓</span> Every card is legal in ${esc(fmt)}.</p>`
      : `<ul class="warns">${VALID.problems.map(p => `<li>${esc(p.name)} <span class="muted">${esc((p.legality || 'no legality').replace(/_/g, ' '))}</span></li>`).join('')}</ul>`;
    $('statspane').innerHTML = `
      <div class="panel" id="p-curve"><h2>Mana curve <span class="muted">average mana value ${m.avg_cmc.toFixed(2)} · ${m.spell_count} spells</span></h2>${curve}
        ${m.warnings.length ? `<ul class="warns">${m.warnings.map(w => `<li>${esc(w.replace(/^HIGH /, 'High '))}</li>`).join('')}</ul>` : ''}</div>
      <div class="panel" id="p-colours"><h2>Colours <span class="muted">${m.total_colored_pips} coloured pips · ${m.generic_total} generic</span></h2>
        <div class="pips" role="img" aria-label="${pips.map(([, p]) => `${p.name} ${Math.round(p.pct * 100)}%`).join(', ')}">${pips.map(([k, p]) => `<i class="pip-${k.toLowerCase()}" style="width:${p.pct * 100}%"></i>`).join('')}</div>
        <div class="piprows">${pips.map(([k, p]) => `<i class="ms ms-${k.toLowerCase()} ms-cost"></i><span data-q="c:${k.toLowerCase()}">${esc(p.name)}</span><span class="num">${p.count}</span><span class="muted num">${Math.round(p.pct * 100)}%</span>`).join('')}</div></div>
      <div class="panel" id="p-lands"><h2>Lands <span class="muted">${m.land_count} of ${m.recommended_lands} recommended</span></h2>
        <dl class="kv"><dt>Lands</dt><dd>${m.land_count}${m.lands_to_add ? ` <span class="muted">add ${m.lands_to_add}</span>` : ' <span class="ok">✓</span>'}</dd></dl>
        <div class="mhead">Basics, by each colour's share of the pips</div><dl class="kv">${Object.entries(m.basics_split).map(([n, b]) => `<dt>${esc(n)}</dt><dd>${b.count}</dd>`).join('')}</dl>
        ${S.edit && Object.keys(m.basics_split).length ? '<div class="foot"><button type="button" class="btn" data-basics>Set basics to this split</button></div>' : ''}</div>
      <div class="panel" id="p-legality"><h2>Legality <span class="muted">${esc(fmt)}</span></h2>${legality}
        <p class="muted note">The check covers each card's legality; deck size and copy limits are counted above: ${total()} of ${deckSize(DECK.format) || '—'} cards.</p></div>
      <div class="panel"><h2>Types</h2><dl class="kv">${Object.entries(types).sort((a, b) => b[1] - a[1]).map(([t, n]) => `<dt><span data-q="t:${t.toLowerCase()}">${plural(t)}</span></dt><dd>${n}</dd>`).join('')}</dl></div>
      <div class="panel"><h2>Value <span class="muted">${money(DECK.total_value)} TCGplayer market</span></h2><dl class="kv">${dear.map(c => `<dt><a href="#" data-i="${c.i}">${DD.cardName(c)}</a></dt><dd><a href="#" data-i="${c.i}">${money(c.tcg)}</a></dd>`).join('')}</dl></div>
      ${expectedPanel()}`;
  }

  const free = loc => !loc.deck_name && !loc.binder_name && !loc.box_name;
  function expectedPanel() {
    const panel = (note, body) => `<div class="panel expected" id="p-expected"><h2>Expected list <span class="muted">${note}</span></h2>${body}</div>`;
    if (!EXPECTED.length) return panel('none imported', '<p class="muted flush">A list to check the deck against: what is present, missing and extra, and where each missing card is. Import one from ⋯.</p>');
    const nonland = EXPECTED.filter(c => !BASICS.slice(0, 5).includes(c.name));
    const q = nonland.map(c => c.set_code ? `(!"${c.name}" set:${c.set_code})` : `!"${c.name}"`).join(' or ');
    const scryfall = nonland.length && nonland.length < 15
      ? `<p><a id="scryfall" href="https://scryfall.com/search?unique=cards&q=${encodeURIComponent(q)}" target="_blank" rel="noopener">View on Scryfall</a></p>` : '';
    const remove = c => `<button type="button" class="btn btn-icon btn-ghost" data-unexpect="${esc(c.oracle_id)}" data-zone="${esc(c.zone)}" aria-label="Remove ${esc(c.name)} from the expected list">✕</button>`;
    if (!COMPLETE) {
      // An idea holds no copies to check against: its list is the plan itself.
      return panel(`${EXPECTED.reduce((s, c) => s + c.quantity, 0)} cards`,
        scryfall + EXPECTED.map(c => `<div class="listrow"><span>${DD.cardName(c)}</span><span class="num">${c.quantity}</span>${remove(c)}</div>`).join(''));
    }
    const { present, missing, extra } = COMPLETE;
    const block = (title, list, row) => list.length ? `<h3>${title} (${list.length})</h3>${list.map(row).join('')}` : '';
    const where = loc => loc.deck_name ? `Deck: ${loc.deck_name}` : loc.binder_name ? `Binder: ${loc.binder_name}` : loc.box_name ? `Box: ${loc.box_name}` : 'Unassigned';
    const unassigned = missing.flatMap(c => c.locations.filter(free).map(l => l.collection_id));
    return panel(`${present.length}/${present.length + missing.length} present, ${missing.length} missing, ${extra.length} extra`,
      scryfall
      + block('Present', present, c => `<div class="listrow"><span>${DD.cardName(c)}</span><span class="num">${c.actual_qty}/${c.expected_qty}</span>${remove(c)}</div>`)
      + block('Missing', missing, c => `<div class="listrow"><span>${DD.cardName(c, c.locations.map(l => DECK.draft_id ? `<span class="tag">${esc(where(l))}</span>` : `<button type="button" class="tag location-tag" data-reassemble="${l.collection_id}">${esc(where(l))}</button>`).join(' '))}</span><span class="num">${c.actual_qty}/${c.expected_qty}</span>${remove(c)}</div>`)
      + (unassigned.length && !DECK.draft_id ? `<p><button type="button" class="btn" id="reassemble-all" data-reassemble="${unassigned.join(',')}">Reassemble ${unassigned.length} unassigned card${unassigned.length > 1 ? 's' : ''}</button></p>` : '')
      + block('Extra', extra, c => `<div class="listrow"><span>${DD.cardName(c)}</span><span class="num">×${c.actual_qty}</span><span></span></div>`));
  }

  function render() {
    renderHead();
    renderToolbar();
    $('stickybar').hidden = $('cards').hidden = S.tab !== 'cards';
    $('statspane').hidden = S.tab !== 'stats';
    if (S.tab === 'cards') renderCards(); else renderStats();
  }

  // ── Changing lines ──
  const post = (path, body) => api(`/api/decks/${DECK_ID}${path}`, 'POST', body);
  const reload = () => { details.clear(); return load(); };

  // The rows a step on c counts: its printing in its zone. A constructed deck counts copies,
  // the extra ones too though they are drawn apart; an idea or ready deck counts its plan.
  const stepped = c => ROWS.filter(x => x.printing_id === c.printing_id && x.zone === c.zone && !x.cardOnly && editable(x));
  // Each write answers what the toast says. The page and the card modal both make them.
  const WRITE = {
    step: async (c, delta) => `${c.name}: ${(await post('/cards/quantity', { printing_id: c.printing_id, zone: c.zone, delta })).new_qty} in the deck`,
    cut: async c => {
      if (!c.qty) await post('/expected-cards/remove', { oracle_id: c.oracle_id, zone: c.zone });
      else for (let n = 0; n < c.qty; n++) await post('/cards/quantity', { printing_id: c.printing_id, zone: c.zone, delta: -1 });
      return `${c.name} is out of the deck`;
    },
    move: async (c, zone) => {
      await post('/lines/move', { printing_id: c.printing_id, from_zone: c.zone, zone, not_on_list: c.offlist });
      return `${c.name} moved to the ${zone}`;
    },
    swap: async (c, printing) => { await post('/expected-cards/swap', { old_printing_id: c.printing_id, new_printing_id: printing }); },
    commander: async c => {
      if (c.zone !== 'commander') await WRITE.move(c, 'commander');
      await api(`/api/decks/${DECK_ID}`, 'PUT', { commander_oracle_id: c.oracle_id, commander_printing_id: c.printing_id });
      return `${c.name} is the commander`;
    },
  };
  // A write from the page. A refused one still reads the deck again, so the page shows what the store holds.
  async function change(write, ...args) {
    let said;
    try { said = await WRITE[write](...args); }
    finally { await reload(); }
    if (said) DD.toast(said);
  }
  async function setBasics() {
    const counts = Object.fromEntries(Object.entries(MANA.basics_split).map(([name, b]) => [name, b.count]));
    try {
      await api(`/api/deck-builder/${DECK_ID}/basics`, 'PUT', { ...counts, plan_shortfall: true });
    } finally {
      await reload();  // a refused write too: the page shows what the store holds
    }
    DD.toast(`Basics set: ${Object.entries(counts).map(([name, n]) => `${n} ${name}`).join(', ')}`);
  }
  // One entry per legendary creature: its line that says what the card lacks, or would, else its off-list line.
  function legends() {
    const byCard = new Map();
    const rank = c => c.lacking ? 0 : c.offlist ? 2 : 1;
    for (const c of ROWS.filter(c => isLegend(c) && !c.cardOnly)) {
      const had = byCard.get(c.oracle_id);
      if (!had || rank(c) < rank(had) || (rank(c) === rank(had) && c.printing_id < had.printing_id)) byCard.set(c.oracle_id, c);
    }
    return [...byCard.values()].sort((a, b) => a.name.localeCompare(b.name));
  }

  // ── Sheets ──
  function form(title, body, buttons) {
    const layer = DD.sheet(`<h2>${esc(title)}</h2>${body}<div class="foot">${buttons}</div>`);
    return { layer, el: layer.el, close: layer.close, q: s => layer.el.querySelector(s) };
  }
  const CANCEL = '<button type="button" class="btn btn-ghost" data-close>Cancel</button>';
  // A question with one answer that does it.
  function ask(title, message, label, run, { danger } = {}) {
    const f = form(title, `<p>${esc(message)}</p>`, `${CANCEL}<button type="button" class="btn ${danger ? 'btn-danger' : 'btn-primary'}" id="confirm">${esc(label)}</button>`);
    f.q('#confirm').addEventListener('click', act(async () => { f.close(); await run(); }));
  }

  async function printingSheet(c, swap = id => change('swap', c, id)) {
    const printings = await api(`/api/printings/by-oracle/${c.oracle_id}`);
    const f = form(`Another printing of ${c.name}`, DD.card.printingPicker(printings, c.printing_id), CANCEL);
    f.el.addEventListener('click', act(async e => {
      const pick = e.target.closest('[data-printing]');
      if (!pick || pick.dataset.printing === c.printing_id) return;
      f.close();
      await swap(pick.dataset.printing);
    }));
  }

  // The add box: one more of the named card. The box empties at once, ready for the
  // next name, and gets its text back if the add is refused.
  const quickAdd = act(async input => {
    const typed = input.value;
    input.value = '';
    let added;
    try {
      added = await post('/cards/by-name', { name: typed });
    } catch (e) {
      input.value ||= typed;
      throw e;
    }
    await reload();
    DD.toast(`Added ${added.name}${added.to_buy ? ': planned to buy' : ''}`);
  });

  // The picker takes the collection's pages, then drops what the deck cannot take, so it
  // keeps reading until enough rows survive rather than stopping at the first page.
  const PAGE_SIZE = 250, TARGET_ROWS = 100, PAGE_CAP = 8;
  async function pickable(query, keep) {
    const kept = [];
    let scanned = 0, matches = 0, cursor = '', done = false;
    for (let page = 0; page < PAGE_CAP; page++) {
      const data = await api(`/api/collection?${query}&limit=${PAGE_SIZE}${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`);
      matches = data.total;
      kept.push(...keep(data.rows));
      scanned += data.rows.length;
      cursor = data.next_cursor;
      if (!data.rows.length || !cursor) { done = true; break; }
      if (kept.length >= TARGET_ROWS) break;
    }
    return { kept, matches, scanned, done };
  }
  function addCards(text = '') {
    const virtual = DECK.state !== 'constructed', picked = new Set();
    const f = form('Add Cards to Deck', `<label class="label" for="add-zone">Zone</label>
      <select class="select" id="add-zone">${['mainboard', 'sideboard', 'commander'].map(z => `<option value="${z}">${zoneName(z)}</option>`).join('')}</select>
      <label class="label" for="picker-search">Search your collection</label>
      <input class="field" id="picker-search" placeholder="Search by name, or set and number" value="${esc(text)}">
      <div class="menu-list picker-cards" id="picker-cards"></div>`, `${CANCEL}<button type="button" class="btn btn-primary" id="btn-add-picker">Add Selected</button>`);
    const list = f.q('#picker-cards'), input = f.q('#picker-search');
    let run = 0;
    const search = act(async () => {
      const mine = ++run, typed = input.value.trim();
      if (typed.length < 2) { list.innerHTML = '<p class="muted">Type to search your collection…</p>'; return; }
      const set = typed.match(/^([a-z0-9]{3,5})\s+#?(\d+[a-z★]?)$/i);
      const q = set ? `s:${set[1]} cn:${set[2]}` : typed;
      const seen = new Set();
      const { kept, matches, scanned, done } = await pickable(`q=${encodeURIComponent(q)}&status=owned&expand=copies`, rows => rows.filter(c => {
        // include:friends and friend: can bring rows only a friend has: not the person's to add.
        if (c.friends && !c.owned) return false;
        if (!virtual) return !c.deck_id && !c.binder_id && !c.box_id;
        if (seen.has(c.printing_id)) return false;
        seen.add(c.printing_id);
        return true;
      }));
      if (mine !== run) return;
      const count = done ? '' : `<p class="muted">Showing ${kept.length.toLocaleString()} available from the first ${scanned.toLocaleString()} of ${matches.toLocaleString()} matches</p>`;
      list.innerHTML = kept.length ? count + kept.map(c => {
        const key = String(virtual ? c.printing_id : c.collection_id);
        return `<button type="button" class="picker-card" data-key="${esc(key)}" aria-pressed="${picked.has(key)}"><span>${esc(c.name)}</span>
          <span class="end">${esc(c.set_code.toUpperCase())} #${esc(c.collector_number)} · ${esc(c.finish)}${c.condition ? ` [${esc(c.condition)}]` : ''}${c.purchase_price ? ` ${money(c.purchase_price)}` : ''}</span></button>`;
      }).join('') : `<p class="muted">${done ? 'No unassigned copies found' : `No unassigned copies in the first ${scanned.toLocaleString()} of ${matches.toLocaleString()} matches — narrow the search`}</p>`;
    });
    input.addEventListener('input', search);
    list.addEventListener('click', e => {
      const row = e.target.closest('.picker-card');
      if (!row) return;
      const on = !picked.delete(row.dataset.key);
      if (on) picked.add(row.dataset.key);
      row.setAttribute('aria-pressed', on);
    });
    f.q('#btn-add-picker').addEventListener('click', act(async () => {
      if (!picked.size) { DD.toast('No cards selected'); return; }
      const zone = f.q('#add-zone').value;
      if (virtual) await post('/expected-cards/add', { printing_ids: [...picked], zone });
      else await post('/cards', { collection_ids: [...picked].map(Number), zone });
      f.close();
      await reload();
    }));
    input.focus();
    search();
  }

  const FORMAT_OPTIONS = [['', '-- None --'], ['commander', 'Commander / EDH'], ['jumpstart', 'Jumpstart'], ['standard', 'Standard'], ['modern', 'Modern'], ['pioneer', 'Pioneer'], ['legacy', 'Legacy'], ['vintage', 'Vintage'], ['pauper', 'Pauper']];
  const options = list => list.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join('');
  async function deckDetails() {
    const groupList = await api('/api/deck-groups');
    const field = (id, label, control) => `<label class="label" for="${id}">${label}</label>${control}`;
    const text = (id, label, hint) => field(id, label, `<input class="field" type="text" id="${id}" placeholder="${esc(hint)}">`);
    const unique = [...new Map([...CARDS].reverse().map(c => [c.oracle_id, c])).values()].sort((a, b) => a.name.localeCompare(b.name));
    const f = form('Edit Deck', `<div class="fields">
      ${field('f-commander', 'Commander', `<select class="select" id="f-commander">${options([['', '-- None --'], ...unique.map(c => [`${c.oracle_id}|${c.printing_id}`, c.name])])}</select>`)}
      ${text('f-name', 'Name *', 'My Commander Deck')}
      ${field('f-format', 'Format', `<select class="select" id="f-format">${options(FORMAT_OPTIONS)}</select>`)}
      ${field('f-description', 'Description', '<textarea class="field" id="f-description" rows="2"></textarea>')}
      ${field('f-deck-state', 'State', `<select class="select" id="f-deck-state">${options([['idea', 'Idea'], ['ready', 'Ready'], ['constructed', 'Constructed']])}</select>`)}
      <label><input type="checkbox" id="f-precon"> Preconstructed deck</label>
      <div class="fields" id="precon-fields">
        ${field('f-origin-set', 'Origin Set', `<select class="select" id="f-origin-set">${options([['', '-- None --'], ['jmp', 'Jumpstart (JMP)'], ['j22', 'Jumpstart 2022 (J22)'], ['j25', 'Jumpstart 2025 (J25)']])}</select>`)}
        ${text('f-origin-theme', 'Theme', 'e.g. Goblins, Angels')}
        ${field('f-origin-variation', 'Variation', '<input class="field" type="number" id="f-origin-variation" min="1" max="4" placeholder="1-4">')}
      </div>
      ${text('f-sleeve', 'Sleeve Color', 'e.g. black dragon shield matte')}
      ${text('f-deckbox', 'Deck Box', 'e.g. Ultimate Guard Boulder 100+')}
      ${text('f-location', 'Storage Location', 'e.g. shelf 2, left side')}
      ${field('f-deck-group', 'Deck Group', `<select class="select" id="f-deck-group">${options([['', 'No group'], ...groupList.map(g => [g.name, g.name])])}</select>`)}
    </div>`, `${CANCEL}<button type="button" class="btn btn-primary" id="btn-save-deck">Save</button>`);
    const value = id => f.q('#' + id).value.trim() || null;
    const current = unique.find(c => c.oracle_id === DECK.commander_oracle_id);
    const set = { 'f-commander': current ? `${current.oracle_id}|${current.printing_id}` : '', 'f-name': DECK.name, 'f-format': DECK.format, 'f-description': DECK.description,
      'f-deck-state': DECK.state, 'f-origin-set': DECK.origin_set_code, 'f-origin-theme': DECK.origin_theme, 'f-origin-variation': DECK.origin_variation,
      'f-sleeve': DECK.sleeve_color, 'f-deckbox': DECK.deck_box, 'f-location': DECK.storage_location, 'f-deck-group': DECK.deck_group };
    for (const [id, v] of Object.entries(set)) f.q('#' + id).value = v || '';
    const precon = f.q('#f-precon');
    precon.checked = !!DECK.is_precon;
    const showPrecon = () => { f.q('#precon-fields').hidden = !precon.checked; };
    precon.addEventListener('change', showPrecon);
    showPrecon();
    f.q('#btn-save-deck').addEventListener('click', act(async () => {
      if (!value('f-name')) { DD.toast('Name is required'); return; }
      const [oracle, printing] = (value('f-commander') || '|').split('|');
      await api(`/api/decks/${DECK_ID}`, 'PUT', {
        name: value('f-name'), format: value('f-format'), description: value('f-description'), state: value('f-deck-state'),
        is_precon: precon.checked, sleeve_color: value('f-sleeve'), deck_box: value('f-deckbox'), storage_location: value('f-location'),
        deck_group: value('f-deck-group'), origin_set_code: value('f-origin-set'), origin_theme: value('f-origin-theme'),
        origin_variation: value('f-origin-variation') ? +value('f-origin-variation') : null,
        commander_oracle_id: oracle || null, commander_printing_id: printing || null,
      });
      f.close();
      await reload();
    }));
  }

  function importExpected() {
    const f = form('Import Expected Card List', `<label class="label" for="f-expected-list">Paste a decklist or a deck's CSV</label>
      <textarea class="field" id="f-expected-list" rows="10" placeholder="1 Goblin Bushwhacker (ZEN) 125&#10;6 Mountain (JMP) 62"></textarea>
      <label class="label" for="f-expected-file">Or choose a deck's CSV or list file</label>
      <input type="file" id="f-expected-file" accept=".csv,.txt"><p id="expected-errors" class="bad"></p>`,
      `${CANCEL}<button type="button" class="btn btn-primary" id="btn-import-expected-confirm">Import</button>`);
    f.q('#f-expected-file').addEventListener('change', act(async e => {
      f.q('#f-expected-list').value = await e.target.files[0].text();
    }));
    f.q('#btn-import-expected-confirm').addEventListener('click', async () => {
      const decklist = f.q('#f-expected-list').value.trim();
      if (!decklist) { DD.toast('Paste a decklist first'); return; }
      try {
        await post('/expected', { decklist });
      } catch (e) {
        f.q('#expected-errors').textContent = e.message;
        return;
      }
      f.close();
      await reload();
    });
  }

  async function share() {
    const pairs = CARDS.map(c => c.set_code + ':' + c.collector_number);
    await navigator.clipboard.writeText(`${location.origin}/collection?cards=${pairs.join(',')}&view=grid`);
    DD.toast('Copied!');
  }
  async function copyList() {
    await navigator.clipboard.writeText(EXPORT.list);
    DD.toast('Copied the list');
  }
  function downloadCsv() {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([EXPORT.csv], { type: 'text/csv' }));
    a.download = `${DECK.name}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  }
  async function materialize() {
    const r = await post('/materialize');
    await reload();
    const matched = `Matched ${r.total_matched} card(s).`;
    if (!r.total_missing) { DD.toast(matched); return; }
    form('Built from your collection', `<p id="materialized">${esc(matched)} ${r.total_missing} missing: ${esc(r.missing.map(m => `${m.name} (${m.short || m.expected} short)`).join(', '))}</p>`,
      '<button type="button" class="btn btn-primary" data-close>OK</button>');
  }
  async function acquire() {
    const count = EXPECTED.reduce((s, c) => s + c.quantity, 0);
    const add = async () => {
      const r = await post('/acquire');
      await reload();
      DD.toast(`Added ${r.cards_added} card(s) to your collection.`);
    };
    const { previous } = await api(`/api/decks/${DECK_ID}/acquire`);
    if (!previous.length) { await add(); return; }
    const last = previous[0];
    ask('Add to collection', `You already added this deck's cards on ${last.created_at.slice(0, 10)} (${last.card_count} cards). Add another ${count}?`, 'Add anyway', add);
  }
  async function bling() {
    const url = `/api/deck-builder/${DECK_ID}/bling`;
    const { swaps } = await api(url, 'POST', { dry_run: true });
    if (!swaps.length) {
      form('Bling', '<p>There are no better printings you own.</p>', '<button type="button" class="btn btn-primary" data-close>OK</button>');
      return;
    }
    const code = s => s.replace('/', ' #').toUpperCase();
    const n = swaps.length;
    DD.review({
      title: `Bling: ${n} better ${n === 1 ? 'printing' : 'printings'} you own`,
      text: 'Each swap puts a fancier free copy in the deck and frees the one it replaces.',
      verb: 'Swap', ids: swaps.map(s => s.new_id),
      groups: [{ title: 'Swaps', rows: swaps.map(s => ({ id: s.new_id, name: s.name,
        what: `<span class="num">${esc(code(s.old_set))} → ${esc(code(s.new_set))}</span> ${s.bling_tags.map(t => `<span class="tag">${esc(t)}</span>`).join(' ')}` })) }],
      run: async () => {
        await api(url, 'POST', {});
        await reload();
      },
    });
  }
  const release = () => ask('Release the cards', `Release the cards of "${DECK.name}"? The deck and its expected list stay; its copies become free.`, 'Release', async () => {
    const r = await post('/release');
    await reload();
    DD.toast(`Released ${r.released} card(s).`);
  });
  const remove = () => {
    // The live page's words, in the browser's own dialog.
    if (!confirm(`Delete "${DECK.name}"? Cards will be unassigned but not deleted.`)) return;
    return api(`/api/decks/${DECK_ID}`, 'DELETE').then(() => { location.href = '/decks'; });
  };

  const deleteDraft = () => ask('Delete this draft?', `Every deck of ${DECK.draft_name} and its group are deleted. Your cube and collection are not changed.`, 'Delete draft', async () => {
    await api(`/api/drafts/${DECK.draft_id}`, 'DELETE');
    location.href = '/decks';
  }, { danger: true });

  // ── Buy what the plan lacks ──
  const wanted = () => ROWS.flatMap(c => Array(c.need.tobuy || 0).fill(c));
  const BUY = {
    tcg: async () => {
      const { urls, tooLong } = splitTCGMassEntry(buildTCGList(wanted()).split('\n'));
      if (urls.length < 2 && !tooLong.length) { window.open(urls[0], '_blank'); return; }
      // A popup blocker lets one window through, so several parts are links to follow.
      const f = form('Buy on TCGplayer', '<p id="tcg-parts"></p>', '<button type="button" class="btn btn-primary" data-close>Done</button>');
      renderTcgParts(f.q('#tcg-parts'), urls, tooLong);
    },
    ck: () => copyAndOpen(buildCKList(wanted()), 'https://www.cardkingdom.com/builder'),
    copy: async () => { await navigator.clipboard.writeText(buildTCGList(wanted())); DD.toast('Copied the buy list'); },
  };

  // ── The card modal: the shared one, with what the card is to this deck ──
  function openCard(c, opener) {
    // The line opened, as the last read has it; it follows a move to another board or printing.
    let line = c;
    function found() {
      const at = ROWS.filter(x => x.printing_id === line.printing_id && x.zone === line.zone && !x.cardOnly && (editable(x) || !editable(line)));
      return at.find(x => x.offlist === line.offlist) || at[0];
    }
    const now = () => (line = found() || line);
    const count = () => (editable(now()) ? sum(stepped(line)) : line.qty);
    const built = () => DECK.state === 'constructed';
    const button = (name, label, cls = '') => `<button type="button" class="btn${cls}" data-act="${name}"${label.endsWith('▾') ? ' aria-haspopup="menu"' : ''}>${label}</button>`;
    const plannedOf = l => EXPECTED.filter(e => e.oracle_id === l.oracle_id && e.zone === l.zone).map(e => e.printing_id);
    const wrong = (l, copy) => { const planned = plannedOf(l); return planned.length > 0 && !planned.includes(copy.printing_id); };
    // The place a free copy would take on the line: {label, out: the copy it takes out, if the deck holds one}.
    function placeFor(copy) {
      const l = now();
      if (!built() || copy.status !== 'owned' || DD.card.copyOf(copy).where.kind !== 'unassigned' || CARDS.some(x => x.id === copy.id)) return null;
      const lines = ROWS.filter(x => x.oracle_id === l.oracle_id && x.zone === l.zone);
      const need = k => lines.some(x => x.need[k] > 0);
      // A copy past the plan's number fills nothing, so nothing is swapped for it.
      const extra = new Set(lines.filter(x => x.offlist).flatMap(x => x.copy_ids));
      const mine = CARDS.filter(x => x.oracle_id === l.oracle_id && x.deck_zone === l.zone && x.id != null && !extra.has(x.id));
      const swap = out => ({ label: 'Swap in', out: out?.id });
      const ordered = mine.find(x => x.status === 'ordered');
      const other = mine.find(x => x.status === 'owned' && wrong(l, x));
      return DD.card.placeFor({ wrong: wrong(l, copy), gap: need('short') && { label: 'Assign' },
        ordered: (ordered || need('ordered')) && swap(ordered), other: other && swap(other) });
    }
    const place = {
      title: `In ${esc(DECK.name)}`,
      gone: () => !found(),
      copies: all => [
        ...all.filter(x => x.deck_id === +DECK_ID).map(copy => ({ copy, state: esc(zoneName(copy.deck_zone)) })),
        ...Array.from({ length: now().need.tobuy || 0 }, () => ({ ghost: `${line.set} ${line.cn}`, state: 'To buy', tone: 'missing' })),
      ],
      stats: () => standing(now()),
      controls: () => `${editable(now()) ? `<span>${built() ? 'Holds' : 'Plays'} <span class="stepper"><button type="button" data-act="deck-dec" aria-label="One fewer"${count() ? '' : ' disabled'}>−</button><span class="num">${count()}</span><button type="button" data-act="deck-inc" aria-label="One more">+</button></span></span>` : ''}
        <span>in ${button('deck-zone', `${zoneName(line.zone)} ▾`)}</span>${swappable(line) ? button('deck-swap', 'Another printing…') : ''}${
        DECK.format === 'commander' && isLegend(line) && line.zone !== 'commander' ? button('deck-mkcmd', 'Make commander') : ''}${editable(line) ? button('deck-cut', 'Remove', ' btn-ghost push') : ''}`,
      // A free copy fills a line that is short of one, or betters one of the line's.
      action: (copy, row) => {
        if (row) return copy ? null : { act: 'buy', label: 'Buy', menu: true };
        const to = placeFor(copy);
        return to ? { act: 'deck-assign', label: to.label, primary: true } : null;
      },
      // The copies that could take a place first, those of a planned printing ahead.
      rank: copy => (placeFor(copy) ? Number(wrong(now(), copy)) : Infinity),
      act: (name, copy, at, write) => {
        const make = (kind, arg, to) => write(async () => {
          const said = await WRITE[kind](now(), arg);
          if (to) line = { ...line, ...to };
          return { said, at: to?.printing_id };
        });
        const run = {
          'deck-inc': () => make('step', 1),
          'deck-dec': () => make('step', -1),
          'deck-cut': () => make('cut'),
          'deck-mkcmd': () => make('commander', null, { zone: 'commander' }),
          'deck-zone': () => DD.menu(at, ZONES.filter(([z]) => z !== now().zone).map(([zone, label]) => ({ label, onSelect: () => make('move', zone, { zone }) }))),
          'deck-swap': () => act(printingSheet)(now(), id => make('swap', id, { printing_id: id })),
          'deck-assign': () => write(async () => {
            const to = placeFor(copy);
            if (!to) return {};  // a second tap: the first has done it
            if (to.out) await post('/cards/swap', { out_copy_id: to.out, in_copy_id: copy.id });
            else await post('/cards', { collection_ids: [copy.id], zone: now().zone });
            // The line the modal is on is now that of the printing put in.
            line = { ...line, printing_id: copy.printing_id };
            return { said: `${to.label === 'Assign' ? 'Assigned' : 'Swapped in'} ${copy.set_code.toUpperCase()} ${copy.collector_number}`, at: copy.printing_id };
          }),
        };
        return run[name]();
      },
    };
    DD.card.modal(c, c.cardOnly ? null : place, { opener, changed: reload });
  }

  // ── Menus ──
  function moreMenu() {
    const item = (label, fn, extra = {}) => ({ label, onSelect: act(fn), ...extra });
    DD.menu($('more'), [
      ...(phone.matches && PLAY ? [{ label: 'Play this deck', href: PLAY, target: '_blank' }] : []),
      ...(phone.matches ? [item('Add cards…', () => addCards()), item(S.edit ? 'Done editing' : 'Edit list', toggleEdit)] : []),
      ...(phone.matches ? ['-'] : []),
      item('Deck details…', deckDetails), item('Copy a link to these cards', share),
      ...(EXPORT.list ? [item('Copy list', copyList), item('Download CSV', downloadCsv)] : []),
      item('Import expected list…', importExpected),
      // A draft's deck is cards of a cube: nothing takes or records copies for it.
      ...(DECK.state !== 'constructed' && !DECK.draft_id ? [item('Build from my collection', materialize)] : []),
      ...(EXPECTED.length && !DECK.draft_id ? [item('Add expected cards to the collection…', acquire)] : []),
      item('Bling: better printings I own…', bling), '-',
      item('Release the cards…', release), item('Delete deck…', remove, { danger: true }),
      ...(DECK.draft_id ? [item('Delete this draft…', deleteDraft, { danger: true })] : []),
    ]);
  }
  function viewMenu() {
    const radio = (label, checked, fn) => ({ label, checked, onSelect: () => { fn(); render(); } });
    DD.menu($('viewmore'), [
      { heading: 'Group by' }, ...Object.entries(GROUPS).map(([k, g]) => radio(g.label, S.group === k, () => { S.group = k; })),
      ...(S.view === 'images' && phone.matches ? ['-', ...gridSize.menuItems()] : []), '-',
      { heading: 'Sort by' }, ...Object.entries(SORT_COL).map(([k, [col, dir, label]]) => radio(label, S.sort === k, () => { S.sort = k; S.lsort = col; S.ldir = dir; })),
    ]);
  }

  function toggleEdit() {
    S.edit = !S.edit;
    S.tab = 'cards';
    render();
    if (S.edit && !phone.matches) $('add').focus();
  }
  function setQuery(q) {
    S.q = q;
    $('q').value = q;
    S.tab = 'cards';
    render();
  }

  function wire() {
    gridSize = DD.card.gridSize(() => { if (S.tab === 'cards') renderCards(); });
    gridSize.mount($('gridsize'));
    new ResizeObserver(layoutCompact).observe($('cards'));
    $('q').value = S.q;
    $('q').addEventListener('input', e => { S.q = e.target.value; renderToolbar(); renderCards(); });
    $('view').addEventListener('click', e => {
      const b = e.target.closest('[data-view]');
      if (!b) return;
      S.view = b.dataset.view;
      localStorage.setItem('dd-deck-view', S.view);
      render();
    });
    $('viewmore').addEventListener('click', viewMenu);
    $('edit').addEventListener('click', toggleEdit);
    $('done').addEventListener('click', toggleEdit);
    $('addbtn').addEventListener('click', () => { if (loaded) addCards(); else wantsAdd = true; });
    $('more').addEventListener('click', moreMenu);
    $('add').addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.value.trim()) quickAdd(e.target);
    });
    document.addEventListener('click', act(async e => {
      const t = e.target;
      if (t.closest('.sheet, .popover, .site')) return;
      const tab = t.closest('[data-tab]');
      if (tab) { S.tab = tab.dataset.tab; return render(); }
      if (t.closest('#setcmd')) {
        const found = legends();
        return DD.menu(t.closest('#setcmd'), found.length ? found.map(c => ({ label: c.name, onSelect: act(() => change('commander', c)) })) : [{ heading: 'No legendary creature in this deck' }]);
      }
      if (t.closest('[data-basics]')) return setBasics();
      if (t.closest('#buy')) return DD.menu(t.closest('#buy'), [['tcg', 'TCGplayer'], ['ck', 'Card Kingdom'], ['copy', 'Copy the buy list']].map(([k, label]) => ({ label, onSelect: act(BUY[k]) })));
      if (t.closest('[data-add]')) return addCards();
      const back = t.closest('[data-reassemble]');
      if (back) { await post('/reassemble', { collection_ids: back.dataset.reassemble.split(',').map(Number) }); return reload(); }
      const unexpect = t.closest('[data-unexpect]');
      if (unexpect) { await post('/expected-cards/remove', { oracle_id: unexpect.dataset.unexpect, zone: unexpect.dataset.zone }); return reload(); }
      const sortButton = t.closest('[data-sort]');
      if (sortButton) {
        const k = sortButton.dataset.sort;
        S.ldir = S.lsort === k ? (S.ldir === 'asc' ? 'desc' : 'asc') : (['price', 'qty'].includes(k) ? 'desc' : 'asc');
        S.lsort = k;
        S.sort = Object.entries(SORT_COL).find(([, [c, d]]) => c === k && d === S.ldir)?.[0] || S.sort;
        return renderCards();
      }
      const term = t.closest('[data-q]');
      if (term) { e.preventDefault(); return setQuery(term.dataset.q); }
      if (t.closest('[data-reset]')) return setQuery('');
      if (t.closest('a[target]')) return;
      const entry = t.closest('[data-i]');
      if (!entry) return;
      e.preventDefault();
      if (entry.dataset.i === 'basics') { S.basics = !S.basics; return renderCards(); }
      const c = ROWS[+entry.dataset.i];
      const stepper = t.closest('[data-step]');
      if (stepper) return change('step', c, +stepper.dataset.step);
      if (t.closest('[data-cut]')) return change('cut', c);
      if (t.closest('[data-swap]')) return printingSheet(c);
      openCard(c, entry);
    }));
    addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('.trow, .tile, .crow')) e.target.click(); });
    phone.addEventListener('change', () => { if (loaded) render(); });
  }

  wire();
  load().then(() => {
    loaded = true;
    for (const el of document.querySelectorAll('[data-waits]')) el.disabled = false;
    if (wantsAdd) addCards();
  }, e => {
    // Nothing was read, so nothing may act on the deck or draw over this.
    $('tabs').hidden = $('stickybar').hidden = document.querySelector('.phead .actions').hidden = true;
    $('cards').innerHTML = `<div class="empty"><p>Deck not loaded: ${esc(e.message)}</p><a class="btn" href="/decks">All decks</a></div>`;
  });
})();
