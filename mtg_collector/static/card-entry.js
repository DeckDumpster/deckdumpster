/* card-entry.js — the one card-name field and its dropdown (sp-0xolvf).
 *
 * cardEntry(input, {search, onPick, listId}) gives `input` the field every page shares.
 * `search(text, input)` runs on every keystroke, and on focus unless the text is the
 * input's prefilled value, and returns (or resolves
 * to) the rows, or `{rows, note}` where the note is a line that cannot be picked. A row is
 * `{label, hint?, cat?}`, or, for a card, `{label, image, set, owned, ownedWord?}` (the count reads "owned" unless said); `key` names it in
 * the markup. A row's `actions` (`[{id, label}]`) are buttons on it. `onPick(row, action)` gets the
 * row the person chose, and the button's id when they pressed one.
 *
 * Arrow keys move, Tab and Enter accept (Tab takes the first when nothing is highlighted;
 * Enter with nothing highlighted is left to the page), Escape and leaving the field close,
 * and a mouse press picks. A handler on the same input that also acts on Enter must be
 * added after cardEntry() and skip `defaultPrevented` events.
 *
 * Returns {refresh, hide}.
 */
function cardEntry(input, {search, onPick, listId}) {
  let wrap = input.parentElement;
  if (!wrap.classList.contains('card-entry')) {
    wrap = document.createElement('div');
    wrap.className = 'card-entry';
    input.replaceWith(wrap);
    wrap.append(input);
  }
  const list = document.createElement('div');
  list.className = 'ac-dropdown';
  if (listId) list.id = listId;
  wrap.append(list);
  input.setAttribute('autocomplete', 'off');

  let rows = [];
  let active = -1;
  let run = 0;        // the newest search; an older answer is dropped
  let stale = false;  // the rows on screen answer an earlier text
  let blurTimer = null;

  const isOpen = () => list.classList.contains('open');

  function highlight(index) {
    active = index;
    list.querySelectorAll('.ac-item').forEach((el, i) => {
      el.classList.toggle('active', i === active);
      if (i === active) el.scrollIntoView({block: 'nearest'});
    });
  }

  function hide() {
    run++;
    rows = [];
    active = -1;
    stale = false;
    list.classList.remove('open');
    list.replaceChildren();
  }

  function span(cls, text) {
    const el = document.createElement('span');
    el.className = cls;
    el.textContent = text;
    return el;
  }

  function rowElement(row, i) {
    const el = document.createElement('div');
    el.className = 'ac-item';
    el.dataset.i = i;
    if (row.key != null) el.dataset.key = row.key;
    if (row.owned === undefined) {
      el.append(span('ac-label', row.label));
      if (row.hint) el.append(span('ac-hint', row.hint));
      if (row.cat) el.append(span('ac-cat', row.cat));
      return el;
    }
    el.classList.add('ac-card');
    if (row.image) {
      const img = document.createElement('img');
      img.className = 'ac-img';
      img.loading = 'lazy';
      img.alt = '';
      img.src = row.image;
      el.append(img);
    }
    const meta = span('ac-meta', '');
    meta.append(span('ac-set', row.set), span('ac-owned', `${row.owned} ${row.ownedWord || 'owned'}`));
    const text = span('ac-text', '');
    text.append(span('ac-label', row.label), meta);
    el.append(text);
    if (row.actions) {
      const actions = span('ac-actions', '');
      for (const {id, label} of row.actions) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `ac-action ${id}`;
        button.dataset.action = id;
        button.textContent = label;
        actions.append(button);
      }
      el.append(actions);
    }
    return el;
  }

  function render(result) {
    const {rows: next, note} = Array.isArray(result) ? {rows: result} : result;
    rows = next;
    active = -1;
    stale = false;
    const elements = rows.map(rowElement);
    if (note) {
      const line = document.createElement('div');
      line.className = 'ac-note';
      line.textContent = note;
      elements.unshift(line);
    }
    list.replaceChildren(...elements);
    list.classList.toggle('open', elements.length > 0);
  }

  async function refresh() {
    const mine = ++run;
    stale = true;
    highlight(-1);
    let result, failure;
    try {
      result = await search(input.value, input);
    } catch (e) {
      failure = e;
    }
    if (mine !== run || document.activeElement !== input) return;
    // A failed search replaces the earlier text's rows, which must not stay pickable.
    render(failure ? {rows: [], note: `Search failed: ${failure.message}`} : result);
  }

  function pick(index, action) {
    const row = rows[index];
    hide();
    onPick(row, action);
  }

  input.addEventListener('input', refresh);
  input.addEventListener('focus', () => {
    clearTimeout(blurTimer);
    // A value the page filled in is not a search the person asked for: focusing it
    // opens nothing, so tabbing past it cannot pick.
    if (!input.value || input.value !== input.defaultValue) refresh();
  });
  input.addEventListener('blur', () => { blurTimer = setTimeout(hide, 150); });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      hide();
    } else if (!isOpen()) {
      return;
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (!stale) highlight(Math.min(active + 1, rows.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (!stale) highlight(Math.max(active - 1, -1));
    } else if (e.key === 'Tab' || e.key === 'Enter') {
      if (stale) return;
      const index = active >= 0 ? active : (e.key === 'Tab' && rows.length ? 0 : -1);
      if (index < 0) return;
      e.preventDefault();
      pick(index);
    }
  });

  list.addEventListener('mousedown', (e) => {
    e.preventDefault();  // keep the field focused
    const item = e.target.closest('.ac-item');
    if (item) pick(Number(item.dataset.i), e.target.closest('.ac-action')?.dataset.action);
  });

  return {refresh, hide};
}

/* Printings by card name, for the pages that pick one printing: the whole catalogue,
 * or one set when `setCode` (a code or a name) is given. With `imageId` and `cardIdx`
 * the server also keeps the matches as that ingest image's candidates. */
async function findPrintings(query, {setCode, imageId, cardIdx} = {}) {
  const body = {query};
  if (setCode) body.set_code = setCode;
  if (imageId !== undefined) Object.assign(body, {image_id: imageId, card_idx: cardIdx});
  const res = await fetch('/api/ingest2/search-card', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json()).error);
  return (await res.json()).candidates;
}

/* The findPrintings() search as cardEntry() rows. `byFinish` gives one row per finish,
 * each card carrying it as `_finish`. */
async function searchPrintings(text, {setCode, byFinish} = {}) {
  const query = text.trim();
  if (query.length < 2) return [];
  let cards = await findPrintings(query, {setCode});
  if (byFinish) {
    cards = cards.flatMap(c => (c.finishes.length ? c.finishes : ['nonfoil'])
      .map(finish => ({...c, _finish: finish})));
  }
  if (!cards.length) return {rows: [], note: 'No results found'};
  return cards.map(c => ({
    key: c.printing_id,
    label: c.name,
    image: c.image_uri,
    set: `${c.set_code.toUpperCase()} #${c.collector_number}` + (byFinish ? ` · ${c._finish}` : ''),
    owned: c.owned,
    card: c,
  }));
}
