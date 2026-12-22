// Paste into the console on /card/:set/:cn (the page or an open card sheet) or on a card list,
// for a card whose layout is adventure or prepare. Splits what the page shows of "A // B" into
// the creature and its spell, and loads spells.css. Lists: rows whose name has two faces are
// taken as such cards; set window.MOCK_NAMES to the creature names to limit it.
(async () => {
  const REF = window.MOCK_REF || 'design/cube-tweaks';
  const css = await (await fetch(`https://raw.githubusercontent.com/DeckDumpster/deckdumpster/${REF}/docs/design/spells/spells.css`)).text();
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
  const two = s => s.split(' // ');

  // The title block: #name/#type on the page, .ctitle/.ctype in the sheet.
  for (const [nameSel, typeSel, oracleSel] of [['#name', '#type', '#oracle'], ['.cardsheet .ctitle', '.cardsheet .ctype', '.cardsheet .oracle']]) {
    const nameEl = document.querySelector(nameSel), typeEl = document.querySelector(typeSel), oracle = document.querySelector(oracleSel);
    if (!nameEl || !oracle || !nameEl.textContent.includes(' // ')) continue;
    const link = nameEl.querySelector('a.ql:not(.qcost)') || nameEl.querySelector('h2') || nameEl;
    const [main, spell] = two(link.textContent.trim());
    const costEl = nameEl.querySelector('.cost'), costs = two(costEl?.getAttribute('aria-label') || '');
    link.textContent = main;
    // the type line: "Legendary Creature — Bird Bard // Sorcery · 2/3"
    const typeHtml = typeEl.innerHTML, cut = typeHtml.indexOf(' // ');
    const pt = typeHtml.lastIndexOf(' · ');
    const spellType = typeEl.textContent.split(' // ')[1].split(' · ')[0];
    typeEl.innerHTML = typeHtml.slice(0, cut) + (pt > cut ? typeHtml.slice(pt) : '');
    // the rules: "creature\n//\nspell"
    const rules = oracle.querySelector('.rules'), parts = rules.innerHTML.split(/\n\/\/\n/);
    rules.innerHTML = parts[0];
    const panel = document.createElement('div'); panel.className = 'spell';
    panel.innerHTML = `<div class="shead"><span class="sname">${spell}</span>${costs[1] ? DD.cost(costs[1]) : ''}<span class="stype">${spellType}</span></div><p class="rules">${parts[1] || ''}</p>`;
    rules.after(panel);
  }

  // Lists: the row is the creature; the spell's name follows, muted.
  for (const nm of document.querySelectorAll('.line1 .nm')) {
    const faces = nm.querySelectorAll('.face');
    if (faces.length !== 2) continue;
    if (window.MOCK_NAMES && !window.MOCK_NAMES.includes(faces[0].textContent)) continue;
    const s = document.createElement('span'); s.className = 'spellname'; s.textContent = faces[1].textContent;
    faces[1].remove(); nm.after(s);
    const type = nm.closest('.trow')?.querySelector('.c-type');
    if (type) { const mains = type.querySelectorAll('.main'); if (mains[1]) { mains[1].nextElementSibling?.classList.contains('sub') && mains[1].nextElementSibling.remove(); mains[1].remove(); } }
  }
})();
