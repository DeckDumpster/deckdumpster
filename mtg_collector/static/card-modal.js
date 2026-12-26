/* The card modal: one for every page. It reads the card, its copies, prices and wishlist entry
   itself, and does everything that is about the card or a copy. A page passes only its place:
   what the card is to the page it was opened from.

   DD.card.modal(card, place, {opener}) -> {close, refresh}
     card   a row in card-table.js's shape; what it already says is drawn at once
     place  null (Collection, a set, search), or
       title            "In Innistrad (Set)"
       copies(all)      this place's rows, in order: {copy, state?, tone?, fixed?} for a copy it holds,
                        {ghost, state, tone} for one it lacks
       stats(rows)?     html beside the title
       controls()?      html of the bar over the rows: what can be changed about the card here
       action(row, copy) [name, label, primary?] the one move that row offers here, or null; asked
                        for copies elsewhere too, with row null
       rank(copy)?      where a copy elsewhere comes among the others, lowest first
       act(name, copy)  runs one of the place's own actions; the modal then reads the copies again
       gone()?          whether the card has left the place, which closes the modal
     changed()          the page's reload after a write the modal made itself */
(function () {
  const esc = DD.esc, C = DD.card, Q = C.Q;
  const phone = matchMedia('(max-width: 599px)');
  const FEW = 8;   // rows a group shows before "Show all"
  const reads = new Map(), series = new Map();
  const HELD = ['owned', 'ordered', 'listed'];

  async function send(url, method = 'GET', body) {
    return DD.fetchJson(url, body === undefined ? { method } : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, 'this card');
  }
  const readCard = (set, cn) => send(`/api/card/page?set=${encodeURIComponent(set)}&cn=${encodeURIComponent(cn)}`);
  const readPrices = p => {
    if (!series.has(p.printing_id)) series.set(p.printing_id, send(`/api/price-history/${encodeURIComponent(p.set_code)}/${encodeURIComponent(p.collector_number)}`).then(C.series));
    return series.get(p.printing_id);
  };

  // One copy: its printing, condition, the day it landed, where it is or what it is here, one action.
  function row({ copy, ghost, state, tone, fixed }, selected, action) {
    const go = action ? `<button type="button" class="btn ${action[2] ? 'btn-primary' : 'btn-ghost'}" data-act="${esc(action[0])}"${action[3] ? ' aria-haspopup="menu"' : ''}>${esc(action[1])}</button>` : '';
    if (ghost) return `<div class="crow2 ghost${tone ? ` t-${tone}` : ''}"><span class="pr">${esc(ghost)}</span><span class="cond"></span><span class="landed"></span><span class="where">${state}</span><span class="do">${go}</span></div>`;
    const c = C.copyOf(copy), w = c.where;
    const where = state ?? (w.kind === 'unassigned' ? '<i class="muted">Free</i>'
      : `${esc(w.name)}${w.kind === 'order' ? ' <span class="badge badge-accent">On order</span>' : ''}`);
    return `<div class="crow2${tone ? ` t-${tone}` : ''}" data-c="${c.id}" aria-selected="${selected}" tabindex="0" role="row">
      <span class="pr">${esc(copy.set_code.toUpperCase())} ${esc(copy.collector_number)}</span>
      <span class="cond">${esc(c.cond)}${c.finish === 'nonfoil' ? '' : ' <i title="Foil">✦</i>'}</span>
      <span class="landed num">${esc(c.landed || '—')}</span>
      <span class="where">${where}${c.status === 'listed' ? ' <span class="badge badge-warn">Listed</span>' : ''}${fixed ? ` <span class="muted">${esc(fixed)}</span>` : ''}</span>
      <span class="do">${go}</span></div>`;
  }

  function modal(card, place, { opener, changed = async () => {} } = {}) {
    const key = `${card.set_code} ${card.cn}`.toLowerCase();
    const body = document.createElement('div');
    const s = { face: 0, copy: null, all: new Set(), range: 'All' };
    let read = null, error = null, prices = null, stores, wish = null;
    let shown = { ...card, printing_id: null };
    const layer = DD.sheet(body, opener);
    const panel = layer.el.querySelector('.sheet');
    layer.el.classList.add('cmodal');

    const copies = () => (read ? read.printings.flatMap(p => p.copies.map(c => ({ ...c, set_code: p.set_code, collector_number: p.collector_number }))) : []).filter(c => HELD.includes(c.status));
    const find = id => copies().find(c => String(c.id) === String(id));
    const here = () => copies().filter(c => c.printing_id === shown.printing_id);
    // Another printing in view: the picture, set line, prices and chart follow it; the card's rules stay.
    function view(printingId) {
      const p = read.printings.find(x => x.printing_id === printingId);
      if (!p) return;
      const own = `${p.set_code} ${p.collector_number}`.toLowerCase() === key;
      shown = { ...shown, ...read.card, ...p, set: p.set_code.toUpperCase(), cn: p.collector_number, tcg: p.tcg_price, ck: p.ck_price, name: own ? card.name || read.card.name : read.card.name };
      prices = null;
      readPrices(p).then(async H => { stores ??= await C.priceStores(); if (shown.printing_id === p.printing_id) { prices = H; draw(); } }, () => {});
    }
    async function reload() {
      read = await readCard(card.set_code, card.cn);
      reads.set(key, read);
      if (s.copy && !find(s.copy)) s.copy = null;
    }

    function group(title, stats, rows, name, bar = '') {
      const open = s.all.has(name) || rows.length <= FEW + 1;
      const list = open ? rows : rows.slice(0, FEW);
      // One highlighted action: the first row's that has one.
      let first = true;
      const actionOf = r => { const a = place?.action?.(name === 'place' ? r : null, r.copy) ?? null; if (!a?.[2]) return a; const out = [a[0], a[1], first, a[3]]; first = false; return out; };
      return `<section class="sect${place ? name === 'place' ? ' here' : ' also' : ''}"><div class="sect-head"><h2>${title}</h2><span class="stats">${stats}</span></div>
        ${rows.length || bar ? `<div class="rows" role="grid">${bar}${list.map(r => row(r, r.copy && String(r.copy.id) === String(s.copy), actionOf(r))
          + (phone.matches && r.copy && String(r.copy.id) === String(s.copy) ? copyPanel() : '')).join('')}
          ${open ? '' : `<button type="button" class="btn btn-ghost more" data-all="${name}">Show all ${rows.length}</button>`}</div>` : ''}</section>`;
    }
    const copyPanel = () => (find(s.copy) ? C.copyPanel(C.copyOf(find(s.copy))) : '');
    const waiting = n => `<div class="rows">${Array.from({ length: Math.min(n || 1, FEW) }, () => '<div class="crow2 wait"><span></span></div>').join('')}</div>`;

    function sections() {
      if (error) return `<section class="sect"><div class="none" role="alert"><span>${esc(error)}</span><button type="button" class="btn" data-retry>Try again</button></div></section>`;
      if (!read) return `<section class="sect${place ? ' here' : ''}"><div class="sect-head"><h2>${place ? place.title : 'Your copies'}</h2></div>${waiting(place?.expect)}</section>`;
      const all = copies();
      if (!place) {
        return all.length ? group('Your copies', `<b>${all.length}</b>`, all.map(copy => ({ copy })), 'rest')
          : '<section class="sect"><div class="sect-head"><h2>Your copies</h2></div><div class="none">You have none.<button type="button" class="btn" data-act="add-one">Add a copy…</button></div></section>';
      }
      const mine = place.copies(all), ids = new Set(mine.map(r => r.copy?.id)), rest = all.filter(c => !ids.has(c.id));
      if (place.rank) rest.sort((a, b) => (place.rank(a) === place.rank(b) ? 0 : place.rank(a) - place.rank(b)));
      return group(place.title, place.stats?.(mine) ?? `<b>${mine.length}</b>`, mine, 'place', place.controls ? `<div class="placebar">${place.controls()}</div>` : '')
        + (rest.length ? group('Your other copies', `<b>${rest.length}</b>`, rest.map(copy => ({ copy })), 'rest') : '');
    }

    function draw() {
      const c = shown, stats = C.faceStats(c, s.face), face = C.faceImage(c, s.face);
      const name = s.face ? c.name.split(' // ')[1] ?? c.name : DD.listName(c);
      const type = s.face ? (c.type_line || '').split(' // ')[1] ?? c.type_line : DD.listType(c);
      const keywords = [].concat(typeof c.keywords === 'string' ? JSON.parse(c.keywords) : c.keywords ?? []);
      const finishes = [].concat(typeof c.finishes === 'string' ? JSON.parse(c.finishes) : c.finishes ?? []);
      const viewed = find(s.copy), had = body.contains(document.activeElement), at = panel.scrollTop;
      const old = body.querySelector('.side .frame');
      body.innerHTML = `<div class="cardsheet">
        <div class="ctitlebox"><div class="ctitle"><h2>${Q.name(name)}</h2>${s.face ? '' : Q.cost(DD.listCost(c))}</div><div class="ctype">${Q.type(type || '')}</div></div>
        <div class="side">${face.image ? DD.frame({ ...c, ...face, name }, { finish: viewed ? viewed.finish : 'nonfoil' }) : '<span class="frame blank"></span>'}
          ${DD.turns(c) ? C.flipButton(c, s.face) : ''}
          <div class="cap">${c.set_code ? `<div class="pset">${c.set_name ? Q.set(c) : '&nbsp;'}</div><div class="pmeta pline">${c.rarity ? Q.setmark(c) : ''}${Q.treatments(c)}</div>` : ''}
            <div class="pmeta">${[Q.rarity(c.rarity), Q.artist(c.artist), finishes.map(Q.finish).join(', ')].filter(Boolean).join(' · ')}</div>
            ${phone.matches || !viewed ? '' : copyPanel()}
            ${C.buyRow(c, read ? here() : [])}</div></div>
        <div class="main"><div class="oracle">${C.rulesText(c, s.face, stats && `<div class="muted num pt">${stats}</div>`)}${c.flavor_text && !s.face ? `<p class="flavor">${esc(c.flavor_text)}</p>` : ''}${keywords.length ? `<div class="keywords">${keywords.map(Q.keyword).join('')}</div>` : ''}</div>
          ${sections()}
          <section class="sect"><div class="sect-head"><h2>Price</h2><span class="stats">${c.set_code ? DD.setmark(c) : ''}</span><div class="end"></div></div><div class="pricebox${prices ? '' : ' wait'}"></div></section></div></div>
        <div class="cardsheet-foot"><button type="button" class="btn" data-act="want-one">${wish ? 'Remove from wishlist' : 'Want'}</button><button type="button" class="btn" data-act="add-one" aria-haspopup="menu">Add a copy…</button><a class="btn btn-primary" href="/card/${encodeURIComponent(c.set_code)}/${encodeURIComponent(c.cn)}">Card page →</a></div>`;
      // The picture already loaded stays on the page, so a redraw never blinks.
      const now = body.querySelector('.side .frame');
      if (old && now && old.outerHTML === now.outerHTML) now.replaceWith(old);
      const box = body.querySelector('.pricebox');
      if (prices && C.hasPrices(prices)) C.priceHistory(box, box.closest('.sect').querySelector('.end'), prices, s, { copies: here().map(C.copyOf), stores });
      else if (prices) box.innerHTML = '<span class="muted">No prices for this printing.</span>';
      panel.scrollTop = at;
      if (had && !body.contains(document.activeElement)) panel.focus();
    }

    const open = url => window.open(url, '_blank', 'noopener');
    const front = () => shown.name.split(' // ')[0];
    // A write, the copies and the page's own list read again, and one place a refusal is said.
    async function write(work, said) {
      try { await work(); if (said) DD.toast(said); } catch (e) { DD.toast(e.message); }
      await Promise.all([reload(), changed()]);
      if (place?.gone?.()) return layer.close();
      if (shown.printing_id) { const keep = prices; view(shown.printing_id); prices = keep; }
      draw();
    }
    const add = finish => write(() => send('/api/collection', 'POST', { printing_id: shown.printing_id, finish }), `Added ${front()}`);
    function act(name, copy, button) {
      if (name.startsWith('status-')) return write(() => send(`/api/collection/${copy.id}/dispose`, 'POST', { new_status: name.slice(7) }));
      const mark = to => {
        const owned = here().filter(c => c.status === 'owned'), go = c => act(`status-${to}`, c);
        return owned.length === 1 ? go(owned[0]) : DD.menu(body.querySelector('[data-act="sell"]'), owned.map(c => ({ label: `${C.copyOf(c).cond} · ${c.finish} · ${C.copyOf(c).where.name || 'Free'}`, onSelect: () => go(c) })));
      };
      const own = {
        receive: () => write(() => send(`/api/collection/${copy.id}/receive`, 'POST')),
        delete: () => confirm(`Delete copy #${copy.id}? This cannot be undone.`) && write(() => send(`/api/collection/${copy.id}?confirm=true`, 'DELETE')),
        'want-one': () => (wish ? write(async () => { await send(`/api/wishlist/${wish.id}`, 'DELETE'); wish = null; }) : write(async () => { wish = await send('/api/wishlist', 'POST', { name: front(), set_code: shown.set_code, collector_number: shown.cn }); }, 'Added to the wishlist')),
        'add-one': () => { const f = [].concat(typeof shown.finishes === 'string' ? JSON.parse(shown.finishes) : shown.finishes); return f.length === 1 ? add(f[0]) : DD.menu(button, f.map(x => ({ label: x === 'nonfoil' ? 'Non-foil' : 'Foil', onSelect: () => add(x) }))); },
        // One meaning per store on every page.
        tcg: () => open(`https://www.tcgplayer.com/search/magic/product?q=${encodeURIComponent(front())}`),
        ck: () => open(DD.ctable.ckUrl(shown)),
        cksell: () => open(`https://www.cardkingdom.com/purchasing/mtg_singles?filter%5Bsearch%5D=mtg_advanced&filter%5Bname%5D=${encodeURIComponent(front())}`),
        marklisted: () => mark('listed'), marksold: () => mark('sold'),
      };
      own.want = own['want-one']; own.tcglist = own.tcg;
      if (own[name]) return own[name]();
      if (['move', 'edit', 'printing', 'refinish', 'reprocess'].includes(name)) { location.href = `/card/${encodeURIComponent(shown.set_code)}/${encodeURIComponent(shown.cn)}`; return; }
      return write(() => place.act(name, copy, button));
    }

    body.addEventListener('click', e => {
      if (e.target.closest('[data-retry]')) return start();
      const all = e.target.closest('[data-all]');
      if (all) { s.all.add(all.dataset.all); return draw(); }
      if (e.target.closest('[data-panel-close]')) { s.copy = null; return draw(); }
      const line = e.target.closest('.crow2[data-c]'), button = e.target.closest('[data-act]');
      const copy = find(line ? line.dataset.c : s.copy);
      if (button) {
        const name = button.dataset.act;
        if (name === 'flip') { s.face = s.face ? 0 : 1; return draw(); }
        if (['buy', 'sell', 'status', 'copymore'].includes(name)) return DD.menu(button, C.menuItems(name, shown, here().map(C.copyOf), copy && C.copyOf(copy), k => act(k, copy, button)));
        return act(name, copy, button);
      }
      if (line) { s.copy = String(s.copy) === line.dataset.c ? null : line.dataset.c; if (copy.printing_id !== shown.printing_id) view(copy.printing_id); draw(); panel.focus(); }
    });
    // On the panel, which holds the focus after a copy is picked: the body inside it never sees the key.
    panel.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.matches('.crow2')) e.target.click();
      if (e.key === 'Escape' && s.copy != null) { e.preventDefault(); e.stopPropagation(); s.copy = null; draw(); panel.focus(); }
    });
    phone.addEventListener('change', () => { if (body.isConnected) draw(); });

    async function start() {
      error = null;
      try {
        read = reads.get(key) ?? null;
        if (!read) { draw(); await reload(); } else reload().then(() => body.isConnected && draw());
        view(read.printing_id);
        send(`/api/wishlist?name=${encodeURIComponent(front())}`).then(w => { [wish = null] = w; if (wish) draw(); }, () => {});
      } catch (e) { error = e.message; }
      if (body.isConnected) draw();
    }
    start();
    return { close: layer.close, refresh: async () => { await reload(); draw(); }, el: layer.el };
  }
  C.modal = modal;
})();
