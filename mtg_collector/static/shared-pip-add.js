/* shared-pip-add.js — Adding from a page that shows cards you may not own: the
   tile's finish pips, and the card modal's condition and per-finish steppers.
   Set browse, Crack-a-pack and Explore sheets all add through here.
   Depends on: shared.js, shared-card-table.js, shared-card-tile.js,
               shared-card-modal.js, shared-add-copy.js.

   A card carries `owned`, [{finish, qty}] per finish, and its tile's element
   carries the card as `_card`. */

/* page:
     buildTile(card)       the tile element for card, with `_card` set
     modalFields()         what the modal is told beyond the card
     addFields()           what an add posts beyond printing, finish, condition
     onAdded(result)       after an add lands, with the server's answer
     onPocket(card, delta) the printing went from not held to held (+1) or back

   Returns {add(card, finish), open(card)}. Which click does which is the
   page's: a pip adds, and what the art does differs between the pages. */
function createPipAdder(page) {
  const modal = createCardModal();

  /* The condition every add of this page visit is filed under. It is chosen in
     the card modal and STICKS: the next pip click anywhere in the grid uses it
     too, for the rest of the visit. A binder is usually uniform — the whole
     thing is Lightly Played, or the whole thing is Near Mint — so re-picking it
     per card is the tax that makes a reconciliation pass not worth doing.
     Page-scope on purpose: a reload is a new pass and starts at Near Mint. */
  let _condition = ADD_COPY_CONDITIONS[0];

  /* The card the modal last opened on, so a stepper click knows what it is
     stepping. It is not cleared on close — the shared modal has three ways to
     close and announces none of them — so anything reading it also checks that
     the overlay is still active. */
  let _modalCard = null;

  /* Serialises network requests per (printing_id, finish) so that a minus fired
     before a preceding plus has settled cannot issue its GET-copies against an
     empty server-side collection and spuriously fail. Optimistic DOM updates
     still happen synchronously before queueing, so the UI remains instant. */
  const _stepQueue = new Map();

  function open(card) {
    _modalCard = card;
    modal.show({
      ...card,
      ...(page.modalFields ? page.modalFields() : {}),
      finish: card.foil ? 'foil' : 'nonfoil',
      full_art: card.full_art || card.is_full_art,
      condition: _condition,
    }, {renderExtra: controls});
  }

  /* Everything this adds to the modal. A DFC flip re-runs it, so it reads its
     state from _condition and from the live card rather than holding any.

     The card-detail link and the CK/TCG price links are NOT repeated here: the
     shared modal already renders "Full page →", SF and CK above this block, and
     a second copy of each would be two links to the same page. */
  function controls() {
    const card = _modalCard;
    // The third treatment axis: `finishes` says a foil exists, promo_types says
    // what kind of foil it is. A badge, never a pip — you cannot own "surge".
    const kinds = parseJsonField(card.foil_kinds);
    const kindsHtml = kinds.length
      ? `<div class="modal-section"><span class="modal-section-title">Foil kind</span>`
        + `<div class="modal-tags">`
        + kinds.map(k => `<span class="badge foil-kind">${esc(foilKindLabel(k))}</span>`).join('')
        + `</div></div>`
      : '';

    // `owned` has a row per finish the printing exists in — including the ones
    // held in no copy, because an empty one is the one there is to fill.
    return kindsHtml + addCopySteppersHtml(card.owned, _condition);
  }

  /* Sticky, and sticky beyond this card: the pips consume it too. */
  modal.overlay.addEventListener('change', (e) => {
    if (e.target.id === 'binder-condition') _condition = e.target.value;
  });

  modal.overlay.addEventListener('click', (e) => {
    const btn = e.target.closest('.binder-step');
    if (!btn || !_modalCard) return;
    change(_modalCard, btn.dataset.finish, Number(btn.dataset.delta));
  });

  function showing(card) {
    return _modalCard && _modalCard.printing_id === card.printing_id
      && modal.overlay.classList.contains('active');
  }

  /* Repaint the open modal's counts in place. Re-rendering the whole details
     panel would work too and would also throw away the select's focus and any
     flip state, for no gain. */
  function syncModal(card) {
    if (!showing(card)) return;
    for (const o of _modalCard.owned) {
      const count = modal.overlay.querySelector(`.binder-count[data-finish="${CSS.escape(o.finish)}"]`);
      if (!count) continue;
      count.textContent = o.qty;
      count.previousElementSibling.disabled = o.qty === 0;
    }
  }

  function modalError(message) {
    const el = document.getElementById('binder-error');
    if (el) el.textContent = message;
  }

  /* One printing can be on a page more than once (a card on two sheets). */
  function tilesOf(card) {
    return [...document.querySelectorAll(
      `.sheet-card[data-printing-id="${CSS.escape(card.printing_id)}"]`)];
  }

  /* Move the counts by one on every copy of the printing's card, and repaint
     their tiles in place, so a step costs no refetch. Returns the new tiles. */
  function applyDelta(card, finish, delta) {
    const tiles = tilesOf(card);
    const cards = new Set([card, ...tiles.map(el => el._card)]);
    const held = () => card.owned.some(o => o.qty > 0);
    const wasHeld = held();
    for (const c of cards) {
      c.owned.find(o => o.finish === finish).qty += delta;
      c.qty = c.owned.reduce((sum, o) => sum + o.qty, 0);
    }
    if (page.onPocket && wasHeld !== held()) page.onPocket(card, wasHeld ? -1 : +1);
    return tiles.map(el => {
      const fresh = page.buildTile(el._card);
      el.replaceWith(fresh);
      return fresh;
    });
  }

  /* One step of one finish: +1 from a pip click or the modal's +, -1 from the
     modal's -. Optimistic, because a pass over a binder is a run of these and
     waiting on each one is what makes a four-click flow unusable for it. A
     failure rolls the step back and says so where it was clicked.

     The network portion is serialised via _stepQueue: each request waits for
     the previous one on the same (printing_id, finish) to settle before
     issuing. Without this a minus fired before a preceding plus's POST has
     landed calls GET /api/collection/copies against an empty collection, gets
     nothing, and rolls back — painting the count back to 2 instead of 1. */
  async function change(card, finish, delta) {
    const entry = card.owned.find(o => o.finish === finish);
    if (!entry) return;
    if (delta < 0 && entry.qty === 0) return;

    modalError('');
    applyDelta(card, finish, delta);
    syncModal(card);

    const key = `${card.printing_id}:${finish}`;
    const prev = _stepQueue.get(key) ?? Promise.resolve();
    let settle;
    _stepQueue.set(key, new Promise(r => (settle = r)));

    try {
      await prev;
      const result = delta > 0 ? await postAdd(card, finish) : await postRemove(card, finish);
      if (result.ok) {
        if (delta > 0 && page.onAdded) page.onAdded(result.result);
        return;
      }

      const tiles = applyDelta(card, finish, -delta);
      syncModal(card);

      if (showing(card)) modalError(result.message);
      for (const tile of tiles) {
        const note = document.createElement('div');
        note.className = 'pip-error';
        note.textContent = result.message;
        tile.appendChild(note);
      }
    } finally {
      settle();
    }
  }

  function postAdd(card, finish) {
    return postAddCopy({
      printing_id: card.printing_id,
      finish,
      condition: _condition,
      ...(page.addFields ? page.addFields() : {}),
    });
  }

  /* The minus step. There is no "remove one copy of this printing" endpoint and
     there should not be one: a copy is a row with its own condition, price,
     order and history, so the copy to remove has to be named. Name the most
     recently acquired one of that finish — /api/collection/copies orders by
     acquired_at DESC — which is the copy the plus step just added, so a mis-step
     undoes itself. */
  async function postRemove(card, finish) {
    const p = new URLSearchParams({printing_id: card.printing_id, finish, status: 'owned'});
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

  return {add: (card, finish) => change(card, finish, +1), open};
}
