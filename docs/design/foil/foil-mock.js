// Paste into the console on a card list or grid (/collection?q=..., grid or list view).
// Loads foil.css and marks each foil or etched card's image: grid tiles (.tile.foil, the
// collection's own tile; .frame.foil elsewhere) and list rows (the row's art, by its F/E tag).
// It turns off the current foil rules so only the mock's show.
(async () => {
  const REF = window.MOCK_REF || 'design/cube-tweaks';
  const css = await (await fetch(`https://raw.githubusercontent.com/DeckDumpster/deckdumpster/${REF}/docs/design/foil/foil.css`)).text();
  const st = document.createElement('style');
  st.textContent = css + '\n.tile.foil::after, .frame.foil::before { content: none !important; }';
  document.head.appendChild(st);
  const mark = (el, kind) => { if (el) el.classList.add(kind === 'etched' ? 'etched-fx' : 'foil-fx'); };
  for (const t of document.querySelectorAll('.tile.foil, .frame.foil')) mark(t, 'foil');
  for (const row of document.querySelectorAll('.trow')) {
    const tag = [...row.querySelectorAll('.tag, .card-tag, [title]')].find(e => /^(Foil|Etched)/i.test(e.title || '') || /^[FE]$/.test(e.textContent.trim()));
    if (!tag) continue;
    const kind = /etched|^E$/i.test(tag.title || tag.textContent) ? 'etched' : 'foil';
    mark(row.querySelector('.lead') || row.querySelector('img')?.parentElement, kind);
  }
})();
