// Paste into the console on any page (or inject into a same-origin iframe): adds the section
// name beside the logo, from the nav item marked current, and loads headers.css. The section
// name links to the section's index, as the breadcrumb did.
(async () => {
  const REF = window.MOCK_REF || 'design/cube-tweaks';
  const doc = window.MOCK_DOC || document;
  const css = await (await fetch(`https://raw.githubusercontent.com/DeckDumpster/deckdumpster/${REF}/docs/design/headers/headers.css`)).text();
  const st = doc.createElement('style'); st.textContent = css; doc.head.appendChild(st);
  const cur = doc.querySelector('.site nav a[aria-current]'), brand = doc.querySelector('.site .brand');
  if (cur && brand && !doc.querySelector('.site .section')) {
    const a = doc.createElement('a'); a.className = 'section'; a.href = cur.getAttribute('href');
    a.textContent = cur.textContent; brand.after(a);
  }
})();
