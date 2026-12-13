// /binders/:id: the shared container page, with each copy's page and slot.

// Page and slot as typed but not yet saved, by copy id, so a redraw keeps them.
const drafts = new Map();

function positionHtml(c) {
  const draft = drafts.get(c.id) || { page: c.page ?? '', slot: c.slot ?? '' };
  const input = (field, label, max) => `<label>${label} <input type="number" class="position-${field}" inputmode="numeric"
    min="1" ${max ? `max="${max}"` : ''} value="${esc(String(draft[field]))}" aria-label="${label} of ${esc(c.name)}"></label>`;
  return `<span class="position" data-id="${c.id}">${input('page', 'Page')}${input('slot', 'Slot', binderPage.row().slots_per_page)}</span>`;
}

// Save one copy's page and slot once the person has left the pair of fields.
async function savePosition(cell) {
  const id = Number(cell.dataset.id);
  const draft = drafts.get(id);
  if (!draft) return;
  const card = binderPage.card(id);
  const number = v => v === '' ? null : Number(v);
  const page = number(draft.page), slot = number(draft.slot);
  const error = document.getElementById('card-error');
  error.textContent = '';
  if ((page === null) !== (slot === null)) {
    error.textContent = 'Enter both a page and a slot, or clear both';
    return;
  }
  // Nothing to save, so nothing to redraw: focus has not settled yet.
  if (page === card.page && slot === card.slot) {
    drafts.delete(id);
    return;
  }
  try {
    await binderPage.request(`/api/binders/${binderPage.row().id}/cards/${id}`, 'PUT', { page, slot });
  } catch (e) {
    error.textContent = e.message;
    return;
  }
  Object.assign(card, { page, slot });
  // A later edit of the same pair is saved by its own leaving.
  if (drafts.get(id) === draft) drafts.delete(id);
  redrawKeepingFocus();
}

function redrawKeepingFocus() {
  const at = document.activeElement;
  const cell = at && at.closest('#binder-cards .position');
  binderPage.redraw();
  if (cell) document.querySelector(`#binder-cards .position[data-id="${cell.dataset.id}"] .${at.className}`)?.focus();
}

function wirePositions(cards) {
  cards.addEventListener('input', e => {
    const cell = e.target.closest('.position');
    if (!cell) return;
    drafts.set(Number(cell.dataset.id), {
      page: cell.querySelector('.position-page').value, slot: cell.querySelector('.position-slot').value,
    });
  });
  cards.addEventListener('focusout', e => {
    const cell = e.target.closest('.position');
    // A redraw removes the focused field, which is not the person leaving it.
    if (cell && !binderPage.isRedrawing() && !cell.contains(e.relatedTarget)) savePosition(cell);
  });
  cards.addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.closest('.position')) e.target.blur();
  });
}

const binderPage = containerPage({
  kind: 'binder',
  form: { html: binderFieldsHtml, fill: binderFormFill, read: binderFormRead },
  meta: b => [['Color', b.color], ['Type', b.binder_type],
              ['Location', b.storage_location], ['Notes', b.description]],
  sorts: [...CARD_SORTS, ['position', 'Page and slot']],
  // Page order runs across every type and set, so it is shown as one list.
  wholeList: ['position'],
  rowExtra: positionHtml,
  wire: wirePositions,
});
