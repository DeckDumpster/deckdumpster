// Card page price chart: draw only the series for the finishes the user owns of the printing
// in view, with an "All prices" toggle beside the range buttons. A printing the user owns no
// copy of shows every series, as today. Paste into the console on /card/:set/:cn.
// Owned finishes are read from the page's copy rows (✦ marks a foil or etched copy), or from
// window.MOCK_FINISHES (e.g. ['nonfoil']). Etched has no series of its own; it reads the foil one.
(async () => {
  const SERIES = [['tcgplayer_normal', 'TCGplayer market', 'TCG', 1], ['cardkingdom_buylist_normal', 'Card Kingdom buys at', 'CK buys', 2],
    ['tcgplayer_foil', 'TCGplayer market, foil', 'TCG foil', 3], ['cardkingdom_buylist_foil', 'Card Kingdom buys foil at', 'CK foil', 4]];
  const KEY = { nonfoil: '_normal', foil: '_foil', etched: '_foil' };
  const [set, cn] = location.pathname.split('/').slice(2, 4);
  const raw = await (await fetch(`/api/price-history/${set}/${cn}`)).json();
  const H = Object.fromEntries(Object.entries(raw).map(([k, pts]) => [k, pts.map(x => [x.date, x.price])]));
  const rows = [...document.querySelectorAll('.copyrow')];
  const owned = window.MOCK_FINISHES || [...new Set(rows.map(r => r.querySelector('.cond i') ? 'foil' : 'nonfoil'))];
  const mine = SERIES.filter(([k]) => owned.some(f => k.endsWith(KEY[f])));
  const hidden = SERIES.filter(([k]) => H[k]?.length).length - mine.filter(([k]) => H[k]?.length).length;
  const state = { range: 'All', all: !owned.length };
  const box = document.getElementById('pricebox'), seg = document.getElementById('range');
  // the page's own range handler redraws with every series; take its place for the mock
  const segCopy = seg.cloneNode(false); seg.replaceWith(segCopy);
  let toggle = document.getElementById('allprices');
  if (!toggle && owned.length && hidden > 0) {
    toggle = document.createElement('div'); toggle.className = 'seg'; toggle.id = 'allprices';
    toggle.setAttribute('role', 'group'); toggle.setAttribute('aria-label', 'Prices shown');
    segCopy.before(toggle); toggle.style.marginRight = 'var(--space-2)';
  }
  const draw = () => {
    if (toggle) toggle.innerHTML = `<button type="button" aria-pressed="${!state.all}">Mine</button><button type="button" aria-pressed="${state.all}">All prices</button>`;
    DD.card.priceHistory(box, segCopy, H, state, { series: state.all ? SERIES : mine });
  };
  segCopy.addEventListener('click', e => { const b = e.target.closest('button[data-r]'); if (b) { state.range = b.dataset.r; draw(); } });
  toggle?.addEventListener('click', e => { const b = e.target.closest('button'); if (b) { state.all = b.textContent === 'All prices'; draw(); } });
  draw();
  return { owned, shown: (state.all ? SERIES : mine).map(s => s[0]) };
})();
