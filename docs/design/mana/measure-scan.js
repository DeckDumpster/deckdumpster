// Where the printed card puts a numeral in its mana-cost circle, measured from Scryfall's PNG
// scan, against where mana-font puts the same glyph in a .ms-cost circle on this site.
// The reference is the card itself, not Scryfall's symbol SVGs (they are drawn, not printed).
//
// Paste into the console on any magic.dumpster.cards page, after setting
//   window.SCANS = [{ png: '<cards.scryfall.io png url>', sym: '4', disc: [x0, x1, y0, y1] }, ...]
// sym is the numeral; disc is its circle's box in the scan's pixels, read off a zoomed crop.
// The circle is found by eye, not by code: the disc and the title bar differ by only ~30 levels
// of grey and the drop shadow joins them, so a flood fill takes in the shadow and the bar.
// Aberrant Return (ECC 27, 744x1040 PNG): { sym: '4', disc: [576, 609, 61, 96] }.
// Offsets are % of the circle's diameter,
// +x right, +y down. "box" is the ink's bounding-box centre; "mass" is its ink centroid.
(async () => {
  const lum = (d, i) => (d[i] + d[i + 1] + d[i + 2]) / 3;

  function ink(d, W, cx, cy, r) {
    const pts = [];
    for (let y = Math.floor(cy - r); y < cy + r; y++) for (let x = Math.floor(cx - r); x < cx + r; x++) {
      const l = lum(d, (y * W + x) * 4);
      if (Math.hypot(x + .5 - cx, y + .5 - cy) < r * 0.86 && l < 100) pts.push([x, y, 100 - l]); }
    return pts;
  }

  const stats = (pts, cx, cy, dia) => {
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const b = [Math.min(...xs), Math.max(...xs) + 1, Math.min(...ys), Math.max(...ys) + 1];
    const w = pts.reduce((s, p) => s + p[2], 0);
    const mx = pts.reduce((s, p) => s + p[2] * (p[0] + .5), 0) / w, my = pts.reduce((s, p) => s + p[2] * (p[1] + .5), 0) / w;
    const pc = v => +(100 * v / dia).toFixed(1);
    return { box_dx: pc((b[0] + b[1]) / 2 - cx), box_dy: pc((b[2] + b[3]) / 2 - cy),
             mass_dx: pc(mx - cx), mass_dy: pc(my - cy), h: pc(b[3] - b[2]), w: pc(b[1] - b[0]) };
  };

  // mana-font, drawn the way .ms-cost draws it: 1em glyph advance centred in a 1.3em circle,
  // line box from the live rule, baseline from the font's ascent and descent (960/64 of 1024).
  function font(sym) {
    const probe = document.createElement('i'); probe.className = 'ms ms-' + sym + ' ms-cost';
    document.body.appendChild(probe);
    const cs = getComputedStyle(probe), fs = parseFloat(cs.fontSize);
    const D = parseFloat(cs.width) / fs, LH = parseFloat(cs.lineHeight) / fs;
    const ch = getComputedStyle(probe, '::before').content.replace(/^"|"$/g, ''); probe.remove();
    const N = 600, em = N / D, c = document.createElement('canvas'); c.width = c.height = N;
    const g = c.getContext('2d'); g.font = em + 'px Mana'; g.textAlign = 'center';
    g.fillStyle = '#000'; g.fillText(ch, N / 2, ((LH - 1) / 2 + 960 / 1024) * em);
    const d = g.getImageData(0, 0, N, N).data, pts = [];
    for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) { const a = d[(y * N + x) * 4 + 3]; if (a > 155) pts.push([x, y, a]); }
    return stats(pts, N / 2, N / 2, N);
  }

  const rows = [];
  for (const { png, sym, disc: b } of window.SCANS || []) {
    const img = new Image(); img.crossOrigin = 'anonymous'; img.src = png; await img.decode();
    const W = img.naturalWidth, H = img.naturalHeight, c = document.createElement('canvas');
    c.width = W; c.height = H; const g = c.getContext('2d'); g.drawImage(img, 0, 0);
    const d = g.getImageData(0, 0, W, H).data;
    const cx = (b[0] + b[1]) / 2, cy = (b[2] + b[3]) / 2, dia = ((b[1] - b[0]) + (b[3] - b[2])) / 2;
    const card = stats(ink(d, W, cx, cy, dia / 2), cx, cy, dia), f = font(sym);
    rows.push({ sym, dia, card, font: f,
      font_minus_card: Object.fromEntries(Object.keys(card).map(k => [k, +(f[k] - card[k]).toFixed(1)])) });
  }
  console.log(JSON.stringify(rows, null, 1));
  return rows;
})();
