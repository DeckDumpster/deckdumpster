// Add photos: the camera or files, and each photo's progress until it is filed. The server's
// list is every photo not yet in the collection; the ones still uploading are held here.

(() => {
  const $ = id => document.getElementById(id);
  const esc = DD.esc;
  const phone = matchMedia('(max-width: 599px)');
  // label, badge, still being worked on
  const STATE = {
    uploading: ['Uploading', 'badge', true], reading: ['Reading', 'badge-accent', true],
    off: ['Recognition off', 'badge-warn', false], ready: ['Ready', 'badge-ok', false],
    skipped: ['Skipped', 'badge', false], failed: ['No card found', 'badge-danger', false],
    error: ['Not read', 'badge-danger', false],
  };
  // The live view needs a secure page; without one the phone's own camera takes the photo.
  const LIVE = !!navigator.mediaDevices?.getUserMedia;

  let STORED = [];     // /api/ingest2/recent, newest first
  let SENDING = [];    // {name, url} not yet answered, newest first
  let stream = null;
  let taken = 0;       // since the camera was opened
  let shot = 0;        // names camera photos apart
  let loaded = false;
  let drawn = '';
  const collisions = new Set();
  let refusal = '';
  let collisionTimer;

  async function getJson(url) {
    const res = await fetch(url);
    const body = await res.json();
    if (!res.ok) throw new Error(body.error);
    return body;
  }

  async function refresh() {
    STORED = await getJson('/api/ingest2/recent');
    loaded = true;
    render();
  }

  function state(photo) {
    if (photo.border_status === 'recognition_off') return 'off';
    if (photo.border_status === 'processing') return 'reading';
    if (photo.cards[0]?.state === 'skipped') return 'skipped';
    if (photo.no_card_found) return 'failed';
    if (photo.border_status === 'error') return 'error';
    return 'ready';
  }

  // ── Drawing ────────────────────────────────────────────────
  const photos = () => [
    ...SENDING.map(p => ({ name: p.name, url: p.url, state: 'uploading' })),
    ...STORED.map(p => ({ id: p.id, name: p.filename, url: p.image_url, state: state(p) })),
  ];

  function renderHead(list) {
    const n = list.length;
    const busy = list.filter(p => STATE[p.state][2]).length;
    const ready = list.filter(p => p.state === 'ready').length;
    const stats = n ? [{ value: n, label: 'added' }] : [{ label: 'Photograph cards, or drop photos, to add them to the collection.' }];
    if (busy) stats.push({ label: `${busy} reading` });
    if (ready) stats.push({ label: `${ready} ready to review` });
    const review = { label: ready ? `Review ${ready} →` : 'Review →', href: '/recent', primary: ready > 0 };
    DD.pageHeader($('head'), {
      title: 'Add photos', stats, actions: [review],
      more: [
        { label: 'Add by corners…', href: '/ingest-corners' }, { label: 'Import a card list…', href: '/import?k=list' },
        { label: 'Add by number…', href: '/import?k=ids' }, { label: 'Import an order…', href: '/import?k=order' },
        '-',
        // On a phone ⋯ already holds the header's own Review.
        ...(phone.matches ? [] : [{ label: 'Review', href: '/recent' }]),
        { label: 'Batches', href: '/batches' },
      ],
    });
  }

  function renderShots(list) {
    const ready = list.filter(p => p.state === 'ready').length;
    $('shots').innerHTML = `<h2>Added <span class="muted">newest first · kept until reviewed</span></h2>${list.length
      ? `<div class="shotgrid">${list.map(p => {
        const [label, badge, busy] = STATE[p.state];
        return `<figure class="shot${busy ? ' busy' : ''}" title="${esc(p.name)}"><img src="${esc(p.url)}" alt="${esc(p.name)}">${busy ? '<span class="spin"></span>' : ''}
          <span class="st"><span class="badge ${badge}">${label}</span></span>${p.id == null ? '' : `<button type="button" class="x" data-del="${p.id}" aria-label="Delete ${esc(p.name)}">✕</button>`}</figure>`;
      }).join('')}</div>${ready ? `<a class="btn btn-primary next" href="/recent">Review ${ready} →</a>` : ''}`
      : '<p class="nothing">Nothing waiting. Photos you add stay here while they are read, and move to Review when they are.</p>'}`;
  }

  // Photos are drawn again only when something about them changed, so a re-check leaves focus alone.
  function render() {
    const list = photos();
    const key = JSON.stringify([list, loaded, phone.matches]);
    if (key === drawn) return;
    drawn = key;
    renderHead(list);
    if (loaded || list.length) renderShots(list);
  }

  // The camera is drawn only when it opens or closes, so a photo's progress never restarts it.
  function renderCapture() {
    $('cam').innerHTML = stream
      ? `<div class="viewfinder"><video id="video" autoplay playsinline muted></video><div class="guide"></div><span class="badge count">${taken} taken</span>
          <div class="bar"><span class="side"></span><button type="button" class="shutter" data-act="shoot" aria-label="Take photo"></button><button type="button" class="btn" data-act="stopcam">Done</button></div></div>`
      : `<div class="drop" id="drop" data-act="choose"><div><p><b class="not-phone">Drop photos here</b><b class="only-phone">Photograph a card</b></p>
          <p class="tip desk">or choose files: JPEG, PNG or WebP, as many as you like</p>
          <div class="btns"><button type="button" class="btn btn-primary" data-act="camera">${phone.matches ? 'Open camera' : 'Use camera'}</button><button type="button" class="btn" data-act="choose">Choose files…</button></div></div></div>`;
    if (stream) $('video').srcObject = stream;
  }

  function renderWarnings() {
    const lines = [];
    if (refusal) lines.push(esc(refusal));
    if (collisions.size) lines.push(`Already added: <b>${esc([...collisions].join(', '))}</b>. Rename it or delete the stored one first.`);
    $('warnings').innerHTML = lines.map(l => `<div class="banner">${l}</div>`).join('');
  }

  // ── Adding photos ──────────────────────────────────────────
  // One request a photo, one at a time, so each shows its own progress.
  let queue = Promise.resolve();
  function add(files) {
    const hint = $('set-hint').value.trim();
    refusal = '';
    renderWarnings();
    for (const file of files) {
      if (!/\.(jpe?g|png|webp)$/i.test(file.name)) { DD.toast(`${file.name} is not a JPEG, PNG or WebP`); continue; }
      const sending = { name: file.name, url: URL.createObjectURL(file) };
      SENDING.unshift(sending);
      queue = queue.then(() => upload(file, hint, sending));
    }
    render();
  }

  // A refusal is shown in the server's own words.
  async function upload(file, hint, sending) {
    const form = new FormData();
    form.append('files', file);
    if (hint) form.append('set_hint', hint);
    const res = await fetch('/api/ingest2/upload', { method: 'POST', body: form });
    const data = await res.json();
    if (res.ok) {
      for (const name of data.collisions) collisions.add(name);
      if (data.collisions.length) {
        clearTimeout(collisionTimer);
        collisionTimer = setTimeout(() => { collisions.clear(); renderWarnings(); }, 8000);
      }
      await refresh();
    } else refusal = data.error;
    SENDING = SENDING.filter(p => p !== sending);
    URL.revokeObjectURL(sending.url);
    renderWarnings();
    render();
  }

  async function remove(id) {
    const name = STORED.find(p => p.id === id)?.filename;
    const res = await fetch('/api/ingest2/delete', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ image_id: id }) });
    if (!res.ok) { DD.toast((await res.json()).error); return; }
    DD.toast(`Deleted ${name}`);
    await refresh();
  }

  // ── Camera ─────────────────────────────────────────────────
  async function camera() {
    if (!LIVE) { $('snap').click(); return; }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment', width: { ideal: 1920 }, height: { ideal: 1080 } } });
    } catch (e) {
      DD.toast(`Camera error: ${e.message}`);
      return;
    }
    taken = 0;
    renderCapture();
  }

  function stopCamera() {
    stream.getTracks().forEach(t => t.stop());
    stream = null;
    renderCapture();
  }

  function shoot() {
    const video = $('video'), canvas = document.createElement('canvas');
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    canvas.getContext('2d').drawImage(video, 0, 0);
    canvas.toBlob(blob => {
      if (!blob) return;
      shot++;
      taken++;
      const count = document.querySelector('.viewfinder .count');
      if (count) count.textContent = `${taken} taken`;
      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      add([new File([blob], `camera_${stamp}_${shot}.jpg`, { type: 'image/jpeg' })]);
    }, 'image/jpeg', 0.92);
  }

  // ── Wiring ─────────────────────────────────────────────────
  for (const id of ['files', 'snap']) $(id).addEventListener('change', e => { add(e.target.files); e.target.value = ''; });
  document.addEventListener('dragover', e => { e.preventDefault(); $('drop')?.classList.add('over'); });
  document.addEventListener('dragleave', e => { if (!e.relatedTarget) $('drop')?.classList.remove('over'); });
  document.addEventListener('drop', e => { e.preventDefault(); $('drop')?.classList.remove('over'); add(e.dataTransfer.files); });
  document.addEventListener('click', e => {
    const del = e.target.closest('[data-del]');
    if (del) { remove(+del.dataset.del); return; }
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'choose') $('files').click();
    else if (act === 'camera') camera();
    else if (act === 'stopcam') stopCamera();
    else if (act === 'shoot') shoot();
  });
  addEventListener('keydown', e => {
    if (!stream || (e.key !== ' ' && e.key !== 'Enter') || e.target.closest('input, button, a') || document.querySelector('.scrim, .popover')) return;
    e.preventDefault();
    shoot();
  });
  phone.addEventListener('change', () => { renderCapture(); render(); });

  renderCapture();
  render();
  refresh();
  // A photo being read is watched until it is read; one added elsewhere is found.
  setInterval(() => { if (STORED.some(p => p.border_status === 'processing')) refresh(); }, 3000);
  setInterval(refresh, 20000);
})();
