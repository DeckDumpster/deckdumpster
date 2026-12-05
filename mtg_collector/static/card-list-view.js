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

/* A floating image of the card under the pointer, for rows and tiles in `root` that
   carry data-image-uri. */
function attachHoverPreview(root, selector) {
  const tip = document.createElement('img');
  tip.className = 'hover-preview';
  tip.hidden = true;
  document.body.appendChild(tip);
  root.addEventListener('mouseover', e => {
    const el = e.target.closest(selector);
    if (!el || !el.dataset.imageUri) { tip.hidden = true; return; }
    tip.src = el.dataset.imageUri.replace('/large/', '/normal/');
    tip.alt = el.dataset.cardName || '';
    tip.hidden = false;
  });
  root.addEventListener('mouseleave', () => { tip.hidden = true; });
}
