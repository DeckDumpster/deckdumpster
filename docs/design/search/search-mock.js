// Paste into the console on any page (or set window.MOCK_DOC to a same-origin iframe's
// document): swaps the bar's ⌕ link for the magnifier button and its search field, and loads
// search.css. Set window.MOCK_OPEN to show it open. Enter goes to /collection?q=….
(async () => {
  const REF = window.MOCK_REF || 'design/cube-tweaks';
  const doc = window.MOCK_DOC || document;
  const css = await (await fetch(`https://raw.githubusercontent.com/DeckDumpster/deckdumpster/${REF}/docs/design/search/search.css`)).text();
  const st = doc.createElement('style'); st.textContent = css; doc.head.appendChild(st);
  const site = doc.querySelector('.site'), old = site.querySelector('.end a[aria-label="Search"]');
  const icon = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/></svg>';
  const btn = doc.createElement('button'); btn.type = 'button'; btn.className = 'btn btn-icon btn-ghost sbtn';
  btn.setAttribute('aria-label', 'Search the collection'); btn.title = 'Search (/)'; btn.innerHTML = icon;
  const form = doc.createElement('form'); form.className = 'sform'; form.setAttribute('role', 'search');
  form.innerHTML = `<input class="field" name="q" placeholder="Search your cards (t:creature c:w)" aria-label="Search the collection" autocomplete="off" spellcheck="false">
    <button type="button" class="btn btn-icon btn-ghost sclose" aria-label="Close search">✕</button>`;
  old.replaceWith(btn); btn.before(form);
  const input = form.querySelector('input');
  const open = () => {
    const page = doc.location.pathname === '/collection' && doc.querySelector('#q, .search input');
    if (page) return page.focus();
    site.classList.add('searching'); input.focus();
  };
  const close = () => { site.classList.remove('searching'); input.value = ''; };
  btn.addEventListener('click', open);
  form.querySelector('.sclose').addEventListener('click', close);
  input.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  form.addEventListener('submit', e => { e.preventDefault(); const q = input.value.trim();
    doc.location.href = '/collection' + (q ? '?q=' + encodeURIComponent(q) : ''); });
  doc.addEventListener('keydown', e => { if (e.key === '/' && !e.target.closest('input, textarea, [contenteditable]')) { e.preventDefault(); open(); } });
  if (window.MOCK_OPEN) { open(); if (typeof window.MOCK_OPEN === 'string') input.value = window.MOCK_OPEN; }
})();
