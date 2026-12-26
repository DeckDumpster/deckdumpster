// Compact view: a decklist. Every card one short line (count, name, cost) flowing down as many
// columns as fit, under group headings, so a whole deck or cube reads on about one screen.
// Load components.js first.
//
//   DD.cols.row(c, { cls, title, qty, extra })  one line; c needs i, qty, name, layout, mana_cost; extra: copies past its number
//   DD.cols.render(sections, row)            sections: [{ id, name, n, icon, subs: [{ name, icon, rows }] } or { …, rows }]
//                                            (a section with no name has no heading)
//   DD.cols.measure(rowsHtml)                the column width the rows need, at the 95th percentile (one name in twenty truncates)
//   DD.cols.layout(el, host, colw)           columns as many as fit, never so many a short list spreads to a few rows each
(function () {
  const esc = DD.esc, FIT = 0.95, MIN_ROWS_PER_COL = 12;

  function row(c, o = {}) {
    return `<div class="crow${o.cls ? ' ' + o.cls : ''}" data-i="${c.i}"${DD.peek.attr(c)} tabindex="0" title="${esc(o.title || c.name)}">
      <span class="qty num">${o.qty ?? c.qty}</span>${o.extra ? `<span class="line1"><span class="nm">${esc(DD.listName(c))}</span>${DD.nameEnd(c)}${DD.extraMark(o.extra)}</span>` : DD.cardName(c)}${DD.cost(DD.listCost(c))}</div>`;
  }

  function render(sections, rowFn) {
    return `<div class="colcards">${sections.map(g => `<section class="cgroup">${g.name ? `<h2 id="g-${esc(g.id)}">${g.icon || ''}${esc(g.name)}<span class="num">${g.n ?? g.rows.length}</span></h2>` : ''}
      ${g.subs ? g.subs.map(s => `<h3>${s.icon || ''}${esc(s.name)} · ${s.n ?? s.rows.length}</h3>${s.rows.map(rowFn).join('')}`).join('') : g.rows.map(rowFn).join('')}</section>`).join('')}</div>`;
  }

  function measure(rowsHtml) {
    const box = document.createElement('div');
    box.className = 'colcards';
    box.style.cssText = 'position:absolute;visibility:hidden;left:-9999px;column-width:auto;column-count:1;width:auto';
    box.innerHTML = rowsHtml;
    document.body.append(box);
    const need = [...box.querySelectorAll('.crow')].map(r => {
      const cs = getComputedStyle(r), gap = parseFloat(cs.columnGap) || 0;
      const marks = [...r.querySelectorAll('.dfc, .xtra')];
      return marks.reduce((w, m) => w + m.offsetWidth + parseFloat(getComputedStyle(m.parentNode).columnGap), 0) + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + r.querySelector('.qty').offsetWidth + r.querySelector('.nm').scrollWidth + (r.querySelector('.cost')?.offsetWidth || 0) + 2 * gap + 1;
    }).sort((a, b) => a - b);
    box.remove();
    return need.length ? Math.ceil(need[Math.floor((need.length - 1) * FIT)]) : 200;
  }

  function layout(el, host, colw) {
    if (!el) return 1;
    const cs = getComputedStyle(el), gap = parseFloat(cs.columnGap) || 24;
    const pad = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
    const fit = Math.max(1, Math.floor((host.clientWidth - pad + gap) / (colw + gap)));
    const rows = el.querySelectorAll('.crow').length + el.querySelectorAll('h2, h3').length;
    const cols = Math.max(1, Math.min(fit, Math.ceil(rows / MIN_ROWS_PER_COL)));
    el.style.setProperty('--colw', colw + 'px');
    el.style.setProperty('--cols', cols);
    // A long list stretches its columns to fill the width; a short one stops at a quarter past the
    // measured width, so a six-card filter doesn't become one very wide column.
    el.style.maxWidth = cols < fit ? Math.round(cols * (colw * 1.25 + gap) - gap + pad) + 'px' : '';
    return cols;
  }

  DD.cols = { row, render, measure, layout };
})();
