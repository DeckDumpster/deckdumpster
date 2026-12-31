/* The one table of cards, shared by every page that lists cards. Load components.js first.
   A page passes its rows, the columns that are on (from the registry here plus any of its own),
   the sort, and optionally groups. One grid template serves the header and every row. On a tablet
   a column with `under` leaves the table for a line under the name; on a phone a row is the
   thumbnail, the name with its lines, and one value at the end.

   A row has the search_cards shape, normalised: i (its index, for data-i), name, type_line, layout,
   mana_cost, cmc, set (upper case), set_code (lower), cn, rarity, image_uri, tcg, ck, ck_url,
   qty, owned. A qty above one is drawn over the row's art, as the grid draws it (not on a row
   with owned: false or basicsRow). A row with friends: [{name, count, free}] is labelled with
   them; one with noPick gets no checkbox. A row with an image shows its card under a hovering pointer; peek: false on a row
   that is not one card.

   DD.ctable.mount(host, options) draws the table into host and sorts it when a header is
   clicked; options are render's, plus sorters (by sort key, for the page's own columns) and
   onSort(key, dir). A [data-q] element carries a search term, for the page to act on. */
(function () {
  const esc = DD.esc;
  const TYPE_WORDS = ['Creature', 'Instant', 'Sorcery', 'Enchantment', 'Artifact', 'Planeswalker', 'Land', 'Battle', 'Kindred', 'Token'];
  const sfUrl = c => `https://scryfall.com/card/${encodeURIComponent(c.set_code)}/${encodeURIComponent(c.cn)}`;
  const ckUrl = c => c.ck_url || `https://www.cardkingdom.com/catalog/search?search=header&filter%5Bname%5D=${encodeURIComponent(c.name.split(' // ')[0])}`;
  const priceLink = (url, value, cls, label = '') => `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener">${label}${DD.money(value)}</a>`;

  function typeCell(c) {
    return DD.listType(c).split(' // ').map(face => {
      const [main, sub = ''] = face.split(' — ');
      const primary = main.split(/\s+/).reverse().find(w => TYPE_WORDS.includes(w));
      const mainHtml = primary ? `<span data-q="t:${primary.toLowerCase()}">${esc(main)}</span>` : esc(main);
      const subHtml = sub ? sub.split(/\s+/).map(s => `<span data-q="t:${esc(s.toLowerCase())}">${esc(s)}</span>`).join(' ') : '';
      return `<span class="main" title="${esc(face)}">${mainHtml}</span>${subHtml ? `<span class="sub">${subHtml}</span>` : ''}`;
    }).join('');
  }

  // The name cell: the art crop, the name and its tags, and the lines that stand in for hidden
  // columns, and the count of a row of more than one. o.tags(c) gives the tags; each column with `under` gives its line on a tablet; the
  // type line shows on a phone. A list of things that are not cards gives o.lead(c) in place of
  // the art and o.phoneLine(c) in place of the type line. Compact rows (o.compact) carry no art.
  function nameCell(c, o) {
    const img = (c.image_uri || '').replace('/normal/', '/small/');
    // Beside a quantity column the badge is the phone's, which drops that column; with no art
    // (compact) it follows the name.
    const phoneOnly = o.cols.some(col => col.key === 'qty' || col.key === 'step') ? 'q-phone' : '';
    const count = o.lead || o.noCount || c.owned === false || c.basicsRow ? '' : c.over ? DD.count(c.over, phoneOnly, c.qty) : DD.count(c.qty, phoneOnly);
    const lead = o.lead ? o.lead(c) : o.compact ? '' : `<span class="thumb">${DD.finished(`<img src="${esc(img)}" alt="" loading="lazy">`, DD.finishOf(c))}${count}</span>`;
    const faces = DD.listName(c).split(' // ').map(n => `<span class="face">${esc(n)}</span>`).join('');
    // A column that has nothing to say for a row adds no line.
    const unders = o.cols.filter(col => col.under).map(col => col.under(c, o)).filter(Boolean).map(h => `<span class="under u-tablet">${h}</span>`).join('');
    const name = o.href ? `<a class="nm" href="${esc(o.href(c))}">${faces}</a>` : `<span class="nm">${faces}</span>`;
    const note = o.note?.(c);
    // A compact row has no second line, so its label is beside the name at every width.
    const friends = c.friends ? DD.friendsBadge(c.friends) : '';
    return `${lead}<span class="txt">
      <span class="line1">${name}${DD.nameEnd(c)}${o.compact ? count : ''}${o.tags ? o.tags(c) : ''}${friends ? `<span class="fr${o.compact ? '' : ' fr-wide'}">${friends}</span>` : ''}${note && o.compact ? `<span class="note">${esc(note)}</span>` : ''}</span>
      <span class="under u-phone">${friends && !o.compact ? friends + ' ' : ''}${o.phoneLine ? o.phoneLine(c) : esc(DD.listType(c))}</span>${unders}${note && !o.compact ? `<span class="under note">${esc(note)}</span>` : ''}</span>`;
  }

  // The columns every list has. w is the width in the grid; r: right-aligned; sort: the sort key
  // when it isn't the column key.
  const COLUMNS = {
    qty: { label: 'Qty', w: '36px', r: true, cell: c => `<span class="num">${c.owned === false ? '—' : c.qty}</span>` },
    name: { label: 'Card', w: 'minmax(0, 1fr)', cell: nameCell },
    type: { label: 'Type', w: 'minmax(0, 1fr)', fit: true, cell: c => typeCell(c) },
    mana: { label: 'Cost', w: '96px', sort: 'cmc', cell: c => `<span data-q="mv=${esc(c.cmc)}">${DD.cost(DD.listCost(c))}</span>` },
    set: { label: 'Set', w: '72px', cell: c => `<i class="ss ss-${esc(DD.keyrune(c.set_code))} ss-fw r-${esc(c.rarity)}" data-q="r:${esc((c.rarity || '').slice(0, 1))}" title="${esc(c.rarity)}"></i><span data-q="s:${esc(c.set_code)}">${esc(c.set)}</span>` },
    // A number too long for the column is cut with an ellipsis; the title says it whole.
    cn: { label: '#', w: '52px', cell: c => {
      const n = esc(String(c.cn).padStart(4, '0'));
      return `<span title="${n}">${n}</span>`;
    } },
    price: { label: 'Price', w: '72px', r: true,
      // c.ckOnly: Card Kingdom is the one price source in use, so its price is the row's.
      cell: c => `${c.ckOnly
        ? `<a href="${esc(ckUrl(c))}" target="_blank" rel="noopener" title="Card Kingdom">${DD.money(c.ck)}</a>`
        : `<a href="${esc(sfUrl(c))}" target="_blank" rel="noopener" title="TCGplayer market, on Scryfall">${DD.money(c.tcg)}</a>${c.ck != null ? priceLink(ckUrl(c), c.ck, 'ck', 'CK ') : ''}`}<span class="u-set"><i class="ss ss-${esc(DD.keyrune(c.set_code))} r-${esc(c.rarity)}"></i><span class="sc">${esc(c.set)}</span><span class="cn">${esc(c.cn)}</span></span>` },
    ck: { label: 'CK Buy $', w: '80px', r: true, cell: c => c.ck != null ? priceLink(ckUrl(c), c.ck, 'num') : '' },
    tcg: { label: 'TCG $', w: '80px', r: true, cell: c => c.tcg != null ? priceLink(sfUrl(c), c.tcg, 'num') : '' },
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
  // Column specs from keys: a key names a registry column, or a page column given in extra.
  const resolve = (keys, extra = {}) => keys.map(k => ({ key: k, ...(COLUMNS[k] || {}), ...(extra[k] || {}) }));
  const sortKey = col => col.sort || col.key;

  /* measure(rows, cols, o): the width in px of each column marked `fit`, as the 95th percentile of
     its cells' natural widths over rows (about one in twenty truncates; a short list truncates none). Give it the whole list, not the
     rows a search leaves, so the widths hold still as the search changes. Pass the result to
     render as o.fit; with no rows it is empty and the column keeps its own w. */
  function measure(rows, cols, o = {}) {
    const out = {};
    if (!rows.length) return out;
    const box = document.createElement('div');
    box.className = 'ctable';
    box.style.cssText = 'position:absolute;visibility:hidden;left:-9999px;top:0;padding:0';
    for (const col of cols.filter(c => c.fit)) {
      box.innerHTML = rows.map(c => `<span class="c-${col.key}" style="width:max-content">${col.cell(c, { ...o, cols })}</span>`).join('');
      document.body.append(box);
      // A cell that is a plain inline span takes the width as a block; a grid or flex cell keeps its own display.
      for (const n of box.children) if (getComputedStyle(n).display === 'inline') n.style.display = 'block';
      const need = [...box.children].map(n => n.getBoundingClientRect().width).sort((a, b) => a - b);
      box.remove();
      out[col.key] = Math.ceil(need[Math.ceil((need.length - 1) * 0.95)] + 1) + 'px';
    }
    return out;
  }

  /* render(o): o.rows, or o.groups [{ id, name, icon, n, end, rows }]; o.cols (from resolve);
     o.sort, o.dir; o.fit (from measure); o.select and o.sel (a Set of i); o.phoneCol: the column a phone shows at the
     row's end in place of the price, with o.phoneEnd its width; o.compact: one line a row, no art;
     o.tags(c); o.note(c): a line of text under the name; o.noCount: no count badge on the art (the page shows it elsewhere); o.href(c): the page the name links to; o.rowClass(c); o.foot (html under the table). The header's buttons carry
     data-sort; checkboxes data-pick and data-selall. */
  function render(o) {
    const cols = o.cols, all = o.groups ? o.groups.flatMap(g => g.rows) : o.rows;
    const lead = o.select ? ['24px'] : [];
    const width = c => o.fit?.[c.key] || c.w;
    const template = [...lead, ...cols.map(width)].join(' ');
    // A tablet drops the columns that go under the name (under) and those only a desktop has room for (wide).
    const tabletTemplate = [...lead, ...cols.filter(c => !c.under && !c.wide).map(width)].join(' ');
    const phoneTemplate = `${o.select ? '24px ' : ''}minmax(0, 1fr) ${o.phoneEnd || '72px'}`;
    const classes = c => `c-${c.key}${c.r ? ' r' : ''}${c.under ? ' c-under' : ''}${c.wide ? ' c-wide' : ''}`;
    const head = (o.select ? `<span class="c-sel"><input type="checkbox" aria-label="Select all" data-selall ${o.sel.size && o.sel.size === all.length ? 'checked' : ''}></span>` : '') +
      cols.map(c => {
        const k = sortKey(c), on = o.sort === k;
        return `<span class="${classes(c)}">${c.nosort ? c.label : `<button type="button" data-sort="${k}"${on ? ` aria-sort="${o.dir === 'asc' ? 'ascending' : 'descending'}"` : ''}>${c.label}${on ? `<span class="arrow">${o.dir === 'asc' ? '▲' : '▼'}</span>` : ''}</button>`}</span>`;
      }).join('');
    const row = c => `<div class="trow${o.sel?.has(c.i) ? ' sel' : ''}${o.rowClass ? ' ' + o.rowClass(c) : ''}" data-i="${c.i}"${DD.peek.attr(c)} tabindex="0">${
      o.select ? `<span class="c-sel">${c.noPick ? '' : `<input type="checkbox" data-pick="${c.i}" ${o.sel.has(c.i) ? 'checked' : ''} aria-label="Select ${esc(c.name)}">`}</span>` : ''}${
      cols.map(col => `<span class="${classes(col)}${col.phone || col.key === o.phoneCol ? ' ph' : ''}">${col.cell(c, o)}</span>`).join('')}</div>`;
    const body = o.groups
      ? o.groups.map(g => `<div class="tgroup" id="g-${esc(g.id)}"><h2>${g.icon || ''}${esc(g.name)}<span class="num">${g.n ?? g.rows.length}</span>${g.end ? `<span class="end">${g.end}</span>` : ''}</h2></div>${g.rows.map(row).join('')}`).join('')
      : o.rows.map(row).join('');
    return `<div class="ctable${o.phoneCol ? ' pcol' : ''}${o.compact ? ' compact' : ''}" style="--cols:${template};--cols-tablet:${tabletTemplate};--cols-phone:${phoneTemplate}"><div class="chead">${head}</div>${body}${o.foot || ''}</div>`;
  }

  function mount(host, options) {
    const o = { ...options };
    const draw = () => {
      const sorted = rows => sort(rows, o.sort, o.dir, o.sorters);
      host.innerHTML = render(o.groups ? { ...o, groups: o.groups.map(g => ({ ...g, rows: sorted(g.rows) })) } : { ...o, rows: sorted(o.rows) });
    };
    host.addEventListener('click', e => {
      const head = e.target.closest('.chead [data-sort]');
      if (!head) return;
      const key = head.dataset.sort;
      o.dir = o.sort === key && o.dir === 'asc' ? 'desc' : 'asc';
      o.sort = key;
      draw();
      host.querySelector(`[data-sort="${key}"]`).focus();
      o.onSort?.(o.sort, o.dir);
    });
    draw();
  }

  DD.ctable = { COLUMNS, SORTERS, resolve, sort, sortKey, measure, render, mount, typeCell, sfUrl, ckUrl };
})();
