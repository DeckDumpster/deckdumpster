// /cubes/:id: the cube's breakdown, with Take, Release and Buy missing.
const cubeMatch = location.pathname.match(/^\/cubes\/(\d+)$/);
const cubeMain = document.getElementById('main');
const cubeEsc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

async function cubeApi(url, body) {
  const res = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status} ${await res.text()}`);
  return res.json();
}

// The free copy to take for a line: the preferred printing's when one is free.
function copyToTake(line) {
  return line.free.find(c => c.printing_id === line.printing_id) || line.free[0];
}

function renderCube(cube) {
  const lines = cube.lines;
  const packs = cube.packs.map(p =>
    `<div class="row"><a class="name" href="/decks/${p.id}">${cubeEsc(p.name)}</a></div>`).join('');
  const rule = cube.source_rule
    ? `<p class="muted">Source rule: ${cubeEsc(cube.source_rule.set_code)}${cube.source_rule.no_basics ? ', no basics' : ''} — ${
        Object.entries(cube.source_rule.qty).map(([r, n]) => `${n} ${cubeEsc(r)}`).join(', ')}</p>` : '';
  const lineRows = lines.map(l => {
    const c = l.counts;
    let offer = '';
    if (c.short > 0 && l.free.length) {
      const copy = copyToTake(l);
      offer = `<div class="offer"><span>${cubeEsc(l.name)}: short ${c.short}, ${l.free.length === 1 ? 'one' : l.free.length} free cop${l.free.length === 1 ? 'y' : 'ies'} you own</span>
        <button class="take" data-copy-id="${copy.copy_id}">Take</button></div>`;
    }
    const held = l.held.map(h => h.printing_id).join(', ');
    return `<div class="row line" data-oracle-id="${cubeEsc(l.oracle_id)}"><span class="name">${l.qty}× ${cubeEsc(l.name)}</span>
      <div class="counts"><span><b>${c.held}</b> held</span><span><b>${c.on_order}</b> on order</span><span><b>${c.free}</b> free</span><span><b>${c.elsewhere}</b> elsewhere</span><span><b>${c.to_buy}</b> to buy</span></div>
      ${held ? `<div class="muted" style="flex-basis:100%">Held printings: ${cubeEsc(held)}</div>` : ''}${offer}</div>`;
  }).join('');
  const extras = cube.not_on_list.map(c =>
    `<div class="row extra"><span class="name">${cubeEsc(c.name)}</span>
      <div class="offer"><span>${cubeEsc(c.name)}: 1 extra, not on the list</span>
      <button class="release" data-copy-id="${c.copy_id}">Release</button></div></div>`).join('');
  cubeMain.innerHTML = `<h2 style="margin-top:0">${cubeEsc(cube.name)}</h2>
    ${cube.description ? `<p>${cubeEsc(cube.description)}</p>` : ''}${rule}
    <div class="toolbar"><button id="buy-ck" ${cube.buy_list.length ? '' : 'disabled'}>Buy missing: Card Kingdom</button>
      <button id="buy-tcg" ${cube.buy_list.length ? '' : 'disabled'}>Buy missing: TCGplayer</button>
      <span class="muted">${cube.buy_list.reduce((n, b) => n + b.qty, 0)} to buy</span></div>
    <div id="tcg-parts" class="muted" hidden></div>
    <h2>Packs</h2>${packs || '<p class="muted">No packs.</p>'}
    <h2>List</h2>${lineRows || '<p class="muted">No lines.</p>'}
    <h2>Held, not on the list</h2>${extras || '<p class="muted">None.</p>'}`;
  cubeMain.querySelectorAll('.take').forEach(b => b.addEventListener('click', () => act('hold', b)));
  cubeMain.querySelectorAll('.release').forEach(b => b.addEventListener('click', () => act('release', b)));
  const buy = document.getElementById('buy-ck');
  buy.addEventListener('click', () => copyAndOpen(buildCKList(buyCards(cube)), 'https://www.cardkingdom.com/builder'));
  document.getElementById('buy-tcg').addEventListener('click', () => {
    const { urls, tooLong } = splitTCGMassEntry(buildTCGList(buyCards(cube)).split('\n'));
    renderTcgParts(document.getElementById('tcg-parts'), urls, tooLong);
    if (urls.length) window.open(urls[0], '_blank');
  });
}

// The buy list as one card per copy wanted, which is what the builders count.
function buyCards(cube) {
  return cube.buy_list.flatMap(b => Array.from({ length: b.qty }, () => ({ name: b.name, set_code: b.set_code })));
}

async function copyAndOpen(text, url) {
  await navigator.clipboard.writeText(text);
  window.open(url, '_blank');
}

async function act(action, button) {
  button.disabled = true;
  await cubeApi(`/api/cubes/${cubeMatch[1]}/${action}`, { copy_ids: [parseInt(button.dataset.copyId)] });
  await loadCube();
}

async function loadCube() {
  renderCube(await cubeApi(`/api/cubes/${cubeMatch[1]}`));
}

if (!cubeMatch) {
  cubeMain.innerHTML = '<p class="error">No cube ID. URL must be /cubes/:id</p>';
} else {
  loadCube().catch(e => { cubeMain.innerHTML = `<p class="error">${cubeEsc(e.message)}</p>`; throw e; });
}
