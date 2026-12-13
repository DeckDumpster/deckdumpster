// /cubes/:id: the cube's breakdown, with Take, Release and Buy missing.
const cubeMatch = location.pathname.match(/^\/cubes\/(\d+)$/);
const cubeMain = document.getElementById('main');
const cubeEl = id => document.getElementById(id);
document.body.insertAdjacentHTML('beforeend', swapModalHtml());
cubeEl('btn-cancel-swap').addEventListener('click', () => cubeEl('swap-modal').classList.remove('active'));
const cubeEsc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

async function cubeApi(url, body, method = 'POST') {
  const res = await fetch(url, body === undefined ? {} : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

// A write the person made: the refusal is shown (never thrown past the click), and a
// success re-reads the cube so the page shows what the server holds.
async function cubeSend(method, url, body, errorEl) {
  const res = await fetch(url, {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (res.ok) {
    await loadCube();
    return true;
  }
  const text = await res.text();
  let out;
  try { out = JSON.parse(text); } catch { out = { error: `HTTP ${res.status}: ${text.slice(0, 200)}` }; }
  errorEl.innerHTML = [out.error, ...(out.details || [])].map(m => `<div>${cubeEsc(m)}</div>`).join('');
  return false;
}

const cubeEditError = () => document.getElementById('edit-error');
const cubeLineUrl = oracleId => `/api/cubes/${cubeMatch[1]}/lines/${encodeURIComponent(oracleId)}`;
const cubeLine = oracleId => cubeDoc.lines.find(l => l.oracle_id === oracleId);

// The server's refusal as a sentence: {"error": "..."} when it is JSON, else the body.
async function cubeRefusal(res) {
  const text = await res.text();
  try { return JSON.parse(text).error || text; } catch { return text; }
}

// A write the user asked for; a refusal is the Error message, shown beside the control.
async function cubeWrite(method, url, body) {
  const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' },
                                 body: body === undefined ? undefined : JSON.stringify(body) });
  if (!res.ok) throw new Error(await cubeRefusal(res));
  return res.json();
}

// The free copy to take for a line: the preferred printing's when one is free.
function copyToTake(line) {
  return line.free.find(c => c.printing_id === line.printing_id) || line.free[0];
}

// ── What the page remembers, and what it filters by ──
const CUBE_VIEW_KEY = 'cubeView', CUBE_SORT_KEY = 'cubeSort', CUBE_GROUP_KEY = 'cubeGroup', CUBE_COLS_KEY = 'cubeGridCols';
const cubeState = {
  view: localStorage.getItem(CUBE_VIEW_KEY) || 'list',
  sort: localStorage.getItem(CUBE_SORT_KEY) || 'mv',
  group: localStorage.getItem(CUBE_GROUP_KEY) || 'type',
  cols: loadGridCols(CUBE_COLS_KEY),
  text: '', color: 'all', type: 'all', status: 'all', basicsOpen: false, logOpen: false,
};
let cubeDoc = null;
//: What each row or tile on screen shows, by the key it carries.
let cubeShown = new Map();

function cubeMatches(c, extra) {
  const f = cubeState;
  if (f.text && !c.name.toLowerCase().includes(f.text.toLowerCase())) return false;
  if (f.color === 'C' ? c.colors.length > 0 : f.color !== 'all' && !c.colors.includes(f.color)) return false;
  if (f.type !== 'all' && cardTypeGroup(c.type_line) !== f.type) return false;
  return cardStatusMatches(c, f.status, extra);
}

// ── Rows, tiles and sections ──
const cubeTakeButton = l => (l.counts.short > 0 && l.free.length
  ? `<button class="take" data-copy-id="${copyToTake(l).copy_id}">Take</button>` : '');
const cubeReleaseButton = c => `<button class="release" data-copy-id="${c.copy_id}">Release</button>`;

// − qty + sets the quantity (− at 1 cuts the line); ⇄ opens the printings.
function cubeQtyControls(l) {
  return `<span class="qty-controls" data-oracle-id="${cubeEsc(l.oracle_id)}">
    <button class="qty-btn qty-minus" title="One fewer" aria-label="One fewer ${cubeEsc(l.name)}">&minus;</button>
    <span class="qty-count">${l.qty}</span>
    <button class="qty-btn qty-plus" title="One more" aria-label="One more ${cubeEsc(l.name)}">&plus;</button></span>`;
}
const cubeSwapButton = l => `<button class="swap-btn" data-oracle-id="${cubeEsc(l.oracle_id)}" title="Swap printing">&#x21c4;</button>`;

function cubeRow(c, key, extra) {
  cubeShown.set(key, c);
  const price = c.price == null ? '' : formatPrice(c.price);
  const name = c.printing_id
    ? `<a href="/card/${cubeEsc(c.set_code)}/${cubeEsc(c.collector_number)}">${cubeEsc(c.name)}</a>` : cubeEsc(c.name);
  return `<div class="card-row cube-line ${extra ? 'extra' : 'line'}" data-key="${key}" data-oracle-id="${cubeEsc(c.oracle_id)}"
      data-image-uri="${cubeEsc(c.image_uri || '')}" data-card-name="${cubeEsc(c.name)}">
    <span class="card-name">${name}</span>
    <span class="mana-icons">${renderMana(c.mana_cost)}</span>
    <span class="cube-badges">${lineBadgesHtml(cardBadgeList(c, extra))}</span>
    <span class="price">${cubeEsc(price)}</span>
    ${extra ? cubeReleaseButton(c) : `${cubeSwapButton(c)}${cubeQtyControls(c)}${cubeTakeButton(c)}`}</div>`;
}

function cubeListView(lines, extras) {
  const basics = lines.filter(isBasicLand);
  const spells = lines.filter(l => !isBasicLand(l));
  let html = '';
  for (const sec of cardSections(spells, cubeState.group)) {
    html += `<div class="type-group" data-type="${cubeEsc(sec.label)}">${typeGroupHeaderHtml(sec.label, sec.cards.reduce((n, c) => n + c.qty, 0))}
      ${sec.cards.map(c => cubeRow(c, 'l:' + c.oracle_id, false)).join('')}</div>`;
  }
  if (basics.length) {
    html += `<div class="type-group basics">${basicsToggleHtml(basics.reduce((n, c) => n + c.qty, 0), cubeState.basicsOpen)}
      ${cubeState.basicsOpen ? basics.map(c => cubeRow(c, 'l:' + c.oracle_id, false)).join('') : ''}</div>`;
  }
  return html + cubeExtrasSection(extras, () => extras.map(c => cubeRow(c, 'e:' + c.copy_id, true)).join(''));
}

function cubeExtrasSection(extras, body) {
  return `<h3 class="cube-section">Held, not on the list</h3>${extras.length ? body() : '<p class="muted">None.</p>'}`;
}

function cubeTile(c, key, extra) {
  cubeShown.set(key, c);
  return { ...c, key, extra, badges: cardBadgeList(c, extra) };
}

function cubeFillGrids(grids) {
  for (const [id, tiles] of grids) {
    const el = document.getElementById(id);
    renderCardGrid(el, tiles, cubeState.cols, {
      qtyHtml: t => `<span class="grid-qty">${t.extra ? 1 : t.qty}×</span>`,
      badgesHtml: t => `<div class="tile-badges">${lineBadgesHtml(t.badges)}</div>`,
      extraHtml: t => `<div class="card-row tile-controls">${t.extra ? cubeReleaseButton(t)
        : cubeSwapButton(t) + cubeQtyControls(t) + cubeTakeButton(t)}</div>`,
    });
    [...el.children].forEach((tile, i) => {
      tile.dataset.key = tiles[i].key;
      tile.dataset.imageUri = tiles[i].image_uri || '';
      tile.dataset.cardName = tiles[i].name;
    });
  }
}

function renderCards() {
  const sorted = (cards, extra) => cards.filter(c => cubeMatches(c, extra)).sort(CARD_COMPARE[cubeState.sort]);
  const lines = sorted(cubeDoc.lines, false);
  const extras = sorted(cubeDoc.not_on_list, true);
  cubeShown = new Map();
  const target = document.getElementById('cube-cards');
  if (!lines.length && !extras.length) {
    target.innerHTML = cubeDoc.lines.length || cubeDoc.not_on_list.length
      ? emptyState('No matching cards yet.', {label: 'Clear filters', onclick: 'clearCubeFilters()'})
      : emptyState('No cards yet.', {label: 'Add a card', onclick: "document.getElementById('add-card').focus()"});
    return;
  }
  if (cubeState.view === 'list') {
    target.innerHTML = cubeListView(lines, extras);
    return;
  }
  const spells = lines.filter(l => !isBasicLand(l));
  const basics = lines.filter(isBasicLand);
  const tile = (c, extra) => cubeTile(c, (extra ? 'e:' : 'l:') + (extra ? c.copy_id : c.oracle_id), extra);
  const grids = [];
  let html = '<div id="grid-lines">';
  cardSections(spells, cubeState.group).forEach((sec, i) => {
    html += `<div class="type-group" data-type="${cubeEsc(sec.label)}">${typeGroupHeaderHtml(sec.label, sec.cards.reduce((n, c) => n + c.qty, 0))}
      <div class="deck-grid" id="grid-sec-${i}"></div></div>`;
    grids.push([`grid-sec-${i}`, sec.cards.map(c => tile(c, false))]);
  });
  html += '</div>';
  if (basics.length) {
    html += `<div class="type-group basics">${basicsToggleHtml(basics.reduce((n, c) => n + c.qty, 0), cubeState.basicsOpen)}</div>`;
    if (cubeState.basicsOpen) {
      html += '<div class="deck-grid" id="grid-basics"></div>';
      grids.push(['grid-basics', basics.map(c => tile(c, false))]);
    }
  }
  html += cubeExtrasSection(extras, () => '<div class="deck-grid" id="grid-extras"></div>');
  if (extras.length) grids.push(['grid-extras', extras.map(c => tile(c, true))]);
  target.innerHTML = html;
  cubeFillGrids(grids);
}

function clearCubeFilters() {
  Object.assign(cubeState, {text: '', color: 'all', type: 'all', status: 'all'});
  document.getElementById('filter-text').value = '';
  for (const id of ['filter-color', 'filter-type', 'filter-status']) document.getElementById(id).value = 'all';
  renderCards();
}

function cubeControls() {
  const sel = (id, value, options) => `<select id="${id}">${options.map(([v, t]) =>
    `<option value="${v}" ${v === value ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  return `<div class="zone-bar">
    <div class="cube-toolbar cards-toolbar">
      <input id="filter-text" type="search" placeholder="Filter by name" value="${cubeEsc(cubeState.text)}">
      ${cardSortSelectsHtml(cubeState)}
      ${sel('filter-color', cubeState.color, [['all', 'Any colour'], ['W', 'White'], ['U', 'Blue'], ['B', 'Black'], ['R', 'Red'], ['G', 'Green'], ['C', 'Colourless']])}
      ${sel('filter-type', cubeState.type, [['all', 'Any type'], ...CARD_TYPE_ORDER.map(t => [t, t])])}
      ${cardStatusSelectHtml(cubeState.status)}
    </div>
    <div class="view-controls">
      ${viewToggleHtml(cubeState.view)}
      ${gridColControlHtml(cubeState.cols, cubeState.view !== 'grid')}
    </div>
  </div>`;
}

function wireCubeControls() {
  const redraw = () => renderCards();
  wireCardListControls(cubeState,
    { view: CUBE_VIEW_KEY, cols: CUBE_COLS_KEY, sort: CUBE_SORT_KEY, group: CUBE_GROUP_KEY }, redraw);
  for (const [id, field] of [['filter-color', 'color'], ['filter-type', 'type'], ['filter-status', 'status']]) {
    document.getElementById(id).addEventListener('change', e => { cubeState[field] = e.target.value; redraw(); });
  }
  document.getElementById('filter-text').addEventListener('input', e => { cubeState.text = e.target.value; redraw(); });
}

let cubeModal = null;

// What the card modal says about a line beyond the card: the counts and the held printings.
function cubeModalExtra(c) {
  if (!c.counts) return '';
  const n = c.counts;
  return `<div class="cube-counts"><span><b>${n.held}</b> held</span><span><b>${n.on_order}</b> on order</span><span><b>${n.free}</b> free</span><span><b>${n.elsewhere}</b> elsewhere</span><span><b>${n.to_buy}</b> to buy</span></div>
    ${c.held.length ? `<div class="cube-counts">Held printings: ${cubeEsc(c.held.map(h => h.printing_id).join(', '))}</div>` : ''}`;
}

function wireCubeCards() {
  const cards = document.getElementById('cube-cards');
  cards.addEventListener('click', e => {
    const qty = e.target.closest('.qty-controls');
    if (qty) {
      const line = cubeLine(qty.dataset.oracleId);
      if (e.target.closest('.qty-minus')) {
        cubeSend('PUT', cubeLineUrl(line.oracle_id),
                  line.qty > 1 ? { qty: line.qty - 1, printing_id: line.printing_id } : { qty: 0 },
                  cubeEditError());
      } else if (e.target.closest('.qty-plus')) {
        cubeSend('PUT', cubeLineUrl(line.oracle_id),
                  { qty: line.qty + 1, printing_id: line.printing_id }, cubeEditError());
      }
      return;
    }
    const swap = e.target.closest('.swap-btn');
    if (swap) return cubeOfferPrintings(cubeLine(swap.dataset.oracleId));
    if (e.target.closest('.take')) return act('hold', e.target.closest('.take'));
    if (e.target.closest('.release')) return act('release', e.target.closest('.release'));
    if (e.target.closest('.basics-toggle')) {
      cubeState.basicsOpen = !cubeState.basicsOpen;
      return renderCards();
    }
    if (e.target.closest('a')) return;
    const el = e.target.closest('[data-key]');
    if (el) {
      if (!cubeModal) cubeModal = createCardModal();
      cubeModal.show(cubeShown.get(el.dataset.key), { renderExtra: cubeModalExtra });
    }
  });
  const preview = document.querySelector('.card-preview');
  attachCardPreview(preview, cards, null, cubeDoc.name, '[data-key]');
}

// The deck page's swap modal, with "No preference" first; choosing sends the line's new printing.
async function cubeOfferPrintings(line) {
  const modal = cubeEl('swap-modal');
  const box = cubeEl('swap-printings');
  box.innerHTML = '<div class="loading-state"><span class="spinner"></span> Loading...</div>';
  modal.classList.add('active');
  let printings;
  try {
    printings = await cubeApi(`/api/printings/by-oracle/${encodeURIComponent(line.oracle_id)}`);
  } catch (e) {
    box.innerHTML = `<p class="error">${cubeEsc(e.message)}</p>`;
    throw e;
  }
  box.innerHTML = swapOptionsHtml(printings, line.printing_id, { noPreference: true });
  box.onclick = async e => {
    const option = e.target.closest('.swap-option');
    if (!option || option.classList.contains('current')) return;
    modal.classList.remove('active');
    await cubeSend('PUT', cubeLineUrl(line.oracle_id),
                    { qty: line.qty, printing_id: option.dataset.pid === '' ? null : option.dataset.pid },
                    cubeEditError());
  };
}

// ── Adding a card: a name search over the whole catalogue, owned or not ──
// Each result adds a line to the list, or a copy of the card that the cube then holds.
document.body.insertAdjacentHTML('beforeend', `<div class="modal-backdrop" id="add-copy-modal"><div class="edit-modal">
  <h3 id="add-copy-title"></h3><div id="add-copy-printings" class="swap-printings"></div><div id="add-copy-form"></div>
  <div class="form-actions"><button class="secondary" data-close>Cancel</button></div></div></div>`);

// Which printing was added is the person's choice; the line's own printing starts chosen.
async function cubeAddCopy(oracleId, name) {
  const box = cubeEl('add-copy-printings');
  const form = cubeEl('add-copy-form');
  cubeEl('add-copy-title').textContent = `Add a copy of ${name}`;
  form.innerHTML = '';
  box.innerHTML = '<div class="loading-state"><span class="spinner"></span> Loading...</div>';
  cubeEl('add-copy-modal').classList.add('active');
  let printings;
  try {
    printings = await cubeApi(`/api/printings/by-oracle/${encodeURIComponent(oracleId)}`);
  } catch (e) {
    box.innerHTML = `<p class="error">${cubeEsc(e.message)}</p>`;
    throw e;
  }
  const choose = printing => {
    box.innerHTML = swapOptionsHtml(printings, printing ? printing.printing_id : null);
    form.innerHTML = '';
    if (!printing) return;
    toggleAddCopyForm(form, printing, { onAdded: (result, body) => {
      cubeEl('add-copy-modal').classList.remove('active');
      cubeHoldAdded(oracleId, result.ids, body.qty);
    } });
  };
  box.onclick = e => {
    const option = e.target.closest('.swap-option');
    if (option) choose(printings.find(p => p.printing_id === option.dataset.pid));
  };
  const line = cubeLine(oracleId);
  choose(printings.length === 1 ? printings[0]
    : printings.find(p => line && p.printing_id === line.printing_id));
}

// The copies exist by now, so a refusal here is shown and nothing is undone.
async function cubeHoldAdded(oracleId, copyIds, qty) {
  const refusals = [];
  const attempt = write => write.catch(e => refusals.push(e.message));
  await attempt(cubeWrite('POST', `/api/cubes/${cubeMatch[1]}/hold`, { copy_ids: copyIds }));
  if (!cubeLine(oracleId)) await attempt(cubeWrite('PUT', cubeLineUrl(oracleId), { qty, printing_id: null }));
  await loadCube();
  cubeEditError().innerHTML = refusals.map(m => `<div>${cubeEsc(m)}</div>`).join('');
}

function wireCubeAdd() {
  const input = document.getElementById('add-card');
  const list = document.getElementById('add-card-list');
  let timer = null;
  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 2) { list.style.display = 'none'; return; }
    timer = setTimeout(async () => {
      const found = await cubeApi(`/api/cards/search?q=${encodeURIComponent(q)}`);
      if (input.value.trim() !== q) return;
      list.innerHTML = found.map(c => `<div class="autocomplete-item add-result" data-oracle-id="${cubeEsc(c.oracle_id)}" data-name="${cubeEsc(c.name)}">
        <div class="add-card-info"><span>${cubeEsc(c.name)}</span> <span class="mana-icons">${renderMana(c.mana_cost)}</span>
          <div class="owned-count">Owned: ${c.owned_count}</div></div>
        <div class="add-actions"><button type="button" class="edit-btn">Add to list</button>
          <button type="button" class="edit-btn add-copy">Add a copy</button></div></div>`).join('');
      list.style.display = found.length ? 'block' : 'none';
    }, 250);
  });
  list.addEventListener('click', e => {
    const item = e.target.closest('.autocomplete-item');
    if (!item) return;
    if (e.target.closest('.add-copy')) {
      list.style.display = 'none';
      return cubeAddCopy(item.dataset.oracleId, item.dataset.name);
    }
    const line = cubeLine(item.dataset.oracleId);
    cubeSend('PUT', cubeLineUrl(item.dataset.oracleId),
              { qty: line ? line.qty + 1 : 1, printing_id: line ? line.printing_id : null },
              cubeEditError());
  });
}

// ── Replacing the list: by paste, or by rule ──
function cubeEditModal(id, title, body) {
  return `<div class="modal-backdrop" id="${id}"><div class="edit-modal"><h3>${title}</h3>${body}</div></div>`;
}

function wireCubePaste() {
  const modal = cubeEl('paste-modal');
  const errors = cubeEl('paste-errors');
  cubeEl('paste-btn').addEventListener('click', () => { errors.innerHTML = ''; modal.classList.add('active'); });
  cubeEl('paste-cancel').addEventListener('click', () => modal.classList.remove('active'));
  cubeEl('paste-submit').addEventListener('click', async () => {
    errors.innerHTML = '';
    await cubeSend('POST', `/api/cubes/${cubeMatch[1]}/paste`,
                    { decklist: cubeEl('paste-text').value }, errors);
  });
}

function wireCubeBuild(cube) {
  const modal = cubeEl('build-modal');
  const error = cubeEl('build-error');
  cubeEl('build-btn').addEventListener('click', () => { error.textContent = ''; modal.classList.add('active'); });
  cubeEl('build-cancel').addEventListener('click', () => modal.classList.remove('active'));
  cubeEl('build-submit').addEventListener('click', async () => {
    error.textContent = '';
    const qty = {};
    for (const r of CUBE_RARITY_NAMES) {
      const text = cubeEl(`build-${r}`).value.trim();
      if (!/^\d+$/.test(text)) { error.textContent = `${r} needs a whole number, 0 or more`; return; }
      qty[r] = parseInt(text, 10);
    }
    const set = cubeEl('build-set').value.trim();
    if (!set) { error.textContent = 'a set code is required'; return; }
    if (!window.confirm(`Build the list from ${set.toUpperCase()}? This replaces the whole list.`)) return;
    await cubeSend('POST', `/api/cubes/${cubeMatch[1]}/build`,
                    { set_code: set, no_basics: cubeEl('build-no-basics').checked, qty }, error);
  });
}

const CUBE_RARITY_NAMES = ['common', 'uncommon', 'rare', 'mythic'];

// ── The change log: newest first, collapsed until asked for ──
function cubeChangeLog(changes) {
  const num = (a, b) => `${a == null ? '—' : a} → ${b == null ? '—' : b}`;
  const kind = c => (c.qty_before == null ? 'added' : c.qty_after == null ? 'cut' : 'changed');
  const entries = [...changes].sort((a, b) => b.id - a.id).map(c => `<li class="change-entry ${kind(c)}">
      <b>${kind(c)}</b> ${cubeEsc(c.name == null ? c.oracle_id : c.name)}
      <span>qty ${num(c.qty_before, c.qty_after)}</span>
      <span>printing ${cubeEsc(c.printing_before == null ? '—' : c.printing_before)} → ${cubeEsc(c.printing_after == null ? '—' : c.printing_after)}</span>
      <span class="muted">${cubeEsc(String(c.changed_at).slice(0, 10))}</span></li>`).join('');
  return `<details id="change-log" ${cubeState.logOpen ? 'open' : ''}><summary>Change log (${changes.length})</summary>
    ${entries ? `<ul>${entries}</ul>` : emptyState('No changes yet.')}</details>`;
}

function renderCube(cube) {
  cubeDoc = cube;
  const packs = cube.packs.map(p => `<div class="card-row pack-tile" data-deck-id="${p.id}">
      <span class="card-name"><a href="/decks/${p.id}">${cubeEsc(p.name)}</a></span>
      <span class="mana-icons">${renderMana(p.color_identity.map(c => `{${c}}`).join(''))}</span>
      <span class="muted">${p.card_count} cards</span>
      <button class="edit-btn remove-pack" data-deck-id="${p.id}">Remove</button></div>`).join('');
  const rule = cube.source_rule
    ? `<p class="cube-note">Source rule: ${cubeEsc(cube.source_rule.set_code)}${cube.source_rule.no_basics ? ', no basics' : ''} — ${
        Object.entries(cube.source_rule.qty).map(([r, n]) => `${n} ${cubeEsc(r)}`).join(', ')}</p>` : '';
  const buyDisabled = cube.buy_list.length ? '' : 'disabled';
  cubeMain.innerHTML = `<div class="builder-layout">
    ${cardPreviewHtml(null, cube.name)}
    <div class="deck-list">
      <div class="deck-header" id="cube-head">
        <h2>${cubeEsc(cube.name)}</h2>
        <span class="card-count">${cube.lines.reduce((n, l) => n + l.qty, 0)}</span>
        <span class="total-value">${formatPrice(cube.total_value)}</span>
        <div class="header-actions">
          <button class="edit-btn" id="paste-btn">Paste list…</button>
          <button class="edit-btn" id="build-btn">Build from a rule…</button>
          <button class="edit-btn" id="buy-ck" ${buyDisabled}>Buy missing: Card Kingdom</button>
          <button class="edit-btn" id="buy-tcg" ${buyDisabled}>Buy missing: TCGplayer</button>
          <button class="edit-btn" id="rename-btn">Rename</button>
          <button class="delete-btn" id="delete-btn">Delete</button>
        </div>
      </div>
      ${cube.description ? `<p class="cube-note">${cubeEsc(cube.description)}</p>` : ''}
      ${cube.storage_location ? `<p class="cube-note" id="cube-location">Location: ${cubeEsc(cube.storage_location)}</p>` : ''}${rule}
      <p class="cube-note">${cube.buy_list.reduce((n, b) => n + b.qty, 0)} to buy</p>
      <div id="tcg-parts" class="muted" hidden></div>
      <h3 class="cube-section">Packs</h3>
      <div class="cube-toolbar"><input id="new-pack-name" type="text" placeholder="New pack name"><button class="edit-btn" id="new-pack">New pack</button>
        <button class="edit-btn" id="add-decks">Add decks</button></div>
      <div id="add-decks-panel" hidden><div id="add-decks-list"></div>
        <button class="edit-btn" id="add-decks-confirm">Add chosen</button></div>
      <div id="pack-error" class="error"></div>
      ${packs || emptyState('No packs yet.', {label: 'Name a new pack', onclick: "document.getElementById('new-pack-name').focus()"})}
      <h3 class="cube-section">List</h3>
      <div class="form-group cube-add"><input id="add-card" type="text" placeholder="Add a card by name…" autocomplete="off">
        <div class="autocomplete-list" id="add-card-list" style="display:none"></div></div>
      <div id="edit-error" class="error"></div>
      ${cubeControls()}<div id="cube-cards"></div>
      ${cubeChangeLog(cube.changes)}
    </div>
  </div>
  ${cubeEditModal('paste-modal', 'Replace the list from a pasted decklist', `
      <p class="muted">One card per line, <code>2 Lightning Bolt</code> or <code>1 Snapcaster Mage [ISD]</code>. This replaces the whole list; nothing changes if any line cannot be matched.</p>
      <div class="form-group"><textarea id="paste-text" rows="10"></textarea></div>
      <div id="paste-errors" class="error"></div>
      <div class="form-actions"><button id="paste-submit">Replace the list</button><button id="paste-cancel" class="secondary">Cancel</button></div>`)}
  ${cubeEditModal('build-modal', 'Build the list from a rule', `
      <p class="muted">This replaces the whole list with one line per card in the set.</p>
      <div class="form-group"><label for="build-set">Set code</label><input id="build-set" type="text" value="${cubeEsc(cube.source_rule ? cube.source_rule.set_code : '')}"></div>
      <div class="form-group"><label class="cube-check"><input id="build-no-basics" type="checkbox" ${cube.source_rule && cube.source_rule.no_basics ? 'checked' : ''}> No basics</label></div>
      ${CUBE_RARITY_NAMES.map(r => `<div class="form-group"><label for="build-${r}">${r} each</label><input id="build-${r}" type="number" min="0" step="1" value="${cube.source_rule ? cube.source_rule.qty[r] : 1}"></div>`).join('')}
      <div id="build-error" class="error"></div>
      <div class="form-actions"><button id="build-submit">Build</button><button id="build-cancel" class="secondary">Cancel</button></div>`)}`;
  cubeEl('change-log').addEventListener('toggle', e => { cubeState.logOpen = e.target.open; });
  wireCubeAdd();
  wireCubePaste();
  wireCubeBuild(cube);
  cubeEl('rename-btn').addEventListener('click', openRename);
  cubeEl('delete-btn').addEventListener('click', openDelete);
  wireCubeControls();
  wireCubeCards();
  wirePacks();
  renderCards();
  cubeEl('buy-ck').addEventListener('click', () => copyAndOpen(buildCKList(buyCards(cube)), 'https://www.cardkingdom.com/builder'));
  cubeEl('buy-tcg').addEventListener('click', () => {
    const { urls, tooLong } = splitTCGMassEntry(buildTCGList(buyCards(cube)).split('\n'));
    renderTcgParts(cubeEl('tcg-parts'), urls, tooLong);
    if (urls.length) window.open(urls[0], '_blank');
  });
}

async function packAction(fn) {
  document.getElementById('pack-error').textContent = '';
  try { await fn(); } catch (e) { document.getElementById('pack-error').textContent = e.message; }
}

function wirePacks() {
  const base = `/api/cubes/${cubeMatch[1]}`;
  document.getElementById('new-pack').addEventListener('click', () => packAction(async () => {
    const name = document.getElementById('new-pack-name').value.trim();
    if (!name) throw new Error('Name the new pack');
    const deck = await cubeWrite('POST', '/api/decks', { name });
    try {
      await cubeWrite('POST', `${base}/add-packs`, { deck_ids: [deck.id] });
    } catch (e) {
      await cubeWrite('DELETE', `/api/decks/${deck.id}`);
      throw e;
    }
    location.href = `/decks/${deck.id}`;
  }));
  document.getElementById('add-decks').addEventListener('click', () => packAction(async () => {
    const free = (await cubeApi('/api/decks')).filter(d => d.cube_id == null);
    document.getElementById('add-decks-list').innerHTML = free.length
      ? free.map(d => `<label><input type="checkbox" value="${d.id}"> ${cubeEsc(d.name)}</label>`).join('<br>')
      : '<p class="muted">Every deck is already a pack.</p>';
    document.getElementById('add-decks-panel').hidden = false;
  }));
  document.getElementById('add-decks-confirm').addEventListener('click', () => packAction(async () => {
    const ids = [...document.querySelectorAll('#add-decks-list input:checked')].map(i => parseInt(i.value));
    if (!ids.length) throw new Error('Choose at least one deck');
    await cubeWrite('POST', `${base}/add-packs`, { deck_ids: ids });
    await loadCube();
  }));
  document.querySelectorAll('.remove-pack').forEach(b => b.addEventListener('click', () => packAction(async () => {
    if (!confirm('Remove this pack from the cube? The deck and its copies stay.')) return;
    await cubeWrite('POST', `${base}/remove-packs`, { deck_ids: [parseInt(b.dataset.deckId)] });
    await loadCube();
  })));
}

// The buy list as one card per copy wanted, which is what the builders count.
function buyCards(cube) {
  return cube.buy_list.flatMap(b => Array.from({ length: b.qty }, () => ({ name: b.name, set_code: b.set_code })));
}

const cubeModalOpen = (id, on) => cubeEl(id).classList.toggle('active', on);

function openRename() {
  cubeEl('rename-name').value = cubeDoc.name;
  cubeEl('rename-desc').value = cubeDoc.description || '';
  cubeEl('rename-location').value = cubeDoc.storage_location || '';
  cubeEl('rename-error').textContent = '';
  cubeModalOpen('rename-modal', true);
}

function openDelete() {
  cubeEl('delete-packs-list').textContent = cubeDoc.packs.length
    ? cubeDoc.packs.map(p => p.name).join(', ') : 'no decks (the cube has no packs)';
  cubeEl('delete-error').textContent = '';
  document.querySelector('input[name="del-packs"][value="detach"]').checked = true;
  cubeModalOpen('delete-modal', true);
}

document.querySelectorAll('[data-close]').forEach(b =>
  b.addEventListener('click', () => b.closest('.modal-backdrop').classList.remove('active')));

cubeEl('rename-save').addEventListener('click', async () => {
  try {
    await cubeWrite('PUT', `/api/cubes/${cubeMatch[1]}`,
      { name: cubeEl('rename-name').value, description: cubeEl('rename-desc').value.trim(),
        storage_location: cubeEl('rename-location').value.trim() });
  } catch (e) { cubeEl('rename-error').textContent = e.message; return; }
  cubeModalOpen('rename-modal', false);
  await loadCube();
});

cubeEl('delete-confirm').addEventListener('click', async () => {
  const packs = document.querySelector('input[name="del-packs"]:checked').value;
  try {
    await cubeWrite('DELETE', `/api/cubes/${cubeMatch[1]}?packs=${packs}`);
  } catch (e) { cubeEl('delete-error').textContent = e.message; return; }
  location.href = '/cubes';
});

async function act(action, button) {
  button.disabled = true;
  await cubeApi(`/api/cubes/${cubeMatch[1]}/${action}`, { copy_ids: [parseInt(button.dataset.copyId)] });
  await loadCube();
}

async function loadCube() {
  renderCube(await cubeApi(`/api/cubes/${cubeMatch[1]}`));
}

if (!cubeMatch) {
  cubeMain.innerHTML = '<p class="error">No cube ID. URL must be /cubes/:id</p>';
} else {
  loadCube().catch(e => { cubeMain.innerHTML = `<p class="error">${cubeEsc(e.message)}</p>`; throw e; });
}
