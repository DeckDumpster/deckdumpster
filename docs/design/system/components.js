// deckdumpster components — render helpers shared by the gallery and the templates.
// Each takes API-shaped data (search_cards rows) and returns markup using components.css classes.

const DD = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  const TYPE_ORDER = ['Creature', 'Planeswalker', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Battle', 'Land'];
  const typeOf = c => TYPE_ORDER.find(t => (c.type_line || '').split('—')[0].includes(t)) || 'Other';

  // Mana font, as the site's renderMana does: {U/B} → ms-ub, {2} → ms-2.
  function cost(manaCost) {
    const syms = [...String(manaCost || '').split('//')[0].matchAll(/\{([^}]+)\}/g)].map(m => m[1]);
    return `<span class="cost" aria-label="${esc(manaCost)}">${syms.map(s =>
      `<i class="ms ms-${esc(s.toLowerCase().replace(/\//g, ''))} ms-cost ms-shadow"></i>`).join('')}</span>`;
  }

  // Keyrune set symbol coloured by rarity, then set code and collector number.
  const setmark = c => `<span class="setmark r-${esc(c.rarity)}" title="${esc(c.rarity)}"><i class="ss ss-${esc(String(c.set).toLowerCase())} ss-fw"></i>${esc(c.set)} ${esc(c.cn)}</span>`;

  // The card frame: rarity edge on top, set edge below (offset when the card isn't from the set being browsed).
  function frame(c, { browsing = DD.browsing, small } = {}) {
    const cls = ['frame', `fr-${c.rarity}`];
    if (c.foil ? c.foil === c.qty : c.finish === 'foil') cls.push('foil');
    if (browsing && String(c.set).toLowerCase() !== browsing.toLowerCase()) cls.push('offset');
    if (small) cls.push('frame-sm');
    return `<span class="${cls.join(' ')}"><img loading="lazy" src="${esc(c.image)}" alt="${esc(c.name)}"></span>`;
  }
  // Printing treatments as the collection listing writes them: two-letter shorthands, the full name on hover.
  const TREATMENTS = [
    [c => c.border_color === 'borderless', 'BL', 'Borderless'],
    [c => fe(c).includes('showcase'), 'SC', 'Showcase frame'],
    [c => fe(c).includes('extendedart'), 'EA', 'Extended art'],
    [c => c.full_art && c.border_color !== 'borderless', 'FA', 'Full art'],
    [c => fe(c).includes('inverted'), 'IN', 'Inverted frame'],
    [c => c.promo, 'P', 'Promo']];
  const fe = c => Array.isArray(c.frame_effects) ? c.frame_effects : JSON.parse(c.frame_effects || '[]');
  const treatments = c => TREATMENTS.filter(([t]) => t(c)).map(([, s, l]) => `<span class="tag" title="${l}">${s}</span>`).join('');
  const price = v => v == null ? '<span class="muted">—</span>' : '$' + Number(v).toFixed(2);
  const shortName = n => String(n).split(' // ')[0];

  // search_cards returns one row per printing × finish × condition × status; a card list shows one line per printing.
  function merge(rows) {
    const by = new Map();
    for (const r of rows) {
      const k = `${r.name}|${r.set}|${r.cn}`;
      const m = by.get(k) || { ...r, qty: 0, foil: 0, ordered: 0 };
      m.qty += r.qty;
      if (r.finish === 'foil') m.foil += r.qty;
      if (r.status === 'ordered') m.ordered += r.qty;
      by.set(k, m);
    }
    return [...by.values()].map(m => ({ ...m, status: m.ordered === m.qty ? 'ordered' : 'owned' }));
  }

  function flags(c) {
    const out = [];
    if (c.ordered) out.push(`<span class="badge badge-accent">${c.ordered === c.qty ? 'ordered' : c.ordered + ' ordered'}</span>`);
    if (c.foil) out.push(`<span class="badge">${c.foil === c.qty ? 'foil' : c.foil + ' foil'}</span>`);
    return out.join('');
  }

  // A page may pass its own status chip (c.chip) and dim rule (c.dim), e.g. a cube line that is on order.
  function row(c, i) {
    const dim = c.dim ?? c.status === 'ordered';
    return `<div class="row${dim ? ' is-ordered' : ''}" role="row" tabindex="0" data-i="${i}">
      <span class="qty num">${c.qty}×</span>
      <span class="name"><span>${esc(shortName(c.name))}</span>${c.chip ?? flags(c)}</span>
      ${cost(c.mana_cost)}
      ${setmark(c)}
      <span class="price num">${price(c.price)}</span></div>`;
  }

  function groups(cards) {
    const by = {};
    cards.forEach((c, i) => (by[typeOf(c)] ||= []).push([c, i]));
    return [...TYPE_ORDER, 'Other'].filter(t => by[t]).map(t => {
      const list = by[t].sort((a, b) => (a[0].cmc - b[0].cmc) || a[0].name.localeCompare(b[0].name));
      const n = list.reduce((s, [c]) => s + c.qty, 0);
      return { type: t, n, list };
    });
  }

  function list(cards) {
    return `<div class="cardlist">${groups(cards).map(g => `<section class="group">
      <h2>${g.type === 'Sorcery' ? 'Sorceries' : g.type + 's'}<span class="num">${g.n}</span></h2>
      <div class="rows" role="grid">${g.list.map(([c, i]) => row(c, i)).join('')}</div></section>`).join('')}</div>`;
  }

  function tiles(cards) {
    return `<div class="tiles">${cards.map((c, i) => `<div class="tile${c.status === 'ordered' ? ' is-ordered' : ''}" tabindex="0" data-i="${i}">
      ${frame(c)}${c.qty > 1 ? `<span class="badge q">${c.qty}×</span>` : ''}</div>`).join('')}</div>`;
  }

  function table(cards) {
    return `<table class="table"><thead><tr><th class="r">Qty</th><th>Name</th><th>Cost</th><th>Type</th><th>Set</th><th>Status</th><th class="r">Price</th></tr></thead><tbody>${
      cards.map((c, i) => `<tr data-i="${i}"><td class="r num">${c.qty}</td><td class="fill">${esc(c.name)}</td><td>${cost(c.mana_cost)}</td>
        <td class="muted">${esc(typeOf(c))}</td><td>${setmark(c)}</td>
        <td>${c.status === 'ordered' ? '<span class="badge badge-accent">ordered</span>' : '<span class="badge badge-ok">owned</span>'}</td>
        <td class="r num">${price(c.price)}</td></tr>`).join('')}</tbody></table>`;
  }

  function detail(c) {
    return `<div class="carddetail">${frame(c)}<div>
      <h2>${esc(c.name)}</h2><div>${cost(c.mana_cost)}</div>
      <div class="muted">${esc(c.type_line)}${c.power != null ? ` · ${esc(c.power)}/${esc(c.toughness)}` : ''}</div>
      <p class="oracle">${esc(c.oracle)}</p>
      <div>${setmark(c)} · <span class="num">${price(c.price)}</span></div>
      <div style="margin-top:var(--space-2)">${c.qty}× ${c.status === 'ordered' ? '<span class="badge badge-accent">ordered</span>' : '<span class="badge badge-ok">owned</span>'}</div>
    </div></div>`;
  }

  // Hover peek on a fine pointer; a tap opens the detail sheet everywhere.
  function wire(root, cards, sheet, detailFn = detail) {
    const fine = matchMedia('(pointer: fine)').matches;
    let peek;
    root.addEventListener('mousemove', e => {
      if (!fine) return;
      const el = e.target.closest('[data-i]');
      if (!el || el.classList.contains('tile')) { peek?.remove(); peek = null; return; }
      const c = cards[el.dataset.i];
      if (!peek) { peek = document.createElement('div'); peek.className = 'peek'; document.body.append(peek); }
      if (peek.dataset.i !== el.dataset.i) { peek.dataset.i = el.dataset.i; peek.innerHTML = frame(c); }
      const x = e.clientX + 24 + 244 > innerWidth ? e.clientX - 268 : e.clientX + 24;
      peek.style.left = x + 'px'; peek.style.top = Math.min(e.clientY - 40, innerHeight - 350) + 'px';
    });
    root.addEventListener('mouseleave', () => { peek?.remove(); peek = null; });
    root.addEventListener('click', e => {
      const el = e.target.closest('[data-i]');
      if (el) { peek?.remove(); peek = null; openSheet(sheet, detailFn(cards[el.dataset.i])); }
    });
  }

  function openSheet(scrim, html) {
    scrim.querySelector('.body').innerHTML = html;
    scrim.hidden = false;
    scrim.querySelector('.sheet').focus();
  }
  function sheetHost() {
    const s = document.createElement('div');
    s.className = 'scrim'; s.hidden = true;
    s.innerHTML = '<div class="sheet" role="dialog" aria-modal="true" tabindex="-1"><div class="grab"></div><div class="body"></div></div>';
    s.addEventListener('click', e => { if (e.target === s) s.hidden = true; });
    addEventListener('keydown', e => { if (e.key === 'Escape') s.hidden = true; });
    document.body.append(s);
    return s;
  }

  return { browsing: null, frame, treatments, esc, merge, flags, cost, setmark, price, row, list, tiles, table, detail, groups, typeOf, wire, openSheet, sheetHost };
})();
