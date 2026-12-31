/* The card page: /card/:set/:cn, and /card/<name>. One printing is in view: the image, Buy
   and Sell and the price history are its. A link that names a printing opens on it, and
   tapping another replaces the address with that one's; a link with only the name opens on
   the printing you hold most copies of (ties to the copies worth more), or, with none, the
   cheapest. "Your copies" lists the link's printing first, then most copies, then value. */

const esc = DD.esc;
const parseJsonField = v => (Array.isArray(v) ? v : JSON.parse(v || '[]'));

(function () {
  const PRINTINGS_SHOWN = 10;   // printings listed before "Show all"
  const HELD = ['owned', 'ordered', 'listed'];
  const { Q, rules } = DD.card;
  const money = DD.money;
  const phone = matchMedia('(max-width: 599px)');
  const page = document.getElementById('page');
  const $ = id => document.getElementById(id);

  const parts = location.pathname.split('/').filter(Boolean).map(decodeURIComponent);
  const S = { sel: null, copy: null, face: 0, range: 'All', others: false, all: false };
  let CARD, CUBES, FRIENDS, WISHES, PRINTINGS = [];
  let ORDER = [];   // printing ids as "Your copies" lists them, fixed when the page opens
  const series = new Map();

  const request = (url, method = 'GET', body, what = 'that') =>
    DD.fetchJson(url, { method, ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) }, what);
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
  const asFrame = (p, finish) => ({ name: CARD.name, rarity: p.rarity, set: p.set, image: p.image_uri, finish });
  const address = p => `/card/${encodeURIComponent(p.set_code)}/${encodeURIComponent(p.cn)}`;
  const wishFor = p => WISHES.find(w => w.printing_id === p.printing_id || (!w.printing_id && w.oracle_id === CARD.oracle_id));

  // ── Reading ──
  async function read() {
    const named = inView();
    const query = named ? `set=${encodeURIComponent(named.set_code)}&cn=${encodeURIComponent(named.cn)}`
      : parts.length === 2 ? `name=${encodeURIComponent(parts[1])}`
        : `set=${encodeURIComponent(parts[1].toLowerCase())}&cn=${encodeURIComponent(parts.slice(2).join('/'))}`;
    const data = await request(`/api/card/page?${query}&friends=1`, 'GET', undefined, 'this card');
    CARD = { ...data.card, name: data.card.oracle_name || data.card.name };
    PRINTINGS = data.printings.map(row);
    CUBES = data.cubes;
    FRIENDS = data.friends;
    const wishes = await request(`/api/wishlist?name=${encodeURIComponent(frontName())}`);
    WISHES = wishes.items || wishes;
    return data.printing_id;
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
        <div id="friends"></div>
        <section class="sect" id="printings"><div class="sect-head"><h2 id="h-printings"></h2><span class="stats" id="prstats"></span></div>
          <div class="rows" id="prrows" role="grid"></div>
          <div class="after"><button type="button" class="btn btn-ghost" id="more-pr"></button></div></section>
        <section class="sect lists" id="lists"><div class="sect-head"><h2>In lists</h2><span class="stats">cubes that call for this card</span></div>
          <div class="rows" id="listrows"></div></section>
        <section class="sect" id="price"><div class="sect-head"><h2>Price</h2><span class="stats" id="pstats"></span>
          <div class="end" id="pricectl"></div></div>
          <div class="pricebox" id="pricebox"></div></section>
      </div>`;
    wire();
  }

  function render() {
    const p = inView(), two = DD.turns(p);
    const face = two ? S.face : 0;
    // The layout is the printing's: one printing of a card may be two-faced and another not.
    const card = { ...CARD, layout: p.layout };
    const name = face ? CARD.name.split(' // ')[face] ?? '' : DD.listName(card);
    document.title = `${CARD.name} — deckdumpster`;
    $('name').innerHTML = `<span>${Q.name(name)}</span>${face ? '' : Q.cost(DD.listCost(card))}`;
    const stats = DD.card.faceStats(CARD, face);
    $('type').innerHTML = Q.type(face ? (CARD.type_line || '').split(' // ')[face] ?? '' : DD.listType(card)) + (stats ? ` · ${stats}` : '');
    $('oracle').innerHTML = `${DD.card.rulesText(card, face)}${p.flavor_text && !face ? `<p class="flavor">${esc(p.flavor_text)}</p>` : ''}`;
    renderHero(p, face, two);
    $('friends').innerHTML = DD.card.friendsSection(FRIENDS);
    renderPrintings();
    renderCubes();
    renderPrice();
  }

  // The printing in view: its image, what it is, and what it costs and fetches.
  function renderHero(p, face, two) {
    const finish = p.copies.find(c => c.id === S.copy)?.finish ?? 'nonfoil';
    $('hero').innerHTML = `${DD.frame({ ...asFrame(p, finish), ...DD.card.faceImage(p, face) })}
      ${two ? DD.card.flipButton(CARD, face) : ''}
      <div class="cap"><div class="pset">${Q.set(p)}</div>
        ${p.flavor_name ? `<div class="pmeta">Printed as <i>${esc(p.flavor_name)}</i></div>` : ''}
        <div class="pmeta pline">${Q.setmark(p)}${Q.treatments(p)}</div>
        <div class="pmeta">${[Q.rarity(p.rarity), Q.artist(p.artist), p.finishes.map(Q.finish).join(', ')].filter(Boolean).join(' · ')}</div>
        ${phone.matches ? '' : panelHtml()}
        ${DD.card.buyRow(p, held(p))}</div>`;
    // One primary action: Buy while you have none, Add a copy once you do.
    const owned = PRINTINGS.some(x => held(x).length);
    $('add').classList.toggle('btn-primary', owned);
    $('hero').querySelector('[data-act="buy"]').classList.toggle('btn-primary', !owned);
  }

  // A printing: a header over its copies, or (bare) a row of the printings list.
  function printingRow(p, bare) {
    return `<div class="prow${bare ? ' bare' : ''}" data-p="${esc(p.printing_id)}" aria-selected="${p.printing_id === S.sel}" tabindex="0" role="row">
      ${DD.frame(asFrame(p, DD.sharedFinish(held(p))))}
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
      $('copies').innerHTML = mine.map(p => printingRow(p) + DD.card.copyRows(p.copies.map(DD.card.copyOf), { selected: S.copy, panel: phone.matches ? panelHtml() : '' })).join('');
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
        .then(DD.card.series));
    }
    const [H, stores] = await Promise.all([series.get(p.printing_id), DD.card.priceStores()]);
    if (p.printing_id !== S.sel) return;
    const has = DD.card.hasPrices(H);
    $('price').hidden = !has;
    if (!has) return;
    $('pstats').innerHTML = DD.setmark(p);
    const { copies } = inView();
    const marks = [...new Set(copies.map(c => Number(c.purchase_price)).filter(v => v > 0))];
    DD.card.priceHistory($('pricebox'), $('pricectl'), H, S, { copies, stores, marks });
  }

  // Tapping a printing puts it in view, and the address names it.
  function view(printingId) {
    S.sel = printingId;
    S.face = 0;
    if (!inView().copies.some(c => c.id === S.copy)) S.copy = null;
    history.replaceState(null, '', address(inView()));
    render();
  }

  // The store as it is after a write; the copy sheet follows its copy, or closes with it.
  async function reload() {
    await read();
    // A copy given another printing takes the view with it.
    const owner = S.copy != null && ownerOf(S.copy);
    if (owner && owner.printing_id !== S.sel) { view(owner.printing_id); return; }
    if (!inView()) S.sel = mostHeld();
    render();
  }
  const write = request_ => attempt(async () => {
    let done;
    try { done = await request_(); } finally { await reload(); }
    if (done?.said) DD.toast(done.said);
  });

  function addCopy() {
    const p = inView();
    actions.add({ name: frontName(), printing_id: p.printing_id, finishes: parseJsonField(p.finishes) });
  }

  const want = () => write(() => {
    const p = inView(), wish = wishFor(p);
    return wish ? request(`/api/wishlist/${wish.id}`, 'DELETE')
      : request('/api/wishlist', 'POST', { name: frontName(), set_code: p.set_code, collector_number: p.cn });
  });

  // ── The picked copy ──
  const selected = () => PRINTINGS.flatMap(p => p.copies).find(c => c.id === S.copy);
  const actions = DD.card.copyActions({ write, find: () => ({ ...selected(), oracle_id: CARD.oracle_id }) });
  const ownerOf = id => PRINTINGS.find(p => p.copies.some(c => c.id === id));
  function panelHtml() {
    if (!selected()) { S.copy = null; return ''; }
    return actions.panel(selected(), ownerOf(S.copy).finishes);
  }
  function select(id) {
    S.copy = id;
    if (ownerOf(id).printing_id !== S.sel) view(ownerOf(id).printing_id);
    else render();
  }

  // ── Buy, Sell and ⋯ ──
  const open = url => window.open(url, '_blank', 'noopener');
  function market(button, name) {
    const p = inView(), copies = held(p), search = encodeURIComponent(frontName());
    const tcg = `https://www.tcgplayer.com/search/magic/product?q=${search}`;
    const owned = copies.filter(c => c.status === 'owned');
    const mark = status => (owned.length === 1 ? actions.dispose(owned[0], status)
      : DD.menu(button, owned.map(c => ({ label: `#${c.id} · ${c.finish} · ${c.condition}`, onSelect: () => actions.dispose(c, status) }))));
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
    page.addEventListener('change', e => {
      actions.change(e);
    });
    page.addEventListener('click', e => {
      if (e.target.closest('[data-panel-close]')) { S.copy = null; render(); return; }
      if (actions.click(e)) return;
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
        const holder = go.closest('[data-c], [data-copy]');
        const id = Number(holder.dataset.c ?? holder.dataset.copy);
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
      if (copy) select(Number(copy.dataset.c));
    });
    page.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.matches('.prow, .copyrow')) e.target.click();
    });
    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && S.copy != null && !document.querySelector('.scrim, .menu-list')) { S.copy = null; render(); }
    });
    phone.addEventListener('change', render);
    let width = innerWidth;
    addEventListener('resize', () => { if (innerWidth !== width) { width = innerWidth; renderPrice(); } });
  }

  const say = message => { page.innerHTML = `<div class="empty">${esc(message)}</div>`; };
  async function start() {
    if (parts.length < 2) return say('Invalid card URL. Expected /card/:set/:cn');
    let named;
    try {
      named = await read();
    } catch (e) {
      say(e.message);
      const again = document.createElement('button');
      again.type = 'button';
      again.className = 'btn';
      again.textContent = 'Try again';
      again.addEventListener('click', start);
      page.firstElementChild.append(again);
      return;
    }
    S.sel = named || mostHeld();
    ORDER = openingOrder(named);
    shell();
    render();
  }
  start();
})();
