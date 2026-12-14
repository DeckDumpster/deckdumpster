// /cubes/:id: the cube's header and completion, its cards in columns, images or a table,
// its packs and history, and editing as a mode.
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

// Under 700px the page has a layout of its own.
const cubePhone = window.matchMedia('(max-width: 699.98px)');

// ── What the page remembers, and what it filters by ──
const CUBE_VIEW_KEY = 'cubeView', CUBE_SORT_KEY = 'cubeSort', CUBE_GROUP_KEY = 'cubeGroup';
const CUBE_VIEWS = [['columns', 'Columns'], ['images', 'Images'], ['table', 'Table']];
const CUBE_SORTS = [['mv', 'Mana value'], ['name', 'Name'], ['price', 'Price'], ['rarity', 'Rarity']];
const CUBE_PIPS = ['W', 'U', 'B', 'R', 'G', 'M', 'C'];
const CUBE_STATUS_PILLS = {
  held: () => 'held', 'on-order': c => `${c.count.onOrder} on order`,
  'other-printing': () => 'other printing', missing: () => 'missing',
};
const CUBE_STATUS_CLASS = { held: 'st-held', 'on-order': 'st-order', 'other-printing': 'st-other', missing: 'st-missing' };

const cubeStored = (key, choices, otherwise) => {
  const value = localStorage.getItem(key);
  return choices.some(([v]) => v === value) ? value : otherwise;
};
const cubeUrlStatus = new URLSearchParams(location.search).get('status');
const cubeState = {
  view: cubeStored(CUBE_VIEW_KEY, CUBE_VIEWS, 'columns'),
  sort: cubeStored(CUBE_SORT_KEY, CUBE_SORTS, 'mv'),
  group: cubeStored(CUBE_GROUP_KEY, CARD_GROUP_KEYS, null),
  status: LINE_STATUSES.some(([v]) => v === cubeUrlStatus) ? cubeUrlStatus : 'all',
  text: '', pips: new Set(), basicsOpen: false, tab: 'cards', edit: false,
  editedFrom: null,  // the view Edit left for the table, to return to on Done
  tableSort: null,   // {key, reversed} once a table header is clicked
  section: null,     // the phone's columns show one section: the one last chosen
};
let cubeDoc = null;
let cubeLines = [], cubeExtras = [];
//: What each row or tile on screen shows, by the key it carries.
let cubeShown = new Map();
let cubeHover = null;
//: The phone's section chips as drawn, and the one showing: what a swipe steps through.
let cubeSectionKeys = [], cubeSectionShown = null;
let cubeModal = null, cubeModalKey = null;

// The group chosen, else by colour in columns and by type elsewhere.
const cubeDefaultGroup = () => (cubeState.view === 'columns' ? 'color' : 'type');
const cubeGroup = () => cubeState.group || cubeDefaultGroup();

/* ── Counting ──
   A line of qty q is filled by the q lowest copy ids among what the cube holds, held or
   on order; then by ordered copies nothing holds.  A held copy of another printing
   than the line's (or, with none, another set than the rule's) is counted apart. */
function cubeCount(line, rule) {
  const owned = new Set(line.held.map(c => c.copy_id));
  const filling = [...line.held, ...line.held_on_order]
    .sort((a, b) => a.copy_id - b.copy_id).slice(0, line.qty);
  const mine = filling.filter(c => owned.has(c.copy_id));
  const otherCopies = mine.filter(c => line.printing_id ? c.printing_id !== line.printing_id
    : !!(rule && rule.set_code) && c.set_code !== rule.set_code);
  const held = mine.length - otherCopies.length;
  const onOrder = filling.length - mine.length
    + Math.min(line.counts.on_order, line.qty - filling.length);
  return { held, other: otherCopies.length, onOrder,
           missing: line.qty - held - otherCopies.length - onOrder, otherCopies };
}
const cubeStatusOf = n => (n.missing ? 'missing' : n.onOrder ? 'on-order' : n.other ? 'other-printing' : 'held');

const cubePrintingName = c => `${c.set_code.toUpperCase()} #${c.collector_number}`;
const cubeHeldAs = c => `held as ${c.count.otherCopies.map(cubePrintingName).join(', ')}`;
const cubeFront = c => c.name.split(' // ')[0];

// Whether a card passes the search and the filters in `f` (the page's, or a sheet's).
function cubeMatches(c, f = cubeState) {
  const text = cubeState.text.toLowerCase();
  if (text && ![c.name, c.type_line, c.oracle_text].some(v => (v || '').toLowerCase().includes(text))) return false;
  if (f.pips.size) {
    if (!f.pips.has(cardColorClass(c))) return false;
  }
  return f.status === 'all' || c.lineStatus === f.status;
}

function cubeSorted(cards) {
  const sort = cubeState.view === 'table' && cubeState.tableSort;
  if (!sort) return [...cards].sort(CARD_COMPARE[cubeState.sort]);
  const statusRank = c => LINE_STATUSES.findIndex(([v]) => v === c.lineStatus);
  const compare = {
    qty: (a, b) => a.qty - b.qty || cardByName(a, b), name: cardByName, cost: CARD_COMPARE.mv,
    type: CARD_COMPARE.type, rarity: CARD_COMPARE.rarity, price: CARD_COMPARE.price,
    status: (a, b) => statusRank(a) - statusRank(b) || cardByName(a, b),
  }[sort.key];
  const sorted = [...cards].sort(compare);
  return sort.reversed ? sorted.reverse() : sorted;
}

// The cards on screen under those filters: extras only under every status.
const cubeFiltered = f => ({
  lines: cubeLines.filter(c => cubeMatches(c, f)),
  extras: f.status === 'all' ? cubeExtras.filter(c => cubeMatches(c, f)) : [],
});

// ── Rows, tiles and sections ──
const cubeTakeButton = l => (l.counts.short > 0 && l.free.length
  ? `<button class="take" data-copy-id="${copyToTake(l).copy_id}">Take</button>` : '');
const cubeReleaseButton = c => `<button class="release" data-copy-id="${c.copy_id}">Release</button>`;

// − qty + sets the quantity (− at 1 cuts the line).
function cubeQtyControls(l) {
  return `<span class="qty-controls" data-oracle-id="${cubeEsc(l.oracle_id)}">
    <button class="qty-btn qty-minus" title="One fewer" aria-label="One fewer ${cubeEsc(l.name)}">&minus;</button>
    <span class="qty-count">${l.qty}</span>
    <button class="qty-btn qty-plus" title="One more" aria-label="One more ${cubeEsc(l.name)}">&plus;</button></span>`;
}
const cubePreferred = l => (l.printing_id ? cubePrintingName(l) : 'No preference');
const cubePrintingButton = l => `<button class="printing-btn" data-oracle-id="${cubeEsc(l.oracle_id)}">${cubeEsc(cubePreferred(l))} &#9662;</button>`;
const cubeCutButton = (l, label) => `<button class="cut-btn" data-oracle-id="${cubeEsc(l.oracle_id)}" title="Cut" aria-label="Cut ${cubeEsc(l.name)}">${label}</button>`;

function cubeAttrs(c) {
  cubeShown.set(c.key, c);
  return `data-key="${c.key}" data-oracle-id="${cubeEsc(c.oracle_id)}" data-image-uri="${cubeEsc(c.image_uri || '')}" data-card-name="${cubeEsc(c.name)}"`;
}
const cubeRowClass = c => (c.extra ? 'extra' : 'line');
const cubeNameClass = c => (c.extra ? '' : CUBE_STATUS_CLASS[c.lineStatus]);
const cubeNameTitle = c => (c.lineStatus === 'other-printing' ? cubeHeldAs(c) : c.name);
// On a phone a tap anywhere on the card opens its sheet, which holds the card page's link.
const cubeNameHtml = (c, name) => (c.set_code && !cubePhone.matches
  ? `<a href="/card/${cubeEsc(c.set_code)}/${cubeEsc(c.collector_number)}">${cubeEsc(name)}</a>` : cubeEsc(name));

function cubeColumnRow(c) {
  return cardColumnRowHtml({
    rowClass: cubeRowClass(c), attrs: cubeAttrs(c), qty: c.qty, manaCost: (c.mana_cost || '').split(' // ')[0],
    nameHtml: cubeNameHtml(c, cubeFront(c)), nameClass: cubeNameClass(c), title: cubeNameTitle(c),
  });
}

const cubeCopies = cards => cards.reduce((n, c) => n + c.qty, 0);
const cubeBasicsToggle = basics => basicsToggleHtml(cubeCopies(basics), cubeState.basicsOpen);

function cubeColumnsView(target, lines, basics, extras) {
  const by = cubeGroup();
  const sections = cardSections(lines, by);
  const landKey = { color: 'L', type: 'Lands' }[by];
  // The basics are one collapsed row, inside Lands where the columns have one.
  const basicsHtml = basics.length
    ? `<div class="basics">${cubeBasicsToggle(basics)}${cubeState.basicsOpen ? basics.map(cubeColumnRow).join('') : ''}</div>` : '';
  if (basics.length && landKey && !sections.some(s => s.key === landKey)) {
    sections.push({ key: landKey, label: 'Lands', cards: [] });
  }
  const columns = sections.map(s => ({
    key: s.key, label: s.label,
    count: s.cards.length + (s.key === landKey ? basics.length : 0),
    groups: by === 'type' ? [{ cards: s.cards }]
      : cardSections(s.cards, 'type').map(g => ({ label: g.label, cards: g.cards })),
    extraHtml: s.key === landKey ? basicsHtml : '',
  }));
  if (cubePhone.matches) return cubeOneColumn(target, columns, landKey ? '' : basicsHtml, basics, extras);
  target.innerHTML = cardColumnsHtml(columns, cubeColumnRow) + (landKey ? '' : basicsHtml)
    + cubeExtrasSection(extras, `<div class="extras-rows">${extras.map(cubeColumnRow).join('')}</div>`);
}

// The phone's columns: a chip per section and one section under them.  What the desktop
// puts below its columns (basics outside Lands, cards not on the list) is a section too.
function cubeOneColumn(target, columns, looseBasics, basics, extras) {
  if (looseBasics) columns.push({ key: 'basics', label: 'Basics', count: basics.length, groups: [], extraHtml: looseBasics });
  if (extras.length) columns.push({ key: 'extra', label: 'Not on list', count: extras.length, groups: [{ cards: extras }] });
  const current = columns.find(c => c.key === cubeState.section) || columns[0];
  cubeSectionKeys = columns.map(c => c.key);
  cubeSectionShown = current.key;
  target.innerHTML = sectionChipsHtml(columns, current.key)
    + `<div class="card-columns one-column">${cardColumnHtml(current, cubeColumnRow, { head: false })}</div>`;
}

function cubeShowSection(key) {
  cubeState.section = key;
  renderCards();
}

function cubeStepSection(step) {
  if (!cubePhone.matches || cubeState.view !== 'columns') return;
  const next = cubeSectionKeys[cubeSectionKeys.indexOf(cubeSectionShown) + step];
  if (next !== undefined) cubeShowSection(next);
}

function cubeExtrasSection(extras, body) {
  return extras.length ? `<h3 class="cube-section">Held, not on the list</h3>${body}` : '';
}

const cubeGridColumns = () => (cubePhone.matches ? 3 : window.innerWidth >= 1200 ? 8 : window.innerWidth >= 900 ? 6
  : window.innerWidth >= 600 ? 4 : 3);

function cubeImagesView(target, lines, basics, extras) {
  const grids = [];
  const grid = cards => {
    grids.push(cards);
    return `<div class="deck-grid" data-grid="${grids.length - 1}"></div>`;
  };
  const header = (label, n) => `<div class="type-group-header">${cubeEsc(label)} <span class="group-count">(${n})</span></div>`;
  let html = cardSections(lines, cubeGroup()).map(s =>
    `<div class="type-group" data-group="${cubeEsc(s.label)}">${header(s.label, s.cards.length)}${grid(s.cards)}</div>`).join('');
  if (basics.length) {
    html += `<div class="type-group basics">${cubeBasicsToggle(basics)}${cubeState.basicsOpen ? grid(basics) : ''}</div>`;
  }
  if (extras.length) html += cubeExtrasSection(extras, grid(extras));
  target.innerHTML = html;
  for (const el of target.querySelectorAll('[data-grid]')) {
    const tiles = grids[el.dataset.grid];
    renderCardGrid(el, tiles, cubeGridColumns(), {
      badgesHtml: c => `<span class="qty-chip">${c.qty}×</span>${c.extra || c.lineStatus === 'held' ? ''
        : `<span class="status-chip ${cubeNameClass(c)}">${CUBE_STATUS_PILLS[c.lineStatus](c)}</span>`}`,
    });
    [...el.children].forEach((tile, i) => {
      const c = tiles[i];
      cubeShown.set(c.key, c);
      Object.assign(tile.dataset, { key: c.key, oracleId: c.oracle_id, imageUri: c.image_uri || '', cardName: c.name });
      tile.classList.add(cubeRowClass(c));
    });
  }
}

// A phone's table is Qty, Name, Cost and Status; the rest, and all editing, is in the sheet.
const CUBE_PHONE_COLUMNS = ['qty', 'name', 'cost', 'status'];

function cubeTableColumns() {
  const edit = cubeState.edit && !cubePhone.matches;
  const columns = [
    { key: 'qty', label: 'Qty', cell: c => (edit && !c.extra ? cubeQtyControls(c) : c.qty) },
    { key: 'name', label: 'Name', cell: c => `<span class="${cubeNameClass(c)}" title="${cubeEsc(cubeNameTitle(c))}">${cubeNameHtml(c, c.name)}</span>` },
    { key: 'cost', label: 'Cost', cell: c => renderCellContent('mana', c, { manaHtml: renderMana(c.mana_cost) }) },
    { key: 'type', label: 'Type', cell: c => renderCellContent('type', c) },
    { key: 'rarity', label: 'Rarity', cell: c => cubeEsc(c.rarity || '') },
    { key: 'status', label: 'Status', cell: c => (c.extra ? '' : `<span class="pill ${cubeNameClass(c)}">${CUBE_STATUS_PILLS[c.lineStatus](c)}</span>`) },
    { key: 'price', label: 'Price', cell: c => (c.price == null ? '' : formatPrice(c.price)) },
  ];
  if (edit) {
    columns.push({ key: 'printing', label: '', cell: c => (c.extra ? '' : cubePrintingButton(c)) },
                 { key: 'cut', label: '', cell: c => (c.extra ? '' : cubeCutButton(c, '&#10005;')) });
  }
  return cubePhone.matches ? columns.filter(c => CUBE_PHONE_COLUMNS.includes(c.key)) : columns;
}

function cubeTableView(target, lines, basics, extras) {
  const sections = cardSections(lines, cubeGroup()).map(s => ({ label: s.label, cards: s.cards }));
  if (basics.length) {
    sections.push({ headerHtml: cubeBasicsToggle(basics), cards: cubeState.basicsOpen ? basics : [] });
  }
  if (extras.length) sections.push({ label: 'Held, not on the list', cards: extras });
  // Price's own order runs from the highest, so its arrow points the other way.
  const sort = cubeState.tableSort;
  target.innerHTML = renderCardTableHtml(cubeTableColumns(), sections, {
    sort: sort && { key: sort.key, descending: sort.reversed !== (sort.key === 'price') }, rowClass: cubeRowClass, rowAttrs: cubeAttrs,
  });
}

function renderCards() {
  if (cubeHover) cubeHover.hide();
  cubeShown = new Map();
  const found = cubeFiltered(cubeState);
  const lines = cubeSorted(found.lines), extras = cubeSorted(found.extras);
  const target = cubeEl('cube-cards');
  target.dataset.view = cubeState.view;
  if (!lines.length && !extras.length) {
    target.innerHTML = cubeLines.length || cubeExtras.length
      ? emptyState('No matching cards yet.', {label: 'Clear filters', onclick: 'clearCubeFilters()'})
      : emptyState('No cards yet.', {label: 'Add a card', onclick: 'cubeAddFirstCard()'});
    return;
  }
  const view = { columns: cubeColumnsView, images: cubeImagesView, table: cubeTableView }[cubeState.view];
  view(target, lines.filter(l => !isBasicLand(l)), lines.filter(isBasicLand), extras);
}

// ── The toolbar ──
function cubeStatusSegments() {
  const count = v => cubeLines.filter(l => l.lineStatus === v).length;
  return [{ value: 'all', label: 'All', count: cubeLines.length, href: location.pathname },
    ...LINE_STATUSES.filter(([v]) => v !== 'held').map(([v, label]) => ({
      value: v, label, count: count(v), href: `${location.pathname}?status=${v}`, disabled: !count(v),
    }))];
}

const cubeViewLabel = () => `${CUBE_VIEWS.find(([v]) => v === cubeState.view)[1]} &#9662;`;

// The desktop's labelled controls, and the phone's two buttons; each width shows its own.
function cubeToolbarHtml() {
  return `<div id="cube-toolbar">
    ${toolSearchHtml('cube-search', 'Search this cube', cubeState.text)}
    ${toolSegmentsHtml('cube-status', 'Status', cubeStatusSegments(), cubeState.status)}
    ${toolPipsHtml('cube-pips', 'Colour', CUBE_PIPS, cubeState.pips)}
    ${toolSelectHtml('group', 'Group', CARD_GROUP_KEYS, cubeGroup())}
    ${toolSelectHtml('sort', 'Sort', CUBE_SORTS, cubeState.sort)}
    ${toolSegmentsHtml('cube-view', 'View', CUBE_VIEWS.map(([value, label]) => ({ value, label })), cubeState.view)}
    <button type="button" class="action-btn on-phone" id="filters-btn">Filters</button>
    <div class="on-phone">${menuHtml('phone-view', cubeViewLabel(), CUBE_VIEWS.map(([v, label]) => ({ id: `phone-view-${v}`, label })))}</div>
  </div>`;
}

// Show what the state holds in the controls, without redrawing the field being typed in.
function syncToolbar() {
  cubeEl('cube-search').value = cubeState.text;
  cubeEl('cube-search').placeholder = cubePhone.matches ? 'Search this cube' : '';
  cubeEl('phone-view-btn').innerHTML = cubeViewLabel();
  cubeEl('sort').value = cubeState.sort;
  for (const [id, value] of [['cube-status', cubeState.status], ['cube-view', cubeState.view]]) {
    cubeEl(id).querySelectorAll('[data-value]').forEach(el => el.classList.toggle('active', el.dataset.value === value));
  }
  cubeEl('cube-pips').querySelectorAll('.pip').forEach(p => p.setAttribute('aria-pressed', cubeState.pips.has(p.dataset.value)));
  cubeEl('group').value = cubeGroup();
}

function cubeRedraw() {
  syncToolbar();
  renderCards();
}

function cubeSetStatus(status) {
  cubeState.status = status;
  history.replaceState(null, '', status === 'all' ? location.pathname : `${location.pathname}?status=${status}`);
  cubeRedraw();
}

function clearCubeFilters() {
  cubeState.text = '';
  cubeState.pips.clear();
  cubeSetStatus('all');
}

function cubeSetView(view) {
  cubeState.view = view;
  cubeState.editedFrom = null;
  localStorage.setItem(CUBE_VIEW_KEY, view);
  cubeRedraw();
}

function cubeSetSort(sort) {
  cubeState.sort = sort;
  cubeState.tableSort = null;
  localStorage.setItem(CUBE_SORT_KEY, sort);
}

// The view's own group is remembered as no choice, so it follows the view.
function cubeSetGroup(group) {
  cubeState.group = group === cubeDefaultGroup() ? null : group;
  if (cubeState.group) localStorage.setItem(CUBE_GROUP_KEY, group);
  else localStorage.removeItem(CUBE_GROUP_KEY);
}

function cubeOpenFilters() {
  const pip = v => `<span class="pip pip-${v.toLowerCase()}">${v}</span>`;
  // A table sorted by its header is in none of the sheet's sorts, so none is pressed and
  // Show keeps the header's order until a sort chip or Reset chooses one.
  const headerSorted = cubeState.view === 'table' && !!cubeState.tableSort;
  openFilterSheet({
    groups: [
      { key: 'status', label: 'Status', options: cubeStatusSegments() },
      { key: 'pips', label: 'Colour', options: CUBE_PIPS.map(v => ({ value: v, label: v, html: pip(v) })) },
      { key: 'group', label: 'Group by', options: CARD_GROUP_KEYS.map(([value, label]) => ({ value, label })) },
      { key: 'sort', label: 'Sort by', options: CUBE_SORTS.map(([value, label]) => ({ value, label })) },
    ],
    selected: { status: cubeState.status, pips: cubeState.pips, group: cubeGroup(), sort: headerSorted ? null : cubeState.sort },
    defaults: { status: 'all', pips: new Set(), group: cubeDefaultGroup(), sort: 'mv' },
    count: choice => {
      const found = cubeFiltered(choice);
      return found.lines.length + found.extras.length;
    },
    apply: choice => {
      cubeState.pips = choice.pips;
      if (choice.group !== cubeGroup()) cubeSetGroup(choice.group);
      if (choice.sort) cubeSetSort(choice.sort);
      cubeSetStatus(choice.status);
    },
  });
}

function wireCubeToolbar() {
  cubeEl('filters-btn').addEventListener('click', cubeOpenFilters);
  for (const [view] of CUBE_VIEWS) cubeEl(`phone-view-${view}`).addEventListener('click', () => cubeSetView(view));
  cubeEl('cube-search').addEventListener('input', e => { cubeState.text = e.target.value; renderCards(); });
  cubeEl('cube-status').addEventListener('click', e => {
    const segment = e.target.closest('[data-value]');
    if (!segment) return;
    e.preventDefault();
    if (segment.getAttribute('aria-disabled') !== 'true') cubeSetStatus(segment.dataset.value);
  });
  cubeEl('cube-pips').addEventListener('click', e => {
    const pip = e.target.closest('.pip');
    if (!pip) return;
    const value = pip.dataset.value;
    if (!cubeState.pips.delete(value)) cubeState.pips.add(value);
    cubeRedraw();
  });
  cubeEl('group').addEventListener('change', e => {
    cubeState.group = e.target.value;
    localStorage.setItem(CUBE_GROUP_KEY, e.target.value);
    renderCards();
  });
  cubeEl('sort').addEventListener('change', e => {
    cubeSetSort(e.target.value);
    renderCards();
  });
  cubeEl('cube-view').addEventListener('click', e => {
    const view = e.target.closest('[data-value]');
    if (view) cubeSetView(view.dataset.value);
  });
}

// ── Editing is a mode: the add field, and the table's steppers, printing and cut ──
// Columns have no room for edit controls on a desktop, so editing shows the table there;
// on a phone the controls are in the card sheet and the view stays.
function cubeFitEditView() {
  if (cubeState.editedFrom && (!cubeState.edit || cubePhone.matches)) {
    cubeState.view = cubeState.editedFrom;
    cubeState.editedFrom = null;
  }
  if (cubeState.edit && cubeState.view === 'columns' && !cubePhone.matches) {
    cubeState.editedFrom = 'columns';
    cubeState.view = 'table';
  }
}

function cubeSetEdit(on) {
  cubeState.edit = on;
  cubeFitEditView();
  renderCube(cubeDoc);
}

// Turning a phone changes which layout applies; only the cards are redrawn, so an open
// dialog keeps what was typed in it.
cubePhone.addEventListener('change', () => {
  if (!cubeDoc) return;
  cubeFitEditView();
  cubeRedraw();
});

function cubeAddFirstCard() {
  if (!cubeState.edit) cubeSetEdit(true);
  cubeEl('add-card').focus();
}

// A click on a card's own controls, in the list or in the modal.  True when it was one.
function cubeCardAction(e) {
  const qty = e.target.closest('.qty-btn');
  if (qty) {
    const line = cubeLine(qty.closest('.qty-controls').dataset.oracleId);
    const next = line.qty + (qty.classList.contains('qty-plus') ? 1 : -1);
    cubeSend('PUT', cubeLineUrl(line.oracle_id),
             next > 0 ? { qty: next, printing_id: line.printing_id } : { qty: 0 }, cubeEditError());
    return true;
  }
  const cut = e.target.closest('.cut-btn');
  if (cut) {
    cubeSend('PUT', cubeLineUrl(cut.dataset.oracleId), { qty: 0 }, cubeEditError());
    return true;
  }
  const printing = e.target.closest('.printing-btn');
  if (printing) {
    cubeOfferPrintings(cubeLine(printing.dataset.oracleId));
    return true;
  }
  const take = e.target.closest('.take');
  if (take) { act('hold', take); return true; }
  const release = e.target.closest('.release');
  if (release) { act('release', release); return true; }
  return false;
}

// What the card modal says about a line beyond the card.
function cubeModalInfo(c) {
  const row = (label, value) => `<div class="modal-row"><span class="label">${label}</span><span class="value">${value}</span></div>`;
  let status = 'Held, not on the list';
  if (!c.extra) {
    const n = c.count;
    status = [[n.held, 'held'], [n.other, `in another printing (${cubeEsc(cubeHeldAs(c))})`],
              [n.onOrder, 'on order'], [n.missing, 'missing']]
      .filter(([count]) => count > 0).map(([count, what]) => `${count} of ${c.qty} ${what}`).join(', ');
  }
  return `<div class="modal-section cube-modal-info">
    <span class="modal-section-title">In this cube</span>
    ${c.extra ? '' : row('Quantity', c.qty)}
    <div class="modal-row"><span class="label">Status</span><span class="value cube-modal-status">${status}</span></div>
    ${c.extra ? '' : row('Printing', cubeEsc(cubePreferred(c)))}
    ${row('Price', c.price == null ? '—' : formatPrice(c.price))}
  </div>`;
}

function cubeModalActions(c) {
  const edit = cubeState.edit && !c.extra
    ? cubeQtyControls(c) + cubePrintingButton(c) + cubeCutButton(c, 'Cut') : '';
  const html = (c.extra ? cubeReleaseButton(c) : cubeTakeButton(c)) + edit;
  return html ? `<div class="cube-modal-actions card-row">${html}</div>` : '';
}

function cubeShowModal(c) {
  if (!cubeModal) {
    cubeModal = createCardModal();
    cubeModal.details.addEventListener('click', cubeCardAction);
  }
  cubeModalKey = c.key;
  cubeModal.show({ ...c, tcg_price: c.price }, {
    renderInfo: cubeModalInfo, renderSections: cubeModalActions, pageLinkLabel: 'Card page',
  });
}

// An open modal follows the cube as re-read; a card that left it closes.
function cubeRefreshModal() {
  if (!cubeModal || !cubeModal.overlay.classList.contains('active')) return;
  const card = [...cubeLines, ...cubeExtras].find(c => c.key === cubeModalKey);
  if (card) cubeShowModal(card);
  else cubeModal.hide();
}

function wireCubeCards() {
  const cards = cubeEl('cube-cards');
  cards.addEventListener('click', e => {
    if (cubeCardAction(e)) return;
    const chip = e.target.closest('[data-section]');
    if (chip) return cubeShowSection(chip.dataset.section);
    if (e.target.closest('.basics-toggle')) {
      cubeState.basicsOpen = !cubeState.basicsOpen;
      return renderCards();
    }
    const th = e.target.closest('th[data-sort]');
    if (th) {
      const sort = cubeState.tableSort;
      cubeState.tableSort = { key: th.dataset.sort, reversed: !!sort && sort.key === th.dataset.sort && !sort.reversed };
      return renderCards();
    }
    if (e.target.closest('a')) return;
    const el = e.target.closest('[data-key]');
    if (el) cubeShowModal(cubeShown.get(el.dataset.key));
  });
  cubeHover = attachHoverImage(cards, '.col-row');
  attachSwipe(cards, '.card-columns', cubeStepSection);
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
  const cancel = document.querySelector('#add-copy-modal [data-close]');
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
    // The dialog stays up until the cube has taken the copy, so closing means done.
    toggleAddCopyForm(form, printing, { onAdded: async (result, body) => {
      box.onclick = null;  // a second printing picked now would make a second copy
      box.innerHTML = '<div class="loading-state"><span class="spinner"></span> Adding to the cube...</div>';
      cancel.disabled = true;
      try {
        await cubeHoldAdded(oracleId, result.ids, body.qty);
      } finally {  // a failed re-read must not leave the person shut in the dialog
        cancel.disabled = false;
        cubeEl('add-copy-modal').classList.remove('active');
      }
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
  cardEntry(document.getElementById('add-card'), {
    listId: 'add-card-list',
    search: async text => {
      const q = text.trim();
      if (q.length < 2) return [];
      const found = await cubeApi(`/api/cards/search?q=${encodeURIComponent(q)}`);
      return found.map(c => ({
        key: c.oracle_id, label: c.name, image: c.image_uri,
        set: `${c.set_code.toUpperCase()} #${c.collector_number}`, owned: c.owned,
        actions: [{id: 'add-line', label: 'Add to list'}, {id: 'add-copy', label: 'Add a copy'}],
      }));
    },
    onPick: (row, action) => {
      if (action === 'add-copy') return cubeAddCopy(row.key, row.label);
      const line = cubeLine(row.key);
      cubeSend('PUT', cubeLineUrl(row.key),
               { qty: line ? line.qty + 1 : 1, printing_id: line ? line.printing_id : null },
               cubeEditError());
    },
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

// ── The change log: newest first ──
function cubeChangeLog(changes) {
  const num = (a, b) => `${a == null ? '—' : a} → ${b == null ? '—' : b}`;
  const kind = c => (c.qty_before == null ? 'added' : c.qty_after == null ? 'cut' : 'changed');
  const entries = [...changes].sort((a, b) => b.id - a.id).map(c => `<li class="change-entry ${kind(c)}">
      <b>${kind(c)}</b> ${cubeEsc(c.name == null ? c.oracle_id : c.name)}
      <span>qty ${num(c.qty_before, c.qty_after)}</span>
      <span>printing ${cubeEsc(c.printing_before == null ? '—' : c.printing_before)} → ${cubeEsc(c.printing_after == null ? '—' : c.printing_after)}</span>
      <span class="muted">${cubeEsc(String(c.changed_at).slice(0, 10))}</span></li>`).join('');
  return entries ? `<ul id="change-log">${entries}</ul>` : emptyState('No changes yet.');
}

// ── The header ──
const CUBE_NUMBER_WORDS = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'];
const CUBE_FILLER_WORDS = ['a', 'an', 'and', 'the', 'of', 'each', 'every', 'per', 'card', 'cards', 'cube', 'set', 'copy', 'copies'];

const cubeWords = text => (text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || [])
  .map(w => (CUBE_NUMBER_WORDS.includes(w) ? String(CUBE_NUMBER_WORDS.indexOf(w) + 1) : w));

// Whether the description says something the fact line does not.
function cubeDescriptionAdds(description, fact, rule) {
  const filler = new Set([...CUBE_FILLER_WORDS,
    ...(rule ? cubeWords(`${rule.set_name} ${rule.set_code}`) : [])]);
  const said = new Set(cubeWords(fact));
  return cubeWords(description).some(w => !filler.has(w) && !said.has(w));
}

// "2 per common and uncommon, 1 per rare and mythic": neighbours sharing a quantity.
function cubeQtyPhrase(qty) {
  const groups = [];
  for (const rarity of CUBE_RARITY_NAMES.filter(r => qty[r] > 0)) {
    const last = groups[groups.length - 1];
    if (last && last.n === qty[rarity]) last.names.push(rarity);
    else groups.push({ n: qty[rarity], names: [rarity] });
  }
  const join = names => (names.length < 2 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`);
  return groups.map(g => `${g.n} per ${join(g.names)}`).join(', ');
}

// A phone's fact line: the rule as its set and its four quantities.
function cubeShortFactHtml(cube) {
  const rule = cube.source_rule;
  const parts = rule ? ['Set cube', cubeEsc(rule.set_code.toUpperCase()), CUBE_RARITY_NAMES.map(r => rule.qty[r]).join('/')]
    : ['Cube'];
  parts.push(`${cube.lines.length} cards`, formatPrice(cube.total_value));
  return parts.join(' · ');
}

// The fact line as parts of markup, joined by the dot.
function cubeFactHtml(cube) {
  const rule = cube.source_rule;
  const parts = rule
    ? ['Set cube', `${cubeEsc(rule.set_name)} (${cubeEsc(rule.set_code.toUpperCase())})`,
       `${cubeQtyPhrase(rule.qty)}${rule.no_basics ? ', no basics' : ''}`]
    : ['Cube'];
  parts.push(`${cube.lines.length} cards`, `${cubeCopies(cube.lines)} copies`,
             `<span class="total-value">${formatPrice(cube.total_value)}</span>`);
  if (cube.storage_location) parts.push(`<span id="cube-location">Kept in ${cubeEsc(cube.storage_location)}</span>`);
  return parts.join(' · ');
}

function cubeHeaderHtml(cube) {
  const sum = key => cubeLines.reduce((n, l) => n + l.count[key], 0);
  const buying = cube.buy_list.reduce((n, b) => n + b.qty, 0);
  const fact = document.createElement('p');
  fact.innerHTML = cubeFactHtml(cube);
  const description = cube.description && cubeDescriptionAdds(cube.description, fact.textContent, cube.source_rule)
    ? `<p class="cube-desc">${cubeEsc(cube.description)}</p>` : '';
  const buy = buying ? menuHtml('buy', `Buy ${buying}<span class="on-wide"> missing &#9662;</span>`, [
    { id: 'buy-tcg', label: 'TCGplayer', hint: 'Mass Entry' },
    { id: 'buy-ck', label: 'Card Kingdom', hint: 'Deck Builder paste' },
    { id: 'buy-copy', label: 'Copy list' }], 'primary') : '';
  return `<div class="cube-head" id="cube-head">
    <div class="cube-title">
      <h2>${cubeEsc(cube.name)}</h2>
      <p class="cube-fact"><span class="on-wide">${fact.innerHTML}</span><span class="on-phone">${cubeShortFactHtml(cube)}</span></p>${description}
      ${completionHtml([
        { key: 'held', label: 'held', count: sum('held') },
        { key: 'other', label: 'held in another printing', count: sum('other') },
        { key: 'order', label: 'on order', count: sum('onOrder') },
        { key: 'missing', label: 'missing', count: sum('missing') }])}
    </div>
    <div class="cube-actions">
      ${buy}
      <button type="button" class="action-btn" id="edit-btn">${cubeState.edit ? 'Done' : 'Edit'}</button>
      ${menuHtml('more', '&#8943;', [
        { id: 'rename-btn', label: 'Rename…' },
        { id: 'paste-btn', label: 'Replace list from paste…' },
        { id: 'build-btn', label: 'Rebuild list from rule…' },
        { id: 'add-pack-btn', label: 'Add a pack…' },
        { id: 'history-btn', label: 'Change history' },
        null,
        { id: 'delete-btn', label: 'Delete cube…', danger: true }])}
    </div>
  </div>`;
}

function cubePacksHtml(packs) {
  return packs.map(p => `<div class="card-row pack-tile" data-deck-id="${p.id}">
      <span class="card-name"><a href="/decks/${p.id}">${cubeEsc(p.name)}</a></span>
      <span class="mana-icons">${renderMana(p.color_identity.map(c => `{${c}}`).join(''))}</span>
      <span class="muted">${p.card_count} cards</span>
      <button class="secondary remove-pack" data-deck-id="${p.id}">Remove</button></div>`).join('');
}

function cubeShowTab(tab) {
  cubeState.tab = tab;
  cubeMain.querySelector('.cube-page').dataset.tab = tab;
  cubeMain.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === tab));
  cubeMain.querySelectorAll('[data-panel]').forEach(p => { p.hidden = p.dataset.panel !== tab; });
}

function renderCube(cube) {
  if (cubeHover) cubeHover.hide();  // the rows it floats over are about to go
  cubeDoc = cube;
  cubeLines = cube.lines.map(l => {
    const count = cubeCount(l, cube.source_rule);
    return { ...l, key: 'l:' + l.oracle_id, extra: false, count, lineStatus: cubeStatusOf(count) };
  });
  cubeExtras = cube.not_on_list.map(c => ({ ...c, key: 'e:' + c.copy_id, extra: true, qty: 1, lineStatus: null }));
  const hasPacks = cube.packs.length > 0;
  if (cubeState.tab === 'packs' && !hasPacks) cubeState.tab = 'cards';
  const tabs = [['cards', `Cards ${cube.lines.length}`],
                ...(hasPacks ? [['packs', `Packs ${cube.packs.length}`]] : []), ['history', 'History']];
  cubeMain.innerHTML = `<div class="cube-page${hasPacks ? ' has-packs' : ''}">
    ${cubeHeaderHtml(cube)}
    <div id="tcg-parts" class="muted" hidden></div>
    ${tabsHtml(tabs, cubeState.tab)}
    <div id="edit-error" class="error"></div>
    <section data-panel="cards">
      ${cubeToolbarHtml()}
      ${cubeState.edit ? `<div id="edit-bar"><input id="add-card" type="text" class="tool-input" placeholder="Add a card to the list…" autocomplete="off">
        <span class="muted">Changes save as you go.</span></div>` : ''}
      <div id="cube-cards"></div>
    </section>
    ${hasPacks ? `<section data-panel="packs"><div id="pack-panel-error" class="error"></div>${cubePacksHtml(cube.packs)}</section>` : ''}
    <section data-panel="history">${cubeChangeLog(cube.changes)}</section>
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
      <div class="form-actions"><button id="build-submit">Build</button><button id="build-cancel" class="secondary">Cancel</button></div>`)}
  ${cubeEditModal('add-pack-modal', 'Add a pack', `
      <div class="form-group"><label for="new-pack-name">New pack</label><input id="new-pack-name" type="text" placeholder="New pack name"></div>
      <div class="form-actions"><button id="new-pack">New pack</button><button id="add-decks" class="secondary">Add decks</button></div>
      <div id="add-decks-panel" hidden><div id="add-decks-list"></div>
        <button id="add-decks-confirm">Add chosen</button></div>
      <div id="pack-error" class="error"></div>
      <div class="form-actions"><button id="add-pack-cancel" class="secondary">Cancel</button></div>`)}`;
  cubeShowTab(cubeState.tab);
  cubeMain.querySelector('.tab-row').addEventListener('click', e => {
    const tab = e.target.closest('[data-tab]');
    if (tab) cubeShowTab(tab.dataset.tab);
  });
  cubeEl('edit-btn').addEventListener('click', () => cubeSetEdit(!cubeState.edit));
  cubeEl('history-btn').addEventListener('click', () => cubeShowTab('history'));
  if (cubeState.edit) wireCubeAdd();
  wireCubePaste();
  wireCubeBuild(cube);
  wireCubeBuy(cube);
  cubeEl('rename-btn').addEventListener('click', openRename);
  cubeEl('delete-btn').addEventListener('click', openDelete);
  wireCubeToolbar();
  wireCubeCards();
  wirePacks();
  cubeRedraw();
  cubeRefreshModal();
}

function wireCubeBuy(cube) {
  if (!cube.buy_list.length) return;
  const tcgList = () => buildTCGList(buyCards(cube));
  cubeEl('buy-ck').addEventListener('click', () => copyAndOpen(buildCKList(buyCards(cube)), 'https://www.cardkingdom.com/builder'));
  cubeEl('buy-tcg').addEventListener('click', () => {
    const { urls, tooLong } = splitTCGMassEntry(tcgList().split('\n'));
    renderTcgParts(cubeEl('tcg-parts'), urls, tooLong);
    if (urls.length) window.open(urls[0], '_blank');
  });
  cubeEl('buy-copy').addEventListener('click', () => navigator.clipboard.writeText(tcgList()));
}

async function packAction(fn, errorId = 'pack-error') {
  cubeEl(errorId).textContent = '';
  try { await fn(); } catch (e) { cubeEl(errorId).textContent = e.message; }
}

function wirePacks() {
  const base = `/api/cubes/${cubeMatch[1]}`;
  cubeEl('add-pack-btn').addEventListener('click', () => cubeModalOpen('add-pack-modal', true));
  cubeEl('add-pack-cancel').addEventListener('click', () => cubeModalOpen('add-pack-modal', false));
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
  }, 'pack-panel-error')));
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
