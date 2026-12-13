// container-page.js: the page of one container of copies (/binders/:id, /boxes/:id) on
// the shared card list, with add, remove, move, edit and delete.  The page's own script
// calls containerPage() with what differs; element ids and row classes carry its kind.
// Depends on: shared.js, shared-card-table.js, shared-card-modal.js, card-list-view.js,
// card-entry.js.

// The kinds a copy can be moved between.
const CONTAINER_KINDS = {
  binder: { plural: 'binders', title: 'Binder', group: 'Binders' },
  box: { plural: 'boxes', title: 'Box', group: 'Boxes' },
};

/* kind: 'binder' or 'box'.
   form: {html(), fill(row), read()}, the fields of the Edit dialog.
   meta(row): the [label, value] pairs under the heading.
   sorts: the sort options; a sort in `wholeList` runs across groups, so it shows one list.
   rowExtra(card): what this page adds to each row and tile.
   wire(cards): listeners for rowExtra, added to the list after each redraw of the page.
   Returns {request, card(id), row(), redraw(), isRedrawing()}. */
function containerPage({
  kind, form, meta, sorts = CARD_SORTS, wholeList = [],
  rowExtra = () => '', wire = () => {},
}) {
  const { plural, title } = CONTAINER_KINDS[kind];
  const id = Number(location.pathname.split('/')[2]);
  const api = `/api/${plural}/${id}`;
  const el = name => document.getElementById(name);

  const keys = { view: `${kind}View`, sort: `${kind}Sort`, group: `${kind}Group`, cols: `${kind}GridCols` };
  const state = {
    view: localStorage.getItem(keys.view) || 'list',
    sort: localStorage.getItem(keys.sort) || 'name',
    group: localStorage.getItem(keys.group) || 'type',
    cols: loadGridCols(keys.cols),
  };
  let container = null;
  let cards = [];
  let moveTargets = [];
  const selected = new Set();
  // Set while the list is rebuilt: removing the focused field fires focusout too.
  let redrawing = false;
  // Picks of the add-cards modal: printing|finish -> the dropdown row picked.
  const picked = new Map();
  let cardModal = null;
  // The server's default page limit: one page of matches is what the picker lists.
  const PICKER_PAGE_SIZE = 250;

  // A refusal is the Error message, read from the server's {"error": ...}.
  async function request(url, method = 'GET', body) {
    const res = await fetch(url, body === undefined ? { method } : {
      method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const out = await res.json();
    if (!res.ok) throw new Error(out.error);
    return out;
  }

  // A write the user asked for: the refusal shows beside the control, a success re-reads.
  async function write(errorId, fn) {
    el(errorId).textContent = '';
    try {
      await fn();
    } catch (e) {
      el(errorId).textContent = e.message;
      return false;
    }
    await load();
    return true;
  }

  const statusLabel = s => s.charAt(0).toUpperCase() + s.slice(1);

  function holderHtml(c) {
    if (c.deck_id) return `<span class="holder">Deck: <a href="/decks/${c.deck_id}">${esc(c.deck_name)}</a></span>`;
    if (c.cube_id) return `<span class="holder">Cube: <a href="/cubes/${c.cube_id}">${esc(c.cube_name)}</a></span>`;
    return '';
  }

  const priceHtml = c => `<span class="price">${c.price == null ? '' : formatPrice(c.price)}</span>`;
  const statusHtml = c => `<span class="copy-status">${statusLabel(c.status)}</span>`;
  const selectHtml = c => `<input type="checkbox" class="${kind}-select" data-id="${c.id}" aria-label="Select ${esc(c.name)}" ${selected.has(c.id) ? 'checked' : ''}>`;

  function rowHtml(c) {
    const helpers = prepareCardHelpers(c, { showThumbnail: false });
    return `<div class="card-row copy-line ${kind}-line" data-key="${c.id}" data-image-uri="${esc(c.image_uri || '')}" data-card-name="${esc(c.name)}">
      ${selectHtml(c)}
      <span class="card-name"><a href="/card/${esc(c.set_code)}/${esc(c.collector_number)}">${esc(c.name)}</a>${helpers.tags}</span>
      <span class="mana-icons">${renderMana(c.mana_cost)}</span>
      ${renderCellContent('set', c, helpers)}
      <span class="condition">${esc(renderCellContent('condition', c, helpers))}</span>
      ${rowExtra(c)}${statusHtml(c)}${holderHtml(c)}${priceHtml(c)}</div>`;
  }

  function redraw() {
    redrawing = true;
    try {
      drawCards();
    } finally {
      redrawing = false;
    }
  }

  function drawCards() {
    const ordered = [...cards].sort(CARD_COMPARE[state.sort]);
    const target = el(`${kind}-cards`);
    if (!ordered.length) {
      target.innerHTML = emptyState(`No cards in this ${kind} yet.`, {label: 'Add Cards', onclick: "document.getElementById('add-cards').click()"});
      return;
    }
    const oneList = wholeList.includes(state.sort);
    el('group').disabled = oneList;
    const sections = oneList ? [{ cards: ordered }] : cardSections(ordered, state.group);
    const sectionHtml = (sec, body) => `<div class="type-group">${sec.label ? typeGroupHeaderHtml(sec.label, sec.cards.length) : ''}${body}</div>`;
    if (state.view === 'list') {
      target.innerHTML = sections.map(sec => sectionHtml(sec, sec.cards.map(rowHtml).join(''))).join('');
      return;
    }
    target.innerHTML = sections.map((sec, i) => sectionHtml(sec, `<div class="deck-grid" id="grid-sec-${i}"></div>`)).join('');
    sections.forEach((sec, i) => {
      const grid = el(`grid-sec-${i}`);
      renderCardGrid(grid, sec.cards, state.cols, {
        extraHtml: c => `<div class="card-row tile-controls">${selectHtml(c)}${rowExtra(c)}${statusHtml(c)}${holderHtml(c)}${priceHtml(c)}</div>`,
      });
      [...grid.children].forEach((tile, j) => {
        const c = sec.cards[j];
        tile.dataset.key = c.id;
        tile.dataset.imageUri = c.image_uri || '';
        tile.dataset.cardName = c.name;
      });
    });
  }

  // The other containers of each kind, under a heading of their own.
  const targetsHtml = () => moveTargets.filter(g => g.rows.length).map(g =>
    `<optgroup label="${CONTAINER_KINDS[g.kind].group}">${g.rows.map(r =>
      `<option value="${r.id}" data-kind="${g.kind}">${esc(r.name)}</option>`).join('')}</optgroup>`)
    .join('');

  function render() {
    const details = meta(container)
      .filter(([, v]) => v).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('');
    document.title = `${container.name} - ${title}`;
    redrawing = true;
    el('main').innerHTML = `<div class="builder-layout">
      ${cardPreviewHtml(null, container.name)}
      <div class="deck-list">
        <div class="deck-header" id="${kind}-head">
          <h2 id="${kind}-name">${esc(container.name)}</h2>
          <span class="card-count">${container.card_count} cards</span>
          <span class="container-value" id="${kind}-value">${formatPrice(container.total_value)}</span>
          <div class="header-actions">
            <button class="add-btn" id="add-cards">Add Cards</button>
            <button class="edit-btn" id="edit-${kind}">Edit</button>
            <button class="delete-btn" id="delete-${kind}">Delete ${title}</button>
          </div>
        </div>
        <dl class="container-meta" id="${kind}-meta">${details}</dl>
        <div class="zone-bar">
          <div class="container-toolbar">
            ${cardSortSelectsHtml(state, sorts)}
          </div>
          <div class="view-controls">
            ${viewToggleHtml(state.view)}
            ${gridColControlHtml(state.cols, state.view !== 'grid')}
          </div>
        </div>
        <div class="container-toolbar">
          <label><input type="checkbox" id="select-all"> Select all</label>
          <button class="edit-btn" id="remove-selected">Remove Selected</button>
          <select id="move-target" aria-label="Move to">
            <option value="">Move to…</option>
            ${targetsHtml()}
          </select>
          <button class="edit-btn" id="move-selected">Move Selected</button>
        </div>
        <p class="error" id="card-error"></p>
        <div class="copy-list" id="${kind}-cards"></div>
      </div>
    </div>`;
    wireControls();
    redraw();
  }

  function selectedIds() {
    if (!selected.size) throw new Error('No cards selected');
    return [...selected];
  }

  function wireControls() {
    wireCardListControls(state, keys, redraw);
    el('select-all').addEventListener('change', e => {
      cards.forEach(c => e.target.checked ? selected.add(c.id) : selected.delete(c.id));
      redraw();
    });
    el('remove-selected').addEventListener('click', () => write('card-error', async () => {
      await request(`${api}/cards`, 'DELETE', { collection_ids: selectedIds() });
      selected.clear();
    }));
    el('move-selected').addEventListener('click', () => write('card-error', async () => {
      const target = el('move-target').selectedOptions[0];
      if (!target.value) throw new Error('Choose where to move to');
      const ids = selectedIds();
      // The move endpoint takes a copy out of its deck, so say which before it does.
      const inDecks = cards.filter(c => c.deck_id && ids.includes(c.id))
        .map(c => `${c.name} (deck "${c.deck_name}")`);
      if (inDecks.length && !confirm(`Moving takes these out of their deck:\n${inDecks.join('\n')}`)) return;
      await request(`/api/${CONTAINER_KINDS[target.dataset.kind].plural}/${target.value}/cards/move`, 'POST', { collection_ids: ids });
      selected.clear();
    }));
    el('add-cards').addEventListener('click', openPicker);
    el(`edit-${kind}`).addEventListener('click', () => {
      form.fill(container);
      el('edit-error').textContent = '';
      el(`${kind}-modal`).classList.add('active');
    });
    el(`delete-${kind}`).addEventListener('click', async () => {
      if (!confirm(`Delete "${container.name}"? Cards will be unassigned but not deleted.`)) return;
      await request(api, 'DELETE');
      location.href = `/${plural}`;
    });

    const list = el(`${kind}-cards`);
    list.addEventListener('click', e => {
      const check = e.target.closest(`.${kind}-select`);
      if (check) {
        const copyId = Number(check.dataset.id);
        if (check.checked) selected.add(copyId); else selected.delete(copyId);
        return;
      }
      // A link or a position field is not a click on the card.
      if (e.target.closest('a, .position')) return;
      const row = e.target.closest('[data-key]');
      if (!row) return;
      if (!cardModal) cardModal = createCardModal();
      cardModal.show(cards.find(c => c.id === Number(row.dataset.key)));
    });
    wire(list);
    attachCardPreview(document.querySelector('.card-preview'), list, null, container.name, '[data-key]');
  }

  // ── Adding: search the collection, then file the unassigned copies of each pick ──
  const pickerNote = text => `<div style="padding:12px;color:var(--text-secondary);">${text}</div>`;

  function openPicker() {
    picked.clear();
    el('picker-search').value = '';
    el('add-error').textContent = '';
    renderPicked();
    el('add-cards-modal').classList.add('active');
  }

  // The picker's card search: the caller's owned copies, one row per printing and finish.
  // One page is listed whole, so say when the search matched more than it shows.
  async function searchOwnedCards(text) {
    const q = text.trim();
    if (q.length < 2) return [];
    const data = await request(`/api/collection?q=${encodeURIComponent(q)}&status=owned&limit=${PICKER_PAGE_SIZE}&offset=0`);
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
  function renderPicked() {
    if (!picked.size) {
      el('picker-cards').innerHTML = pickerNote('Pick cards from the search above.');
      return;
    }
    el('picker-cards').innerHTML = [...picked.values()].map(row => `
      <div class="picker-card selected" data-key="${esc(row.key)}">
        <span>${esc(row.label)}</span>
        <span style="color:var(--text-secondary);font-size:0.85rem">${esc(row.set)}</span>
        <span style="color:var(--text-secondary);font-size:0.85rem">x${row.owned}</span>
      </div>`).join('');
  }

  async function addPicked() {
    const done = await write('add-error', async () => {
      if (!picked.size) throw new Error('No cards selected');
      const ids = [];
      for (const key of picked.keys()) {
        const [printingId, finish] = key.split('|');
        const copies = await request(`/api/collection/copies?printing_id=${printingId}&finish=${finish}&status=owned`);
        ids.push(...copies.filter(c => !c.deck_id && !c.cube_id && !c.binder_id && !c.box_id).map(c => c.id));
      }
      if (!ids.length) throw new Error('No unassigned copies found');
      await request(`${api}/cards`, 'POST', { collection_ids: ids });
    });
    if (done) el('add-cards-modal').classList.remove('active');
  }

  async function load() {
    const kinds = Object.keys(CONTAINER_KINDS);
    const [found, held, ...all] = await Promise.all([
      request(api),
      request(`${api}/cards`),
      ...kinds.map(k => request(`/api/${CONTAINER_KINDS[k].plural}`)),
    ]);
    container = found;
    cards = held.map(c => ({ ...c, colors: parseJsonField(c.colors) }));
    moveTargets = kinds.map((k, i) => ({ kind: k, rows: all[i].filter(r => k !== kind || r.id !== id) }));
    const still = new Set(cards.map(c => c.id));
    [...selected].forEach(copyId => { if (!still.has(copyId)) selected.delete(copyId); });
    render();
  }

  el(`${kind}-fields`).innerHTML = form.html();
  el(`save-${kind}`).addEventListener('click', async () => {
    const done = await write('edit-error', async () => {
      const data = form.read();
      if (!data.name) throw new Error('Name is required');
      await request(api, 'PUT', data);
    });
    if (done) el(`${kind}-modal`).classList.remove('active');
  });
  cardEntry(el('picker-search'), {
    listId: 'picker-dropdown',
    search: searchOwnedCards,
    onPick: row => {
      picked.set(row.key, row);
      el('picker-search').value = '';
      renderPicked();
    },
  });
  el('picker-cards').addEventListener('click', e => {
    const item = e.target.closest('.picker-card');
    if (!item) return;
    picked.delete(item.dataset.key);
    renderPicked();
  });
  el('add-picked').addEventListener('click', addPicked);
  document.querySelectorAll('[data-close]').forEach(b =>
    b.addEventListener('click', () => b.closest('.modal-backdrop').classList.remove('active')));

  load().catch(e => {
    el('main').innerHTML = `<p class="error">${esc(e.message)}</p>`;
    throw e;
  });

  return {
    request,
    card: copyId => cards.find(c => c.id === copyId),
    row: () => container,
    redraw,
    isRedrawing: () => redrawing,
  };
}
