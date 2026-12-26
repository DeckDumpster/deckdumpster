/* Everything that can be done to one copy: the panel of the copy picked, and its actions.
   The card page and the card modal are the same here.

   DD.card.copyActions({write, find, more}) -> {panel, click, change, dispose, add}
     write(work)        does the write, says a refusal, and reads and draws the page again
     find(id)           the copy of that id as the server gives it, and the card's oracle_id
     panel(copy, finishes)  html of the picked copy's panel; finishes are its printing's
     click(e), change(e)    the panel's own events, handled: true if it was one of them
     more(copy)?        items a page adds to a copy's ⋯ menu
     dispose(copy, status)  asks for the price or a note, then changes its status
     add({name, printing_id, finishes})  asks what the new copy is, then adds it */
(function () {
  const esc = DD.esc;
  const ACTIVE = ['owned', 'listed'];   // what can be placed, refinished and reprinted
  const HELD = ['owned', 'ordered', 'listed'];
  const PLACES = { deck: 'decks', binder: 'binders', box: 'boxes' };
  const FINISH = { nonfoil: 'Non-foil', foil: 'Foil', etched: 'Etched' };
  const request = (url, method = 'GET', body, what = 'that') =>
    DD.fetchJson(url, { method, ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) }, what);

  // A form whose button sends its fields; danger for one that takes something away.
  function form(title, body, submit, onSubmit, danger = false) {
    const sheet = DD.sheet(`<form class="sheet-form"><h2>${esc(title)}</h2>${body}
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button type="submit" class="btn ${danger ? 'btn-danger' : 'btn-primary'}">${esc(submit)}</button></div></form>`);
    sheet.el.querySelector('form').addEventListener('submit', e => {
      e.preventDefault();
      const fields = e.target.elements;
      sheet.close();
      onSubmit(fields);
    });
    return sheet;
  }

  function historyLines(events) {
    const where = (e, end) => ['deck', 'binder', 'box'].filter(k => e[`${end}_${k}_name`]).map(k => `${k} ${e[`${end}_${k}_name`]}`)[0];
    return events.map(e => {
      let text;
      if (e.type === 'status') text = `${e.from_status || '?'} → ${e.to_status || '?'}`;
      else {
        const from = where(e, 'from'), to = where(e, 'to');
        text = from && to ? `Moved from ${from} to ${to}`
          : to ? `Added to ${to.replace(' ', ': ')}${e.to_zone && e.to_deck_name ? ` (${e.to_zone})` : ''}`
            : from ? `Removed from ${from.replace(' ', ': ')}` : 'Movement';
      }
      const note = e.note && !text.includes(e.note) ? ` — ${e.note}` : '';
      return `<div class="${e.type}"><span class="date">${esc(new Date(e.changed_at).toLocaleDateString())}</span>${esc(text + note)}</div>`;
    }).join('') || '<div>No history</div>';
  }

  const select = (attributes, options, chosen) => `<select class="select" ${attributes}>${options.map(([value, label]) =>
    `<option value="${esc(value)}"${value === chosen ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select>`;
  const CONDITIONS = ['Near Mint', 'Lightly Played', 'Moderately Played', 'Heavily Played', 'Damaged'].map(c => [c, c]);
  const finishOptions = finishes => finishes.map(f => [f, FINISH[f] || f]);

  DD.card.copyActions = ({ write, find, more = () => [] }) => {
    const setStatus = (id, status, extra = {}) => write(() => request(`/api/collection/${id}/dispose`, 'POST', { new_status: status, ...extra }));
    function dispose(copy, status) {
      const label = copyStatusLabel(copy.status, status);
      form(`Copy #${copy.id}: ${label}`,
        `${status === 'sold' ? '<label><span class="label">Sale price</span><input class="field" name="price" type="number" step="0.01" min="0"></label>' : ''}
         <label><span class="label">Note</span><input class="field" name="note" type="text"></label>`, label, fields => setStatus(copy.id, status, {
          ...(fields.price?.value && { sale_price: Number(fields.price.value) }), ...(fields.note.value && { note: fields.note.value }),
        }));
    }

    function add({ name, printing_id, finishes }) {
      const today = new Date().toLocaleDateString('en-CA');
      const field = (label, control) => `<label><span class="label">${label}</span>${control}</label>`;
      form(`Add a copy of ${name}`, `<div class="two">${field('Finish', select('name="finish" required', [...(finishes.length > 1 ? [['', 'Choose…']] : []), ...finishOptions(finishes)]))}${field('Condition', select('name="condition"', CONDITIONS))}
        ${field('Copies', '<input class="field num" name="qty" type="number" min="1" step="1" value="1">')}${field('Paid for each', '<input class="field num" name="price" type="number" min="0" step="0.01">')}
        ${field('Added on', `<input class="field" name="date" type="date" value="${today}">`)}${field('From', '<input class="field" name="source" type="text" placeholder="A shop, a trade…">')}</div>`, 'Add', fields => write(async () => {
        const qty = Number(fields.qty.value) || 1;
        await request('/api/collection', 'POST', { printing_id, finish: fields.finish.value, condition: fields.condition.value, qty, acquired_at: fields.date.value || today,
          ...(fields.price.value && { purchase_price: Number(fields.price.value) }), ...(fields.source.value.trim() && { source: fields.source.value.trim() }) });
        return { said: qty === 1 ? `Added ${name}` : `Added ${qty} copies of ${name}` };
      }));
    }

    // Where a copy can go from where it is, and the request that takes it there.
    async function placeCopy(copy) {
      const at = DD.card.copyOf(copy).where;
      if (at.kind === 'cube') return write(() => request(`/api/cubes/${copy.cube_id}/release`, 'POST', { copy_ids: [copy.id] }));
      const from = PLACES[at.kind] ? at.kind : null;
      const atId = { deck: copy.deck_id, binder: copy.binder_id, box: copy.box_id }[at.kind];
      const kinds = Object.keys(PLACES);
      let placed;
      try {
        placed = Object.fromEntries(await Promise.all(kinds.map(async kind => [kind, await request(`/api/${PLACES[kind]}`, 'GET', undefined, `your ${PLACES[kind]}`)])));
      } catch (e) { DD.toast(e.message); return; }
      const choice = kind => `<label><span class="label">${from ? 'Move' : 'Add'} to ${kind}</span><select class="select" name="${kind}">
        <option value="">—</option>${placed[kind].filter(c => !(kind === from && c.id === atId)).map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('')}
        <option value="__new__">New ${kind}…</option></select></label>`;
      const ids = { collection_ids: [copy.id] };
      const sheet = DD.sheet(`<div class="sheet-form"><h2>Copy #${esc(copy.id)}</h2>
        ${kinds.map(choice).join('')}
        ${from ? `<button type="button" class="btn btn-danger" data-remove>Remove from ${from}</button>` : ''}</div>`);
      const put = (kind, id) => request(`/api/${PLACES[kind]}/${id}/cards${from ? '/move' : ''}`, 'POST', { ...ids, ...(kind === 'deck' && { zone: 'mainboard' }) });
      sheet.el.addEventListener('change', e => {
        const { name: kind, value: id } = e.target;
        if (!id) return;
        sheet.close();
        if (id !== '__new__') { write(() => put(kind, id)); return; }
        form(`New ${kind}`, '<label><span class="label">Name</span><input class="field" name="name" type="text" required autofocus></label>', 'Create',
          fields => write(async () => put(kind, (await request(`/api/${PLACES[kind]}`, 'POST', { name: fields.name.value })).id)));
      });
      sheet.el.querySelector('[data-remove]')?.addEventListener('click', () => {
        sheet.close();
        write(() => request(`/api/${PLACES[from]}/${atId}/cards`, 'DELETE', ids));
      });
    }

    // Refinishing and re-running recognition both take back every copy read from the photo.
    function fromPhoto(copy, action, why) {
      form('Take these cards out?', `<p>Every card read from this copy's photo leaves your collection${why}.</p>`, 'Take them out',
        () => write(() => request(`/api/ingest2/${action}`, 'POST', { image_id: copy.image_id })), true);
    }
    function copyMenu(button, copy) {
      const item = (label, onSelect, danger) => ({ label, onSelect, danger });
      DD.menu(button, [
        ...more(copy),
        ...(HELD.includes(copy.status) ? [item('Change printing…', () => changePrinting(copy))] : []),
        item('History', () => showHistory(copy)),
        ...(copy.image_md5 && copy.image_id ? [
          item('Refinish from photo', () => fromPhoto(copy, 'refinish', ', so you can fix the finish')),
          item('Re-run recognition', () => fromPhoto(copy, 'reset', ' and reads the photo again'))] : []),
        ...(copy.status_allows_delete ? [item('Delete copy…', () => {
          form(`Delete copy #${copy.id}?`, '<p>It leaves your collection, with its history. This cannot be undone.</p>', 'Delete',
            () => write(() => request(`/api/collection/${copy.id}?confirm=true`, 'DELETE')), true);
        }, true)] : []),
      ]);
    }

    async function changePrinting(copy) {
      let found;
      try { found = await request(`/api/printings/by-oracle/${encodeURIComponent(copy.oracle_id)}`, 'GET', undefined, 'its printings'); } catch (e) { DD.toast(e.message); return; }
      const sheet = DD.sheet(`<h2>Printing of copy #${esc(copy.id)}</h2>${DD.card.printingPicker(found, copy.printing_id)}`);
      sheet.el.addEventListener('click', e => {
        const chosen = e.target.closest('[data-printing]')?.dataset.printing;
        if (!chosen || chosen === copy.printing_id) return;
        sheet.close();
        write(() => request(`/api/collection/${copy.id}`, 'PUT', { printing_id: chosen }));
      });
    }

    // The history opens under the copy's facts, and closes with a second press.
    async function showHistory(copy) {
      const box = document.querySelector(`.copypanel[data-copy="${copy.id}"] .history`);
      if (!box.hidden) { box.hidden = true; return; }
      try {
        box.innerHTML = historyLines((await request(`/api/collection/${copy.id}/history`)).combined);
        box.hidden = false;
      } catch (e) { DD.toast(e.message); }
    }

    function panel(copy, finishes) {
      const shown = DD.card.copyOf(copy), active = ACTIVE.includes(copy.status), held = HELD.includes(copy.status), where = shown.where.kind;
      const last = copy.status_history.at(-1);
      const button = (act, label, cls = '', popup = false) => `<button type="button" class="btn${cls}" data-do="${act}"${popup ? ' aria-haspopup="menu"' : ''}>${label}</button>`;
      const changed = !HELD.includes(copy.status) && last ? [last.changed_at && new Date(last.changed_at).toLocaleDateString(), last.note].filter(Boolean).join(' — ') : '';
      return DD.card.copyPanel(shown, {
        ...(held && {
          finish: finishes.length > 1 ? select('data-edit="finish" aria-label="Finish"', finishOptions(finishes), copy.finish) : null,
          condition: select('data-edit="condition" aria-label="Condition"', CONDITIONS, copy.condition),
          paid: `<input class="field num" type="number" min="0" step="0.01" data-edit="purchase_price" aria-label="Paid" placeholder="—" value="${esc(copy.purchase_price ?? '')}">`,
        }),
        facts: changed ? `<dt>Last change</dt><dd>${esc(changed)}</dd>` : '',
        more: '<div class="history" hidden></div>',
        foot: (copy.status === 'ordered' ? button('receive', 'Mark received', ' btn-primary')
          : active ? button('place', where === 'cube' ? 'Release from cube' : PLACES[where] ? 'Move to…' : 'Put in…', ' btn-primary') : '')
          + button('status', 'Status ▾', '', true) + button('more', '⋯', ' btn-icon', true),
      });
    }
    const picked = target => find(Number(target.closest('.copypanel').dataset.copy));
    function click(e) {
      const step = e.target.closest('.copypanel [data-do]');
      if (!step) return false;
      const copy = picked(step);
      ({
        status: () => DD.menu(step, DD.card.menuItems('status', null, null, copy, k => dispose(copy, k.slice('status-'.length)))),
        more: () => copyMenu(step, copy),
        place: () => placeCopy(copy),
        receive: () => write(() => request(`/api/collection/${copy.id}/receive`, 'POST')),
      })[step.dataset.do]();
      return true;
    }
    function change(e) {
      if (!e.target.matches('.copypanel [data-edit]')) return false;
      const { id } = picked(e.target), field = e.target.dataset.edit, given = e.target.value;
      const value = field !== 'purchase_price' ? given : given === '' ? null : Number(given);
      write(async () => { await request(`/api/collection/${id}`, 'PUT', { [field]: value }); return { said: 'Saved' }; });
      return true;
    }
    return { panel, click, change, dispose, add };
  };
})();
