// The Commander deck builder: /deck-builder starts a deck, /deck-builder/:id plans it.
(function () {
  const esc = DD.esc, ctl = DD.ctable, money = DD.money;
  const phone = matchMedia('(max-width: 599px)');
  const $ = id => document.getElementById(id);
  const page = $('page');
  const deckId = Number(location.pathname.match(/^\/deck-builder\/(\d+)/)?.[1]) || null;

  // ── The server's words and ours ──
  // [key in cat:, the server's category, the name shown]
  const CATEGORIES = [['lands', 'Lands', 'Lands'], ['ramp', 'Ramp', 'Ramp'], ['draw', 'Card Advantage', 'Card advantage'],
    ['removal', 'Targeted Disruption', 'Targeted disruption'], ['mass', 'Mass Disruption', 'Mass disruption'], ['plan', 'Plan Cards', 'Plan cards']];
  const CAT_KEY = Object.fromEntries(CATEGORIES.map(([k, server]) => [server, k]));
  const CAT_NAME = Object.fromEntries(CATEGORIES.map(([, server, name]) => [server, name]));
  const COLOR = { W: 'white', U: 'blue', B: 'black', R: 'red', G: 'green' };
  const BASIC_OF = { W: 'Plains', U: 'Island', B: 'Swamp', R: 'Mountain', G: 'Forest' };
  const PLACE_KIND = { deck: 'deck', binder: 'binder', box: 'box' };
  const colorWords = colors => [...'WUBRG'].filter(c => colors.includes(c)).map(c => COLOR[c]).join(' and ') || 'colourless';
  const ciHtml = colors => `<span class="ci">${(colors.length ? colors : ['C']).map(c =>
    `<i class="ms ms-${c.toLowerCase()} ms-cost" title="${esc(COLOR[c] || 'colourless')}"></i>`).join('')}</span>`;
  const artCrop = uri => (uri || '').replace(/\/(large|normal|small)\//, '/art_crop/');
  const small = uri => (uri || '').replace('/normal/', '/small/');
  const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;

  // ── Talking to the server. A failed request is said in the page. ──
  class Refused extends Error {
    constructor(body) { super(body.error); this.body = body; }
  }
  async function api(path, method = 'GET', body) {
    const response = await fetch(path, body === undefined ? { method }
      : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const answer = await response.json();
    if (!response.ok) throw new Refused(answer);
    return answer;
  }
  function refusalText({ error, details, refusal }) {
    if (refusal?.kind === 'outside_colors') {
      return `${refusal.card} is ${colorWords(refusal.colors_outside)}, outside ${refusal.commander}’s ${colorWords(refusal.commander_colors)}.`;
    }
    if (refusal?.kind === 'second_copy') return `${refusal.card} is in the deck already. A Commander deck holds one of each card, basic lands aside.`;
    if (refusal?.kind === 'deck_full') return 'The deck has 100 cards. Take one out first.';
    return [error, ...(details || [])].join(' ');
  }
  const failureText = e => e instanceof Refused ? refusalText(e.body) : String(e.message || e);

  // ═══════════════ Starting a deck ═══════════════
  function createPage() {
    const state = { q: '', found: [], pick: null, refuse: null };
    document.title = 'New Commander deck — deckdumpster';
    page.innerHTML = `<div class="phead"><div class="titles"><div class="crumb"><a href="/decks">Decks</a> /</div><h1>New Commander deck</h1>
        <div class="stats"><span>Choose a commander you own. Its colours bound every card the builder adds.</span></div></div></div>
      <div id="refuse"></div>
      <div class="create"><div class="toolbar"><div class="search"><input class="field" id="cq" placeholder="Search your legendary creatures (e.g. c:br t:vampire)" aria-label="Search commanders" autocomplete="off"></div></div>
        <div class="cgrid" id="cgrid"></div>
        <div class="cform"><label>Name<input class="field" id="cname"></label>
          <label>Start from<select class="select" id="cfrom"><option value="empty">Nothing: an empty plan</option><option value="collection">The template, from my collection</option><option value="list">An expected list I paste…</option></select></label>
          <button type="button" class="btn btn-primary" id="create">Create</button></div></div>`;

    const short = card => card.name.split(',')[0];
    const terms = () => state.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let asked = 0;
    async function search() {
      const mine = ++asked;
      const params = new URLSearchParams({ sort: 'recent', limit: 1000 });
      const [type] = terms().filter(t => t.startsWith('t:')).map(t => t.slice(2));
      const colors = terms().filter(t => t.startsWith('c:')).map(t => t.slice(2)).join('');
      if (colors) params.set('colors', colors);
      if (type) params.set('type', type);
      const found = await api(`/api/deck-builder/commanders/browse?${params}`);
      if (mine !== asked) return;
      // Words narrow by name, and a second t: term narrows what the first found.
      state.found = found.filter(c => terms().every(t => t.startsWith('c:') ? true
        : t.startsWith('t:') ? c.type_line.toLowerCase().includes(t.slice(2)) : c.name.toLowerCase().includes(t)));
      if (!state.found.some(c => c.oracle_id === state.pick?.oracle_id)) choose(state.found[0] || null);
      else draw();
    }
    function choose(card) {
      const changed = card?.oracle_id !== state.pick?.oracle_id;
      state.pick = card;
      if (changed) $('cname').value = card ? `${short(card)}’s deck` : '';
      draw();
    }
    function draw() {
      $('cgrid').innerHTML = state.found.map((c, i) => `<button type="button" class="cpick" data-pick="${i}" aria-pressed="${c.oracle_id === state.pick?.oracle_id}">
          <img src="${esc(c.image_uri)}" alt=""><span>${esc(c.name)}</span><small>${ciHtml(JSON.parse(c.color_identity || '[]'))} ${esc(c.type_line.split(' — ')[1] || c.type_line)}</small></button>`).join('')
        || '<p class="muted">None of your legendary creatures matches.</p>';
      const button = $('create');
      button.disabled = !state.pick;
      button.textContent = state.pick ? `Create with ${short(state.pick)}` : 'Create';
      $('refuse').innerHTML = state.refuse ? `<div class="refuse" role="alert"><span>${esc(state.refuse)}</span><button type="button" data-unrefuse aria-label="Dismiss">✕</button></div>` : '';
    }
    const attempt = async work => {
      try { await work(); } catch (e) { state.refuse = failureText(e); draw(); throw e; }
    };

    $('cq').addEventListener('input', e => { state.q = e.target.value; attempt(search); });
    page.addEventListener('click', e => {
      const pick = e.target.closest('[data-pick]');
      if (pick) choose(state.found[+pick.dataset.pick]);
      if (e.target.closest('[data-unrefuse]')) { state.refuse = null; draw(); }
    });
    $('create').addEventListener('click', () => attempt(async () => {
      $('create').disabled = true;
      const from = $('cfrom').value;
      const made = await api('/api/deck-builder', 'POST', {
        commander_oracle_id: state.pick.oracle_id, commander_printing_id: state.pick.printing_id,
        name: $('cname').value.trim() || `${short(state.pick)}’s deck`, start: from === 'collection' ? 'collection' : 'empty', state: 'idea' });
      location.href = `/deck-builder/${made.deck_id}${from === 'list' ? '?import=1' : ''}`;
    }));
    attempt(search);
  }

  // ═══════════════ Planning a deck ═══════════════
  function buildPage() {
    const S = { q: '', view: localStorage.getItem('dd-builder-view') || 'list', group: 'cat', sort: 'cmc', dir: 'asc', refuse: null, note: false, hits: [] };
    let view, lines, rows;

    page.innerHTML = `<div class="phead" id="phead"></div><div id="refuse"></div>
      <div class="toolbar"><div class="search"><input class="field" id="q" placeholder="Search this deck, or add a card you own (e.g. cat:ramp is:buy)" aria-label="Search this deck" autocomplete="off"></div>
        <div class="seg" role="group" aria-label="View">${[['compact', '≡', 'Compact'], ['list', '☰', 'List']].map(([k, icon, label]) =>
          `<button type="button" data-view="${k}" aria-label="${label}" title="${label}">${icon}<span class="not-phone"> ${label}</span></button>`).join('')}</div>
        <button type="button" class="btn btn-icon" data-act="groupmenu" aria-label="Group and sort" aria-haspopup="menu" title="Group and sort">⇅</button></div>
      <div id="hits"></div>
      <div class="build"><div><div id="table"></div><div class="basics" id="basics"></div></div><aside class="side" id="side"></aside></div>`;

    // ── What the deck is, read again after every change ──
    async function load() {
      view = await api(`/api/deck-builder/${deckId}/build`);
      lines = view.lines;
      rows = lines.filter(l => !l.basic).map((l, i) => ({ ...cardRow(l), i, line: l }));
      draw();
    }
    const cardRow = c => ({
      oracle_id: c.oracle_id, name: c.name, layout: c.layout, type_line: c.type_line || '', mana_cost: c.mana_cost || '', cmc: c.cmc || 0,
      set: c.set_code.toUpperCase(), set_code: c.set_code, set_name: c.set_name, cn: c.collector_number, rarity: c.rarity,
      image_uri: c.image_uri, tcg: c.tcg_price, ck: c.ck_price, ck_url: c.ck_url, qty: c.quantity ?? 1, owned: c.status !== 'buy' });
    const lineOf = oracleId => lines.find(l => l.oracle_id === oracleId);
    const main = () => lines.filter(l => !l.sideboard);
    const constructed = () => view.deck.state === 'constructed';
    const sum = (list, f) => list.reduce((n, x) => n + f(x), 0);
    // The free copies that fill a line's shortfall, past what is on order; the planned printing first.
    const freeFor = l => l.free.slice(0, l.short - l.ordered);
    const freeIds = l => freeFor(l).map(c => c.copy_id);
    const freeLines = () => main().filter(l => freeFor(l).length);
    const freeCount = () => sum(freeLines(), l => freeFor(l).length);
    const buyLines = () => main().filter(l => l.to_buy);
    const buyCount = () => sum(buyLines(), l => l.to_buy);
    const total = () => (view.commander ? 1 : 0) + sum(main(), l => l.quantity);
    // One entry per missing copy, in the shape buy-lists.js takes.
    const missing = () => buyLines().flatMap(l => Array(l.to_buy).fill({ name: l.name, set_code: l.set_code, collector_number: l.collector_number }));
    const placeName = place => place.kind === 'cube' ? `cube ${place.name}` : place.name;
    const takes = line => line.status === 'away' && line.place.kind !== 'cube';

    const STATUS = {
      in: () => ['Assigned', ''], free: () => ['Free copy', 'free'], order: () => ['On order', ''],
      away: l => [`In ${placeName(l.place)}`, 'away'], buy: () => ['To buy', 'buy'] };
    const standing = l => STATUS[l.status](l);
    const statusCell = c => {
      const l = c.line, [text, cls] = standing(l);
      const button = l.status === 'free' ? ['assign', 'Assign'] : takes(l) ? ['take', 'Take it'] : null;
      return `<span class="st ${cls}">${esc(text)}</span>${button ? ` <button type="button" class="btn btn-ghost st-act" data-line="${button[0]}" data-oracle="${esc(l.oracle_id)}">${button[1]}</button>` : ''}`;
    };
    const COLS = {
      price: { w: '72px' },
      bst: { label: 'Copy', w: '112px', nosort: true, cell: statusCell },
      bcat: { label: 'Category', w: '140px', wide: true, nosort: true,
        cell: c => `<span data-q="cat:${CAT_KEY[c.line.category]}">${esc(CAT_NAME[c.line.category])}</span>` } };

    // ── The one search box ──
    const IS = { buy: 'buy', free: 'free', assigned: 'in', away: 'away' };
    function matches(c, term) {
      const l = c.line;
      if (term.startsWith('cat:')) {
        const want = term.slice(4);
        return CAT_KEY[l.category].startsWith(want) || l.category.toLowerCase().replace(/ /g, '').startsWith(want);
      }
      if (term.startsWith('is:') && IS[term.slice(3)]) return l.status === IS[term.slice(3)];
      if (term.startsWith('t:')) return c.type_line.toLowerCase().includes(term.slice(2));
      const mv = term.match(/^mv(:|=|<=|>=|<|>)(\d+)$/);
      if (mv) {
        const n = +mv[2];
        return { ':': c.cmc === n, '=': c.cmc === n, '<': c.cmc < n, '<=': c.cmc <= n, '>': c.cmc > n, '>=': c.cmc >= n }[mv[1]];
      }
      return c.name.toLowerCase().includes(term);
    }
    const terms = () => S.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const shown = () => rows.filter(c => terms().every(t => matches(c, t)));
    function setQuery(q) {
      S.q = q;
      $('q').value = q;
      drawTable();
      drawSide();
      find();
    }
    let asked = 0;
    async function find() {
      const mine = ++asked;
      const q = S.q.trim();
      const hits = q.length >= 3 && !q.includes(':') ? await api(`/api/deck-builder/${deckId}/owned?q=${encodeURIComponent(q)}`) : [];
      if (mine !== asked) return;
      S.hits = hits;
      drawHits();
    }

    // ── Drawing ──
    function draw() {
      drawHead();
      drawRefusal();
      drawTable();
      drawSide();
      drawHits();
    }
    function drawHead() {
      const { deck, commander } = view;
      const assigned = (commander?.assigned ? 1 : 0) + sum(main(), l => Math.min(l.held, l.quantity));
      const dear = sum(buyLines(), l => (l.tcg_price || 0) * l.to_buy);
      const free = freeCount(), buy = buyCount();
      document.title = `${deck.name} — deck builder`;
      $('phead').innerHTML = `<div class="titles"><div class="crumb"><a href="/decks">Decks</a> /</div>
          <div class="cmdhead">${commander ? `<img src="${esc(artCrop(commander.image_uri))}" alt="${esc(commander.name)}" tabindex="0" data-cmd>` : ''}<div><h1>${esc(deck.name)}</h1>
          <div class="stats"><span><b class="num">${total()}</b> of 100</span>${commander ? `<span>${ciHtml(view.color_identity || [])} ${esc(commander.name)}</span>` : ''}
            <span class="badge">${constructed() ? 'Constructed' : 'Planning'}</span><span><b class="num">${assigned}</b> assigned</span>
            ${buy ? `<span class="st buy">${buy} to buy · ${money(dear)}</span>` : ''}</div></div></div></div>
        <div class="actions">${free ? `<button type="button" class="btn btn-primary" data-act="assignfree">Assign ${plural(free, 'free copy', 'free copies')}</button>`
          : `<a class="btn btn-primary" href="/decks/${deckId}">Open the deck</a>`}
          ${buy ? `<button type="button" class="btn" data-act="buy" aria-haspopup="menu">Buy ${buy} ▾</button>` : ''}
          <button type="button" class="btn btn-icon" data-act="more" aria-label="More" aria-haspopup="menu">⋯</button></div>`;
    }
    function drawRefusal() {
      $('refuse').innerHTML = S.refuse ? `<div class="refuse${S.note ? ' note' : ''}" role="alert"><span>${S.refuse}</span><button type="button" data-act="unrefuse" aria-label="Dismiss">✕</button></div>` : '';
    }
    // `html` marks up what the message itself links to; anything from data is escaped by the caller.
    function say(text, { note = false, html = false } = {}) {
      S.refuse = html ? text : esc(text);
      S.note = note;
      drawRefusal();
    }
    const groupsOf = sorted => ({
      cat: view.categories.map(cat => ({ id: CAT_KEY[cat.name], name: CAT_NAME[cat.name], rows: sorted.filter(c => c.line.category === cat.name), n: cat.count,
        end: `target ${cat.target}${cat.gap > 0 ? ` · <span class="st buy">${cat.gap} short</span>` : ''}` })),
      type: ['Creature', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Planeswalker', 'Land', 'Other'].map(type => ({ id: type.toLowerCase(), name: type,
        rows: sorted.filter(c => (c.type_line.split(' — ')[0].match(/Creature|Instant|Sorcery|Artifact|Enchantment|Planeswalker|Land/) || ['Other'])[0] === type) })),
      st: [['in', 'Assigned'], ['free', 'Free copy'], ['away', 'In another place'], ['order', 'On order'], ['buy', 'To buy']].map(([k, name]) =>
        ({ id: k, name, rows: sorted.filter(c => c.line.status === k) })),
    })[S.group];
    function drawTable() {
      const sorted = ctl.sort(shown(), S.sort, S.dir);
      const groups = groupsOf(sorted).filter(g => g.rows.length || (S.group === 'cat' && !S.q));
      const cols = ctl.resolve(['name', 'type', 'mana', ...(S.group === 'cat' ? [] : ['bcat']), 'bst', 'price'], COLS);
      $('table').innerHTML = ctl.render({ groups, cols, sort: S.sort, dir: S.dir, compact: S.view === 'compact', phoneCol: 'bst', phoneEnd: '84px',
        tags: c => `${c.line.off_plan ? ' <span class="badge">Not on the plan</span>' : ''}${c.line.sideboard ? ' <span class="badge">Sideboard</span>' : ''}`,
        phoneLine: c => `${esc(S.group === 'cat' ? DD.listType(c).split(' — ')[0] : CAT_NAME[c.line.category])}${DD.listCost(c) ? ' · ' + DD.cost(DD.listCost(c)) : ''}`,
        rowClass: c => c.line.status === 'buy' ? 'dim' : '' });
      for (const b of page.querySelectorAll('[data-view]')) b.setAttribute('aria-pressed', String(b.dataset.view === S.view));
      drawBasics();
    }
    function drawBasics() {
      const basics = lines.filter(l => l.basic && !l.sideboard);
      const pip = Object.fromEntries(Object.entries(BASIC_OF).flatMap(([c, name]) =>
        [name, `Snow-Covered ${name}`].map(n => [n, c.toLowerCase()])));
      // A count of basics can be short in more than one way at once; each is said.
      const state = l => {
        const free = freeFor(l).length, away = l.short - l.ordered - free - l.to_buy;
        const parts = [[free, 'free', 'free'], [l.ordered, 'on order', ''], [away, 'elsewhere', 'away'], [l.to_buy, 'to buy', 'buy']]
          .filter(([n]) => n > 0).map(([n, text, cls]) => `<span class="st ${cls}">${n} ${text}</span>`);
        return parts.length ? ` (${parts.join(', ')})` : '';
      };
      $('basics').innerHTML = `${basics.map(l => `<span><i class="ms ms-${pip[l.name] || 'c'}"></i> ${l.quantity} ${esc(l.name)}${state(l)}</span>`).join(' ') || '<span>No basic lands</span>'}${basics.length ? ', counted in Lands' : ''} <button type="button" class="btn btn-ghost" data-act="basics">Change…</button>`;
    }
    const addButton = (card, label) => `<button type="button" class="btn" data-add="${esc(card.collection_id || '')}" data-printing="${esc(card.printing_id)}" data-name="${esc(card.name)}" aria-label="Add ${esc(card.name)}">${label}</button>`;
    function drawSide() {
      const spells = main().filter(l => !l.land);
      const curve = [0, 1, 2, 3, 4, 5, 6, 7].map(n => sum(spells.filter(l => n === 7 ? l.cmc >= 7 : Math.floor(l.cmc) === n), l => l.quantity));
      const count = sum(spells, l => l.quantity);
      const tallest = Math.max(1, ...curve);
      const shorts = view.categories.filter(c => c.gap > 0).sort((a, b) => b.gap - a.gap);
      const colors = view.color_identity || [];
      const unowned = `/collection?q=${encodeURIComponent(`is:unowned id<=${colors.join('').toLowerCase() || 'c'}`)}`;
      $('side').innerHTML = `<section class="panel" aria-label="Template"><h2>Template<span class="end">tap one to see its cards</span></h2>${view.categories.map(c => {
          const key = CAT_KEY[c.name];
          return `<button type="button" class="tmpl${c.gap > 0 ? ' short' : ''}" data-cat="${key}" aria-pressed="${S.q === 'cat:' + key}"><span class="nm">${CAT_NAME[c.name]}</span><span class="n"><b>${c.count}</b> / ${c.target}</span><span class="bar"><i style="width:${Math.min(100, c.count / c.target * 100)}%"></i></span></button>`;
        }).join('')}</section>
        <section class="panel" aria-label="Curve"><h2>Curve<span class="end">${plural(count, 'spell')}${count ? ` · average ${(sum(spells, l => l.cmc * l.quantity) / count).toFixed(2)}` : ''}</span></h2>
          <div class="curve" role="img" aria-label="Mana curve: ${curve.map((n, i) => `${n} at ${i}${i === 7 ? '+' : ''}`).join(', ')}">${curve.map((n, i) =>
            `<div title="${plural(n, 'card')} at ${i}${i === 7 ? ' or more' : ''}"><b>${n}</b><i style="height:${n / tallest * 64}px"></i>${i}${i === 7 ? '+' : ''}</div>`).join('')}</div></section>
        <section class="panel" aria-label="To fill the gaps"><h2>To fill the gaps<span class="end">your free copies</span></h2>${shorts.map(c => `<h3 class="muted">${CAT_NAME[c.name]}: ${c.gap} short</h3>${
          c.suggestions.map(s => `<div class="sugg"><img src="${esc(small(s.image_uri))}" alt="" data-sugg="${esc(s.set_code)} ${esc(s.collector_number)}"><span>${esc(s.name)}<small>${DD.cost(s.mana_cost)} ${esc(s.type_line)}</small></span>${addButton(s, 'Add')}</div>`).join('')
          || `<p class="muted">None free in ${esc(colorWords(colors))}. <a href="${esc(unowned)}">Find some to buy…</a></p>`}`).join('') || '<p class="muted">Every category is at its target.</p>'}</section>`;
    }
    function drawHits() {
      $('hits').innerHTML = S.hits.length ? `<div class="panel hits" aria-label="Add to the deck"><h2>Add to the deck<span class="end">copies you own</span></h2>${S.hits.map(c =>
        `<div class="sugg"><img src="${esc(small(c.image_uri))}" alt=""><span>${esc(c.name)}<small>${ciHtml(c.color_identity)} ${esc(c.type_line)}</small></span>${addButton(c, 'Add')}</div>`).join('')}</div>` : '';
    }

    // ── Changing the deck ──
    // Every change reads the deck again; a refusal or failure is said in the bar.
    async function change(work, done) {
      S.refuse = null;
      try {
        const answer = await work();
        await load();
        if (done) DD.toast(typeof done === 'function' ? done(answer) : done);
        return true;
      } catch (e) {
        say(failureText(e));
        if (!(e instanceof Refused)) throw e;
        return false;
      }
    }
    // A request made outside a change (a sheet's reads) says its failure the same way.
    async function attempt(work) {
      try { await work(); } catch (e) { say(failureText(e)); if (!(e instanceof Refused)) throw e; }
    }
    async function add(collectionId, printingId, name) {
      const body = collectionId ? { collection_id: +collectionId, new: true } : { printing_id: printingId, new: true };
      if (await change(() => api(`/api/deck-builder/${deckId}/cards`, 'POST', body), collectionId ? `Added ${name}: a free copy, assigned` : `Added ${name}: to buy`)) setQuery('');
    }
    const assign = line => change(async () => {
      for (const id of freeIds(line)) await api(`/api/deck-builder/${deckId}/cards`, 'POST', { collection_id: id, zone: line.sideboard ? 'sideboard' : 'mainboard' });
    }, `Assigned a free copy of ${line.name}`);
    const take = line => change(() => api(`/api/decks/${deckId}/cards/move`, 'POST', { collection_ids: [line.place.copy_id], zone: line.sideboard ? 'sideboard' : 'mainboard' }),
      `Moved ${line.name} from ${line.place.name}; that ${PLACE_KIND[line.place.kind]} is now short one`);
    const cut = line => change(() => api(`/api/deck-builder/${deckId}/cards`, 'DELETE', { oracle_id: line.oracle_id }),
      `Removed ${line.name}${line.held ? '; its copy is free' : ''}`);

    const stillShort = () => {
      const away = main().filter(l => l.status === 'away'), buy = buyCount();
      return [buy ? `${plural(buy, 'card is', 'cards are')} still to buy` : '',
        ...away.map(l => `${l.name} is in ${placeName(l.place)}`)].filter(Boolean).join('; ');
    };
    async function reassemble() {
      const ids = freeLines().flatMap(freeIds);
      if (!ids.length) { say('No free copies to reassemble.'); return; }
      if (await change(() => api(`/api/decks/${deckId}/reassemble`, 'POST', { collection_ids: ids }))) {
        DD.toast([`Assigned ${plural(ids.length, 'free copy', 'free copies')}`, stillShort()].filter(Boolean).join('. '));
      }
    }
    async function materialize() {
      let result;
      if (!await change(async () => { result = await api(`/api/decks/${deckId}/materialize`, 'POST'); })) return;
      built(result);
    }
    function built(result) {
      const short = result.missing.map(m => `${m.name} (${m.short || m.expected} short)`).join(', ');
      say(`Built from your collection: ${plural(result.total_matched, 'card')} matched.${result.total_missing ? ` ${result.total_missing} missing: ${short}` : ''}`, { note: true });
    }

    // ── The header's Assign: the free copies reviewed, then one request ──
    const isOther = (l, c) => l.planned_printing_ids.length > 0 && !l.planned_printing_ids.includes(c.printing_id);
    const printed = c => `${c.set_code.toUpperCase()} #${c.collector_number}`;
    function assignSheet() {
      const picks = freeLines().flatMap(l => freeFor(l).map(c => ({ id: c.copy_id, name: l.name,
        other: isOther(l, c) ? { got: printed(c), want: printed(l) } : null })));
      S.refuse = null;
      drawRefusal();
      DD.reviewAssign({
        text: `Each is in no deck, cube, binder or box. Once ${view.deck.name} holds a copy no other deck or cube can take it; Release gives it back.${constructed() ? '' : ' The deck becomes Constructed.'}`,
        note: 'Assign these too, in place of the printing the plan names.',
        picks, missing: sum(main(), l => l.short),
        run: async ids => {
          let result;
          try {
            if (constructed()) {
              await api(`/api/decks/${deckId}/cards`, 'POST', { collection_ids: ids });
            } else {
              // Building takes what it finds, so the copies left out are named: every free one of another printing.
              const leave = ids.length < picks.length ? lines.flatMap(l => l.free.filter(c => isOther(l, c)).map(c => c.copy_id)) : [];
              result = await api(`/api/decks/${deckId}/materialize`, 'POST', { leave });
            }
          } catch (e) {
            await load();
            throw new Error(failureText(e));
          }
          await load();
          if (result) built(result);
          else DD.toast([`Assigned ${plural(ids.length, 'free copy', 'free copies')}`, stillShort()].filter(Boolean).join('. '));
        },
      });
    }

    // ── Sheets ──
    function form(title, html, buttons) {
      const body = document.createElement('div');
      body.className = 'sheet-form';
      body.innerHTML = `<h2>${esc(title)}</h2>${html}<div class="err" role="alert"></div><div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button>${buttons}</div>`;
      const sheet = DD.sheet(body);
      // A refusal stays in the sheet, so what was typed is still there to fix.
      const submit = async work => {
        try {
          await work();
          sheet.close();
          await load();
        } catch (e) {
          body.querySelector('.err').textContent = e instanceof Refused ? [e.body.error, ...(e.body.details || [])].join('\n') : String(e.message);
          if (!(e instanceof Refused)) throw e;
        }
      };
      return { body, sheet, submit };
    }
    function importList() {
      const { body, submit } = form('Import an expected list',
        '<label><span class="label">One card a line</span><textarea class="field" id="f-list" placeholder="1 Sol Ring (C21) 263"></textarea></label>',
        '<button type="button" class="btn btn-primary" id="f-import">Import</button>');
      body.querySelector('#f-import').addEventListener('click', () => submit(() =>
        api(`/api/decks/${deckId}/expected`, 'POST', { decklist: body.querySelector('#f-list').value })));
    }
    async function acquire() {
      const expected = await api(`/api/decks/${deckId}/expected`);
      const count = sum(expected, c => c.quantity || 1);
      const { previous } = await api(`/api/decks/${deckId}/acquire`);
      const run = () => change(() => api(`/api/decks/${deckId}/acquire`, 'POST'), r => `Added ${plural(r.cards_added, 'card')} to your collection`);
      if (!previous.length) { await run(); return; }
      const last = previous[0];
      const { body, sheet } = form('Add the expected cards to the collection',
        `<p>You already added this deck's cards on ${esc((last.created_at || '').slice(0, 10))} (${last.card_count} cards). Add another ${count}?</p>`,
        '<button type="button" class="btn btn-primary" id="f-again">Add anyway</button>');
      body.querySelector('#f-again').addEventListener('click', () => { sheet.close(); run(); });
    }
    async function details() {
      const groups = await api('/api/deck-groups');
      const d = view.deck;
      const commanders = [...(view.commander ? [view.commander] : []), ...[...lines].sort((a, b) => a.name.localeCompare(b.name))];
      const option = (value, label, chosen) => `<option value="${esc(value)}"${value === chosen ? ' selected' : ''}>${esc(label)}</option>`;
      const input = (id, label, value) => `<label><span class="label">${label}</span><input class="field" id="${id}" value="${esc(value)}"></label>`;
      const { body, submit } = form('Deck details',
        `${input('f-name', 'Name', d.name)}${input('f-description', 'Description', d.description)}
        <label><span class="label">State</span><select class="select" id="f-state">${['idea', 'ready', 'constructed'].map(s => option(s, s[0].toUpperCase() + s.slice(1), d.state)).join('')}</select></label>
        <label><span class="label">Commander</span><select class="select" id="f-commander">${option('', 'None', '')}${commanders.map(c =>
          option(`${c.oracle_id}|${c.printing_id}`, c.name, view.commander && c.oracle_id === view.commander.oracle_id ? `${c.oracle_id}|${c.printing_id}` : null)).join('')}</select></label>
        ${input('f-sleeve', 'Sleeve', d.sleeve_color)}${input('f-box', 'Deck box', d.deck_box)}${input('f-storage', 'Storage', d.storage_location)}
        <label><span class="label">Group</span><select class="select" id="f-group">${option('', 'No group', '')}${groups.map(g => option(g.name, g.name, d.deck_group)).join('')}</select></label>`,
        '<button type="button" class="btn btn-primary" id="f-save">Save</button>');
      const value = id => body.querySelector(`#${id}`).value.trim() || null;
      body.querySelector('#f-save').addEventListener('click', () => submit(() => {
        const [oracle, printing] = (value('f-commander') || '|').split('|');
        return api(`/api/decks/${deckId}`, 'PUT', {
          name: value('f-name'), description: value('f-description'), state: value('f-state'),
          commander_oracle_id: oracle || null, commander_printing_id: printing || null,
          sleeve_color: value('f-sleeve'), deck_box: value('f-box'), storage_location: value('f-storage'), deck_group: value('f-group') });
      }));
    }
    async function basics() {
      const colors = view.color_identity || [];
      // A field for each basic the deck lists, and for each its colours use.
      const have = Object.fromEntries(lines.filter(l => l.basic && !l.sideboard).map(l => [l.name, l.quantity]));
      const names = [...new Set([...(colors.length ? colors.map(c => BASIC_OF[c]) : ['Wastes']), ...Object.keys(have)])];
      const { body, submit } = form('Basic lands',
        names.map(name => `<label><span class="label">${name}</span><input class="field" type="number" min="0" inputmode="numeric" data-basic="${name}" value="${have[name] || 0}"></label>`).join(''),
        '<button type="button" class="btn" id="f-recommend">Recommended</button><button type="button" class="btn btn-primary" id="f-save">Save</button>');
      const inputs = [...body.querySelectorAll('[data-basic]')];
      // The split the mana analysis recommends, by the colour pips of the spells.
      body.querySelector('#f-recommend').addEventListener('click', () => attempt(async () => {
        const { basics_split: split } = await api(`/api/deck-builder/${deckId}/mana-analysis`);
        for (const input of inputs) input.value = split[input.dataset.basic]?.count ?? 0;
      }));
      body.querySelector('#f-save').addEventListener('click', () => submit(async () => {
        const counts = Object.fromEntries(inputs.map(i => [i.dataset.basic, Number(i.value)]));
        const { short } = await api(`/api/deck-builder/${deckId}/basics`, 'PUT', counts);
        const said = Object.entries(short).map(([name, free]) => `Only ${free} of ${counts[name]} ${name} are free.`);
        if (said.length) say(said.join(' '));
      }));
    }
    function deleteDeck() {
      const { body } = form('Delete deck', `<p>Delete “${esc(view.deck.name)}”? Its cards are unassigned, not deleted.</p>`,
        '<button type="button" class="btn btn-danger" id="f-delete">Delete</button>');
      body.querySelector('#f-delete').addEventListener('click', () => attempt(async () => {
        await api(`/api/decks/${deckId}`, 'DELETE');
        location.href = '/decks';
      }));
    }
    async function printings(line) {
      const found = await api(`/api/printings/by-oracle/${line.oracle_id}`);
      const { body, sheet } = form(`Another printing of ${line.name}`, DD.card.printingPicker(found, line.printing_id), '');
      body.querySelector('.printings').addEventListener('click', e => {
        const pick = e.target.closest('[data-printing]');
        if (!pick || pick.dataset.printing === line.printing_id) return;
        sheet.close();
        change(() => api(`/api/decks/${deckId}/expected-cards/swap`, 'POST', { old_printing_id: line.printing_id, new_printing_id: pick.dataset.printing }),
          `${line.name} is planned in that printing now`);
      });
    }

    // ── Buying, sharing ──
    function buyFrom(cards, where) {
      if (where === 'ck') return copyAndOpen(buildCKList(cards), 'https://www.cardkingdom.com/builder');
      if (where === 'tcg') {
        const { urls, tooLong } = splitTCGMassEntry(buildTCGList(cards).split('\n'));
        if (urls.length < 2 && !tooLong.length) { window.open(urls[0], '_blank'); return; }
        const note = document.createElement('span');
        renderTcgParts(note, urls, tooLong);
        say(note.innerHTML, { note: true, html: true });
        return;
      }
      return attempt(async () => {
        const { added, errors } = await api('/api/wishlist/bulk', 'POST', { cards });
        if (errors.length) say(errors.map(e => e.error || e).join('; '));
        else DD.toast(`Added ${plural(added.length, 'card')} to the wishlist`);
      });
    }
    const buyItems = () => [['tcg', 'TCGplayer'], ['ck', 'Card Kingdom'], ['wish', 'Add them to the wishlist']]
      .map(([k, label]) => ({ label, onSelect: () => buyFrom(missing(), k) }));
    async function copy(text, done) {
      await navigator.clipboard.writeText(text);
      DD.toast(done);
    }
    const share = () => attempt(async () => {
      const cards = await api(`/api/decks/${deckId}/cards`);
      const pairs = cards.map(c => `${c.set_code}:${c.collector_number}`);
      await copy(`${location.origin}/collection?cards=${pairs.join(',')}&view=grid`, 'Copied a link to these cards');
    });
    const copyList = () => copy([...(view.commander ? [{ ...view.commander, quantity: 1 }] : []), ...main()]
      .map(c => `${c.quantity} ${c.name} (${c.set_code.toUpperCase()}) ${c.collector_number}`).join('\n'), 'Copied the list');

    function moreItems() {
      const onPhone = phone.matches ? [
        ...(freeCount() ? [{ label: `Assign ${plural(freeCount(), 'free copy', 'free copies')}`, onSelect: assignSheet }] : [{ label: 'Open the deck', href: `/decks/${deckId}` }]),
        ...(buyCount() ? [{ label: `Buy the ${buyCount()} missing…`, onSelect: () => DD.menu(page.querySelector('[data-act="more"]'), buyItems()) }] : []), '-'] : [];
      return [...onPhone,
        { label: 'Deck details…', onSelect: () => attempt(details) },
        { label: 'Import an expected list…', onSelect: importList },
        ...(view.has_plan ? [{ label: 'Add the expected cards to the collection…', onSelect: () => attempt(acquire) }] : []),
        ...(!constructed() && !freeCount() ? [{ label: 'Build from my collection', onSelect: materialize }] : []),
        { label: 'Reassemble from my collection', onSelect: reassemble },
        { label: 'Basic lands…', onSelect: () => attempt(basics) },
        { label: 'Copy a link to these cards', onSelect: share },
        { label: 'Copy the list', onSelect: copyList },
        '-',
        { label: 'Open the deck page', href: `/decks/${deckId}` },
        { label: 'Delete deck…', danger: true, onSelect: deleteDeck }];
    }
    const groupItems = () => [
      ...[['cat', 'category'], ['type', 'type'], ['st', 'copy']].map(([k, label]) => ({ label: `Group by ${label}`, checked: S.group === k, onSelect: () => { S.group = k; drawTable(); } })),
      '-',
      ...[['cmc', 'mana value'], ['name', 'name'], ['price', 'price']].map(([k, label]) => ({ label: `Sort by ${label}`, checked: S.sort === k,
        onSelect: () => { S.sort = k; S.dir = k === 'price' ? 'desc' : 'asc'; drawTable(); } }))];

    // ── The card sheet ──
    // `row` is a line, the commander, or a suggestion; only a line, named by its oracleId, has
    // an "In this deck" part.
    function openCard(row, oracleId) {
      const setCn = `${encodeURIComponent(row.set_code)}/${encodeURIComponent(row.cn)}`, cardPage = `/card/${setCn}`;
      const card = { ...row };
      let full = null, copies = null;
      const readFull = async () => (full ??= await api(`/api/card/by-set-cn?set=${encodeURIComponent(row.set_code)}&cn=${encodeURIComponent(row.cn)}`));
      const copiesNow = async printingId => (await api(`/api/collection/copies?printing_id=${printingId}`)).map(DD.card.copyOf);
      const reread = async () => { copies = await copiesNow((await readFull()).printing_id); };
      const load = {
        card: async () => {
          const found = await readFull();
          return { ...found, set: found.set_code.toUpperCase(), cn: found.collector_number, tcg: found.tcg_price, ck: found.ck_price };
        },
        copies: async () => {
          const found = await copiesNow((await readFull()).printing_id);
          copies ??= found;   // a write's own read is the newer one
        },
        history: async () => DD.card.series(await api(`/api/price-history/${setCn}`)),
      };
      const inDeck = () => {
        const l = oracleId && lineOf(oracleId);
        if (!l) return '';
        const button = (name, label, cls = '') => `<button type="button" class="btn ${cls}" data-act="line-${name}">${esc(label)}</button>`;
        return `<section class="sect"><div class="sect-head"><h2>In this deck</h2><span class="stats">${esc(standing(l)[0])}</span></div>
          <div class="in-deck"><label>Category<select class="select" data-setcat="${esc(l.oracle_id)}">${view.categories.map(c =>
            `<option value="${esc(c.name)}"${c.name === l.category ? ' selected' : ''}>${CAT_NAME[c.name]}</option>`).join('')}</select></label>
          <div class="row">${l.status === 'free' ? button('assign', 'Assign the free copy', 'btn-primary') : ''}${takes(l) ? button('take', `Take it from ${l.place.name}`) : ''}${l.status === 'buy' ? button('buy', 'Buy it…') : ''}
            ${!constructed() && l.planned ? button('printing', 'Another printing…') : ''}${button('cut', 'Remove from the deck', 'btn-ghost')}</div></div></section>`;
      };
      const ctx = {
        copies: () => copies,
        load,
        flavor: () => [card.flavor_text],
        extra: inDeck,
        act(name, { copy: held, sheet }) {
          const l = oracleId && lineOf(oracleId);
          // A refusal is said in the page's bar, so the sheet gets out of its way.
          const after = async work => {
            let done = false;
            try { done = await change(work); } finally { if (!done) sheet.close(); }
            if (done) { await reread(); sheet.refresh(); }
          };
          if (name === 'line-assign') { sheet.close(); assign(l); }
          else if (name === 'line-take') { sheet.close(); take(l); }
          else if (name === 'line-cut') { sheet.close(); cut(l); }
          else if (name === 'line-printing') { sheet.close(); attempt(() => printings(l)); }
          else if (name === 'line-buy') DD.menu(sheet.el.querySelector('[data-act="line-buy"]'),
            [['tcg', 'TCGplayer'], ['ck', 'Card Kingdom'], ['wish', 'Add it to the wishlist']].map(([k, label]) => ({ label, onSelect: () => buyFrom([{ name: l.name, set_code: l.set_code, collector_number: l.collector_number }], k) })));
          else if (name === 'tcg' || name === 'ck') buyFrom([{ name: card.name, set_code: card.set_code, collector_number: card.cn }], name);
          else if (name === 'want' || name === 'want-one') buyFrom([{ name: card.name, set_code: card.set_code, collector_number: card.cn }], 'wish');
          else if (name.startsWith('status-')) after(() => api(`/api/collection/${held.id}/dispose`, 'POST', { new_status: name.slice(7) }));
          else if (name === 'receive') after(() => api(`/api/collection/${held.id}/receive`, 'POST'));
          else if (name === 'delete') {
            const confirm = form('Delete copy', `<p>Delete copy #${esc(held.id)}? This cannot be undone.</p>`,
              '<button type="button" class="btn btn-danger" id="f-delete">Delete</button>');
            confirm.body.querySelector('#f-delete').addEventListener('click', () => {
              confirm.sheet.close();
              after(() => api(`/api/collection/${held.id}?confirm=true`, 'DELETE'));
            });
          }
          else if (name === 'go' && held) location.href = held.where.href;
          // Everything else a copy can have done to it is the card page's.
          else location.href = cardPage;
        },
      };
      DD.card.sheet.open(card, ctx);
    }

    // ── Listening ──
    $('q').addEventListener('input', e => {
      S.q = e.target.value;
      drawTable();
      drawSide();
      attempt(find);
    });
    const ACTS = {
      assignfree: assignSheet,
      buy: button => DD.menu(button, buyItems()),
      more: button => DD.menu(button, moreItems()),
      groupmenu: button => DD.menu(button, groupItems()),
      basics: () => attempt(basics),
      unrefuse: () => { S.refuse = null; drawRefusal(); },
    };
    page.addEventListener('click', e => {
      const t = e.target;
      const act = t.closest('[data-act]');
      if (act) { ACTS[act.dataset.act](act); return; }
      const line = t.closest('[data-line]');
      if (line) { ({ assign, take })[line.dataset.line](lineOf(line.dataset.oracle)); return; }
      const adding = t.closest('[data-add]');
      if (adding) { add(adding.dataset.add, adding.dataset.printing, adding.dataset.name); return; }
      const cat = t.closest('[data-cat]');
      if (cat) { setQuery(S.q === 'cat:' + cat.dataset.cat ? '' : 'cat:' + cat.dataset.cat); return; }
      const shownAs = t.closest('[data-view]');
      if (shownAs) { S.view = shownAs.dataset.view; localStorage.setItem('dd-builder-view', S.view); drawTable(); return; }
      const sorted = t.closest('[data-sort]');
      if (sorted) {
        const k = sorted.dataset.sort;
        S.dir = S.sort === k ? (S.dir === 'asc' ? 'desc' : 'asc') : k === 'price' ? 'desc' : 'asc';
        S.sort = k;
        drawTable();
        page.querySelector(`[data-sort="${k}"]`).focus();
        return;
      }
      const term = t.closest('[data-q]');
      if (term) { e.preventDefault(); setQuery(term.dataset.q); return; }
      if (t.closest('[data-cmd]')) { openCard(cardRow(view.commander)); return; }
      const sugg = t.closest('[data-sugg]');
      if (sugg) { const [set, cn] = sugg.dataset.sugg.split(' '); openCard(cardRow(view.categories.flatMap(c => c.suggestions || []).find(s => s.set_code === set && s.collector_number === cn))); return; }
      if (t.closest('a, button')) return;
      const row = t.closest('.trow[data-i]');
      if (row) { const c = rows[+row.dataset.i]; openCard(c, c.oracle_id); }
    });
    page.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('.trow, [data-cmd]')) e.target.click(); });
    // A card's category, chosen in its sheet (which is outside #page).
    document.addEventListener('change', e => {
      const select = e.target.closest('[data-setcat]');
      if (!select) return;
      const line = lineOf(select.dataset.setcat);
      change(() => api(`/api/deck-builder/${deckId}/category`, 'PUT', { oracle_id: line.oracle_id, category: select.value }),
        `${line.name} counts as ${CAT_NAME[select.value].toLowerCase()} now`);
    });
    phone.addEventListener('change', () => view && drawHead());

    attempt(async () => {
      await load();
      if (new URLSearchParams(location.search).has('import')) {
        history.replaceState(null, '', location.pathname);
        importList();
      }
    });
  }

  if (deckId) buildPage();
  else createPage();
})();
