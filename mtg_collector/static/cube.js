// /cubes/:id, built from the shared parts: the cube's header and completion, its cards in
// Compact, List or Grid, its packs and history, and editing as a mode. The search box is
// the only filter.

/* shared-add-copy.js calls these two by name. */
const esc = DD.esc;
const parseJsonField = v => (Array.isArray(v) ? v : JSON.parse(v || '[]'));

(function () {
  const $ = id => document.getElementById(id);
  const ctl = DD.ctable, money = DD.money;
  const phone = matchMedia('(max-width: 599px)');
  const CUBE_ID = +location.pathname.split('/').filter(Boolean)[1];
  const BASE = `/api/cubes/${CUBE_ID}`;

  const COLOURS = [['W', 'White', 'w'], ['U', 'Blue', 'u'], ['B', 'Black', 'b'], ['R', 'Red', 'r'], ['G', 'Green', 'g'],
    ['M', 'Multicolour', 'multicolor'], ['C', 'Colourless', 'c'], ['L', 'Lands', 'land']];
  const TYPES = ['Creature', 'Planeswalker', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Land'];
  const RARITIES = ['mythic', 'rare', 'uncommon', 'common'];
  const RARITY_WORDS = ['common', 'uncommon', 'rare', 'mythic'];
  const front = c => (c.type_line || '').split(' // ')[0].split('—')[0];
  const isLand = c => (c.type_line || '').includes('Land');
  // The basic lands a list folds into one row; the same test CubeRepository.build_from_rule applies.
  const isBasic = c => (c.type_line || '').startsWith('Basic') && isLand(c);
  // A card of the first type here its type line names: an artifact creature is a creature.
  const typeOf = c => ['Creature', 'Planeswalker', 'Instant', 'Sorcery', 'Enchantment', 'Artifact', 'Land']
    .find(t => (c.type_line || '').includes(t)) || 'Other';
  const colourOf = c => (/\bLand\b/.test(front(c)) ? 'L' : !c.colors.length ? 'C' : c.colors.length > 1 ? 'M' : c.colors[0]);
  const rarityRank = c => (RARITIES.includes(c.rarity) ? RARITIES.indexOf(c.rarity) : RARITIES.length);
  // Precedence: what needs attention first.
  const STATES = ['missing', 'extra', 'ordered', 'other', 'held'];
  const STATE_LABEL = { missing: 'missing', extra: 'extra', ordered: 'on order', other: 'other printing', held: 'held' };
  const STATE_BADGE = { missing: 'badge-danger-soft', extra: 'badge-warn', ordered: 'badge-accent', other: 'badge-other', held: 'badge-ok' };

  const colourName = k => COLOURS.find(c => c[0] === k);
  const GROUPS = {
    color: { label: 'Colour', key: colourOf, order: COLOURS.map(c => c[0]), name: k => colourName(k)[1] },
    type: { label: 'Type', key: typeOf, order: [...TYPES, 'Other'], name: t => (t === 'Sorcery' ? 'Sorceries' : t === 'Other' ? t : t + 's') },
    mv: { label: 'Mana value', key: c => String(Math.min(Math.floor(c.cmc || 0), 7)), order: ['0', '1', '2', '3', '4', '5', '6', '7'], name: k => (k === '7' ? 'MV 7+' : 'MV ' + k) },
    rarity: { label: 'Rarity', key: c => (RARITIES.includes(c.rarity) ? c.rarity : 'other'), order: [...RARITIES, 'other'], name: r => r[0].toUpperCase() + r.slice(1) },
    status: { label: 'Status', key: c => c.top, order: STATES, name: s => STATE_LABEL[s][0].toUpperCase() + STATE_LABEL[s].slice(1) },
  };
  const byName = (a, b) => a.name.localeCompare(b.name);
  // key: the list's column for this sort and the way it runs.
  const SORTS = {
    mv: { label: 'Mana value', col: ['cmc', 'asc'], fn: (a, b) => (a.cmc || 0) - (b.cmc || 0) || byName(a, b) },
    name: { label: 'Name', col: ['name', 'asc'], fn: byName },
    price: { label: 'Price', col: ['price', 'desc'], fn: (a, b) => (b.price ?? -1) - (a.price ?? -1) || byName(a, b) },
    rarity: { label: 'Rarity', col: ['rarity', 'asc'], fn: (a, b) => rarityRank(a) - rarityRank(b) || byName(a, b) },
  };
  // Stored under the names the views have always had.
  const VIEWS = [['columns', '≡', 'Compact'], ['table', '☰', 'List'], ['images', '▦', 'Grid']];

  const stored = (key, choices, otherwise) => {
    const value = localStorage.getItem(key);
    return choices.includes(value) ? value : otherwise;
  };
  const fromUrl = new URLSearchParams(location.search);
  const urlOr = (name, choices, saved) => (choices.includes(fromUrl.get(name)) ? fromUrl.get(name) : saved);
  const S = {
    tab: 'cards', edit: false, basics: false, q: fromUrl.get('q') || '',
    view: urlOr('view', VIEWS.map(v => v[0]), stored('cubeView', VIEWS.map(v => v[0]), 'columns')),
    sort: urlOr('sort', Object.keys(SORTS), stored('cubeSort', Object.keys(SORTS), 'mv')),
    group: urlOr('group', Object.keys(GROUPS), stored('cubeGroup', Object.keys(GROUPS), null)),
  };
  // The chosen sort's direction is kept with it. A sort in the URL brings its own direction.
  S.dir = Object.keys(SORTS).includes(fromUrl.get('sort'))
    ? urlOr('sort_dir', ['asc', 'desc'], SORTS[S.sort].col[1])
    : stored('cubeDir', ['asc', 'desc'], SORTS[S.sort].col[1]);
  [S.lsort, S.ldir] = [SORTS[S.sort].col[0], S.dir];
  // A parameter at its default is left out; sort_dir only when the sort is reversed.
  function syncUrl() {
    const p = new URLSearchParams();
    if (S.q) p.set('q', S.q);
    if (S.sort !== 'mv' || S.dir !== SORTS.mv.col[1]) {
      p.set('sort', S.sort);
      if (S.dir !== SORTS[S.sort].col[1]) p.set('sort_dir', S.dir);
    }
    if (S.view !== 'columns') p.set('view', S.view);
    if (S.group) p.set('group', S.group);
    const qs = p.toString();
    history.replaceState(null, '', qs ? `${location.pathname}?${qs}` : location.pathname);
  }
  let CUBE, PRINTINGS = new Map(), LINES = [], STRAYS = [], ROWS = [], ALL = [], FIT = null, COLW = null, gridSize;

  // A decklist has no room for steppers, so editing draws the list; a phone edits in the card sheet.
  const view = () => (S.edit && S.view === 'columns' && !phone.matches ? 'table' : S.view);
  // The group chosen, else by colour in columns and by type elsewhere.
  const group = () => S.group || (view() === 'columns' ? 'color' : 'type');

  // ── Server ──
  async function request(url, method = 'GET', body) {
    const res = await fetch(url, body === undefined ? { method }
      : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const text = await res.text();
    if (res.ok) return JSON.parse(text);
    let out;
    try { out = JSON.parse(text); } catch { out = { error: `HTTP ${res.status}: ${text.slice(0, 200)}` }; }
    throw new Error([out.error || text, ...(out.details || [])].join('\n'));
  }
  const act = fn => async (...args) => { try { await fn(...args); } catch (e) { DD.toast(e.message); } };
  // A write the person made: the refusal is shown in `errorEl`, and a success reads the cube
  // again so the page shows what the server holds.
  async function send(method, url, body, errorEl = $('edit-error')) {
    errorEl.textContent = '';
    try { await request(url, method, body); } catch (e) { errorEl.textContent = e.message; return false; }
    await load();
    return true;
  }
  const lineUrl = oracleId => `${BASE}/lines/${encodeURIComponent(oracleId)}`;
  const lineOf = oracleId => LINES.find(l => l.oracle_id === oracleId);

  // A copy of another printing than the line asks for: the line's, or with none, the rule's set.
  const isOther = (line, c, rule) => (line.printing_id ? c.printing_id !== line.printing_id
    : !!(rule && rule.set_code) && c.set_code !== rule.set_code);

  /* ── Counting ──
     A line of qty q is filled by the q lowest copy ids among what the cube holds, held or
     on order; then by ordered copies nothing holds.  A held copy of another printing
     than the line's (or, with none, another set than the rule's) is counted apart.
     What the cube holds past q is extra: on top of the q, never one of them. */
  function count(line, rule) {
    const owned = new Set(line.held.map(c => c.copy_id));
    const filling = [...line.held, ...line.held_on_order]
      .sort((a, b) => a.copy_id - b.copy_id).slice(0, line.qty);
    const mine = filling.filter(c => owned.has(c.copy_id));
    const otherCopies = mine.filter(c => isOther(line, c, rule));
    const held = mine.length - otherCopies.length;
    const ordered = filling.length - mine.length
      + Math.min(line.counts.on_order, line.qty - filling.length);
    const extra = line.held.length + line.held_on_order.length - filling.length;
    return { states: { held, other: otherCopies.length, ordered, extra, missing: line.qty - held - otherCopies.length - ordered }, otherCopies };
  }

  // A line or a loose copy, in the shape the shared parts take.
  function toRow(c) {
    return { ...c, set: (c.set_code || '').toUpperCase(), set_code: c.set_code || '', cn: c.collector_number ?? '', tcg: c.price, ck: null };
  }
  const printingName = c => `${c.set_code.toUpperCase()} #${c.collector_number}`;
  const heldAs = c => `held as ${c.otherCopies.map(printingName).join(', ')}`;
  const preferred = l => (l.printing_id ? printingName(l) : 'No preference');
  const stateText = c => STATES.filter(s => c.states[s]).map(s => `${c.states[s]} ${STATE_LABEL[s]}`).join(', ');
  const title = c => (c.top === 'other' ? heldAs(c) : c.top && c.top !== 'held' ? `${c.name} — ${stateText(c)}` : c.name);
  function chip(c) {
    if (!c.top || c.top === 'held') return '';
    const n = c.states[c.top];
    const label = c.top === 'other' ? 'other printing' : n === c.qty && c.top !== 'extra' ? STATE_LABEL[c.top] : `${n} ${STATE_LABEL[c.top]}`;
    const more = STATES.filter(s => s !== c.top && s !== 'held' && c.states[s] > 0).length;
    return `<span class="badge ${STATE_BADGE[c.top]}" title="${esc(c.top === 'other' ? heldAs(c) : stateText(c))}">${label}</span>${more ? `<span class="more">+${more}</span>` : ''}`;
  }
  const rowClass = c => [c.stray ? 'stray st-extra' : c.basicsRow ? `basics${S.basics ? ' open' : ''}` : 'line',
    c.top && c.top !== 'held' ? `st-${c.top}` : '', c.top === 'missing' || c.top === 'ordered' ? 'dim' : ''].join(' ').trim();

  const printingKey = (set, cn) => `${set.toLowerCase()} ${cn}`;
  function take(cube) {
    CUBE = cube;
    PRINTINGS = new Map(cube.printings.map(p => [printingKey(p.set_code, p.collector_number), p]));
    LINES = cube.lines.map(l => {
      const n = count(l, cube.source_rule);
      return { ...toRow(l), finish: DD.sharedFinish(l.held), stray: false, key: 'l:' + l.oracle_id, ...n, over: n.states.extra ? l.qty + n.states.extra : 0, top: STATES.find(s => n.states[s] > 0) || 'held' };
    });
    // A card with no line at all; a line's own extra copies are said on its row.
    const listed = new Set(cube.lines.map(l => l.oracle_id));
    STRAYS = cube.not_on_list.filter(c => !listed.has(c.oracle_id)).map(c => ({ ...toRow(c), stray: true, key: 'e:' + c.copy_id, qty: 1 }));
    ALL = [...LINES, ...STRAYS];
    FIT = null;
  }
  async function load() {
    take(await request(BASE));
    COLW = null;
    render();
  }

  // ── Header ──
  // "2 per common and uncommon, 1 per rare and mythic": neighbours sharing a quantity.
  function qtyPhrase(qty) {
    const groups = [];
    for (const rarity of RARITY_WORDS.filter(r => qty[r] > 0)) {
      const last = groups[groups.length - 1];
      if (last && last.n === qty[rarity]) last.names.push(rarity);
      else groups.push({ n: qty[rarity], names: [rarity] });
    }
    const join = names => (names.length < 2 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`);
    return groups.map(g => `${g.n} per ${join(g.names)}`).join(', ');
  }
  const NUMBER_WORDS = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'];
  const FILLER_WORDS = ['a', 'an', 'and', 'the', 'of', 'each', 'every', 'per', 'card', 'cards', 'cube', 'set', 'copy', 'copies'];
  const words = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || [])
    .map(w => (NUMBER_WORDS.includes(w) ? String(NUMBER_WORDS.indexOf(w) + 1) : w));
  // Whether the description says something the fact line does not.
  function descriptionAdds(description, fact, rule) {
    const filler = new Set([...FILLER_WORDS, ...(rule ? words(`${rule.set_name} ${rule.set_code}`) : [])]);
    const said = new Set(words(fact));
    return words(description).some(w => !filler.has(w) && !said.has(w));
  }

  const total = key => LINES.reduce((n, l) => n + l.states[key], 0);
  // Every copy past what the cube calls for: a line's, and all of a card with no line.
  const extras = () => total('extra') + STRAYS.length;
  const copies = () => LINES.reduce((n, l) => n + l.qty, 0);
  const buying = () => CUBE.buy_list.reduce((n, b) => n + b.qty, 0);

  function renderHead() {
    const rule = CUBE.source_rule, n = copies();
    $('title').textContent = CUBE.name;
    document.title = `${CUBE.name} — deckdumpster`;
    const long = rule ? `Set cube · ${rule.set_name} (${rule.set_code.toUpperCase()}) · ${qtyPhrase(rule.qty)}${rule.no_basics ? ', no basics' : ''}` : 'Cube';
    const short = rule ? `Set cube · ${rule.set_code.toUpperCase()} · ${RARITY_WORDS.map(r => rule.qty[r]).join('/')}` : 'Cube';
    $('facts').innerHTML = `<span class="not-phone">${esc(long)}</span><span class="only-phone">${esc(short)}</span>
      <span><b class="num">${LINES.length}</b> cards</span><span class="not-phone"><b class="num">${n}</b> copies</span>
      <span class="total-value"><b class="num">${money(CUBE.total_value, { whole: true })}</b></span>
      ${CUBE.storage_location ? `<span id="cube-location">Kept in ${esc(CUBE.storage_location)}</span>` : ''}`;
    const said = `${long} ${LINES.length} cards ${n} copies`;
    $('desc').hidden = !(CUBE.description && descriptionAdds(CUBE.description, said, rule));
    $('desc').textContent = $('desc').hidden ? '' : CUBE.description;

    const parts = [['held', total('held'), 'held'], ['other', total('other'), 'other printing'],
      ['ordered', total('ordered'), 'on order'], ['missing', total('missing'), 'missing']];
    $('meterbox').hidden = !n;
    $('meter').innerHTML = parts.map(([k, v]) => v ? `<i class="m-${k}" style="width:${v / n * 100}%"></i>` : '').join('');
    $('meter').setAttribute('aria-label', `${parts.map(([, v, l]) => `${v} ${l}`).join(', ')} of ${n} copies`);
    // Each count is the search for it: a click puts is:missing (and the rest) in the search; again, clears it.
    $('legend').innerHTML = parts.map(([k, v, l]) => v
      ? `<button type="button" class="count m-${k}" data-term="is:${k}" aria-pressed="${S.q.trim() === 'is:' + k}" title="Search is:${k}"><b class="num">${v}</b> ${l}</button>`
      : `<span class="count m-${k} not-phone"><b class="num">0</b> ${l}</span>`).join('')
      + (extras() ? `<button type="button" class="count m-extra" data-term="is:extra" aria-pressed="${S.q.trim() === 'is:extra'}" title="Search is:extra"><b class="num">${extras()}</b> extra</button>` : '')
      + `<span class="of not-phone">${n - total('missing')} of ${n} copies</span>`;

    const plan = planSwaps(), of = (...kinds) => plan.filter(p => kinds.includes(p.kind)).length;
    const kinds = [[of('missing', 'compromise'), 'fill', 'missing'], [of('ordered'), 'replace', 'on order'], [of('other'), 'replace', 'in another printing']].filter(k => k[0]);
    const uses = kinds.map(([n, verb, what], i) => `${verb === kinds[i - 1]?.[1] ? '' : verb + ' '}${n} ${what}`).join(' and ');
    $('fillnote').hidden = !plan.length;
    $('fillnote').innerHTML = plan.length
      ? `<span><b class="num">${plan.length}</b> ${plan.length === 1 ? 'card' : 'cards'} you own can ${uses}.</span>
        <button type="button" class="btn btn-primary" id="fill">Assign ${plan.length === 1 ? 'it' : 'them'}…</button>` : '';
    $('buy').hidden = !buying();
    $('buy').textContent = `Buy ${buying()} missing ▾`;
    $('edit').textContent = S.edit ? 'Done' : 'Edit';
    $('edit').className = S.edit ? 'btn btn-primary' : 'btn';
    // Tabs only when there is a choice: Packs when the cube has packs; History is reached from ⋯.
    $('tabs').hidden = !CUBE.packs.length && S.tab === 'cards';
    $('tabs').innerHTML = [['cards', 'Cards', LINES.length], ...(CUBE.packs.length ? [['packs', 'Packs', CUBE.packs.length]] : []), ['history', 'History', null]]
      .map(([k, l, c]) => `<button type="button" role="tab" data-tab="${k}" aria-selected="${S.tab === k}">${l}${c != null ? `<span class="num">${c}</span>` : ''}</button>`).join('');
  }

  // ── Search: the cube's own terms, the terms a click on the list writes, and words. ──
  function hit(c, raw) {
    const t = raw.replace(/"/g, '');
    let m;
    if (t === 'is:extra') return !!c.stray || c.states.extra > 0;
    if (t === '-is:extra') return !c.stray && !c.states.extra;
    if ((m = t.match(/^(-?)is:(missing|ordered|other|held)$/))) return !c.stray && (c.states[m[2]] > 0) !== !!m[1];
    if ((m = t.match(/^c:([wubrgmcl]+)$/))) return m[1].includes(colourOf(c).toLowerCase());
    if ((m = t.match(/^t:(.+)/))) return (c.type_line || '').toLowerCase().includes(m[1]);
    if ((m = t.match(/^s:(.+)/))) return c.set_code === m[1];
    if ((m = t.match(/^r:(.)/))) return (c.rarity || '')[0] === m[1];
    if ((m = t.match(/^mv=(\d+)/))) return c.cmc === +m[1];
    return [c.name, c.type_line, c.oracle_text].some(v => (v || '').toLowerCase().includes(t));
  }
  function visible() {
    const terms = S.q.trim().toLowerCase().match(/(?:[a-z-]+[:=])?"[^"]*"|\S+/g) || [];
    const found = list => list.filter(c => terms.every(t => hit(c, t)));
    return { lines: found(LINES), strays: found(STRAYS) };
  }

  // ── Toolbar ──
  function renderToolbar() {
    const v = view();
    $('view').innerHTML = VIEWS.map(([k, icon, l]) =>
      `<button type="button" data-view="${k}" aria-pressed="${v === k}" aria-label="${l}" title="${l}">${icon}<span class="only-wide"> ${l}</span></button>`).join('');
    $('gridsize').hidden = v !== 'images';
    const found = S.q.trim() ? visible() : null;
    $('tcount').innerHTML = found ? `<b class="num">${found.lines.length + found.strays.length}</b> of ${LINES.length}` : '';
  }

  // ── Cards ──
  // Each of SORTS runs its own natural way; S.dir says whether to reverse it.
  const sortRows = list => {
    if (view() === 'table') return ctl.sort(list, S.lsort, S.ldir, OWN_SORTERS);
    const sorted = [...list].sort(SORTS[S.sort].fn);
    return S.dir === SORTS[S.sort].col[1] ? sorted : sorted.reverse();
  };

  // The groups on screen, each with its rows; in one group, its basic lands fold into one row
  // unless a search is narrowing the list. The cards the cube holds but does not call for come last.
  function sections({ lines, strays }) {
    const g = GROUPS[group()], by = new Map();
    for (const c of lines) {
      const k = g.key(c);
      if (!by.has(k)) by.set(k, []);
      by.get(k).push(c);
    }
    const out = g.order.filter(k => by.has(k)).map(k => ({ id: k, name: g.name(k), n: by.get(k).length, rows: sortRows(by.get(k)) }));
    if (strays.length) out.push({ id: 'stray', name: 'Not part of this cube', n: strays.length, rows: sortRows(strays) });
    return out;
  }
  function fold(rows) {
    const basics = rows.filter(c => !c.stray && isBasic(c));
    if (!basics.length || S.q.trim()) return rows;
    const n = basics.reduce((s, c) => s + c.qty, 0), extra = basics.reduce((s, c) => s + c.states.extra, 0);
    const row = { i: 'basics', basicsRow: true, peek: false, name: 'Basic lands', qty: n, type_line: [...new Set(basics.map(c => c.name))].join(', '),
      mana_cost: '', cmc: '', colors: [], set: '', set_code: '', cn: '', tcg: null, ck: null, states: { held: 0, extra }, over: extra ? n + extra : 0 };
    return [...rows.filter(c => !basics.includes(c)), row, ...(S.basics ? basics.map(c => ({ ...c, sub: true })) : [])];
  }

  // More held than wanted: 3/2, and how many extra after the name.
  const overText = c => `${c.over}<span class="of">/${c.qty}</span>`;
  const extraOf = c => c.states?.extra || 0;
  const compactRow = c => DD.cols.row(c, {
    cls: [rowClass(c), c.sub ? 'sub' : ''].join(' ').trim(),
    title: c.basicsRow ? c.type_line : title(c),
    qty: c.over ? overText(c) : c.qty, extra: extraOf(c),
  });
  const icon = k => {
    const colour = colourName(k);
    return group() === 'color' && colour ? `<i class="ms ms-${colour[2]} ms-cost"></i>` : '';
  };
  function renderCompact(found) {
    const sub = GROUPS[group() === 'type' ? 'color' : 'type'];
    return DD.cols.render(sections(found).map(s => {
      const rows = fold(s.rows);
      return { id: s.id, name: s.name, n: s.n, icon: icon(s.id),
        subs: sub.order.map(k => ({ key: k, list: rows.filter(c => (c.basicsRow ? sub.key({ type_line: 'Land', colors: [] }) : sub.key(c)) === k) }))
          .filter(x => x.list.length)
          .map(x => ({ name: sub.name(x.key), icon: icon(s.id), n: x.list.filter(c => !c.basicsRow && !c.sub).length || x.list.length, rows: x.list })) };
    }), compactRow);
  }
  function layoutCompact() {
    const el = document.querySelector('#cards .colcards');
    if (!el) return;
    document.documentElement.style.setProperty('--crow-qty', LINES.some(c => c.over) ? '26px' : '18px');
    COLW ??= DD.cols.measure(ROWS.map(c => compactRow(c)).join(''));
    // The chips are a jump index, shown only when the flow is down to one column.
    $('colchips').hidden = DD.cols.layout(el, $('cards'), COLW) > 1 || el.querySelectorAll('h2').length < 2;
  }

  // ── The list: the shared table, grouped, with the cube's own columns ──
  const stepper = c => `<span class="stepper"><button type="button" data-step="-1" aria-label="One fewer ${esc(c.name)}">−</button><span class="num">${c.qty}</span><button type="button" data-step="1" aria-label="One more ${esc(c.name)}">+</button></span>`;
  const editable = c => !c.stray && !c.basicsRow;
  // A card with no printing has no set, number or price to show or to link.
  const printed = key => (c, o) => (c.set_code ? ctl.COLUMNS[key].cell(c, o) : key === 'price' ? '—' : '');
  const OWN_COLUMNS = {
    // A line only partly filled, or past its quantity, says so here: held/qty. The words are in the card sheet.
    qty: { label: 'In cube', w: '56px', cell: c => (c.over ? `<span class="num">${overText(c)}</span>` : !c.stray && !c.basicsRow && c.states.held > 0 && c.states.held < c.qty
      ? `<span class="num">${c.states.held}<span class="of">/${c.qty}</span></span>` : `<span class="num">${c.qty}</span>`) },
    step: { label: 'In cube', w: '92px', nosort: true, cell: c => (editable(c) ? stepper(c) : `<span class="num">${c.qty}</span>`) },
    set: { cell: printed('set') }, cn: { cell: printed('cn') }, price: { cell: printed('price') },
    printing: { label: 'Printing', w: '120px', nosort: true,
      cell: c => (editable(c) ? `<button type="button" class="btn btn-ghost" data-swap title="Preferred printing of ${esc(c.name)}">${esc(preferred(c))} ▾</button>` : '') },
    cut: { label: '', w: '36px', nosort: true,
      cell: c => (editable(c) ? `<button type="button" class="btn btn-icon btn-ghost" data-cut aria-label="Cut ${esc(c.name)}">✕</button>` : '') },
  };
  const OWN_SORTERS = { standing: c => (c.top ? STATES.indexOf(c.top) : STATES.length), rarity: rarityRank };
  function renderList(found) {
    const editing = S.edit && !phone.matches;
    const cols = ctl.resolve([editing ? 'step' : 'qty', 'name', 'type', 'mana',
      ...(editing ? ['printing'] : ['set', 'cn']), 'price', ...(editing ? ['cut'] : [])], OWN_COLUMNS);
    return ctl.render({ groups: sections(found).map(s => ({ ...s, rows: fold(s.rows) })), cols, fit: (FIT ??= ctl.measure(ALL, cols)), sort: S.lsort, dir: S.ldir, rowClass, tags: c => DD.extraMark(extraOf(c)) });
  }

  const tile = c => `<div class="tile ${rowClass(c)}" tabindex="0" data-i="${c.i}" data-key="${esc(c.key)}" title="${esc(title(c))}">${DD.frame(c)}${c.over ? DD.count(c.over, '', c.qty) : DD.count(c.qty)}${
    chip(c) ? `<span class="stchip">${chip(c).replace(/<span class="more">.*<\/span>/, '')}</span>` : ''}</div>`;
  function renderImages(found) {
    return `<div class="tiles-wrap">${sections(found).map(s => {
      const rows = fold(s.rows), basics = rows.find(c => c.basicsRow);
      return `<section class="group" id="g-${esc(s.id)}"><h2>${esc(s.name)}<span class="num">${s.n}</span></h2>
        <div class="tiles" style="--gcols:${gridSize.value}">${rows.filter(c => !c.basicsRow).map(tile).join('')}</div>
        ${basics ? `<button type="button" class="btn basics-toggle" data-i="basics" aria-expanded="${S.basics}">Basic lands (${basics.qty})</button>` : ''}</section>`;
    }).join('')}</div>`;
  }

  function renderCards() {
    const found = visible(), v = view(), any = found.lines.length + found.strays.length;
    $('colchips').hidden = true;
    $('cards').dataset.view = v;
    $('cards').innerHTML = !(LINES.length + STRAYS.length) ? '<div class="empty"><p>No cards yet.</p><button type="button" class="btn" data-add>Add a card</button></div>'
      : !any ? `<div class="empty"><p>No cards match <b>${esc(S.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`
      : v === 'columns' ? renderCompact(found) : v === 'images' ? renderImages(found) : renderList(found);
    // The jump strip: in Compact only while its columns fold to one, since side by side the groups
    // are all in view; in List and Grid the groups always stack.
    if (any) {
      const secs = sections(found);
      $('colchips').innerHTML = secs.map(s =>
        `<button type="button" class="chip" data-jump="${esc(s.id)}">${icon(s.id)}${esc(s.name)} <span class="num">${s.n}</span></button>`).join('');
      if (v === 'columns') layoutCompact();
      else $('colchips').hidden = secs.length < 2;
    }
    // The shared parts know a row by its index; the key names its card for the page's own use.
    for (const el of $('cards').querySelectorAll('.crow[data-i], .trow[data-i]')) {
      if (el.dataset.i !== 'basics') el.dataset.key = ROWS[+el.dataset.i].key;
    }
    document.documentElement.style.setProperty('--stickyh', $('stickybar').offsetHeight + 'px');
  }

  // ── Packs and history ──
  function renderPacks() {
    $('packs').innerHTML = `<div id="pack-panel-error" class="bad"></div>${CUBE.packs.map(p => `<div class="pack" data-deck-id="${p.id}">
      <a href="/decks/${p.id}">${esc(p.name)}</a>${DD.cost(p.color_identity.map(c => `{${c}}`).join(''))}
      <span class="muted">${p.card_count} cards</span>
      <button type="button" class="btn remove-pack" data-deck-id="${p.id}">Remove</button></div>`).join('')}`;
  }
  // Newest first.
  function renderHistory() {
    const num = (a, b) => `${a == null ? '—' : esc(a)} → ${b == null ? '—' : esc(b)}`;
    const kind = c => (c.qty_before == null ? 'added' : c.qty_after == null ? 'cut' : 'changed');
    const rows = [...CUBE.changes].sort((a, b) => b.id - a.id).map(c => `<tr class="change-entry ${kind(c)}">
        <td class="num muted">${esc(String(c.changed_at).slice(0, 10))}</td><td>${esc(c.name == null ? c.oracle_id : c.name)}</td>
        <td><b>${kind(c)}</b> qty ${num(c.qty_before, c.qty_after)}<div class="muted">printing ${num(c.printing_before, c.printing_after)}</div></td></tr>`).join('');
    $('history').innerHTML = rows ? `<table class="table" id="change-log"><thead><tr><th>Date</th><th>Card</th><th>Change</th></tr></thead><tbody>${rows}</tbody></table>`
      : '<div class="empty"><p>No changes yet.</p></div>';
  }

  function render() {
    if (S.tab === 'packs' && !CUBE.packs.length) S.tab = 'cards';
    ROWS = [...LINES, ...STRAYS];
    ROWS.forEach((c, i) => { c.i = i; });
    renderHead();
    renderToolbar();
    // The page's controls start hidden: none works until there is a cube to draw.
    $('actions').hidden = false;
    $('stickybar').hidden = $('cards').hidden = S.tab !== 'cards';
    $('packs').hidden = S.tab !== 'packs';
    $('history').hidden = S.tab !== 'history';
    $('editbar').hidden = !S.edit || S.tab !== 'cards';
    if (S.tab === 'cards') renderCards();
    else if (S.tab === 'packs') renderPacks();
    else renderHistory();
  }

  function setQuery(q) {
    S.q = q;
    $('q').value = q;
    S.tab = 'cards';
    syncUrl();
    render();
  }
  function setEdit(on) {
    S.edit = on;
    S.tab = 'cards';
    render();
    if (on && !phone.matches) $('add-card').focus();
  }

  // ── Changing lines ──
  function step(line, delta) {
    const next = line.qty + delta;
    return send('PUT', lineUrl(line.oracle_id), next > 0 ? { qty: next, printing_id: line.printing_id } : { qty: 0 });
  }
  const cut = line => send('PUT', lineUrl(line.oracle_id), { qty: 0 });
  // A line's free copies in the order to assign them: the printing it asks for first, then non-foil.
  const freeOf = line => [...line.free].sort((a, b) => isOther(line, a, CUBE.source_rule) - isOther(line, b, CUBE.source_rule)
    || (a.finish !== 'nonfoil') - (b.finish !== 'nonfoil') || a.copy_id - b.copy_id);

  // The places a line has, what needs attention first: a gap, a copy past its number, one on order, another printing,
  // then what is settled. A copy in a pack is the pack's to change.
  function slotsOf(line) {
    const rule = CUBE.source_rule;
    const owned = new Set(line.held.map(c => c.copy_id));
    const filling = [...line.held, ...line.held_on_order].sort((a, b) => a.copy_id - b.copy_id).slice(0, line.qty);
    const past = [...line.held, ...line.held_on_order].filter(c => !filling.includes(c));
    const loose = line.on_order.slice(0, line.qty - filling.length);
    const slots = [
      ...filling.map(c => ({ copy: c, held: true, state: !owned.has(c.copy_id) ? 'ordered' : isOther(line, c, rule) ? 'other' : 'held' })),
      ...past.map(c => ({ copy: c, held: true, state: 'extra' })),
      ...loose.map(c => ({ copy: c, held: false, state: 'ordered' })),
      ...Array.from({ length: line.qty - filling.length - loose.length }, () => ({ copy: null, held: false, state: 'missing' })),
    ];
    return slots.sort((a, b) => STATES.indexOf(a.state) - STATES.indexOf(b.state));
  }

  // The best use of what is free. A gap takes any copy; a copy on order, then one of another
  // printing, gives way only to an owned copy of the printing the line asks for.
  function planSwaps() {
    const rule = CUBE.source_rule;
    return LINES.flatMap(line => {
      const free = freeOf(line), slots = slotsOf(line).filter(s => !s.copy?.pack_id), plan = [];
      for (const kind of ['missing', 'ordered', 'other']) {
        for (const slot of slots.filter(s => s.state === kind)) {
          if (!free.length || (kind !== 'missing' && isOther(line, free[0], rule))) break;
          const into = free.shift();
          plan.push({ line, kind: kind === 'missing' && isOther(line, into, rule) ? 'compromise' : kind,
            in: into, out: slot.copy, swap: { in: into.copy_id, out: slot.held ? slot.copy.copy_id : null } });
        }
      }
      return plan;
    });
  }

  // How many copies stand in each state once these swaps are made, by the page's own count.
  function totalsAfter(swaps) {
    const out = new Set(swaps.map(s => s.out)), into = new Set(swaps.map(s => s.in));
    const stays = c => !out.has(c.copy_id), sum = { held: 0, other: 0, ordered: 0, extra: 0, missing: 0 };
    for (const line of LINES) {
      const onOrder = line.held_on_order.filter(stays);
      const { states } = count({ ...line, held: [...line.held.filter(stays), ...line.free.filter(c => into.has(c.copy_id))], held_on_order: onOrder,
        counts: { ...line.counts, on_order: line.counts.on_order + line.held_on_order.length - onOrder.length } }, CUBE.source_rule);
      for (const k of STATES) sum[k] += states[k];
    }
    return sum;
  }

  // One write, and Undo is the same write turned round. A card sheet left open is opened
  // again, on the printing now held.
  async function swap(swaps, said, last = false) {
    try {
      await request(`${BASE}/swap`, 'POST', { swaps });
    } finally {  // refused or not, what is shown next is the cube as it now is
      await load();
      reopenCard();
    }
    DD.toast(said, last ? {} : { undo: act(() => swap(swaps.map(s => ({ in: s.out, out: s.in })), 'Undone', true)) });
  }

  // `what` for a row of the sheet, and its box, by what the copy does.
  const KINDS = {
    missing: { title: 'Missing', what: p => esc(printingName(p.in)) },
    ordered: { title: 'On order', box: 'Replace these. They stay on their orders and arrive unassigned.',
      what: p => `${esc(printingName(p.in))} · instead of ${p.out.order_id ? `Order #${p.out.order_id}` : 'one on order'}` },
    other: { title: 'Other printings', box: 'Replace these. The old copies become unassigned.',
      what: p => `<b>${esc(printingName(p.out))}</b> → ${esc(printingName(p.in))}` },
    compromise: { title: 'Missing, free only in another printing', box: 'Assign these too. Their lines show as other printing.',
      what: p => `<b>${esc(printingName(p.in))}</b> for ${esc(p.line.printing_id ? printingName(p.line) : CUBE.source_rule.set_code.toUpperCase())}` },
  };
  function assignSheet() {
    const plan = planSwaps();
    // Copies that do the same thing for the same card are one row.
    const rows = kind => {
      const by = new Map();
      for (const p of plan.filter(x => x.kind === kind)) {
        const what = KINDS[kind].what(p), key = p.line.key + what;
        if (!by.has(key)) by.set(key, { ids: [], card: DD.listName(p.line), what });
        by.get(key).ids.push(p.in.copy_id);
      }
      return [...by.values()].map(r => ({ ...r, name: r.ids.length > 1 ? `${r.ids.length} × ${r.card}` : r.card }));
    };
    const taken = ids => plan.filter(p => ids.includes(p.in.copy_id));
    DD.review({
      title: `Assign ${plan.length} ${plan.length === 1 ? 'card' : 'cards'} you own`, verb: 'Assign',
      text: 'None of these is in a deck, cube, binder or box.',
      ids: plan.map(p => p.in.copy_id),
      facts: ids => {
        const to = totalsAfter(taken(ids).map(p => p.swap));
        return [['In hand', `${total('held') + total('other')} → ${to.held + to.other} of ${copies()}`],
          ['On order', `${total('ordered')} → ${to.ordered}`],
          ...(total('missing') ? [['Missing', `${total('missing')} → ${to.missing}`]] : [])];
      },
      groups: Object.entries(KINDS).map(([kind, k]) => ({ title: k.title, box: k.box, rows: rows(kind) })).filter(g => g.rows.length),
      run: ids => swap(taken(ids).map(p => p.swap), `Assigned ${ids.length} ${ids.length === 1 ? 'card' : 'cards'}`),
    });
  }

  // ── Sheets ──
  function form(heading, body, buttons) {
    const layer = DD.sheet(`<h2>${esc(heading)}</h2>${body}<div class="foot">${buttons}</div>`);
    return { layer, el: layer.el, close: layer.close, q: s => layer.el.querySelector(s) };
  }
  const CANCEL = '<button type="button" class="btn btn-ghost" data-close>Cancel</button>';
  const button = (id, label, cls = 'btn-primary') => `<button type="button" class="btn ${cls}" id="${id}">${label}</button>`;
  const printingsOf = oracleId => request(`/api/printings/by-oracle/${encodeURIComponent(oracleId)}`);

  // "No preference" first; choosing sends the line's new printing.
  async function printingSheet(line, after = () => {}) {
    const printings = await printingsOf(line.oracle_id);
    const f = form(`Preferred printing of ${line.name}`,
      `<button type="button" class="btn" data-printing="" aria-current="${!line.printing_id}">No preference</button>${DD.card.printingPicker(printings, line.printing_id)}`, CANCEL);
    f.el.addEventListener('click', act(async e => {
      const pick = e.target.closest('[data-printing]');
      if (!pick || pick.dataset.printing === (line.printing_id || '')) return;
      f.close();
      await send('PUT', lineUrl(line.oracle_id), { qty: line.qty, printing_id: pick.dataset.printing || null });
      after();
    }));
  }

  // ── The card sheet: the shared one, with the cube's own section ──
  const samePrinting = (a, b) => a.set_code === b.set_code && String(a.cn) === String(b.cn);
  // The printings the sheet can switch between for a line: each other one held, then the one it asks for.
  function printingsFor(c) {
    if (c.stray || !c.set_code) return [];
    const wanted = { set_code: c.set_code, cn: c.cn, label: 'Wanted' };
    const held = c.otherCopies.map(x => ({ set_code: x.set_code, cn: x.collector_number, label: 'Held' }))
      .filter((x, i, all) => all.findIndex(y => samePrinting(x, y)) === i);
    // A line with no preference can show the very printing held: it is offered once.
    return held.length ? [...held, ...(held.some(x => samePrinting(x, wanted)) ? [] : [wanted])] : [];
  }
  // The printings a line's free copies come in, each once.
  const freePrintings = c => freeOf(c).filter((f, i, all) => all.findIndex(x => x.printing_id === f.printing_id) === i);
  // One row for each place the line has: what fills it, and the one move that betters it.
  // Naming the copy that comes in lets the button say what to do with the cards in hand.
  const SLOT = { extra: 'Extra', held: 'Held', other: 'Other printing', ordered: 'On order', missing: 'Missing' };
  function slotRows(c) {
    const printings = freePrintings(c), best = printings.find(f => !isOther(c, f, CUBE.source_rule));
    const btn = (name, label, cls) => `<button type="button" class="btn ${cls}" data-act="${name}">${label}</button>`;
    return slotsOf(c).map(({ copy, held, state }) => {
      const out = held ? copy.copy_id : '', fixed = copy?.pack_id;
      let go = '';
      if (state === 'missing' && printings.length > 1) go = btn('pick', 'Assign ▾', 'btn-primary');
      else if (state === 'missing' && printings.length) go = btn(`swap::${printings[0].copy_id}`, `Assign ${esc(printingName(printings[0]))}`, 'btn-primary');
      else if ((state === 'ordered' || state === 'other') && best && !fixed) go = btn(`swap:${out}:${best.copy_id}`, best.printing_id === copy.printing_id ? 'Use the one you own' : `Swap for ${esc(printingName(best))}`, 'btn-primary');
      const order = copy?.order_id ? ` · <a href="/orders/${copy.order_id}">#${copy.order_id}</a>` : '';
      return `<div class="slot st-${state}"><span class="pr">${copy ? esc(printingName(copy)) : '—'}</span><span class="is">${SLOT[state]}${order}</span>
        <span class="do">${go}${held && !fixed ? btn(`swap:${out}:`, 'Release', 'btn-ghost') : ''}</span></div>`;
    }).join('');
  }
  // shown: the printing in view; other: its card, when it is not the line's own, whose price is given.
  function cubeSection(c, shown, other) {
    const p = other ? { ...other, price: other.tcg } : c;
    const price = p.price == null ? '—' : p.set_code
      ? `${money(p.price)} · <a href="${esc(ctl.sfUrl(p))}" target="_blank" rel="noopener">Scryfall</a> · <a href="${esc(ctl.ckUrl(p))}" target="_blank" rel="noopener">Card Kingdom</a>` : money(p.price);
    const choices = printingsFor(c);
    const printing = choices.length
      ? `<span class="seg" role="group" aria-label="Printing shown">${choices.map(x =>
        `<button type="button" data-act="show:${esc(x.set_code)}:${esc(x.cn)}" aria-pressed="${samePrinting(x, shown)}">${x.label}: ${esc(x.set_code.toUpperCase())} #${esc(x.cn)}</button>`).join('')}</span>`
      : esc(preferred(c));
    const act = (name, label, cls = '') => `<button type="button" class="btn${cls}" data-act="${name}">${label}</button>`;
    const buttons = c.stray ? (c.pack_id ? '' : act(`swap:${c.copy_id}:`, 'Release'))
      : (S.edit ? `<span class="stepper"><button type="button" data-act="qty-dec" aria-label="One fewer">−</button><span class="num">${c.qty}</span><button type="button" data-act="qty-inc" aria-label="One more">+</button></span>
          ${act('printing', `${esc(preferred(c))} ▾`)}${act('cut', 'Cut', ' btn-danger')}` : '');
    return `<section class="sect cube-sect"><div class="sect-head"><h2>In this cube</h2></div>
      <dl class="facts">${c.stray ? '' : `<dt>Quantity</dt><dd class="num">${c.qty}</dd>`}${c.stray || c.over ? `<dt>Status</dt><dd>${c.stray ? 'Not part of this cube' : `${c.states.extra} extra`}</dd>` : ''}${c.stray ? '' : `<dt>Printing</dt><dd>${printing}</dd>`}<dt>Price</dt><dd class="num">${price}</dd></dl>
      ${c.stray ? '' : `<div class="slots">${slotRows(c)}</div>`}
      ${buttons ? `<div class="buyrow">${buttons}</div>` : ''}</section>`;
  }
  // The sheet shows the card you hold: a line held only in another printing opens on that printing,
  // and its Printing row switches between the printings held and the one the line asks for.
  // ?old in the address opens the sheet as it was, for comparing the two.
  function openCard(row, opener, show) {
    if (!location.search.includes('old')) return openModal(row, opener);
    const choices = printingsFor(row);
    const own = { set_code: row.set_code, cn: row.cn };
    const shown = show || (choices.length && !row.states.held ? choices[0] : own);
    const asked = samePrinting(shown, own);
    const key = row.key;
    const current = () => [...LINES, ...STRAYS].find(c => c.key === key);
    // The printing whole, as the cube's read brought it; the line's own fields stand over it.
    const info = PRINTINGS.get(printingKey(shown.set_code, shown.cn));
    const whole = info && { ...info, set: info.set_code.toUpperCase(), cn: info.collector_number, tcg: info.tcg_price, ck: info.ck_price };
    const card = asked
      ? { ...whole, name: row.name, type_line: row.type_line, mana_cost: row.mana_cost, cmc: row.cmc, rarity: row.rarity,
        image_uri: row.image_uri, oracle_text: row.oracle_text, layout: row.layout, set: row.set, set_code: row.set_code, cn: row.cn, tcg: row.price }
      : whole;
    const sheetAct = act(async (name, { sheet }) => {
      const c = current();
      // show:<set>:<number> opens the sheet again on that printing.
      if (name.startsWith('show:')) {
        const [, set_code, cn] = name.split(':');
        sheet.close();
        return openCard(c, opener, { set_code, cn });
      }
      if (name === 'printing') return printingSheet(c);
      if (name === 'pick') {
        return DD.menu(sheet.el.querySelector('[data-act="pick"]'), freePrintings(c)
          .map(f => ({ label: printingName(f), onSelect: () => sheetAct(`swap::${f.copy_id}`, { sheet }) })));
      }
      if (name.startsWith('swap:')) {
        const [out, into] = name.split(':').slice(1).map(x => (x ? +x : null));
        const all = c.stray ? [c] : [...c.held, ...c.held_on_order, ...c.free], named = id => printingName(all.find(x => x.copy_id === id));
        return swap([{ in: into, out }], into ? `${out ? 'Swapped in' : 'Assigned'} ${named(into)}` : `Released ${named(out)}`);
      }
      if (name === 'cut') await cut(c);
      else await step(c, name === 'qty-inc' ? 1 : -1);
      // The sheet follows the cube as read again; a card that left it closes.
      if (current()) sheet.refresh();
      else sheet.close();
    });
    const sheet = DD.card.sheet.open(card, { act: sheetAct, flavor: () => [card.flavor_text], extra: () => (current() ? cubeSection(current(), shown, asked ? null : card) : '') }, { opener });
    cardOpen = { sheet, current, opener };
  }
  // ── The one card modal, with what the card is to this cube ──
  function openModal(row, opener) {
    const key = row.key, current = () => [...LINES, ...STRAYS].find(c => c.key === key);
    const choices = printingsFor(row), at = choices.length && !row.states.held ? choices[0] : { set_code: row.set_code, cn: row.cn };
    const p = PRINTINGS.get(printingKey(at.set_code, at.cn));
    const card = { ...p, name: row.name, set: at.set_code.toUpperCase(), set_code: at.set_code, cn: at.cn, tcg: p.tcg_price, ck: p.ck_price };
    const STATE = { extra: 'Extra', other: 'Other printing', ordered: 'On order', missing: 'Missing' };
    const byId = id => slots().find(x => x.copy?.copy_id === id);
    const slots = () => (current()?.stray ? [{ copy: current(), held: true, state: 'extra' }] : current() ? slotsOf(current()) : []);
    const count = (n, tone, label) => (n ? ` <span class="badge ${tone}">${n} ${label}</span>` : '');
    const place = {
      title: `In ${esc(CUBE.name)}`,
      expect: slots().length,
      gone: () => !current(),
      copies: all => slots().map(x => (x.copy
        ? { copy: all.find(c => c.id === x.copy.copy_id), state: x.state === 'held' ? '<span class="muted">In the cube</span>' : x.state === 'ordered' && x.copy.order_id ? `On order · <a href="/orders/${x.copy.order_id}">#${x.copy.order_id}</a>` : STATE[x.state],
          tone: x.state === 'held' ? '' : x.state, fixed: x.copy.pack_id && `in ${CUBE.packs.find(k => k.id === x.copy.pack_id)?.name}` }
        : { ghost: current().printing_id ? `${current().set} ${current().cn}` : 'Any', state: 'Missing', tone: 'missing' })).filter(r => r.ghost || r.copy),
      stats: () => {
        const c = current();
        if (c.stray) return 'not on its list';
        const n = c.states;
        return `<b>${n.held + n.other + n.extra}</b> of ${c.qty}${count(n.extra, 'badge-warn', 'extra')}${count(n.ordered, 'badge-accent', 'on order')}${count(n.missing, 'badge-danger-soft', 'missing')}`;
      },
      controls: () => (current().stray ? 'The list has no line for this card.<button type="button" class="btn btn-ghost push" data-act="line">Add it to the list</button>'
        : `<span>Wants <span class="stepper"><button type="button" data-act="qty-dec" aria-label="One fewer">−</button><span class="num">${current().qty}</span><button type="button" data-act="qty-inc" aria-label="One more">+</button></span></span>
          <span>in <button type="button" class="btn" data-act="which">${esc(preferred(current()).replace('No preference', 'any printing'))} ▾</button></span>
          <button type="button" class="btn btn-ghost push" data-act="cut">Cut</button>`),
      action: (r, copy) => {
        const c = current();
        if (r?.ghost) return ['buy-one', 'Buy ▾', false, true];
        if (r) return byId(copy.id).copy.pack_id || !byId(copy.id).held ? null : ['release', 'Release', false];
        if (c.stray || !c.free.some(f => f.copy_id === copy.id)) return null;
        const free = { ...copy, collector_number: copy.collector_number };
        if (c.states.missing) return ['take', 'Assign', true];
        const out = slots().find(x => (x.state === 'ordered' || x.state === 'other') && !x.copy.pack_id && !isOther(c, free, CUBE.source_rule));
        return out ? ['take', 'Swap in', true] : null;
      },
      // The copies that could fill the line first, the printing it asks for before any other.
      rank: copy => { const i = freeOf(current()).findIndex(f => f.copy_id === copy.id); return i < 0 ? Infinity : i; },
      act: async (name, copy, button) => {
        const c = current();
        if (name === 'release') return quietSwap([{ in: null, out: copy.id }], 'Released');
        if (name === 'take') {
          const out = c.states.missing ? null : slots().find(x => x.state === 'ordered' || x.state === 'other');
          return quietSwap([{ in: copy.id, out: out?.held ? out.copy.copy_id : null }], 'Assigned');
        }
        if (name === 'buy-one') return void DD.menu(button, [{ label: 'TCGplayer', onSelect: () => window.open(ctl.sfUrl(c), '_blank') }, { label: 'Card Kingdom', onSelect: () => window.open(ctl.ckUrl(c), '_blank') }]);
        if (name === 'which') return printingSheet(c, () => m.refresh());
        if (name === 'line') return void await send('PUT', lineUrl(c.oracle_id), { qty: 1 });
        if (name === 'cut') return cut(c);
        await step(c, name === 'qty-inc' ? 1 : -1);
      },
    };
    async function quietSwap(swaps, said, last) {
      await request(`${BASE}/swap`, 'POST', { swaps });
      await load();
      DD.toast(said, last ? {} : { undo: act(async () => { await quietSwap(swaps.map(x => ({ in: x.out, out: x.in })), 'Undone', true); await m.refresh(); }) });
    }
    const m = DD.card.modal(card, place, { opener, changed: load });
  }
  // The card sheet as the cube now is; a card that left the cube closes it.
  let cardOpen = null;
  function reopenCard() {
    if (!cardOpen?.sheet.el.isConnected) return;
    const { sheet, current, opener } = cardOpen;
    sheet.close();
    if (current()) openCard(current(), opener);
  }

  // ── Adding a card: a name search over the whole catalogue, owned or not ──
  // Each result adds a line to the list, or a copy of the card that the cube then holds.
  async function addCopy(oracleId, name) {
    const printings = await printingsOf(oracleId);
    const f = form(`Add a copy of ${name}`, '<div id="add-copy-printings"></div><div id="add-copy-form"></div>', CANCEL);
    const box = f.q('#add-copy-printings'), holder = f.q('#add-copy-form'), cancel = f.q('[data-close]');
    let chosen;
    const choose = printing => {
      chosen = printing;
      box.innerHTML = DD.card.printingPicker(printings, printing ? printing.printing_id : null);
      holder.innerHTML = '';
      if (!printing) return;
      // The sheet stays up until the cube has taken the copy, so closing means done.
      toggleAddCopyForm(holder, printing, { onAdded: async (result, body) => {
        chosen = null;
        box.innerHTML = '<p class="muted">Adding to the cube…</p>';
        cancel.disabled = true;
        try {
          await holdAdded(oracleId, result.ids, body.qty);
        } finally {  // a failed re-read must not leave the person shut in the sheet
          f.close();
        }
      } });
    };
    box.addEventListener('click', e => {
      const option = e.target.closest('[data-printing]');
      if (option && option.dataset.printing !== chosen?.printing_id) choose(printings.find(p => p.printing_id === option.dataset.printing));
    });
    const line = lineOf(oracleId);
    choose(printings.length === 1 ? printings[0] : printings.find(p => line && p.printing_id === line.printing_id));
  }
  // The copies exist by now, so a refusal here is shown and nothing is undone.
  async function holdAdded(oracleId, copyIds, qty) {
    const refusals = [];
    const attempt = write => write.catch(e => refusals.push(e.message));
    await attempt(request(`${BASE}/hold`, 'POST', { copy_ids: copyIds }));
    if (!lineOf(oracleId)) await attempt(request(lineUrl(oracleId), 'PUT', { qty, printing_id: null }));
    await load();
    $('edit-error').textContent = refusals.join('\n');
  }
  function wireAdd() {
    cardEntry($('add-card'), {
      listId: 'add-card-list',
      search: async text => {
        const q = text.trim();
        if (q.length < 2) return [];
        const found = await request(`/api/cards/search?q=${encodeURIComponent(q)}`);
        return found.map(c => ({
          key: c.oracle_id, label: c.name, image: c.image_uri,
          set: `${c.set_code.toUpperCase()} #${c.collector_number}`, owned: c.owned,
          actions: [{ id: 'add-line', label: 'Add to list' }, { id: 'add-copy', label: 'Add a copy' }],
        }));
      },
      onPick: act(async (row, action) => {
        if (action === 'add-copy') return addCopy(row.key, row.label);
        const line = lineOf(row.key);
        await send('PUT', lineUrl(row.key), { qty: line ? line.qty + 1 : 1, printing_id: line ? line.printing_id : null });
      }),
    });
  }

  // ── The cube itself: rename, replace the list, packs, delete ──
  const field = (id, label, control) => `<label class="label" for="${id}">${label}</label>${control}`;
  function renameSheet() {
    const f = form('Rename cube', `${field('rename-name', 'Name', '<input class="field" type="text" id="rename-name">')}
      ${field('rename-desc', 'Description', '<textarea class="field" id="rename-desc" rows="2"></textarea>')}
      ${field('rename-location', 'Location', '<input class="field" type="text" id="rename-location" placeholder="e.g. shelf 2, left side">')}
      <p class="bad" id="rename-error"></p>`, `${CANCEL}${button('rename-save', 'Save')}`);
    f.q('#rename-name').value = CUBE.name;
    f.q('#rename-desc').value = CUBE.description || '';
    f.q('#rename-location').value = CUBE.storage_location || '';
    f.q('#rename-save').addEventListener('click', act(async () => {
      if (await send('PUT', BASE, { name: f.q('#rename-name').value, description: f.q('#rename-desc').value.trim(),
        storage_location: f.q('#rename-location').value.trim() }, f.q('#rename-error'))) f.close();
    }));
  }
  function pasteSheet() {
    const f = form('Replace the list from a pasted decklist', `
      <p class="muted">One card per line, <code>2 Lightning Bolt</code> or <code>1 Snapcaster Mage [ISD]</code>. This replaces the whole list; nothing changes if any line cannot be matched.</p>
      <textarea class="field" id="paste-text" rows="10" aria-label="Decklist"></textarea><p class="bad" id="paste-errors"></p>`,
      `${CANCEL}${button('paste-submit', 'Replace the list')}`);
    f.q('#paste-submit').addEventListener('click', act(async () => {
      if (await send('POST', `${BASE}/paste`, { decklist: f.q('#paste-text').value }, f.q('#paste-errors'))) f.close();
    }));
  }
  function buildSheet() {
    const rule = CUBE.source_rule;
    const f = form('Build the list from a rule', `<p class="muted">This replaces the whole list with one line per card in the set.</p>
      ${field('build-set', 'Set code', `<input class="field" id="build-set" type="text" value="${esc(rule ? rule.set_code : '')}">`)}
      <label class="check"><input id="build-no-basics" type="checkbox" ${rule && rule.no_basics ? 'checked' : ''}> No basics</label>
      ${RARITY_WORDS.map(r => field(`build-${r}`, `${r} each`, `<input class="field" id="build-${r}" type="number" min="0" step="1" value="${rule ? rule.qty[r] : 1}">`)).join('')}
      <p class="bad" id="build-error"></p>`, `${CANCEL}${button('build-submit', 'Build')}`);
    f.q('#build-submit').addEventListener('click', act(async () => {
      const error = f.q('#build-error'), qty = {};
      error.textContent = '';
      for (const r of RARITY_WORDS) {
        const text = f.q(`#build-${r}`).value.trim();
        if (!/^\d+$/.test(text)) { error.textContent = `${r} needs a whole number, 0 or more`; return; }
        qty[r] = parseInt(text, 10);
      }
      const set = f.q('#build-set').value.trim();
      if (!set) { error.textContent = 'a set code is required'; return; }
      if (!confirm(`Build the list from ${set.toUpperCase()}? This replaces the whole list.`)) return;
      if (await send('POST', `${BASE}/build`, { set_code: set, no_basics: f.q('#build-no-basics').checked, qty }, error)) f.close();
    }));
  }
  function addPackSheet() {
    const f = form('Add a pack', `${field('new-pack-name', 'New pack', '<input class="field" id="new-pack-name" type="text" placeholder="New pack name">')}
      <div class="foot">${button('new-pack', 'New pack')}${button('add-decks', 'Add decks', '')}</div>
      <div id="add-decks-panel" hidden><div id="add-decks-list"></div>${button('add-decks-confirm', 'Add chosen')}</div>
      <p class="bad" id="pack-error"></p>`, CANCEL);
    const run = fn => async () => {
      f.q('#pack-error').textContent = '';
      try { await fn(); } catch (e) { f.q('#pack-error').textContent = e.message; }
    };
    f.q('#new-pack').addEventListener('click', run(async () => {
      const name = f.q('#new-pack-name').value.trim();
      if (!name) throw new Error('Name the new pack');
      const deck = await request('/api/decks', 'POST', { name });
      try {
        await request(`${BASE}/add-packs`, 'POST', { deck_ids: [deck.id] });
      } catch (e) {
        await request(`/api/decks/${deck.id}`, 'DELETE');
        throw e;
      }
      location.href = `/decks/${deck.id}`;
    }));
    f.q('#add-decks').addEventListener('click', run(async () => {
      const free = (await request('/api/decks')).filter(d => d.cube_id == null);
      f.q('#add-decks-list').innerHTML = free.length
        ? free.map(d => `<label class="check"><input type="checkbox" value="${d.id}"> ${esc(d.name)}</label>`).join('')
        : '<p class="muted">Every deck is already a pack.</p>';
      f.q('#add-decks-panel').hidden = false;
    }));
    f.q('#add-decks-confirm').addEventListener('click', run(async () => {
      const ids = [...f.el.querySelectorAll('#add-decks-list input:checked')].map(i => parseInt(i.value, 10));
      if (!ids.length) throw new Error('Choose at least one deck');
      await request(`${BASE}/add-packs`, 'POST', { deck_ids: ids });
      await load();
      f.close();
    }));
  }
  function deleteSheet() {
    const packs = CUBE.packs.length ? CUBE.packs.map(p => p.name).join(', ') : 'no decks (the cube has no packs)';
    const f = form('Delete cube', `<label class="check"><input type="radio" name="del-packs" value="detach" checked> Detach packs: the decks stay, with their copies</label>
      <label class="check"><input type="radio" name="del-packs" value="delete"> Delete packs: deletes <span id="delete-packs-list">${esc(packs)}</span></label>
      <p class="bad" id="delete-error"></p>`, `${CANCEL}${button('delete-confirm', 'Delete', 'btn-danger')}`);
    f.q('#delete-confirm').addEventListener('click', async () => {
      try {
        await request(`${BASE}?packs=${f.q('input[name="del-packs"]:checked').value}`, 'DELETE');
      } catch (e) { f.q('#delete-error').textContent = e.message; return; }
      location.href = '/cubes';
    });
  }
  async function removePack(deckId) {
    if (!confirm('Remove this pack from the cube? The deck and its copies stay.')) return;
    await send('POST', `${BASE}/remove-packs`, { deck_ids: [deckId] }, $('pack-panel-error'));
  }

  // ── Buy what is missing: one card per copy wanted, which is what the builders count. ──
  const wanted = () => CUBE.buy_list.flatMap(b => Array.from({ length: b.qty }, () => ({ name: b.name, set_code: b.set_code })));
  const BUY = [
    ['TCGplayer', 'Mass Entry', () => {
      const { urls, tooLong } = splitTCGMassEntry(buildTCGList(wanted()).split('\n'));
      renderTcgParts($('tcg-parts'), urls, tooLong);
      if (urls.length) window.open(urls[0], '_blank');
    }],
    ['Card Kingdom', 'Deck Builder paste', () => copyAndOpen(buildCKList(wanted()), 'https://www.cardkingdom.com/builder')],
    ['Copy list', '', async () => { await navigator.clipboard.writeText(buildTCGList(wanted())); DD.toast('Copied the buy list'); }],
  ];
  function buyMenu(anchor) {
    DD.menu(anchor, BUY.map(([label, hint, run]) => {
      const node = document.createDocumentFragment();
      node.append(label);
      const end = document.createElement('span');
      end.className = 'end';
      end.textContent = hint;
      node.append(end);
      return { label: node, onSelect: act(run) };
    }));
  }

  // ── Menus ──
  function moreMenu() {
    const item = (label, fn, extra = {}) => ({ label, onSelect: act(fn), ...extra });
    DD.menu($('more'), [
      // A phone's header holds only ⋯, so every header action is in it.
      ...(phone.matches ? [item(S.edit ? 'Done editing' : 'Edit list', () => setEdit(!S.edit)),
        ...(buying() ? [item(`Buy ${buying()} missing…`, () => buyMenu($('more')))] : []), '-'] : []),
      item('Rename…', renameSheet), item('Replace list from paste…', pasteSheet), item('Rebuild list from rule…', buildSheet),
      item('Add a pack…', addPackSheet), item('Change history', () => { S.tab = 'history'; render(); }), '-',
      item('Delete cube…', deleteSheet, { danger: true }),
    ]);
  }
  function keepSort(sort, dir) {
    S.sort = sort;
    S.dir = dir;
    localStorage.setItem('cubeSort', sort);
    localStorage.setItem('cubeDir', dir);
    syncUrl();
  }
  function viewMenu() {
    const radio = (label, checked, fn) => ({ label, checked, onSelect: () => { fn(); render(); } });
    DD.menu($('viewmore'), [
      { heading: 'Group by' }, ...Object.entries(GROUPS).map(([k, g]) => radio(g.label, group() === k, () => {
        S.group = k;
        localStorage.setItem('cubeGroup', k);
        syncUrl();
      })),
      ...(view() === 'images' && phone.matches ? ['-', ...gridSize.menuItems()] : []), '-',
      // The chosen sort shows its direction; choosing it again reverses it.
      { heading: 'Sort by' }, ...Object.entries(SORTS).map(([k, s]) => radio(
        S.sort === k ? `${s.label} ${S.dir === 'asc' ? '↑' : '↓'}` : s.label, S.sort === k, () => {
          keepSort(k, S.sort !== k ? s.col[1] : S.dir === 'asc' ? 'desc' : 'asc');
          [S.lsort, S.ldir] = [s.col[0], S.dir];
        })),
    ]);
  }

  function wire() {
    gridSize = DD.card.gridSize(() => { if (CUBE && S.tab === 'cards') renderCards(); });
    gridSize.mount($('gridsize'));
    new ResizeObserver(layoutCompact).observe($('cards'));
    wireAdd();
    $('q').value = S.q;
    $('q').addEventListener('input', e => setQuery(e.target.value));
    $('legend').addEventListener('click', e => {
      const b = e.target.closest('[data-term]');
      if (b) setQuery(S.q.trim() === b.dataset.term ? '' : b.dataset.term);
    });
    $('view').addEventListener('click', e => {
      const b = e.target.closest('[data-view]');
      if (!b) return;
      S.view = b.dataset.view;
      localStorage.setItem('cubeView', S.view);
      syncUrl();
      render();
    });
    $('viewmore').addEventListener('click', viewMenu);
    $('edit').addEventListener('click', () => setEdit(!S.edit));
    $('more').addEventListener('click', moreMenu);
    $('buy').addEventListener('click', () => buyMenu($('buy')));
    $('fillnote').addEventListener('click', e => { if (e.target.closest('#fill')) assignSheet(); });
    $('tabs').addEventListener('click', e => {
      const tab = e.target.closest('[data-tab]');
      if (tab) { S.tab = tab.dataset.tab; render(); }
    });
    $('colchips').addEventListener('click', e => {
      const b = e.target.closest('[data-jump]');
      if (b) $('g-' + b.dataset.jump).scrollIntoView({ behavior: 'smooth' });
    });
    $('packs').addEventListener('click', act(async e => {
      const b = e.target.closest('.remove-pack');
      if (b) await removePack(+b.dataset.deckId);
    }));
    $('cards').addEventListener('click', act(async e => {
      const t = e.target;
      if (t.closest('[data-add]')) { setEdit(true); $('add-card').focus(); return; }
      if (t.closest('[data-reset]')) return setQuery('');
      const sortButton = t.closest('[data-sort]');
      if (sortButton) {
        const k = sortButton.dataset.sort;
        S.ldir = S.lsort === k ? (S.ldir === 'asc' ? 'desc' : 'asc') : (['price', 'qty'].includes(k) ? 'desc' : 'asc');
        S.lsort = k;
        // A header of the chosen sort's column sets its direction too.
        if (k === SORTS[S.sort].col[0]) keepSort(S.sort, S.ldir);
        return renderCards();
      }
      const term = t.closest('[data-q]');
      if (term) { e.preventDefault(); return setQuery(term.dataset.q); }
      if (t.closest('a')) return;
      const entry = t.closest('[data-i]');
      if (!entry) return;
      if (entry.dataset.i === 'basics') { S.basics = !S.basics; return renderCards(); }
      const c = ROWS[+entry.dataset.i];
      const stepped = t.closest('[data-step]');
      if (stepped) return step(c, +stepped.dataset.step);
      if (t.closest('[data-cut]')) return cut(c);
      if (t.closest('[data-swap]')) return printingSheet(c);
      if (t.closest('.stepper')) return;
      openCard(c, entry);
    }));
    addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('.trow, .tile, .crow')) e.target.click(); });
    // Turning a phone changes which layout applies; an open sheet keeps what was typed in it.
    phone.addEventListener('change', () => { if (CUBE) render(); });
  }

  function failed(message) {
    // Nothing was read, so nothing may act on the cube or draw over this.
    $('actions').hidden = $('stickybar').hidden = true;
    $('cards').innerHTML = `<div class="empty"><p>${esc(message)}</p><a class="btn" href="/cubes">All cubes</a></div>`;
  }

  wire();
  load().catch(e => { failed(`Cube not loaded: ${e.message}`); throw e; });
})();
