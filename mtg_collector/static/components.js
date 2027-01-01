// The shared page parts that draw or behave, styled by components.css. Load theme.js in
// <head> first: the Settings sheet and the theme control speak to `ddTheme`.
//
//   <div class="site" data-current="/cubes"></div>   the site header; filled on load
//   <div class="site" data-bare></div>                the logo alone
//   data-friends="2" on either .site, written by the server while the site shares:
//                              the Friends link, and how many requests wait
//   DD.waiting(n)              the dot on the Friends links and ☰ while n requests wait
//   DD.pageHeader(el, {title, stats, actions, more})
//   DD.deckTitle({deck, commander, open, unset, facts})   a deck's title block, on every page of one deck
//   DD.menu(button, items)     a popover, or a sheet on a phone
//   DD.sheet(content, opener)  a sheet; returns {el, close}
//   DD.toast(message, {undo, retry})   retry: a "Try again" button that runs it
//   DD.fetchJson(url, options, what)   the parsed JSON, or a plain sentence thrown: "Couldn't load <what> (server error)"
//   DD.review({title, text, verb, ids, facts, groups, run})   one action over many copies
//   DD.reviewAssign({text, note, picks, missing, run})        assigning free copies
//   DD.money(value)            "$3,667.51", or "—" for no price
//   DD.money(total, {whole: true})   a summary figure: from $100 up, "$3,668"

const DD = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const phone = matchMedia('(max-width: 599px)');

  // ── What a list says of a card. One that turns to a second face (or, a flip card, upside down)
  // is named and typed by its front and marked. One with a spell printed beside its rules (an
  // adventure, an omen, a prepared spell) is itself, and the spell's name follows, muted. A split
  // card's halves are equal and it is said whole. It goes by the layout, never by "//" in the name.
  const TWO_FACED = ['transform', 'modal_dfc', 'reversible_card', 'double_faced_token', 'art_series'];
  const SPELL_ASIDE = ['adventure', 'prepare'];
  const turns = c => c.layout === 'flip' || TWO_FACED.includes(c.layout);
  const hasSpell = c => SPELL_ASIDE.includes(c.layout);
  const twoSpells = c => c.layout === 'split' || hasSpell(c);
  const listName = c => turns(c) || hasSpell(c) ? c.name.split(' // ')[0] : c.name;
  const listType = c => {
    // An art card's printed type is "Card" on both faces, which says nothing.
    if (c.layout === 'art_series') return 'Art card';
    const types = (c.type_line || '').split(' // ');
    return turns(c) || hasSpell(c) ? types[0] : [...new Set(types)].join(' // ');
  };
  // Beside a land, which costs nothing, the one cost in the string is the spell's.
  const listCost = c => {
    const cost = c.mana_cost || '';
    if (hasSpell(c) && /\bLand\b/.test(listType(c))) return '';
    return hasSpell(c) || turns(c) ? cost.split(' // ')[0] : cost;
  };
  // What follows the name: the marker, or the spell.
  const nameEnd = c => {
    if (!turns(c) && !hasSpell(c)) return '';
    const other = c.name.split(' // ')[1];
    if (hasSpell(c)) return other ? `<span class="spellname">${esc(other)}</span>` : '';
    const [label, where] = c.layout === 'flip' ? ['Flip card', 'upside down'] : ['Double-faced', 'on the back'];
    return `<i class="ms ms-dfc-front dfc" role="img" aria-label="${label}" title="${esc(other ?? c.name)} ${where}"></i>`;
  };
  // How many copies past the number wanted, said after the name.
  const extraMark = n => n > 0 ? `<span class="xtra">${n} extra</span>` : '';
  // The name with what follows it, and `after` (html) on the same line.
  const cardName = (c, after = '') => {
    const name = `<span class="nm">${esc(listName(c))}</span>`, end = nameEnd(c);
    return end ? `<span class="line1">${name}${end}${after}</span>` : `${name}${after && ' ' + after}`;
  };
  const el = (tag, cls, html) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html != null) node.innerHTML = html;
    return node;
  };

  // ── Layers: menus and sheets. Escape or a tap outside closes the top one, and
  // focus goes back to what opened it.
  const layers = [];

  function layer(node, opener, { outside, modal, focus }) {
    const self = {
      el: node, opener, modal, since: performance.now(),
      outside,
      close() {
        const at = layers.indexOf(self);
        if (at < 0) return;
        layers.splice(at, 1);
        node.remove();
        if (opener?.isConnected) opener.focus();
      },
    };
    layers.push(self);
    document.body.append(node);
    focus.focus();
    return self;
  }

  addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !layers.length) return;
    e.preventDefault();
    layers.at(-1).close();
  });
  let firstClick = 0;   // when the clicks being counted (e.detail) began
  document.addEventListener('click', e => {
    const top = layers.at(-1);
    if (e.detail <= 1) firstClick = performance.now();
    // The second click of the double click that opened a sheet is not for the sheet; two quick
    // ones made in it are.
    if (top?.modal && e.detail > 1 && firstClick <= top.since && performance.now() - top.since < 500) {
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    if (top && top.outside(e.target)) top.close();
  }, true);
  // Focus stays in a sheet while it is the top layer.
  document.addEventListener('focusin', e => {
    const top = layers.at(-1);
    if (top?.modal && !top.el.contains(e.target)) top.el.querySelector('.sheet').focus();
  });

  function sheet(content, opener = document.activeElement) {
    const scrim = el('div', 'scrim', '<div class="sheet" role="dialog" aria-modal="true" tabindex="-1"><div class="grab"></div></div>');
    const panel = scrim.firstChild;
    if (typeof content === 'string') panel.insertAdjacentHTML('beforeend', content);
    else panel.append(content);
    const self = layer(scrim, opener, { modal: true, focus: panel, outside: t => t === scrim });
    scrim.addEventListener('click', e => { if (e.target.closest('[data-close]')) self.close(); });
    return self;
  }

  // ── Menu. An item is '-', {heading} or {label, href | onSelect, target, danger, checked, current}.
  function menuList(items, close) {
    const list = el('div', 'menu-list');
    list.setAttribute('role', 'menu');
    for (const item of items) {
      if (item === '-') { list.append(el('hr')); continue; }
      if (item.node) { list.append(item.node); continue; }
      if (item.heading) { list.append(el('div', 'mhead', esc(item.heading))); continue; }
      const node = el(item.href ? 'a' : 'button', item.danger ? 'danger' : '');
      const radio = item.checked !== undefined;
      node.setAttribute('role', radio ? 'menuitemradio' : 'menuitem');
      if (radio) {
        node.setAttribute('aria-checked', String(item.checked));
        node.append(el('span', 'check-mark', item.checked ? '✓' : ''));
      }
      node.append(item.label);
      if (item.current) node.setAttribute('aria-current', 'page');
      if (item.href) node.href = item.href;
      else node.type = 'button';
      if (item.target) { node.target = item.target; node.rel = 'noopener'; }
      node.addEventListener('click', () => { close(); item.onSelect?.(); });
      list.append(node);
    }
    list.addEventListener('keydown', e => {
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const rows = [...list.querySelectorAll('[role^=menuitem]')];
      if (!rows.length) return;
      rows[(rows.indexOf(document.activeElement) + step + rows.length) % rows.length].focus();
    });
    return list;
  }

  function menu(anchor, items) {
    const open = layers.at(-1);
    if (open && open.opener === anchor && !open.modal) { open.close(); return; }
    let self;
    const list = menuList(items, () => self.close());
    const first = () => list.querySelector('[role^=menuitem], button:not([disabled])');
    if (phone.matches) { self = sheet(list, anchor); first().focus(); return; }
    const pop = el('div', 'popover');
    pop.append(list);
    pop.style.visibility = 'hidden';
    document.body.append(pop);
    const at = anchor.getBoundingClientRect(), { offsetWidth: w, offsetHeight: h } = pop;
    const above = at.bottom + h + 4 > innerHeight && at.top > h + 4;
    pop.style.top = (above ? at.top - h - 4 : at.bottom + 4) + scrollY + 'px';
    pop.style.left = Math.max(8, at.right - w) + scrollX + 'px';
    pop.style.visibility = '';
    self = layer(pop, anchor, {
      focus: first(),
      outside: t => !pop.contains(t) && !anchor.contains(t),
    });
  }

  // ── Theme control: Dark, Light, System.
  function themeControl(host) {
    host.classList.add('seg', 'theme-seg');
    host.setAttribute('role', 'group');
    host.setAttribute('aria-label', 'Theme');
    host.innerHTML = ['Dark', 'Light', 'System'].map(l => `<button type="button" data-v="${l.toLowerCase()}">${l}</button>`).join('');
    const press = () => {
      for (const b of document.querySelectorAll('.theme-seg button')) b.setAttribute('aria-pressed', String(b.dataset.v === ddTheme.get()));
    };
    host.addEventListener('click', e => {
      const b = e.target.closest('[data-v]');
      if (b) { ddTheme.set(b.dataset.v); press(); }
    });
    for (const b of host.children) b.setAttribute('aria-pressed', String(b.dataset.v === ddTheme.get()));
  }

  // ── Which friends hold a card, from a row's friends: [{name, count, free}]. The words carry
  // it without the colour.
  const freeWords = n => (n ? `${n} free` : 'none free');
  function friendsWords(friends) {
    const who = friends.length === 1 ? friends[0].name : `${friends.length} friends`;
    const free = friends.reduce((n, f) => n + f.free, 0);
    return `${who}, ${freeWords(free)}`;
  }
  const friendsBadge = friends => `<span class="badge badge-friend">${esc(friendsWords(friends))}</span>`;

  // ── Site header. The links are written here and nowhere else.
  const NAV = [
    ['/collection', 'Collection'], ['/decks', 'Decks'], ['/cubes', 'Cubes'], ['/binders', 'Binders'],
    ['/boxes', 'Boxes'], ['/sealed', 'Sealed'], ['/orders', 'Orders'], ['/sets', 'Sets'], ['/upload', 'Add cards'],
    ['/friends', 'Friends'],
  ];
  // Friends is linked only while the site shares (MTGC_SHARING): the server then puts
  // data-friends on the header, with the number of requests waiting.
  const FRIENDS = '/friends';
  const DOT = '<i class="dot" role="img" aria-label="New requests"></i>';
  let waitingNow = 0;
  // Put or take the dot on every link to Friends, and on ☰ where the links are behind it.
  function waiting(n) {
    waitingNow = n;
    for (const node of document.querySelectorAll(`.site nav a[href="${FRIENDS}"], .site[data-friends] .menu, a[data-friends] .nm`)) {
      node.querySelector('.dot')?.remove();
      if (n) node.insertAdjacentHTML('beforeend', DOT);
    }
  }
  const BRAND = `<svg width="26" height="26" aria-hidden="true" viewBox="0 0 32 32">
    <defs><mask id="dd-brand-mask" maskUnits="userSpaceOnUse" x="0" y="0" width="32" height="32"><rect width="32" height="32" class="mask-show"/>
    <rect x="14.5" y="6" width="14" height="20" rx="2.2" transform="rotate(11 21.5 16)" class="mask-hide" stroke-width="3" stroke-linejoin="round"/></mask></defs>
    <rect x="3.5" y="6" width="14" height="20" rx="2.2" transform="rotate(-13 10.5 16)" class="card card-under" mask="url(#dd-brand-mask)"/>
    <rect x="14.5" y="6" width="14" height="20" rx="2.2" transform="rotate(11 21.5 16)" class="card"/></svg>`;

  const MAGNIFIER = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/></svg>';

  // The bar's search of the collection. The collection page has a box of its own (data-site-search),
  // so there the button and / go to that one.
  function siteSearch(host) {
    const form = host.querySelector('.sform'), input = form.elements.q, button = host.querySelector('.sbtn');
    const show = on => { form.hidden = !on; host.classList.toggle('searching', on); };
    const open = () => {
      const own = document.querySelector('[data-site-search]');
      if (own) { own.focus(); return; }
      show(true);
      input.focus();
    };
    const close = () => { input.value = ''; show(false); button.focus(); };
    button.addEventListener('click', open);
    form.querySelector('.sclose').addEventListener('click', close);
    input.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
    form.addEventListener('submit', e => {
      input.value = input.value.trim();
      if (!input.value) { e.preventDefault(); location.href = '/collection'; }
    });
    return open;
  }
  // / opens it, except while typing, over a sheet or menu, or in a browser shortcut.
  let openSearch;
  addEventListener('keydown', e => {
    if (e.key !== '/' || !openSearch || layers.length || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
    e.preventDefault();
    openSearch();
  });

  function siteHeader(host) {
    // `data-bare` is the logo and nothing else: the first-login page.
    if ('bare' in host.dataset) {
      host.innerHTML = `<a class="brand" href="/">${BRAND}<span>deck<b>dumpster</b></span></a>`;
      return;
    }
    const current = host.dataset.current;
    if (current && !NAV.some(([href]) => href === current)) throw new Error(`no nav link ${current}`);
    const shares = 'friends' in host.dataset;
    const links = NAV.filter(([href]) => href !== FRIENDS || shares);
    const section = links.find(([href]) => href === current);
    // Where the links are behind ☰, the section's name stands beside the logo.
    host.innerHTML = `<button type="button" class="btn btn-icon btn-ghost menu" aria-label="Menu">☰</button>
      <a class="brand" href="/">${BRAND}<span>deck<b>dumpster</b></span></a>${section ? `<a class="section" href="${current}">${section[1]}</a>` : ''}
      <nav>${links.map(([href, label]) => `<a href="${href}"${href === current ? ' aria-current="page"' : ''}>${label}</a>`).join('')}</nav>
      <div class="end"><form class="sform" role="search" action="/collection" hidden><input class="field" name="q" placeholder="Search your cards (t:creature c:w)" aria-label="Search the collection" autocomplete="off" spellcheck="false">
          <button type="button" class="btn btn-icon btn-ghost sclose" aria-label="Close search">✕</button></form>
        <button type="button" class="btn btn-icon btn-ghost sbtn" aria-label="Search the collection" title="Search (/)">${MAGNIFIER}</button>
        <button type="button" class="btn btn-icon btn-ghost settings" aria-label="Settings">⚙</button></div>`;
    host.querySelector('.menu').addEventListener('click', e => {
      let self;
      const list = menuList(links.map(([href, label]) => ({ href, label, current: href === current })), () => self.close());
      if (waitingNow) list.querySelector(`[href="${FRIENDS}"]`).insertAdjacentHTML('beforeend', DOT);
      self = sheet(list, e.currentTarget);
    });
    openSearch = siteSearch(host);
    if (shares) waiting(Number(host.dataset.friends));
    host.querySelector('.settings').addEventListener('click', e => {
      const body = el('div', '', '<h2>Settings</h2><span class="label">Theme</span><div></div>');
      themeControl(body.lastChild);
      sheet(body, e.currentTarget);
    });
  }

  // ── Page header. `actions` are the header's text buttons and `more` is what ⋯ holds;
  // on a phone the buttons leave the header and ⋯ holds them all.
  function pageHeader(host, { title, stats = [], actions = [], more = [] }) {
    const facts = stats.map(s => s.html ? `<span>${s.html}</span>` : `<span>${s.value != null ? `<b class="num">${esc(s.value)}</b> ` : ''}${esc(s.label)}</span>`).join('');
    host.innerHTML = `<div class="phead"><div class="titles">
      <h1>${esc(title)}</h1>${facts ? `<div class="stats">${facts}</div>` : ''}</div><div class="actions"></div></div>`;
    const bar = host.querySelector('.actions');
    for (const action of actions) {
      const node = el(action.href ? 'a' : 'button', 'btn' + (action.primary ? ' btn-primary' : '') + (action.danger ? ' btn-danger' : ''));
      node.textContent = action.label;
      if (action.href) node.href = action.href;
      else node.type = 'button';
      if (action.onSelect) node.addEventListener('click', action.onSelect);
      bar.append(node);
    }
    if (!actions.length && !more.length) return;
    const dots = el('button', 'btn btn-icon' + (more.length ? '' : ' phone-only'), '⋯');
    dots.type = 'button';
    dots.setAttribute('aria-label', 'More');
    dots.setAttribute('aria-haspopup', 'menu');
    dots.addEventListener('click', () => {
      const moved = phone.matches ? actions : [];
      menu(dots, [...moved, ...(moved.length && more.length ? ['-'] : []), ...more]);
    });
    bar.append(dots);
  }

  // ── A deck's title block: the commander's art, the deck's name, and under it what kind of deck
  // it is, its commander and its state, then `facts` (html), the page's own counts. `open` is the
  // attribute that makes the page open the commander's card; `unset` (html) stands where a deck
  // with no commander would name one.
  const DECK_KIND = { commander: 'Commander', standard: 'Standard', modern: 'Modern', pioneer: 'Pioneer', legacy: 'Legacy', vintage: 'Vintage', pauper: 'Pauper', jumpstart: 'Jumpstart' };
  const DECK_STATE = { idea: ['Idea', 'badge'], ready: ['Ready', 'badge badge-accent'], constructed: ['Constructed', 'badge badge-ok'] };
  function deckTitle({ deck, commander, open = '', unset = '', facts = '' }) {
    const kind = [DECK_KIND[deck.format] || deck.format, deck.is_precon && 'precon'].filter(Boolean).join(' · ');
    const [state, badge] = DECK_STATE[deck.state];
    const card = commander && `href="/card/${encodeURIComponent(commander.set_code)}/${encodeURIComponent(commander.cn)}" ${open}`;
    const colors = commander?.colors.length ? commander.colors : ['C'];
    const named = commander ? `<a class="cmd" ${card}><span class="ci">${colors.map(c => `<i class="ms ms-${esc(c.toLowerCase())} ms-cost"></i>`).join('')}</span> ${esc(commander.name)}</a>` : unset;
    return `<div class="deckhead">${commander?.image_uri ? `<a class="art" ${card} tabindex="-1" aria-hidden="true"><img src="${esc(commander.image_uri.replace(/\/(large|normal|small)\//, '/art_crop/'))}" alt=""></a>` : ''}
      <div><h1 id="title">${esc(deck.name)}</h1>
      <div class="stats" id="facts">${kind ? `<span>${esc(kind)}</span>` : ''}${named ? `<span id="commander">${named}</span>` : ''}<span class="${badge}">${state}</span>${facts}</div></div></div>`;
  }

  // ── Toast: one message at a time, which leaves by itself. One with Undo or Try again stays
  // longer, can be dismissed, and is not pushed out by the next message: the last three stand together. While one is
  // pointed at none leaves, so that it stays under the pointer. An undo that answers a promise
  // says it is working until it settles.
  const TOAST = { said: 3000, offered: 8000, together: 3 };
  // Asked when a message's time is up, not told by pointerleave: that is not sent once what was
  // under the pointer is gone, as a pressed Undo is. A pointer the message came up under, or one
  // that has pressed a button there, points at nothing until it moves.
  let pointed = false;
  const attended = host => host.matches(':focus-within') || (pointed && host.matches(':hover'));
  function toast(message, { undo, retry } = {}) {
    let host = document.querySelector('.toast-host');
    if (!host) {
      host = el('div', 'toast-host');
      host.setAttribute('role', 'status');
      host.addEventListener('pointermove', e => { pointed = e.pointerType === 'mouse'; });
      host.addEventListener('click', () => { pointed = false; });
      document.body.append(host);
    }
    if (!host.matches(':hover')) pointed = false;
    const note = el('div', 'toast');
    note.append(el('span', '', esc(message)));
    let timer;
    const leave = () => { clearTimeout(timer); note.remove(); };
    const stay = time => { timer = setTimeout(() => (attended(host) ? stay(TOAST.said) : leave()), time); };
    if (undo) {
      const button = el('button', 'btn btn-ghost', 'Undo');
      button.type = 'button';
      button.addEventListener('click', async () => {
        const undoing = undo();
        if (!undoing?.then) { leave(); return; }
        clearTimeout(timer);
        note.replaceChildren(el('span', 'busy', 'Undoing…'));
        try { await undoing; } finally { leave(); }
      });
      note.append(button);
    }
    if (retry) {
      const again = el('button', 'btn btn-ghost', 'Try again');
      again.type = 'button';
      again.addEventListener('click', () => { leave(); retry(); });
      note.append(again);
    }
    if (undo || retry) {
      const dismiss = el('button', 'btn btn-ghost btn-icon', '✕');
      dismiss.type = 'button';
      dismiss.setAttribute('aria-label', 'Dismiss');
      dismiss.addEventListener('click', leave);
      note.append(dismiss);
    }
    for (const old of [...host.children]) if (!old.querySelector('button')) old.remove();
    while (host.children.length >= TOAST.together) host.firstChild.remove();
    host.append(note);
    stay(undo || retry ? TOAST.offered : TOAST.said);
  }

  // ── Fetch: the one way a page reads JSON.  A refusal that says why (`{error}`) is shown
  // as the server worded it; anything else (a 500, a body that is not JSON) is a plain
  // sentence, never "JSON.parse: unexpected character" or "HTTP 500".
  async function fetchJson(url, options, what = 'that') {
    let res;
    try { res = await fetch(url, options); } catch { throw new Error(`Couldn't load ${what} (no connection)`); }
    const text = await res.text();
    let data;
    try { data = JSON.parse(text); } catch { /* answered below */ }
    if (res.ok && data !== undefined) return data;
    if (data && typeof data.error === 'string' && res.status < 500) throw Object.assign(new Error(data.error), { data });
    throw new Error(`Couldn't load ${what} (${res.status < 500 && !res.ok ? `error ${res.status}` : 'server error'})`);
  }

  // ── Review sheet: what an action over many copies will do, before it does it.
  //   ids     every id the action would take
  //   facts   chosen => [[label, value]], counted again when a box changes
  //   groups  [{title, box, rows: [{id or ids, name, what}]}], the ones to look at: `what` is
  //           markup, and `box`, when given, words the box that can leave the group out
  //   run     async chosen => …; a refusal it throws is shown and the sheet stays
  const idsOf = r => r.ids ?? [r.id];
  function review({ title, text, verb, ids, facts = () => [], groups = [], run }) {
    const self = sheet(`<div class="review-sheet"><h2>${esc(title)}</h2><p class="muted">${esc(text)}</p><dl class="facts"></dl>
      ${groups.map((g, i) => `<h3>${esc(g.title)} (${g.rows.flatMap(idsOf).length})</h3>
        ${g.box ? `<label class="leave"><input type="checkbox" data-group="${i}" checked> ${esc(g.box)}</label>` : ''}
        <div class="rows-scroll">${g.rows.map(r => `<div class="listrow"><span>${esc(r.name)}</span><span class="what">${r.what}</span></div>`).join('')}</div>`).join('')}
      <p class="err" role="alert"></p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" id="confirm"></button></div></div>`);
    const q = s => self.el.querySelector(s);
    const chosen = () => {
      const left = new Set(groups.flatMap((g, i) => (q(`[data-group="${i}"]`)?.checked === false ? g.rows.flatMap(idsOf) : [])));
      return ids.filter(id => !left.has(id));
    };
    const draw = () => {
      const now = chosen(), counted = facts(now);
      q('.facts').hidden = !counted.length;
      q('.facts').innerHTML = counted.map(([label, value]) => `<dt>${esc(label)}</dt><dd class="num">${esc(value)}</dd>`).join('');
      q('#confirm').textContent = `${verb} ${now.length}`;
      q('#confirm').disabled = !now.length;
    };
    draw();
    self.el.addEventListener('change', draw);
    q('#confirm').addEventListener('click', async () => {
      q('.err').textContent = '';
      q('#confirm').disabled = true;
      try {
        await run(chosen());
      } catch (e) {
        q('.err').textContent = e.message;
        q('#confirm').disabled = false;
        return;
      }
      self.close();
    });
    return self;
  }

  // Assigning free copies, a cube's or a deck's: counts, with the copies of another printing
  // than asked for as the one choice. `picks` is [{id, name, other}], `other` null or
  // {got, want} naming the two printings; `missing` is how many are missing now.
  function reviewAssign({ text, note, picks, missing, run }) {
    const others = picks.filter(p => p.other);
    const n = picks.length;
    return review({
      title: `Assign ${n} free ${n === 1 ? 'copy' : 'copies'}`, text, verb: 'Assign', ids: picks.map(p => p.id), run,
      facts: chosen => [['Listed printing', n - others.length],
        ...(others.length ? [['Another printing', chosen.length === n ? others.length : `0 of ${others.length}`]] : []),
        ['Still missing', missing - chosen.length]],
      groups: others.length ? [{ title: 'In another printing', box: note,
        rows: others.map(p => ({ id: p.id, name: p.name, what: `<b>${esc(p.other.got)}</b> for ${esc(p.other.want)}` })) }] : [],
    });
  }

  // ── Stepper: − n +, disabled at the ends.
  function stepper(host, { value, min = 0, max = Infinity, onChange, labels = ['One fewer', 'One more'] }) {
    host.innerHTML = `<span class="stepper"><button type="button" aria-label="${esc(labels[0])}">−</button><span></span><button type="button" aria-label="${esc(labels[1])}">+</button></span>`;
    const [fewer, shown, more] = host.firstChild.children;
    const draw = () => { shown.textContent = value; fewer.disabled = value <= min; more.disabled = value >= max; };
    const step = d => { value += d; draw(); onChange?.(value); };
    fewer.addEventListener('click', () => step(-1));
    more.addEventListener('click', () => step(1));
    draw();
  }

  // ── Progress: the text sits beside the bar, never inside it.
  function progress(done, total, label) {
    const share = Math.min(100, done / total * 100);
    return `<span class="progress${done >= total ? ' done' : ''}">${label ? `<span>${esc(label)}</span>` : ''}
      <span class="bar" role="progressbar" aria-label="${esc(label)}" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}"><i style="width:${share}%"></i></span>
      <span class="num"><b>${done}</b> / ${total}</span></span>`;
  }

  const money = (v, { whole } = {}) => {
    if (v == null) return '—';
    const digits = whole && v >= 100 ? 0 : 2;
    return '$' + Number(v).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  };

  // ── Cards: mana cost, set mark, frame and the hover peek.
  // Mana font, as the site's renderMana does: {U/B} → ms-ub, {2} → ms-2, {T} → ms-tap.
  const symbolClass = s => `ms-${({ t: 'tap', q: 'untap' })[s.toLowerCase()] || s.toLowerCase().replace(/\//g, '')}`;
  function cost(manaCost) {
    const syms = [...String(manaCost || '').split('//')[0].matchAll(/\{([^}]+)\}/g)].map(m => m[1]);
    return `<span class="cost" aria-label="${esc(manaCost)}">${syms.map(s =>
      `<i class="ms ${esc(symbolClass(s))} ms-cost ms-shadow"></i>`).join('')}</span>`;
  }

  // Keyrune has no glyph for these sets; each borrows its parent's.
  const KEYRUNE_FALLBACKS = { tsb: 'tsp', pspm: 'spm', cst: 'csp' };
  const keyrune = code => {
    const lc = String(code).toLowerCase();
    return KEYRUNE_FALLBACKS[lc] || lc;
  };

  // Keyrune set symbol coloured by rarity, then set code and collector number.
  const setmark = c => `<span class="setmark r-${esc(c.rarity)}" title="${esc(c.rarity)}"><i class="ss ss-${esc(keyrune(c.set))} ss-fw"></i>${esc(c.set)} ${esc(c.cn)}</span>`;

  // ── A card's finish, drawn over its image (.foil-fx and .etched-fx in components.css). ──
  // The finish copies share; mixed ones, or none, are drawn plain.
  const sharedFinish = copies => (new Set(copies.map(c => c.finish)).size === 1 ? copies[0].finish : 'nonfoil');
  // A row's: owned is false for a card you don't have, or [{finish, qty}] where a row is a printing
  // in every finish; mixed says a row's copies don't all have its finish.
  const finishOf = c => (Array.isArray(c.owned) ? sharedFinish(c.owned.filter(o => o.qty > 0))
    : c.owned === false || c.mixed ? 'nonfoil' : c.finish);
  const finishClass = finish => ({ foil: 'foil-fx', etched: 'etched-fx' })[finish] ?? '';
  // An image outside a frame, under its finish.
  const finished = (img, finish) => (finishClass(finish) ? `<span class="fx ${finishClass(finish)}">${img}</span>` : img);

  // The card frame: rarity edge on top, set edge below (offset when the card isn't from
  // the set being browsed).
  function frame(c, { browsing, finish = finishOf(c) } = {}) {
    const cls = ['frame', `fr-${esc(c.rarity)}`];
    if (finishClass(finish)) cls.push(finishClass(finish));
    if (browsing && String(c.set).toLowerCase() !== browsing.toLowerCase()) cls.push('offset');
    if (c.turned) cls.push('turned');
    return `<span class="${cls.join(' ')}"><img loading="lazy" src="${esc(c.image ?? c.image_uri)}" alt="${esc(c.name)}"></span>`;
  }

  // How many of a card, over its art: a grid tile's and a list row's. One is not counted.
  // `of`: how many are wanted, given when there are more than that: 3/2.
  const count = (n, cls = '', of) => n > 1 ? `<span class="badge q${cls && ' ' + cls}">${of ? `${n}/${of}` : `${n}×`}</span>` : '';

  // ── The hover peek: a pointer that can hover sees the card under it, beside it. A card row
  // says which card it is with peek.attr(c), so every page that draws the shared rows has it.
  // peek(root, cards) adds the other [data-i] things of a root that don't already show their art.
  const hovers = matchMedia('(hover: hover) and (pointer: fine)');
  const peeked = new WeakMap();
  let pointer, shown;

  function peek(root, cards) { peeked.set(root, cards); }

  // A line that is not one card says peek: false; a card with no image says nothing either.
  peek.attr = c => {
    const image = c.image ?? c.image_uri;
    if (!image || c.peek === false) return '';
    return ` data-peek="${esc(JSON.stringify({ name: c.name, rarity: c.rarity, image, finish: finishOf(c) }))}"`;
  };

  function peekedAt(target) {
    const row = target?.closest('[data-peek]');
    if (row) return frame(JSON.parse(row.dataset.peek));
    const over = target?.closest('[data-i]:not(.tile, .art)');
    let root = over;
    while (root && !peeked.has(root)) root = root.parentElement;
    return root ? frame(peeked.get(root)[over.dataset.i]) : null;
  }

  const unpeek = () => { shown?.remove(); shown = null; };
  // Read from what is drawn under the pointer now, so a redrawn list never leaves the last card up.
  function drawPeek() {
    const card = pointer && hovers.matches ? peekedAt(document.elementFromPoint(pointer.x, pointer.y)) : null;
    if (!card) { unpeek(); return; }
    if (!shown) { shown = el('div', 'peek'); document.body.append(shown); }
    if (shown.card !== card) { shown.card = card; shown.innerHTML = card; }
    shown.style.left = (pointer.x + 24 + 244 > innerWidth ? pointer.x - 268 : pointer.x + 24) + 'px';
    shown.style.top = Math.max(8, Math.min(pointer.y - 40, innerHeight - 350)) + 'px';
  }
  // Gone until the pointer moves again.
  const forgetPointer = () => { pointer = null; unpeek(); };
  addEventListener('mousemove', e => { pointer = { x: e.clientX, y: e.clientY }; drawPeek(); });
  addEventListener('click', forgetPointer, true);
  document.documentElement.addEventListener('mouseleave', forgetPointer);
  // A list redrawn or scrolled under a pointer at rest moves no mouse.
  const redrawPeek = () => { if (pointer) drawPeek(); };
  addEventListener('scroll', redrawPeek, { capture: true, passive: true });
  new MutationObserver(redrawPeek).observe(document.documentElement, { childList: true, subtree: true, attributeFilter: ['hidden'] });

  const mount = () => document.querySelectorAll('.site').forEach(siteHeader);
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', mount);
  else mount();

  return { esc, freeWords, friendsWords, friendsBadge, TWO_FACED, turns, twoSpells, listName, listType, listCost, nameEnd, extraMark, cardName, menu, sheet, toast, review, reviewAssign, pageHeader, deckTitle, DECK_KIND, themeControl, stepper, progress, money, fetchJson, waiting, symbolClass, cost, keyrune, setmark, sharedFinish, finishOf, finished, frame, count, peek };
})();
