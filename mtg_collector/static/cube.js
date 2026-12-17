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
  const STATES = ['missing', 'ordered', 'other', 'held'];
  const STATE_LABEL = { missing: 'missing', ordered: 'on order', other: 'other printing', held: 'held' };
  const STATE_BADGE = { missing: 'badge-danger-soft', ordered: 'badge-accent', other: 'badge-other', held: 'badge-ok' };

  const colourName = k => COLOURS.find(c => c[0] === k);
  const GROUPS = {
    color: { label: 'Colour', key: colourOf, order: COLOURS.map(c => c[0]), name: k => colourName(k)[1] },
    type: { label: 'Type', key: typeOf, order: [...TYPES, 'Other'], name: t => (t === 'Sorcery' ? 'Sorceries' : t === 'Other' ? t : t + 's') },
    mv: { label: 'Mana value', key: c => String(Math.min(Math.floor(c.cmc || 0), 7)), order: ['0', '1', '2', '3', '4', '5', '6', '7'], name: k => (k === '7' ? 'MV 7+' : 'MV ' + k) },
    rarity: { label: 'Rarity', key: c => (RARITIES.includes(c.rarity) ? c.rarity : 'other'), order: [...RARITIES, 'other'], name: r => r[0].toUpperCase() + r.slice(1) },
    status: { label: 'Status', key: c => c.top || 'extra', order: [...STATES, 'extra'], name: s => (s === 'extra' ? 'Not on the list' : STATE_LABEL[s][0].toUpperCase() + STATE_LABEL[s].slice(1)) },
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
  const S = {
    tab: 'cards', edit: false, basics: false, q: new URLSearchParams(location.search).get('q') || '',
    view: stored('cubeView', VIEWS.map(v => v[0]), 'columns'),
    sort: stored('cubeSort', Object.keys(SORTS), 'mv'),
    group: stored('cubeGroup', Object.keys(GROUPS), null),
  };
  [S.lsort, S.ldir] = SORTS[S.sort].col;
  // The direction is kept with the sort, so a reversed sort stays reversed on the next visit.
  S.ldir = stored('cubeDir', ['asc', 'desc'], S.ldir);
  let CUBE, LINES = [], EXTRAS = [], ROWS = [], COLW = null, gridSize;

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

  /* ── Counting ──
     A line of qty q is filled by the q lowest copy ids among what the cube holds, held or
     on order; then by ordered copies nothing holds.  A held copy of another printing
     than the line's (or, with none, another set than the rule's) is counted apart. */
  function count(line, rule) {
    const owned = new Set(line.held.map(c => c.copy_id));
    const filling = [...line.held, ...line.held_on_order]
      .sort((a, b) => a.copy_id - b.copy_id).slice(0, line.qty);
    const mine = filling.filter(c => owned.has(c.copy_id));
    const otherCopies = mine.filter(c => line.printing_id ? c.printing_id !== line.printing_id
      : !!(rule && rule.set_code) && c.set_code !== rule.set_code);
    const held = mine.length - otherCopies.length;
    const ordered = filling.length - mine.length
      + Math.min(line.counts.on_order, line.qty - filling.length);
    return { states: { held, other: otherCopies.length, ordered, missing: line.qty - held - otherCopies.length - ordered }, otherCopies };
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
    const label = c.top === 'other' ? 'other printing' : n === c.qty ? STATE_LABEL[c.top] : `${n} ${STATE_LABEL[c.top]}`;
    const extra = STATES.filter(s => s !== c.top && s !== 'held' && c.states[s] > 0).length;
    return `<span class="badge ${STATE_BADGE[c.top]}" title="${esc(c.top === 'other' ? heldAs(c) : stateText(c))}">${label}</span>${extra ? `<span class="more">+${extra}</span>` : ''}`;
  }
  const rowClass = c => [c.extra ? 'extra' : c.basicsRow ? `basics${S.basics ? ' open' : ''}` : 'line',
    c.top && c.top !== 'held' ? `st-${c.top}` : '', c.top === 'missing' || c.top === 'ordered' ? 'dim' : ''].join(' ').trim();

  function take(cube) {
    CUBE = cube;
    LINES = cube.lines.map(l => {
      const n = count(l, cube.source_rule);
      return { ...toRow(l), extra: false, key: 'l:' + l.oracle_id, ...n, top: STATES.find(s => n.states[s] > 0) || 'held' };
    });
    EXTRAS = cube.not_on_list.map(c => ({ ...toRow(c), extra: true, key: 'e:' + c.copy_id, qty: 1 }));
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
      + `<span class="of not-phone">${n - total('missing')} of ${n} copies</span>`;

    const fill = freeFill();
    $('fillnote').hidden = !fill.ids.length;
    $('fillnote').innerHTML = fill.ids.length
      ? `<span><b class="num">${fill.ids.length}</b> of the ${total('missing')} missing ${fill.ids.length === 1 ? 'copy is' : 'copies are'} free in your collection.</span>
        <button type="button" class="btn" id="fill">Assign ${fill.ids.length === 1 ? 'it' : 'them'}…</button>` : '';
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
    if ((m = t.match(/^(-?)is:(missing|ordered|other|held)$/))) return !c.extra && (c.states[m[2]] > 0) !== !!m[1];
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
    return { lines: found(LINES), extras: found(EXTRAS) };
  }

  // ── Toolbar ──
  function renderToolbar() {
    const v = view();
    $('view').innerHTML = VIEWS.map(([k, icon, l]) =>
      `<button type="button" data-view="${k}" aria-pressed="${v === k}" aria-label="${l}" title="${l}">${icon}<span class="only-wide"> ${l}</span></button>`).join('');
    $('gridsize').hidden = v !== 'images';
    const found = S.q.trim() ? visible() : null;
    $('tcount').innerHTML = found ? `<b class="num">${found.lines.length + found.extras.length}</b> of ${LINES.length}` : '';
  }

  // ── Cards ──
  // Each sort runs its natural way (S.ldir as SORTS gives it); the ⇅ menu or a header reverses it.
  const sortRows = list => {
    if (view() === 'table') return ctl.sort(list, S.lsort, S.ldir, OWN_SORTERS);
    const sorted = [...list].sort(SORTS[S.sort].fn);
    return S.ldir === SORTS[S.sort].col[1] ? sorted : sorted.reverse();
  };

  // The groups on screen, each with its rows; in one group, its basic lands fold into one row
  // unless a search is narrowing the list. What the cube holds off its list comes last.
  function sections({ lines, extras }) {
    const g = GROUPS[group()], by = new Map();
    for (const c of lines) {
      const k = g.key(c);
      if (!by.has(k)) by.set(k, []);
      by.get(k).push(c);
    }
    const out = g.order.filter(k => by.has(k)).map(k => ({ id: k, name: g.name(k), n: by.get(k).length, rows: sortRows(by.get(k)) }));
    if (extras.length) out.push({ id: 'extra', name: 'Held, not on the list', n: extras.length, rows: sortRows(extras) });
    return out;
  }
  function fold(rows) {
    const basics = rows.filter(c => !c.extra && isBasic(c));
    if (!basics.length || S.q.trim()) return rows;
    const n = basics.reduce((s, c) => s + c.qty, 0);
    const row = { i: 'basics', basicsRow: true, peek: false, name: 'Basic lands', qty: n, type_line: [...new Set(basics.map(c => c.name))].join(', '),
      mana_cost: '', cmc: '', colors: [], set: '', set_code: '', cn: '', tcg: null, ck: null, states: { held: 0 } };
    return [...rows.filter(c => !basics.includes(c)), row, ...(S.basics ? basics.map(c => ({ ...c, sub: true })) : [])];
  }

  const compactRow = c => DD.cols.row(c, {
    cls: [rowClass(c), c.sub ? 'sub' : ''].join(' ').trim(),
    nm: c.top && c.top !== 'held' ? `st-${c.top}` : '',
    title: c.basicsRow ? c.type_line : title(c),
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
    COLW ??= DD.cols.measure(ROWS.map(c => compactRow(c)).join(''));
    // The chips are a jump index, shown only when the flow is down to one column.
    $('colchips').hidden = DD.cols.layout(el, $('cards'), COLW) > 1 || el.querySelectorAll('h2').length < 2;
  }

  // ── The list: the shared table, grouped, with the cube's own columns ──
  const stepper = c => `<span class="stepper"><button type="button" data-step="-1" aria-label="One fewer ${esc(c.name)}">−</button><span class="num">${c.qty}</span><button type="button" data-step="1" aria-label="One more ${esc(c.name)}">+</button></span>`;
  const editable = c => !c.extra && !c.basicsRow;
  // A card with no printing has no set, number or price to show or to link.
  const printed = key => (c, o) => (c.set_code ? ctl.COLUMNS[key].cell(c, o) : key === 'price' ? '—' : '');
  const standing = c => (c.extra || c.basicsRow ? '' : chip(c) || '<span class="muted">Held</span>');
  const OWN_COLUMNS = {
    qty: { label: 'In cube', w: '56px' },
    step: { label: 'In cube', w: '92px', nosort: true, cell: c => (editable(c) ? stepper(c) : `<span class="num">${c.qty}</span>`) },
    // On a tablet and a phone the column goes; the row's mark (name colour and left bar) says it.
    standing: { label: 'Standing', w: '148px', cell: standing },
    set: { cell: printed('set') }, cn: { cell: printed('cn') }, price: { cell: printed('price') },
    printing: { label: 'Printing', w: '120px', nosort: true,
      cell: c => (editable(c) ? `<button type="button" class="btn btn-ghost" data-swap title="Preferred printing of ${esc(c.name)}">${esc(preferred(c))} ▾</button>` : '') },
    cut: { label: '', w: '36px', nosort: true,
      cell: c => (editable(c) ? `<button type="button" class="btn btn-icon btn-ghost" data-cut aria-label="Cut ${esc(c.name)}">✕</button>` : '') },
  };
  const OWN_SORTERS = { standing: c => (c.top ? STATES.indexOf(c.top) : STATES.length), rarity: rarityRank };
  function renderList(found) {
    const editing = S.edit && !phone.matches;
    const cols = ctl.resolve([editing ? 'step' : 'qty', 'name', 'type', 'mana', 'standing',
      ...(editing ? ['printing'] : ['set', 'cn']), 'price', ...(editing ? ['cut'] : [])], OWN_COLUMNS);
    return ctl.render({ groups: sections(found).map(s => ({ ...s, rows: fold(s.rows) })), cols, sort: S.lsort, dir: S.ldir, rowClass });
  }

  const tile = c => `<div class="tile ${rowClass(c)}" tabindex="0" data-i="${c.i}" data-key="${esc(c.key)}" title="${esc(title(c))}">${DD.frame(c)}${DD.count(c.qty)}${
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
    const found = visible(), v = view(), any = found.lines.length + found.extras.length;
    $('colchips').hidden = true;
    $('cards').dataset.view = v;
    $('cards').innerHTML = !(LINES.length + EXTRAS.length) ? '<div class="empty"><p>No cards yet.</p><button type="button" class="btn" data-add>Add a card</button></div>'
      : !any ? `<div class="empty"><p>No cards match <b>${esc(S.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`
      : v === 'columns' ? renderCompact(found) : v === 'images' ? renderImages(found) : renderList(found);
    // The jump strip, in every view: in Compact only while its columns fold to one, since side by
    // side the groups are all in view; in List and Grid the groups always stack.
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
    ROWS = [...LINES, ...EXTRAS];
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
    history.replaceState(null, '', q ? `${location.pathname}?q=${encodeURIComponent(q)}` : location.pathname);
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
  // The free copy to take for a line: the preferred printing's when one is free.
  const copyToTake = line => line.free.find(c => c.printing_id === line.printing_id) || line.free[0];
  const move = (action, copyId) => send('POST', `${BASE}/${action}`, { copy_ids: [copyId] });
  /* Every missing copy the collection has free, chosen as Assign chooses one: the line's own
     printing first, then any other. `other` is the copies of another printing than the line
     asks for, the ones worth a look before taking. */
  function freeFill() {
    const ids = [], other = [];
    let asked = 0;
    for (const line of LINES) {
      const want = Math.min(line.states.missing, line.counts.short, (line.free || []).length);
      if (!want) continue;
      const free = [...line.free].sort((a, b) => (b.printing_id === line.printing_id) - (a.printing_id === line.printing_id));
      for (const c of free.slice(0, want)) {
        ids.push(c.copy_id);
        if (!line.printing_id || c.printing_id === line.printing_id) asked++;
        else other.push({ line, copy: c });
      }
    }
    return { ids, asked, other };
  }
  function fillSheet() {
    const { ids, asked, other } = freeFill();
    const otherIds = new Set(other.map(o => o.copy.copy_id));
    const where = (set, cn) => `${esc((set || '').toUpperCase())} #${esc(cn || '?')}`;
    const f = form(`Assign ${ids.length} free ${ids.length === 1 ? 'copy' : 'copies'}`,
      `<div class="fillsheet"><p class="muted">Each is in no deck, cube, binder or box. Once ${esc(CUBE.name)} holds a copy no deck can take it; Release gives it back.</p>
      <dl class="facts"><dt>Listed printing</dt><dd class="num">${asked}</dd>
        ${other.length ? `<dt>Another printing</dt><dd class="num" id="fill-other"></dd>` : ''}
        <dt>Still missing</dt><dd class="num" id="fill-left"></dd></dl>
      ${other.length ? `<h3>In another printing (${other.length})</h3>
        <label class="check"><input type="checkbox" id="fill-take-other" checked> Assign these too. Their lines show as other printing, not held.</label>
        <div class="list">${other.map(({ line, copy }) =>
        `<div class="swap"><span>${esc(line.name)}</span><span class="num"><b>${where(copy.set_code, copy.collector_number)}</b> for ${where(line.set_code, line.collector_number)}</span></div>`).join('')}</div>` : ''}
      <p class="bad" id="fill-error"></p></div>`,
      `${CANCEL}${button('fill-confirm', '')}`);
    const chosen = () => (f.q('#fill-take-other')?.checked === false ? ids.filter(id => !otherIds.has(id)) : ids);
    const left = () => total('missing') - chosen().length;
    const show = () => {
      if (other.length) f.q('#fill-other').textContent = f.q('#fill-take-other').checked ? other.length : `0 of ${other.length}`;
      f.q('#fill-left').textContent = left();
      f.q('#fill-confirm').textContent = `Assign ${chosen().length}`;
    };
    show();
    f.q('#fill-take-other')?.addEventListener('change', show);
    f.q('#fill-confirm').addEventListener('click', act(async () => {
      const took = chosen().length, after = left();
      if (!await send('POST', `${BASE}/hold`, { copy_ids: chosen() }, f.q('#fill-error'))) return;
      f.close();
      DD.toast(`Assigned ${took} free ${took === 1 ? 'copy' : 'copies'}${after ? `. ${after} still missing` : ''}`);
    }));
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
  async function printingSheet(line) {
    const printings = await printingsOf(line.oracle_id);
    const f = form(`Preferred printing of ${line.name}`,
      `<button type="button" class="btn" data-printing="" aria-current="${!line.printing_id}">No preference</button>${DD.card.printingPicker(printings, line.printing_id)}`, CANCEL);
    f.el.addEventListener('click', act(async e => {
      const pick = e.target.closest('[data-printing]');
      if (!pick || pick.dataset.printing === (line.printing_id || '')) return;
      f.close();
      await send('PUT', lineUrl(line.oracle_id), { qty: line.qty, printing_id: pick.dataset.printing || null });
    }));
  }

  // ── The card sheet: the shared one, with the cube's own section ──
  // The orders a line's copies on order are in, each linked to its page.
  const orderLinks = c => {
    const ids = [...new Set([...(c.on_order || []), ...(c.held_on_order || [])].map(x => x.order_id).filter(Boolean))];
    return ids.length ? ` · ${ids.map(id => `<a href="/orders/${id}">Order #${id}</a>`).join(', ')}` : '';
  };
  // The printings the sheet can show for a line: each one held in its place, then the one it asks for.
  const printingsFor = c => {
    if (c.extra || !c.set_code) return [];
    const wanted = { set_code: c.set_code, cn: c.cn, label: 'Wanted' };
    const held = (c.otherCopies || []).map(x => ({ set_code: x.set_code, cn: x.collector_number, label: 'Held' }))
      .filter((x, i, all) => all.findIndex(y => y.set_code === x.set_code && y.cn === x.cn) === i);
    return held.length ? [...held, wanted] : [];
  };
  const samePrinting = (a, b) => a && b && a.set_code === b.set_code && String(a.cn) === String(b.cn);
  // shownCard: the printing in view when it is not the line's own, whose price the section gives.
  function cubeSection(c, shown, shownCard) {
    let status = 'Held, not on the list';
    if (!c.extra) {
      const what = { held: 'held', other: `in another printing (${esc(c.states.other ? heldAs(c) : '')})`, ordered: `on order${orderLinks(c)}`, missing: 'missing' };
      status = ['held', 'other', 'ordered', 'missing'].filter(s => c.states[s] > 0).map(s => `${c.states[s]} of ${c.qty} ${what[s]}`).join(', ');
    }
    const p = shownCard ? { ...shownCard, price: shownCard.tcg } : c;
    const price = p.price == null ? '—' : p.set_code
      ? `${money(p.price)} · <a href="${esc(ctl.sfUrl(p))}" target="_blank" rel="noopener">Scryfall</a> · <a href="${esc(ctl.ckUrl(p))}" target="_blank" rel="noopener">Card Kingdom</a>` : money(p.price);
    const act = (name, label, cls = '') => `<button type="button" class="btn${cls}" data-act="${name}">${label}</button>`;
    const buttons = c.extra ? act('release', 'Release')
      : (c.counts.short > 0 && c.free.length ? act('take', 'Assign') : '')
        + (S.edit ? `<span class="stepper"><button type="button" data-act="qty-dec" aria-label="One fewer">−</button><span class="num">${c.qty}</span><button type="button" data-act="qty-inc" aria-label="One more">+</button></span>
          ${act('printing', `${esc(preferred(c))} ▾`)}${act('cut', 'Cut', ' btn-danger')}` : '');
    return `<section class="sect cube-sect"><div class="sect-head"><h2>In this cube</h2></div>
      <dl class="facts">${c.extra ? '' : `<dt>Quantity</dt><dd class="num">${c.qty}</dd>`}<dt>Status</dt><dd class="cube-status">${status}</dd>
        ${c.extra ? '' : `<dt>Printing</dt><dd>${printingsFor(c).length
          ? `<span class="seg seg-sm" role="group" aria-label="Printing shown">${printingsFor(c).map(x =>
            `<button type="button" data-act="show:${esc(x.set_code)}:${esc(x.cn)}" aria-pressed="${samePrinting(x, shown)}">${x.label}: ${esc(x.set_code.toUpperCase())} #${esc(x.cn)}</button>`).join('')}</span>`
          : esc(preferred(c))}</dd>`}<dt>Price</dt><dd class="num">${price}</dd></dl>
      ${buttons ? `<div class="buyrow">${buttons}</div>` : ''}</section>`;
  }
  // The sheet shows the card you hold: a line held only in another printing opens on that printing,
  // and its Printing row switches between the printings held and the one the line asks for.
  async function openCard(row, opener, show) {
    const choices = printingsFor(row);
    const shown = show || (row.states && row.states.held === 0 && choices.length ? choices[0] : { set_code: row.set_code, cn: row.cn });
    const asked = samePrinting(shown, { set_code: row.set_code, cn: row.cn });
    const info = shown.set_code
      ? await request(`/api/card/by-set-cn?set=${encodeURIComponent(shown.set_code)}&cn=${encodeURIComponent(shown.cn)}`) : {};
    const key = row.key;
    const current = () => [...LINES, ...EXTRAS].find(c => c.key === key);
    const card = asked
      ? { ...info, name: row.name, type_line: row.type_line, mana_cost: row.mana_cost, cmc: row.cmc, rarity: row.rarity,
        image_uri: row.image_uri, oracle_text: row.oracle_text, layout: row.layout, set: row.set, set_code: row.set_code, cn: row.cn, tcg: row.price }
      : { ...info, set: (info.set_code || '').toUpperCase(), cn: info.collector_number, tcg: info.tcg_price == null ? null : +info.tcg_price,
        ck: info.ck_price == null ? null : +info.ck_price };
    const sheetAct = act(async (name, { sheet }) => {
      const c = current();
      // show:<set>:<number> switches the sheet to that printing.
      if (name.startsWith('show:')) {
        const [, set_code, cn] = name.split(':');
        sheet.close();
        return openCard(c, opener, { set_code, cn });
      }
      if (name === 'printing') return printingSheet(c);
      if (name === 'take') await move('hold', copyToTake(c).copy_id);
      else if (name === 'release') await move('release', c.copy_id);
      else if (name === 'cut') await cut(c);
      else await step(c, name === 'qty-inc' ? 1 : -1);
      // The sheet follows the cube as read again; a card that left it closes.
      if (current()) sheet.refresh();
      else sheet.close();
    });
    DD.card.sheet.open(card, { act: sheetAct, extra: () => (current() ? cubeSection(current(), shown, asked ? null : card) : '') }, { opener });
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
  function viewMenu() {
    const radio = (label, checked, fn) => ({ label, checked, onSelect: () => { fn(); render(); } });
    DD.menu($('viewmore'), [
      { heading: 'Group by' }, ...Object.entries(GROUPS).map(([k, g]) => radio(g.label, group() === k, () => {
        S.group = k;
        localStorage.setItem('cubeGroup', k);
      })),
      ...(view() === 'images' && phone.matches ? ['-', ...gridSize.menuItems()] : []), '-',
      // The chosen sort shows its direction; choosing it again reverses it.
      { heading: 'Sort by' }, ...Object.entries(SORTS).map(([k, s]) => radio(
        S.sort === k ? `${s.label} ${S.ldir === 'asc' ? '↑' : '↓'}` : s.label, S.sort === k, () => {
          if (S.sort === k) S.ldir = S.ldir === 'asc' ? 'desc' : 'asc';
          else [S.lsort, S.ldir] = s.col;
          S.sort = k;
          localStorage.setItem('cubeSort', k);
          localStorage.setItem('cubeDir', S.ldir);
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
      render();
    });
    $('viewmore').addEventListener('click', viewMenu);
    $('edit').addEventListener('click', () => setEdit(!S.edit));
    $('more').addEventListener('click', moreMenu);
    $('buy').addEventListener('click', () => buyMenu($('buy')));
    $('fillnote').addEventListener('click', e => { if (e.target.closest('#fill')) fillSheet(); });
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
      await openCard(c, entry);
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
