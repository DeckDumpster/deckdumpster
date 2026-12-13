// The list of containers, one idiom for Decks, Cubes, Binders and a deck group's decks:
// tiles or table, one sort control, a value on every entry and the New button. A page
// says where an entry leads and what else it shows; needs shared.js and list-page.css.
//
// Rows carry `id`, `name`, `card_count`, `total_value` and `updated_at`. A column is
// {key, label, sort(row), cell(row), cls}; `before`, `mid` and `after` place a page's
// own columns around Cards and Value. Every column is also a sort field.
// A column that shows one of a row's fields as it is.
const fieldColumn = (key, label, field) => ({key, label, sort: r => r[field], cell: r => esc(r[field])});

function containerList({
  key, href, controls, onChange, newButton,
  cards = r => r.card_count,
  before = [], mid = [], after = [],
  nameExtra = () => '', meta = () => '', stats = () => '', tail = () => '', tileClass = '',
}) {
  const collator = new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'});
  const columns = [
    {key: 'name', label: 'Name', sort: r => r.name,
      cell: r => `<a href="${href(r)}">${esc(r.name)}</a>${nameExtra(r)}`},
    ...before,
    {key: 'cards', label: 'Cards', sort: cards, cell: cards},
    ...mid,
    {key: 'value', label: 'Value', sort: r => r.total_value, cell: r => formatPrice(r.total_value)},
    ...after,
    {key: 'changed', label: 'Last changed', sort: r => r.updated_at,
      cell: r => esc((r.updated_at || '').slice(0, 10)), cls: 'col-changed'},
  ];

  const viewKey = key + '-view';
  const sortKey = key + '-sort';
  let view = localStorage.getItem(viewKey) || 'grid';
  const sort = JSON.parse(localStorage.getItem(sortKey) || '{"col":"name","asc":true}');

  const icon = rects => `<svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">${rects}</svg>`;
  const square = (x, y) => `<rect x="${x}" y="${y}" width="6" height="6" rx="1"/>`;
  const bar = y => `<rect x="1" y="${y}" width="14" height="2" rx=".5"/>`;
  // A page's own controls come first, so the New button is last everywhere.
  controls.insertAdjacentHTML('beforeend', `
    <span class="sort-group">
      <select id="sort-col" aria-label="Sort by">${columns.map(c => `<option value="${c.key}">Sort: ${esc(c.label)}</option>`).join('')}</select>
      <button type="button" class="secondary" id="sort-dir"></button>
    </span>
    <div class="view-toggle-group">
      <button type="button" class="secondary" id="view-grid-btn" title="Card view">${icon(square(1, 1) + square(9, 1) + square(1, 9) + square(9, 9))}</button>
      <button type="button" class="secondary" id="view-table-btn" title="Table view">${icon(bar(2) + bar(7) + bar(12))}</button>
    </div>
    <button type="button" id="${newButton.id}">${esc(newButton.label)}</button>`);
  const byId = id => controls.querySelector('#' + id);
  byId(newButton.id).addEventListener('click', newButton.onClick);

  function showState() {
    byId('sort-col').value = sort.col;
    const dir = byId('sort-dir');
    dir.textContent = sort.asc ? '▲' : '▼';
    dir.title = sort.asc ? 'Ascending' : 'Descending';
    byId('view-grid-btn').classList.toggle('active', view === 'grid');
    byId('view-table-btn').classList.toggle('active', view === 'table');
  }

  function changed() {
    localStorage.setItem(viewKey, view);
    localStorage.setItem(sortKey, JSON.stringify(sort));
    showState();
    onChange();
  }

  function setSort(col, asc) {
    sort.col = col;
    sort.asc = asc;
    changed();
  }

  byId('sort-col').addEventListener('change', e => setSort(e.target.value, true));
  byId('sort-dir').addEventListener('click', () => setSort(sort.col, !sort.asc));
  byId('view-grid-btn').addEventListener('click', () => { view = 'grid'; changed(); });
  byId('view-table-btn').addEventListener('click', () => { view = 'table'; changed(); });
  document.addEventListener('click', e => {
    const th = e.target.closest('.deck-table th[data-col]');
    if (th) setSort(th.dataset.col, sort.col === th.dataset.col ? !sort.asc : true);
  });
  showState();

  function sorted(rows) {
    const column = columns.find(c => c.key === sort.col);
    const compare = (a, b) => {
      const va = column.sort(a) ?? '';
      const vb = column.sort(b) ?? '';
      const by = typeof va === 'number' && typeof vb === 'number'
        ? va - vb : collator.compare(String(va), String(vb));
      return (by || collator.compare(a.name, b.name) || a.id - b.id) * (sort.asc ? 1 : -1);
    };
    return [...rows].sort(compare);
  }

  const tile = r => `<div class="deck-card ${tileClass}">
      <h3><a href="${href(r)}">${esc(r.name)}</a></h3>
      <div class="meta">${meta(r)}</div>
      <div class="stats"><span><b>${cards(r)}</b> cards</span>${stats(r)}<span><b>${formatPrice(r.total_value)}</b></span>${tail(r)}</div>
      <div class="deck-links"><a href="${href(r)}">View</a></div>
    </div>`;

  const table = rows => `<table class="deck-table"><thead><tr>${columns.map(c =>
      `<th data-col="${c.key}" class="${c.cls || ''}">${esc(c.label)}${c.key === sort.col
        ? `<span class="sort-arrow">${sort.asc ? '▲' : '▼'}</span>` : ''}</th>`).join('')
    }</tr></thead><tbody>${rows.map(r => `<tr>${columns.map(c =>
      `<td class="${c.cls || ''}">${c.cell(r)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;

  return {
    // The rows, sorted, as tiles or as a table.
    html: rows => view === 'table' ? table(sorted(rows))
      : `<div class="deck-grid">${sorted(rows).map(tile).join('')}</div>`,
    get sort() { return {...sort}; },
    get view() { return view; },
  };
}
