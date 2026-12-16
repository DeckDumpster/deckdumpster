/* card-parts.js — the pieces the card page and the collection's card sheet share, so the two cannot drift apart:
   rules text, a copy row, the copy sheet, the Buy/Sell/copy menus, and the price chart. Depends on components.js (DD). */
(function () {
  const esc = DD.esc;
  const phone = () => matchMedia('(max-width: 599px)').matches;

  const WHERE = { deck: 'Deck', cube: 'Cube', binder: 'Binder', box: 'Box', order: 'Order' };
  const STATUS = { owned: '', ordered: 'badge-accent', listed: 'badge-warn', lost: 'badge-danger-soft' };
  const STATUS_LABEL = { owned: 'Owned', ordered: 'On order', listed: 'Listed', lost: 'Lost' };
  const CONDITION = { NM: 'Near Mint', LP: 'Lightly Played', MP: 'Moderately Played', HP: 'Heavily Played', D: 'Damaged' };
  const SERIES = [['tcgplayer_normal', 'TCGplayer market', 'TCG', 1], ['cardkingdom_buylist_normal', 'Card Kingdom buys at', 'CK buys', 2]];
  const RANGES = [['3M', 3], ['6M', 6], ['All', 0]];

  // Rules text with its symbols: {T} → the tap symbol, {C} → colourless mana.
  const rules = t => esc(t).replace(/\{([^}]+)\}/g, (_, s) => `<i class="ms ms-${({ T: 'tap', Q: 'untap' })[s] || s.toLowerCase().replace('/', '')} ms-cost" aria-label="{${s}}"></i>`);
  const money = v => v == null ? '—' : '$' + Number(v).toFixed(2);

  // ── Search links: every value search_cards can name opens the collection searched for it. ──
  // On the collection page a click on [data-q] puts the term in the search; elsewhere the href opens the collection with ?q=.
  const term = (k, v) => `${k}:${/[\s"]/.test(v) ? `"${String(v).replace(/"/g, '')}"` : v}`;
  const ql = (t, html, cls = '') => `<a class="ql${cls ? ' ' + cls : ''}" href="collection.html?q=${encodeURIComponent(t)}" data-q="${esc(t)}" title="Search ${esc(t)}">${html}</a>`;
  const TREAT = [[p => p.border_color === 'borderless', 'BL', 'Borderless', 'is:borderless'],
    [p => fe(p).includes('showcase'), 'SC', 'Showcase frame', 'is:showcase'], [p => fe(p).includes('extendedart'), 'EA', 'Extended art', 'is:extendedart'],
    [p => p.full_art && p.border_color !== 'borderless', 'FA', 'Full art', 'is:fullart'], [p => fe(p).includes('inverted'), 'IN', 'Inverted frame', 'is:inverted'],
    [p => p.promo, 'P', 'Promo', 'is:promo']];
  const fe = p => Array.isArray(p.frame_effects) ? p.frame_effects : JSON.parse(p.frame_effects || '[]');
  const Q = {
    name: n => ql(`"${n}"`, esc(n)),
    // The cost searches the exact cost; each symbol inside it is not a link of its own (one tap target, not five).
    cost: (manaCost, mv) => manaCost ? ql(`m:${manaCost.split(' // ')[0]}`, DD.cost(manaCost), 'qcost') + (mv != null ? ` ${ql(`mv=${mv}`, `<span class="mv num">${mv}</span>`, 'qmv')}` : '') : '',
    // Every word of the type line, supertypes and subtypes alike.
    type: line => esc(line).split(/(\s+|—)/).map(w => /^[\w'’-]+$/.test(w) ? ql(`t:${w.toLowerCase()}`, w) : w).join(''),
    setmark: p => `<span class="setmark r-${esc(p.rarity)}">${ql(`r:${p.rarity}`, `<i class="ss ss-${esc(p.set.toLowerCase())} ss-fw"></i>`)}${ql(`s:${p.set.toLowerCase()}`, esc(p.set))} ${ql(`s:${p.set.toLowerCase()} cn:${p.cn}`, esc(p.cn))}</span>`,
    set: p => ql(`s:${p.set.toLowerCase()}`, esc(p.set_name)),
    rarity: r => ql(`r:${r}`, r[0].toUpperCase() + r.slice(1)),
    treatments: p => TREAT.filter(([t]) => t(p)).map(([, s, l, t]) => ql(t, s, 'tag').replace('title="Search', `title="${l} · search`)).join(''),
    artist: a => a ? ql(term('a', a), esc(a)) : '',
    finish: f => ql(f === 'nonfoil' ? 'not:foil' : `is:${f}`, f === 'nonfoil' ? 'non-foil' : esc(f)),
    pt: (p, t) => `${ql(`pow=${p}`, esc(p))}/${ql(`tou=${t}`, esc(t))}`,
    keyword: k => ql(term('kw', k.toLowerCase()), esc(k)),
  };

  // One copy: id, finish, condition, status (one chip), then where it sits at the right edge. key goes on data-c.
  function copyRow(c, key) {
    const w = c.where, free = w.kind === 'unassigned';
    const st = c.status === 'owned' ? `<span class="st">Owned</span>` : `<span class="badge ${STATUS[c.status] || 'badge-warn'}">${STATUS_LABEL[c.status] || c.status}</span>`;
    const where = free ? `<span class="where free"><span class="k"></span><span class="n">Free</span></span>`
      : `<span class="where"><span class="k">${WHERE[w.kind]}</span><a href="#" data-go="${w.kind}">${esc(w.name)}${w.kind === 'order' ? ' — in the mail' : ''}</a></span>`;
    return `<div class="copyrow" data-c="${key}" tabindex="0" role="row">
      <span class="cid">#${c.id}</span>
      <span class="fin${c.finish === 'foil' ? ' foil' : ''}">${c.finish === 'foil' ? '✦ foil' : '—'}</span>
      <span class="cond">${esc(c.cond)}</span>${st}${where}</div>`;
  }

  // One copy, in a sheet: what it is, where it sits, what can be done to it.
  // card: { name }, p: the printing { set, cn, set_name, rarity, image, tcg }, c: the copy, hist: its history or null.
  function copySheet(card, p, c, hist) {
    const w = c.where;
    const whereText = w.kind === 'unassigned' ? 'Free — in no deck, cube, binder or box' : `${WHERE[w.kind]} · <a href="#" data-go="${w.kind}">${esc(w.name)}</a>${w.kind === 'order' ? ' (in the mail)' : ''}`;
    const primary = c.status === 'ordered' ? ['receive', 'Mark received'] : ['move', w.kind === 'unassigned' ? 'Put in…' : 'Move to…'];
    return `<div class="copysheet">
      <div class="head">${DD.frame({ name: card.name, rarity: p.rarity, set: p.set, image: p.image, finish: c.finish })}<div><h2>${esc(card.name)}</h2>
        <div class="muted">${DD.setmark(p)} · ${esc(p.set_name)}</div><div class="muted num">Copy #${c.id}</div></div></div>
      <dl class="facts">
        <dt>Status</dt><dd>${c.status === 'owned' ? 'Owned' : `<span class="badge ${STATUS[c.status] || 'badge-warn'}">${STATUS_LABEL[c.status] || c.status}</span>`}${c.seller ? ` · <a href="#" data-go="order">${esc(c.seller)}</a>` : ''}</dd>
        <dt>Where</dt><dd>${whereText}</dd>
        <dt>Finish</dt><dd>${c.finish === 'foil' ? 'Foil' : 'Non-foil'}</dd>
        <dt>Condition</dt><dd>${CONDITION[c.cond] || c.cond}</dd>
        ${c.paid != null ? `<dt>Paid</dt><dd class="num">${money(c.paid)}</dd>` : ''}
        <dt>Worth</dt><dd class="num">${money(p.tcg)} <span class="muted">TCGplayer market</span></dd>
      </dl>
      ${hist ? `<ul class="hist">${hist.map(h => `<li>${h.at.slice(0, 10)} · ${esc(h.what)}</li>`).join('')}</ul>` : ''}
      <div class="foot">
        <button class="btn" data-act="status" aria-haspopup="menu">Status ▾</button>
        <button class="btn" data-act="edit">Edit…</button>
        <button class="btn btn-icon" data-act="copymore" aria-label="More" aria-haspopup="menu">⋯</button>
        <button class="btn btn-primary" data-act="${primary[0]}">${primary[1]}</button>
      </div></div>`;
  }

  // Menus. Buy: the TCGplayer market price is on the button and beside its store; the API has no Card Kingdom sell price.
  const BUY = p => [['tcg', `TCGplayer <span class="end num">${money(p.tcg)}</span>`], ['ck', 'Card Kingdom'], ['-'], ['want', 'Add to wishlist']];
  // Sell: only for a printing you hold an owned copy of; the price on the button is what Card Kingdom pays.
  const sellable = p => p.copies.some(c => c.status === 'owned');
  const SELL = p => { const n = p.copies.filter(c => c.status === 'owned').length;
    return [['cksell', `Card Kingdom buylist <span class="end num">${money(p.ck_buy)}</span>`], ['tcglist', 'List on TCGplayer'], ['-'],
      ['marklisted', n > 1 ? `Mark a copy listed… <span class="end">${n} owned</span>` : 'Mark listed'], ['marksold', n > 1 ? 'Mark a copy sold…' : 'Mark sold']]; };
  const COPYMORE = [['printing', 'Change printing…'], ['refinish', 'Refinish from photo'], ['reprocess', 'Re-run recognition'], ['-'], ['delete', 'Delete copy…', 'danger']];
  const STATUSES = [['owned', 'Owned'], ['listed', 'Listed for sale'], ['sold', 'Sold'], ['traded', 'Traded'], ['gifted', 'Gifted'], ['lost', 'Lost']];
  const menuHtml = items => `<div class="menu-list" role="menu">${items.map(([k, l, cls]) => k === '-' ? '<hr>' : `<button role="menuitem" data-act="${k}"${cls ? ` class="${cls}"` : ''}>${l}</button>`).join('')}</div>`;

  // Buy ▾ and Sell ▾ for the printing in view; primary is true while you have none of the card.
  const buyRow = (p, primary) => `<div class="buyrow"><button class="btn${primary ? ' btn-primary' : ''}" data-act="buy" aria-haspopup="menu" title="TCGplayer market price">Buy${p.tcg != null ? ` · <span class="num">${money(p.tcg)}</span>` : ''} ▾</button>
    ${sellable(p) ? `<button class="btn" data-act="sell" aria-haspopup="menu" title="What Card Kingdom pays">Sell${p.ck_buy != null ? ` · <span class="num">${money(p.ck_buy)}</span>` : ''} ▾</button>` : ''}</div>`;

  // ── Price history: one printing, its series on one dollar axis ──
  // box: the .pricebox element; seg: the range control (its parent is hidden when there is one range); H: { series key: [[date, price]] } or null.
  // state.range is read and written. note: what to say when there is no history.
  function priceBox(box, seg, H, p, state, note) {
    seg.innerHTML = '';
    seg.parentElement.hidden = !H;
    if (!H) { box.innerHTML = `<p class="muted" style="margin:0">Now ${money(p.tcg)} on TCGplayer; Card Kingdom buys at ${money(p.ck_buy)}.${note ? `<br>${note}` : ''}</p>`; return; }
    // Only the series this printing has, and only the ranges its history is long enough to need.
    const have = SERIES.filter(([k]) => H[k]?.length);
    const first = Math.min(...have.map(([k]) => +new Date(H[k][0][0]))), last = Math.max(...have.map(([k]) => +new Date(H[k].at(-1)[0])));
    const ranges = RANGES.filter(([, m]) => !m || last - first > m * 30.4 * 864e5);
    if (!ranges.some(r => r[0] === state.range)) state.range = 'All';
    seg.innerHTML = ranges.map(([l]) => `<button data-r="${l}" aria-pressed="${state.range === l}">${l}</button>`).join('');
    seg.parentElement.hidden = ranges.length < 2;
    const months = RANGES.find(r => r[0] === state.range)[1];
    const from = months ? last - months * 30.4 * 864e5 : 0;
    const ser = have.map(([k, name, short, n]) => ({ k, name, short, n, pts: H[k].map(([d, v]) => [+new Date(d), v, d]).filter(([t]) => t >= from) }));
    const missing = SERIES.filter(s => !have.includes(s)).map(s => s[1]);
    // A legend for two series; one series is named by the line's end label and this caption.
    box.innerHTML = `<div class="serieskey">${ser.length > 1 ? ser.map(s => `<span><i style="background:var(--series-${s.n})"></i>${s.name}</span>`).join('') : esc(ser[0].name)}
        ${missing.length ? `<span>No ${missing.map(m => m.split(' ').slice(0, 2).join(' ')).join(' or ')} prices for this printing</span>` : ''}
        ${last - first < 60 * 864e5 ? `<span>Tracked since ${new Date(first).toLocaleDateString('en', { month: 'short', day: 'numeric' })}</span>` : ''}</div>
      <div class="chart"></div>
      <details><summary>Show as a table</summary>${priceTable(ser)}</details>`;
    drawChart(box.querySelector('.chart'), ser);
  }

  function priceTable(ser) {
    const dates = [...new Set(ser.flatMap(s => s.pts.map(p => p[2])))].sort().reverse();
    const at = (s, d) => s.pts.find(p => p[2] === d)?.[1];
    return `<table class="table"><thead><tr><th>Date</th>${ser.map(s => `<th class="r">${s.name}</th>`).join('')}</tr></thead><tbody>${
      dates.map(d => `<tr><td class="num">${d}</td>${ser.map(s => `<td class="r num">${at(s, d) != null ? money(at(s, d)) : '<span class="muted">—</span>'}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }

  function drawChart(el, ser) {
    const W = el.clientWidth, H = 220, L = 40, R = phone() ? 72 : 104, T = 8, B = 24;
    const xs = ser.flatMap(s => s.pts.map(p => p[0])), ys = ser.flatMap(s => s.pts.map(p => p[1]));
    const x0 = Math.min(...xs), x1 = Math.max(...xs);
    const step = niceStep(Math.max(...ys) / 4), yMax = Math.ceil(Math.max(...ys) / step) * step;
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
      ${ser.map(s => `<path class="line s${s.n}" d="${s.pts.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ' ' + Y(p[1]).toFixed(1)).join('')}"/>`).join('')}
      ${ends.map(({ s, y }) => `<circle class="dot${s.n}" r="4" cx="${X(s.pts.at(-1)[0])}" cy="${Y(s.pts.at(-1)[1])}"/>
        <text class="endlab" x="${X(s.pts.at(-1)[0]) + 10}" y="${y + 4}">${phone() ? '' : s.short + ' '}${money(s.pts.at(-1)[1])}</text>`).join('')}
      <g class="hover" visibility="hidden"><line class="xhair" y1="${T}" y2="${H - B}"/>${ser.map(s => `<circle class="dot${s.n}" r="4"/>`).join('')}</g>
      <rect x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent" class="hit"/></svg><div class="tip" hidden></div>`;
    const hover = el.querySelector('.hover'), tip = el.querySelector('.tip');
    const near = (s, t) => s.pts.reduce((a, p) => Math.abs(p[0] - t) < Math.abs(a[0] - t) ? p : a);
    const move = e => {
      const r = el.querySelector('svg').getBoundingClientRect(), px = (e.clientX - r.left) * W / r.width;
      const t = x0 + (px - L) / (W - L - R) * (x1 - x0), at = ser.map(s => near(s, t)), tx = X(at[0][0]);
      hover.setAttribute('visibility', 'visible');
      hover.querySelector('line').setAttribute('x1', tx); hover.querySelector('line').setAttribute('x2', tx);
      hover.querySelectorAll('circle').forEach((c, i) => { c.setAttribute('cx', X(at[i][0])); c.setAttribute('cy', Y(at[i][1])); });
      tip.hidden = false;
      tip.innerHTML = `<div class="muted">${new Date(at[0][0]).toLocaleDateString('en', { month: 'short', day: 'numeric', year: 'numeric' })}</div>` +
        ser.map((s, i) => `<div><i style="background:var(--series-${s.n})"></i>${s.short} <b class="num">${money(at[i][1])}</b></div>`).join('');
      const left = tx * r.width / W;
      tip.style.left = Math.min(left + 12, r.width - tip.offsetWidth) + 'px'; tip.style.top = '4px';
      if (left + 12 + tip.offsetWidth > r.width) tip.style.left = (left - tip.offsetWidth - 12) + 'px';
    };
    const hit = el.querySelector('.hit');
    hit.addEventListener('pointermove', move); hit.addEventListener('pointerdown', move);
    hit.addEventListener('pointerleave', () => { hover.setAttribute('visibility', 'hidden'); tip.hidden = true; });
  }
  function niceStep(raw) { const m = 10 ** Math.floor(Math.log10(raw)); return [1, 2, 2.5, 5, 10].map(f => f * m).find(s => s >= raw); }

  // What each action does, for the mock's toast.
  const SAYS = { cksell: 'Opens Card Kingdom\'s buylist for this printing', tcglist: 'Opens TCGplayer seller listing for this printing', marklisted: 'Picks the copy, then sets it listed', marksold: 'Picks the copy, then sets it sold',
    want: 'Added to the wishlist', tcg: 'Opens TCGplayer for this printing', ck: 'Opens Card Kingdom for this printing', move: 'Opens a picker: decks, cubes, binders, boxes, or free',
    receive: 'Marked received: the copy is owned', edit: 'Opens a form: finish, condition, paid', printing: 'Opens a picker of printings', refinish: 'Re-reads foil from the photo',
    reprocess: 'Re-runs recognition on the photo', delete: 'Asks to confirm in a sheet', deck: 'Opens the deck page', cube: 'Opens the cube page', order: 'Opens the order page', binder: 'Opens the binder page', box: 'Opens the box page' };
  const says = k => SAYS[k] || (STATUSES.find(s => s[0] === k) ? `Status set to ${k}` : k);

  DD.card = { Q, term, WHERE, STATUS, STATUS_LABEL, CONDITION, rules, money, copyRow, copySheet, BUY, SELL, sellable, COPYMORE, STATUSES, menuHtml, buyRow, priceBox, says };
})();

/* ── The card sheet: a short card page, opened from any list of cards (collection, deck, cube) ──
   DD.card.sheet.open(row, ctx) shows the row's printing: the card with its search links and flavor text, its prices, every copy
   of the printing (each opens the copy sheet), the wishlist entry, and the price history. The page gives ctx:
     host      the sheet host (DD.sheetHost())
     copies(c) the copies of the row's printing, in copyRow's shape; a copy with guessed: true is one the mock built from the row
     history(k), flavor(k)  by "SET CN": price series, and flavor text per face
     wish(c)   the wishlist entry for the card, or null
     menu(anchor, html)  how the page opens a menu
     note      what to say under price history the mock does not have
   DD.card.sheet.click(e) handles a click in the sheet and returns true when it did. */
(function () {
  const esc = DD.esc, TWO_FACED = ['transform', 'modal_dfc', 'reversible_card', 'double_faced_token'];
  const arr = v => Array.isArray(v) ? v : JSON.parse(v || '[]');
  let CS = null, ctx = null;
  const pOf = c => ({ set: c.set, cn: c.cn, set_name: c.set_name, rarity: c.rarity, image: c.image_uri, tcg: c.tcg, ck_buy: c.ck, artist: c.artist,
    finishes: arr(c.finishes || '["nonfoil"]'), border_color: c.border_color, frame_effects: arr(c.fe || c.frame_effects), full_art: c.full_art, promo: c.promo, copies: ctx.copies(c) });

  // The sheet shows what the printing is worth; buying and selling are the card page's (its Buy and Sell menus).
  // Each price links where it comes from: the market price to the printing on Scryfall, the buylist price to Card Kingdom.
  const priceLine = (p, c) => {
    const sf = `https://scryfall.com/card/${(c.set_code || p.set).toLowerCase()}/${p.cn}`;
    const ck = c.ck_url || `https://www.cardkingdom.com/catalog/search?search=header&filter%5Bname%5D=${encodeURIComponent(c.name.split(' // ')[0])}`;
    return `<dl class="pprice"><div><dt>Market</dt><dd>${p.tcg != null ? `<a class="num" href="${sf}" target="_blank" rel="noopener" title="TCGplayer market price, on Scryfall">${DD.card.money(p.tcg)}</a>` : '<span class="muted">—</span>'}</dd></div>
      <div><dt>CK buys at</dt><dd>${p.ck_buy != null ? `<a class="num" href="${ck}" target="_blank" rel="noopener" title="Card Kingdom buylist price">${DD.card.money(p.ck_buy)}</a>` : '<span class="muted">—</span>'}</dd></div></dl>`;
  };
  function html(c, face) {
    const p = pOf(c), card = { name: c.name.split(' // ')[0] }, two = TWO_FACED.includes(c.layout);
    CS = { c, p, card, face, range: CS?.c === c ? CS.range : 'All' };
    const img = face ? p.image.replace('/front/', '/back/') : p.image;
    const faces = c.name.split(' // '), types = (c.type_line || '').split(' // '), texts = (c.oracle_text || '').split('\n//\n');
    const w = ctx.wish(c), guessed = p.copies.some(x => x.guessed);
    const Q = DD.card.Q, fin = p.finishes.map(Q.finish).join(', ');
    const pt = c.power != null && !face ? `<div class="muted num" style="margin-top:var(--space-2)">${Q.pt(c.power, c.toughness)}</div>` : '';
    const flavor = (ctx.flavor(`${p.set} ${p.cn}`) || [])[face];
    const kws = (c.keywords || []).length ? `<div class="keywords">${c.keywords.map(Q.keyword).join('')}</div>` : '';
    return `<div class="cardsheet">
      <div class="ctitlebox"><div class="ctitle"><h2>${Q.name(faces[face] || faces[0])}</h2>${face ? '' : Q.cost(c.mana_cost, c.cmc)}</div>
        <div class="ctype">${Q.type(types[face] || types[0])}</div></div>
      <div class="side">${DD.frame({ name: faces[face], rarity: p.rarity, set: p.set, image: img, finish: c.finish })}
        ${two ? `<button class="btn btn-ghost flip" data-act="flip" title="Show ${esc(faces[face ? 0 : 1])}">↻ Flip</button>` : ''}
        <div class="cap"><div class="pset">${Q.set(p)}</div>
          <div class="pmeta pline">${Q.setmark(p)}${Q.treatments(p)}</div>
          <div class="pmeta">${Q.rarity(p.rarity)} · ${Q.artist(p.artist)} · ${fin}</div></div>
        ${priceLine(p, c)}</div>
      <div class="main">
        <div class="oracle"><p class="rules">${DD.card.rules(texts[face] ?? texts[0])}</p>${pt}${flavor ? `<p class="flavor">${esc(flavor)}</p>` : ''}${kws}</div>
        ${ctx.extra ? ctx.extra(c) : ''}
        <section class="sect"><header><h2>Your copies</h2><span class="stats">${p.copies.length ? `<b>${p.copies.length}</b> of ${esc(p.set)} #${esc(p.cn)}` : 'none of this printing'}</span></header>
          ${p.copies.length ? `<div class="rows" role="grid">${p.copies.map((x, j) => DD.card.copyRow(x, j)).join('')}</div>` : `<div class="none">You have no copy of this printing.<button class="btn" data-act="add-one">Add a copy…</button></div>`}
          ${guessed ? `<p class="loading">The mock builds these from the row; the sheet loads each copy from get_card.</p>` : ''}</section>
        ${w ? `<section class="sect lists"><header><h2>On your wishlist</h2><span class="stats">${w.set_code ? 'this printing' : 'any printing'} · added ${esc(w.added_at)}</span></header>
          <div class="rows"><div class="lrow"><span class="k">Want</span><div>${esc(w.name)}${w.notes ? `<small>${esc(w.notes)}</small>` : ''}</div></div></div></section>` : ''}
        <section class="sect"><header><h2>Price</h2><span class="stats">${DD.setmark(p)}</span><div class="end"><div class="seg" id="cs-range" role="group" aria-label="Range"></div></div></header>
          <div class="pricebox" id="cs-price"></div></section>
      </div></div>
    <div class="cardsheet-foot">${w ? `<button class="btn" data-act="wl-remove">Remove from wishlist</button>` : `<button class="btn" data-act="want-one">Want</button>`}
      <button class="btn" data-act="add-one">Add a copy…</button><a class="btn btn-primary" href="card.html">Card page →</a></div>`;
  }
  // Price history is drawn once the sheet is in the page, since the chart measures its box.
  function drawPrice() {
    const box = document.getElementById('cs-price'); if (!box) return;
    DD.card.priceBox(box, document.getElementById('cs-range'), ctx.history(`${CS.p.set} ${CS.p.cn}`) || null, CS.p, CS, ctx.note);
  }
  function open(c, context, face = 0) { if (context) ctx = context; DD.openSheet(ctx.host, html(c, face)); drawPrice(); }
  // One copy: the card page's copy sheet, with the way back.
  function openCopy(j) {
    DD.openSheet(ctx.host, `<button class="btn btn-ghost" data-act="cs-back" style="margin-bottom:var(--space-2)">← ${esc(CS.card.name)}</button>` + DD.card.copySheet(CS.card, CS.p, CS.p.copies[j], null));
  }
  function click(e) {
    if (!CS || ctx.host.hidden) return false;
    const t = e.target, a = t.closest('[data-act]'), k = a?.dataset.act;
    const m = { status: () => DD.card.STATUSES, copymore: () => DD.card.COPYMORE }[k];
    if (m) { e.preventDefault(); e.stopPropagation(); ctx.menu(a, DD.card.menuHtml(m())); return true; }
    if (k === 'flip') { e.stopPropagation(); open(CS.c, null, CS.face ? 0 : 1); return true; }
    if (k === 'cs-back') { e.stopPropagation(); open(CS.c, null, CS.face); return true; }
    const cr = t.closest('.cardsheet .copyrow');
    if (cr && !t.closest('[data-go]')) { e.stopPropagation(); openCopy(+cr.dataset.c); return true; }
    const rr = t.closest('#cs-range [data-r]');
    if (rr) { e.stopPropagation(); CS.range = rr.dataset.r; drawPrice(); return true; }
    return false;
  }
  DD.card.sheet = { open, click, get current() { return CS; } };
})();
