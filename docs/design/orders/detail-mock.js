// Order page mock: paste into the console on /orders/:id (after the page has rendered) to see
// the design in docs/design/orders/detail.css against live data. Nothing is saved.
(async () => {
  const id = Number(location.pathname.split('/')[2]);
  const O = await fetch(`/api/orders/${id}`).then(r => r.json()).then(d => d.order || d);
  const cards = await fetch(`/api/orders/${id}/cards`).then(r => r.json());
  const css = await fetch('https://raw.githubusercontent.com/DeckDumpster/deckdumpster/' + (window.MOCK_REF || 'design/cube-tweaks') + '/docs/design/orders/detail.css').then(r => r.ok ? r.text() : '').catch(() => '');
  if (css) document.head.insertAdjacentHTML('beforeend', `<style>${css}</style>`);

  const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const money = v => v == null ? '' : '$' + Number(v).toFixed(2);
  const M = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const day = iso => { if (!iso) return ''; const d = new Date(iso.length === 10 ? iso + 'T00:00' : iso);
    return M[d.getMonth()] + ' ' + d.getDate() + (d.getFullYear() !== new Date().getFullYear() ? ', ' + d.getFullYear() : ''); };
  const SRC = {tcgplayer: 'TCGplayer', cardkingdom: 'Card Kingdom'};
  const src = SRC[O.source] || O.source || '';
  const waiting = cards.filter(c => c.status === 'ordered').length;
  const paid = cards.reduce((s, c) => s + (c.purchase_price || 0), 0);
  const n = cards.length, plural = k => `${k} card${k === 1 ? '' : 's'}`;

  // 1–2. Seller, then one line: source as the link out, date, cards and money.
  const head = document.querySelector('#head');
  head.classList.add('ohead');
  const srcLink = O.seller_url
    ? `<a class="src" href="${esc(O.seller_url)}" target="_blank" rel="noopener" title="See this order on ${esc(src)}">${(O.seller_name === src ? 'Open on ' : '') + esc(src)}</a>`
    : (src && O.seller_name !== src ? `<span>${esc(src)}</span>` : '');
  head.querySelector('.stats').innerHTML = [
    srcLink,
    O.order_date ? `<span>Ordered ${day(O.order_date)}</span>` : `<span title="No order date was imported">Added ${day(O.created_at)}</span>`,
    `<span><b class="num">${n}</b> ${n === 1 ? 'card' : 'cards'} for <b class="num">${money(paid)}</b></span>`,
    O.total != null ? `<span><b class="num">${money(O.total)}</b> total</span>` : '',
  ].join('');

  // 3. Where it is.
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const due = O.estimated_delivery ? new Date(O.estimated_delivery + 'T00:00') : null;
  const track = O.tracking_url ? `<a href="${esc(O.tracking_url)}" target="_blank" rel="noopener">Track package</a>` : '';
  let cls, st, rest = [];
  if (O.shipping_status === 'canceled') { cls = 'off'; st = 'Canceled'; }
  else if (!waiting) { cls = 'ok'; st = n ? (n === 1 ? 'Arrived' : `All ${n} arrived`) : 'No cards'; }
  else if (due && due < today) { cls = 'late'; st = 'Overdue'; rest = [`expected ${day(O.estimated_delivery)}`, track]; }
  else {
    cls = O.shipping_status === 'shipped' ? 'way' : 'off';
    st = O.shipping_status === 'shipped' ? 'On the way' : 'Not shipped yet';
    rest = [due ? `expected ${day(O.estimated_delivery)}` : '', track];
  }
  if (waiting && waiting < n) st = `${n - waiting} of ${n} arrived · ${st.toLowerCase()}`;
  const status = `<div class="ostatus ${cls}"><span class="st"><i></i>${st}</span>${rest.filter(Boolean).map(x => `<span>${x}</span>`).join('')}</div>`;

  // 4. The rest, folded.
  const rows = [
    ['Order number', O.order_number && `<span class="num">${esc(O.order_number)}</span>`],
    ['Tracking number', O.tracking_number && '<span class="num">9400100000000000000000</span>'  /* dummy: real numbers end in the delivery ZIP+4 */],
    ['Cards', money(paid)], ['Subtotal', money(O.subtotal)], ['Shipping', money(O.shipping)], ['Tax', money(O.tax)],
    ['Total', money(O.total)], ['Notes', O.notes && esc(O.notes)],
  ].filter(([, v]) => v);
  const details = `<details class="odetails"><summary>Order details</summary><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl></details>`;
  const receipt = document.querySelector('#receipt');
  receipt.hidden = false;
  receipt.className = waiting || !n || O.shipping_status === 'canceled' ? '' : 'odone';  // finished: status and details share a line
  receipt.innerHTML = status + details;

  // The table.
  const table = document.querySelector('.ctable');
  if (!table) return;
  const head2 = table.querySelector('.chead');
  head2.querySelector('.c-ost')?.remove();
  head2.querySelector('.c-price button').firstChild.textContent = 'Now';
  head2.querySelector('.c-paid').insertAdjacentHTML('beforebegin', '<span class="c-qty r"><button type="button">Qty</button></span>');
  const seen = new Map();
  for (const r of table.querySelectorAll('.trow')) {
    const c = cards[Number(r.dataset.i)] || {};
    r.querySelector('.c-ost')?.remove();
    r.querySelectorAll('.c-price .ck').forEach(e => e.remove());
    const t = r.querySelector('.c-type');  // front face only
    [...t.children].slice(2).forEach(e => e.remove());
    if (c.status === 'ordered') r.classList.add('o-way');
    const key = [c.printing_id, c.condition, c.finish, c.purchase_price, c.status].join('|');
    if (seen.has(key)) {
      const first = seen.get(key);
      const q = first.querySelector('.c-qty');
      q.innerHTML = `<span class="num">${Number(q.textContent) + 1}</span>`;
      r.remove();
      continue;
    }
    r.querySelector('.c-paid').insertAdjacentHTML('beforebegin', '<span class="c-qty r"><span class="num one">1</span></span>');
    seen.set(key, r);
  }
  // Front face only, with the double-faced marker (docs/design/dfc). The mock tells two faces by
  // the name; the page must use layout, so that split and adventure cards keep their names.
  document.head.insertAdjacentHTML('beforeend', '<style>.c-name .line1:has(.dfc){display:flex;align-items:center;gap:6px;min-width:0}.dfc{flex:none;font-size:14px;line-height:1;color:var(--text-muted)}</style>');
  for (const nm of table.querySelectorAll('.trow .nm')) {
    const faces = nm.querySelectorAll('.face');
    if (faces.length < 2) continue;
    nm.insertAdjacentHTML('afterend', `<i class="ms ms-dfc-front dfc" role="img" aria-label="Double-faced" title="${esc(faces[1].textContent)} on the back"></i>`);
    faces[1].remove();
  }
  // Phone: drop the standing word from the subline; a merged row shows its count by the price.
  for (const r of table.querySelectorAll('.trow')) {
    const u = r.querySelector('.under');
    if (u) u.textContent = u.textContent.replace(/ · (arrived|ordered)$/, '');
    const q = Number(r.querySelector('.c-qty')?.textContent || 1);
    if (q > 1) r.querySelector('.c-paid').insertAdjacentHTML('afterbegin', `<span class="muted num u-phone">${q} × </span>`);
  }
  // Type: measured over the whole order (#917); the card name takes the 1fr.
  const probe = document.createElement('span');
  probe.style.cssText = 'position:absolute;visibility:hidden;white-space:nowrap;font-size:var(--text-sm)';
  document.body.append(probe);
  const widths = [...table.querySelectorAll('.trow .c-type .main')].map(e => { probe.textContent = e.textContent; return probe.offsetWidth; }).sort((a, b) => a - b);
  probe.remove();
  const typeW = Math.min(240, Math.ceil(widths[Math.floor(widths.length * 0.95)] || 120) + 24);
  table.style.setProperty('--cols', `minmax(0, 1fr) ${typeW}px 96px 72px 52px 52px 44px 64px 64px`);
})();
