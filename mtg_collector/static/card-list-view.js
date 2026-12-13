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
// W U B R G single-coloured (0-4), then multicoloured, then colourless.
function cardColorRank(c) {
  const colors = c.colors || [];
  if (colors.length === 0) return 6;
  if (colors.length > 1) return 5;
  return 'WUBRG'.indexOf(colors[0]);
}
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

/* `cards` (already in the chosen order) as [{key, label, cards}] sections: by type in
   CARD_TYPE_ORDER, or by set code A-Z with a "No printing" section last. Empty sections drop. */
function cardSections(cards, groupKey) {
  const by = new Map();
  const add = (key, label, c) => {
    if (!by.has(key)) by.set(key, { key, label, cards: [] });
    by.get(key).cards.push(c);
  };
  if (groupKey === 'type') {
    cards.forEach(c => { const t = cardTypeGroup(c.type_line); add(t, t, c); });
    return CARD_TYPE_ORDER.filter(t => by.has(t)).map(t => by.get(t));
  }
  cards.forEach(c => c.set_code == null ? add('', 'No printing', c) : add(c.set_code, c.set_code.toUpperCase(), c));
  const sets = [...by.values()].filter(s => s.key !== '').sort((a, b) => a.key.localeCompare(b.key));
  return by.has('') ? [...sets, by.get('')] : sets;
}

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
    const rarityColor = typeof getRarityColor === 'function' ? getRarityColor(c.rarity) : '#555';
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
