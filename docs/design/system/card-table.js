/* card-table.js — the one table of cards, shared by every page that lists cards (collection, cube, and next deck, binder, box).
   A page passes its rows, the columns that are on (from the registry here plus any of its own), the sort, and optionally groups.
   One grid template serves the header and every row. On a tablet a column marked `under` leaves the table for a line under
   the name; on a phone a row is the thumbnail, the name with its lines, and the price. Depends on components.js (DD).

   A row has the search_cards shape, normalised: name, type_line, mana_cost, cmc, set (upper case), set_code (lower), set_name,
   cn, rarity, image_uri, tcg, ck, ck_url, qty, owned, and i (its index, for data-i). */
(function () {
  const esc = DD.esc;
  const money = v => v == null ? '' : '$' + Number(v).toFixed(2);
  const TYPE_WORDS = ['Creature', 'Instant', 'Sorcery', 'Enchantment', 'Artifact', 'Planeswalker', 'Land', 'Battle', 'Kindred', 'Token'];
  const sfUrl = c => `https://scryfall.com/card/${c.set_code}/${c.cn}`;
  const ckUrl = c => c.ck_url || `https://www.cardkingdom.com/catalog/search?search=header&filter%5Bname%5D=${encodeURIComponent(c.name.split(' // ')[0])}`;

  // Every value search_cards can name carries data-q: a click puts that term in the page's search.
  function typeCell(c) {
    return c.type_line.split(' // ').map(face => {
      const [main, sub = ''] = face.split(' — ');
      const primary = main.split(/\s+/).reverse().find(w => TYPE_WORDS.includes(w));
      const mainHtml = primary ? `<span data-q="t:${primary.toLowerCase()}">${esc(main)}</span>` : esc(main);
      const subHtml = sub ? sub.split(/\s+/).map(s => `<span data-q="t:${esc(s.toLowerCase())}">${esc(s)}</span>`).join(' ') : '';
      return `<span class="main" title="${esc(face)}">${mainHtml}</span>${subHtml ? `<span class="sub">${subHtml}</span>` : ''}`;
    }).join('');
  }
  // The name cell: the art crop, the name and its tags, and the lines that stand in for hidden columns.
  // o.tags(c) gives the tags; each column with `under` gives its line on a tablet; the type line shows on a phone.
  function nameCell(c, o) {
    const img = (c.image_uri || '').replace('/normal/', '/small/');
    // A list of things that are not cards (decks, cubes, binders) gives o.lead(c) in place of the art, and o.phoneLine(c) in place of the type line.
    // Compact rows (o.compact) carry no art: one short line a card.
    const lead = o.lead ? o.lead(c) : o.compact ? '' : `<span class="thumb"><img src="${esc(img)}" alt="" loading="lazy"></span>`;
    const faces = c.name.split(' // ').map(n => `<span class="face">${esc(n)}</span>`).join('');
    // A column that has nothing to say for a row adds no line.
    const unders = o.cols.filter(col => col.under).map(col => col.under(c, o)).filter(Boolean).map(h => `<span class="under u-tablet">${h}</span>`).join('');
    return `${lead}<span class="txt">
      <span class="line1"><span class="nm">${faces}</span>${o.tags ? o.tags(c) : ''}</span>
      <span class="under u-phone">${o.phoneLine ? o.phoneLine(c) : esc(c.type_line)}</span>${unders}</span>`;
  }

  // The columns every list has. w is the width in the grid; r: right-aligned; sort: the sort key when it isn't the column key.
  const COLUMNS = {
    qty: { label: 'Qty', w: '36px', r: true, cell: c => `<span class="num">${c.owned === false ? '—' : c.qty}</span>`, sort: 'qty' },
    name: { label: 'Card', w: 'minmax(0, 1.5fr)', fixed: true, cell: nameCell },
    type: { label: 'Type', w: 'minmax(0, 1fr)', cell: c => typeCell(c) },
    mana: { label: 'Cost', w: '96px', sort: 'cmc', cell: c => `<span data-q="mv=${c.cmc}">${DD.cost(c.mana_cost)}</span>` },
    set: { label: 'Set', w: '72px', cell: c => `<i class="ss ss-${esc(c.set_code)} ss-fw r-${esc(c.rarity)}" data-q="r:${esc(c.rarity[0])}" title="${esc(c.rarity)}"></i><span data-q="s:${esc(c.set_code)}">${esc(c.set)}</span>` },
    cn: { label: '#', w: '52px', cell: c => esc(String(c.cn).padStart(4, '0')) },
    price: { label: 'Price', w: '72px', r: true,
      cell: c => `<a href="${sfUrl(c)}" target="_blank" rel="noopener" title="TCGplayer market, on Scryfall">${money(c.tcg) || '—'}</a>${c.ck != null ? `<a class="ck" href="${ckUrl(c)}" target="_blank" rel="noopener" title="Card Kingdom buylist">CK ${money(c.ck)}</a>` : ''}<span class="u-set"><i class="ss ss-${esc(c.set_code)} r-${esc(c.rarity)}"></i> ${esc(c.set)} ${esc(c.cn)}</span>` },
    ck: { label: 'CK Buy $', w: '72px', r: true, cell: c => c.ck != null ? `<a class="num" href="${ckUrl(c)}" target="_blank" rel="noopener">${money(c.ck)}</a>` : '' },
    tcg: { label: 'TCG $', w: '64px', r: true, cell: c => c.tcg != null ? `<a class="num" href="${sfUrl(c)}" target="_blank" rel="noopener">${money(c.tcg)}</a>` : '' },
  };
  const SORTERS = {
    qty: c => c.qty, name: c => c.name, type: c => c.type_line, cmc: c => c.cmc, set: c => c.set, cn: c => [parseInt(c.cn, 10) || 0, c.cn],
    price: c => c.tcg ?? -1, tcg: c => c.tcg ?? -1, ck: c => c.ck ?? -1,
  };
  const cmp = (a, b) => Array.isArray(a) ? a[0] - b[0] || String(a[1]).localeCompare(String(b[1])) : typeof a === 'number' ? a - b : String(a).localeCompare(String(b));
  // Sort rows by a column's key, with the page's own sorters for its own columns; the name breaks ties.
  function sort(rows, key, dir, extra = {}) {
    const f = extra[key] || SORTERS[key] || (c => c[key] ?? '');
    return [...rows].sort((a, b) => (dir === 'asc' ? 1 : -1) * cmp(f(a), f(b)) || a.name.localeCompare(b.name));
  }
  // Column specs from keys: a key names a registry column, or a page column given in o.extra.
  const resolve = (keys, extra = {}) => keys.map(k => ({ key: k, ...(COLUMNS[k] || {}), ...(extra[k] || {}) }));
  const sortKey = col => col.sort || col.key;

  /* render(o): o.rows, or o.groups [{ id, name, n, rows }]; o.cols (from resolve); o.sort, o.dir; o.select and o.sel (a Set of i);
     o.phoneCol: the column a phone shows at the row's end in place of the price, with o.phoneEnd its width; o.compact: one line a row, no art;
     o.tags(c); o.rowClass(c); o.foot (html under the table). The header's buttons carry data-sort; checkboxes data-pick and data-selall. */
  function render(o) {
    const cols = o.cols, all = o.groups ? o.groups.flatMap(g => g.rows) : o.rows;
    const template = [...(o.select ? ['24px'] : []), ...cols.map(c => c.w)].join(' ');
    // A tablet drops the columns that go under the name (under) and those only a desktop has room for (wide).
    const tabletTemplate = [...(o.select ? ['24px'] : []), ...cols.filter(c => !c.under && !c.wide).map(c => c.w)].join(' ');
    const phoneTemplate = `${o.select ? '24px ' : ''}minmax(0, 1fr) ${o.phoneEnd || '72px'}`;
    const head = (o.select ? `<span class="c-sel"><input type="checkbox" aria-label="Select all" data-selall ${o.sel.size && o.sel.size === all.length ? 'checked' : ''}></span>` : '') +
      cols.map(c => {
        const k = sortKey(c), on = o.sort === k;
        return `<span class="c-${c.key}${c.r ? ' r' : ''}${c.under ? ' c-under' : ''}${c.wide ? ' c-wide' : ''}">${c.nosort ? c.label : `<button data-sort="${k}"${on ? ` aria-sort="${o.dir === 'asc' ? 'ascending' : 'descending'}"` : ''}>${c.label}${on ? `<span class="arrow">${o.dir === 'asc' ? '▲' : '▼'}</span>` : ''}</button>`}</span>`;
      }).join('');
    const row = c => `<div class="trow${o.sel?.has(c.i) ? ' sel' : ''}${o.rowClass ? ' ' + o.rowClass(c) : ''}" data-i="${c.i}" tabindex="0">${
      o.select ? `<span class="c-sel"><input type="checkbox" data-pick="${c.i}" ${o.sel.has(c.i) ? 'checked' : ''} aria-label="Select ${esc(c.name)}"></span>` : ''}${
      cols.map(col => `<span class="c-${col.key}${col.r ? ' r' : ''}${col.under ? ' c-under' : ''}${col.wide ? ' c-wide' : ''}${col.phone || col.key === o.phoneCol ? ' ph' : ''}">${col.cell(c, o)}</span>`).join('')}</div>`;
    const body = o.groups
      ? o.groups.map(g => `<div class="tgroup" id="g-${esc(g.id)}"><h2>${g.icon || ''}${esc(g.name)}<span class="num">${g.n ?? g.rows.length}</span>${g.end ? `<span class="end">${g.end}</span>` : ''}</h2></div>${g.rows.map(row).join('')}`).join('')
      : o.rows.map(row).join('');
    return `<div class="ctable${o.phoneCol ? ' pcol' : ''}${o.compact ? ' compact' : ''}" style="--cols:${template};--cols-tablet:${tabletTemplate};--cols-phone:${phoneTemplate}"><div class="chead">${head}</div>${body}${o.foot || ''}</div>`;
  }

  DD.ctable = { COLUMNS, SORTERS, resolve, sort, sortKey, render, typeCell, money, sfUrl, ckUrl };
})();
