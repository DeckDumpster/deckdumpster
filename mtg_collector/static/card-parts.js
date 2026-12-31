/* The card parts every list of cards shares: the parts of the card modal
   (card-modal.js) and the card page, the grid and binder tiles, and the cards-a-row control. Load components.js first.

   A card is a row in card-table.js's shape, and those also read layout, oracle_text, power,
   toughness, loyalty, defense (the last four also as face1_*, the back face's), keywords, artist, finishes, finish, border_color, frame_effects, full_art, promo.
   Load copy-status.js too: it names what a copy may become.

   DD.card.copyRows(copies, {selected, panel}), copyPanel(copy, options), buyRow(card, copies),
   menuItems(name, card, copies, copy, onSelect) and priceHistory(box, controls, H, state, options)
                                           one card's rows, buttons and chart
   DD.card.friendsLine(friends)            what friends have of a card, on one line; '' with none
   DD.card.friendsSection(friends)         the same, a row a friend under its heading; '' with none.
                                           friends is [{name, count, free}]
   DD.card.series(answer)                  /api/price-history's answer as history takes it
   DD.card.hasPrices(H)                    whether any of it can be charted
   DD.card.priceStores()                   a promise of the stores you price by, from Settings
   DD.card.treatTags(card)                 a tag per treatment the printing has
   DD.card.flipButton(card, face)          the button to the other face of a card that turns; face is 0 or 1
   DD.card.rulesText(card, face, stats)    the rules box's text, a second spell in a panel of its own
   DD.card.faceImage(card, face)           {image, turned} for DD.frame
   DD.card.finishPips(owned)               a pip per finish, owned as binderTile takes it
   DD.card.grid(cards)                     the grid of card images
   DD.card.binderTile(card)                art, finish pips, number, price; card.owned is
                                           [{finish, qty}], one per finish the printing exists in; a
                                           second argument adds a page's own states (see binderTile)
   DD.card.binder(root, cardOf, onPip)     onPip(card, finish) for a tapped pip
   DD.card.gridSize(onChange, store?)      the cards-a-row control, kept on this device; a page
                                           that remembers its own count passes its key, and one
                                           with its own range passes a () => {key, start, max} */
(function () {
  const esc = DD.esc, money = DD.money;
  const phone = matchMedia('(max-width: 599px)');
  const WHERE = { deck: 'Deck', cube: 'Cube', binder: 'Binder', box: 'Box', order: 'Order' };
  const STATUS = { owned: '', ordered: 'badge-accent', listed: 'badge-warn', lost: 'badge-danger-soft' };
  const STATUS_LABEL = { owned: 'Owned', ordered: 'On order', listed: 'Listed', lost: 'Lost' };
  const FINISH = { nonfoil: ['N', 'Non-foil'], foil: ['F', 'Foil'], etched: ['E', 'Etched'] };
  // Colour is the store (1, 2); a foil series is the same colour, dashed (3, 4). store is the
  // name the price_sources setting gives it. Etched copies are priced as foil.
  const SERIES = [
    { key: 'tcgplayer_normal', name: 'TCGplayer market', short: 'TCG', n: 1, store: 'tcg', foil: false },
    { key: 'cardkingdom_buylist_normal', name: 'Card Kingdom buys at', short: 'CK buys', n: 2, store: 'ck', foil: false },
    { key: 'tcgplayer_foil', name: 'TCGplayer foil', short: 'TCG foil', n: 3, store: 'tcg', foil: true },
    { key: 'cardkingdom_buylist_foil', name: 'Card Kingdom buys foil at', short: 'CK foil', n: 4, store: 'ck', foil: true }];
  const STORES = { tcg: 'TCGplayer', ck: 'Card Kingdom' };
  const HELD = ['owned', 'ordered', 'listed'];
  const RANGES = [['3M', 3], ['6M', 6], ['All', 0]];

  const arr = v => Array.isArray(v) ? v : JSON.parse(v || '[]');
  const statusChip = s => `<span class="badge ${STATUS[s] ?? 'badge-warn'}">${esc(STATUS_LABEL[s] || s)}</span>`;

  // Rules text with its symbols: {T} → the tap symbol, {C} → colourless mana.
  const rules = t => esc(t).replace(/\{([^}]+)\}/g, (_, s) => `<i class="ms ${DD.symbolClass(s)} ms-cost" aria-label="{${s}}"></i>`);

  // ── Search links: every value search_cards can name opens the collection searched for it. ──
  const term = (k, v) => `${k}:${/[\s"]/.test(v) ? `"${String(v).replace(/"/g, '')}"` : v}`;
  const ql = (t, html, cls = '') => `<a class="ql${cls ? ' ' + cls : ''}" href="/collection?q=${encodeURIComponent(t)}" title="Search ${esc(t)}">${html}</a>`;
  const effects = p => arr(p.frame_effects);
  const TREAT = [[p => p.border_color === 'borderless', 'BL', 'Borderless', 'is:borderless'],
    [p => effects(p).includes('showcase'), 'SC', 'Showcase frame', 'is:showcase'], [p => effects(p).includes('extendedart'), 'EA', 'Extended art', 'is:extendedart'],
    [p => p.full_art && p.border_color !== 'borderless', 'FA', 'Full art', 'is:fullart'], [p => effects(p).includes('inverted'), 'IN', 'Inverted frame', 'is:inverted'],
    [p => p.promo, 'P', 'Promo', 'is:promo']];
  const Q = {
    name: n => ql(`"${n}"`, esc(n)),
    // The cost searches the exact cost; its symbols are one tap target, not one each. A split
    // card's two costs are both drawn.
    cost: manaCost => manaCost ? ql(`m:${manaCost.split(' // ')[0]}`, manaCost.split(' // ').map(DD.cost).join('<span class="muted">//</span>'), 'qcost') : '',
    // Every word of the type line, supertypes and subtypes alike.
    type: line => line.split(/(\s+|—)/).map(w => /^[\w'’-]+$/.test(w) ? ql(`t:${w.toLowerCase()}`, esc(w)) : esc(w)).join(''),
    setmark: c => `<span class="setmark r-${esc(c.rarity)}">${ql(`r:${c.rarity}`, `<i class="ss ss-${esc(DD.keyrune(c.set_code))} ss-fw"></i>`)}${ql(`s:${c.set_code}`, esc(c.set))} ${ql(`s:${c.set_code} cn:${c.cn}`, esc(c.cn))}</span>`,
    set: c => ql(`s:${c.set_code}`, esc(c.set_name)),
    rarity: r => r ? ql(`r:${r}`, esc(r[0].toUpperCase() + r.slice(1))) : '',
    treatments: c => TREAT.filter(([t]) => t(c)).map(([, short, , q]) => ql(q, short, 'tag')).join(''),
    artist: a => a ? ql(term('a', a), esc(a)) : '',
    finish: f => ql(f === 'nonfoil' ? 'not:foil' : `is:${f}`, f === 'nonfoil' ? 'non-foil' : esc(f)),
    pt: (p, t) => `${ql(`pow=${p}`, esc(p))}/${ql(`tou=${t}`, esc(t))}`,
    loyalty: v => `Loyalty ${ql(`loy=${v}`, esc(v))}`,
    keyword: k => ql(term('kw', k.toLowerCase()), esc(k)),
  };

  // The numbers one face prints: power/toughness, loyalty, defense. '' for a face with none.
  const faceStats = (card, face) => {
    const of = stat => card[face ? `face1_${stat}` : stat];
    return [of('power') != null && Q.pt(of('power'), of('toughness')),
      of('loyalty') != null && Q.loyalty(of('loyalty')),
      of('defense') != null && `Defense ${esc(of('defense'))}`].filter(Boolean).join(' · ');
  };

  // The rules box's text. A spell printed beside the card's rules has a panel of its own under
  // them; a split card's halves are two panels, and the lines both end with (Fuse, a Room's doors)
  // are said once, after them. `card.faces` has the parts; `stats` (html) goes with the card's rules.
  const para = t => t ? `<p class="rules">${rules(t)}</p>` : '';
  const spell = f => `<div class="spell"><div class="shead"><span class="sname">${esc(f.name)}</span>${DD.cost(f.mana_cost)}<span class="stype">${Q.type(f.type_line)}</span></div>${para(f.oracle_text)}</div>`;
  function rulesText(card, face, stats = '') {
    const text = card.oracle_text || '';
    if (!card.faces) return para(DD.turns(card) ? text.split('\n//\n')[face] ?? text : text) + stats;
    if (card.layout !== 'split') return para(card.faces[0].oracle_text) + stats + spell(card.faces[1]);
    const halves = card.faces.map(f => f.oracle_text.split('\n')), shared = [];
    while (halves[0].length && halves[1].length && halves[0].at(-1) === halves[1].at(-1)) { shared.unshift(halves[0].pop()); halves[1].pop(); }
    return `<div class="halves">${card.faces.map((f, i) => spell({ ...f, oracle_text: halves[i].join('\n') })).join('')}</div>${para(shared.join('\n'))}`;
  }
  // What a card's frame shows of a face: the back's own image, or a flip card's one image turned.
  const faceImage = (card, face) => ({ image: face && card.layout !== 'flip' ? card.image_uri.replace('/front/', '/back/') : card.image_uri,
    turned: !!face && card.layout === 'flip' });

  // ── Copies ──
  const fromText = c => (c.from ? `<a href="${esc(c.from.href)}">${esc(c.from.name)}</a>` : 'Import');
  // A printing's copies, the one held longest first; those still on order last. selected is a
  // copy id; panel is the html opened under that row (a phone's; a wider screen has it in the
  // card's left column).
  const copyRows = (copies, { selected, panel = '' } = {}) => [...copies].sort((a, b) => !a.landedAt - !b.landedAt || String(a.landedAt).localeCompare(String(b.landedAt)))
    .map(c => copyRow(c, String(c.id) === String(selected)) + (String(c.id) === String(selected) ? panel : '')).join('');
  // One copy: condition (✦ after it when foil or etched), the day it landed, status, and where it sits.
  function copyRow(c, selected) {
    const w = c.where, free = w.kind === 'unassigned';
    const name = w.name + (w.kind === 'order' ? ' — in the mail' : '');
    const where = free ? '<span class="where free">Free</span>'
      : `<span class="where" title="${esc(name)}">${esc(name)}</span>`;
    return `<div class="copyrow" data-c="${esc(c.id)}" aria-selected="${!!selected}" tabindex="0" role="row">
      <span class="cond">${esc(c.cond)}${c.finish === 'nonfoil' ? '' : ` <i title="${esc(FINISH[c.finish]?.[1] || c.finish)}">✦</i>`}</span>
      <span class="landed num">${esc(c.landed || '—')}</span>${c.status === 'owned' ? '<span class="st">Owned</span>' : statusChip(c.status)}${where}</div>`;
  }

  // The panel of the copy selected: what it is, where it sits, what can be done to it. A page
  // that does more with a copy adds to it: finish is the Finish value, facts more <dt><dd>
  // pairs, more what follows them, foot the buttons.
  function copyPanel(c, { finish, condition, paid, facts = '', more = '', foot }) {
    const w = c.where, free = w.kind === 'unassigned';
    return `<div class="copypanel" data-copy="${esc(c.id)}">
      <div class="ph"><span>Copy · ${esc(c.cond)} · ${esc(FINISH[c.finish]?.[1] || c.finish)}</span><button type="button" class="btn btn-ghost btn-icon" data-panel-close aria-label="Close">✕</button></div>
      <dl class="pfacts">
        ${free ? '' : `<dt>Where</dt><dd>${w.href ? `<a href="${esc(w.href)}">${esc(w.name)}</a>` : esc(w.name)}${w.kind === 'order' ? ' (in the mail)' : ''}</dd>`}
        <dt>From</dt><dd>${fromText(c)}</dd>
        <dt>Paid</dt><dd class="num">${paid ?? (c.paid != null ? money(c.paid) : '—')}</dd>
        ${condition != null ? `<dt>Condition</dt><dd>${condition}</dd>` : ''}
        ${finish != null ? `<dt>Finish</dt><dd>${finish}</dd>` : ''}
        ${c.sale != null ? `<dt>Sold for</dt><dd class="num">${money(c.sale)}</dd>` : ''}
        ${facts}
      </dl>
      ${more}
      <div class="foot">${foot}</div></div>`;
  }

  // ── Buy and Sell. Sell is offered only for a printing you hold an owned copy of; the price on
  // Buy is the TCGplayer market price, on Sell what Card Kingdom pays. ──
  const owned = copies => copies.filter(c => c.status === 'owned').length;
  const buyRow = (card, copies) => `<div class="buyrow"><button type="button" class="btn${copies.length ? '' : ' btn-primary'}" data-act="buy" aria-haspopup="menu" title="TCGplayer market price">Buy${card.tcg != null ? ` · <span class="num">${money(card.tcg)}</span>` : ''} ▾</button>
    ${owned(copies) ? `<button type="button" class="btn" data-act="sell" aria-haspopup="menu" title="What Card Kingdom pays">Sell${card.ck != null ? ` · <span class="num">${money(card.ck)}</span>` : ''} ▾</button>` : ''}</div>`;
  const MENUS = {
    buy: card => [['tcg', 'TCGplayer', money(card.tcg)], ['ck', 'Card Kingdom'], ['-'], ['want', 'Add to wishlist']],
    sell: (card, copies) => [['cksell', 'Card Kingdom buylist', money(card.ck)], ['tcglist', 'List on TCGplayer'], ['-'],
      ...(owned(copies) > 1 ? [['marklisted', 'Mark a copy listed…', `${owned(copies)} owned`], ['marksold', 'Mark a copy sold…']]
        : [['marklisted', 'Mark listed'], ['marksold', 'Mark sold']])],
    status: (card, copies, copy) => copy.allowed_statuses.map(to => [`status-${to}`, copyStatusLabel(copy.status, to)]),
  };
  function menuLabel(text, end) {
    const label = document.createDocumentFragment();
    label.append(text);
    if (end) {
      const node = document.createElement('span');
      node.className = 'end num';
      node.textContent = end;
      label.append(node);
    }
    return label;
  }

  // A menu's entries (buy, sell, status) as DD.menu takes them.
  const menuItems = (name, card, copies, copy, onSelect) => MENUS[name](card, copies, copy).map(([k, text, end]) =>
    k === '-' ? '-' : { label: menuLabel(text, end), onSelect: () => onSelect(k) });

  // ── Price history: one printing, its series on one dollar axis ──
  const hasPrices = H => SERIES.some(({ key }) => H[key]?.length);
  // Read once for the page; a failed read is not kept.
  let storesRead;
  const priceStores = () => storesRead ??= DD.fetchJson('/api/settings', undefined, 'your settings')
    .then(settings => (settings.price_sources || 'tcg,ck').split(','))
    .catch(e => { storesRead = undefined; throw e; });
  // Mine or All prices, for every chart until the page is left.
  let allPrices = false;

  // Mine is the finishes of your copies of the printing (every finish, with none) from the stores
  // you price by; All prices is every series it has, offered to an owner when it adds a line.
  // copies are the printing's own, marks are prices drawn across the chart, and controls is where
  // the two choices go.
  function drawHistory(box, controls, H, state, { copies = [], stores = Object.keys(STORES), marks = [] } = {}) {
    const held = copies.filter(c => HELD.includes(c.status));
    const foils = new Set(held.map(c => c.finish !== 'nonfoil'));
    const every = SERIES.filter(({ key }) => H[key]?.length);
    const mine = every.filter(s => stores.includes(s.store) && (!held.length || foils.has(s.foil)));
    const choice = held.length > 0 && mine.length < every.length;
    const have = choice && allPrices ? every : mine;
    const first = Math.min(...have.map(({ key }) => +new Date(H[key][0][0]))), last = Math.max(...have.map(({ key }) => +new Date(H[key].at(-1)[0])));
    // Only the ranges the history is long enough to need.
    const ranges = RANGES.filter(([, m]) => !m || last - first > m * 30.4 * 864e5);
    if (!ranges.some(r => r[0] === state.range)) state.range = 'All';
    const button = (data, label, on) => `<button type="button" ${data} aria-pressed="${on}">${label}</button>`;
    controls.innerHTML = (choice ? `<div class="seg cs-which" role="group" aria-label="Prices shown">${button('data-all="0"', 'Mine', !allPrices)}${button('data-all="1"', 'All prices', allPrices)}</div>` : '')
      + (ranges.length > 1 ? `<div class="seg cs-range" role="group" aria-label="Range">${ranges.map(([l]) => button(`data-r="${l}"`, l, state.range === l)).join('')}</div>` : '');
    controls.onclick = e => {
      const { all, r } = e.target.closest('button')?.dataset ?? {};
      if (r) state.range = r;
      else if (all) allPrices = all === '1';
      else return;
      drawHistory(box, controls, H, state, { copies, stores, marks });
      controls.querySelector(r ? `[data-r="${r}"]` : `[data-all="${all}"]`)?.focus();
    };
    const months = RANGES.find(r => r[0] === state.range)[1];
    const from = months ? last - months * 30.4 * 864e5 : 0;
    const ser = have.map(s => ({ ...s, pts: H[s.key].map(([d, v]) => [+new Date(d), v, d]).filter(([t]) => t >= from) }))
      .filter(s => s.pts.length);
    // A store you price by with no line: it has no price at all, or none for the finish you own.
    // A finish you own that no store has a price for is said once, with no store.
    const finish = foils.has(true) ? 'foil ' : 'non-foil ';
    const unpriced = held.length && !every.some(s => foils.has(s.foil)) ? [finish]
      : stores.filter(store => !have.some(s => s.store === store))
        .map(store => `${STORES[store]} ${every.some(s => s.store === store) ? finish : ''}`);
    const missing = unpriced.map(what => `<span>No ${what}prices for this printing</span>`).join('');
    // A legend for two series; one series is named by this caption.
    box.innerHTML = `<div class="serieskey">${ser.length > 1 ? ser.map(s => `<span><i class="k${s.n}"></i>${s.name}</span>`).join('') : ser.map(s => `<span>${s.name}</span>`).join('')}
        ${missing}
        ${have.length && last - first < 60 * 864e5 ? `<span>Tracked since ${new Date(first).toLocaleDateString('en', { month: 'short', day: 'numeric' })}</span>` : ''}</div>
      ${ser.length ? `<div class="chart"></div>
      <details><summary>Show as a table</summary>${priceTable(ser)}</details>` : ''}`;
    if (ser.length) drawChart(box.querySelector('.chart'), ser, marks);
  }

  function priceTable(ser) {
    const dates = [...new Set(ser.flatMap(s => s.pts.map(p => p[2])))].sort().reverse();
    const at = (s, d) => s.pts.find(p => p[2] === d)?.[1];
    return `<table class="table"><thead><tr><th>Date</th>${ser.map(s => `<th class="r">${s.name}</th>`).join('')}</tr></thead><tbody>${
      dates.map(d => `<tr><td class="num">${esc(d)}</td>${ser.map(s => `<td class="r num">${at(s, d) != null ? money(at(s, d)) : '<span class="muted">—</span>'}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }

  function niceStep(raw) { const m = 10 ** Math.floor(Math.log10(raw)); return [1, 2, 2.5, 5, 10].map(f => f * m).find(s => s >= raw); }

  function drawChart(el, ser, marks) {
    const W = el.clientWidth, H = 220, L = 40, R = phone.matches ? 72 : 104, T = 8, B = 24;
    const xs = ser.flatMap(s => s.pts.map(p => p[0])), ys = ser.flatMap(s => s.pts.map(p => p[1]));
    const x0 = Math.min(...xs), x1 = Math.max(...xs), top = Math.max(...ys) || 1;
    const step = niceStep(top / 4), yMax = Math.ceil(top / step) * step;
    const X = t => L + (t - x0) / (x1 - x0 || 1) * (W - L - R), Y = v => T + (1 - v / yMax) * (H - T - B);
    const ticks = []; for (let v = 0; v <= yMax + 1e-9; v += step) ticks.push(v);
    const months = []; { const d = new Date(x0); d.setDate(1); d.setMonth(d.getMonth() + 1); for (; +d <= x1; d.setMonth(d.getMonth() + (x1 - x0 > 200 * 864e5 ? 2 : 1))) months.push(+d); }
    // End labels in text ink beside each line's last point, pushed apart when they would collide.
    const ends = ser.map(s => ({ s, y: Y(s.pts.at(-1)[1]) })).sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 16) ends[i].y = ends[i - 1].y + 16;
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Price history">
      <g class="grid">${ticks.map(v => `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/>`).join('')}</g>
      <g class="axis">${ticks.map(v => `<text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">$${v % 1 ? v.toFixed(2) : v}</text>`).join('')}
        ${months.map(t => `<text x="${X(t)}" y="${H - 6}" text-anchor="middle">${new Date(t).toLocaleString('en', { month: 'short' })}</text>`).join('')}</g>
      ${marks.filter(v => v <= yMax).map(v => `<line class="mark" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="marklab" x="${L + 4}" y="${Y(v) - 4}">Paid ${money(v)}</text>`).join('')}
      ${ser.map(s => `<path class="line s${s.n}" d="${s.pts.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1)).join('')}"/>`).join('')}
      ${ends.map(({ s, y }) => `<circle class="dot${s.n}" r="4" cx="${X(s.pts.at(-1)[0])}" cy="${Y(s.pts.at(-1)[1])}"/>
        <text class="endlab" x="${X(s.pts.at(-1)[0]) + 10}" y="${y + 4}">${phone.matches ? '' : s.short + ' '}${money(s.pts.at(-1)[1])}</text>`).join('')}
      <g class="hover" visibility="hidden"><line class="xhair" y1="${T}" y2="${H - B}"/>${ser.map(s => `<circle class="dot${s.n}" r="4"/>`).join('')}</g>
      <rect x="${L}" y="0" width="${W - L - R}" height="${H}" opacity="0" class="hit"/></svg><div class="tip" hidden></div>`;
    const cross = el.querySelector('.hover'), tip = el.querySelector('.tip');
    const near = (s, t) => s.pts.reduce((a, p) => Math.abs(p[0] - t) < Math.abs(a[0] - t) ? p : a);
    const move = e => {
      const r = el.querySelector('svg').getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
      const t = x0 + (px - L) / (W - L - R) * (x1 - x0), at = ser.map(s => near(s, t)), tx = X(at[0][0]);
      cross.setAttribute('visibility', 'visible');
      cross.querySelector('line').setAttribute('x1', tx); cross.querySelector('line').setAttribute('x2', tx);
      cross.querySelectorAll('circle').forEach((c, i) => { c.setAttribute('cx', X(at[i][0])); c.setAttribute('cy', Y(at[i][1])); });
      tip.hidden = false;
      tip.innerHTML = `<div class="muted">${new Date(at[0][0]).toLocaleDateString('en', { month: 'short', day: 'numeric', year: 'numeric' })}</div>` +
        ser.map((s, i) => `<div><i class="k${s.n}"></i>${s.short} <b class="num">${money(at[i][1])}</b></div>`).join('');
      const left = tx * r.width / W;
      tip.style.left = (left + 12 + tip.offsetWidth > r.width ? left - tip.offsetWidth - 12 : left + 12) + 'px';
      tip.style.top = '4px';
    };
    const hit = el.querySelector('.hit');
    hit.addEventListener('pointermove', move);
    hit.addEventListener('pointerdown', move);
    hit.addEventListener('pointerleave', () => { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; });
  }

  // The button under a two-faced card's picture names the face it turns to, with that face's
  // symbol. A reversible card has one name for both faces. A printing under a name of its own is
  // named by its front alone, so the back's comes from oracle_name.
  function flipButton(card, face) {
    const [front, back] = card.name.split(' // ');
    const other = face ? front : back ?? card.oracle_name?.split(' // ')[1] ?? front;
    return `<button type="button" class="btn btn-ghost flip" data-act="flip" title="Show ${esc(other)}" aria-label="Show ${esc(other)}"><i class="ms ms-dfc-${face ? 'front' : 'back'}" aria-hidden="true"></i><span>${esc(other)}</span></button>`;
  }

  // GET /api/price-history's answer as priceHistory charts it.
  const series = answer => Object.fromEntries(Object.entries(answer).map(([k, points]) => [k, points.map(p => [p.date, p.price])]));

  // ── Tiles ──
  const tile = c => `<div class="tile${c.status === 'ordered' ? ' dim' : ''}" data-i="${c.i}" tabindex="0" title="${esc(c.name)}">${DD.frame(c)}${DD.count(c.qty)}</div>`;
  const grid = cards => `<div class="tiles">${cards.map(tile).join('')}</div>`;

  const treatTags = c => TREAT.filter(([t]) => t(c)).map(([, short, label]) => `<span class="tag" title="${label}">${short}</span>`).join('');

  // A pip per finish the printing exists in; owned is [{finish, qty}].
  const finishPips = owned => owned.map(({ finish, qty }) => {
    const [letter, label] = FINISH[finish];
    return `<button type="button" class="pip ${finish}${qty ? ' on' : ''}" data-pip="${finish}" title="${label}: ${qty} — tap to add one" aria-label="Add a ${label.toLowerCase()} copy (${qty} held)">${qty > 1 ? qty : letter}</button>`;
  }).join('');

  // A page's own states of the tile; a list of what you hold passes none. down is the card face down, giving
  // nothing away. bare says nothing about holdings on the art (no dimming, count or want mark). cls, artCls,
  // marks (beside the treatment tags), over (on the art), more (after the finish pips), price (in place of the
  // TCGplayer one) and foot (under the row) add to it. finish is the card's own, where owned is not about it.
  function binderTile(c, { down, bare, cls = '', artCls = '', marks = '', over = '', more = '', price, foot = '', finish = DD.finishOf(c) } = {}) {
    if (down) return `<div class="bt down" data-tile="${c.i}"><div class="art" data-i="${c.i}" tabindex="0" title="Turn it over" aria-label="Turn a card over"><span class="back"></span></div><div class="pips"></div></div>`;
    const held = c.owned.reduce((n, o) => n + o.qty, 0), wanted = !held && c.wishlist_id != null;
    const state = bare || held ? '' : wanted ? 'want' : 'need';
    const pips = finishPips(c.owned);
    const treat = marks + treatTags(c);
    price ??= c.tcg != null ? `<a class="pr" href="${esc(DD.ctable.sfUrl(c))}" target="_blank" rel="noopener" title="TCGplayer market, on Scryfall">${money(c.tcg)}</a>` : '';
    return `<div class="bt ${state} ${cls}" data-tile="${c.i}"><div class="art ${artCls}" data-i="${c.i}" tabindex="0" title="${esc(c.name)}">
      ${DD.finished(`<img src="${esc(c.image_uri)}" alt="${esc(c.name)}" loading="lazy">`, finish)}
      ${bare ? '' : DD.count(held)}${!bare && wanted ? '<span class="badge badge-warn w">Want</span>' : ''}${over}${treat ? `<span class="tr">${treat}</span>` : ''}</div>
      <div class="pips"><span class="cn">#${esc(c.cn)}</span>${pips}${more}${price}</div>${foot}</div>`;
  }
  function binder(root, cardOf, onPip) {
    root.addEventListener('click', e => {
      const pip = e.target.closest('[data-pip]');
      if (pip) onPip(cardOf(+pip.closest('[data-tile]').dataset.tile), pip.dataset.pip);
    });
  }

  // ── Cards a row: − n +, one count for a phone and one for a wider screen. ──
  // mount(host) draws the control in a toolbar; menuItems() is the same control for a ⇅ menu.
  function gridSize(onChange, store = 'dd-gcols') {
    const range = typeof store === 'function' ? store
      : () => phone.matches ? { key: `${store}-phone`, start: 2, max: 4 } : { key: store, start: 6, max: 12 };
    const read = () => {
      const { key, start, max } = range();
      const kept = parseInt(localStorage.getItem(key), 10);
      return kept >= 1 ? Math.min(kept, max) : start;
    };
    const hosts = new Set();
    const draw = host => {
      host.classList.add('gridsize');
      DD.stepper(host, { value: read(), min: 1, max: range().max, labels: ['Fewer a row', 'More a row'], onChange: n => {
        localStorage.setItem(range().key, n);
        for (const other of hosts) if (other !== host) draw(other);
        onChange(n);
      } });
    };
    const mount = host => { hosts.add(host); draw(host); };
    phone.addEventListener('change', () => { hosts.forEach(draw); onChange(read()); });
    return {
      get value() { return read(); },
      mount,
      menuItems() {
        for (const host of hosts) if (!host.isConnected) hosts.delete(host);
        const host = document.createElement('div');
        mount(host);
        return [{ heading: 'Cards a row' }, { node: host }];
      },
    };
  }

  // A row of GET /api/collection/copies as these parts take a copy.
  function copyOf(c) {
    const [kind, id, name] = c.deck_id ? ['deck', c.deck_id, c.deck_name] : c.cube_id ? ['cube', c.cube_id, c.cube_name]
      : c.binder_id ? ['binder', c.binder_id, c.binder_name] : c.box_id ? ['box', c.box_id, c.box_name]
      : c.status === 'ordered' && c.order_id ? ['order', c.order_id, c.seller_name || c.order_number] : ['unassigned', null, ''];
    const href = id && `/${{ deck: 'decks', cube: 'cubes', binder: 'binders', box: 'boxes', order: 'orders' }[kind]}/${id}`;
    const cond = { 'Near Mint': 'NM', 'Lightly Played': 'LP', 'Moderately Played': 'MP', 'Heavily Played': 'HP', Damaged: 'D' }[c.condition] || c.condition;
    // The day in the browser's timezone; a bare date is already one.
    const landed = c.landed_at && (c.landed_at.length === 10 ? c.landed_at : new Date(c.landed_at).toLocaleDateString('en-CA'));
    const from = c.source && { name: c.source.name, href: `/${c.source.kind === 'order' ? 'orders' : 'batches'}/${c.source.id}` };
    return { id: c.id, finish: c.finish, cond, status: c.status, where: { kind, name, href }, paid: c.purchase_price, seller: c.seller_name,
      landedAt: c.landed_at, landed, from,
      sale: c.sale_price,
      order: c.order_id && { id: c.order_id, label: `${c.seller_name || ''} #${c.order_number || ''}` },
      allowed_statuses: c.allowed_statuses, status_allows_delete: c.status_allows_delete };
  }

  // Another printing of a card, told apart by art: GET /api/printings/by-oracle's rows, each a button with data-printing.
  const printingPicker = (printings, currentId) => `<div class="printings">${printings.map(p =>
    `<button type="button" class="btn btn-ghost" data-printing="${esc(p.printing_id)}" aria-current="${p.printing_id === currentId}" aria-label="${esc(p.set_name)} ${esc(p.collector_number)}">
      <span><img src="${esc((p.image_uri || '').replace('/normal/', '/small/'))}" alt="" loading="lazy">${esc(p.set_code.toUpperCase())} ${esc(p.collector_number)}${p.owned_count ? ` · ${p.owned_count} owned` : ''}</span></button>`).join('')}</div>`;

  // What friends have of a card (services/friends_cards.py, holders), said one way everywhere.
  const freeWords = n => (n ? `${n} free` : 'none free');
  const friendSays = f => `${f.name || 'No name'} has ${f.count}, ${freeWords(f.free)}`;
  const friendsLine = friends => (!friends?.length ? '' : friends.length === 1 ? friendSays(friends[0])
    : `${friends.length} friends, ${freeWords(friends.reduce((n, f) => n + f.free, 0))}`);
  const friendsSection = friends => (!friends?.length ? '' : `<section class="sect friends"><div class="sect-head"><h2>Friends</h2></div>
    <div class="rows">${friends.map(f => `<div class="friendrow">${esc(friendSays(f))}</div>`).join('')}</div></section>`);

  DD.card = { Q, term, rules, friendsLine, friendsSection, rulesText, faceImage, faceStats, copyOf, printingPicker, copyRows, copyPanel, menuItems, priceHistory: drawHistory, hasPrices, priceStores, buyRow, series, treatTags, finishPips, flipButton, tile, grid, binderTile, binder, gridSize };
})();
