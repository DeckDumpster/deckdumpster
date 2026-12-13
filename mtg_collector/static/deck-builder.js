// What fills an empty deck, in either view.
const ADD_CARD_ACTION = {label: 'Add Card', onclick: "document.getElementById('add-card-btn').click()"};
const CLEAR_FILTER_ACTION = {label: 'Clear filters', onclick: "const s = document.getElementById('filter-status'); s.value = 'all'; s.dispatchEvent(new Event('change'))"};

/* deck-builder.js — Unified deck builder + detail page */
(async function() {
  const root = document.getElementById('deck-builder-root');
  const pathParts = window.location.pathname.split('/').filter(Boolean);

  // Accept /deck-builder, /deck-builder/123, /decks/123
  let deckId = null;
  if (pathParts[0] === 'deck-builder' && pathParts.length > 1) deckId = pathParts[1];
  else if (pathParts[0] === 'decks' && pathParts.length > 1) deckId = pathParts[1];

  // State — declared before loadBuilder call to avoid temporal dead zone
  let currentZone = 'mainboard';
  let currentView = localStorage.getItem('deckDetailView') || 'list';
  const COL_MIN = CARD_GRID_COL_MIN, COL_MAX = CARD_GRID_COL_MAX;
  let gridCols = loadGridCols('deckDetailGridCols');
  let basicsOpen = false;
  let statusFilter = 'all';
  let gridShown = [];
  let selectedCardIds = new Set();
  let pickerSelected = new Set();
  let cardModal = null;

  if (deckId) {
    await loadBuilder(deckId);
  } else {
    showCreateForm();
  }

  // ── Create mode ──

  function showCreateForm() {
    root.innerHTML = `
      <div class="builder-create">
        <h2>New Commander Deck</h2>
        <div class="form-group">
          <label>Commander</label>
          <input type="text" id="cmd-input" placeholder="Search your collection..." autocomplete="off">
          <div class="autocomplete-list" id="cmd-autocomplete" style="display:none"></div>
        </div>
        <div class="form-group">
          <label>Deck State</label>
          <select id="deck-state">
            <option value="idea">Idea</option>
            <option value="ready">Ready</option>
            <option value="constructed">Constructed</option>
          </select>
        </div>
        <button id="create-btn" disabled>Create Deck</button>
      </div>`;

    const input = document.getElementById('cmd-input');
    const acList = document.getElementById('cmd-autocomplete');
    const createBtn = document.getElementById('create-btn');
    let selectedCommander = null;
    let debounceTimer = null;

    input.addEventListener('input', () => {
      clearTimeout(debounceTimer);
      selectedCommander = null;
      createBtn.disabled = true;
      const q = input.value.trim();
      if (q.length < 2) { acList.style.display = 'none'; return; }
      debounceTimer = setTimeout(() => fetchCommanders(q), 250);
    });

    async function fetchCommanders(q) {
      const res = await fetch('/api/deck-builder/commanders?q=' + encodeURIComponent(q));
      const data = await res.json();
      if (!data.length) { acList.style.display = 'none'; return; }
      acList.innerHTML = data.map(c => `
        <div class="autocomplete-item" data-oracle='${esc(JSON.stringify(c))}'>
          <span>${esc(c.name)}</span>
          <span class="mana-icons">${renderMana(c.mana_cost)}</span>
        </div>`).join('');
      acList.style.display = 'block';
      acList.querySelectorAll('.autocomplete-item').forEach(el => {
        el.addEventListener('click', () => {
          selectedCommander = JSON.parse(el.dataset.oracle);
          input.value = selectedCommander.name;
          acList.style.display = 'none';
          createBtn.disabled = false;
        });
      });
    }

    document.addEventListener('click', (e) => {
      if (!e.target.closest('.form-group')) acList.style.display = 'none';
    });

    createBtn.addEventListener('click', async () => {
      if (!selectedCommander) return;
      createBtn.disabled = true;
      createBtn.textContent = 'Creating...';
      const deckState = document.getElementById('deck-state').value;
      const res = await fetch('/api/deck-builder', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          commander_oracle_id: selectedCommander.oracle_id,
          commander_printing_id: selectedCommander.printing_id,
          state: deckState,
        }),
      });
      const deck = await res.json();
      if (deck.error) {
        createBtn.textContent = 'Create Deck';
        createBtn.disabled = false;
        alert(deck.error);
        return;
      }
      const newDeckId = deck.id || deck.deck_id;
      history.pushState(null, '', '/decks/' + newDeckId);
      document.title = deck.name + ' — Deck Builder';
      await loadBuilder(newDeckId);
    });
  }

  // ── Builder mode ──

  // Note: using window property instead of closure let — headless Chromium
  // hangs when assigning large parsed JSON to closure variables in async IIFEs

  async function loadBuilder(id) {
    root.innerHTML = '<div class="loading-state"><span class="spinner"></span> Loading deck...</div>';
    const res = await fetch('/api/deck-builder/' + id);
    const data = await res.json();
    if (data.error) {
      root.innerHTML = '<div class="loading-state">' + esc(data.error) + '</div>';
      return;
    }
    window._builderData = data;
    document.title = data.deck.name + ' — Deck Builder';

    // Also fetch flat card data for grid view + zone counts
    const cardsRes = await fetch('/api/decks/' + id + '/cards');
    window._deckCards = await cardsRes.json();

    // Default view: grid for small decks, list for large
    let totalCards = 0;
    for (const g of Object.values(data.groups)) for (const c of g) totalCards += (c.quantity || 1);
    if (!localStorage.getItem('deckDetailView')) {
      currentView = totalCards < 25 ? 'grid' : 'list';
    }

    renderBuilder(data);

    const pendingFlash = sessionStorage.getItem('deck-flash');
    if (pendingFlash) {
      sessionStorage.removeItem('deck-flash');
      showFlash(pendingFlash);
    }
  }

  function showFlash(msg) {
    const el = document.createElement('div');
    el.className = 'deck-flash';
    el.id = 'deck-flash';
    el.textContent = msg;
    root.insertBefore(el, root.firstChild);
    setTimeout(() => {
      el.classList.add('deck-flash-fade');
      setTimeout(() => el.remove(), 400);
    }, 4000);
  }

  function renderBuilder(data) {
    const { deck, commander, groups } = data;
    const previewImg = commander && commander.image_uri
      ? commander.image_uri.replace('/large/', '/normal/')
      : '';
    const previewName = commander ? commander.name : (deck.origin_theme || deck.name);
    const isCommander = deck.format === 'commander';
    const deckSize = isCommander ? 100 : 20;

    let totalCards = 0;
    for (const g of Object.values(groups)) for (const c of g) totalCards += (c.quantity || 1);

    // Compute zone counts from flat card data
    const allCards = window._deckCards || [];
    const zoneCounts = { mainboard: 0, sideboard: 0, commander: 0 };
    allCards.forEach(c => { if (zoneCounts[c.deck_zone] !== undefined) zoneCounts[c.deck_zone] += (c.quantity || 1); });

    root.innerHTML = `
      <div class="builder-layout">
        ${cardPreviewHtml(previewImg, previewName)}
        <div class="deck-list">
          <div class="deck-header">
            <h2>${esc(deck.name)}</h2>
            <span class="card-count">${totalCards}/${deckSize}</span>
            <span class="total-value">${formatPrice(deck.total_value)}</span>
            <span class="state-badge state-${deck.state || 'idea'}">${({'idea':'Idea','ready':'Ready','constructed':'Constructed'})[deck.state] || deck.state || 'Idea'}</span>
            ${deck.deck_group ? `<a class="deck-group-link" id="deck-group-link" href="/deck-groups/${deck.deck_group_id}">${esc(deck.deck_group)}</a>` : ''}
            <div class="header-actions">
              <button class="edit-btn" id="edit-deck-btn">Edit</button>
              <button class="add-btn" id="add-card-btn">+ Add Card</button>
              <button class="edit-btn" id="btn-share-deck">Share</button>
              <button class="edit-btn" id="btn-import-expected">Import Expected</button>
              ${deck.state !== 'constructed' ? '<button class="add-btn" id="btn-materialize">Materialize</button>' : ''}
              <button class="add-btn" id="btn-acquire" style="display:none">Add to Collection</button>
              <button class="delete-btn" id="delete-deck-btn">Delete</button>
            </div>
          </div>

          <div class="zone-bar">
            <div class="zone-tabs" id="zone-tabs">
              <div class="tab ${currentZone === 'mainboard' ? 'active' : ''}" data-zone="mainboard">Mainboard <span id="count-mainboard">(${zoneCounts.mainboard})</span></div>
              <div class="tab ${currentZone === 'sideboard' ? 'active' : ''}" data-zone="sideboard">Sideboard <span id="count-sideboard">(${zoneCounts.sideboard})</span></div>
              <div class="tab ${currentZone === 'commander' ? 'active' : ''}" data-zone="commander">Commander <span id="count-commander">(${zoneCounts.commander})</span></div>
            </div>
            <div class="cards-toolbar">${cardStatusSelectHtml(statusFilter)}</div>
            <div class="view-controls">
              ${viewToggleHtml(currentView)}
              ${gridColControlHtml(gridCols, currentView !== 'grid')}
            </div>
          </div>

          <div id="type-groups" style="${currentView === 'list' ? '' : 'display:none'}">${renderList()}</div>
          <div class="deck-grid" id="deck-grid" style="${currentView === 'grid' ? '' : 'display:none'}"></div>

          <div class="completeness-section" id="completeness-section" style="display:none">
            <div class="completeness-header" id="completeness-header">
              <h3 id="completeness-title">Expected Cards <span id="completeness-summary"></span></h3>
              <span id="completeness-toggle">&#9660;</span>
            </div>
            <div class="completeness-body" id="completeness-body"></div>
          </div>
        </div>
      </div>

      <!-- Edit Deck Modal -->
      <div class="modal-backdrop" id="deck-modal">
        <div class="edit-modal">
          <h3 id="modal-title">Edit Deck</h3>
          <div class="form-group">
            <label>Commander</label>
            <select id="f-commander"></select>
          </div>
          <div class="form-group">
            <label>Name *</label>
            <input type="text" id="f-name" placeholder="My Commander Deck">
          </div>
          <div class="form-group">
            <label>Format</label>
            <select id="f-format">
              <option value="">-- None --</option>
              <option value="commander">Commander / EDH</option>
              <option value="jumpstart">Jumpstart</option>
              <option value="standard">Standard</option>
              <option value="modern">Modern</option>
              <option value="pioneer">Pioneer</option>
              <option value="legacy">Legacy</option>
              <option value="vintage">Vintage</option>
              <option value="pauper">Pauper</option>
            </select>
          </div>
          <div class="form-group">
            <label>Description</label>
            <textarea id="f-description" rows="2"></textarea>
          </div>
          <div class="form-group">
            <label>State</label>
            <select id="f-deck-state">
              <option value="idea">Idea</option>
              <option value="ready">Ready</option>
              <option value="constructed">Constructed</option>
            </select>
          </div>
          <div class="form-group">
            <label><input type="checkbox" id="f-precon"> Preconstructed deck</label>
          </div>
          <div class="precon-fields" id="precon-fields" style="display:none">
            <div class="form-group">
              <label>Origin Set</label>
              <select id="f-origin-set">
                <option value="">-- None --</option>
                <option value="jmp">Jumpstart (JMP)</option>
                <option value="j22">Jumpstart 2022 (J22)</option>
                <option value="j25">Jumpstart 2025 (J25)</option>
              </select>
            </div>
            <div class="form-group">
              <label>Theme</label>
              <input type="text" id="f-origin-theme" placeholder="e.g. Goblins, Angels">
            </div>
            <div class="form-group">
              <label>Variation</label>
              <input type="number" id="f-origin-variation" min="1" max="4" placeholder="1-4">
            </div>
          </div>
          <div class="form-group">
            <label>Sleeve Color</label>
            <input type="text" id="f-sleeve" placeholder="e.g. black dragon shield matte">
          </div>
          <div class="form-group">
            <label>Deck Box</label>
            <input type="text" id="f-deckbox" placeholder="e.g. Ultimate Guard Boulder 100+">
          </div>
          <div class="form-group">
            <label>Storage Location</label>
            <input type="text" id="f-location" placeholder="e.g. shelf 2, left side">
          </div>
          <div class="form-group">
            <label>Deck Group</label>
            <select id="f-deck-group"><option value="">No group</option></select>
          </div>
          <div class="form-actions">
            <button id="btn-save-deck">Save</button>
            <button class="secondary" id="btn-cancel-edit">Cancel</button>
          </div>
        </div>
      </div>

      <!-- Add Cards Modal (detail-style picker) -->
      <div class="modal-backdrop" id="add-cards-modal">
        <div class="edit-modal">
          <h3>Add Cards to Deck</h3>
          <div class="form-group">
            <label>Zone</label>
            <select id="add-zone">
              <option value="mainboard">Mainboard</option>
              <option value="sideboard">Sideboard</option>
              <option value="commander">Commander</option>
            </select>
          </div>
          <div class="form-group">
            <label>Search your collection</label>
            <input type="text" id="picker-search" placeholder="Search by name...">
          </div>
          <div class="picker-cards" id="picker-cards"></div>
          <div class="form-actions">
            <button id="btn-add-picker">Add Selected</button>
            <button class="secondary" id="btn-cancel-add">Cancel</button>
          </div>
        </div>
      </div>

      <!-- Expected List Import Modal -->
      <div class="modal-backdrop" id="expected-modal">
        <div class="edit-modal">
          <h3>Import Expected Card List</h3>
          <div class="form-group">
            <label>Paste decklist (one card per line)</label>
            <textarea id="f-expected-list" rows="10" placeholder="1 Goblin Bushwhacker (ZEN) 125&#10;1 Raging Goblin (M10) 153&#10;6 Mountain (JMP) 62"></textarea>
          </div>
          <div id="expected-errors" style="color:#e74c3c;font-size:0.85rem;margin-bottom:8px"></div>
          <div class="form-actions">
            <button id="btn-import-expected-confirm">Import</button>
            <button class="secondary" id="btn-cancel-expected">Cancel</button>
          </div>
        </div>
      </div>

      ${swapModalHtml()}`;

    // Init card modal
    if (!cardModal) cardModal = createCardModal();

    // Wire up zone tabs
    document.querySelectorAll('#zone-tabs .tab').forEach(tab => {
      tab.addEventListener('click', () => switchZone(tab.dataset.zone));
    });

    // Wire up the status filter
    document.getElementById('filter-status').addEventListener('change', e => {
      statusFilter = e.target.value;
      redrawCards();
    });

    // Wire up view toggle
    document.getElementById('view-list-btn').addEventListener('click', () => {
      currentView = 'list';
      localStorage.setItem('deckDetailView', 'list');
      updateView();
    });
    document.getElementById('view-grid-btn').addEventListener('click', () => {
      currentView = 'grid';
      localStorage.setItem('deckDetailView', 'grid');
      updateView();
    });
    document.getElementById('col-minus').addEventListener('click', () => {
      if (gridCols > COL_MIN) { gridCols--; applyGridCols(); renderGrid(); }
    });
    document.getElementById('col-plus').addEventListener('click', () => {
      if (gridCols < COL_MAX) { gridCols++; applyGridCols(); renderGrid(); }
    });

    // List view: hover preview in the left panel
    const typeGroupsEl = document.getElementById('type-groups');
    attachCardPreview(document.querySelector('.card-preview'), typeGroupsEl, previewImg, previewName, '.card-row');

    // Swap printing (list view)
    typeGroupsEl.addEventListener('click', async (e) => {
      const swapBtn = e.target.closest('.swap-btn');
      if (!swapBtn) return;
      showSwapModal(deck.id, swapBtn.dataset.printingId, swapBtn.dataset.oracleId);
    });

    // Basic lands row of a cube's pack (list and grid). Bound to elements this render
    // rebuilt, so a reload never leaves a second listener on them.
    for (const el of [typeGroupsEl, document.getElementById('deck-grid')]) {
      el.addEventListener('click', (e) => {
        if (!e.target.closest('.basics-toggle')) return;
        basicsOpen = !basicsOpen;
        redrawCards();
      });
    }

    // Adjust card quantity (+/-)
    typeGroupsEl.addEventListener('click', async (e) => {
      const btn = e.target.closest('.qty-btn');
      if (!btn) return;
      const delta = parseInt(btn.dataset.delta, 10);
      const pid = btn.dataset.printingId;
      const zone = btn.dataset.zone || 'mainboard';
      const res = await fetch('/api/decks/' + deck.id + '/cards/quantity', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ printing_id: pid, zone, delta }),
      });
      const result = await res.json();
      if (result.error) { alert(result.error); return; }
      await loadBuilder(deck.id);
    });

    // Grid view: click for card modal
    document.getElementById('deck-grid').addEventListener('click', (e) => {
      const card = e.target.closest('.grid-card');
      if (!card) return;
      const idx = parseInt(card.dataset.idx);
      if (gridShown[idx]) cardModal.show(gridShown[idx]);
    });

    // Add card button
    const addBtn = document.getElementById('add-card-btn');
    if (addBtn) {
      addBtn.addEventListener('click', () => showAddCardsModal(deck.id));
    }

    // Edit deck
    document.getElementById('edit-deck-btn').addEventListener('click', () => showEditModal(deck));

    // Share deck as collection URL
    document.getElementById('btn-share-deck').addEventListener('click', () => {
      const allCards = window._deckCards || [];
      const pairs = allCards.map(c => c.set_code + ':' + c.collector_number);
      const url = window.location.origin + '/collection?cards=' + pairs.join(',') + '&view=grid';
      navigator.clipboard.writeText(url).then(() => {
        const btn = document.getElementById('btn-share-deck');
        btn.textContent = 'Copied!';
        setTimeout(() => { btn.textContent = 'Share'; }, 2000);
      });
    });

    // Import expected list
    document.getElementById('btn-import-expected').addEventListener('click', showExpectedModal);

    // Delete deck
    document.getElementById('delete-deck-btn').addEventListener('click', async () => {
      if (!confirm(`Delete "${deck.name}"? Cards will be unassigned but not deleted.`)) return;
      await fetch('/api/decks/' + deck.id, { method: 'DELETE' });
      window.location.href = '/decks';
    });

    // Materialize idea/ready deck to constructed
    const materializeBtn = document.getElementById('btn-materialize');
    if (materializeBtn) {
      materializeBtn.addEventListener('click', async () => {
        materializeBtn.disabled = true;
        materializeBtn.textContent = 'Materializing...';
        try {
          const res = await fetch('/api/decks/' + deck.id + '/materialize', { method: 'POST' });
          const result = await res.json();
          if (result.error) {
            alert('Error: ' + result.error);
            materializeBtn.disabled = false;
            materializeBtn.textContent = 'Materialize';
            return;
          }
          let flashMsg = 'Matched ' + result.total_matched + ' card(s).';
          if (result.total_missing > 0) {
            flashMsg += ' ' + result.total_missing + ' missing: ' +
              result.missing.map(function(m) { return m.name + ' (' + (m.short || m.expected) + ' short)'; }).join(', ');
          }
          sessionStorage.setItem('deck-flash', flashMsg);
          window.location.reload();
        } catch (err) {
          alert('Materialize failed: ' + err.message);
          materializeBtn.disabled = false;
          materializeBtn.textContent = 'Materialize';
        }
      });
    }

    // Add to Collection button
    const acquireBtn = document.getElementById('btn-acquire');
    acquireBtn.addEventListener('click', async () => {
      acquireBtn.disabled = true;
      try {
        const expRes = await fetch('/api/decks/' + deck.id + '/expected');
        const expected = await expRes.json();
        const count = expected.reduce((s, c) => s + (c.quantity || 1), 0);

        const prevRes = await fetch('/api/decks/' + deck.id + '/acquire');
        const preview = prevRes.ok ? await prevRes.json() : { previous: [] };
        const previous = preview.previous || [];

        if (previous.length > 0) {
          const last = previous[0];
          const lastDate = last.created_at ? last.created_at.substring(0, 10) : '(unknown)';
          showAcquireWarning(
            `You already added this deck's cards on ${lastDate} (${last.card_count} cards). Add another ${count}?`,
            acquireBtn,
            () => doAcquire(deck.id, count, acquireBtn)
          );
          return;
        }

        doAcquire(deck.id, count, acquireBtn);
      } catch (err) {
        alert('Add to Collection failed: ' + err.message);
        acquireBtn.disabled = false;
        acquireBtn.textContent = 'Add to Collection';
      }
    });

    function showAcquireWarning(msg, acquireBtn, onConfirm) {
      const existing = document.getElementById('acquire-warning');
      if (existing) existing.remove();
      const el = document.createElement('div');
      el.id = 'acquire-warning';
      el.className = 'acquire-warning';
      el.innerHTML = `<span class="acquire-warning-msg">${esc(msg)}</span>` +
        `<button id="acquire-confirm-btn" class="add-btn">Add anyway</button>` +
        `<button id="acquire-cancel-btn" class="edit-btn">Cancel</button>`;
      acquireBtn.insertAdjacentElement('afterend', el);
      document.getElementById('acquire-confirm-btn').addEventListener('click', () => {
        el.remove();
        onConfirm();
      });
      document.getElementById('acquire-cancel-btn').addEventListener('click', () => {
        el.remove();
        acquireBtn.disabled = false;
      });
    }

    async function doAcquire(deckId, count, acquireBtn) {
      acquireBtn.textContent = 'Adding...';
      try {
        const res = await fetch('/api/decks/' + deckId + '/acquire', { method: 'POST' });
        const result = await res.json();
        if (result.error) {
          alert('Error: ' + result.error);
          acquireBtn.disabled = false;
          acquireBtn.textContent = 'Add to Collection';
          return;
        }
        sessionStorage.setItem('deck-flash', 'Added ' + result.cards_added + ' card(s) to your collection.');
        window.location.reload();
      } catch (err) {
        alert('Add to Collection failed: ' + err.message);
        acquireBtn.disabled = false;
        acquireBtn.textContent = 'Add to Collection';
      }
    }

    // Modal buttons
    document.getElementById('btn-save-deck').addEventListener('click', () => saveDeck(deck.id));
    document.getElementById('btn-cancel-edit').addEventListener('click', () => closeModal('deck-modal'));
    document.getElementById('btn-add-picker').addEventListener('click', () => addSelectedPickerCards(deck.id));
    document.getElementById('btn-cancel-add').addEventListener('click', () => closeModal('add-cards-modal'));
    document.getElementById('btn-import-expected-confirm').addEventListener('click', () => importExpectedList(deck.id));
    document.getElementById('btn-cancel-expected').addEventListener('click', () => closeModal('expected-modal'));
    document.getElementById('btn-cancel-swap').addEventListener('click', () => closeModal('swap-modal'));

    // Precon checkbox toggle
    document.getElementById('f-precon').addEventListener('change', function() {
      document.getElementById('precon-fields').style.display = this.checked ? '' : 'none';
    });

    // Picker search
    document.getElementById('picker-search').addEventListener('input', searchPickerCards);

    // Close modals on backdrop click
    document.querySelectorAll('.modal-backdrop').forEach(el => {
      el.addEventListener('click', e => {
        if (e.target === el) el.classList.remove('active');
      });
    });

    // Completeness
    document.getElementById('completeness-header').addEventListener('click', toggleCompleteness);

    // Apply grid cols and render initial view
    applyGridCols();
    updateDeckCards();
    loadCompleteness(deck);
  }

  function updateDeckCards() {
    if (currentView === 'grid') renderGrid();
  }

  function redrawCards() {
    document.getElementById('type-groups').innerHTML = renderList();
    updateDeckCards();
  }

  // ── What the list shows: the deck's cards, narrowed by the status filter ──

  // `rows` are the lines and `extras` the held copies not on the plan.  A deck with no
  // plan has only what it holds, all of it Held.  A planned deck adds what the server
  // says of each line (data.plan): a constructed deck lists its copies plus a row of 0
  // for a line it holds none of, another deck its planned lines.
  function deckView() {
    const { plan, deck } = window._builderData;
    const cards = window._deckCards || [];
    const shown = (list, extra) => list.filter(c => cardStatusMatches(c, statusFilter, extra));
    if (!plan) {
      return { rows: shown(cards.map(c => ({ ...c, counts: { short: 0, to_buy: 0 } })), false), extras: [] };
    }
    const lineKey = (c, zone) => c.oracle_id + '|' + zone;
    const lines = new Map(plan.lines.map(l => [lineKey(l, l.zone), l]));
    // One row per printing and zone, counting its copies.
    const byPrinting = list => {
      const rows = new Map();
      for (const c of list) {
        const key = c.printing_id + '|' + c.deck_zone;
        if (rows.has(key)) rows.get(key).quantity += c.quantity || 1;
        else rows.set(key, { ...c, quantity: c.quantity || 1 });
      }
      return [...rows.values()];
    };
    let listed = cards, off = plan.not_on_list.map(c => ({ ...c, deck_zone: c.zone, quantity: 1 }));
    const constructed = deck.state === 'constructed';
    if (constructed) {
      // Its cards are its copies, ordered ones included; one past its line's quantity
      // or with no line is not on the list.  A row with no collection entry is no copy.
      const extraIds = new Set(plan.not_on_list.map(c => c.copy_id));
      const copies = cards.filter(c => c.id != null);
      const isOff = c => extraIds.has(c.id) || !lines.has(lineKey(c, c.deck_zone));
      listed = copies.filter(c => !isOff(c));
      off = copies.filter(isOff);
    }
    let rows = byPrinting(listed);
    if (constructed) {
      const filled = new Set(rows.map(c => lineKey(c, c.deck_zone)));
      rows = rows.concat(plan.lines.filter(l => !filled.has(lineKey(l, l.zone)))
        .map(l => ({ ...l, deck_zone: l.zone, quantity: 0 }))).sort(cardByName);
    }
    // Every printing's row of a line matches the filter by the line's counts, and
    // one of them says them.
    const said = new Set();
    rows = rows.map(c => {
      const key = lineKey(c, c.deck_zone);
      const counts = lines.get(key).counts;
      const badges = said.has(key) ? [] : cardBadgeList({ counts }, false);
      said.add(key);
      return { ...c, counts, badges };
    });
    const extras = byPrinting(off).map(c => ({ ...c, badges: cardBadgeList(c, true) }));
    return { rows: shown(rows, false), extras: shown(extras, true) };
  }

  function renderList() {
    const { groups, commander, deck, plan } = window._builderData;
    const { rows, extras } = deckView();
    const commanderShown = commander && (statusFilter === 'all' || rows.some(c => c.oracle_id === commander.oracle_id));
    let shownGroups = groups;
    if (plan) {
      shownGroups = {};
      for (const type of CARD_TYPE_ORDER) {
        const cards = rows.filter(c => cardTypeGroup(c.type_line) === type);
        if (cards.length) shownGroups[type] = cards;
      }
    } else if (!rows.length) {
      shownGroups = {};
    }
    let html = renderGroups(shownGroups, commanderShown ? commander : null, deck);
    if (extras.length) {
      const controls = deck.state === 'constructed';
      html += `<div class="type-group extras">${typeGroupHeaderHtml('Held, not on the list', extras.reduce((n, c) => n + c.quantity, 0))}
        ${extras.map(c => deckRowHtml(c, false, controls)).join('')}</div>`;
    }
    return html || noCardsState('No cards yet.');
  }

  // An empty list is either the deck's (or zone's) own, or the status filter's doing.
  function noCardsState(sentence) {
    return statusFilter === 'all'
      ? emptyState(sentence, ADD_CARD_ACTION)
      : emptyState('No matching cards yet.', CLEAR_FILTER_ACTION);
  }

  function switchZone(zone) {
    currentZone = zone;
    document.querySelectorAll('#zone-tabs .tab').forEach(t => {
      t.classList.toggle('active', t.dataset.zone === zone);
    });
    updateDeckCards();
  }

  function updateView() {
    document.getElementById('view-list-btn').classList.toggle('active', currentView === 'list');
    document.getElementById('view-grid-btn').classList.toggle('active', currentView === 'grid');
    document.getElementById('grid-size-wrap').style.display = currentView === 'grid' ? '' : 'none';
    document.getElementById('type-groups').style.display = currentView === 'list' ? '' : 'none';
    document.getElementById('deck-grid').style.display = currentView === 'grid' ? '' : 'none';
    if (currentView === 'grid') renderGrid();
  }

  function applyGridCols() {
    showGridCols(gridCols);
    localStorage.setItem('deckDetailGridCols', gridCols);
  }

  function renderGrid() {
    const container = document.getElementById('deck-grid');
    const { plan, deck } = window._builderData;
    const view = deckView();
    const inZone = list => list.filter(c => c.deck_zone === currentZone);
    const lines = inZone(view.rows), extras = inZone(view.extras);
    const cards = lines.concat(extras);
    gridShown = cards;
    if (cards.length === 0) {
      container.style.display = '';
      container.innerHTML = noCardsState('No cards in this zone yet.');
      return;
    }
    const opts = { qtyHtml: c => (c.quantity ?? 1) !== 1 ? `<span class="grid-qty">${c.quantity}x</span>` : '' };
    if (plan) {
      opts.badgesHtml = c => `<div class="tile-badges">${lineBadgesHtml(c.badges)}</div>`;
    }
    const collapse = !!deck.cube_id;
    const basics = collapse ? lines.filter(isBasicLand) : [];
    if (!basics.length && !extras.length) { renderCardGrid(container, cards, gridCols, opts); return; }
    // A cube's pack: its basic lands are one row, collapsed until asked for.  Copies
    // not on the list follow under their own heading.
    container.style.display = '';
    const spells = lines.filter(c => !basics.includes(c));
    const sections = [['grid-spells', spells], ['grid-basics', basicsOpen ? basics : []], ['grid-extras', extras]];
    container.innerHTML = '<div id="grid-spells"></div>'
      + (basics.length ? `<div class="type-group basics">${basicsToggleHtml(basics.reduce((n, c) => n + c.quantity, 0), basicsOpen)}</div>` : '')
      + (basics.length && basicsOpen ? '<div id="grid-basics"></div>' : '')
      + (extras.length ? `<div class="type-group extras">${typeGroupHeaderHtml('Held, not on the list', extras.reduce((n, c) => n + c.quantity, 0))}<div id="grid-extras"></div></div>` : '');
    for (const [id, set] of sections) {
      if (!set.length) continue;
      const el = document.getElementById(id);
      renderCardGrid(el, set, gridCols, opts);
      [...el.children].forEach((tile, i) => { tile.dataset.idx = cards.indexOf(set[i]); });
    }
  }

  function renderGroups(groups, commander, deck) {
    const showSwap = deck && deck.state !== 'constructed';
    let html = '';
    // Show commander first if present
    if (commander) {
      html += `<div class="type-group">
        <div class="type-group-header">Commander</div>
        <div class="card-row" data-image-uri="${esc(commander.image_uri || '')}" data-card-name="${esc(commander.name)}">
          <span class="card-name"><a href="/card/${esc(commander.set_code)}/${esc(commander.collector_number)}">${esc(commander.name)}</a></span>
          <span class="mana-icons">${renderMana(commander.mana_cost)}</span>
        </div>
      </div>`;
    }
    // A cube's pack collapses its basic lands into one row; the group counts still hold them.
    const collapse = !!(deck && deck.cube_id);
    let basics = [];
    for (const [type, cards] of Object.entries(groups)) {
      let typeTotal = 0;
      for (const c of cards) typeTotal += (c.quantity ?? 1);
      const shown = collapse ? cards.filter(c => !isBasicLand(c)) : cards;
      if (collapse) basics = basics.concat(cards.filter(isBasicLand));
      html += `<div class="type-group">
        ${typeGroupHeaderHtml(type, typeTotal)}`;
      for (const c of shown) html += deckRowHtml(c, showSwap);
      html += '</div>';
    }
    if (basics.length) {
      html += `<div class="type-group basics">${basicsToggleHtml(basics.reduce((n, c) => n + (c.quantity ?? 1), 0), basicsOpen)}`;
      if (basicsOpen) for (const c of basics) html += deckRowHtml(c, showSwap);
      html += '</div>';
    }
    return html;
  }

  // A row of a planned deck (one with counts and a plan) says what its line lacks.
  function deckRowHtml(c, showSwap, controls = true) {
    const qty = c.quantity ?? 1;
    const zone = c.deck_zone || 'mainboard';
    const pid = c.printing_id || '';
    let swapBtn = '';
    if (showSwap && pid && c.oracle_id) {
      swapBtn = `<button class="swap-btn" data-printing-id="${pid}" data-oracle-id="${c.oracle_id}" title="Swap printing">&#x21c4;</button>`;
    }
    const qtyControls = pid && controls ? `<span class="qty-controls">`
      + `<button class="qty-btn" data-delta="-1" data-printing-id="${pid}" data-zone="${zone}" title="Remove one" ${qty ? '' : 'disabled'}>&minus;</button>`
      + `<span class="qty-count">${qty}</span>`
      + `<button class="qty-btn" data-delta="1" data-printing-id="${pid}" data-zone="${zone}" title="Add one">&plus;</button>`
      + `</span>` : '';
    const badges = c.badges?.length ? `<span class="cube-badges">${lineBadgesHtml(c.badges)}</span>` : '';
    return `<div class="card-row${badges ? ' badged-line' : ''}" data-image-uri="${esc(c.image_uri || '')}" data-card-name="${esc(c.name)}">
      <span class="card-name"><a href="/card/${esc(c.set_code)}/${esc(c.collector_number)}">${esc(c.name)}</a></span>
      <span class="mana-icons">${renderMana(c.mana_cost)}</span>
      ${badges}${swapBtn}${qtyControls}
    </div>`;
  }

  // ── Edit Deck Modal ──

  async function showEditModal(deck) {
    document.getElementById('modal-title').textContent = 'Edit Deck';
    const groups = await (await fetch('/api/deck-groups')).json();
    document.getElementById('f-deck-group').innerHTML = '<option value="">No group</option>' +
      groups.map(g => `<option value="${esc(g.name)}">${esc(g.name)}</option>`).join('');
    document.getElementById('f-deck-group').value = deck.deck_group || '';

    // Commander dropdown — populated from cards in the deck
    const cmdSelect = document.getElementById('f-commander');
    const allCards = window._deckCards || [];
    // Dedupe by oracle_id, keeping first occurrence
    const seen = new Set();
    const uniqueCards = allCards.filter(c => {
      if (seen.has(c.oracle_id)) return false;
      seen.add(c.oracle_id);
      return true;
    });
    uniqueCards.sort((a, b) => a.name.localeCompare(b.name));
    cmdSelect.innerHTML = '<option value="">-- None --</option>' +
      uniqueCards.map(c =>
        `<option value="${esc(c.oracle_id)}|${esc(c.printing_id)}">${esc(c.name)}</option>`
      ).join('');
    // Pre-select current commander
    if (deck.commander_oracle_id) {
      const match = uniqueCards.find(c => c.oracle_id === deck.commander_oracle_id);
      if (match) cmdSelect.value = match.oracle_id + '|' + match.printing_id;
    }
    document.getElementById('f-name').value = deck.name || '';
    document.getElementById('f-format').value = deck.format || '';
    document.getElementById('f-description').value = deck.description || '';
    document.getElementById('f-deck-state').value = deck.state || 'idea';
    document.getElementById('f-precon').checked = !!deck.is_precon;
    document.getElementById('f-origin-set').value = deck.origin_set_code || '';
    document.getElementById('f-origin-theme').value = deck.origin_theme || '';
    document.getElementById('f-origin-variation').value = deck.origin_variation || '';
    document.getElementById('precon-fields').style.display = deck.is_precon ? '' : 'none';
    document.getElementById('f-sleeve').value = deck.sleeve_color || '';
    document.getElementById('f-deckbox').value = deck.deck_box || '';
    document.getElementById('f-location').value = deck.storage_location || '';
    document.getElementById('deck-modal').classList.add('active');
  }

  async function saveDeck(deckId) {
    const data = {
      name: document.getElementById('f-name').value.trim(),
      format: document.getElementById('f-format').value || null,
      description: document.getElementById('f-description').value.trim() || null,
      state: document.getElementById('f-deck-state').value,
      is_precon: document.getElementById('f-precon').checked,
      sleeve_color: document.getElementById('f-sleeve').value.trim() || null,
      deck_box: document.getElementById('f-deckbox').value.trim() || null,
      storage_location: document.getElementById('f-location').value.trim() || null,
      deck_group: document.getElementById('f-deck-group').value || null,
      origin_set_code: document.getElementById('f-origin-set').value || null,
      origin_theme: document.getElementById('f-origin-theme').value.trim() || null,
      origin_variation: document.getElementById('f-origin-variation').value ? parseInt(document.getElementById('f-origin-variation').value) : null,
    };
    const cmdVal = document.getElementById('f-commander').value;
    if (cmdVal) {
      const [oid, pid] = cmdVal.split('|');
      data.commander_oracle_id = oid;
      data.commander_printing_id = pid;
    } else {
      data.commander_oracle_id = null;
      data.commander_printing_id = null;
    }
    if (!data.name) { alert('Name is required'); return; }

    const res = await fetch('/api/decks/' + deckId, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    });
    if (!res.ok) { alert('Save failed: ' + await res.text()); return; }
    closeModal('deck-modal');
    await loadBuilder(deckId);
  }

  // ── Add Cards Modal (detail-style picker) ──

  function showAddCardsModal(deckId) {
    pickerSelected.clear();
    document.getElementById('picker-search').value = '';
    document.getElementById('picker-cards').innerHTML =
      '<div style="padding:12px;color:var(--text-secondary);">Type to search your collection...</div>';
    document.getElementById('add-cards-modal').classList.add('active');
  }

  // The picker takes the same page semantics as the collection, then filters
  // what it got: it drops copies already in a deck or binder (or, for a
  // hypothetical deck, duplicate printings). So a full 250-row page can leave
  // very few rows to show.
  //
  // That is why this keeps fetching until enough rows survive the filter
  // instead of rendering one page and stopping. Search "Lightning Bolt", own
  // 300 copies with the first 250 all assigned, and stopping at page one
  // reports "No unassigned copies found" while a free copy sits on page two —
  // telling the user they own nothing free when they do, which is the one
  // question this picker exists to answer. Over-fetching only costs latency;
  // under-fetching is wrong. The cap bounds the walk, and when it is reached
  // the count line says what was covered rather than looking complete.
  const PICKER_PAGE_SIZE = 250;
  const PICKER_TARGET_ROWS = 100;
  const PICKER_PAGE_CAP = 8;

  async function fetchFilteredPages(query, keepFrom) {
    const kept = [];
    let scanned = 0;
    let total = 0;
    let cursor = '';
    let exhausted = false;
    for (let page = 0; page < PICKER_PAGE_CAP; page++) {
      // The cursor names the last row seen and carries the total, so a later
      // window neither re-runs the rows before it nor re-counts the result.
      const next = cursor ? `&cursor=${encodeURIComponent(cursor)}` : '';
      const res = await fetch(
        `/api/collection?${query}&limit=${PICKER_PAGE_SIZE}${next}`);
      const data = await res.json();
      total = data.total;
      kept.push(...keepFrom(data.rows));
      scanned += data.rows.length;
      cursor = data.next_cursor;
      if (!data.rows.length || !cursor) { exhausted = true; break; }
      if (kept.length >= PICKER_TARGET_ROWS) break;
    }
    return { kept, total, scanned, exhausted };
  }

  async function searchPickerCards() {
    const q = document.getElementById('picker-search').value.trim();
    if (q.length < 2) {
      document.getElementById('picker-cards').innerHTML =
        '<div style="padding:12px;color:var(--text-secondary);">Type at least 2 characters...</div>';
      return;
    }
    const isVirtual = window._builderData && window._builderData.deck.state !== 'constructed';
    const query = 'q=' + encodeURIComponent(q) + '&status=owned&expand=copies';
    // Hypothetical decks: dedup by printing_id (don't care about individual
    // copies). Real decks: only show unassigned copies. `seen` lives outside
    // the per-page filter so dedup holds across pages, not within one.
    const seen = new Set();
    const keepFrom = (rows) => rows.filter(c => {
      if (!isVirtual) return !c.deck_id && !c.binder_id && !c.box_id;
      if (seen.has(c.printing_id)) return false;
      seen.add(c.printing_id);
      return true;
    });
    const { kept: cards, total, scanned, exhausted } = await fetchFilteredPages(query, keepFrom);

    const container = document.getElementById('picker-cards');
    if (cards.length === 0) {
      const msg = exhausted
        ? 'No unassigned copies found'
        : `No unassigned copies in the first ${scanned.toLocaleString()} of ${total.toLocaleString()} matches — narrow the search`;
      container.innerHTML = `<div style="padding:12px;color:var(--text-secondary);">${esc(msg)}</div>`;
      return;
    }
    // Only when the walk stopped early: otherwise these are all of them, and a
    // count would just be noise.
    const countLine = exhausted
      ? ''
      : `<div style="padding:8px 12px;color:var(--text-secondary);font-size:0.85rem">Showing ${cards.length.toLocaleString()} available from the first ${scanned.toLocaleString()} of ${total.toLocaleString()} matches</div>`;
    container.innerHTML = countLine + cards.map(c => {
      const key = isVirtual ? String(c.printing_id) : String(c.collection_id);
      const cond = c.condition ? ` [${esc(c.condition)}]` : '';
      const price = c.purchase_price ? ` ${formatPrice(c.purchase_price)}` : '';
      return `<div class="picker-card ${pickerSelected.has(key) ? 'selected' : ''}" data-key="${esc(key)}">
        <span>${esc(c.name)}</span>
        <span style="color:var(--text-secondary);font-size:0.85rem">${esc(c.set_code.toUpperCase())} #${esc(c.collector_number)} · ${esc(c.finish)}${cond}${price}</span>
      </div>`;
    }).join('');

    container.querySelectorAll('.picker-card').forEach(el => {
      el.addEventListener('click', function() {
        const key = this.dataset.key;
        if (pickerSelected.has(key)) {
          pickerSelected.delete(key);
          this.classList.remove('selected');
        } else {
          pickerSelected.add(key);
          this.classList.add('selected');
        }
      });
    });
  }

  async function addSelectedPickerCards(deckId) {
    if (pickerSelected.size === 0) { alert('No cards selected'); return; }
    const zone = document.getElementById('add-zone').value;
    const isVirtual = window._builderData && window._builderData.deck.state !== 'constructed';

    if (isVirtual) {
      // Hypothetical deck: add to expected cards by printing_id
      const printingIds = Array.from(pickerSelected);
      const res = await fetch('/api/decks/' + deckId + '/expected-cards/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ printing_ids: printingIds, zone }),
      });
      const result = await res.json();
      if (result.error) { alert(result.error); return; }
    } else {
      const allIds = Array.from(pickerSelected).map(Number);
      const res = await fetch('/api/decks/' + deckId + '/cards', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ collection_ids: allIds, zone }),
      });
      const result = await res.json();
      if (result.error) { alert(result.error); return; }
    }

    closeModal('add-cards-modal');
    await loadBuilder(deckId);
  }

  // ── Expected List Import ──

  async function showSwapModal(deckId, currentPrintingId, oracleId) {
    const modal = document.getElementById('swap-modal');
    const container = document.getElementById('swap-printings');
    container.innerHTML = '<div class="loading-state"><span class="spinner"></span> Loading...</div>';
    modal.classList.add('active');

    const res = await fetch('/api/printings/by-oracle/' + oracleId);
    const printings = await res.json();

    container.innerHTML = swapOptionsHtml(printings, currentPrintingId);

    container.onclick = async (e) => {
      const option = e.target.closest('.swap-option');
      if (!option || option.classList.contains('current')) return;
      const newPid = option.dataset.pid;
      await fetch('/api/decks/' + deckId + '/expected-cards/swap', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ old_printing_id: currentPrintingId, new_printing_id: newPid }),
      });
      closeModal('swap-modal');
      await loadBuilder(deckId);
    };
  }

  function showExpectedModal() {
    document.getElementById('f-expected-list').value = '';
    document.getElementById('expected-errors').textContent = '';
    document.getElementById('expected-modal').classList.add('active');
  }

  async function importExpectedList(deckId) {
    const text = document.getElementById('f-expected-list').value.trim();
    if (!text) { alert('Paste a decklist first'); return; }

    const res = await fetch('/api/decks/' + deckId + '/expected', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decklist: text }),
    });
    const result = await res.json();
    if (result.error) {
      const errEl = document.getElementById('expected-errors');
      errEl.textContent = result.error;
      if (result.details) errEl.textContent += '\n' + result.details.join('\n');
      return;
    }
    closeModal('expected-modal');
    await loadBuilder(deckId);
  }

  // ── Completeness ──

  async function loadCompleteness(deck) {
    const section = document.getElementById('completeness-section');

    const expRes = await fetch('/api/decks/' + deck.id + '/expected');
    const expected = await expRes.json();
    const acquireBtn = document.getElementById('btn-acquire');
    if (acquireBtn) acquireBtn.style.display = expected.length ? '' : 'none';
    if (!expected.length && !deck.is_precon) {
      section.style.display = 'none';
      return;
    }
    if (!expected.length) {
      section.style.display = '';
      document.getElementById('completeness-summary').textContent = '(no expected list set)';
      document.getElementById('completeness-body').innerHTML =
        '<p style="color:var(--text-secondary);padding:8px">Use "Edit" > "Import Expected List" to define the expected cards for this deck.</p>';
      return;
    }

    // Scryfall link helper for nonland cards
    const nonlandCards = expected.filter(c => {
      const name = c.name.toLowerCase();
      return name !== 'plains' && name !== 'island' && name !== 'swamp'
          && name !== 'mountain' && name !== 'forest';
    });

    section.style.display = '';
    let html = '';

    // Scryfall link for small decks
    if (nonlandCards.length > 0 && nonlandCards.length < 15) {
      const q = nonlandCards.map(c => c.set_code ? `(!"${c.name}" set:${c.set_code})` : `!"${c.name}"`).join(' or ');
      const sfUrl = `https://scryfall.com/search?unique=cards&q=${encodeURIComponent(q)}`;
      html += `<div style="margin-bottom:12px"><a href="${sfUrl}" target="_blank" rel="noopener" class="btn-scryfall-link">View on Scryfall</a></div>`;
    }

    // Idea decks: cards are in the mainboard table, just show Scryfall link
    if (deck.state === 'idea') {
      if (!html) {
        section.style.display = 'none';
        return;
      }
      document.getElementById('completeness-title').innerHTML = '';
      document.getElementById('completeness-body').innerHTML = html;
      return;
    }

    // Ready/Constructed: show completeness
    const res = await fetch('/api/decks/' + deck.id + '/completeness');
    const data = await res.json();

    const total = data.present.length + data.missing.length;
    document.getElementById('completeness-summary').textContent =
      `(${data.present.length}/${total} present, ${data.missing.length} missing, ${data.extra.length} extra)`;

    // Remove button for entries that have an expected record (present/missing).
    // Fires against /expected-cards/remove with oracle_id+zone since the
    // completeness payload groups by oracle and has no printing_id.
    const removeExpectedBtn = (c) =>
      `<button class="expected-remove-btn" data-oracle="${esc(c.oracle_id)}" data-zone="${esc(c.zone)}" title="Remove from expected list">&times;</button>`;

    if (data.present.length) {
      html += '<div class="completeness-group"><h4 class="present">Present (' + data.present.length + ')</h4>';
      for (const c of data.present) {
        html += `<div class="completeness-card"><span class="qty">${c.actual_qty}/${c.expected_qty}</span><span>${esc(c.name)}</span>${removeExpectedBtn(c)}</div>`;
      }
      html += '</div>';
    }

    if (data.missing.length) {
      html += '<div class="completeness-group"><h4 class="missing">Missing (' + data.missing.length + ')</h4>';
      for (const c of data.missing) {
        html += `<div class="completeness-card"><span class="qty">${c.actual_qty}/${c.expected_qty}</span><span>${esc(c.name)}</span>`;
        for (const loc of c.locations) {
          const label = loc.deck_name ? `Deck: ${loc.deck_name}` : loc.binder_name ? `Binder: ${loc.binder_name}`
            : loc.box_name ? `Box: ${loc.box_name}` : 'Unassigned';
          const cls = (!loc.deck_name && !loc.binder_name && !loc.box_name) ? 'location-tag unassigned' : 'location-tag';
          html += ` <span class="${cls}" data-cid="${loc.collection_id}">${esc(label)}</span>`;
        }
        html += removeExpectedBtn(c);
        html += '</div>';
      }
      html += '</div>';

      const unassignedIds = [];
      for (const c of data.missing) {
        for (const loc of c.locations) {
          if (!loc.deck_name && !loc.binder_name && !loc.box_name) unassignedIds.push(loc.collection_id);
        }
      }
      if (unassignedIds.length) {
        html += `<button id="btn-reassemble-all" style="margin-bottom:8px">Reassemble ${unassignedIds.length} Unassigned Card${unassignedIds.length > 1 ? 's' : ''}</button>`;
      }
    }

    if (data.extra.length) {
      html += '<div class="completeness-group"><h4 class="extra">Extra (' + data.extra.length + ')</h4>';
      for (const c of data.extra) {
        html += `<div class="completeness-card"><span class="qty">x${c.actual_qty}</span><span>${esc(c.name)}</span></div>`;
      }
      html += '</div>';
    }

    document.getElementById('completeness-body').innerHTML = html;

    // Wire up location tag click handlers
    document.querySelectorAll('.location-tag[data-cid]').forEach(tag => {
      tag.addEventListener('click', () => reassembleCard(deck.id, parseInt(tag.dataset.cid)));
    });

    // Wire up expected-list remove buttons
    document.querySelectorAll('.expected-remove-btn').forEach(btn => {
      btn.addEventListener('click', () =>
        removeExpectedEntry(deck.id, btn.dataset.oracle, btn.dataset.zone));
    });

    const reassembleBtn = document.getElementById('btn-reassemble-all');
    if (reassembleBtn) {
      reassembleBtn.addEventListener('click', () => reassembleAll(deck.id));
    }
  }

  async function removeExpectedEntry(deckId, oracleId, zone) {
    const res = await fetch('/api/decks/' + deckId + '/expected-cards/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ oracle_id: oracleId, zone: zone }),
    });
    const result = await res.json();
    if (result.error) { alert(result.error); return; }
    await loadBuilder(deckId);
  }

  function toggleCompleteness() {
    const body = document.getElementById('completeness-body');
    const toggle = document.getElementById('completeness-toggle');
    body.classList.toggle('collapsed');
    toggle.innerHTML = body.classList.contains('collapsed') ? '&#9654;' : '&#9660;';
  }

  async function reassembleCard(deckId, collectionId) {
    const res = await fetch('/api/decks/' + deckId + '/reassemble', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ collection_ids: [collectionId] }),
    });
    const result = await res.json();
    if (result.error) { alert(result.error); return; }
    await loadBuilder(deckId);
  }

  async function reassembleAll(deckId) {
    const res = await fetch('/api/decks/' + deckId + '/completeness');
    const data = await res.json();
    const ids = [];
    for (const c of data.missing) {
      for (const loc of c.locations) {
        if (!loc.deck_name && !loc.binder_name && !loc.box_name) ids.push(loc.collection_id);
      }
    }
    if (!ids.length) { alert('No unassigned cards to reassemble'); return; }

    const moveRes = await fetch('/api/decks/' + deckId + '/reassemble', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ collection_ids: ids }),
    });
    const result = await moveRes.json();
    if (result.error) { alert(result.error); return; }
    await loadBuilder(deckId);
  }

  // ── Utils ──

  function closeModal(id) {
    document.getElementById(id).classList.remove('active');
  }
})();
