// container-page.js: the page of one container of copies (/binders/:id, /boxes/:id), on the
// shared page and card parts.  The page's own script calls containerPage() with what differs;
// the binder's pages and its page-and-slot fields are binder.js.
// Depends on: components.js, card-parts.js, card-table.js, card-columns.js,
// card-list-view.js (its sorts and type/set sections).

// The kinds a copy can be moved between.
const CONTAINER_KINDS = {
  binder: { plural: 'binders', title: 'Binder', group: 'Binders' },
  box: { plural: 'boxes', title: 'Box', group: 'Boxes' },
};
const CONTAINER_VIEWS = [['compact', '≡', 'Compact'], ['list', '☰', 'List'], ['grid', '▦', 'Grid']];
const CONTAINER_GROUPS = [['none', 'None'], ['type', 'Type'], ['set', 'Set']];
// The list's column keys whose sort has another name in CARD_COMPARE.
const COLUMN_SORTS = { cmc: 'mv' };
const WHERE_PAGES = { deck: '/decks', cube: '/cubes', binder: '/binders', box: '/boxes', order: '/orders' };
const CONDITION_CODES = {
  'Near Mint': 'NM', 'Lightly Played': 'LP', 'Moderately Played': 'MP', 'Heavily Played': 'HP', Damaged: 'D',
};
// The server's default page limit: one page of matches is what the picker lists.
const PICKER_PAGE_SIZE = 250;

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const byId = id => document.getElementById(id);

// Whether a card passes one term of the search box.
function containerTermMatches(c, term) {
  let m;
  if (term === 'is:foil' || term === 'is:etched') return c.finish === term.slice(3);
  if (term === 'is:placed') return c.page != null;
  if (term === 'is:loose') return c.page == null;
  if ((m = term.match(/^t:(.+)/))) return (c.type_line || '').toLowerCase().includes(m[1]);
  if ((m = term.match(/^s:(.+)/))) return c.set_code === m[1];
  if ((m = term.match(/^mv=(.+)/))) return c.cmc === Number(m[1]);
  if ((m = term.match(/^page:(\d+)/))) return c.page === Number(m[1]);
  // A rarity by name or by letters (r:m, r:rm).
  if ((m = term.match(/^r:(.+)/))) {
    return /^[curm]+$/.test(m[1]) ? [...m[1]].includes(c.rarity[0]) : c.rarity.startsWith(m[1]);
  }
  if ((m = term.match(/^c:([wubrgc]+)$/))) {
    return [...m[1].toUpperCase()].some(x => (x === 'C' ? !c.colors.length : c.colors.includes(x)));
  }
  return c.name.toLowerCase().includes(term);
}

/* kind: 'binder' or 'box'.
   form: {html(), fill(row), read()}, the fields of the Edit dialog.
   facts(row): the header's facts after the count and value, each {label, colour?}.
   views: the views this page adds before Compact, List and Grid, each [key, icon, label, render],
   render(shown, cards) giving its html.  viewKey/defaultView: the view remembered.
   sorts: the sort options, which order the cards within each group.
   columns: the list view's column keys; ownColumns: the specs of those card-table.js lacks.
   cardSection(card): what this page adds to a copy's sheet; wireSheet(sheet, id) listens in it.
   Returns the page's handle: {request, row(), cards(), card(id), load(), openAdd(slot)}. */
function containerPage({
  kind, form, facts = () => [], views = [], viewKey = `${kind}View`, defaultView = 'list',
  sorts = CARD_SORTS, defaultSort = 'name', columns, ownColumns = {},
  cardSection = () => '', wireSheet = () => {}, onClick = () => false,
}) {
  const { plural: path, title, group: crumb } = CONTAINER_KINDS[kind];
  const id = Number(location.pathname.split('/')[2]);
  const api = `/api/${path}/${id}`;
  const keys = { sort: `${kind}Sort`, reversed: `${kind}Reversed`, group: `${kind}Group` };
  // Finish sorts by its header alone; the view menu does not offer it.
  const sortable = [...sorts.map(s => s[0]), 'fin'];
  const allViews = [...views, ...CONTAINER_VIEWS];
  const stored = localStorage.getItem(viewKey);
  const state = {
    view: allViews.some(v => v[0] === stored) ? stored : defaultView,
    sort: sortable.includes(localStorage.getItem(keys.sort)) ? localStorage.getItem(keys.sort) : defaultSort,
    group: CONTAINER_GROUPS.some(g => g[0] === localStorage.getItem(keys.group)) ? localStorage.getItem(keys.group) : 'none',
    reversed: localStorage.getItem(keys.reversed) === 'true', q: '', selecting: false,
  };
  let container = null;
  let cards = [];
  let moveTargets = [];
  const selected = new Set();
  const phone = matchMedia('(max-width: 599px)');
  const size = DD.card.gridSize(n => document.querySelectorAll('#cards .tiles-wrap .tiles')
    .forEach(t => t.style.setProperty('--gcols', n)), `dd-gcols-${kind}`);

  // A refusal is the Error message, read from the server's {"error": ...}.
  async function request(url, method = 'GET', body) {
    const res = await fetch(url, body === undefined ? { method } : {
      method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const out = await res.json();
    if (!res.ok) throw new Error(out.error);
    return out;
  }

  // A write the person asked for.  A refusal is shown, and either way the page re-reads
  // and so shows what the store holds.
  async function change(fn, error = byId('card-error')) {
    error.textContent = '';
    let ok = true;
    try {
      await fn();
    } catch (e) {
      error.textContent = e.message;
      ok = false;
    }
    await load();
    return ok;
  }

  const num = v => (v == null ? null : Number(v));
  const card = copyId => cards.find(c => c.id === copyId);

  // ── Header ──
  function drawHead() {
    DD.pageHeader(byId('head'), {
      crumb: [{ label: crumb, href: `/${path}` }],
      title: container.name,
      stats: [
        { value: container.card_count, label: container.card_count === 1 ? 'card' : 'cards' },
        { label: DD.money(container.total_value) },
        ...facts(container),
      ],
      actions: [{ label: 'Add cards', primary: true, onSelect: () => openAdd() }, { label: 'Edit', onSelect: openEdit }],
      more: [
        { label: 'Copy the card list', onSelect: copyList },
        { label: 'Open in the collection', href: `/collection?q=${encodeURIComponent(`${kind}:"${container.name}"`)}` },
        '-',
        { label: `Delete ${kind}…`, danger: true, onSelect: openDelete },
      ],
    });
    const head = byId('head');
    head.querySelector('.crumb').append(' /');
    head.querySelector('h1').id = `${kind}-name`;
    const stats = head.querySelectorAll('.stats > span');
    stats[1].id = `${kind}-value`;
    facts(container).forEach((fact, i) => {
      if (!fact.colour) return;
      const swatch = document.createElement('span');
      swatch.className = 'swatch';
      swatch.style.background = fact.colour;
      stats[i + 2].prepend(swatch);
    });
    byId('notes').hidden = !container.description;
    byId('notes').textContent = container.description || '';
    document.title = `${container.name} — deckdumpster`;
  }

  // ── Cards ──
  const shownCards = () => {
    const terms = state.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return cards.filter(c => terms.every(t => containerTermMatches(c, t)));
  };
  const sorted = list => {
    const out = [...list].sort(CARD_COMPARE[state.sort]);
    return state.reversed ? out.reverse() : out;
  };
  const sections = list => {
    if (state.group === 'none') return [{ key: 'all', label: '', cards: list }];
    return cardSections(list, state.group);
  };
  const pickBox = c => (state.selecting
    ? `<input type="checkbox" class="pick" data-pick="${c.i}" ${selected.has(c.id) ? 'checked' : ''} aria-label="Select ${DD.esc(c.name)}">` : '');
  const tags = c => (c.finish === 'nonfoil' ? ''
    : `<span class="tag" data-q="is:${c.finish}" title="${c.finish === 'foil' ? 'Foil' : 'Etched'}">${c.finish === 'foil' ? 'F' : 'E'}</span>`);
  const pocket = c => (c.page == null ? '' : ` · page ${c.page}, slot ${c.slot}`);

  function listHtml(shown) {
    const cols = DD.ctable.resolve(columns, ownColumns);
    const rows = sorted(shown);
    const secs = sections(rows);
    const sortKey = Object.keys(COLUMN_SORTS).find(k => COLUMN_SORTS[k] === state.sort) || state.sort;
    // Price's own order is dearest first; every other sort's is ascending.
    const down = (state.sort === 'price') !== state.reversed;
    return DD.ctable.render({
      ...(secs[0].label ? { groups: secs.map(s => ({ id: s.key, name: s.label, rows: s.cards })) } : { rows }),
      cols, sort: sortKey, dir: down ? 'desc' : 'asc', tags,
      select: state.selecting, sel: new Set(cards.filter(c => selected.has(c.id)).map(c => c.i)),
      phoneLine: c => DD.esc(`${c.set} #${c.cn}${pocket(c)}`),
    });
  }

  const compactRow = c => DD.cols.row(c, state.selecting ? { qty: pickBox(c) } : {});
  const compactHtml = shown => DD.cols.render(sections(sorted(shown))
    .map(s => ({ id: s.key, name: s.label || 'Cards', rows: s.cards })), compactRow);

  function gridHtml(shown) {
    return `<div class="tiles-wrap">${sections(sorted(shown)).map(s => `<section class="group">${s.label
      ? `<h2>${DD.esc(s.label)}<span class="num">${s.cards.length}</span></h2>` : ''}${DD.card.grid(s.cards)}</section>`).join('')}</div>`;
  }

  // A tile or a filled pocket, with this page's checkbox on it; a tile also says its pocket.
  function dressTiles(host) {
    host.querySelectorAll('.tile[data-i]').forEach(tile => {
      const c = cards[tile.dataset.i];
      tile.style.removeProperty('display');
      tile.classList.toggle('picked', selected.has(c.id));
      tile.insertAdjacentHTML('beforeend', pickBox(c)
        + (c.page == null || tile.matches('.pocket') ? '' : `<span class="badge pos num">p${c.page} · ${c.slot}</span>`));
    });
    host.querySelectorAll('.tiles-wrap .tiles').forEach(t => t.style.setProperty('--gcols', size.value));
  }

  function layoutColumns() {
    const host = byId('cards');
    const el = host.querySelector('.colcards');
    if (el) DD.cols.layout(el, host, DD.cols.measure(cards.map(compactRow).join('')));
  }

  function draw() {
    byId('view').innerHTML = allViews.map(([k, icon, label]) =>
      `<button type="button" id="view-${k}-btn" data-view="${k}" aria-pressed="${state.view === k}" aria-label="${label}" title="${label}">${icon}<span class="not-phone"> ${label}</span></button>`).join('');
    byId('gridsize').hidden = state.view !== 'grid';
    const select = byId('selbtn');
    select.setAttribute('aria-pressed', String(state.selecting));
    select.setAttribute('aria-label', state.selecting ? 'Done selecting' : 'Select cards');
    select.innerHTML = `<span class="only-phone" aria-hidden="true">${state.selecting ? '✓' : '☐'}</span><span class="not-phone">${state.selecting ? 'Done' : 'Select'}</span>`;
    const shown = shownCards();
    byId('tcount').innerHTML = state.q.trim() ? `<b class="num">${shown.length}</b> of ${cards.length}` : '';
    const host = byId('cards');
    if (!cards.length) {
      host.innerHTML = `<div class="empty"><p>No cards in this ${kind} yet.</p><button type="button" class="btn btn-primary" data-add>Add cards</button></div>`;
    } else if (!shown.length) {
      host.innerHTML = `<div class="empty"><p>No cards match <b>${DD.esc(state.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`;
    } else {
      const own = views.find(v => v[0] === state.view);
      host.innerHTML = own ? own[3](shown, cards)
        : state.view === 'list' ? listHtml(shown)
          : state.view === 'grid' ? gridHtml(shown) : compactHtml(shown);
      dressTiles(host);
      layoutColumns();
    }
    drawSelection();
  }

  // ── Selecting ──
  const targets = () => moveTargets.flatMap(g => g.rows.map(r => ({ kind: g.kind, id: r.id, name: r.name })));

  function drawSelection() {
    const bar = byId('selbar');
    bar.hidden = !state.selecting;
    if (!state.selecting) return;
    const n = selected.size;
    const shown = shownCards();
    const options = moveTargets.filter(g => g.rows.length).map(g =>
      `<optgroup label="${CONTAINER_KINDS[g.kind].group}">${g.rows.map(r =>
        `<option value="${g.kind}:${r.id}">${DD.esc(r.name)}</option>`).join('')}</optgroup>`).join('');
    bar.innerHTML = `<span><b class="num">${n}</b> selected</span>
      <button type="button" class="btn btn-ghost" id="select-all">${shown.length && shown.every(c => selected.has(c.id)) ? 'None' : 'All'}</button>
      <select class="select" id="move-target" aria-label="Move to" ${n ? '' : 'disabled'}><option value="">Move to…</option>${options}</select>
      <button type="button" class="btn btn-danger" id="remove-selected" ${n ? '' : 'disabled'}>Remove</button>`;
  }

  function selectAll(on) {
    for (const c of shownCards()) on ? selected.add(c.id) : selected.delete(c.id);
    draw();
  }

  // The move endpoint takes a copy out of its deck, so say which before it does.
  // `moving` are the records of the copies themselves: the card sheet can move one that is not in this container.
  function move(moving, targetKind, targetId, done = () => {}) {
    const ids = moving.map(c => c.id);
    const to = targets().find(t => t.kind === targetKind && t.id === targetId);
    const go = async () => {
      const ok = await change(() => request(`/api/${CONTAINER_KINDS[targetKind].plural}/${targetId}/cards/move`,
        'POST', { collection_ids: ids }));
      if (ok) {
        ids.forEach(i => selected.delete(i));
        draw();
        DD.toast(`Moved ${plural(ids.length, 'card')} to ${to.name}`);
      } else {
        DD.toast(byId('card-error').textContent);
      }
      done(ok);
    };
    const decked = moving.filter(c => c.deck_id);
    if (!decked.length) return go();
    const sheet = DD.sheet(`<div id="move-confirm"><h2>Move ${plural(ids.length, 'card')} to ${DD.esc(to.name)}?</h2>
      <p>This takes ${plural(decked.length, 'card')} out of a deck: ${DD.esc(decked.map(c => `${c.name} (deck "${c.deck_name}")`).join(', '))}.</p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" id="move-go">Move</button></div></div>`);
    sheet.el.querySelector('#move-go').addEventListener('click', () => { sheet.close(); go(); });
  }

  const remove = ids => change(() => request(`${api}/cards`, 'DELETE', { collection_ids: ids }));

  // ── The header's actions ──
  function openEdit() {
    const sheet = DD.sheet(`<h2>Edit ${kind}</h2><form class="form" id="edit-form"><div id="${kind}-fields">${form.html()}</div>
      <p class="error" id="edit-error" role="alert"></p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary" id="save-${kind}">Save</button></div></form>`);
    form.fill(container);
    sheet.el.querySelector('form').addEventListener('submit', async e => {
      e.preventDefault();
      const ok = await change(async () => {
        const data = form.read();
        if (!data.name) throw new Error('Name is required');
        await request(api, 'PUT', data);
      }, sheet.el.querySelector('#edit-error'));
      if (ok) sheet.close();
    });
  }

  function openDelete() {
    const sheet = DD.sheet(`<h2>Delete ${DD.esc(container.name)}?</h2>
      <p>The ${kind} goes; its ${plural(cards.length, 'card')} stay in the collection, in no binder or box.</p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-danger" id="delete-${kind}">Delete ${kind}</button></div>`);
    sheet.el.querySelector(`#delete-${kind}`).addEventListener('click', async () => {
      await request(api, 'DELETE');
      location.href = `/${path}`;
    });
  }

  async function copyList() {
    const lines = new Map();
    for (const c of cards) {
      const key = `${c.set} ${c.cn}`;
      const line = lines.get(key) || { n: 0, c };
      line.n += 1;
      lines.set(key, line);
    }
    await navigator.clipboard.writeText([...lines.values()].map(({ n, c }) => `${n} ${c.name} (${c.set}) ${c.cn}`).join('\n'));
    DD.toast('Copied the card list');
  }

  // ── Adding: search the collection's free copies, then file every free copy of each pick.
  // With a slot ("page-slot"), one copy goes into that pocket. ──
  function openAdd(slot) {
    const [page, pocketSlot] = slot ? slot.split('-').map(Number) : [];
    const loose = slot ? cards.filter(c => c.page == null) : [];
    const picked = new Map(); // printing|finish -> the copy ids to add
    const sheet = DD.sheet(`<div id="add-cards-form">
      <h2>${slot ? `Fill page ${page}, slot ${pocketSlot}` : `Add cards to ${DD.esc(container.name)}`}</h2>
      ${loose.length ? `<span class="label">From this ${kind}'s cards in no pocket</span><div class="picklist">${loose.map(c =>
        `<button type="button" data-place="${c.id}"><img src="${DD.esc((c.image_uri || '').replace('/normal/', '/small/'))}" alt="">
          <span>${DD.esc(c.name)}<small>${DD.esc(c.set)} #${DD.esc(c.cn)}</small></span></button>`).join('')}</div>
        <span class="label">Or a free copy from the collection</span>` : ''}
      <label class="sr" for="picker-search">Search your collection</label>
      <input class="field" id="picker-search" placeholder="Search your collection (e.g. bolt, s:isd r:c)" autocomplete="off">
      <div class="picklist" id="picker-cards"></div>
      <p class="muted note" id="picker-note" hidden></p>
      <p class="muted note">Only copies in no deck, cube, binder or box are listed; to take one from elsewhere, move it from where it is.</p>
      <p class="error" id="add-error" role="alert"></p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" id="add-picked" disabled>Add</button></div></div>`);
    const $ = selector => sheet.el.querySelector(selector);
    const error = $('#add-error');
    const place = copyId => request(`${api}/cards/${copyId}`, 'PUT', { page, slot: pocketSlot });
    const ids = () => [...picked.values()].flat();

    // One row per printing and finish; the collection splits them by condition and order too.
    function freeRows(cards) {
      const rows = new Map();
      for (const c of cards) {
        const key = `${c.printing_id}|${c.finish}`;
        if (rows.has(key)) rows.get(key).free += c.qty;
        else rows.set(key, { ...c, key, free: c.qty });
      }
      return [...rows.values()];
    }

    function drawPicked() {
      for (const row of sheet.el.querySelectorAll('.picker-card')) {
        row.setAttribute('aria-pressed', String(picked.has(row.dataset.key)));
      }
      const n = ids().length;
      $('#add-picked').disabled = !n;
      $('#add-picked').textContent = n ? `Add ${plural(n, 'card')}` : 'Add';
    }

    function drawList(rows, note) {
      $('#picker-cards').innerHTML = rows.map(c =>
        `<button type="button" class="picker-card" data-key="${DD.esc(c.key)}"><img src="${DD.esc((c.image_uri || '').replace('/normal/', '/small/'))}" alt="" loading="lazy">
          <span>${DD.esc(c.name)}<small>${DD.esc(c.set_code.toUpperCase())} #${DD.esc(c.collector_number)} · ${DD.esc(c.finish)}</small></span><span class="own">${c.free} free</span></button>`).join('');
      $('#picker-note').textContent = note;
      $('#picker-note').hidden = !note;
      drawPicked();
    }

    let asked = 0; // the newest search; an older answer is dropped
    async function search() {
      const mine = ++asked;
      const q = $('#picker-search').value.trim();
      const query = `${q ? `(${q}) ` : ''}is:unassigned status:owned`;
      let data;
      try {
        data = await request(`/api/collection?q=${encodeURIComponent(query)}&limit=${PICKER_PAGE_SIZE}&offset=0`);
      } catch (e) {
        // The earlier text's rows must not stay pickable under this one.
        if (mine === asked) drawList([], `Search failed: ${e.message}`);
        return;
      }
      if (mine !== asked) return;
      drawList(freeRows(data.rows), !data.rows.length ? 'No free copies match.'
        : data.total > data.rows.length
          ? `Showing ${data.rows.length.toLocaleString()} of ${data.total.toLocaleString()} matches — narrow the search to see the rest`
          : '');
    }

    async function toggle(key) {
      error.textContent = '';
      if (picked.delete(key)) return drawPicked();
      const [printingId, finish] = key.split('|');
      const copies = await request(`/api/collection/copies?printing_id=${printingId}&finish=${finish}&status=owned`);
      const free = copies.filter(c => !c.deck_id && !c.cube_id && !c.binder_id && !c.box_id).map(c => c.id);
      if (!free.length) { error.textContent = 'No unassigned copies found'; return; }
      if (slot) picked.clear();
      picked.set(key, slot ? free.slice(0, 1) : free);
      drawPicked();
    }

    $('#picker-search').addEventListener('input', search);
    $('#picker-search').focus();
    search();
    sheet.el.addEventListener('click', async e => {
      const chosen = e.target.closest('.picker-card');
      if (chosen) return toggle(chosen.dataset.key);
      const inPocket = e.target.closest('[data-place]');
      if (inPocket && await change(() => place(Number(inPocket.dataset.place)), error)) sheet.close();
    });
    $('#add-picked').addEventListener('click', async () => {
      const copies = ids();
      $('#add-picked').disabled = true;
      const ok = await change(async () => {
        await request(`${api}/cards`, 'POST', { collection_ids: copies });
        if (slot) await place(copies[0]);
      }, error);
      if (ok) sheet.close();
      else drawPicked();
    });
  }

  // ── The card sheet ──
  const sheetCopy = c => {
    const where = c.deck_id ? { kind: 'deck', id: c.deck_id, name: c.deck_name }
      : c.cube_id ? { kind: 'cube', id: c.cube_id, name: c.cube_name }
        : c.binder_id ? { kind: 'binder', id: c.binder_id, name: c.binder_name }
          : c.box_id ? { kind: 'box', id: c.box_id, name: c.box_name }
            : c.status === 'ordered' && c.order_id ? { kind: 'order', id: c.order_id, name: c.seller_name || 'Order' }
              : { kind: 'unassigned' };
    return {
      id: c.id, finish: c.finish, cond: CONDITION_CODES[c.condition] || c.condition, status: c.status,
      paid: c.purchase_price, seller: c.seller_name, allowed_statuses: c.allowed_statuses,
      status_allows_delete: c.status_allows_delete, where,
    };
  };

  let opening = false;
  async function openCard(entry, opener) {
    if (opening) return;
    opening = true;
    const setCn = `${encodeURIComponent(entry.set_code)}/${encodeURIComponent(entry.cn)}`;
    const copiesUrl = `/api/collection/copies?printing_id=${encodeURIComponent(entry.printing_id)}`;
    let detail, copies, series;
    try {
      [detail, copies, series] = await Promise.all([
        request(`/api/card/by-set-cn?set=${encodeURIComponent(entry.set_code)}&cn=${encodeURIComponent(entry.cn)}`),
        request(copiesUrl),
        request(`/api/price-history/${setCn}`),
      ]);
    } catch (e) {
      DD.toast(e.message);
      return;
    } finally {
      opening = false;
    }
    const history = Object.fromEntries(Object.entries(series).map(([k, v]) => [k, v.map(p => [p.date, p.price])]));
    const shownCard = { ...detail, ...entry };
    let sheet;

    // After a write from the sheet: the copies as the store now has them, or no sheet
    // once the copy it was opened on has left.
    async function after(fn) {
      const ok = await change(fn);
      if (!ok) DD.toast(byId('card-error').textContent);
      copies = await request(copiesUrl);
      if (!card(entry.id)) sheet.close();
      else sheet.refresh();
    }
    const dispose = (copy, status) => after(() =>
      request(`/api/collection/${copy.id}/dispose`, 'POST', { new_status: status }));
    const menuAt = (name, items) => DD.menu(sheet.el.querySelector(`[data-act="${name}"]`), items);
    const moveMenu = (name, copy) => menuAt(name, targets().map(t => ({
      label: `${t.name} (${t.kind})`,
      onSelect: () => move([copy], t.kind, t.id, async ok => {
        if (!ok) return;
        copies = await request(copiesUrl);
        if (!card(entry.id)) sheet.close(); else sheet.refresh();
      }),
    })));
    const addCopy = finish => after(async () => {
      await request('/api/collection', 'POST', { printing_id: entry.printing_id, finish });
      DD.toast(`Added a ${finish} copy of ${entry.name}`);
    });
    const want = async () => {
      try {
        await request('/api/wishlist', 'POST', { name: entry.name, set_code: entry.set_code, collector_number: entry.cn });
      } catch (e) {
        DD.toast(e.message);
        return;
      }
      DD.toast(`${entry.name} is on your wishlist`);
    };
    const open = url => window.open(url, '_blank', 'noopener');

    function act(name, { copy }) {
      const owned = copies.filter(c => c.status === 'owned');
      const mark = status => (owned.length === 1 ? dispose(owned[0], status)
        : menuAt('sell', owned.map(c => ({ label: `#${c.id} · ${c.finish} · ${c.condition}`, onSelect: () => dispose(c, status) }))));
      if (name.startsWith('status-')) return dispose(copy, name.slice('status-'.length));
      const actions = {
        move1: () => moveMenu('move1', entry),
        move: () => moveMenu('move', { ...copies.find(c => c.id === copy.id), name: entry.name }),
        remove1: () => after(() => request(`${api}/cards`, 'DELETE', { collection_ids: [entry.id] })),
        receive: () => after(() => request(`/api/collection/${copy.id}/receive`, 'POST')),
        delete: () => confirm(`Delete copy #${copy.id}? This cannot be undone.`)
          && after(() => request(`/api/collection/${copy.id}?confirm=true`, 'DELETE')),
        go: () => { location.href = `${WHERE_PAGES[sheetCopy(copies.find(c => c.id === copy.id)).where.kind]}/${sheetCopy(copies.find(c => c.id === copy.id)).where.id}`; },
        'add-one': () => {
          const finishes = JSON.parse(detail.finishes || '["nonfoil"]');
          if (finishes.length === 1) return addCopy(finishes[0]);
          return menuAt('add-one', finishes.map(f => ({ label: f, onSelect: () => addCopy(f) })));
        },
        'want-one': want,
        want,
        tcg: () => open(DD.ctable.sfUrl(shownCard)),
        ck: () => open(DD.ctable.ckUrl(shownCard)),
        cksell: () => open(`https://www.cardkingdom.com/purchasing/mtg_singles?filter%5Bsearch%5D=mtg_advanced&filter%5Bname%5D=${encodeURIComponent(entry.name)}`),
        tcglist: () => open(DD.ctable.sfUrl(shownCard)),
        marklisted: () => mark('listed'),
        marksold: () => mark('sold'),
      };
      // Editing a copy, changing its printing and re-reading its photo are the card page's.
      const run = actions[name] || (() => { location.href = `/card/${setCn}`; });
      return run();
    }

    sheet = DD.card.sheet.open(shownCard, {
      copies: () => copies.map(sheetCopy),
      history: () => history,
      flavor: () => (detail.flavor_text ? [detail.flavor_text] : null),
      extra: () => {
        const now = card(entry.id);
        if (!now) return '';
        return `<section class="sect incontainer"><div class="sect-head"><h2>In this ${kind}</h2></div>${cardSection(now)}
          <div class="row"><button type="button" class="btn" data-act="move1">Move to…</button>
          <button type="button" class="btn btn-danger" data-act="remove1">Remove from ${kind}</button></div></section>`;
      },
      act,
    }, { opener });
    wireSheet(sheet, entry.id, copy => after(copy));
  }

  // ── Menus and controls ──
  function setSort(sort, reversed) {
    state.sort = sort;
    state.reversed = reversed;
    localStorage.setItem(keys.sort, sort);
    localStorage.setItem(keys.reversed, reversed);
    draw();
  }

  function viewMenu() {
    const choose = (key, value) => {
      if (key === 'sort') return setSort(value, false);
      state[key] = value;
      localStorage.setItem(keys[key], value);
      draw();
    };
    const radio = (key, options) => options.map(([k, label]) =>
      ({ label, checked: state[key] === k, onSelect: () => choose(key, k) }));
    DD.menu(byId('viewmore'), [
      { heading: 'Group by' }, ...radio('group', CONTAINER_GROUPS),
      '-', { heading: 'Sort by' }, ...radio('sort', sorts),
      ...(views.some(v => v[0] === state.view) ? ['-', { heading: 'Sorting and grouping apply to Compact, List and Grid.' }] : []),
      ...(state.view === 'grid' && phone.matches ? ['-', ...size.menuItems()] : []),
    ]);
  }

  function setView(view) {
    state.view = view;
    localStorage.setItem(viewKey, view);
    draw();
  }

  function search(q) {
    state.q = q;
    byId('q').value = q;
    draw();
  }

  function wire() {
    size.mount(byId('gridsize'));
    byId('q').placeholder = phone.matches ? 'Search' : 'Search (e.g. r:m c:r)';
    byId('q').addEventListener('input', e => { state.q = e.target.value; draw(); });
    byId('view').addEventListener('click', e => {
      const button = e.target.closest('[data-view]');
      if (button) setView(button.dataset.view);
    });
    byId('viewmore').addEventListener('click', viewMenu);
    byId('selbtn').addEventListener('click', () => {
      state.selecting = !state.selecting;
      selected.clear();
      draw();
    });
    addEventListener('resize', layoutColumns);

    const host = byId('cards');
    host.addEventListener('change', e => {
      if (e.target.matches('[data-selall]')) return selectAll(e.target.checked);
      if (!e.target.matches('[data-pick]')) return;
      const c = cards[e.target.dataset.pick];
      e.target.checked ? selected.add(c.id) : selected.delete(c.id);
      draw();
    });
    host.addEventListener('click', e => {
      const t = e.target;
      const head = t.closest('.chead [data-sort]');
      if (head) {
        const sort = COLUMN_SORTS[head.dataset.sort] || head.dataset.sort;
        return setSort(sort, state.sort === sort && !state.reversed);
      }
      if (t.closest('[data-pick], [data-selall], a')) return;
      if (t.closest('[data-add]')) return openAdd();
      if (t.closest('[data-reset]')) return search('');
      if (onClick(t)) return;
      const term = t.closest('[data-q]');
      if (term) return search(term.dataset.q);
      const row = t.closest('[data-i]');
      if (!row) return;
      const c = cards[row.dataset.i];
      if (!state.selecting) return openCard(c, row);
      selected.has(c.id) ? selected.delete(c.id) : selected.add(c.id);
      draw();
    });
    host.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.matches('[data-i]')) e.target.click();
    });

    const bar = byId('selbar');
    bar.addEventListener('click', e => {
      if (e.target.id === 'select-all') selectAll(e.target.textContent === 'All');
      if (e.target.id === 'remove-selected') {
        const ids = [...selected];
        remove(ids).then(ok => { if (ok) { selected.clear(); draw(); } });
      }
    });
    bar.addEventListener('change', e => {
      if (e.target.id !== 'move-target' || !e.target.value) return;
      const [targetKind, targetId] = e.target.value.split(':');
      e.target.value = '';
      move(cards.filter(c => selected.has(c.id)), targetKind, Number(targetId));
    });
  }

  async function load() {
    const kinds = Object.keys(CONTAINER_KINDS);
    const [found, held, ...all] = await Promise.all([
      request(api),
      request(`${api}/cards`),
      ...kinds.map(k => request(`/api/${CONTAINER_KINDS[k].plural}`)),
    ]);
    container = found;
    cards = held.map((c, i) => ({
      ...c, i, set: c.set_code.toUpperCase(), cn: c.collector_number, type_line: c.type_line || '', rarity: c.rarity || '',
      colors: Array.isArray(c.colors) ? c.colors : JSON.parse(c.colors || '[]'),
      tcg: num(c.tcg_price), ck: num(c.ck_price), qty: 1, owned: true,
    }));
    moveTargets = kinds.map((k, i) => ({ kind: k, rows: all[i].filter(r => k !== kind || r.id !== id) }));
    const still = new Set(cards.map(c => c.id));
    [...selected].forEach(copyId => { if (!still.has(copyId)) selected.delete(copyId); });
    drawHead();
    draw();
  }

  wire();
  load().catch(e => {
    byId('cards').innerHTML = `<p class="error">${DD.esc(e.message)}</p>`;
    throw e;
  });

  return { request, load, openAdd, row: () => container, card, cards: () => cards };
}
