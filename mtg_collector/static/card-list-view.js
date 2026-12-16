/* card-list-view.js — what the deck builder, the cube page and the binder page share of a card list:
   the type categories and their group header, the status filter and badges, the card
   grid with its column control, and the hover preview.  Depends on: shared.js (esc, getRarityColor). */

const CARD_GRID_COL_MIN = 2, CARD_GRID_COL_MAX = 10;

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

/* ── The status filter ──
   A card here carries counts {short, to_buy}: what its line still lacks, and how much
   of that no copy on order or free can fill.  `extra` is a held copy not on the list. */
const CARD_STATUSES = [['all', 'All'], ['short', 'Short'], ['to-buy', 'To buy'],
                       ['not-on-list', 'Not on list'], ['held', 'Held']];

function cardStatusSelectHtml(value) {
  return `<select id="filter-status">${CARD_STATUSES.map(([v, t]) =>
    `<option value="${v}" ${v === value ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
}

function cardStatusMatches(card, status, extra) {
  if (status === 'not-on-list') return extra;
  if (extra) return status === 'all';
  if (status === 'short') return card.counts.short > 0;
  if (status === 'to-buy') return card.counts.to_buy > 0;
  // Held is filled by owned copies: a line a cube is still waiting on is not.
  if (status === 'held') {
    return card.counts.held_on_order ? card.counts.held >= card.qty : card.counts.short === 0;
  }
  return true;
}

// What a line says about itself on one line.
const cardBadgeList = (card, extra) => extra ? ['1 not on list'] : [
  ...(card.counts.to_buy > 0 ? [`to buy ${card.counts.to_buy}`] : []),
  ...(card.counts.held_on_order > 0 ? [`on order ${card.counts.held_on_order}`] : []),
  ...(card.counts.short > 0 ? [`short ${card.counts.short}`] : [])];
const lineBadgesHtml = badges => badges.map(b => `<span class="line-badge">${esc(b)}</span>`).join('');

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
  // A binder's copies: page then slot, those with no position last.
  position: (a, b) => (a.page == null) - (b.page == null) || a.page - b.page || a.slot - b.slot
    || cardByName(a, b),
};

const CARD_GROUPS = [['type', 'Group: type'], ['set', 'Group: set']];

// The basic lands a list collapses; the same test CubeRepository.build_from_rule applies.
const isBasicLand = c => (c.type_line || '').startsWith('Basic') && (c.type_line || '').includes('Land');

function basicsToggleHtml(n, open) {
  return `<button class="basics-toggle" aria-expanded="${open}">Basic lands (${n})</button>`;
}

function typeGroupHeaderHtml(type, count) {
  return `<div class="type-group-header">${esc(type)} <span class="group-count">(${count})</span></div>`;
}

// The saved column count for a page, or a default that fits the screen.
function loadGridCols(storageKey) {
  return parseInt(localStorage.getItem(storageKey)) || (window.innerWidth < 600 ? 3 : 4);
}

function gridColControlHtml(cols, hidden) {
  return `<div class="col-controls" id="grid-size-wrap" style="${hidden ? 'display:none' : ''}">
    <button class="col-btn" id="col-minus">&minus;</button>
    <div class="col-count" id="col-count">${cols}</div>
    <button class="col-btn" id="col-plus">+</button>
  </div>`;
}

// Show the column count and disable the buttons at the ends of the range.
function showGridCols(cols) {
  const el = document.getElementById('col-count');
  if (el) el.textContent = cols;
  const minBtn = document.getElementById('col-minus');
  const maxBtn = document.getElementById('col-plus');
  if (minBtn) minBtn.disabled = cols <= CARD_GRID_COL_MIN;
  if (maxBtn) maxBtn.disabled = cols >= CARD_GRID_COL_MAX;
}

/* Fill `container` with a grid of card images, `cols` to a row.
   opts.qtyHtml(card): the quantity before the name; opts.badgesHtml(card): over the image;
   opts.extraHtml(card): under the name. */
function renderCardGrid(container, cards, cols, opts) {
  opts = opts || {};
  const gap = 8;
  container.style.display = 'flex';
  container.style.flexWrap = 'wrap';
  container.style.gap = gap + 'px';
  const cardWidthPct = `calc((100% - ${(cols - 1) * gap}px) / ${cols})`;
  container.innerHTML = cards.map((c, idx) => {
    const imgSrc = (c.image_uri || '').replace('/large/', '/normal/');
    const rarityColor = typeof getRarityColor === 'function' ? getRarityColor(c.rarity) : 'var(--border-color)';
    return `<div class="grid-card" data-idx="${idx}" style="width:${cardWidthPct}">
        <div class="grid-card-img" style="--rarity-color:${rarityColor}">
          ${imgSrc ? `<img src="${imgSrc}" loading="lazy" alt="${esc(c.name)}">` : ''}${opts.badgesHtml ? opts.badgesHtml(c) : ''}
        </div>
        <div class="grid-card-name">${opts.qtyHtml ? opts.qtyHtml(c) : ''}${esc(c.name)}</div>${opts.extraHtml ? opts.extraHtml(c) : ''}
      </div>`;
  }).join('');
}

/* ── The left-hand preview panel ── */
function cardPreviewHtml(imageUri, name) {
  const src = (imageUri || '').replace('/large/', '/normal/');
  return `<div class="card-preview">
    ${src ? `<img id="preview-img" src="${esc(src)}" alt="${esc(name)}">`
          : `<div class="preview-placeholder" id="preview-placeholder">${esc(name)}</div>`}
    <div class="preview-name" id="preview-name">${esc(name)}</div>
  </div>`;
}

/* Show the hovered row's card in `panel`, and the default (image, name) again when the
   pointer leaves `root`. A row names its card with data-image-uri and data-card-name. */
function attachCardPreview(panel, root, defaultImageUri, defaultName, rowSelector) {
  const defaultImg = (defaultImageUri || '').replace('/large/', '/normal/');
  function show(imgUrl, name) {
    const imgEl = panel.querySelector('#preview-img');
    const phEl = panel.querySelector('#preview-placeholder');
    if (imgUrl) {
      const src = imgUrl.replace('/large/', '/normal/');
      if (imgEl) imgEl.src = src;
      else if (phEl) {
        const img = document.createElement('img');
        img.id = 'preview-img';
        img.src = src;
        phEl.replaceWith(img);
      }
    }
    if (name) panel.querySelector('#preview-name').textContent = name;
  }
  root.addEventListener('mouseenter', e => {
    const row = e.target.closest(rowSelector);
    if (row) show(row.dataset.imageUri, row.dataset.cardName);
  }, true);
  root.addEventListener('mouseleave', () => {
    const imgEl = panel.querySelector('#preview-img');
    if (defaultImg && imgEl) imgEl.src = defaultImg;
    else if (!defaultImg && imgEl) {
      const ph = document.createElement('div');
      ph.className = 'preview-placeholder';
      ph.id = 'preview-placeholder';
      ph.textContent = defaultName;
      imgEl.replaceWith(ph);
    }
    panel.querySelector('#preview-name').textContent = defaultName;
  });
}

/* ── The list/grid toggle ── */
function viewToggleHtml(view) {
  return `<div class="view-toggle">
    <button class="view-btn ${view === 'list' ? 'active' : ''}" id="view-list-btn" title="List view">
      <svg width="16" height="16" viewBox="0 0 16 16"><rect x="1" y="2" width="14" height="2" rx="0.5" fill="currentColor"/><rect x="1" y="7" width="14" height="2" rx="0.5" fill="currentColor"/><rect x="1" y="12" width="14" height="2" rx="0.5" fill="currentColor"/></svg>
    </button>
    <button class="view-btn ${view === 'grid' ? 'active' : ''}" id="view-grid-btn" title="Grid view">
      <svg width="16" height="16" viewBox="0 0 16 16"><rect x="1" y="1" width="6" height="6" rx="1" fill="currentColor"/><rect x="9" y="1" width="6" height="6" rx="1" fill="currentColor"/><rect x="1" y="9" width="6" height="6" rx="1" fill="currentColor"/><rect x="9" y="9" width="6" height="6" rx="1" fill="currentColor"/></svg>
    </button>
  </div>`;
}

/* ── The list's own controls: view, columns, sort and grouping ── */
function cardSortSelectsHtml(state, sorts = CARD_SORTS) {
  const select = (id, value, options) => `<select id="${id}" aria-label="${id}">${options.map(([v, t]) =>
    `<option value="${v}" ${v === value ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  return select('sort', state.sort, sorts) + select('group', state.group, CARD_GROUPS);
}

/* Wire viewToggleHtml, gridColControlHtml and cardSortSelectsHtml: each choice goes into
   `state` (view, cols, sort, group), is saved under `keys` of the same names, and redraws. */
function wireCardListControls(state, keys, redraw) {
  const el = id => document.getElementById(id);
  const choose = (field, value) => {
    state[field] = value;
    localStorage.setItem(keys[field], value);
  };
  const setView = v => {
    choose('view', v);
    el('view-list-btn').classList.toggle('active', v === 'list');
    el('view-grid-btn').classList.toggle('active', v === 'grid');
    el('grid-size-wrap').style.display = v === 'grid' ? '' : 'none';
    redraw();
  };
  const setCols = n => {
    choose('cols', n);
    showGridCols(n);
    redraw();
  };
  el('view-list-btn').addEventListener('click', () => setView('list'));
  el('view-grid-btn').addEventListener('click', () => setView('grid'));
  el('col-minus').addEventListener('click', () => { if (state.cols > CARD_GRID_COL_MIN) setCols(state.cols - 1); });
  el('col-plus').addEventListener('click', () => { if (state.cols < CARD_GRID_COL_MAX) setCols(state.cols + 1); });
  showGridCols(state.cols);
  for (const field of ['sort', 'group']) {
    el(field).addEventListener('change', e => { choose(field, e.target.value); redraw(); });
  }
}

/* ── The swap-printing modal ── */
function swapModalHtml() {
  return `<div class="modal-backdrop" id="swap-modal">
    <div class="edit-modal" style="width:600px">
      <h3>Swap Printing</h3>
      <div id="swap-printings" class="swap-printings"></div>
      <div class="form-actions">
        <button class="secondary" id="btn-cancel-swap">Cancel</button>
      </div>
    </div>
  </div>`;
}

/* The options of that modal: one per printing, with its thumbnail and owned count.
   `currentPid` is the printing in force; opts.noPreference adds an option (data-pid="")
   that is current when `currentPid` is null. */
function swapOptionsHtml(printings, currentPid, opts) {
  const option = (pid, thumb, title, meta, isCurrent) =>
    `<div class="swap-option${isCurrent ? ' current' : ''}" data-pid="${esc(pid)}">
      ${thumb ? `<img src="${thumb}" class="swap-thumb" loading="lazy">` : '<div class="swap-thumb-placeholder"></div>'}
      <div class="swap-info">
        <div class="swap-set">${title}</div>
        <div class="swap-meta">${meta}${isCurrent ? ' <span class="current-badge">Current</span>' : ''}</div>
      </div></div>`;
  const none = opts && opts.noPreference
    ? option('', '', 'No preference', '', !currentPid) : '';
  return none + printings.map(p => option(
    p.printing_id, (p.image_uri || '').replace('/large/', '/small/'),
    `${esc(p.set_name)} (${esc(p.set_code.toUpperCase())}) #${esc(p.collector_number)}`,
    p.owned_count > 0 ? `<span class="owned-badge">Owned: ${p.owned_count}</span>`
                      : '<span class="unowned-badge">Not owned</span>',
    p.printing_id === currentPid)).join('');
}

/* ── Grouping by what a toolbar offers ──
   A card here has colors (list), type_line, cmc, rarity and, for the status grouping,
   lineStatus: one of LINE_STATUSES' values. */
const CARD_GROUP_KEYS = [['color', 'Colour'], ['type', 'Type'], ['mv', 'Mana value'],
                         ['rarity', 'Rarity'], ['status', 'Status']];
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
   'set' or one of CARD_GROUP_KEYS, in the grouping's own order; empty sections drop. */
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

/* ── The columns view ──
   columns: [{key, label, count, groups: [{label, cards}], extraHtml}]; a group with no
   label gets no sub-heading.  rowHtml(card) draws a row, usually cardColumnRowHtml. */
function cardColumnHtml(col, rowHtml, { head = true } = {}) {
  return `<section class="card-column" data-column="${esc(col.key)}">
      ${head ? `<h3 class="column-head"><span>${esc(col.label)}</span><span class="group-count">${col.count}</span></h3>` : ''}
      ${col.groups.map(g => `${g.label ? `<h4 class="column-subhead">${esc(g.label)} <span>${g.cards.length}</span></h4>` : ''}
        ${g.cards.map(rowHtml).join('')}`).join('')}${col.extraHtml || ''}
    </section>`;
}

function cardColumnsHtml(columns, rowHtml) {
  return `<div class="card-columns" style="--cols:${Math.max(columns.length, 8)}">${
    columns.map(col => cardColumnHtml(col, rowHtml)).join('')}</div>`;
}

// Quantity, name and mana cost, the cost against the row's right edge.  `attrs` and
// `nameHtml` are markup; `title` is text.
function cardColumnRowHtml({ rowClass, attrs, qty, nameHtml, nameClass, title, manaCost }) {
  return `<div class="card-row col-row ${rowClass || ''}" ${attrs}>
    <span class="card-qty">${qty}</span>
    <span class="card-name ${nameClass || ''}" title="${esc(title).replace(/"/g, '&quot;')}">${nameHtml}</span>
    <span class="mana-icons">${renderMana(manaCost)}</span></div>`;
}

/* Float a row's card image (data-image-uri) beside the pointer, where the pointer can
   hover.  Returns {hide}, for a redraw that removes the row under it. */
function attachHoverImage(root, rowSelector) {
  let img = null;
  const hide = () => { if (img) img.remove(); img = null; };
  if (!window.matchMedia('(hover: hover)').matches) return { hide };
  function place(e) {
    const gap = 16, w = img.offsetWidth, h = w * 680 / 488;
    const right = e.clientX + gap + w <= window.innerWidth;
    img.style.left = `${right ? e.clientX + gap : e.clientX - gap - w}px`;
    img.style.top = `${Math.max(8, Math.min(e.clientY - h / 3, window.innerHeight - h - 8))}px`;
  }
  root.addEventListener('mousemove', e => {
    const row = e.target.closest(rowSelector);
    const src = row && (row.dataset.imageUri || '').replace('/large/', '/normal/');
    if (!src) return hide();
    if (!img) {
      img = document.createElement('img');
      img.className = 'hover-image';
      img.alt = '';
      document.body.appendChild(img);
    }
    if (img.getAttribute('src') !== src) img.src = src;
    place(e);
  });
  root.addEventListener('mouseleave', hide);
  return { hide };
}

/* ── Labelled toolbar controls ── */
const toolAttr = s => esc(s).replace(/"/g, '&quot;');
const toolFieldHtml = (label, control, tag = 'div') =>
  `<${tag} class="tool-field"><span class="tool-label">${esc(label)}</span>${control}</${tag}>`;

function toolSearchHtml(id, label, value) {
  return toolFieldHtml(label, `<input id="${id}" type="search" class="tool-input" value="${toolAttr(value)}">`, 'label');
}

// options: [[value, text]].
function toolSelectHtml(id, label, options, value) {
  return toolFieldHtml(label, `<select id="${id}" class="tool-input">${options.map(([v, t]) =>
    `<option value="${v}" ${v === value ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select>`, 'label');
}

/* segments: [{value, label, count, href, disabled}].  One with an href is a link; a
   disabled one is greyed and is neither a link nor pressable. */
function toolSegmentsHtml(id, label, segments, current) {
  return toolFieldHtml(label, `<div class="tool-seg" id="${id}" role="group" aria-label="${toolAttr(label)}">${segments.map(s => {
    const body = `${esc(s.label)}${s.count == null ? '' : ` <em>${s.count}</em>`}`;
    const attrs = `data-value="${toolAttr(s.value)}" class="${s.value === current ? 'active' : ''}"`;
    if (s.disabled) return `<span ${attrs} aria-disabled="true">${body}</span>`;
    return s.href ? `<a ${attrs} href="${toolAttr(s.href)}">${body}</a>`
                  : `<button type="button" ${attrs}>${body}</button>`;
  }).join('')}</div>`);
}

// Multi-select pips; `selected` is a Set of values.
function toolPipsHtml(id, label, values, selected) {
  return toolFieldHtml(label, `<div class="tool-pips" id="${id}" role="group" aria-label="${toolAttr(label)}">${values.map(v =>
    `<button type="button" class="pip pip-${v.toLowerCase()}" data-value="${v}" aria-pressed="${selected.has(v)}">${v}</button>`).join('')}</div>`);
}

/* ── Phone: a list one section at a time ──
   sections: [{key, label, count}]; a chip per section, the current one pressed.  A colour
   section's chip takes its colour. */
function sectionChipsHtml(sections, current) {
  return `<div class="section-chips" role="group" aria-label="Sections">${sections.map(s =>
    `<button type="button" class="chip${/^[WUBRGMC]$/.test(s.key) ? ` pip-${s.key.toLowerCase()}` : ''}" data-section="${toolAttr(s.key)}"
       aria-pressed="${s.key === current}">${esc(s.label)} <em>${s.count}</em></button>`).join('')}</div>`;
}

/* A touch that starts inside `selector` and moves over 50px, more across than down, calls
   step(1) when it went left (the next section) and step(-1) when right. */
function attachSwipe(root, selector, step) {
  let from = null;
  root.addEventListener('touchstart', e => {
    from = e.touches.length === 1 && e.target.closest(selector) ? e.touches[0] : null;
  }, { passive: true });
  root.addEventListener('touchend', e => {
    if (!from) return;
    const dx = e.changedTouches[0].clientX - from.clientX, dy = e.changedTouches[0].clientY - from.clientY;
    from = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1);
  });
}

/* ── Phone: every filter in one sheet of chips ──
   groups: [{key, label, options: [{value, label, html, count, disabled}]}]; `selected` and
   `defaults` are {key: value}, a Set for a group that takes several.  Chips change the
   sheet's own choice: count(choice) is what "Show N cards" says, apply(choice) runs when
   it is pressed, and leaving the sheet any other way changes nothing. */
function openFilterSheet({ groups, selected, defaults, count, apply }) {
  const copy = c => Object.fromEntries(Object.entries(c).map(([k, v]) => [k, v instanceof Set ? new Set(v) : v]));
  let choice = copy(selected);
  const overlay = document.createElement('div');
  overlay.className = 'filter-sheet-overlay';
  overlay.innerHTML = `<div class="filter-sheet" role="dialog" aria-label="Filters">${groups.map(g =>
    `<h4>${esc(g.label)}</h4><div class="chips" data-group="${g.key}" role="group" aria-label="${toolAttr(g.label)}">${g.options.map(o =>
      `<button type="button" class="chip" data-value="${toolAttr(o.value)}" aria-label="${toolAttr(o.label)}" ${o.disabled ? 'disabled' : ''}>${
        o.html || esc(o.label)}${o.count == null ? '' : ` <em>${o.count}</em>`}</button>`).join('')}</div>`).join('')}
    <div class="sheet-actions"><button type="button" class="action-btn" data-act="reset">Reset</button>
      <button type="button" class="action-btn primary" data-act="show"></button></div></div>`;
  const chosen = (key, value) => (choice[key] instanceof Set ? choice[key].has(value) : choice[key] === value);
  const sync = () => {
    for (const chip of overlay.querySelectorAll('.chip')) {
      chip.setAttribute('aria-pressed', chosen(chip.parentElement.dataset.group, chip.dataset.value));
    }
    overlay.querySelector('[data-act="show"]').textContent = `Show ${count(choice)} cards`;
  };
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = e => { if (e.key === 'Escape') close(); };
  overlay.addEventListener('click', e => {
    if (e.target === overlay) return close();
    const chip = e.target.closest('.chip');
    const act = e.target.closest('[data-act]');
    if (chip) {
      const key = chip.parentElement.dataset.group, value = chip.dataset.value;
      if (!(choice[key] instanceof Set)) choice[key] = value;
      else if (!choice[key].delete(value)) choice[key].add(value);
      sync();
    } else if (act && act.dataset.act === 'reset') {
      choice = copy(defaults);
      sync();
    } else if (act) {
      close();
      apply(choice);
    }
  });
  document.addEventListener('keydown', onKey);
  document.body.appendChild(overlay);
  sync();
}

/* ── Menus ──
   items: [{id, label, hint, danger}], or null for a divider. */
function menuHtml(id, label, items, className = '') {
  return `<div class="menu-wrap"><button type="button" class="action-btn ${className}" id="${id}-btn" aria-haspopup="menu" aria-expanded="false">${label}</button>
    <div class="menu" id="${id}-menu" role="menu" hidden>${items.map(i => i === null ? '<hr>'
      : `<button type="button" role="menuitem" class="menu-item${i.danger ? ' danger' : ''}" id="${i.id}">${esc(i.label)}${i.hint ? `<small>${esc(i.hint)}</small>` : ''}</button>`).join('')}</div></div>`;
}

// One listener for every menu on the page: its button toggles it, any other click closes.
document.addEventListener('click', e => {
  const button = e.target.closest('.menu-wrap > [aria-haspopup="menu"]');
  for (const open of document.querySelectorAll('.menu-wrap > [aria-haspopup="menu"]')) {
    const show = open === button && open.getAttribute('aria-expanded') !== 'true';
    open.setAttribute('aria-expanded', show);
    open.nextElementSibling.hidden = !show;
  }
});

/* ── Tabs and the completion bar ── */
function tabsHtml(tabs, current) {
  return `<div class="tab-row" role="tablist">${tabs.map(([key, label]) =>
    `<button type="button" role="tab" data-tab="${key}" aria-selected="${key === current}">${esc(label)}</button>`).join('')}</div>`;
}

// parts: [{key, label, count}], the legend's colours coming from .part-{key}.
function completionHtml(parts) {
  const total = parts.reduce((n, p) => n + p.count, 0);
  return `<div class="completion"><div class="completion-bar">${parts.map(p =>
      `<i class="part-${p.key}" style="width:${total ? 100 * p.count / total : 0}%"></i>`).join('')}</div>
    <div class="completion-legend">${parts.map(p =>
      `<span class="part-${p.key}">${esc(p.label)} <b>${p.count}</b></span>`).join('')}</div></div>`;
}
