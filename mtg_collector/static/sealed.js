// sealed.js: the sealed page. The list holds one row a product and a standing (held,
// opened, gone), its entries counted; a row opens the product's sheet. The search box is the
// only filter. Depends on components.js and card-table.js.
(() => {
  const esc = DD.esc;
  const money = DD.money;
  const byId = id => document.getElementById(id);

  const STATUS = { owned: 'Owned', listed: 'Listed', opened: 'Opened', sold: 'Sold', traded: 'Traded', gifted: 'Gifted' };
  const BUCKET = { owned: 'held', listed: 'held', opened: 'opened', sold: 'gone', traded: 'gone', gifted: 'gone' };
  // What each standing may become, as SealedCollectionRepository.VALID_TRANSITIONS has it.
  const MOVES = { owned: ['opened', 'sold', 'listed', 'traded', 'gifted'], listed: ['sold', 'owned'], opened: ['owned'] };
  const CAT = {
    booster_box: 'Booster box', booster_pack: 'Booster pack', booster_case: 'Booster case', bundle: 'Bundle',
    bundle_case: 'Bundle case', box_set: 'Box set', deck: 'Deck', commander_deck: 'Commander deck',
    starter_kit: 'Starter kit', limited_aid_tool: 'Draft kit', case: 'Case', other: 'Other', unknown: 'Other',
  };
  const CONDITIONS = ['Near Mint', 'Lightly Played', 'Moderately Played', 'Heavily Played', 'Damaged'];
  const BUCKETS = { held: 'In the collection', opened: 'Opened', gone: 'Sold, traded or given' };
  const SORTS = {
    name: ['name', 'asc', 'Name'], qty: ['qty', 'desc', 'Quantity'],
    added: ['added_at', 'desc', 'Newest'], value: ['value', 'desc', 'Market value'],
  };
  const VIEWS = [['list', '☰', 'List'], ['grid', '▦', 'Grid']];

  const plural = (n, word, many = `${word}s`) => `${n.toLocaleString()} ${n === 1 ? word : many}`;
  const words = s => (s || '').replace(/_/g, ' ');
  const day = iso => (iso ? new Date(iso.slice(0, 10) + 'T00:00:00')
    .toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : '');
  const kindOf = r => {
    const category = CAT[r.category] || words(r.category) || 'Other';
    const sub = words(r.subtype === 'default' ? '' : r.subtype);
    const kind = !sub || category.toLowerCase().includes(sub) ? category
      : sub.includes(category.toLowerCase()) ? sub : `${sub} ${category.toLowerCase()}`;
    return kind.replace(/^./, c => c.toUpperCase());
  };
  const gain = v => `<span class="num ${v >= 0 ? 'gain' : 'loss'}">${v >= 0 ? '+' : '−'}${money(Math.abs(v))}</span>`;
  const image = (url, cls = '') => (url ? `<img src="${esc(url)}" alt="" loading="lazy"${cls}>` : '');

  const state = { view: 'list', group: 'standing', sort: 'added_at', dir: 'desc', q: '', open: new Set() };
  Object.assign(state, JSON.parse(localStorage.getItem('dd-list-sealed') || '{}'));
  const keep = () => localStorage.setItem('dd-list-sealed', JSON.stringify(
    { view: state.view, group: state.group, sort: state.sort, dir: state.dir }));

  let entries = [];
  let rows = [];
  let pricedOn = null;

  // A refusal is the Error message, read from the server's {"error": ...}.
  async function request(url, method = 'GET', body) {
    const res = await fetch(url, body === undefined ? { method } : {
      method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const out = await res.json();
    if (!res.ok) throw new Error(out.error);
    return out;
  }

  // ── Rows ──
  const quantity = list => list.reduce((s, e) => s + e.quantity, 0);
  const paid = list => list.reduce((s, e) => s + (e.purchase_price ?? 0) * e.quantity, 0);
  const priced = list => list.filter(e => e.purchase_price != null);

  function toRows() {
    const by = new Map();
    for (const e of entries) {
      const key = `${e.sealed_product_uuid}|${BUCKET[e.status]}`;
      if (!by.has(key)) by.set(key, []);
      by.get(key).push(e);
    }
    return [...by.values()].map((list, i) => {
      const first = list[0];
      const qty = quantity(list);
      const known = priced(list);
      const counts = {};
      for (const e of list) counts[e.status] = (counts[e.status] || 0) + e.quantity;
      return {
        ...first, i, uuid: first.sealed_product_uuid, bucket: BUCKET[first.status], entries: list, qty, counts,
        status: Object.entries(counts).sort((a, b) => b[1] - a[1])[0][0],
        cost: known.length ? paid(known) / quantity(known) : null,
        value: first.market_price ? first.market_price * qty : null,
        added_at: list.map(e => e.added_at).sort()[0],
      };
    });
  }

  // ── Search ──
  const TERMS = {
    s: (r, v) => r.set_code === v,
    t: (r, v) => (r.category || '').startsWith(v) || (r.subtype || '').startsWith(v)
      || kindOf(r).toLowerCase().includes(words(v)),
    year: (r, v) => r.added_at.startsWith(v),
  };
  const FLAGS = {
    ...Object.fromEntries(Object.keys(STATUS).map(s => [s, r => !!r.counts[s]])),
    priced: r => !!r.market_price, unpriced: r => !r.market_price, paid: r => r.cost != null,
  };
  const textOf = r => [r.name, r.set_name, r.set_code, ...r.entries.flatMap(e => [e.source, e.seller_name, e.notes])];

  function matches(r, term) {
    const negated = term.startsWith('-');
    const t = negated ? term.slice(1) : term;
    let m;
    let ok;
    if ((m = t.match(/^is:(.+)/)) && FLAGS[m[1]]) ok = FLAGS[m[1]](r);
    else if ((m = t.match(/^([a-z]+)[:=](.+)/)) && TERMS[m[1]]) ok = TERMS[m[1]](r, m[2]);
    else ok = textOf(r).some(w => (w || '').toLowerCase().includes(t));
    return negated !== ok;
  }

  const shownRows = () => {
    const terms = (state.q.trim().toLowerCase().match(/(?:-?[a-z]+[:=])?"[^"]*"|\S+/g) || [])
      .map(t => t.replace(/"/g, ''));
    return rows.filter(r => terms.every(t => matches(r, t)));
  };

  // ── Groups: by standing (opened and gone start folded), set, type, or none. ──
  const byKey = (list, key) => {
    const out = new Map();
    for (const r of list) {
      if (!out.has(key(r))) out.set(key(r), []);
      out.get(key(r)).push(r);
    }
    return out;
  };
  const GROUPS = {
    standing: { label: 'Standing', key: r => r.bucket, order: () => Object.keys(BUCKETS), name: k => BUCKETS[k], folded: k => k !== 'held',
      end: (k, list) => (k === 'held' ? `<span class="muted num">${money(list.reduce((s, r) => s + (r.value || 0), 0))}</span>` : '') },
    set: { label: 'Set', key: r => r.set_name || r.set_code, order: keys => keys.sort((a, b) => a.localeCompare(b)), name: k => k },
    type: { label: 'Type', key: r => (r.category === 'unknown' ? 'other' : r.category || 'other'),
      order: keys => [...new Set([...Object.keys(CAT), ...keys])], name: k => CAT[k] || words(k) },
    none: { label: 'None', key: () => 'all', order: () => ['all'], name: () => '' },
  };

  function groups(list) {
    const g = GROUPS[state.group];
    const by = byKey(list, g.key);
    const searching = !!state.q.trim();
    return g.order([...by.keys()]).filter(k => by.has(k)).map(k => {
      const members = by.get(k);
      const folds = !searching && g.folded?.(k);
      const open = !folds || state.open.has(k);
      const fold = folds ? `<button type="button" data-fold="${esc(k)}" aria-expanded="${open}">${open ? 'Hide' : `Show ${members.length}`}</button>` : '';
      return {
        id: k, name: g.name(k), n: members.length, end: (g.end?.(k, members) || '') + fold,
        rows: open ? DD.ctable.sort(members, state.sort, state.dir, SORTERS) : [],
      };
    });
  }

  // ── The list and the grid ──
  const SORTERS = {
    skind: kindOf, cost: r => r.cost ?? -1, mkt: r => r.market_price ?? -1, value: r => r.value ?? -1,
    added_at: r => r.added_at,
  };
  const dash = v => (v ? `<span class="num">${money(v)}</span>` : '<span class="muted">—</span>');
  const COLUMNS = DD.ctable.resolve(['name', 'skind', 'sqty', 'scost', 'smkt', 'price'], {
    name: { label: 'Product', w: 'minmax(0, 1.4fr)' },
    skind: { label: 'Type', w: 'minmax(0, .6fr)', wide: true, cell: r => `<span data-q="t:${esc(r.category)}">${esc(kindOf(r))}</span>` },
    sqty: { label: 'Qty', w: '48px', r: true, sort: 'qty', cell: r => `<span class="num">${r.qty}</span>` },
    scost: { label: 'Paid each', w: '84px', r: true, sort: 'cost', wide: true, cell: r => dash(r.cost) },
    smkt: { label: 'Market each', w: '92px', r: true, sort: 'mkt', wide: true, cell: r => dash(r.market_price) },
    price: { label: 'Market', w: '92px', r: true, sort: 'value',
      cell: r => (r.value != null ? `<span class="num">${money(r.value)}</span>` : '<span class="muted">No price</span>') },
  });

  const listHtml = shown => {
    const gs = groups(shown);
    return DD.ctable.render({
      ...(state.group === 'none' ? { rows: gs[0].rows } : { groups: gs }), cols: COLUMNS,
      sort: state.sort, dir: state.dir,
      lead: r => `<span class="lead">${image(r.image_url)}</span>`,
      phoneLine: r => esc([r.qty > 1 ? `${r.qty}×` : '', r.set_name, kindOf(r)].filter(Boolean).join(' · ')),
      tags: r => (r.bucket === 'held' && r.counts.listed ? '<span class="tag">Listed</span>' : ''),
    });
  };

  const tile = r => `<button type="button" class="stile" data-i="${r.i}">
    <span class="simg">${r.image_url ? image(r.image_url) : `<span class="muted">${esc(r.name)}</span>`}${r.qty > 1 ? `<span class="badge q num">${r.qty}×</span>` : ''}${r.bucket === 'held' ? '' : `<span class="badge st">${STATUS[r.status]}</span>`}</span>
    <span class="name">${esc(r.name)}</span><span class="tfoot"><span>${esc(kindOf(r))}</span><span class="v num">${money(r.value)}</span></span></button>`;

  const gridHtml = shown => `<div class="itiles-wrap">${groups(shown).map(g => `<section class="group">${g.name
    ? `<h2>${esc(g.name)}<span class="num">${g.n}</span><span class="end">${g.end}</span></h2>` : ''}${g.rows.length
    ? `<div class="itiles">${g.rows.map(tile).join('')}</div>` : ''}</section>`).join('')}</div>`;

  function draw() {
    byId('view').innerHTML = VIEWS.map(([k, icon, label]) =>
      `<button type="button" data-view="${k}" aria-pressed="${state.view === k}" aria-label="${label}" title="${label}">${icon}<span class="not-phone"> ${label}</span></button>`).join('');
    const shown = shownRows();
    byId('tcount').innerHTML = state.q.trim() ? `<b class="num">${shown.length}</b> of ${rows.length}` : '';
    const host = byId('list');
    if (!rows.length) {
      host.innerHTML = `<div class="empty"><p><b>No sealed products yet.</b></p><p>Sealed products: boxes, bundles, packs and decks you keep closed, with what you paid and what they are worth.</p>
        <button type="button" class="btn btn-primary" data-add>Add sealed</button></div>`;
    } else if (!shown.length) {
      host.innerHTML = `<div class="empty"><p>No products match <b>${esc(state.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`;
    } else {
      host.innerHTML = state.view === 'grid' ? gridHtml(shown) : listHtml(shown);
    }
    document.documentElement.style.setProperty('--stickyh', byId('stickybar').offsetHeight + 'px');
  }

  // ── The header: what is held, its cost and its worth. ──
  function drawHead() {
    const held = entries.filter(e => BUCKET[e.status] === 'held');
    const cost = paid(held);
    const market = held.reduce((s, e) => s + (e.market_price || 0) * e.quantity, 0);
    const change = market - cost;
    DD.pageHeader(byId('head'), {
      title: 'Sealed',
      stats: entries.length ? [
        { value: quantity(held).toLocaleString(), label: quantity(held) === 1 ? 'item' : 'items' },
        { label: `${money(cost)} paid` },
        { label: `${money(market)} market` },
        { label: `${change >= 0 ? '+' : '−'}${money(Math.abs(change))}` },
      ] : [],
      actions: [{ label: 'Add sealed', primary: true, onSelect: () => openAdd() }, { label: 'Open a product…', onSelect: openPicker }],
      more: [
        { label: 'Mark the shown as opened…', onSelect: () => openBulk('opened') },
        { label: 'Mark the shown as sold…', onSelect: () => openBulk('sold') },
        '-',
        { heading: pricedOn ? `Prices of ${day(pricedOn)}` : 'No prices loaded' },
      ],
    });
    if (entries.length) byId('head').querySelector('.stats > span:last-child').className = `num ${change >= 0 ? 'gain' : 'loss'}`;
  }

  async function load() {
    entries = await request('/api/sealed/collection');
    rows = toRows();
    drawHead();
    draw();
  }

  // ── Sheets: one at a time. ──
  let current = null;
  function show(html) {
    current?.close();
    current = DD.sheet(html);
    return current.el;
  }
  const close = () => current?.close();

  // A write the person asked for. A refusal is said in a toast, and either way the page
  // re-reads and so shows what the store holds.
  async function change(write, done) {
    let message = done;
    try {
      await write();
    } catch (e) {
      message = e.message;
    }
    close();
    await load();
    DD.toast(message);
  }

  // A form's fields by name; empty text is null.
  const read = form => Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v === '' ? null : v]));
  const number = v => (v == null ? null : Number(v));
  const onSubmit = (el, handler) => el.querySelector('form').addEventListener('submit', e => {
    e.preventDefault();
    e.target.querySelector('[type=submit]').disabled = true;
    handler(read(e.target));
  });

  const conditionSelect = (selected = 'Near Mint') => `<select class="select" name="condition">${CONDITIONS.map(c =>
    `<option${c === selected ? ' selected' : ''}>${c}</option>`).join('')}</select>`;
  const field = (label, name, attrs = '', value = '') =>
    `<label><span class="label">${label}</span><input class="field" name="${name}" value="${esc(value)}" ${attrs}></label>`;
  const footer = (submit, more = '') =>
    `<div class="foot">${more}<button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="submit" class="btn btn-primary">${submit}</button></div>`;

  // ── A product's sheet ──
  const contentsOf = r => JSON.parse(r.contents_json || 'null');
  function contentsHtml(r) {
    const c = contentsOf(r);
    if (!c) return '<p class="muted sl-p">No contents are known for this product.</p>';
    const lines = [
      ...(c.sealed || []).map(x => `<b class="num">${x.count || 1}×</b> ${esc(x.name)}`),
      ...(c.pack || []).map(x => `A ${esc(x.code.replace(/-/g, ' '))} booster of ${esc(x.set.toUpperCase())}`),
      ...(c.deck || []).map(x => `${esc(x.name)} <span class="muted">deck</span>`),
      ...(c.card || []).map(x => `${esc(x.name)}${x.foil ? ' (foil)' : ''}`),
      ...(c.other || []).map(x => `<span class="muted">${esc(x.name)}</span>`),
    ];
    return `<ul class="contents">${lines.map(line => `<li>${line}</li>`).join('')}</ul>`;
  }

  function entryHtml(e) {
    const about = [
      e.condition !== 'Near Mint' ? e.condition : '', [e.source, e.seller_name].filter(Boolean).join(' / '),
      day(e.purchase_date || e.added_at), e.sale_price != null ? `sold for ${money(e.sale_price)}` : '',
    ].filter(Boolean).join(' · ');
    const moves = MOVES[e.status] || [];
    return `<div class="entry" data-entry="${e.id}"><span class="badge${e.status === 'listed' ? ' badge-accent' : e.status === 'owned' ? '' : ' badge-other'}">${STATUS[e.status]}</span>
      <span class="num">${e.quantity} × ${e.purchase_price != null ? money(e.purchase_price) : '<span class="muted">no price</span>'}</span>
      <span class="muted em">${esc(about)}</span>
      <span class="end">${moves.includes('opened') ? `<button type="button" class="btn" data-do="open">${e.subtype === 'jumpstart' ? 'Crack…' : 'Open…'}</button>` : ''}${moves.includes('sold') ? '<button type="button" class="btn" data-do="sold">Sold…</button>' : ''}<button type="button" class="btn" data-do="edit">Edit</button></span>
      ${e.notes ? `<p class="muted enote">${esc(e.notes)}</p>` : ''}</div>`;
  }

  function openProduct(r) {
    // Every entry of the product, whatever its standing.
    const all = entries.filter(e => e.sealed_product_uuid === r.uuid);
    const held = all.filter(e => BUCKET[e.status] === 'held');
    const count = quantity(held);
    const spent = paid(held);
    const worth = r.market_price ? r.market_price * count : null;
    const each = priced(all).map(e => e.purchase_price);
    const range = each.length && Math.min(...each) !== Math.max(...each)
      ? ` · paid each ${money(Math.min(...each))} to ${money(Math.max(...each))}` : '';
    const low = [['low', r.low_price], ['mid', r.mid_price], ['high', r.high_price]]
      .filter(([, v]) => v != null).map(([k, v]) => `${k} ${money(v)}`).join(' · ');
    const links = [['TCGplayer', r.purchase_url_tcgplayer], ['Card Kingdom', r.purchase_url_cardkingdom]]
      .filter(([, url]) => url).map(([label, url]) => `<a class="btn btn-ghost" href="${esc(url)}" target="_blank" rel="noopener">${label} ↗</a>`).join('');
    const sheet = show(`<div class="sl-head">${image(r.image_url)}<div><h2>${esc(r.name)}</h2>
        <p class="muted">${esc([r.set_name, kindOf(r), r.release_date ? `released ${day(r.release_date)}` : '', r.card_count ? plural(r.card_count, 'card') : ''].filter(Boolean).join(' · '))}</p></div></div>
      <div class="sl-facts"><div><span class="label">Market each</span><b class="num">${money(r.market_price)}</b><small class="muted">${low || 'No TCGplayer price'}</small></div>
        <div><span class="label">${count} held</span><b class="num">${money(worth)}</b><small>${priced(held).length
          ? `${money(spent)} paid ${worth != null ? gain(worth - spent) : ''}` : '<span class="muted">No price paid recorded</span>'}${range}</small></div></div>
      <h3 class="sl-h">Contents</h3>${contentsHtml(r)}
      <h3 class="sl-h">Entries <span class="muted num">${all.length}</span></h3><div class="entries">${all.map(entryHtml).join('')}</div>
      <details class="history" hidden><summary>Price history</summary></details>
      <div class="foot">${links}<span class="spacer"></span><button type="button" class="btn" data-do="more">Add another</button><button type="button" class="btn btn-ghost" data-close>Close</button></div>`);
    sheet.addEventListener('click', e => {
      const what = e.target.closest('[data-do]')?.dataset.do;
      if (!what) return;
      if (what === 'more') return openAdd(r);
      const entry = all.find(x => x.id === Number(e.target.closest('[data-entry]').dataset.entry));
      if (what === 'edit') openEdit(entry);
      else if (what === 'sold') openSold(entry);
      else if (entry.subtype === 'jumpstart') openCrack(entry);
      else openOpen(entry);
    });
    if (r.tcgplayer_product_id) drawHistory(sheet, r.tcgplayer_product_id);
  }

  async function drawHistory(sheet, productId) {
    const prices = await request(`/api/sealed/prices/${productId}`);
    if (!prices.length) return;
    const box = sheet.querySelector('.history');
    box.insertAdjacentHTML('beforeend', `<table><thead><tr><th>Date</th><th>Low</th><th>Mid</th><th>Market</th><th>High</th></tr></thead><tbody>${prices.map(p =>
      `<tr><td>${esc(p.observed_at)}</td>${[p.low_price, p.mid_price, p.market_price, p.high_price].map(v => `<td>${money(v)}</td>`).join('')}</tr>`).join('')}</tbody></table>`);
    box.hidden = false;
  }

  // ── Selling, editing and deleting an entry ──
  const howMany = (e, label) => (e.quantity > 1
    ? field(label, 'quantity', `type="number" min="1" max="${e.quantity}" required`, e.quantity) : '');
  const dispose = (e, status, extra = {}) => request(`/api/sealed/collection/${e.id}/dispose`, 'POST', { new_status: status, ...extra });

  function openSold(e) {
    const sheet = show(`<h2>Mark ${esc(e.name)} sold</h2><form class="form"><div class="two">${howMany(e, `How many, of ${e.quantity}`)}${field('Sale price, each', 'sale_price', 'type="number" min="0" step="0.01" placeholder="0.00"')}</div>${footer('Mark sold')}</form>`);
    onSubmit(sheet, v => change(() => dispose(e, 'sold', {
      quantity: number(v.quantity) ?? e.quantity, sale_price: number(v.sale_price),
    }), `Marked ${e.name} sold`));
  }

  function openEdit(e) {
    const moves = MOVES[e.status] || [];
    const sheet = show(`<h2>Edit entry</h2><form class="form">
      <div class="two">${field('Quantity', 'quantity', 'type="number" min="1" required', e.quantity)}<label><span class="label">Condition</span>${conditionSelect(e.condition)}</label></div>
      <div class="two">${field('Price paid, each', 'purchase_price', 'type="number" min="0" step="0.01"', e.purchase_price ?? '')}${field('Date', 'purchase_date', 'type="date"', e.purchase_date || '')}</div>
      <div class="two">${field('Source', 'source', '', e.source || '')}${field('Seller', 'seller_name', '', e.seller_name || '')}</div>
      <label><span class="label">Notes</span><textarea class="field" name="notes">${esc(e.notes || '')}</textarea></label>
      ${moves.length ? `<label><span class="label">Standing</span><select class="select" name="standing"><option value="">${STATUS[e.status]} (unchanged)</option>${moves.map(s => `<option value="${s}">${STATUS[s]}</option>`).join('')}</select></label>` : ''}
      ${footer('Save', '<button type="button" class="btn btn-danger" data-do="delete">Delete…</button><span class="spacer"></span>')}</form>`);
    sheet.querySelector('[data-do=delete]').addEventListener('click', () => openDelete(e));
    onSubmit(sheet, ({ standing, ...v }) => change(async () => {
      await request(`/api/sealed/collection/${e.id}`, 'PUT', {
        ...v, quantity: Number(v.quantity), purchase_price: number(v.purchase_price),
      });
      if (standing) await dispose(e, standing);
    }, 'Saved'));
  }

  function openDelete(e) {
    const sheet = show(`<h2>Delete this entry?</h2><form class="form"><p>${e.quantity} × ${esc(e.name)} leaves the sealed list. This cannot be undone; to record that it was opened, sold or given, mark it instead.</p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="submit" class="btn btn-danger">Delete entry</button></div></form>`);
    onSubmit(sheet, () => change(() => request(`/api/sealed/collection/${e.id}?confirm=true`, 'DELETE'),
      `Deleted the entry for ${e.name}`));
  }

  // ── Opening ──
  const KEEP = '<label class="inline"><input type="checkbox" name="keep" checked> Keep it in sealed as opened</label>';
  // A product with no card list has nothing to open on the server: its units are moved or taken off here.
  function markOpened(e, count, keep) {
    if (keep) return dispose(e, 'opened', { quantity: count });
    if (count < e.quantity) return request(`/api/sealed/collection/${e.id}`, 'PUT', { quantity: e.quantity - count });
    return request(`/api/sealed/collection/${e.id}?confirm=true`, 'DELETE');
  }
  // The preview of what opening adds; a product with no card list can only be marked opened.
  async function openOpen(e) {
    const sheet = show(`<h2>Open ${esc(e.name)}</h2><p class="muted">Loading contents…</p>`);
    const data = await request(`/api/sealed/products/${e.sealed_product_uuid}/contents`);
    if (!sheet.isConnected) return;
    const sources = byKey(data.cards, c => c.source_name || 'Direct');
    const inside = data.sealed_sub_products.map(p =>
      `<li><b class="num">${p.count}×</b> ${esc(p.name)}${p.found_in_catalog ? ' <span class="muted">to sealed</span>' : ''}</li>`);
    const chips = [
      data.openable ? `${plural(data.total_cards, 'card')} to the collection` : '',
      data.unresolvable.length ? `${data.unresolvable.length} unresolvable` : '',
      data.other_items.length ? `${plural(data.other_items.length, 'other item')} skipped` : '',
    ].filter(Boolean).map(c => `<span class="badge badge-accent">${c}</span>`).join('');
    const body = sheet.querySelector('.sheet');
    body.querySelector('p').remove();
    body.insertAdjacentHTML('beforeend', `<form class="form">
      ${data.openable ? '' : '<p class="muted sl-p">No card list is known for this product, so no cards can be added. It can still be marked opened.</p>'}
      <div class="chips">${chips}</div>
      ${[...sources].map(([name, cards]) => `<h3 class="sl-h">${esc(name)} <span class="muted num">${cards.reduce((s, c) => s + c.quantity, 0)}</span></h3><ul class="cardlist">${cards.map(c =>
        `<li><b class="num">${c.quantity}×</b> ${esc(c.name)} <span class="muted">${esc((c.set_code || '').toUpperCase())} ${esc(c.collector_number)}${c.is_foil ? ' · foil' : ''}</span></li>`).join('')}</ul>`).join('')}
      ${inside.length ? `<h3 class="sl-h">Inside</h3><ul class="contents">${inside.join('')}</ul>` : ''}
      <div class="two">${data.openable ? `<label><span class="label">Condition of the cards</span>${conditionSelect()}</label>` : ''}${e.quantity > 1
        ? field(`How many to open, of ${e.quantity}`, 'quantity', `type="number" min="1" max="${e.quantity}" required`, 1) : ''}</div>
      ${KEEP}
      ${footer(data.openable ? 'Open and add' : 'Mark opened')}</form>`);
    onSubmit(sheet, v => {
      const count = number(v.quantity) ?? 1;
      if (!data.openable) return change(() => markOpened(e, count, 'keep' in v), `Marked ${e.name} opened`);
      return change(() => request('/api/sealed/open', 'POST', {
        sealed_product_uuid: e.sealed_product_uuid, sealed_collection_id: e.id, condition: v.condition, quantity: count, keep_opened: 'keep' in v,
      }), `Opened ${e.name}: added ${plural(data.total_cards * count, 'card')}`);
    });
  }

  // A Jumpstart booster opens as the theme on its face card: one booster at a time.
  async function openCrack(e) {
    const sheet = show(`<h2>Crack ${esc(e.name)}</h2><p class="muted">Loading themes…</p>`);
    let themes = [];
    let refused = 'No Jumpstart themes found for this set.';
    try {
      themes = await request(`/api/precons/decks?set_code=${encodeURIComponent(e.set_code)}&kind=jumpstart`);
    } catch (error) {
      refused = error.message;
    }
    if (!sheet.isConnected) return;
    const body = sheet.querySelector('.sheet');
    if (!themes.length) {
      body.querySelector('p').textContent = refused;
      return;
    }
    body.querySelector('p').remove();
    body.insertAdjacentHTML('beforeend', `<form class="form">
      <label><span class="label">The theme on the face card you pulled</span><select class="select" name="theme">${themes.map((t, i) =>
        `<option value="${i}">${esc(t.base_name)}${t.variations.length > 1 ? ` (${t.variations.length} variants)` : ''}</option>`).join('')}</select></label>
      <div id="variations"></div>
      <label><span class="label">Condition of the cards</span>${conditionSelect()}</label>
      ${e.quantity > 1 ? `<p class="muted sl-p">Opens one of the ${e.quantity}.</p>` : ''}
      ${KEEP}${footer('Add cards and open')}</form>`);
    const form = body.querySelector('form');
    let deck;
    const pick = variation => {
      deck = variation;
      form.querySelectorAll('[data-deck]').forEach(c => c.setAttribute('aria-pressed', String(c.dataset.deck === deck.name)));
      form.querySelector('[type=submit]').textContent = `Add ${deck.main_count} cards and open`;
    };
    const theme = () => themes[form.elements.theme.value];
    const drawVariations = () => {
      const many = theme().variations.length > 1;
      form.querySelector('#variations').innerHTML = many
        ? `<span class="label">Variation, by the cards that differ</span><div class="chips">${theme().variations.map(v =>
          `<button type="button" class="chip" data-deck="${esc(v.name)}" title="${esc((v.distinct || []).join(', '))}">${esc(v.name)} · ${esc((v.distinct || []).join(', ') || 'no unique cards')}</button>`).join('')}</div>` : '';
      pick(theme().variations[0]);
    };
    drawVariations();
    form.elements.theme.addEventListener('change', drawVariations);
    form.addEventListener('click', event => {
      const chip = event.target.closest('[data-deck]');
      if (chip) pick(theme().variations.find(v => v.name === chip.dataset.deck));
    });
    onSubmit(sheet, v => change(() => request('/api/sealed/jumpstart-crack', 'POST', {
      sealed_collection_id: e.id, deck_name: deck.name, set_code: e.set_code, condition: v.condition, keep_opened: 'keep' in v,
    }), `Cracked ${e.name}: added ${deck.main_count} cards`));
  }

  // "Open a product…": one of those held whose contents are known.
  function openPicker() {
    const held = rows.filter(r => r.entries.some(e => e.status === 'owned') && r.contents_json);
    const sheet = show(`<h2>Open a product</h2><p class="muted sl-p">The sealed products you own whose contents are known. Opening adds the cards to the collection in one batch.</p>
      <div class="picks">${held.map(r => `<button type="button" class="pick" data-i="${r.i}">${image(r.image_url) || '<span class="noimg"></span>'}<span class="txt"><b>${esc(r.name)}</b><small class="muted">${esc([r.set_name, r.qty > 1 ? `${r.qty} held` : ''].filter(Boolean).join(' · '))}</small></span></button>`).join('')
        || '<p class="muted sl-p">You own no product with known contents.</p>'}</div>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button></div>`);
    sheet.querySelector('.picks').addEventListener('click', event => {
      const picked = event.target.closest('[data-i]');
      if (!picked) return;
      const e = rows[picked.dataset.i].entries.find(x => x.status === 'owned');
      if (e.subtype === 'jumpstart') openCrack(e);
      else openOpen(e);
    });
  }

  // ── Mark the shown: the held entries of the rows the search shows. ──
  function openBulk(status) {
    const picked = shownRows().filter(r => r.bucket === 'held').flatMap(r => r.entries.filter(e => MOVES[e.status].includes(status)));
    const count = quantity(picked);
    const names = [...new Set(picked.map(e => e.name))];
    const sheet = show(`<h2>Mark ${plural(count, 'item')} ${status}?</h2><form class="form"><p>${picked.length
      ? `The ${plural(picked.length, 'entry', 'entries')} shown by <b>${esc(state.q.trim() || 'the whole list')}</b> that can be ${status}: ${esc(names.slice(0, 4).join(', '))}${names.length > 4 ? '…' : ''}.`
      : 'None of the products shown can be marked so.'}</p>${footer(`Mark ${status}`)}</form>`);
    sheet.querySelector('[type=submit]').disabled = !picked.length;
    onSubmit(sheet, () => change(() => request('/api/sealed/collection/bulk-dispose', 'POST', {
      ids: picked.map(e => e.id), new_status: status,
    }), `Marked ${plural(count, 'item')} ${status}`));
  }

  // ── Adding: from a search of the catalogue, or a TCGplayer link. ──
  function openAdd(product) {
    if (product) return openAddForm(product);
    const sheet = show(`<h2>Add sealed</h2><div class="form"><input class="field" id="psearch" placeholder="Search by name, or paste a TCGplayer link" aria-label="Search sealed products" autocomplete="off">
      <div class="picks" id="presults"></div><div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button></div></div>`);
    const input = sheet.querySelector('#psearch');
    const results = sheet.querySelector('#presults');
    const note = text => { results.innerHTML = `<p class="muted sl-p">${text}</p>`; };
    let found = [];
    let asked = 0; // the newest search; an older answer is dropped
    const search = async () => {
      const mine = ++asked;
      const q = input.value.trim();
      if (q.length < 2) return note('Type two letters of the name, or paste the product\'s TCGplayer link or number.');
      let answer;
      try {
        answer = /tcgplayer\.com|^\d+$/.test(q)
          ? [await request('/api/sealed/from-tcgplayer', 'POST', { url: q })]
          : await request(`/api/sealed/products?q=${encodeURIComponent(q)}&limit=20`);
      } catch (e) {
        if (mine === asked) note(esc(e.message));
        return;
      }
      if (mine !== asked) return;
      found = answer;
      if (!found.length) return note('No sealed product matches.');
      results.innerHTML = found.map((p, i) => `<button type="button" class="pick" data-n="${i}">${image(p.image_url) || '<span class="noimg"></span>'}<span class="txt"><b>${esc(p.name)}</b><small class="muted">${esc([p.set_name || p.set_code, kindOf(p)].join(' · '))}</small></span></button>`).join('');
    };
    input.addEventListener('input', search);
    results.addEventListener('click', e => {
      const picked = e.target.closest('[data-n]');
      if (picked) openAddForm(found[picked.dataset.n]);
    });
    input.focus();
    search();
  }

  function openAddForm(p) {
    const sheet = show(`<h2>Add sealed</h2><form class="form">
      <div class="pick on">${image(p.image_url) || '<span class="noimg"></span>'}<span class="txt"><b>${esc(p.name)}</b><small class="muted">${esc([p.set_name || p.set_code, kindOf(p)].join(' · '))}</small></span><button type="button" class="btn btn-ghost" data-do="change">Change</button></div>
      <div class="two">${field('Quantity', 'quantity', 'type="number" min="1" required', 1)}<label><span class="label">Condition</span>${conditionSelect()}</label></div>
      <div class="two">${field('Price paid, each', 'purchase_price', 'type="number" min="0" step="0.01" placeholder="0.00"')}${field('Date', 'purchase_date', 'type="date"', new Date().toLocaleDateString('en-CA'))}</div>
      <div class="two">${field('Source', 'source', 'placeholder="TCGplayer, a store"')}${field('Seller', 'seller_name')}</div>
      <label><span class="label">Notes</span><textarea class="field" name="notes"></textarea></label>
      ${footer('Add to sealed')}</form>`);
    sheet.querySelector('[data-do=change]').addEventListener('click', () => openAdd());
    onSubmit(sheet, v => change(() => request('/api/sealed/collection', 'POST', {
      ...v, sealed_product_uuid: p.uuid, quantity: Number(v.quantity), purchase_price: number(v.purchase_price),
    }), `Added ${v.quantity} × ${p.name}`));
  }

  // ── The page's controls ──
  const setQuery = q => { state.q = q; byId('q').value = q; draw(); };
  byId('q').addEventListener('input', e => { state.q = e.target.value; draw(); });
  byId('view').addEventListener('click', e => {
    const b = e.target.closest('[data-view]');
    if (!b) return;
    state.view = b.dataset.view;
    keep();
    draw();
  });
  byId('viewmore').addEventListener('click', e => {
    const pick = changes => () => { Object.assign(state, changes); keep(); draw(); };
    DD.menu(e.currentTarget, [
      { heading: 'Group by' },
      ...Object.entries(GROUPS).map(([k, g]) => ({ label: g.label, checked: state.group === k, onSelect: pick({ group: k }) })),
      '-',
      { heading: 'Sort by' },
      ...Object.values(SORTS).map(([sort, dir, label]) => ({ label, checked: state.sort === sort, onSelect: pick({ sort, dir }) })),
    ]);
  });
  byId('list').addEventListener('click', e => {
    if (e.target.closest('[data-add]')) return openAdd();
    if (e.target.closest('[data-reset]')) return setQuery('');
    const fold = e.target.closest('[data-fold]');
    if (fold) {
      const k = fold.dataset.fold;
      state.open.has(k) ? state.open.delete(k) : state.open.add(k);
      return draw();
    }
    const head = e.target.closest('.chead [data-sort]');
    if (head) {
      const k = head.dataset.sort;
      state.dir = state.sort === k ? (state.dir === 'asc' ? 'desc' : 'asc') : (['name', 'skind'].includes(k) ? 'asc' : 'desc');
      state.sort = k;
      keep();
      return draw();
    }
    const term = e.target.closest('[data-q]');
    if (term) return setQuery(term.dataset.q);
    const row = e.target.closest('[data-i]');
    if (row) openProduct(rows[row.dataset.i]);
  });
  byId('list').addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.matches('.trow')) openProduct(rows[e.target.dataset.i]);
  });

  (async () => {
    pricedOn = (await request('/api/sealed/prices-status')).last_date;
    await load();
  })();
})();
