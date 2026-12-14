// Component census of the live site, for the UI rebuild's interface inventory.
//
// Set window.__censusPages = [[name, path], ...], then paste this into a page on
// https://magic.dumpster.cards. It loads every page in a same-origin iframe at
// desktop (1440x900) and phone (390x844) size and builds window.__census:
//
//   pages[name][viewport]: stylesheets, inline <style> blocks, document height,
//                          card rows/tiles in total and starting above the fold
//   kinds:   every distinct visual variant of button, field, select, heading,
//            badge and table (desktop), keyed by computed style, with a count,
//            the pages it appears on and sample labels
//   colours: every distinct computed colour, with how often it is used
//   fonts:   every distinct font-size/weight pair of text
//
// window.__censusDone turns true when it finishes. Copy JSON.stringify(__census)
// to inventory/census.json. (Chrome refuses posting from the site to a localhost
// server, so the result is read back rather than uploaded.)
(async () => {
  const SIZES = [['desktop', 1440, 900], ['phone', 390, 844]];
  const out = { pages: {}, kinds: {}, colours: {}, fonts: {} };
  window.__census = out; window.__censusDone = false;

  const role = (el) => {
    const t = el.tagName;
    if (t === 'BUTTON' || (t === 'INPUT' && /^(button|submit|reset)$/.test(el.type))) return 'button';
    if (t === 'A' && /btn|button/i.test(el.className)) return 'button';
    if (t === 'SELECT') return 'select';
    if (t === 'TEXTAREA' || (t === 'INPUT' && /^(text|search|number|email|url|date|password)$/.test(el.type || 'text'))) return 'field';
    if (/^H[1-4]$/.test(t)) return t.toLowerCase();
    if (t === 'TABLE') return 'table';
    return null;
  };
  const clear = (c) => !c || c === 'rgba(0, 0, 0, 0)' || c === 'transparent';
  const isBadge = (el, cs, win) => {
    if (el.children.length || role(el) || el.tagName === 'A') return false;
    const txt = el.textContent.trim();
    if (!txt || txt.length > 24 || clear(cs.backgroundColor) || !(parseFloat(cs.borderRadius) > 0)) return false;
    return /inline/.test(cs.display) && win.getComputedStyle(el.parentElement).backgroundColor !== cs.backgroundColor;
  };
  const sig = (r, cs) => [r, cs.fontSize, cs.fontWeight, `${cs.paddingTop} ${cs.paddingRight}`, cs.borderRadius,
    cs.backgroundColor, cs.color, `${cs.borderTopWidth} ${cs.borderTopColor}`, cs.textTransform].join(' | ');

  const census = (name, vp, doc, win, fold) => {
    const all = vp === 'desktop';
    for (const el of doc.body.querySelectorAll('*')) {
      const rect = el.getBoundingClientRect();
      if (!rect.width || !rect.height) continue;
      const cs = win.getComputedStyle(el);
      if (cs.visibility === 'hidden' || !all) continue;
      for (const c of [cs.color, cs.backgroundColor, cs.borderTopWidth !== '0px' && cs.borderTopColor])
        if (!clear(c)) out.colours[c] = (out.colours[c] || 0) + 1;
      if ([...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) {
        const f = `${cs.fontSize} ${cs.fontWeight}`; out.fonts[f] = (out.fonts[f] || 0) + 1;
      }
      let r = role(el);
      if (!r && isBadge(el, cs, win)) r = 'badge';
      if (!r) continue;
      const k = sig(r, cs);
      const label = (r === 'field' ? el.placeholder : r === 'table' ? '' : (el.value || el.textContent || el.getAttribute('aria-label') || ''))
        .trim().replace(/\s+/g, ' ').slice(0, 32);
      const kind = out.kinds[k] ||= { role: r, count: 0, pages: [], labels: [] };
      kind.count++;
      if (!kind.pages.includes(name)) kind.pages.push(name);
      if (kind.labels.length < 4 && label && !kind.labels.includes(label)) kind.labels.push(label);
    }
    const rows = [...doc.querySelectorAll('.card-row, .card-tile, .tile, tbody tr')];
    (out.pages[name] ||= {})[vp] = {
      stylesheets: [...doc.querySelectorAll('link[rel=stylesheet]')].map(l => l.getAttribute('href').replace(/^\/static\//, '')),
      inlineStyles: doc.querySelectorAll('style').length,
      height: doc.documentElement.scrollHeight,
      rows: rows.length,
      rowsAboveFold: rows.filter(e => { const b = e.getBoundingClientRect(); return b.height && b.top < fold; }).length,
    };
  };

  const host = document.createElement('iframe');
  document.body.replaceChildren(host);
  for (const [vp, w, h] of SIZES) {
    host.style.cssText = `width:${w}px;height:${h}px;border:0;display:block`;
    for (const [name, path] of window.__censusPages) {
      await new Promise(res => { host.onload = res; host.src = path; });
      await new Promise(res => setTimeout(res, 3500));
      try { census(name, vp, host.contentDocument, host.contentWindow, h); }
      catch (e) { (out.pages[name] ||= {})[vp] = { error: String(e) }; }
    }
  }
  window.__censusDone = true;
})();
