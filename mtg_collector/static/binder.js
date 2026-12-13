// /binders/:id: one binder's copies on the shared card list, with add, remove, move, edit and delete.
const binderId = Number(location.pathname.split('/')[2]);
const binderEl = id => document.getElementById(id);

const BINDER_VIEW_KEY = 'binderView', BINDER_SORT_KEY = 'binderSort', BINDER_GROUP_KEY = 'binderGroup', BINDER_COLS_KEY = 'binderGridCols';
const binderState = {
  view: localStorage.getItem(BINDER_VIEW_KEY) || 'list',
  sort: localStorage.getItem(BINDER_SORT_KEY) || 'name',
  group: localStorage.getItem(BINDER_GROUP_KEY) || 'type',
  cols: loadGridCols(BINDER_COLS_KEY),
};
let binder = null;
let binderCards = [];
let otherBinders = [];
const selected = new Set();
// Page and slot as typed but not yet saved, by copy id, so a redraw keeps them.
const drafts = new Map();
// Set while the list is rebuilt: removing the focused field fires focusout too.
let redrawing = false;
const BINDER_SORTS = [...CARD_SORTS, ['position', 'Page and slot']];
// Picks of the add-cards modal: printing|finish -> the dropdown row picked.
const pickerSelected = new Map();
let cardModal = null;
// The server's default page limit: one page of matches is what the picker lists.
const PICKER_PAGE_SIZE = 250;

// A refusal is the Error message, read from the server's {"error": ...}.
async function binderApi(url, method = 'GET', body) {
  const res = await fetch(url, body === undefined ? { method } : {
    method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  const out = await res.json();
  if (!res.ok) throw new Error(out.error);
  return out;
}

// A write the user asked for: the refusal shows beside the control, a success re-reads.
async function binderWrite(errorId, fn) {
  binderEl(errorId).textContent = '';
  try {
    await fn();
  } catch (e) {
    binderEl(errorId).textContent = e.message;
    return false;
  }
  await loadBinder();
  return true;
}

const STATUS_LABEL = s => s.charAt(0).toUpperCase() + s.slice(1);

function holderHtml(c) {
  if (c.deck_id) return `<span class="holder">Deck: <a href="/decks/${c.deck_id}">${esc(c.deck_name)}</a></span>`;
  if (c.cube_id) return `<span class="holder">Cube: <a href="/cubes/${c.cube_id}">${esc(c.cube_name)}</a></span>`;
  return '';
}

const priceHtml = c => `<span class="price">${c.price == null ? '' : formatPrice(c.price)}</span>`;
const statusHtml = c => `<span class="copy-status">${STATUS_LABEL(c.status)}</span>`;
const selectHtml = c => `<input type="checkbox" class="binder-select" data-id="${c.id}" aria-label="Select ${esc(c.name)}" ${selected.has(c.id) ? 'checked' : ''}>`;

function positionHtml(c) {
  const draft = drafts.get(c.id) || { page: c.page ?? '', slot: c.slot ?? '' };
  const input = (field, label, max) => `<label>${label} <input type="number" class="position-${field}" inputmode="numeric"
    min="1" ${max ? `max="${max}"` : ''} value="${esc(String(draft[field]))}" aria-label="${label} of ${esc(c.name)}"></label>`;
  return `<span class="position" data-id="${c.id}">${input('page', 'Page')}${input('slot', 'Slot', binder.slots_per_page)}</span>`;
}

// Save one copy's page and slot once the person has left the pair of fields.
async function savePosition(cell) {
  const id = Number(cell.dataset.id);
  const draft = drafts.get(id);
  if (!draft) return;
  const card = binderCards.find(c => c.id === id);
  const number = v => v === '' ? null : Number(v);
  const page = number(draft.page), slot = number(draft.slot);
  binderEl('card-error').textContent = '';
  if ((page === null) !== (slot === null)) {
    binderEl('card-error').textContent = 'Enter both a page and a slot, or clear both';
    return;
  }
  // Nothing to save, so nothing to redraw: focus has not settled yet.
  if (page === card.page && slot === card.slot) {
    drafts.delete(id);
    return;
  }
  try {
    await binderApi(`/api/binders/${binderId}/cards/${id}`, 'PUT', { page, slot });
  } catch (e) {
    binderEl('card-error').textContent = e.message;
    return;
  }
  Object.assign(card, { page, slot });
  // A later edit of the same pair is saved by its own leaving.
  if (drafts.get(id) === draft) drafts.delete(id);
  redrawKeepingFocus();
}

function redrawKeepingFocus() {
  const at = document.activeElement;
  const cell = at && at.closest('#binder-cards .position');
  renderCards();
  if (cell) binderEl('binder-cards').querySelector(`.position[data-id="${cell.dataset.id}"] .${at.className}`)?.focus();
}

function binderRow(c) {
  const helpers = prepareCardHelpers(c, { showThumbnail: false });
  return `<div class="card-row binder-line" data-key="${c.id}" data-image-uri="${esc(c.image_uri || '')}" data-card-name="${esc(c.name)}">
    ${selectHtml(c)}
    <span class="card-name"><a href="/card/${esc(c.set_code)}/${esc(c.collector_number)}">${esc(c.name)}</a>${helpers.tags}</span>
    <span class="mana-icons">${renderMana(c.mana_cost)}</span>
    ${renderCellContent('set', c, helpers)}
    <span class="condition">${esc(renderCellContent('condition', c, helpers))}</span>
    ${positionHtml(c)}${statusHtml(c)}${holderHtml(c)}${priceHtml(c)}</div>`;
}

function renderCards() {
  redrawing = true;
  try {
    drawCards();
  } finally {
    redrawing = false;
  }
}

function drawCards() {
  const cards = [...binderCards].sort(CARD_COMPARE[binderState.sort]);
  const target = binderEl('binder-cards');
  if (!cards.length) {
    target.innerHTML = emptyState('No cards in this binder yet.', {label: 'Add Cards', onclick: 'openPicker()'});
    return;
  }
  // Page order runs across every type and set, so it is shown as one list.
  const inPageOrder = binderState.sort === 'position';
  binderEl('group').disabled = inPageOrder;
  const sections = inPageOrder ? [{ cards }] : cardSections(cards, binderState.group);
  const sectionHtml = (sec, body) => `<div class="type-group">${sec.label ? typeGroupHeaderHtml(sec.label, sec.cards.length) : ''}${body}</div>`;
  if (binderState.view === 'list') {
    target.innerHTML = sections.map(sec => sectionHtml(sec, sec.cards.map(binderRow).join(''))).join('');
    return;
  }
  target.innerHTML = sections.map((sec, i) => sectionHtml(sec, `<div class="deck-grid" id="grid-sec-${i}"></div>`)).join('');
  sections.forEach((sec, i) => {
    const grid = binderEl(`grid-sec-${i}`);
    renderCardGrid(grid, sec.cards, binderState.cols, {
      extraHtml: c => `<div class="card-row tile-controls">${selectHtml(c)}${positionHtml(c)}${statusHtml(c)}${holderHtml(c)}${priceHtml(c)}</div>`,
    });
    [...grid.children].forEach((tile, j) => {
      const c = sec.cards[j];
      tile.dataset.key = c.id;
      tile.dataset.imageUri = c.image_uri || '';
      tile.dataset.cardName = c.name;
    });
  });
}

function renderBinder() {
  const meta = [['Color', binder.color], ['Type', binder.binder_type],
                ['Location', binder.storage_location], ['Notes', binder.description]]
    .filter(([, v]) => v).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('');
  document.title = `${binder.name} - Binder`;
  redrawing = true;
  binderEl('main').innerHTML = `<div class="builder-layout">
    ${cardPreviewHtml(null, binder.name)}
    <div class="deck-list">
      <div class="deck-header" id="binder-head">
        <h2 id="binder-name">${esc(binder.name)}</h2>
        <span class="card-count">${binder.card_count} cards</span>
        <span class="binder-value" id="binder-value">${formatPrice(binder.total_value)}</span>
        <div class="header-actions">
          <button class="add-btn" id="add-cards">Add Cards</button>
          <button class="edit-btn" id="edit-binder">Edit</button>
          <button class="delete-btn" id="delete-binder">Delete Binder</button>
        </div>
      </div>
      <dl class="binder-meta" id="binder-meta">${meta}</dl>
      <div class="zone-bar">
        <div class="binder-toolbar">
          ${cardSortSelectsHtml(binderState, BINDER_SORTS)}
        </div>
        <div class="view-controls">
          ${viewToggleHtml(binderState.view)}
          ${gridColControlHtml(binderState.cols, binderState.view !== 'grid')}
        </div>
      </div>
      <div class="binder-toolbar">
        <label><input type="checkbox" id="select-all"> Select all</label>
        <button class="edit-btn" id="remove-selected">Remove Selected</button>
        <select id="move-target" aria-label="Move to binder">
          <option value="">Move to binder…</option>
          ${otherBinders.map(b => `<option value="${b.id}">${esc(b.name)}</option>`).join('')}
        </select>
        <button class="edit-btn" id="move-selected">Move Selected</button>
      </div>
      <p class="error" id="card-error"></p>
      <div id="binder-cards"></div>
    </div>
  </div>`;
  wireBinder();
  renderCards();
}

function selectedIds() {
  if (!selected.size) throw new Error('No cards selected');
  return [...selected];
}

function wireBinder() {
  wireCardListControls(binderState,
    { view: BINDER_VIEW_KEY, cols: BINDER_COLS_KEY, sort: BINDER_SORT_KEY, group: BINDER_GROUP_KEY }, renderCards);
  binderEl('select-all').addEventListener('change', e => {
    binderCards.forEach(c => e.target.checked ? selected.add(c.id) : selected.delete(c.id));
    renderCards();
  });
  binderEl('remove-selected').addEventListener('click', () => binderWrite('card-error', async () => {
    await binderApi(`/api/binders/${binderId}/cards`, 'DELETE', { collection_ids: selectedIds() });
    selected.clear();
  }));
  binderEl('move-selected').addEventListener('click', () => binderWrite('card-error', async () => {
    const target = binderEl('move-target').value;
    if (!target) throw new Error('Choose a binder to move to');
    const ids = selectedIds();
    // The move endpoint takes a copy out of its deck, so say which before it does.
    const inDecks = binderCards.filter(c => c.deck_id && ids.includes(c.id))
      .map(c => `${c.name} (deck "${c.deck_name}")`);
    if (inDecks.length && !confirm(`Moving takes these out of their deck:\n${inDecks.join('\n')}`)) return;
    await binderApi(`/api/binders/${target}/cards/move`, 'POST', { collection_ids: ids });
    selected.clear();
  }));
  binderEl('add-cards').addEventListener('click', openPicker);
  binderEl('edit-binder').addEventListener('click', () => {
    binderFormFill(binder);
    binderEl('edit-error').textContent = '';
    binderEl('binder-modal').classList.add('active');
  });
  binderEl('delete-binder').addEventListener('click', async () => {
    if (!confirm(`Delete "${binder.name}"? Cards will be unassigned but not deleted.`)) return;
    await binderApi(`/api/binders/${binderId}`, 'DELETE');
    location.href = '/binders';
  });

  const cards = binderEl('binder-cards');
  cards.addEventListener('click', e => {
    const box = e.target.closest('.binder-select');
    if (box) {
      const id = Number(box.dataset.id);
      if (box.checked) selected.add(id); else selected.delete(id);
      return;
    }
    if (e.target.closest('a, .position')) return;
    const el = e.target.closest('[data-key]');
    if (!el) return;
    if (!cardModal) cardModal = createCardModal();
    cardModal.show(binderCards.find(c => c.id === Number(el.dataset.key)));
  });
  cards.addEventListener('input', e => {
    const cell = e.target.closest('.position');
    if (!cell) return;
    drafts.set(Number(cell.dataset.id), {
      page: cell.querySelector('.position-page').value, slot: cell.querySelector('.position-slot').value,
    });
  });
  cards.addEventListener('focusout', e => {
    const cell = e.target.closest('.position');
    // A redraw removes the focused field, which is not the person leaving it.
    if (cell && !redrawing && !cell.contains(e.relatedTarget)) savePosition(cell);
  });
  cards.addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.closest('.position')) e.target.blur();
  });
  attachCardPreview(document.querySelector('.card-preview'), cards, null, binder.name, '[data-key]');
}

// ── Adding: search the collection, then file the unassigned copies of each pick ──
const pickerNote = text => `<div style="padding:12px;color:var(--text-secondary);">${text}</div>`;

function openPicker() {
  pickerSelected.clear();
  binderEl('picker-search').value = '';
  binderEl('add-error').textContent = '';
  renderPickedCards();
  binderEl('add-cards-modal').classList.add('active');
}

// The picker's card search: the caller's owned copies, one row per printing and finish.
// One page is listed whole, so say when the search matched more than it shows.
async function searchOwnedCards(text) {
  const q = text.trim();
  if (q.length < 2) return [];
  const data = await binderApi(`/api/collection?q=${encodeURIComponent(q)}&status=owned&limit=${PICKER_PAGE_SIZE}&offset=0`);
  if (!data.rows.length) return { rows: [], note: 'No matching cards found' };
  // The collection splits a printing and finish by condition and order; a pick is both.
  const picks = new Map();
  for (const c of data.rows) {
    const key = `${c.printing_id}|${c.finish}`;
    if (picks.has(key)) picks.get(key).owned += c.qty;
    else picks.set(key, {
      key, label: c.name, image: c.image_uri,
      set: `${c.set_code.toUpperCase()} #${c.collector_number} · ${c.finish}`, owned: c.qty,
    });
  }
  return {
    rows: [...picks.values()],
    note: data.total > data.rows.length
      ? `Showing ${data.rows.length.toLocaleString()} of ${data.total.toLocaleString()} matches — narrow the search to see the rest`
      : null,
  };
}

// The cards chosen so far; a click takes one back out.
function renderPickedCards() {
  if (!pickerSelected.size) {
    binderEl('picker-cards').innerHTML = pickerNote('Pick cards from the search above.');
    return;
  }
  binderEl('picker-cards').innerHTML = [...pickerSelected.values()].map(row => `
    <div class="picker-card selected" data-key="${esc(row.key)}">
      <span>${esc(row.label)}</span>
      <span style="color:var(--text-secondary);font-size:0.85rem">${esc(row.set)}</span>
      <span style="color:var(--text-secondary);font-size:0.85rem">x${row.owned}</span>
    </div>`).join('');
}

async function addPicked() {
  const done = await binderWrite('add-error', async () => {
    if (!pickerSelected.size) throw new Error('No cards selected');
    const ids = [];
    for (const key of pickerSelected.keys()) {
      const [printingId, finish] = key.split('|');
      const copies = await binderApi(`/api/collection/copies?printing_id=${printingId}&finish=${finish}&status=owned`);
      ids.push(...copies.filter(c => !c.deck_id && !c.cube_id && !c.binder_id && !c.box_id).map(c => c.id));
    }
    if (!ids.length) throw new Error('No unassigned copies found');
    await binderApi(`/api/binders/${binderId}/cards`, 'POST', { collection_ids: ids });
  });
  if (done) binderEl('add-cards-modal').classList.remove('active');
}

async function loadBinder() {
  const [found, cards, all] = await Promise.all([
    binderApi(`/api/binders/${binderId}`),
    binderApi(`/api/binders/${binderId}/cards`),
    binderApi('/api/binders'),
  ]);
  binder = found;
  binderCards = cards.map(c => ({ ...c, colors: parseJsonField(c.colors) }));
  otherBinders = all.filter(b => b.id !== binderId);
  const held = new Set(binderCards.map(c => c.id));
  [...selected].forEach(id => { if (!held.has(id)) selected.delete(id); });
  renderBinder();
}

binderEl('binder-fields').innerHTML = binderFieldsHtml();
binderEl('save-binder').addEventListener('click', async () => {
  const done = await binderWrite('edit-error', async () => {
    const data = binderFormRead();
    if (!data.name) throw new Error('Name is required');
    await binderApi(`/api/binders/${binderId}`, 'PUT', data);
  });
  if (done) binderEl('binder-modal').classList.remove('active');
});
cardEntry(binderEl('picker-search'), {
  listId: 'picker-dropdown',
  search: searchOwnedCards,
  onPick: row => {
    pickerSelected.set(row.key, row);
    binderEl('picker-search').value = '';
    renderPickedCards();
  },
});
binderEl('picker-cards').addEventListener('click', e => {
  const item = e.target.closest('.picker-card');
  if (!item) return;
  pickerSelected.delete(item.dataset.key);
  renderPickedCards();
});
binderEl('add-picked').addEventListener('click', addPicked);
document.querySelectorAll('[data-close]').forEach(b =>
  b.addEventListener('click', () => b.closest('.modal-backdrop').classList.remove('active')));

loadBinder().catch(e => {
  binderEl('main').innerHTML = `<p class="error">${esc(e.message)}</p>`;
  throw e;
});
