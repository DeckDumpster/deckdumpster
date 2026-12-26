/* shared-add-copy.js — The one way a page adds a copy by hand.
   Depends on globals esc and parseJsonField, looked up when called.
   Paired with shared-add-copy.css.

   The finish is chosen from the printing's own `finishes` (preselected only
   when there is one), and the server refuses a choice it does not offer.  A
   page with one-click targets of its own (the set page's and the boosters' finish
   pips) takes the condition list and the copy queue from here. */

/* The conditions the schema accepts; the first is the default. */
const ADD_COPY_CONDITIONS = ['Near Mint', 'Lightly Played', 'Moderately Played',
                             'Heavily Played', 'Damaged'];

/* A finish is named by the printing's data; this only capitalises it. */
function finishLabel(finish) {
  return finish.charAt(0).toUpperCase() + finish.slice(1);
}

function conditionSelectHtml(id, selected) {
  const options = ADD_COPY_CONDITIONS.map(c =>
    `<option value="${esc(c)}"${c === selected ? ' selected' : ''}>${esc(c)}</option>`
  ).join('');
  return `<select id="${id}" aria-label="Condition">${options}</select>`;
}

/* POST one add. Returns {ok: true, result} or {ok: false, message}. */
async function postAddCopy(body) {
  try {
    const res = await fetch('/api/collection', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    const result = await res.json();
    if (!res.ok) return {ok: false, message: result.error || `HTTP ${res.status}`};
    return {ok: true, result};
  } catch (err) {
    return {ok: false, message: 'Network error'};
  }
}

/* One step of a printing's finish: +1 adds a copy, -1 removes one. Steps on the
   same (printing, finish) go out one at a time: a minus sent before the plus
   ahead of it has landed would ask for copies the server does not have yet.
   Returns (printing_id, finish, delta, addBody) -> {ok, result?, message?}. */
function createCopyQueue() {
  const waiting = new Map();
  return async function step(printingId, finish, delta, addBody) {
    const key = `${printingId}:${finish}`;
    const prev = waiting.get(key) ?? Promise.resolve();
    let settle;
    waiting.set(key, new Promise(r => (settle = r)));
    try {
      await prev;
      return await (delta > 0
        ? postAddCopy({printing_id: printingId, finish, ...addBody})
        : removeNewestCopy(printingId, finish));
    } finally {
      settle();
    }
  };
}

/* There is no "remove one copy of this printing" endpoint and there should not
   be one: a copy is a row with its own condition, price, order and history, so
   the copy to remove has to be named. Name the most recently acquired one of
   that finish (/api/collection/copies orders by acquired_at DESC), which is the
   copy a plus step just added, so a mis-step undoes itself. */
async function removeNewestCopy(printingId, finish) {
  const p = new URLSearchParams({printing_id: printingId, finish, status: 'owned'});
  try {
    const res = await fetch(`/api/collection/copies?${p}`);
    const copies = await res.json();
    if (!res.ok) return {ok: false, message: copies.error || `HTTP ${res.status}`};
    if (!copies.length) return {ok: false, message: 'No copy to remove'};

    const del = await fetch(`/api/collection/${copies[0].id}?confirm=true`, {method: 'DELETE'});
    const body = await del.json();
    if (!del.ok) return {ok: false, message: body.error || `HTTP ${del.status}`};
    return {ok: true};
  } catch (err) {
    return {ok: false, message: 'Network error'};
  }
}

/* The card modal's place on a page whose cards carry `owned`, [{finish, qty}]: this printing's
   copies, and a stepper for each finish it comes in.
   cond() the condition a new copy gets; error() why the last step failed, or nothing;
   step(finish, delta) makes one; marks and more are html, act(name) runs a button in more. */
function finishPlace(card, {cond, error, step, marks = '', more = () => '', act = () => {}}) {
  const label = f => ({nonfoil: 'Non-foil', foil: 'Foil', etched: 'Etched'})[f] || f;
  const stepper = ({finish, qty}) => `<span>${esc(label(finish))} <span class="stepper"><button type="button" data-act="drop-${esc(finish)}" aria-label="One fewer ${esc(finish)}"${qty ? '' : ' disabled'}>−</button><span class="num" data-count="${esc(finish)}">${qty}</span><button type="button" data-act="take-${esc(finish)}" aria-label="One more ${esc(finish)}">+</button></span></span>`;
  return {
    title: 'Your copies',
    copies: all => all.filter(c => c.printing_id === card.printing_id).map(copy => ({copy})),
    stats: rows => `${rows.length ? `<b>${rows.length}</b>` : ''}${marks}`,
    controls: () => `${card.owned.map(stepper).join('')}<span>added in ${esc(cond())}</span>${more()}${error() ? `<span class="err" role="alert">${esc(error())}</span>` : ''}`,
    act: (name, copy, button, write) => {
      const [, verb, finish] = name.match(/^(take|drop)-(.+)$/) || [];
      return verb ? write(() => step(finish, verb === 'take' ? 1 : -1)) : act(name);
    },
  };
}

/* What the store now holds of a card, after a write in its modal: each of the page's cards is
   given its printing's copies, and `added` ("printing|finish" -> copies this visit added) counts
   the ids in visitIds that are still there. */
async function recountCopies(card, cards, {added, visitIds}, hold = (c, change) => change()) {
  const {printings} = await DD.fetchJson(`/api/card/page?set=${encodeURIComponent(card.set_code)}&cn=${encodeURIComponent(card.cn ?? card.collector_number)}`, undefined, 'your copies');
  const held = new Map(printings.map(p => [p.printing_id, p.copies.filter(c => c.status === 'owned')]));
  for (const c of cards) {
    const copies = held.get(c.printing_id);
    if (copies) hold(c, () => { for (const o of c.owned) o.qty = copies.filter(x => x.finish === o.finish).length; });
  }
  for (const key of added.keys()) {
    const [printing, finish] = key.split('|');
    if (held.has(printing)) added.set(key, held.get(printing).filter(x => x.finish === finish && visitIds.has(x.id)).length);
  }
}

/* Open the add form for `card` in `container`, or close it if it is open.
   card needs printing_id and finishes; onAdded(result, body) runs after a
   success, with what the server answered and what was posted. */
function toggleAddCopyForm(container, card, {onAdded}) {
  if (container.querySelector('.add-collection-form')) {
    container.innerHTML = '';
    return;
  }
  const finishes = parseJsonField(card.finishes);
  const placeholder = finishes.length === 1 ? '' : '<option value="">Finish…</option>';
  const today = new Date().toISOString().slice(0, 10);
  container.innerHTML = `<div class="add-collection-form">
    <select id="add-finish" aria-label="Finish">${placeholder}${finishes.map(f =>
      `<option value="${esc(f)}">${esc(finishLabel(f))}</option>`).join('')}</select>
    ${conditionSelectHtml('add-condition', ADD_COPY_CONDITIONS[0])}
    <input type="number" step="1" min="1" id="add-qty" value="1" aria-label="Quantity">
    <input type="date" id="add-date" value="${today}">
    <input type="number" step="0.01" min="0" id="add-price" placeholder="Price">
    <input type="text" id="add-source" placeholder="Source">
    <button type="button" id="add-confirm-btn">Confirm</button>
  </div>`;
  const field = id => container.querySelector(`#${id}`);
  field('add-confirm-btn').addEventListener('click', async () => {
    const confirmBtn = field('add-confirm-btn');
    confirmBtn.disabled = true;
    confirmBtn.textContent = 'Adding...';
    const body = {
      printing_id: card.printing_id,
      condition: field('add-condition').value,
      qty: Number(field('add-qty').value),
      acquired_at: field('add-date').value || today,
    };
    // Left out when unchosen: the server's refusal names the finishes.
    const finish = field('add-finish').value;
    if (finish) body.finish = finish;
    const price = field('add-price').value;
    if (price) body.purchase_price = parseFloat(price);
    const source = field('add-source').value.trim();
    if (source) body.source = source;

    const added = await postAddCopy(body);
    if (!added.ok) {
      alert(added.message);
      confirmBtn.disabled = false;
      confirmBtn.textContent = 'Confirm';
      return;
    }
    container.innerHTML = '';
    onAdded(added.result, body);
  });
}
