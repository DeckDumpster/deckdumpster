// /cubes: every cube with its card, held and to-buy counts and its packs; and the New cube form.
(async () => {
  const main = document.getElementById('main');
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

  const list = document.getElementById('list');
  const locationLine = c => c.location ? `<div class="location">${esc(c.location)}</div>` : '';
  const column = (key, label, field) => ({key, label, sort: c => c[field], cell: c => esc(c[field])});
  let rows = null;
  const render = () => {
    if (rows === null) return;
    list.innerHTML = rows.length ? cubeList.html(rows)
      : emptyState('No cubes yet.', {label: 'New Cube', onclick: "document.getElementById('new-cube').click()"});
  };
  const cubeList = containerList({
    key: 'cubes',
    href: c => `/cubes/${c.id}`,
    controls: document.getElementById('list-controls'),
    newButton: {label: 'New Cube', id: 'new-cube', onClick: () => modal.classList.add('active')},
    onChange: render,
    nameExtra: locationLine,
    before: [column('description', 'Description', 'description')],
    mid: [column('held', 'Held', 'held'), column('tobuy', 'To buy', 'toBuy')],
    after: [column('packs', 'Packs', 'packs')],
    meta: c => `${c.location ? `<span class="location">${esc(c.location)}</span>` : ''}<span>${esc(c.description)}</span>`,
    stats: c => `<span><b>${c.held}</b> held</span><span><b>${c.toBuy}</b> to buy</span>`,
    tail: c => `<span class="packs">${esc(c.packs)}</span>`,
  });

  const res = await fetch('/api/cubes');
  if (!res.ok) throw new Error('/api/cubes: HTTP ' + res.status);
  const cubes = await res.json();
  const docs = await Promise.all(cubes.map(async c => {
    const r = await fetch(`/api/cubes/${c.id}`);
    if (!r.ok) throw new Error(`/api/cubes/${c.id}: HTTP ${r.status}`);
    return r.json();
  }));
  rows = docs.map(d => ({
    id: d.id, name: d.name, description: d.description || '', location: d.storage_location || '',
    card_count: d.card_count,
    held: d.lines.reduce((n, l) => n + l.counts.held, 0),
    toBuy: d.lines.reduce((n, l) => n + l.counts.to_buy, 0),
    total_value: d.total_value,
    updated_at: d.updated_at,
    packs: d.packs.length ? d.packs.map(p => p.name).join(', ') : 'no packs'}));
  render();
})();
