// Paste into the console on /decks. Redraws each folder heading (a cube's packs, a deck group)
// as a folder row in the decks' columns, under a "Cubes and groups" heading, and indents an
// open folder's decks. Loads folders.css. The chevron uses the page's own fold button, so
// opening and closing work as they do today; run the script again after each.
(async () => {
  const REF = window.MOCK_REF || 'design/cube-tweaks';
  if (!document.getElementById('mock-folders')) {
    const css = await (await fetch(`https://raw.githubusercontent.com/DeckDumpster/deckdumpster/${REF}/docs/design/folders/folders.css`)).text();
    const st = document.createElement('style'); st.id = 'mock-folders'; st.textContent = css; document.head.appendChild(st);
  }
  const sample = document.querySelector('.trow:not(.folder)');
  const groups = [...document.querySelectorAll('.tgroup')].filter(g => g.querySelector('h2 .kind'));
  groups.forEach((g, i) => {
    const h = g.querySelector('h2'); if (!h) return;
    const kind = h.querySelector('.kind').textContent, name = [...h.childNodes].find(n => n.nodeType === 3 && n.textContent.trim()).textContent.trim();
    const n = h.querySelector('.num').textContent, href = h.querySelector('.end a').getAttribute('href');
    const [cards, value] = h.querySelector('.end .not-phone').textContent.split('·').map(s => s.trim());
    const btn = h.querySelector('[data-fold]'), open = btn ? btn.getAttribute('aria-expanded') === 'true' : true;
    const row = sample.cloneNode(true); row.classList.add('folder'); row.setAttribute('aria-expanded', open); row.removeAttribute('data-i');
    const cell = c => row.querySelector('.c-' + c);
    cell('name').innerHTML = `<button type="button" class="fold" aria-label="${open ? 'Hide' : 'Show'} its ${n} decks"><span>›</span></button>
      <span class="stack" aria-hidden="true"><i></i><i></i><i></i></span><span class="txt"><span class="line1"><a class="nm" href="${href}">${name}</a><span class="tag">${kind}</span></span></span>`;
    if (cell('format')) cell('format').innerHTML = `${n} decks`;
    if (cell('cards')) cell('cards').innerHTML = `<span class="num">${cards.replace(/\D/g, '')}</span>`;
    if (cell('price')) cell('price').innerHTML = `<span class="num">${value}</span>`;
    for (const c of ['notes', 'changed', 'updated']) if (cell(c)) cell(c).innerHTML = '';
    // the page listens for fold clicks on the list, so its button stays in the list, hidden
    if (btn) { btn.hidden = true; row.append(btn); }
    row.querySelector('.fold').addEventListener('click', e => { e.stopPropagation(); btn?.click(); });
    // the heading's row of decks, when open
    for (const r of g.querySelectorAll('.trow')) r.classList.add('in-folder');
    h.replaceWith(row);
    if (i === 0) { const head = document.createElement('h2'); head.innerHTML = `Cubes and groups<span class="num">${groups.length}</span>`; row.before(head); }
  });
})();
