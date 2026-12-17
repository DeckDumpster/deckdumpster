/* The card page: /card/:set/:cn, and /card/<name>. One printing is in view: the image, Buy
   and Sell and the price history are its. A link that names a printing opens on it, and
   tapping another replaces the address with that one's; a link with only the name opens on
   the printing you hold most copies of (ties to the copies worth more), or, with none, the
   cheapest. "Your copies" lists the link's printing first, then most copies, then value. */

/* shared-add-copy.js calls these two by name. */
const esc = DD.esc;
const parseJsonField = v => (Array.isArray(v) ? v : JSON.parse(v || '[]'));

(function () {
  const PRINTINGS_SHOWN = 10;   // printings listed before "Show all"
  const HELD = ['owned', 'ordered', 'listed'];
  const ACTIVE = ['owned', 'listed'];   // what can be placed, refinished and reprinted
  const TWO_FACED = ['transform', 'modal_dfc', 'reversible_card', 'double_faced_token'];
  const PLACES = { deck: 'decks', binder: 'binders', box: 'boxes' };
  // [series key, its name, its short name, colour]
  const SERIES = [['tcgplayer_normal', 'TCGplayer market', 'TCG', 1], ['cardkingdom_buylist_normal', 'Card Kingdom buys at', 'CK buys', 2],
    ['tcgplayer_foil', 'TCGplayer market, foil', 'TCG foil', 3], ['cardkingdom_buylist_foil', 'Card Kingdom buys foil at', 'CK foil', 4]];
  const { Q, rules } = DD.card;
  const money = DD.money;
  const phone = matchMedia('(max-width: 599px)');
  const page = document.getElementById('page');
  const $ = id => document.getElementById(id);

  const parts = location.pathname.split('/').filter(Boolean).map(decodeURIComponent);
  const S = { sel: null, face: 0, range: 'All', others: false, all: false };
  let CARD, CUBES, PLACED, WISHES, PRINTINGS = [], shownCopy = null;
  let ORDER = [];   // printing ids as "Your copies" lists them, fixed when the page opens
  const series = new Map();

  async function request(url, method = 'GET', body) {
    const res = await fetch(url, { method, ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
    if (!res.ok) {
      const text = await res.text();
      let message = `${url}: HTTP ${res.status}`;
      try { message = JSON.parse(text).error || message; } catch { /* not JSON: the status says it */ }
      throw new Error(message);
    }
    return res.json();
  }
  // An action the server refuses says why, and the page shows what the store now holds.
  async function attempt(write) {
    try { await write(); } catch (e) { DD.toast(e.message); }
  }

  const held = p => p.copies.filter(c => HELD.includes(c.status));
  const worth = copies => copies.reduce((sum, c) => sum + Number(c.value || 0), 0);
  const byHolding = (a, b) => held(b).length - held(a).length || worth(held(b)) - worth(held(a));
  const inView = () => PRINTINGS.find(p => p.printing_id === S.sel);
  const hasCopies = () => PRINTINGS.some(p => p.copies.length);
  const frontName = () => CARD.name.split(' // ')[0];
  const cheapestFirst = list => [...list].sort((a, b) => (a.tcg ?? Infinity) - (b.tcg ?? Infinity));
  const row = p => ({ ...p, set: p.set_code.toUpperCase(), cn: p.collector_number,
    tcg: p.tcg_price == null ? null : Number(p.tcg_price), ck: p.ck_price == null ? null : Number(p.ck_price) });
  const asFrame = (p, image = p.image_uri) => ({ name: CARD.name, rarity: p.rarity, set: p.set, image, finish: p.finishes.length === 1 ? p.finishes[0] : 'nonfoil' });
  const address = p => `/card/${encodeURIComponent(p.set_code)}/${encodeURIComponent(p.cn)}`;
  const wishFor = p => WISHES.find(w => w.printing_id === p.printing_id || (!w.printing_id && w.oracle_id === CARD.oracle_id));

  // ── Reading ──
  async function read() {
    const named = inView();
    const query = named ? `set=${encodeURIComponent(named.set_code)}&cn=${encodeURIComponent(named.cn)}`
      : parts.length === 2 ? `name=${encodeURIComponent(parts[1])}`
        : `set=${encodeURIComponent(parts[1].toLowerCase())}&cn=${encodeURIComponent(parts.slice(2).join('/'))}`;
    const data = await request(`/api/card/page?${query}`);
    CARD = { ...data.card, name: data.card.oracle_name || data.card.name };
    PRINTINGS = data.printings.map(row);
    CUBES = data.cubes;
    const wishes = await request(`/api/wishlist?name=${encodeURIComponent(frontName())}`);
    WISHES = wishes.items || wishes;
    return data.printing_id;
  }
  async function readPlaces() {
    const [deck, binder, box] = await Promise.all(Object.values(PLACES).map(kind => request(`/api/${kind}`)));
    PLACED = { deck, binder, box };
  }
  function mostHeld() {
    const [top] = [...PRINTINGS].sort(byHolding);
    return (held(top).length ? top : cheapestFirst(PRINTINGS)[0]).printing_id;
  }
  function openingOrder(named) {
    const pinned = p => Number(p.printing_id === named && held(p).length > 0);
    return [...PRINTINGS].sort((a, b) => pinned(b) - pinned(a) || byHolding(a, b)).map(p => p.printing_id);
  }

  // ── The page ──
  function shell() {
    page.innerHTML = `<div class="title"><div class="t"><h1 id="name"></h1><div class="type" id="type"></div></div>
        <div class="actions"><button type="button" class="btn" id="add">Add a copy</button>
          <button type="button" class="btn btn-icon" id="more" aria-label="More actions" aria-haspopup="menu">⋯</button></div></div>
      <aside class="hero" id="hero"></aside>
      <div class="main">
        <div class="oracle" id="oracle"></div>
        <section class="sect" id="yours"><div class="sect-head"><h2>Your copies</h2><span class="stats" id="cstats"></span></div>
          <div class="rows" id="copies" role="grid"></div>
          <div class="after"><button type="button" class="btn btn-ghost" id="browse"></button></div></section>
        <div class="sect" id="nonesect"><div class="none" id="none"></div></div>
        <section class="sect" id="printings"><div class="sect-head"><h2 id="h-printings"></h2><span class="stats" id="prstats"></span></div>
          <div class="rows" id="prrows" role="grid"></div>
          <div class="after"><button type="button" class="btn btn-ghost" id="more-pr"></button></div></section>
        <section class="sect lists" id="lists"><div class="sect-head"><h2>In lists</h2><span class="stats">cubes that call for this card</span></div>
          <div class="rows" id="listrows"></div></section>
        <section class="sect" id="price"><div class="sect-head"><h2>Price</h2><span class="stats" id="pstats"></span>
          <div class="end"><div class="seg" id="range" role="group" aria-label="Range"></div></div></div>
          <div class="pricebox" id="pricebox"></div></section>
      </div>`;
    wire();
  }

  function render() {
    const p = inView(), two = TWO_FACED.includes(p.layout);
    const face = two ? S.face : 0;
    const pick = (text, separator) => (two ? (text || '').split(separator)[face] ?? '' : text || '');
    const name = two ? pick(CARD.name, ' // ') : CARD.name;
    document.title = `${CARD.name} — deckdumpster`;
    $('name').innerHTML = `<span>${Q.name(name)}</span>${face ? '' : Q.cost(CARD.mana_cost, CARD.cmc)}`;
    $('type').innerHTML = Q.type(pick(CARD.type_line, ' // ')) + (CARD.power != null && !face ? ` · ${Q.pt(CARD.power, CARD.toughness)}` : '');
    $('oracle').innerHTML = `<p class="rules">${rules(pick(CARD.oracle_text, '\n//\n'))}</p>${p.flavor_text && !face ? `<p class="flavor">${esc(p.flavor_text)}</p>` : ''}`;
    renderHero(p, face, two);
    renderPrintings();
    renderCubes();
    renderPrice();
  }

  // The printing in view: its image, what it is, and what it costs and fetches.
  function renderHero(p, face, two) {
    const image = face ? p.image_uri.replace('/front/', '/back/') : p.image_uri;
    $('hero').innerHTML = `${DD.frame(asFrame(p, image))}
      ${two ? '<button type="button" class="btn btn-ghost flip" data-act="flip">↻ Flip</button>' : ''}
      <div class="cap"><div class="pset">${Q.set(p)}</div>
        ${p.flavor_name ? `<div class="pmeta">Printed as <i>${esc(p.flavor_name)}</i></div>` : ''}
        <div class="pmeta pline">${Q.setmark(p)}${Q.treatments(p)}</div>
        <div class="pmeta">${[Q.rarity(p.rarity), Q.artist(p.artist), p.finishes.map(Q.finish).join(', ')].filter(Boolean).join(' · ')}</div>
        ${DD.card.buyRow(p, held(p))}</div>`;
    // One primary action: Buy while you have none, Add a copy once you do.
    const owned = PRINTINGS.some(x => held(x).length);
    $('add').classList.toggle('btn-primary', owned);
    $('hero').querySelector('[data-act="buy"]').classList.toggle('btn-primary', !owned);
  }

  // A printing: a header over its copies, or (bare) a row of the printings list.
  function printingRow(p, bare) {
    return `<div class="prow${bare ? ' bare' : ''}" data-p="${esc(p.printing_id)}" aria-selected="${p.printing_id === S.sel}" tabindex="0" role="row">
      ${DD.frame(asFrame(p), { small: true })}
      ${bare ? '' : `<span class="qty num">${held(p).length}×</span>`}
      ${DD.setmark(p)}
      <span class="pname"><b>${esc(p.set_name)}</b><small><span class="only-phone">${esc(p.set)} #${esc(p.cn)} · </span>${p.flavor_name ? `<i>${esc(p.flavor_name)}</i> · ` : ''}${esc(p.artist || '')}</small></span>
      <span class="tags">${DD.card.treatTags(p)}</span>
      <span class="price num${p.tcg == null ? ' muted' : ''}">${money(p.tcg)}</span>
    </div>`;
  }

  // Your copies under their printings, then the printings you have none of: asked for when you
  // have copies, and the whole list, cheapest first, when you have none.
  function renderPrintings() {
    const mine = PRINTINGS.filter(p => p.copies.length).sort((a, b) => ORDER.indexOf(a.printing_id) - ORDER.indexOf(b.printing_id)), others = cheapestFirst(PRINTINGS.filter(p => !p.copies.length));
    const all = PRINTINGS.flatMap(held);
    $('yours').hidden = !mine.length;
    $('nonesect').hidden = !!all.length;
    if (!all.length) {
      $('none').innerHTML = `<span>You don't have ${esc(CARD.name)}.</span><button type="button" class="btn" data-act="want">${wishFor(inView()) ? 'Remove from wishlist' : 'Add to wishlist'}</button>`;
    }
    if (mine.length) {
      const count = kind => all.filter(c => DD.card.copyOf(c).where.kind === kind).length;
      const places = [['deck', 'in decks'], ['cube', 'in cubes'], ['binder', 'in binders'], ['box', 'in boxes'], ['order', 'on order'], ['unassigned', 'free']]
        .map(([kind, label]) => [count(kind), label]).filter(([n]) => n).map(([n, label]) => `${n} ${label}`);
      const printed = mine.filter(p => held(p).length).length;
      $('cstats').innerHTML = [`<b>${all.length}</b> ${all.length === 1 ? 'copy' : 'copies'}`,
        `<b>${printed}</b> ${printed === 1 ? 'printing' : 'printings'}`, money(worth(all)), ...places].join(' · ');
      $('copies').innerHTML = mine.map(p => printingRow(p) + p.copies.map(c => DD.card.copyRow(DD.card.copyOf(c))).join('')).join('');
      $('browse').textContent = S.others ? 'Hide other printings' : 'Other printings…';
    }
    const listed = !mine.length || S.others;
    $('printings').hidden = !listed;
    if (!listed) return;
    $('h-printings').textContent = mine.length ? 'Other printings' : 'Printings';
    const from = others.find(p => p.tcg != null);
    $('prstats').innerHTML = !others.length ? 'You have every printing'
      : `<b>${others.length}</b>${mine.length ? ' you have none of' : ''}${from ? ` · from ${money(from.tcg)} · cheapest first` : ''}`;
    // The printing in view is never among the ones left out.
    const shown = S.all ? others : others.slice(0, Math.max(PRINTINGS_SHOWN, others.findIndex(p => p.printing_id === S.sel) + 1));
    $('prrows').innerHTML = shown.map(p => printingRow(p, true)).join('');
    $('more-pr').hidden = shown.length === others.length;
    $('more-pr').textContent = `Show all ${others.length} printings`;
  }

  // The cubes that call for this card, and how each is filled.
  function renderCubes() {
    $('lists').hidden = !CUBES.length;
    const label = p => `${p.set_code.toUpperCase()} #${p.collector_number}`;
    $('listrows').innerHTML = CUBES.map(cube => {
      const holds = cube.held.map(h => `${esc(label(h))}${cube.preferred && h.printing_id !== cube.preferred.printing_id ? ' <span class="badge badge-accent">other printing</span>' : ''}`);
      return `<div class="lrow"><span class="k">Cube</span><div><a href="/cubes/${cube.id}">${esc(cube.name)}</a>
        <small>wants ${cube.qty}${cube.preferred ? ` · prefers ${esc(label(cube.preferred))}` : ''} · holds ${holds.join(', ') || 'none'}</small></div></div>`;
    }).join('');
  }

  // The printing in view's price history; a printing with none has no section.
  async function renderPrice() {
    const p = inView();
    if (!series.has(p.printing_id)) {
      series.set(p.printing_id, request(`/api/price-history/${encodeURIComponent(p.set_code)}/${encodeURIComponent(p.cn)}`)
        .then(data => Object.fromEntries(Object.entries(data).map(([k, points]) => [k, points.map(x => [x.date, x.price])]))));
    }
    const H = await series.get(p.printing_id);
    if (p.printing_id !== S.sel) return;
    const has = SERIES.some(([k]) => H[k]?.length);
    $('price').hidden = !has;
    if (!has) return;
    $('pstats').innerHTML = DD.setmark(p);
    const marks = [...new Set(inView().copies.map(c => Number(c.purchase_price)).filter(v => v > 0))];
    DD.card.priceHistory($('pricebox'), $('range'), H, S, { series: SERIES, marks });
  }

  // Tapping a printing puts it in view, and the address names it.
  function view(printingId) {
    S.sel = printingId;
    S.face = 0;
    history.replaceState(null, '', address(inView()));
    render();
  }

  // The store as it is after a write; the copy sheet follows its copy, or closes with it.
  async function reload() {
    await Promise.all([read(), readPlaces()]);
    if (!inView()) S.sel = mostHeld();
    render();
    shownCopy?.draw();
  }
  const write = request_ => attempt(async () => {
    try { await request_(); } finally { await reload(); }
  });

  // ── Sheets ──
  function form(title, body, submit, onSubmit) {
    const sheet = DD.sheet(`<form class="sheet-form"><h2>${esc(title)}</h2>${body}
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="submit" class="btn btn-primary">${esc(submit)}</button></div></form>`);
    sheet.el.querySelector('form').addEventListener('submit', e => {
      e.preventDefault();
      const fields = e.target.elements;
      sheet.close();
      onSubmit(fields);
    });
    return sheet;
  }

  function addCopy() {
    const p = inView();
    const sheet = DD.sheet(`<h2>Add a copy of ${esc(p.set)} #${esc(p.cn)}</h2><div></div>`);
    toggleAddCopyForm(sheet.el.querySelector('h2 + div'), p, { onAdded: () => { sheet.close(); attempt(reload); } });
  }

  const want = () => write(() => {
    const p = inView(), wish = wishFor(p);
    return wish ? request(`/api/wishlist/${wish.id}`, 'DELETE')
      : request('/api/wishlist', 'POST', { name: frontName(), set_code: p.set_code, collector_number: p.cn });
  });

  const dispose = (id, status, extra = {}) => write(() => request(`/api/collection/${id}/dispose`, 'POST', { new_status: status, ...extra }));
  function askStatus(copy, status) {
    const label = copyStatusLabel(copy.status, status);
    form(`Copy #${copy.id}: ${label}`,
      `${status === 'sold' ? '<label><span class="label">Sale price</span><input class="field" name="price" type="number" step="0.01" min="0"></label>' : ''}
       <label><span class="label">Note</span><input class="field" name="note" type="text"></label>`, label, fields => dispose(copy.id, status, {
        ...(fields.price?.value && { sale_price: Number(fields.price.value) }), ...(fields.note.value && { note: fields.note.value }),
      }));
  }

  // Where a copy can go from where it is, and the request that takes it there.
  function placeCopy(copy) {
    const at = DD.card.copyOf(copy).where;
    if (at.kind === 'cube') return write(() => request(`/api/cubes/${copy.cube_id}/release`, 'POST', { copy_ids: [copy.id] }));
    const from = PLACES[at.kind] ? at.kind : null;
    const atId = { deck: copy.deck_id, binder: copy.binder_id, box: copy.box_id }[at.kind];
    const select = kind => `<label><span class="label">${from ? 'Move' : 'Add'} to ${kind}</span><select class="select" name="${kind}">
      <option value="">—</option>${PLACED[kind].filter(c => !(kind === from && c.id === atId)).map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}
      <option value="__new__">New ${kind}…</option></select></label>`;
    const ids = { collection_ids: [copy.id] };
    const sheet = DD.sheet(`<div class="sheet-form"><h2>Copy #${esc(copy.id)}</h2>
      ${Object.keys(PLACES).filter(kind => kind !== from || kind === 'box').map(select).join('')}
      ${from ? `<button type="button" class="btn btn-danger" data-remove>Remove from ${from}</button>` : ''}</div>`);
    sheet.el.addEventListener('change', async e => {
      const kind = e.target.name;
      let id = e.target.value;
      if (!id) return;
      const name = id === '__new__' ? prompt(`New ${kind} name:`) : null;
      if (id === '__new__' && !name) { e.target.value = ''; return; }
      sheet.close();
      await write(async () => {
        if (name) id = (await request(`/api/${PLACES[kind]}`, 'POST', { name })).id;
        await request(`/api/${PLACES[kind]}/${id}/cards${from ? '/move' : ''}`, 'POST', { ...ids, ...(kind === 'deck' && { zone: 'mainboard' }) });
      });
    });
    sheet.el.querySelector('[data-remove]')?.addEventListener('click', () => {
      sheet.close();
      write(() => request(`/api/${PLACES[from]}/${atId}/cards`, 'DELETE', ids));
    });
  }

  // Refinishing and re-running recognition both take back every copy read from the photo.
  function fromPhoto(copy, action, question) {
    const same = PRINTINGS.flatMap(p => p.copies).filter(c => c.image_md5 === copy.image_md5).length;
    if (confirm(question(same))) write(() => request(`/api/ingest2/${action}`, 'POST', { image_id: copy.image_id }));
  }
  function copyMenu(button, copy) {
    const item = (label, onSelect, danger) => ({ label, onSelect, danger });
    DD.menu(button, [
      ...(copy.image_md5 && copy.image_id ? [
        item('Refinish from photo', () => fromPhoto(copy, 'refinish', n => n > 1
          ? `This will remove ALL ${n} cards from this image so you can fix the finish. Continue?`
          : 'This will remove this card from your collection so you can fix the finish. Continue?')),
        item('Re-run recognition', () => fromPhoto(copy, 'reset', n => n > 1
          ? `This will delete ALL ${n} cards from this image and re-identify them. Continue?`
          : 'This will delete this card from your collection and re-identify it. Continue?'))] : []),
      ...(copy.status_allows_delete ? [item('Delete copy…', () => {
        if (confirm(`Delete copy #${copy.id}? This cannot be undone.`)) write(() => request(`/api/collection/${copy.id}?confirm=true`, 'DELETE'));
      }, true)] : []),
    ]);
  }

  function changePrinting(copy) {
    const found = PRINTINGS.map(p => ({ ...p, owned_count: p.copies.filter(c => c.status === 'owned').length }));
    const sheet = DD.sheet(`<h2>Printing of copy #${esc(copy.id)}</h2>${DD.card.printingPicker(found, copy.printing_id)}`);
    sheet.el.addEventListener('click', e => {
      const chosen = e.target.closest('[data-printing]')?.dataset.printing;
      if (!chosen || chosen === copy.printing_id) return;
      sheet.close();
      attempt(async () => {
        await request(`/api/collection/${copy.id}`, 'PUT', { printing_id: chosen });
        await reload();
        view(chosen);
        shownCopy?.draw();
      });
    });
  }

  function historyLines(events) {
    const where = (e, end) => ['deck', 'binder', 'box'].filter(k => e[`${end}_${k}_name`]).map(k => `${k} ${e[`${end}_${k}_name`]}`)[0];
    return events.map(e => {
      let text;
      if (e.type === 'status') text = `${e.from_status || '?'} → ${e.to_status || '?'}`;
      else {
        const from = where(e, 'from'), to = where(e, 'to');
        text = from && to ? `Moved from ${from} to ${to}`
          : to ? `Added to ${to.replace(' ', ': ')}${e.to_zone && e.to_deck_name ? ` (${e.to_zone})` : ''}`
            : from ? `Removed from ${from.replace(' ', ': ')}` : 'Movement';
      }
      const note = e.note && !text.includes(e.note) ? ` — ${e.note}` : '';
      return `<div class="${e.type}"><span class="date">${esc(new Date(e.changed_at).toLocaleDateString())}</span>${esc(text + note)}</div>`;
    }).join('') || '<div>No history</div>';
  }

  // One copy, with everything that can be done to it.
  function openCopy(id, opener) {
    const find = () => PRINTINGS.flatMap(p => p.copies.map(c => [p, c])).find(([, c]) => c.id === id);
    const body = document.createElement('div');
    const day = value => (value ? new Date(value).toLocaleDateString() : '');
    function draw() {
      const found = find();
      if (!found) { layer.close(); shownCopy = null; return; }
      const [p, c] = found, shown = DD.card.copyOf(c), active = ACTIVE.includes(c.status);
      const last = c.status_history.at(-1);
      const fact = (term, value, cls = '') => (value ? `<dt>${term}</dt><dd class="${cls}">${value}</dd>` : '');
      const button = (act, label, cls = '', popup = false) => `<button type="button" class="btn${cls}" data-do="${act}"${popup ? ' aria-haspopup="menu"' : ''}>${label}</button>`;
      const where = shown.where.kind;
      body.innerHTML = DD.card.copyPane({ ...p, name: CARD.name, tcg: c.value }, shown, {
        back: false,
        finish: active && p.finishes.length > 1 ? `<select class="select" data-finish aria-label="Finish">${p.finishes.map(f =>
          `<option value="${esc(f)}"${f === c.finish ? ' selected' : ''}>${esc(finishLabel(f))}</option>`).join('')}</select>` : null,
        facts: fact('Printing', `${esc(p.set)} #${esc(p.cn)} ${active ? button('printing', 'Change') : ''}`)
          + fact('Added', esc([c.source, day(c.acquired_at)].filter(Boolean).join(' · ')))
          + fact('Order', c.order_id ? `<a href="/orders/${c.order_id}">${esc(c.seller_name || '')} #${esc(c.order_number || '')}</a> ${esc(c.order_date || '')}` : '')
          + fact('Sale price', c.sale_price ? money(c.sale_price) : '', 'num')
          + fact('Last change', !HELD.includes(c.status) && last ? esc([day(last.changed_at), last.note].filter(Boolean).join(' — ')) : ''),
        more: `${button('history', 'History', ' btn-ghost')}<div class="history" hidden></div>`,
        foot: button('status', 'Status ▾', '', true) + button('more', '⋯', ' btn-icon', true)
          + (c.status === 'ordered' ? button('receive', 'Mark received', ' btn-primary')
            : active ? button('place', where === 'cube' ? 'Release from cube' : PLACES[where] ? 'Move to…' : 'Put in…', ' btn-primary') : ''),
      });
    }
    const layer = DD.sheet(body, opener);
    shownCopy = { draw };
    body.addEventListener('change', e => {
      if (e.target.matches('[data-finish]')) write(() => request(`/api/collection/${id}`, 'PUT', { finish: e.target.value }));
    });
    body.addEventListener('click', e => {
      if (e.target.closest('[data-go]')) {
        e.preventDefault();
        location.href = DD.card.copyOf(find()[1]).where.href;
        return;
      }
      const button = e.target.closest('[data-do]');
      if (!button) return;
      const [, copy] = find();
      ({
        status: () => DD.menu(button, DD.card.menuItems('status', null, null, copy, k => askStatus(copy, k.slice('status-'.length)))),
        more: () => copyMenu(button, copy),
        printing: () => changePrinting(copy),
        place: () => placeCopy(copy),
        receive: () => write(() => request(`/api/collection/${copy.id}/receive`, 'POST')),
        history: () => attempt(async () => {
          const box = body.querySelector('.history');
          if (!box.hidden) { box.hidden = true; return; }
          box.innerHTML = historyLines((await request(`/api/collection/${copy.id}/history`)).combined);
          box.hidden = false;
        }),
      })[button.dataset.do]();
    });
    draw();
  }

  // ── Buy, Sell and ⋯ ──
  const open = url => window.open(url, '_blank', 'noopener');
  function market(button, name) {
    const p = inView(), copies = held(p), search = encodeURIComponent(frontName());
    const tcg = `https://www.tcgplayer.com/search/magic/product?q=${search}`;
    const owned = copies.filter(c => c.status === 'owned');
    const mark = status => (owned.length === 1 ? dispose(owned[0].id, status)
      : DD.menu(button, owned.map(c => ({ label: `#${c.id} · ${c.finish} · ${c.condition}`, onSelect: () => dispose(c.id, status) }))));
    const run = {
      tcg: () => open(tcg), tcglist: () => open(tcg),
      ck: () => open(p.ck_url || `https://www.cardkingdom.com/catalog/search?search=header&filter%5Bname%5D=${search}`),
      cksell: () => open(`https://www.cardkingdom.com/purchasing/mtg_singles?filter%5Bsearch%5D=mtg_advanced&filter%5Bname%5D=${search}`),
      want, marklisted: () => mark('listed'), marksold: () => mark('sold'),
    };
    const items = DD.card.menuItems(name, p, copies, null, k => run[k]());
    if (name === 'buy' && wishFor(p)) items.at(-1).label = 'Remove from wishlist';
    DD.menu(button, items);
  }

  function moreMenu() {
    const p = inView();
    DD.menu($('more'), [
      ...(phone.matches ? [{ label: 'Add a copy…', onSelect: addCopy }, '-'] : []),
      { label: 'Find in collection', href: `/collection?q=${encodeURIComponent(`!"${CARD.name}"`)}` },
      { label: 'Open on Scryfall', onSelect: () => open(`https://scryfall.com/card/${encodeURIComponent(p.set_code)}/${encodeURIComponent(p.cn)}`) },
    ]);
  }

  function wire() {
    $('add').addEventListener('click', addCopy);
    $('more').addEventListener('click', moreMenu);
    $('browse').addEventListener('click', () => { S.others = !S.others; render(); });
    $('more-pr').addEventListener('click', () => { S.all = true; render(); });
    $('range').addEventListener('click', e => {
      const button = e.target.closest('[data-r]');
      if (button) { S.range = button.dataset.r; renderPrice(); }
    });
    page.addEventListener('click', e => {
      const action = e.target.closest('[data-act]');
      if (action) {
        const name = action.dataset.act;
        if (name === 'flip') { S.face = S.face ? 0 : 1; render(); }
        else if (name === 'want') want();
        else market(action, name);
        return;
      }
      // A copy's place is a link to it.
      const go = e.target.closest('[data-go]');
      if (go) {
        e.preventDefault();
        const id = Number(go.closest('.copyrow').dataset.c);
        location.href = DD.card.copyOf(PRINTINGS.flatMap(p => p.copies).find(c => c.id === id)).where.href;
        return;
      }
      if (e.target.closest('a')) return;
      const printing = e.target.closest('.prow');
      if (printing) {
        view(printing.dataset.p);
        if (phone.matches) scrollTo({ top: 0, behavior: 'smooth' });
        return;
      }
      const copy = e.target.closest('.copyrow');
      if (copy) openCopy(Number(copy.dataset.c), copy);
    });
    page.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.matches('.prow, .copyrow')) e.target.click();
    });
    let width = innerWidth;
    addEventListener('resize', () => { if (innerWidth !== width) { width = innerWidth; renderPrice(); } });
  }

  const say = message => { page.innerHTML = `<div class="empty">${esc(message)}</div>`; };
  async function start() {
    if (parts.length < 2) return say('Invalid card URL. Expected /card/:set/:cn');
    let named;
    try {
      [named] = await Promise.all([read(), readPlaces()]);
    } catch (e) {
      return say(e.message);
    }
    S.sel = named || mostHeld();
    ORDER = openingOrder(named);
    shell();
    render();
  }
  start();
})();
