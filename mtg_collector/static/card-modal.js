/* The card modal: one for every page. It does everything that is about the card or a copy of it.
   A page passes only its place: what the card is to the page it was opened from.

   DD.card.modal(card, place, {opener, changed}) -> {el, close, refresh}
     card   a row in card-table.js's shape; what it already says is drawn at once
     place  null (Collection, a set), or
       title            html, "In Innistrad (Set)"
       seed()?          {printings}, each whole with its copies, from what the page has read; the
                        modal then reads no card of its own, and nothing arrives after it opens
       expect?          how many rows to hold room for, where there is no seed
       copies(all)      this place's rows, in order: {copy, state, tone?} for a copy it holds,
                        {ghost, state, tone} for one it lacks; state is html
       stats(rows)?     html beside the title
       controls()?      html of the bar over the rows: what can be changed about the card here
       action(copy, row) the one move a row offers, {act, label, primary?, menu?}, or null; asked for
                        copies elsewhere too, with no row. The first primary of a group is highlighted
       rank(copy)?      where a copy elsewhere comes among the others, lowest first
       act(name, copy, button)  runs one of the place's own actions. After a write it answers
                        {said?, undo?} for the toast; with nothing written, nothing
       gone()?          whether the card has left the place, which closes the modal
     changed()          the page's own read, after a write made here */
(function () {
  const esc = DD.esc, C = DD.card, Q = C.Q;
  const phone = matchMedia('(max-width: 599px)');
  const FEW = 8;   // rows a group shows before "Show all"
  const HELD = ['owned', 'ordered', 'listed'];
  const series = new Map();
  const list = v => (typeof v === 'string' ? JSON.parse(v) : v ?? []);

  const request = (url, method = 'GET', body) => DD.fetchJson(url, body === undefined ? { method }
    : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, 'this card');
  const address = (set, cn) => `${encodeURIComponent(set)}/${encodeURIComponent(cn)}`;
  function readSeries(p) {
    if (!series.has(p.printing_id)) {
      const read = request(`/api/price-history/${address(p.set_code, p.collector_number)}`).then(C.series);
      series.set(p.printing_id, read);
      read.catch(() => series.delete(p.printing_id));
    }
    return series.get(p.printing_id);
  }

  // One copy: its printing, condition, the day it landed, where it is or what it is here, one move.
  function line({ copy, ghost, state, tone }, action, primary, selected) {
    const go = action ? `<button type="button" class="btn ${primary ? 'btn-primary' : 'btn-ghost'}" data-act="${esc(action.act)}"${action.menu ? ' aria-haspopup="menu"' : ''}>${esc(action.label)}${action.menu ? ' ▾' : ''}</button>` : '';
    const cells = (pr, cond, landed, where) => `<span class="pr" role="gridcell">${pr}</span><span class="cond" role="gridcell">${cond}</span><span class="landed num" role="gridcell">${landed}</span><span class="where" role="gridcell">${where}</span><span class="do" role="gridcell">${go}</span>`;
    const cls = tone ? ` t-${tone}` : '';
    if (!copy) return `<div class="copyline ghost${cls}" role="row">${cells(esc(ghost), '', '', state)}</div>`;
    const c = C.copyOf(copy), at = c.where;
    const where = state ?? (at.kind === 'unassigned' ? '<span class="muted">Free</span>'
      : `${esc(at.name)}${at.kind === 'order' ? ' <span class="badge badge-accent">On order</span>' : ''}`);
    return `<div class="copyline${cls}" data-c="${c.id}" aria-selected="${selected}" tabindex="0" role="row">${cells(
      `${esc(copy.set_code.toUpperCase())} ${esc(copy.collector_number)}`,
      `${esc(c.cond)}${c.finish === 'nonfoil' ? '' : ` <span title="${c.finish === 'foil' ? 'Foil' : 'Etched'}">✦</span>`}`,
      esc(c.landed || '—'),
      `${where}${c.status === 'listed' ? ' <span class="badge badge-warn">Listed</span>' : ''}`)}</div>`;
  }

  function modal(card, place, { opener, changed = async () => {} } = {}) {
    const body = document.createElement('div');
    const s = { face: 0, copy: null, all: new Set(), range: 'All' };
    let read = null, at = null, error = null, prices = null, stores, wishes = [];
    const layer = DD.sheet(body, opener);
    const panel = layer.el.querySelector('.sheet');
    layer.el.classList.add('cmodal');

    // ── What is shown ──
    const printing = id => read?.printings.find(p => p.printing_id === id);
    const copies = () => (read?.printings ?? []).flatMap(p => p.copies.map(c => ({ ...c, set_code: p.set_code, collector_number: p.collector_number })))
      .filter(c => HELD.includes(c.status));
    const find = id => copies().find(c => String(c.id) === String(id));
    // The card in the printing in view: its picture, set line, prices and chart follow the copy picked.
    function shown() {
      const p = printing(at);
      return p ? { ...card, ...read.card, ...p, name: card.name, set: p.set_code.toUpperCase(), cn: p.collector_number, tcg: p.tcg_price, ck: p.ck_price } : card;
    }
    const mine = () => copies().filter(c => c.printing_id === at);
    const front = () => card.name.split(' // ')[0];
    const wish = () => wishes.find(w => (at && w.printing_id === at) || (!w.printing_id && w.oracle_id === shown().oracle_id));

    function show(id) {
      if (id === at) return;
      at = id;
      prices = null;
      Promise.all([readSeries(printing(id)), C.priceStores()]).then(([H, S]) => {
        if (at === id) { prices = H; stores = S; draw(); }
      }, e => { if (at === id) { prices = { error: e.message }; draw(); } });
    }
    async function readCard() {
      read = place?.seed ? place.seed()
        : await request(`/api/card/page?set=${encodeURIComponent(card.set_code)}&cn=${encodeURIComponent(card.cn)}`);
      if (s.copy && !find(s.copy)) s.copy = null;
    }
    const readWishes = async () => { wishes = await request(`/api/wishlist?name=${encodeURIComponent(front())}`); };

    // ── Drawing ──
    const copyPanel = () => (find(s.copy) ? C.copyPanel(C.copyOf(find(s.copy))) : '');
    function group(name, title, stats, rows, bar = '') {
      const open = s.all.has(name) || rows.length <= FEW + 1;
      let highlighted = false;
      const drawn = (open ? rows : rows.slice(0, FEW)).map(r => {
        const action = place?.action?.(r.copy, name === 'here' ? r : undefined), primary = !!action?.primary && !highlighted;
        highlighted ||= primary;
        const selected = !!r.copy && String(r.copy.id) === String(s.copy);
        return line(r, action, primary, selected) + (selected && phone.matches ? copyPanel() : '');
      });
      return `<section class="sect ${name}"><div class="sect-head"><h2>${title}</h2><span class="stats">${stats}</span></div>
        ${bar || rows.length ? `<div class="rows">${bar && `<div class="placebar">${bar}</div>`}<div role="grid">${drawn.join('')}</div>${open ? '' : `<button type="button" class="btn btn-ghost more" data-all="${name}">Show all ${rows.length}</button>`}</div>` : ''}</section>`;
    }
    function sections() {
      const title = place ? place.title : 'Your copies', name = place ? 'here' : 'rest';
      if (error) return `<section class="sect ${name}"><div class="none" role="alert"><span>${esc(error)}</span><button type="button" class="btn" data-retry>Try again</button></div></section>`;
      if (!read) return `<section class="sect ${name}" role="status" aria-label="Loading your copies"><div class="sect-head"><h2>${title}</h2></div><div class="rows">${'<div class="copyline wait"><span></span></div>'.repeat(Math.min(place?.expect || 1, FEW))}</div></section>`;
      const all = copies();
      if (!place) {
        return all.length ? group('rest', title, `<b>${all.length}</b>`, all.map(copy => ({ copy })))
          : `<section class="sect rest"><div class="sect-head"><h2>${title}</h2></div><div class="none">You have no copy of this card.<button type="button" class="btn" data-act="add-one">Add a copy…</button></div></section>`;
      }
      const here = place.copies(all), ids = new Set(here.map(r => r.copy?.id));
      const rest = all.filter(c => !ids.has(c.id));
      if (place.rank) {
        const rank = new Map(rest.map(c => [c, place.rank(c)]));
        rest.sort((a, b) => (rank.get(a) === rank.get(b) ? 0 : rank.get(a) - rank.get(b)));
      }
      return group('here', title, place.stats?.(here) ?? `<b>${here.length}</b>`, here, place.controls?.())
        + (rest.length ? group('rest', 'Your other copies', `<b>${rest.length}</b>`, rest.map(copy => ({ copy }))) : '');
    }
    // The button or row the keyboard is on, found again in the next drawing.
    function keepFocus() {
      const on = document.activeElement;
      if (!body.contains(on)) return () => {};
      const button = on.closest('[data-act]')?.dataset.act, row = on.closest('.copyline')?.dataset.c;
      return () => {
        const inside = row ? body.querySelector(`.copyline[data-c="${row}"]`) : body;
        (button ? inside?.querySelector(`[data-act="${button}"]`) : row && inside || null)?.focus({ preventScroll: true });
        if (!body.contains(document.activeElement)) panel.focus({ preventScroll: true });
      };
    }
    // Where the button last pressed is, as a selector, so that it is found again after a drawing;
    // and one for each write under way.
    let pressed = null;
    const working = [];
    function placeOf(button) {
      const row = button.closest('.copyline[data-c]');
      return `${row ? `.copyline[data-c="${row.dataset.c}"] ` : ''}[data-act="${button.dataset.act}"]`;
    }
    function showWorking() {
      for (const at of working) {
        const button = at && body.querySelector(at);
        if (!button) continue;
        button.setAttribute('aria-busy', 'true');
        const row = button.closest('.copyline'), stepper = button.closest('.stepper');
        (row || stepper)?.classList.add('working');
        if (row) button.disabled = true;
      }
    }
    function draw() {
      if (!body.isConnected) return;
      const c = shown(), stats = C.faceStats(c, s.face), face = C.faceImage(c, s.face), second = i => (c[i] || '').split(' // ')[1] ?? c[i];
      const name = s.face ? second('name') : DD.listName(c), type = s.face ? second('type_line') : DD.listType(c);
      const keywords = list(c.keywords), viewed = find(s.copy), scrolled = panel.scrollTop, refocus = keepFocus();
      const before = body.querySelector('.side .frame');
      body.innerHTML = `<div class="cardsheet">
        <div class="ctitlebox"><div class="ctitle"><h2>${Q.name(name)}</h2>${s.face ? '' : Q.cost(DD.listCost(c))}</div><div class="ctype">${Q.type(type || '')}</div></div>
        <div class="side">${face.image ? DD.frame({ ...c, ...face, name }, { finish: viewed ? viewed.finish : 'nonfoil' }) : '<span class="frame blank"></span>'}
          ${DD.turns(c) ? C.flipButton(c, s.face) : ''}
          <div class="cap">${c.set_code ? `<div class="pset">${c.set_name ? Q.set(c) : '&nbsp;'}</div><div class="pmeta pline">${c.rarity ? Q.setmark(c) : ''}${Q.treatments(c)}</div>` : ''}
            <div class="pmeta">${[c.rarity && Q.rarity(c.rarity), c.artist && Q.artist(c.artist), list(c.finishes).map(Q.finish).join(', ')].filter(Boolean).join(' · ')}</div>
            ${viewed && !phone.matches ? copyPanel() : ''}
            ${C.buyRow(c, mine())}</div></div>
        <div class="main"><section class="oracle">${C.rulesText(c, s.face, stats && `<div class="muted num pt">${stats}</div>`)}${c.flavor_text && !s.face ? `<p class="flavor">${esc(c.flavor_text)}</p>` : ''}${keywords.length ? `<div class="keywords">${keywords.map(Q.keyword).join('')}</div>` : ''}</section>
          ${sections()}
          ${c.set_code ? `<section class="sect prices"><div class="sect-head"><h2>Price</h2><span class="stats">${DD.setmark(c)}</span><div class="end"></div></div><div class="pricebox"${prices ? '' : ' role="status" aria-label="Loading prices"'}></div></section>` : ''}</div></div>
        <div class="cardsheet-foot"><button type="button" class="btn" data-act="want">${wish() ? 'Remove from wishlist' : 'Want'}</button>${at ? '<button type="button" class="btn" data-act="add-one">Add a copy…</button>' : ''}${c.set_code ? `<a class="btn btn-primary" href="/card/${address(c.set_code, c.cn)}">Card page →</a>` : ''}</div>`;
      // The picture already loaded stays, so another drawing never blinks.
      const after = body.querySelector('.side .frame');
      if (before && before.outerHTML === after.outerHTML) after.replaceWith(before);
      const box = body.querySelector('.pricebox');
      if (prices?.error) box.innerHTML = `<div class="none" role="alert">${esc(prices.error)}</div>`;
      else if (prices && C.hasPrices(prices)) C.priceHistory(box, box.closest('.sect').querySelector('.end'), prices, s, { copies: mine().map(C.copyOf), stores });
      else if (prices) box.innerHTML = '<div class="none">No prices for this printing.</div>';
      showWorking();
      panel.scrollTop = scrolled;
      refocus();
    }

    // ── Writing ──
    async function refresh() {
      if (!body.isConnected) return;
      if (place?.gone?.()) { layer.close(); return; }
      await Promise.all([readCard(), readWishes()]);
      if (at && !printing(at)) show(read.printings[0]?.printing_id);
      draw();
    }
    // One write at a time, each from what the one before left: two quick taps on + are two more.
    let last = Promise.resolve();
    // The button it came from says so from the tap until what is shown is what the store holds;
    // the toast comes as soon as the store has taken it.
    const write = work => {
      const from = pressed;
      working.push(from);
      showWorking();
      return (last = last.then(async () => {
        if (!body.isConnected) return;
        let done;
        try { done = await work(); } catch (e) { DD.toast(e.message); }
        if (done?.said) DD.toast(done.said, done.undo ? { undo: () => takeBack(done.undo) } : {});
        await reread();
      }).finally(() => {
        working.splice(working.indexOf(from), 1);
        draw();
      }));
    };
    async function reread() {
      try {
        await changed();
        await refresh();
      } catch (e) { DD.toast(e.message); }
    }
    // An undo takes its turn after the writes before it, and works once the modal is closed too.
    const takeBack = undo => (last = last.then(async () => {
      let said = 'Undone';
      try { await undo(); } catch (e) { said = e.message; }
      await reread();
      DD.toast(said);
    }));
    const open = url => window.open(url, '_blank', 'noopener');
    const search = () => encodeURIComponent(front());
    const dispose = (copy, to) => write(() => request(`/api/collection/${copy.id}/dispose`, 'POST', { new_status: to }));
    // Marking from the Sell menu: the one owned copy of this printing, or a choice of them.
    function mark(to) {
      const some = mine().filter(c => c.status === 'owned');
      if (some.length === 1) return dispose(some[0], to);
      return DD.menu(body.querySelector('[data-act="sell"]'), some.map(copy => {
        const c = C.copyOf(copy);
        return { label: `${c.cond}${c.finish === 'nonfoil' ? '' : ` ${c.finish}`} · ${c.where.name || 'Free'}`, onSelect: () => dispose(copy, to) };
      }));
    }
    const add = finish => write(async () => {
      await request('/api/collection', 'POST', { printing_id: at, finish });
      return { said: `Added ${front()}` };
    });
    const tcg = () => open(`https://www.tcgplayer.com/search/magic/product?q=${search()}`);
    // What is done the same from every page, by the name of its button or menu item.
    const OWN = {
      tcg, tcglist: tcg,
      ck: () => open(DD.ctable.ckUrl(shown())),
      cksell: () => open(`https://www.cardkingdom.com/purchasing/mtg_singles?filter%5Bsearch%5D=mtg_advanced&filter%5Bname%5D=${search()}`),
      marklisted: () => mark('listed'), marksold: () => mark('sold'),
      want: () => write(async () => {
        const w = wish(), c = shown();
        if (w) await request(`/api/wishlist/${w.id}`, 'DELETE');
        else await request('/api/wishlist', 'POST', { name: front(), set_code: c.set_code, collector_number: c.cn });
        return { said: w ? 'Removed from your wishlist' : 'Added to your wishlist' };
      }),
      'add-one': (copy, button) => {
        const finishes = list(shown().finishes);
        if (finishes.length === 1) return add(finishes[0]);
        return DD.menu(button, finishes.map(f => ({ label: { nonfoil: 'Non-foil', foil: 'Foil', etched: 'Etched' }[f], onSelect: () => add(f) })));
      },
      receive: copy => write(() => request(`/api/collection/${copy.id}/receive`, 'POST')),
      delete: copy => confirm(`Delete copy #${copy.id}? This cannot be undone.`) && write(() => request(`/api/collection/${copy.id}?confirm=true`, 'DELETE')),
    };
    // The card page's, until the modal does them itself.
    for (const name of ['move', 'edit', 'printing', 'refinish', 'reprocess']) OWN[name] = () => { const c = shown(); location.href = `/card/${address(c.set_code, c.cn)}`; };

    function run(name, copy, button) {
      if (name === 'flip') { s.face = s.face ? 0 : 1; return draw(); }
      if (['buy', 'sell', 'status', 'copymore'].includes(name)) {
        return DD.menu(button, C.menuItems(name, shown(), mine().map(C.copyOf), copy && C.copyOf(copy), item => run(item, copy, button)));
      }
      if (name.startsWith('status-')) return dispose(copy, name.slice(7));
      if (OWN[name]) return OWN[name](copy, button);
      return place.act(name, copy, button, write);
    }
    body.addEventListener('click', e => {
      if (e.target.closest('a')) return;
      if (e.target.closest('[data-retry]')) { start(); return; }
      const all = e.target.closest('[data-all]'), button = e.target.closest('[data-act]'), row = e.target.closest('.copyline[data-c]');
      if (all) { s.all.add(all.dataset.all); draw(); }
      else if (e.target.closest('[data-panel-close]')) { s.copy = null; draw(); }
      else if (button) { pressed = placeOf(button); run(button.dataset.act, find(row ? row.dataset.c : s.copy), button); }
      else if (row) {
        const copy = find(row.dataset.c);
        s.copy = String(s.copy) === row.dataset.c ? null : row.dataset.c;
        show(copy.printing_id);
        draw();
      }
    });
    // On the panel, which holds the focus after a copy is picked by pointer.
    panel.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.matches('.copyline')) e.target.click();
      if (e.key === 'Escape' && s.copy != null) { e.preventDefault(); e.stopPropagation(); s.copy = null; draw(); }
    });
    const turned = () => (body.isConnected ? draw() : phone.removeEventListener('change', turned));
    phone.addEventListener('change', turned);

    function start() {
      error = null;
      const opened = () => {
        const own = read.printings.find(p => p.set_code.toLowerCase() === card.set_code?.toLowerCase() && String(p.collector_number) === String(card.cn));
        if (own) show(own.printing_id);
        draw();
      };
      if (place?.seed) { read = place.seed(); opened(); }
      else { draw(); readCard().then(opened, e => { error = e.message; draw(); }); }
      // Only the button that says Want waits on it; a refusal shows when it is pressed.
      readWishes().then(() => wish() && draw(), () => {});
    }
    start();
    return { el: layer.el, close: layer.close, refresh };
  }
  C.modal = modal;
})();
