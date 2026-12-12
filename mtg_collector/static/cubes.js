// /cubes: every cube with its card, held and to-buy counts and its packs; and the New cube form.
(async () => {
  const main = document.getElementById('main');
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const json = (method, url, body) => fetch(url, {
    method, headers: {'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body)});
  const refusal = async (r, what) => {
    let msg = what + ': HTTP ' + r.status;
    try { msg = (await r.json()).error || msg; } catch (e) { /* body was not JSON; keep the status */ }
    return new Error(msg);
  };

  document.getElementById('list').innerHTML = emptyState('Loading…');

  const RARITIES = ['common', 'uncommon', 'rare', 'mythic'];
  const form = document.getElementById('new-cube-form');
  const rule = document.getElementById('nc-rule');
  form.querySelectorAll('input[name="nc-mode"]').forEach(i => i.addEventListener('change', () => {
    rule.hidden = !document.getElementById('nc-mode-rule').checked;
  }));
  const modal = document.getElementById('cube-modal');
  document.getElementById('new-cube').addEventListener('click', () => modal.classList.add('active'));
  document.getElementById('nc-cancel').addEventListener('click', () => modal.classList.remove('active'));
  modal.addEventListener('click', ev => { if (ev.target === modal) modal.classList.remove('active'); });
  form.addEventListener('submit', async ev => {
    ev.preventDefault();
    const err = document.getElementById('nc-error');
    const btn = document.getElementById('nc-create');
    err.textContent = '';
    btn.disabled = true;
    let created = null;
    const ruleOn = document.getElementById('nc-mode-rule').checked;
    const qty = {};
    RARITIES.forEach(k => { qty[k] = Number(document.getElementById('nc-qty-' + k).value); });
    if (ruleOn && RARITIES.some(k => !Number.isInteger(qty[k]) || document.getElementById('nc-qty-' + k).value === '')) {
      err.textContent = 'each quantity must be a whole number';
      btn.disabled = false;
      return;
    }
    try {
      const r = await json('POST', '/api/cubes', {
        name: document.getElementById('nc-name').value,
        description: document.getElementById('nc-description').value});
      if (!r.ok) throw await refusal(r, 'create');
      created = (await r.json()).id;
      if (ruleOn) {
        const b = await json('POST', `/api/cubes/${created}/build`, {
          set_code: document.getElementById('nc-set').value,
          no_basics: document.getElementById('nc-no-basics').checked, qty});
        if (!b.ok) throw await refusal(b, 'build');
      }
      location.href = `/cubes/${created}`;
    } catch (e) {
      if (created !== null) {
        const d = await json('DELETE', `/api/cubes/${created}?packs=detach`);
        if (!d.ok) e = new Error(`${e.message} (and the half-made cube ${created} could not be removed)`);
      }
      err.textContent = e.message;
      btn.disabled = false;
    }
  });

  const res = await fetch('/api/cubes');
  if (!res.ok) throw new Error('/api/cubes: HTTP ' + res.status);
  const cubes = await res.json();
  const docs = await Promise.all(cubes.map(async c => {
    const r = await fetch(`/api/cubes/${c.id}`);
    if (!r.ok) throw new Error(`/api/cubes/${c.id}: HTTP ${r.status}`);
    return r.json();
  }));
  const list = document.getElementById('list');
  const rows = docs.map(d => ({
    id: d.id, name: d.name, description: d.description || '', location: d.storage_location || '',
    cards: d.card_count,
    held: d.lines.reduce((n, l) => n + l.counts.held, 0),
    toBuy: d.lines.reduce((n, l) => n + l.counts.to_buy, 0),
    value: d.total_value,
    packs: d.packs.length ? d.packs.map(p => p.name).join(', ') : 'no packs'}));

  const renderTiles = () => `<div class="deck-grid">${rows.map(c => `<div class="deck-card">
      <h3><a href="/cubes/${c.id}">${esc(c.name)}</a></h3>
      <div class="meta">${c.location ? `<span class="location">${esc(c.location)}</span>` : ''}<span>${esc(c.description)}</span></div>
      <div class="stats"><span><b>${c.cards}</b> cards</span><span><b>${c.held}</b> held</span><span><b>${c.toBuy}</b> to buy</span><span><b>${formatPrice(c.value)}</b></span><span class="packs">${esc(c.packs)}</span></div>
    </div>`).join('')}</div>`;
  const renderTable = () => `<table class="deck-table"><thead><tr><th>Name</th><th>Description</th><th>Cards</th><th>Held</th><th>To buy</th><th>Value</th><th>Packs</th></tr></thead><tbody>${
    rows.map(c => `<tr><td><a href="/cubes/${c.id}">${esc(c.name)}</a>${c.location ? `<div class="location">${esc(c.location)}</div>` : ''}</td><td>${esc(c.description)}</td><td>${c.cards}</td><td>${c.held}</td><td>${c.toBuy}</td><td>${formatPrice(c.value)}</td><td>${esc(c.packs)}</td></tr>`).join('')
  }</tbody></table>`;

  const setView = mode => {
    localStorage.setItem('cubes-view', mode);
    document.getElementById('view-grid-btn').classList.toggle('active', mode === 'grid');
    document.getElementById('view-table-btn').classList.toggle('active', mode === 'table');
    if (!rows.length) { list.innerHTML = emptyState('No cubes yet.', {label: 'New Cube', onclick: "document.getElementById('new-cube').click()"}); return; }
    list.innerHTML = mode === 'table' ? renderTable() : renderTiles();
  };
  document.getElementById('view-grid-btn').addEventListener('click', () => setView('grid'));
  document.getElementById('view-table-btn').addEventListener('click', () => setView('table'));
  setView(localStorage.getItem('cubes-view') || 'grid');
})();
