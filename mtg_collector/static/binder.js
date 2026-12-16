// /binders/:id: the shared container page, plus what only a binder has: its pages of pockets,
// and each copy's page and slot.

const slotsPerPage = () => binderPage.row().slots_per_page;
const pocketColumns = slots => (slots === 4 ? 2 : slots === 18 ? 3 : Math.round(Math.sqrt(slots)) || 3);

// The copies in the pockets they are filed in, one blank page after the last in use; then
// the copies in no pocket.  `shown` is what the search left: a page with none of them is
// left out, and its other copies are dimmed.
function pagesHtml(shown, cards) {
  const found = new Set(shown.map(c => c.i));
  const searching = shown.length !== cards.length;
  const pockets = {};
  const counts = {};
  for (const c of cards.filter(c => c.page != null)) {
    (pockets[`${c.page}-${c.slot}`] ||= []).push(c);
    counts[c.page] = (counts[c.page] || 0) + 1;
  }
  const inUse = Object.keys(counts).map(Number);
  const slots = slotsPerPage();
  const pages = searching
    ? inUse.filter(p => shown.some(c => c.page === p)).sort((a, b) => a - b)
    : Array.from({ length: Math.max(0, ...inUse) + 1 }, (_, i) => i + 1);
  const pocketHtml = (p, s) => {
    const here = pockets[`${p}-${s}`] || [];
    // A search that matches a copy under the top one draws that one.
    const c = here.find(x => found.has(x.i)) || here[0];
    if (!c) return `<button type="button" class="pocket empty" data-fill="${p}-${s}" aria-label="Page ${p}, slot ${s}: empty">${s}</button>`;
    return `<div class="pocket tile${found.has(c.i) ? '' : ' dimmed'}" data-i="${c.i}" tabindex="0" title="${DD.esc(c.name)} · page ${p}, slot ${s}">${DD.frame(c)}${here.length > 1
      ? `<span class="badge more num" title="${here.length} copies share this pocket">${here.length}</span>` : ''}</div>`;
  };
  const sheets = pages.map(p => `<section class="page" data-page="${p}"><h3><span>Page ${p}</span><span>${counts[p] || 0} of ${slots}</span></h3>
    <div class="pockets" style="--pcols:${pocketColumns(slots)}">${Array.from({ length: slots }, (_, i) => pocketHtml(p, i + 1)).join('')}</div></section>`);
  const loose = shown.filter(c => c.page == null);
  const rest = loose.length ? `<section class="loose"><h2>In no pocket <span class="muted num">${loose.length}</span><span class="muted">Give one a page and slot from its card, or fill an empty pocket.</span></h2>${DD.card.grid(loose)}</section>` : '';
  return `<div class="pages">${sheets.join('')}${rest}</div>`;
}

function positionHtml(c) {
  const field = (name, label, value, max) => `<label><span class="label">${label}</span><input class="field num" type="number" min="1" ${max ? `max="${max}"` : ''} inputmode="numeric" data-pos="${name}" value="${value ?? ''}"></label>`;
  return `<div class="posed">${field('page', 'Page', c.page)}${field('slot', `Slot (1–${slotsPerPage()})`, c.slot, slotsPerPage())}
    <button type="button" class="btn btn-ghost" data-act="clearpos" ${c.page == null ? 'disabled' : ''}>Clear</button></div>
    <p class="muted note" id="poserr" role="status">Saves when you leave the fields. Two copies may share a pocket.</p>`;
}

// A copy's page and slot, saved as a pair once the person has left both fields.
function wirePosition(sheet, id, after) {
  const field = name => sheet.el.querySelector(`[data-pos="${name}"]`);
  const say = text => {
    const line = sheet.el.querySelector('#poserr');
    line.textContent = text;
    line.classList.toggle('error', !!text);
  };
  // One save at a time, so an earlier pair never lands after a later one.
  let saving = Promise.resolve();
  async function save(page, slot) {
    const card = binderPage.card(id);
    if (!card) return;
    if ((page === '') !== (slot === '')) return say('Enter both a page and a slot, or clear both.');
    if (slot !== '' && Number(slot) > slotsPerPage()) {
      return say(`Slot ${slot} is past the binder's ${slotsPerPage()} slots a page.`);
    }
    const pair = { page: page === '' ? null : Number(page), slot: slot === '' ? null : Number(slot) };
    if (pair.page === card.page && pair.slot === card.slot) return say('');
    try {
      await binderPage.request(`/api/binders/${binderPage.row().id}/cards/${id}`, 'PUT', pair);
    } catch (e) {
      say(e.message);
      DD.toast(e.message);
      return;
    }
    await binderPage.load();
    say('');
    const clear = sheet.el.querySelector('[data-act="clearpos"]');
    if (clear) clear.disabled = pair.page === null;
  }
  sheet.el.addEventListener('focusout', e => {
    if (!e.target.closest('[data-pos]') || e.relatedTarget?.matches?.('[data-pos]')) return;
    const page = field('page').value, slot = field('slot').value;
    saving = saving.then(() => save(page, slot));
  });
  sheet.el.addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.closest('[data-pos]')) e.target.blur();
  });
  sheet.el.addEventListener('click', e => {
    if (!e.target.closest('[data-act="clearpos"]')) return;
    saving = saving.then(() => after(() =>
      binderPage.request(`/api/binders/${binderPage.row().id}/cards/${id}`, 'PUT', { page: null, slot: null })));
  });
}

const capitalised = s => s.charAt(0).toUpperCase() + s.slice(1);

const binderPage = containerPage({
  kind: 'binder',
  form: { html: binderFieldsHtml, fill: binderFormFill, read: binderFormRead },
  facts: b => [
    b.binder_type && { label: `${capitalised(b.binder_type)}, ${b.slots_per_page} a page` },
    b.color && { label: b.color, colour: b.color },
    b.storage_location && { label: b.storage_location },
  ].filter(Boolean),
  views: [['pages', '▤', 'Pages', pagesHtml]],
  // A view stored by the page before this one does not override Pages.
  viewKey: 'binderPageView',
  defaultView: 'pages',
  sorts: [['position', 'Page and slot'], ...CARD_SORTS],
  defaultSort: 'position',
  // Page order runs across every type and set, so it is shown as one list.
  wholeList: ['position'],
  columns: ['position', 'name', 'type', 'mana', 'set', 'cn', 'fin', 'price'],
  ownColumns: {
    position: {
      label: 'Pocket', w: '64px',
      cell: c => (c.page == null ? '<span class="muted">—</span>'
        : `<span class="num" title="Page ${c.page}, slot ${c.slot}">p${c.page} · ${c.slot}</span>`),
    },
    fin: {
      label: 'Finish', w: '64px', wide: true, nosort: true,
      cell: c => (c.finish === 'nonfoil' ? '<span class="muted">Non-foil</span>' : capitalised(c.finish)),
    },
  },
  cardSection: positionHtml,
  wireSheet: wirePosition,
  onClick: target => {
    const empty = target.closest('[data-fill]');
    if (empty) binderPage.openAdd(empty.dataset.fill);
    return !!empty;
  },
});
