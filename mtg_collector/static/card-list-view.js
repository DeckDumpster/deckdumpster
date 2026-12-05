/* card-list-view.js — what the deck builder and the cube page share of a card list:
   the type categories and their group header, the card grid with its column control,
   and the hover preview.  Depends on: shared.js (esc, getRarityColor). */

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
   opts.extraHtml(card): under the name; opts.empty: what an empty grid says. */
function renderCardGrid(container, cards, cols, opts) {
  opts = opts || {};
  if (cards.length === 0) {
    container.innerHTML = `<div style="text-align:center; color:var(--text-secondary); padding:24px;">${opts.empty || 'No cards'}</div>`;
    return;
  }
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
