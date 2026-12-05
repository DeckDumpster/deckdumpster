// /cubes/:id: the cube's breakdown, with Take, Release and Buy missing.
const cubeMatch = location.pathname.match(/^\/cubes\/(\d+)$/);
const cubeMain = document.getElementById('main');
const cubeEsc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

async function cubeApi(url, body) {
  const res = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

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
const CUBE_VIEW_KEY = 'cubeView', CUBE_SORT_KEY = 'cubeSort', CUBE_COLS_KEY = 'cubeGridCols';
const cubeState = {
  view: localStorage.getItem(CUBE_VIEW_KEY) || 'list',
  sort: localStorage.getItem(CUBE_SORT_KEY) || 'mv',
  cols: loadGridCols(CUBE_COLS_KEY),
  text: '', color: 'all', type: 'all', status: 'all', basicsOpen: false,
};
let cubeDoc = null;
//: What each row or tile on screen shows, by the key it carries.
let cubeShown = new Map();

const CUBE_SORTS = [['mv', 'Mana value'], ['name', 'Name'], ['type', 'Type'], ['rarity', 'Rarity'],
                    ['price', 'Price'], ['status', 'Status']];
const CUBE_RARITY_RANK = { common: 0, uncommon: 1, rare: 2, mythic: 3 };
const cubeByName = (a, b) => a.name.localeCompare(b.name);
const cubeNum = (v, missing) => (v == null ? missing : v);
const CUBE_COMPARE = {
  name: cubeByName,
  mv: (a, b) => cubeNum(a.cmc, 0) - cubeNum(b.cmc, 0) || cubeByName(a, b),
  type: (a, b) => CARD_TYPE_ORDER.indexOf(cardTypeGroup(a.type_line))
    - CARD_TYPE_ORDER.indexOf(cardTypeGroup(b.type_line)) || cubeByName(a, b),
  rarity: (a, b) => cubeNum(CUBE_RARITY_RANK[a.rarity], -1) - cubeNum(CUBE_RARITY_RANK[b.rarity], -1)
    || cubeByName(a, b),
  price: (a, b) => cubeNum(b.price, -1) - cubeNum(a.price, -1) || cubeByName(a, b),
  status: (a, b) => cubeNum(b.counts && b.counts.to_buy, 0) - cubeNum(a.counts && a.counts.to_buy, 0)
    || cubeNum(b.counts && b.counts.short, 0) - cubeNum(a.counts && a.counts.short, 0) || cubeByName(a, b),
};

// The basic lands the list collapses; the same test CubeRepository.build_from_rule applies.
const isBasicLand = c => (c.type_line || '').startsWith('Basic') && (c.type_line || '').includes('Land');

function cubeMatches(c, extra) {
  const f = cubeState;
  if (f.text && !c.name.toLowerCase().includes(f.text.toLowerCase())) return false;
  if (f.color === 'C' ? c.colors.length > 0 : f.color !== 'all' && !c.colors.includes(f.color)) return false;
  if (f.type !== 'all' && cardTypeGroup(c.type_line) !== f.type) return false;
  if (f.status === 'not-on-list') return extra;
  if (extra) return f.status === 'all';
  if (f.status === 'short') return c.counts.short > 0;
  if (f.status === 'to-buy') return c.counts.to_buy > 0;
  if (f.status === 'held') return c.counts.short === 0;
  return true;
}

// ── Rows, tiles and sections ──
function cubeOffer(l) {
  if (!(l.counts.short > 0 && l.free.length)) return '';
  const copy = copyToTake(l);
  return `<div class="offer"><span>${cubeEsc(l.name)}: short ${l.counts.short}, ${l.free.length === 1 ? 'one' : l.free.length} free cop${l.free.length === 1 ? 'y' : 'ies'} you own</span>
    <button class="take" data-copy-id="${copy.copy_id}">Take</button></div>`;
}

function cubeExtraOffer(c) {
  return `<div class="offer"><span>${cubeEsc(c.name)}: 1 extra, not on the list</span>
    <button class="release" data-copy-id="${c.copy_id}">Release</button></div>`;
}

function cubeRow(c, key, extra) {
  cubeShown.set(key, c);
  const price = c.price == null ? '' : formatPrice(c.price);
  const counts = extra ? '' : `<div class="counts"><span><b>${c.counts.held}</b> held</span><span><b>${c.counts.on_order}</b> on order</span><span><b>${c.counts.free}</b> free</span><span><b>${c.counts.elsewhere}</b> elsewhere</span><span><b>${c.counts.to_buy}</b> to buy</span></div>`;
  const held = extra ? '' : c.held.map(h => h.printing_id).join(', ');
  return `<div class="row ${extra ? 'extra' : 'line'}" data-key="${key}" data-oracle-id="${cubeEsc(c.oracle_id)}"
      data-image-uri="${cubeEsc(c.image_uri || '')}" data-card-name="${cubeEsc(c.name)}">
    <span class="name">${extra ? '1' : c.qty}× ${cubeEsc(c.name)}</span>
    <span class="mana-icons">${renderMana(c.mana_cost)}</span>
    <span class="type muted">${cubeEsc(c.type_line || '')}</span>
    <span class="rarity muted">${cubeEsc(c.rarity || '')}</span>
    <span class="price">${cubeEsc(price)}</span>
    ${counts}${held ? `<div class="muted" style="flex-basis:100%">Held printings: ${cubeEsc(held)}</div>` : ''}${extra ? cubeExtraOffer(c) : cubeOffer(c)}</div>`;
}

function cubeBasicsToggle(n) {
  return `<button class="basics-toggle" aria-expanded="${cubeState.basicsOpen}">Basic lands (${n})</button>`;
}

function cubeListView(lines, extras) {
  const basics = lines.filter(isBasicLand);
  const spells = lines.filter(l => !isBasicLand(l));
  const groups = new Map(CARD_TYPE_ORDER.map(t => [t, []]));
  spells.forEach(l => groups.get(cardTypeGroup(l.type_line)).push(l));
  let html = '';
  for (const [type, cards] of groups) {
    if (!cards.length) continue;
    html += `<div class="type-group" data-type="${type}">${typeGroupHeaderHtml(type, cards.reduce((n, c) => n + c.qty, 0))}
      ${cards.map(c => cubeRow(c, 'l:' + c.oracle_id, false)).join('')}</div>`;
  }
  if (basics.length) {
    html += `<div class="type-group basics">${cubeBasicsToggle(basics.reduce((n, c) => n + c.qty, 0))}
      ${cubeState.basicsOpen ? basics.map(c => cubeRow(c, 'l:' + c.oracle_id, false)).join('') : ''}</div>`;
  }
  return html + cubeExtrasSection(extras, () => extras.map(c => cubeRow(c, 'e:' + c.copy_id, true)).join(''));
}

function cubeExtrasSection(extras, body) {
  return `<h2>Held, not on the list</h2>${extras.length ? body() : '<p class="muted">None.</p>'}`;
}

function cubeTile(c, key, extra) {
  cubeShown.set(key, c);
  const badges = extra ? ['1 not on list'] : [
    ...(c.counts.to_buy > 0 ? [`to buy ${c.counts.to_buy}`] : []),
    ...(c.counts.short > 0 ? [`short ${c.counts.short}`] : [])];
  return { ...c, key, extra, badges };
}

function cubeFillGrids(grids) {
  for (const [id, tiles] of grids) {
    const el = document.getElementById(id);
    renderCardGrid(el, tiles, cubeState.cols, {
      qtyHtml: t => `<span class="grid-qty">${t.extra ? 1 : t.qty}×</span>`,
      badgesHtml: t => `<div class="tile-badges">${t.badges.map(b => `<span class="badge">${cubeEsc(b)}</span>`).join('')}</div>`,
      extraHtml: t => t.extra ? `<button class="release" data-copy-id="${t.copy_id}">Release</button>`
        : (t.counts.short > 0 && t.free.length
          ? `<button class="take" data-copy-id="${copyToTake(t).copy_id}">Take</button>` : ''),
    });
    [...el.children].forEach((tile, i) => {
      tile.dataset.key = tiles[i].key;
      tile.dataset.imageUri = tiles[i].image_uri || '';
      tile.dataset.cardName = tiles[i].name;
    });
  }
}

function renderCards() {
  const sorted = (cards, extra) => cards.filter(c => cubeMatches(c, extra)).sort(CUBE_COMPARE[cubeState.sort]);
  const lines = sorted(cubeDoc.lines, false);
  const extras = sorted(cubeDoc.not_on_list, true);
  cubeShown = new Map();
  const target = document.getElementById('cube-cards');
  if (!lines.length && !extras.length) {
    target.innerHTML = '<p class="muted">No cards match.</p>';
    return;
  }
  if (cubeState.view === 'list') {
    target.innerHTML = cubeListView(lines, extras);
    return;
  }
  const spells = lines.filter(l => !isBasicLand(l));
  const basics = lines.filter(isBasicLand);
  const tile = (c, extra) => cubeTile(c, (extra ? 'e:' : 'l:') + (extra ? c.copy_id : c.oracle_id), extra);
  const grids = [['grid-lines', spells.map(c => tile(c, false))]];
  let html = '<div class="deck-grid" id="grid-lines"></div>';
  if (basics.length) {
    html += `<div class="type-group basics">${cubeBasicsToggle(basics.reduce((n, c) => n + c.qty, 0))}</div>`;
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

function cubeControls() {
  const sel = (id, value, options) => `<select id="${id}">${options.map(([v, t]) =>
    `<option value="${v}" ${v === value ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  return `<div class="toolbar cards-toolbar">
    <div class="view-controls">
      <div class="view-toggle">
        <button class="view-btn ${cubeState.view === 'list' ? 'active' : ''}" id="view-list-btn" title="List view">List</button>
        <button class="view-btn ${cubeState.view === 'grid' ? 'active' : ''}" id="view-grid-btn" title="Grid view">Grid</button>
      </div>
      ${gridColControlHtml(cubeState.cols, cubeState.view !== 'grid')}
    </div>
    <input id="filter-text" type="search" placeholder="Filter by name" value="${cubeEsc(cubeState.text)}">
    ${sel('sort', cubeState.sort, CUBE_SORTS)}
    ${sel('filter-color', cubeState.color, [['all', 'Any colour'], ['W', 'White'], ['U', 'Blue'], ['B', 'Black'], ['R', 'Red'], ['G', 'Green'], ['C', 'Colourless']])}
    ${sel('filter-type', cubeState.type, [['all', 'Any type'], ...CARD_TYPE_ORDER.map(t => [t, t])])}
    ${sel('filter-status', cubeState.status, [['all', 'All'], ['short', 'Short'], ['to-buy', 'To buy'], ['not-on-list', 'Not on list'], ['held', 'Held']])}
  </div>`;
}

function wireCubeControls() {
  const redraw = () => renderCards();
  const setView = v => {
    cubeState.view = v;
    localStorage.setItem(CUBE_VIEW_KEY, v);
    document.getElementById('view-list-btn').classList.toggle('active', v === 'list');
    document.getElementById('view-grid-btn').classList.toggle('active', v === 'grid');
    document.getElementById('grid-size-wrap').style.display = v === 'grid' ? '' : 'none';
    redraw();
  };
  const setCols = n => {
    cubeState.cols = n;
    localStorage.setItem(CUBE_COLS_KEY, n);
    showGridCols(n);
    redraw();
  };
  document.getElementById('view-list-btn').addEventListener('click', () => setView('list'));
  document.getElementById('view-grid-btn').addEventListener('click', () => setView('grid'));
  document.getElementById('col-minus').addEventListener('click', () => { if (cubeState.cols > CARD_GRID_COL_MIN) setCols(cubeState.cols - 1); });
  document.getElementById('col-plus').addEventListener('click', () => { if (cubeState.cols < CARD_GRID_COL_MAX) setCols(cubeState.cols + 1); });
  showGridCols(cubeState.cols);
  document.getElementById('sort').addEventListener('change', e => {
    cubeState.sort = e.target.value;
    localStorage.setItem(CUBE_SORT_KEY, cubeState.sort);
    redraw();
  });
  for (const [id, field] of [['filter-color', 'color'], ['filter-type', 'type'], ['filter-status', 'status']]) {
    document.getElementById(id).addEventListener('change', e => { cubeState[field] = e.target.value; redraw(); });
  }
  document.getElementById('filter-text').addEventListener('input', e => { cubeState.text = e.target.value; redraw(); });
}

let cubeModal = null;

function wireCubeCards() {
  const cards = document.getElementById('cube-cards');
  cards.addEventListener('click', e => {
    if (e.target.closest('.take')) return act('hold', e.target.closest('.take'));
    if (e.target.closest('.release')) return act('release', e.target.closest('.release'));
    if (e.target.closest('.basics-toggle')) {
      cubeState.basicsOpen = !cubeState.basicsOpen;
      return renderCards();
    }
    const el = e.target.closest('[data-key]');
    if (el) {
      if (!cubeModal) cubeModal = createCardModal();
      cubeModal.show(cubeShown.get(el.dataset.key));
    }
  });
  attachHoverPreview(cards, '[data-key]');
}

function renderCube(cube) {
  cubeDoc = cube;
  const packs = cube.packs.map(p =>
    `<div class="row"><a class="name" href="/decks/${p.id}">${cubeEsc(p.name)}</a></div>`).join('');
  const rule = cube.source_rule
    ? `<p class="muted">Source rule: ${cubeEsc(cube.source_rule.set_code)}${cube.source_rule.no_basics ? ', no basics' : ''} — ${
        Object.entries(cube.source_rule.qty).map(([r, n]) => `${n} ${cubeEsc(r)}`).join(', ')}</p>` : '';
  cubeMain.innerHTML = `<div id="cube-head"><h2>${cubeEsc(cube.name)}</h2>
    <button id="rename-btn">Rename</button><button id="delete-btn">Delete</button></div>
    ${cube.description ? `<p>${cubeEsc(cube.description)}</p>` : ''}${rule}
    <div class="toolbar"><button id="buy-ck" ${cube.buy_list.length ? '' : 'disabled'}>Buy missing: Card Kingdom</button>
      <button id="buy-tcg" ${cube.buy_list.length ? '' : 'disabled'}>Buy missing: TCGplayer</button>
      <span class="muted">${cube.buy_list.reduce((n, b) => n + b.qty, 0)} to buy</span></div>
    <div id="tcg-parts" class="muted" hidden></div>
    <h2>Packs</h2>${packs || '<p class="muted">No packs.</p>'}
    <h2>List</h2>${cubeControls()}<div id="cube-cards"></div>`;
  document.getElementById('rename-btn').addEventListener('click', openRename);
  document.getElementById('delete-btn').addEventListener('click', openDelete);
  wireCubeControls();
  wireCubeCards();
  renderCards();
  const buy = document.getElementById('buy-ck');
  buy.addEventListener('click', () => copyAndOpen(buildCKList(buyCards(cube)), 'https://www.cardkingdom.com/builder'));
  document.getElementById('buy-tcg').addEventListener('click', () => {
    const { urls, tooLong } = splitTCGMassEntry(buildTCGList(buyCards(cube)).split('\n'));
    renderTcgParts(document.getElementById('tcg-parts'), urls, tooLong);
    if (urls.length) window.open(urls[0], '_blank');
  });
}

// The buy list as one card per copy wanted, which is what the builders count.
function buyCards(cube) {
  return cube.buy_list.flatMap(b => Array.from({ length: b.qty }, () => ({ name: b.name, set_code: b.set_code })));
}

const cubeEl = id => document.getElementById(id);
const cubeModalOpen = (id, on) => cubeEl(id).classList.toggle('active', on);

function openRename() {
  cubeEl('rename-name').value = cubeDoc.name;
  cubeEl('rename-desc').value = cubeDoc.description || '';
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
      { name: cubeEl('rename-name').value, description: cubeEl('rename-desc').value.trim() });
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
