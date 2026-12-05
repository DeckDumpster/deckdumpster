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

  const RARITIES = ['common', 'uncommon', 'rare', 'mythic'];
  const form = document.getElementById('new-cube-form');
  const rule = document.getElementById('nc-rule');
  form.querySelectorAll('input[name="nc-mode"]').forEach(i => i.addEventListener('change', () => {
    rule.hidden = !document.getElementById('nc-mode-rule').checked;
  }));
  document.getElementById('new-cube').addEventListener('click', () => { form.hidden = !form.hidden; });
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
  if (!docs.length) { list.innerHTML = '<p class="muted">No cubes yet.</p>'; return; }
  list.innerHTML = docs.map(d => {
    const held = d.lines.reduce((n, l) => n + l.counts.held, 0);
    const toBuy = d.lines.reduce((n, l) => n + l.counts.to_buy, 0);
    const packs = d.packs.length ? d.packs.map(p => esc(p.name)).join(', ') : 'no packs';
    return `<div class="row"><a class="name" href="/cubes/${d.id}">${esc(d.name)}</a>
      <div class="counts"><span><b>${d.card_count}</b> cards</span><span><b>${held}</b> held</span><span><b>${toBuy}</b> to buy</span></div>
      <div class="packs muted">${packs}</div></div>`;
  }).join('');
})();
