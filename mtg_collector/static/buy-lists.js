/* Buy Missing list formatting, shared by collection.html and cube.html. */

// TCGplayer answers a Mass Entry link over 8,192 bytes of path and query with a
// CloudFront 414 page. The browser sends `'` as %27 (WHATWG query encoding), so each
// line is measured as sent, and the wishlist is split in order into as few links as fit.
const TCG_MASS_ENTRY = 'https://www.tcgplayer.com/massentry?productline=Magic&c=';
const TCG_MAX_PATH_QUERY_BYTES = 8192;
function splitTCGMassEntry(lines) {
  const base = TCG_MASS_ENTRY.slice('https://www.tcgplayer.com'.length);
  const parts = [];
  const tooLong = [];
  let cur = [];
  let size = base.length;
  for (const line of lines) {
    const enc = encodeURIComponent(line).replace(/'/g, '%27');  // all ASCII: length = bytes
    if (base.length + enc.length > TCG_MAX_PATH_QUERY_BYTES) { tooLong.push(line); continue; }
    const add = enc.length + (cur.length ? 2 : 0);  // the `||` separator
    if (cur.length && size + add > TCG_MAX_PATH_QUERY_BYTES) {
      parts.push(cur.join('||'));
      cur = [];
      size = base.length;
    }
    size += enc.length + (cur.length ? 2 : 0);
    cur.push(enc);
  }
  if (cur.length) parts.push(cur.join('||'));
  return { urls: parts.map(c => TCG_MASS_ENTRY + c), tooLong };
}


function buildCKList(cards) {
  return cards.map(c => `1 ${(c.name || '').split(' // ')[0]}`).join('\n');
}

// One line per (front face, set), the form Mass Entry was seen to resolve:
// `N <front face> [<SET>]`. No collector number: Scryfall's suffixes (★, a, s) are not TCGplayer's.
function buildTCGList(cards) {
  const lines = new Map();
  for (const c of cards) {
    const name = (c.name || '').split(' // ')[0];
    const line = c.set_code ? `${name} [${c.set_code.toUpperCase()}]` : name;
    lines.set(line, (lines.get(line) || 0) + 1);
  }
  return [...lines].map(([line, n]) => `${n} ${line}`).join('\n');
}


// Fill `note` with the "too long for one link" parts, as the wishlist panel shows them.
function renderTcgParts(note, urls, tooLong) {
  note.replaceChildren();
  note.hidden = urls.length < 2 && !tooLong.length;
  if (urls.length > 1) {
    note.append(`Too long for one TCGplayer link (${urls.length} parts, in order): `);
    urls.forEach((u, i) => {
      const a = document.createElement('a');
      a.href = u;
      a.target = '_blank';
      a.rel = 'noopener';
      a.textContent = `Part ${i + 1}`;
      note.append(i ? ', ' : '', a);
    });
  }
  if (tooLong.length) {
    note.append(` Too long for any link, not opened: ${tooLong.join('; ')}`);
  }
}

async function copyAndOpen(text, url) {
  await navigator.clipboard.writeText(text);
  window.open(url, '_blank');
}
