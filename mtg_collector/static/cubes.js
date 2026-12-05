// /cubes: every cube with its line count, held count and to-buy count.
(async () => {
  const main = document.getElementById('main');
  const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const res = await fetch('/api/cubes');
  if (!res.ok) throw new Error('/api/cubes: HTTP ' + res.status);
  const cubes = await res.json();
  const docs = await Promise.all(cubes.map(async c => {
    const r = await fetch(`/api/cubes/${c.id}`);
    if (!r.ok) throw new Error(`/api/cubes/${c.id}: HTTP ${r.status}`);
    return r.json();
  }));
  if (!docs.length) { main.innerHTML = '<p class="muted">No cubes yet.</p>'; return; }
  main.innerHTML = docs.map(d => {
    const held = d.lines.reduce((n, l) => n + l.counts.held, 0);
    const toBuy = d.lines.reduce((n, l) => n + l.counts.to_buy, 0);
    return `<div class="row"><a class="name" href="/cubes/${d.id}">${esc(d.name)}</a>
      <div class="counts"><span><b>${d.line_count}</b> lines</span><span><b>${held}</b> held</span><span><b>${toBuy}</b> to buy</span></div></div>`;
  }).join('');
})();
