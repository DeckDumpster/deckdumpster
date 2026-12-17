// The Review page: every photo not yet in the collection, listed by what it needs, and for
// each card read the printing to file it as. The server's list is the truth; what the page
// holds beside it (a pick not yet confirmed, search results, an Unskip) is in LOCAL.

(() => {
  const $ = id => document.getElementById(id);
  const esc = DD.esc, Q = DD.card.Q;
  const phone = matchMedia('(max-width: 599px)');
  const SECTIONS = [['pending', 'To review'], ['ready', 'Ready to file'], ['skipped', 'Skipped'],
    ['recognising', 'Recognising'], ['failed', 'Failed']];
  const FINISH = { nonfoil: 'Non-foil', foil: 'Foil', etched: 'Etched' };
  const OFF = 'Recognition is off: no API key set';
  const NO_CARD = 'No card found in the photo';
  // How sure the reading was: the least certain text OCR read. Below a half, the name is in doubt.
  const LOW = 0.5;

  let PHOTOS = [];          // /api/ingest2/recent, newest first
  const LOCAL = new Map();  // photo id → {pick, finish, unskipped, found, query, trace}
  let CUR = null;           // the open photo's id
  let USAGE = null;
  let loaded = false;
  const drawn = {};         // what each region last drew, so a re-check leaves typing and focus alone

  // ── The server ─────────────────────────────────────────────
  async function getJson(url) {
    const res = await fetch(url);
    const body = await res.json();
    if (!res.ok) throw new Error(body.error);
    return body;
  }

  // A refusal is shown in the server's own words, and nothing on the page changes.
  async function post(url, body) {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) { DD.toast(data.error); return null; }
    return data;
  }

  function put(photo) {
    const at = PHOTOS.findIndex(p => p.id === photo.id);
    if (at < 0) PHOTOS.push(photo);
    else PHOTOS[at] = photo;
    PHOTOS.sort((a, b) => b.id - a.id);
  }

  function drop(id) {
    PHOTOS = PHOTOS.filter(p => p.id !== id);
    LOCAL.delete(id);
  }

  async function recheck(id) {
    const [photo] = await getJson(`/api/ingest2/recent?id=${id}`);
    if (photo) put(photo);
    else drop(id);
    render();
  }

  async function refresh() {
    PHOTOS = await getJson('/api/ingest2/recent');
    for (const id of LOCAL.keys()) if (!PHOTOS.some(p => p.id === id)) LOCAL.delete(id);
    loaded = true;
    render();
  }

  // ── What a photo needs ─────────────────────────────────────
  const local = id => { if (!LOCAL.has(id)) LOCAL.set(id, {}); return LOCAL.get(id); };
  // A photo holds one card slot: the first card read, or the one a person decided.
  const card = p => p.cards[0];
  function section(p) {
    const c = card(p);
    if (p.border_status === 'processing' || p.border_status === 'recognition_off') return 'recognising';
    if (c?.state === 'skipped') return local(p.id).unskipped ? 'pending' : 'skipped';
    if (p.border_status === 'error' || p.no_card_found || !c) return 'failed';
    if (c.state === 'already_ingested' || c.state === 'filed') return 'ready';
    if (c.state === 'chosen' && c.picked_by === 'person') return 'ready';
    return 'pending';
  }
  // Copies filing adds: the cards a person confirmed, one for each image however often it was
  // uploaded. The server files the oldest upload's.
  function copies() {
    const byImage = new Map();
    for (const p of PHOTOS) if (section(p) === 'ready' && card(p).state === 'chosen') byImage.set(p.md5, p);
    return [...byImage.values()];
  }
  const inSection = s => PHOTOS.filter(p => section(p) === s);
  const queueOrder = () => SECTIONS.flatMap(([s]) => inSection(s));
  const current = () => PHOTOS.find(p => p.id === CUR);

  const cands = p => local(p.id).found ?? card(p)?.candidates ?? [];
  function pickIndex(p) {
    const list = cands(p), want = local(p.id).pick ?? card(p)?.printing_id;
    return Math.max(0, list.findIndex(c => c.printing_id === want));
  }
  const picked = p => cands(p)[pickIndex(p)];
  // Only a finish the picked printing comes in; its non-foil unless another was chosen.
  function finish(p) {
    const c = picked(p), has = c?.finishes?.length ? c.finishes : ['nonfoil'];
    const chosen = local(p.id).finish ?? (card(p)?.printing_id === c?.printing_id ? card(p)?.finish : null);
    return has.includes(chosen) ? chosen : has.includes('nonfoil') ? 'nonfoil' : has[0];
  }

  // ── Drawing ────────────────────────────────────────────────
  const pct = c => Math.round(c * 100);
  const confHtml = c => c == null ? '' : `<span class="conf${c < LOW ? ' low' : ''}" title="How sure the text reading was, for its least certain part">${c < LOW ? 'Unsure read · ' : ''}${pct(c)}% sure</span>`;
  const small = u => String(u ?? '').replace('/normal/', '/small/');
  const large = u => String(u ?? '').replace('/small/', '/large/').replace('/normal/', '/large/');
  const where = c => `${c.set_code.toUpperCase()} ${c.collector_number}`;
  const asPrinting = c => ({ set: c.set_code.toUpperCase(), set_code: c.set_code.toLowerCase(), cn: c.collector_number, rarity: c.rarity,
    border_color: c.border_color, frame_effects: c.frame_effects, full_art: c.full_art, promo: c.promo });
  const name = p => card(p)?.claude_name || card(p)?.name || p.filename;

  // The person's own photo, cropped to the card: an SVG whose view box is the crop.
  const sizes = new Map();
  function size(url) {
    if (!sizes.has(url)) {
      sizes.set(url, new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve([img.naturalWidth, img.naturalHeight]);
        img.onerror = () => reject(new Error(`cannot load ${url}`));
        img.src = url;
      }));
    }
    return sizes.get(url);
  }
  function photoSvg(p, { crop = card(p)?.crop, outline, label, cls = '' } = {}) {
    const box = crop && !outline ? `viewBox="${crop.x} ${crop.y} ${crop.w} ${crop.h}" preserveAspectRatio="xMidYMid slice"` : '';
    const rect = outline && crop ? `<rect class="cardbox" x="${crop.x}" y="${crop.y}" width="${crop.w}" height="${crop.h}"/>` : '';
    return `<svg ${cls ? `class="${cls}"` : ''} ${box} role="img" aria-label="${esc(label ?? '')}" ${box ? '' : 'data-whole'}><image href="${esc(p.image_url)}" data-src="${esc(p.image_url)}"/>${rect}</svg>`;
  }
  async function fit(root) {
    for (const image of root.querySelectorAll('image[data-src]')) {
      const [w, h] = await size(image.dataset.src);
      image.setAttribute('width', w);
      image.setAttribute('height', h);
      if (image.parentNode.hasAttribute('data-whole')) image.parentNode.setAttribute('viewBox', `0 0 ${w} ${h}`);
    }
  }

  function draw(id, html, then) {
    if (drawn[id] === html) return;
    drawn[id] = html;
    const host = $(id);
    const field = document.activeElement;
    const caret = field?.name === 'q' && host.contains(field) ? [field.selectionStart, field.selectionEnd] : null;
    host.innerHTML = html;
    then?.();
    const again = caret && host.querySelector('input[name=q]');
    if (again) { again.focus(); again.setSelectionRange(...caret); }
    fit(host);
  }

  function fileLabel() {
    const n = copies().length;
    return n ? `File ${n} card${n === 1 ? '' : 's'}…` : 'File cards…';
  }

  function renderHead() {
    const review = inSection('pending').length, ready = inSection('ready').length;
    const busy = inSection('recognising').length, failed = inSection('failed').length;
    const stats = [{ value: review, label: 'to review' }];
    if (ready) stats.push({ label: `${ready} ready to file` });
    if (busy) stats.push({ label: `${busy} recognising` });
    if (failed) stats.push({ label: `${failed} failed` });
    const key = JSON.stringify([stats, fileLabel(), phone.matches, USAGE]);
    if (drawn.head === key) return;
    drawn.head = key;
    const upload = { label: 'Add photos', href: '/upload' };
    const file = { label: fileLabel(), primary: true, onSelect: openFile };
    DD.pageHeader($('head'), {
      title: 'Review', stats,
      // On a phone ⋯ holds the header's actions, and its own list already adds photos.
      actions: phone.matches ? [file] : [upload, file],
      more: [
        { label: 'Add photos…', href: '/upload' }, { label: 'Add by corners…', href: '/ingest-corners' },
        { label: 'Batches', href: '/batches' },
        ...(USAGE ? ['-', { label: `Recognition cost: ~$${USAGE.estimated_cost_usd.toFixed(4)}`, onSelect: openUsage }] : []),
      ],
    });
    if (failed) $('head').querySelector('.stats').lastElementChild.classList.add('bad');
    const button = $('head').querySelector('.actions .btn-primary');
    button.id = 'file';
    button.disabled = !ready;
  }

  function queueSub(p, s) {
    const c = card(p);
    if (s === 'ready') return c.state === 'already_ingested' ? 'Already ingested' : `${c.set_code} ${c.collector_number} · ${c.finish}`;
    if (s === 'recognising') return p.border_status === 'recognition_off' ? OFF : 'Reading the card…';
    if (s === 'failed') return p.no_card_found ? NO_CARD : p.error_message ?? NO_CARD;
    const n = cands(p).length;
    return `${n} printing${n === 1 ? '' : 's'}${c.confidence != null && c.confidence < LOW ? ' · unsure read' : ''}`;
  }

  function renderQueue() {
    const counted = new Set(copies().map(p => p.id));
    draw('queue', SECTIONS.map(([s, label]) => {
      const photos = inSection(s);
      if (!photos.length) return '';
      return `<section><h2>${label}<span class="num">${photos.length}</span></h2>${photos.map(p => {
        const c = card(p);
        const thumb = s === 'recognising' || s === 'failed' || !c ? '<span class="ph"></span>' : photoSvg(p);
        const title = s === 'ready' && c.name ? c.name : name(p);
        return `<button type="button" class="qi${s === 'ready' || s === 'skipped' ? ' done' : ''}" data-go="${p.id}" aria-current="${p.id === CUR}">${thumb}
          <span style="min-width:0"><span class="nm">${esc(title)}</span><span class="sub">${esc(queueSub(p, s))}</span></span>
          <span class="end">${s === 'pending' && c.confidence != null ? `${pct(c.confidence)}%` : counted.has(p.id) ? '✓' : ''}</span></button>`;
      }).join('')}</section>`;
    }).join(''));

    const order = queueOrder(), at = order.findIndex(p => p.id === CUR);
    draw('phonebar', order.length ? `<button type="button" class="btn btn-icon" data-step="-1" aria-label="Previous" ${at > 0 ? '' : 'disabled'}>‹</button>
      <span class="pos"><b class="num">${at + 1}</b> of ${order.length} · ${inSection('pending').length} to review</span>
      <button type="button" class="btn btn-icon" data-step="1" aria-label="Next" ${at < order.length - 1 ? '' : 'disabled'}>›</button>` : '');
  }

  function candRow(c, j, checked, peeks) {
    const p = asPrinting(c);
    peeks.push({ name: c.name, rarity: c.rarity, set: p.set, image: c.image_uri });
    return `<div class="cand" role="radio" tabindex="0" aria-checked="${checked}" data-pick="${j}"><button type="button" class="zoom" data-zoom="${j}" data-i="${j}" aria-label="Compare ${esc(c.set_name)} #${esc(c.collector_number)} with the photo">${DD.frame({ name: c.name, rarity: c.rarity, set: p.set, image: small(c.image_uri) }, { small: true })}</button>
      <div class="what"><div class="sn"><b>${esc(c.name)}</b> <span class="muted">${esc(c.set_name)}</span></div><div class="meta">${DD.setmark(p)}${Q.treatments(p)}${c.artist ? `<span>${esc(c.artist)}</span>` : ''}</div></div>
      <span class="pr num">${DD.money(c.price)}</span><span class="key">${j + 1}</span></div>`;
  }

  const PEEKS = [];
  function printings(p) {
    const list = cands(p), at = pickIndex(p), fins = picked(p)?.finishes ?? ['nonfoil'], chosen = finish(p);
    PEEKS.length = 0;
    const rows = list.map((c, j) => candRow(c, j, j === at, PEEKS)).join('');
    return `<div class="pick"><h3>Printing <span class="muted">${list.length} found${list.length ? ', most likely first' : ': search for it'}</span></h3>
        <div class="cands" role="radiogroup" aria-label="Printing">${rows}</div></div>
      ${list.length ? `<div class="finishrow"><span class="label">Finish</span><div class="seg" role="group" aria-label="Finish">${Object.keys(FINISH).map(f =>
        `<button type="button" data-finish="${f}" aria-pressed="${chosen === f}" ${fins.includes(f) ? '' : 'disabled title="This printing does not come in this finish"'}>${FINISH[f]}</button>`).join('')}</div></div>` : ''}`;
  }

  const searchRow = () => `<form class="searchrow" data-form="search"><input class="field" name="q" placeholder="Another printing: name, or set and number" aria-label="Search for another printing" autocomplete="off"><button class="btn">Search</button></form>`;
  const moreButton = '<button type="button" class="btn btn-icon more" data-act="itemmore" aria-label="More for this photo" aria-haspopup="menu">⋯</button>';
  const skipButton = label => `<button type="button" class="btn btn-ghost" data-act="skip">${label}</button>`;
  const confirmButton = label => `<button type="button" class="btn btn-primary" data-act="confirm">${label}</button>`;
  const keys = n => `<span class="keys">${n ? `<kbd>1</kbd>–<kbd>${Math.min(9, n)}</kbd> pick · <kbd>F</kbd> finish · <kbd>Z</kbd> compare · ` : ''}<kbd>Enter</kbd> confirm · <kbd>S</kbd> skip · <kbd>J</kbd>/<kbd>K</kbd> next, previous</span>`;

  function evidence(p, { blank = false } = {}) {
    return `<div class="evidence"><button type="button" class="crop${blank ? ' blank' : ''}" data-act="photo" aria-label="Show the whole photo">${blank ? '' : photoSvg(p, { label: 'Crop of the card in the photo' })}</button><div class="src">${esc(p.filename)}</div></div>`;
  }
  const trace = p => local(p.id).trace != null ? `<div class="trace">${local(p.id).trace}</div>` : '';

  // A photo with no card to show: being read, not to be read, or read without a card.
  function noCard(p, s) {
    const list = cands(p);
    const off = p.border_status === 'recognition_off';
    let title, how;
    if (s === 'failed') {
      title = 'This photo could not be read';
      how = `<span class="bad">${esc(p.no_card_found ? NO_CARD : p.error_message ?? NO_CARD)}</span>`;
    } else {
      title = off ? OFF : 'Reading the card…';
      how = off ? 'Search for the printing to file it.' : 'The page checks every few seconds and shows the card when it is read.';
    }
    const search = s === 'failed' || off;
    const buttons = s === 'failed'
      ? `${list.length ? confirmButton('Confirm') : ''}<button type="button" class="btn${list.length ? '' : ' btn-primary'}" data-act="reprocess">Read it again</button><button type="button" class="btn" data-act="delete">Delete photo</button>${skipButton('Skip')}`
      : list.length ? confirmButton('Confirm') : '';
    return `<div class="item">${evidence(p, { blank: true })}
      <div class="read"><h2>${esc(title)}</h2><div class="how">${how}</div></div>
      ${list.length ? printings(p) : ''}${search ? searchRow() : ''}${trace(p)}
      <div class="acts wrap">${buttons}${moreButton}</div></div>`;
  }

  function itemHtml(p) {
    const s = section(p), c = card(p);
    if (s === 'recognising' || s === 'failed') return noCard(p, s);
    const already = c.state === 'already_ingested';
    const decided = s === 'ready' && !already;
    const read = c.claude_name || c.name || 'Unknown card';
    const list = cands(p);
    const how = [
      c.ocr_name && c.ocr_name !== c.claude_name && c.claude_name ? `<span>read as “${esc(c.ocr_name)}”</span>` : '',
      confHtml(c.confidence),
      decided ? `<span class="badge badge-ok">${esc(c.set_code)} ${esc(c.collector_number)} · ${FINISH[c.finish]}</span>` : '',
      s === 'skipped' ? '<span class="badge">Skipped</span>' : '',
      already ? '<span class="badge">Already ingested</span>' : '',
    ].filter(Boolean).join(' · ');
    const open = !already && s !== 'skipped';
    // No candidate names the card read: the reading and the candidates disagree, and either may be wrong.
    const mismatch = open && c.claude_name && list.length && list.every(k => k.name !== c.claude_name);
    let acts = '';
    if (s === 'skipped') acts = skipButton('Unskip');
    else if (!already) {
      acts = `${skipButton('Skip')}<button type="button" class="btn btn-primary" data-act="confirm" ${list.length ? '' : 'disabled'}>${decided ? 'Save change' : 'Confirm'}</button>${keys(list.length)}`;
    }
    return `<div class="item">${evidence(p, { blank: false })}
      <div class="read"><h2>${esc(read)}</h2><div class="how">${how}</div>${c.notes ? `<p class="notes">${esc(c.notes)}</p>` : ''}</div>
      ${mismatch ? `<div class="mismatch"><span>Read as <b>${esc(c.claude_name)}</b>, but the printings found are <b>${esc(list[0].name)}</b>. Check the photo: pick one, or search.</span><button type="button" class="btn" data-act="find" data-q="${esc(c.claude_name)}">Search ${esc(c.claude_name)}</button></div>` : ''}
      ${open ? printings(p) + searchRow() : ''}${trace(p)}
      <div class="acts">${acts}${moreButton}</div></div>`;
  }

  function renderItem() {
    const p = current();
    draw('item', p ? itemHtml(p) : `<div class="empty"><p><b>Nothing to review.</b></p><p>Photos you add are read here, and each card waits for you to pick its printing.</p><a class="btn btn-primary" href="/upload">Add photos</a></div>`, wireSearch);
  }

  // The search field is the shared card-entry one. What was typed is put back here rather
  // than drawn, so typing never counts as a change that redraws the card under it.
  function wireSearch() {
    const input = $('item').querySelector('input[name=q]');
    if (!input) return;
    input.value = local(CUR).query ?? '';
    cardEntry(input, {
      search: text => searchPrintings(text),
      onPick: row => { delete local(CUR).query; offer([row.card]); },
    });
  }

  // The open photo's candidates become these, the first of them picked.
  function offer(found) {
    const mine = local(CUR);
    mine.found = found;
    mine.pick = found[0].printing_id;
    delete mine.finish;
    render();
  }

  function render() {
    if (!loaded) return;
    if (!current()) CUR = queueOrder()[0]?.id ?? null;
    renderHead();
    renderQueue();
    renderItem();
  }

  // ── Moving ─────────────────────────────────────────────────
  const focusPick = () => { if (!phone.matches) $('item').querySelector('.cand[aria-checked="true"]')?.focus({ preventScroll: true }); };
  function go(id) { CUR = id; render(); focusPick(); }
  function step(d) {
    const order = queueOrder(), at = order.findIndex(p => p.id === CUR);
    if (order[at + d]) go(order[at + d].id);
  }
  // The card under To review after `ids[at]`, going round; none left keeps the open one.
  function goNext(ids, from) {
    const at = ids.indexOf(from);
    const after = [...ids.slice(at + 1), ...ids.slice(0, at)].find(id => PHOTOS.some(p => p.id === id && section(p) === 'pending'));
    if (after != null) go(after);
    else render();
  }

  // ── Decisions: each is stored when pressed ─────────────────
  async function confirmCard() {
    const p = current();
    if (!p) return;
    const s = section(p), c = picked(p);
    if (!c || s === 'skipped' || card(p)?.state === 'already_ingested' || p.border_status === 'processing') return;
    const chosen = finish(p), order = queueOrder().map(x => x.id);
    const correcting = card(p)?.state === 'chosen' && card(p).picked_by === 'person';
    const done = await post(`/api/ingest2/${correcting ? 'correct' : 'confirm'}`,
      { image_id: p.id, card_idx: 0, printing_id: c.printing_id, finish: chosen });
    if (!done) return;
    LOCAL.delete(p.id);
    DD.toast(`${correcting ? 'Changed to' : `${c.name}:`} ${where(c)} · ${FINISH[chosen]}`);
    const [photo] = await getJson(`/api/ingest2/recent?id=${p.id}`);
    if (photo) put(photo);
    else drop(p.id);
    goNext(order, p.id);
  }

  async function skip() {
    const p = current();
    if (!p) return;
    const s = section(p);
    if (s === 'recognising' || card(p)?.state === 'already_ingested') return;
    if (s === 'skipped') { local(p.id).unskipped = true; render(); return; }
    const order = queueOrder().map(x => x.id), title = name(p);
    if (!await post('/api/ingest2/skip', { image_id: p.id, card_idx: 0 })) return;
    LOCAL.delete(p.id);
    DD.toast(`Skipped ${title}: it stays out of the collection`);
    const [photo] = await getJson(`/api/ingest2/recent?id=${p.id}`);
    if (photo) put(photo);
    else drop(p.id);
    goNext(order, p.id);
  }

  async function search(query) {
    const p = current();
    if (!p || !query) return;
    const mine = local(p.id);
    mine.query = query;
    let found;
    try {
      // Only an undecided card keeps the matches as its candidates: a decided one keeps its pick.
      found = await findPrintings(query, card(p)?.state === 'pending' ? { imageId: p.id, cardIdx: 0 } : {});
    } catch (e) {
      DD.toast(e.message);
      return;
    }
    if (!found.length) { DD.toast(`No printing found for “${query}”`); return; }
    offer(found);
  }

  function pick(j) {
    const p = current();
    if (!p || !cands(p)[j]) return;
    local(p.id).pick = cands(p)[j].printing_id;
    render();
    $('item').querySelector('.cand[aria-checked="true"]')?.focus({ preventScroll: true });
  }

  function setFinish(f) { local(current().id).finish = f; render(); }
  function cycleFinish() {
    const p = current(), fins = picked(p)?.finishes ?? [];
    if (fins.length > 1) setFinish(fins[(fins.indexOf(finish(p)) + 1) % fins.length]);
  }

  // ── Sheets and menus ───────────────────────────────────────
  function sheet(html) {
    const body = document.createElement('div');
    body.innerHTML = html;
    const layer = DD.sheet(body);
    fit(body);
    return { ...layer, body };
  }

  // Compare: the photo and one candidate side by side; ‹ › steps through the candidates.
  let compare = null;
  function openCompare(j) {
    const p = current();
    if (!cands(p).length) return;
    compare = { photo: p, at: j, layer: sheet('') };
    drawCompare();
  }
  function drawCompare() {
    const { photo: p, layer } = compare, list = cands(p), n = list.length;
    compare.at = (compare.at + n) % n;
    const c = list[compare.at], pr = asPrinting(c);
    layer.body.innerHTML = `<div class="cmp"><figure>${photoSvg(p, { label: 'The card in the photo' })}<figcaption>Your photo</figcaption></figure>
      <figure><img src="${esc(large(c.image_uri))}" alt="${esc(c.name)}, ${esc(c.set_name)}"><figcaption>${DD.setmark(pr)}${Q.treatments(pr)} <span class="muted">${esc(c.set_name)}${c.artist ? ' · ' + esc(c.artist) : ''}</span></figcaption></figure></div>
      <div class="cmpfoot"><button type="button" class="btn btn-icon" data-cmp="-1" aria-label="Previous printing" ${n > 1 ? '' : 'disabled'}>‹</button><span class="muted num">${compare.at + 1} of ${n}</span><button type="button" class="btn btn-icon" data-cmp="1" aria-label="Next printing" ${n > 1 ? '' : 'disabled'}>›</button>
        <button type="button" class="btn btn-primary" data-cmppick>${pickIndex(p) === compare.at ? 'Picked' : 'Pick this'}</button></div>`;
    fit(layer.body);
  }
  const comparing = () => compare?.layer.el.isConnected;
  function pickCompared() { const at = compare.at; compare.layer.close(); pick(at); }
  function stepCompare(d) { compare.at += d; drawCompare(); }

  const openPhoto = p => sheet(`<h2>${esc(p.filename)}</h2>${photoSvg(p, { outline: true, label: 'The whole photo', cls: 'full' })}`);

  function askReprocess(p) {
    const c = card(p);
    const decision = c && c.state === 'chosen' && c.picked_by === 'person' ? `, ${esc(c.name)},` : '';
    const layer = sheet(`<h2>Read ${esc(p.filename)} again?</h2><p>The photo is recognised from the start. Its decision${decision} is dropped${c?.state === 'filed' ? ', and the copy it filed is removed' : ''}.</p><div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-primary" data-do>Read again</button></div>`);
    layer.body.querySelector('[data-do]').addEventListener('click', async () => {
      layer.close();
      if (!await post('/api/ingest2/reset', { image_id: p.id })) return;
      LOCAL.delete(p.id);
      await recheck(p.id);
    });
  }

  function askDelete(p) {
    const layer = sheet(`<h2>Delete ${esc(p.filename)}?</h2><p>The photo and its reading are deleted. Copies already filed from it stay in the collection.</p><div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="button" class="btn btn-danger" data-do>Delete photo</button></div>`);
    layer.body.querySelector('[data-do]').addEventListener('click', async () => {
      layer.close();
      if (!await post('/api/ingest2/delete', { image_id: p.id })) return;
      drop(p.id);
      render();
    });
  }

  function traceHtml(detail) {
    const ocr = detail.ocr_result ?? [], agent = detail.agent_trace ?? [], final = detail.claude_result ?? [];
    if (!ocr.length && !agent.length) return 'No trace was recorded for this photo.';
    const lines = [`<b>OCR</b>  ${ocr.length} fragment(s)`, ...ocr.map((f, i) => {
      const b = f.bbox ?? {};
      return esc(`[${i}] (x=${Math.round(b.x ?? 0)},y=${Math.round(b.y ?? 0)} w=${Math.round(b.w ?? 0)},h=${Math.round(b.h ?? 0)} conf=${(f.confidence ?? 0).toFixed(2)}): "${f.text ?? ''}"`);
    }), '<b>Agent</b>', ...agent.map(esc)];
    if (final.length) lines.push('<b>[FINAL OUTPUT]</b>', esc(JSON.stringify({ cards: final }, null, 2)));
    return lines.join('\n');
  }

  async function toggleTrace(p) {
    const mine = local(p.id);
    if (mine.trace != null) delete mine.trace;
    else mine.trace = traceHtml(await getJson(`/api/ingest2/images/${p.id}`));
    render();
  }

  function itemMenu(anchor) {
    const p = current();
    DD.menu(anchor, [
      { label: local(p.id).trace != null ? 'Hide the trace' : 'Show the trace', onSelect: () => toggleTrace(p) },
      { label: 'Show the whole photo', onSelect: () => openPhoto(p) },
      { label: 'Read it again…', onSelect: () => askReprocess(p) },
      '-',
      { label: 'Delete photo…', danger: true, onSelect: () => askDelete(p) },
    ]);
  }

  async function openFile() {
    const ready = PHOTOS.filter(p => section(p) === 'ready');
    if (!ready.length) { DD.toast('No card is ready to file'); return; }
    const [decks, binders] = await Promise.all([getJson('/api/decks'), getJson('/api/binders')]);
    const filing = copies(), n = filing.length;
    const group = (label, kind, list) => list.length ? `<optgroup label="${label}">${list.map(x => `<option value="${kind}:${x.id}">${esc(x.name)}</option>`).join('')}</optgroup>` : '';
    const layer = sheet(`<h2>File ${n} card${n === 1 ? '' : 's'}</h2><form class="form">
      <p class="muted" style="margin:0">Each becomes a copy in the collection, Near Mint, in the finish chosen.</p>
      <div class="filing">${filing.map(p => { const c = card(p); return `<div><span>${esc(c.name)}</span><span class="muted num">${esc(c.set_code)} ${esc(c.collector_number)} · ${FINISH[c.finish]}</span></div>`; }).join('')}</div>
      <label><span class="label">Put them in</span><select class="select" name="to"><option value="">Nowhere: just the collection</option>${group('Decks', 'deck', decks)}${group('Binders', 'binder', binders)}</select></label>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary">File ${n}</button></div></form>`);
    layer.body.querySelector('form').addEventListener('submit', async e => {
      e.preventDefault();
      const to = e.target.to.value, into = e.target.to.selectedOptions[0].textContent;
      layer.close();
      if (!await post('/api/ingest2/batch-ingest', to ? { assign_target: to } : {})) return;
      DD.toast(`Filed ${n} into the collection${to ? `, in ${into}` : ''}`);
      await refresh();
    });
  }

  const tokens = n => n >= 1e6 ? (n / 1e6).toFixed(1) + 'M' : n >= 1000 ? Math.round(n / 1000) + 'K' : String(n);
  function openUsage() {
    const u = USAGE.usage;
    const rows = ['haiku', 'sonnet', 'opus'].filter(m => u[m].input + u[m].output > 0)
      .map(m => `<div><span>${m}</span><span class="num">${tokens(u[m].input + u[m].output)} tokens</span></div>`).join('');
    sheet(`<h2>Recognition cost: ~$${USAGE.estimated_cost_usd.toFixed(4)}</h2><div class="filing">${rows || '<p class="muted">Nothing has been spent on the photos waiting here.</p>'}</div><div class="foot"><button type="button" class="btn" data-close>Close</button></div>`);
  }

  async function loadUsage() {
    USAGE = await getJson('/api/ingest2/usage-stats');
    render();
  }

  // ── Wiring ─────────────────────────────────────────────────
  document.addEventListener('submit', e => {
    if (e.target.dataset.form !== 'search') return;
    e.preventDefault();
    search(e.target.q.value.trim());
  });
  document.addEventListener('input', e => { if (e.target.name === 'q') local(CUR).query = e.target.value; });
  document.addEventListener('click', e => {
    const t = e.target;
    const cmp = t.closest('[data-cmp]');
    if (cmp) { stepCompare(+cmp.dataset.cmp); return; }
    if (t.closest('[data-cmppick]')) { pickCompared(); return; }
    const q = t.closest('[data-go]');
    if (q) { go(+q.dataset.go); return; }
    const st = t.closest('[data-step]');
    if (st) { step(+st.dataset.step); return; }
    const zoom = t.closest('[data-zoom]');
    if (zoom) { openCompare(+zoom.dataset.zoom); return; }
    const row = t.closest('[data-pick]');
    if (row && !t.closest('a')) { pick(+row.dataset.pick); return; }
    const f = t.closest('[data-finish]');
    if (f) { setFinish(f.dataset.finish); return; }
    const act = t.closest('#item [data-act]');
    if (!act) return;
    const what = act.dataset.act;
    if (what === 'confirm') confirmCard();
    else if (what === 'skip') skip();
    else if (what === 'itemmore') itemMenu(act);
    else if (what === 'photo') openPhoto(current());
    else if (what === 'reprocess') askReprocess(current());
    else if (what === 'delete') askDelete(current());
    else if (what === 'find') search(act.dataset.q);
  });

  // Keys: 1–9 pick, F the next finish, Z compare, Enter confirm, S skip, J and K move.
  addEventListener('keydown', e => {
    if (e.target.matches?.('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
    if (comparing()) {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); stepCompare(e.key === 'ArrowRight' ? 1 : -1); }
      else if (e.key === 'Enter' && !e.target.closest('button')) { e.preventDefault(); pickCompared(); }
      return;
    }
    if (document.querySelector('.scrim, .popover') || !current()) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    const p = current();
    // The keys that decide act only where the page offers the decision.
    const offered = !!$('item').querySelector('.cands');
    if (/^[1-9]$/.test(key)) { if (offered) pick(+key - 1); }
    else if (key === 'Enter') {
      if (e.target.closest('button, a')) return;
      e.preventDefault();
      if (offered) confirmCard();
    } else if (key === 's') { if ($('item').querySelector('[data-act=skip]')) skip(); }
    else if (key === 'z') { if (offered) openCompare(pickIndex(p)); }
    else if (key === 'f') { if (offered) cycleFinish(); }
    else if (key === 'j' || key === 'ArrowDown') { e.preventDefault(); step(1); }
    else if (key === 'k' || key === 'ArrowUp') { e.preventDefault(); step(-1); }
  });

  // On a phone a swipe across the compare sheet steps through the printings, as ‹ › do.
  let swipe = null;
  document.addEventListener('touchstart', e => { swipe = e.target.closest('.cmp') ? e.touches[0].clientX : null; }, { passive: true });
  document.addEventListener('touchend', e => {
    if (swipe == null) return;
    const dx = e.changedTouches[0].clientX - swipe;
    swipe = null;
    if (Math.abs(dx) > 40) stepCompare(dx < 0 ? 1 : -1);
  }, { passive: true });
  phone.addEventListener('change', render);
  DD.peek($('item'), PEEKS);

  refresh();
  loadUsage();
  // A photo being read is re-checked until it is read; a photo added elsewhere is found.
  setInterval(() => { for (const p of PHOTOS) if (p.border_status === 'processing') recheck(p.id); }, 3000);
  setInterval(refresh, 20000);
  setInterval(loadUsage, 30000);
})();
