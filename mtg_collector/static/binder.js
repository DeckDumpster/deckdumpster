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
    return `<div class="pocket tile${found.has(c.i) ? '' : ' dimmed'}" data-i="${c.i}" tabindex="0" title="${DD.esc(c.name)} · page ${p}, slot ${s}">${DD.frame(c)}${DD.count(here.length)}</div>`;
  };
  const sheets = pages.map(p => `<section class="page" data-page="${p}"><h3><span>Page ${p}</span><span>${counts[p] || 0} of ${slots}</span></h3>
    <div class="pockets" style="--pcols:${pocketColumns(slots)}">${Array.from({ length: slots }, (_, i) => pocketHtml(p, i + 1)).join('')}</div></section>`);
  const loose = shown.filter(c => c.page == null);
  const rest = loose.length ? `<section class="loose"><h2>In no pocket <span class="muted num">${loose.length}</span><span class="muted">Give one a page and slot from its card, or fill an empty pocket.</span></h2>${DD.card.grid(loose)}</section>` : '';
  return `<div class="pages">${sheets.join('')}${rest}</div>`;
}

const pocketState = c => `<button type="button" class="btn btn-ghost" data-act="pocket" title="Change its page and slot">${
  c.page == null ? 'Give it a pocket…' : `Page ${c.page}, slot ${c.slot}`}</button>`;

// A copy's page and slot, saved as a pair. A pair the binder cannot hold is refused in the sheet.
function pocketSheet(c, write) {
  const field = (name, label, value, max = '') => `<label><span class="label">${label}</span><input class="field num" type="number" min="1" ${max && `max="${max}"`} inputmode="numeric" name="${name}" value="${value ?? ''}"${name === 'page' ? ' autofocus' : ''}></label>`;
  const sheet = DD.sheet(`<form id="pocket-form" novalidate><h2>Pocket of ${DD.esc(c.name)}</h2>
    <div class="posed">${field('page', 'Page', c.page)}${field('slot', `Slot (1–${slotsPerPage()})`, c.slot, slotsPerPage())}</div>
    <p class="muted note" id="poserr" role="status">Two copies may share a pocket.</p>
    <div class="foot">${c.page == null ? '' : '<button type="button" class="btn btn-ghost" data-clear>No pocket</button>'}<button type="button" class="btn btn-ghost" data-close>Cancel</button><button class="btn btn-primary">Save</button></div></form>`);
  const save = (page, slot) => {
    sheet.close();
    if (page === c.page && slot === c.slot) return;
    write(async () => {
      await binderPage.request(`/api/binders/${binderPage.row().id}/cards/${c.id}`, 'PUT', { page, slot });
      return { said: page == null ? `${c.name} is in no pocket` : `${c.name} is on page ${page}, slot ${slot}` };
    });
  };
  const refuse = text => {
    const line = sheet.el.querySelector('#poserr');
    line.textContent = text;
    line.style.color = 'var(--danger)';
  };
  sheet.el.querySelector('form').addEventListener('submit', e => {
    e.preventDefault();
    const page = e.target.elements.page.value, slot = e.target.elements.slot.value;
    if ((page === '') !== (slot === '')) return refuse('Enter both a page and a slot.');
    if (Number(slot) > slotsPerPage()) return refuse(`Slot ${slot} is past the binder's ${slotsPerPage()} slots a page.`);
    return save(page === '' ? null : Number(page), slot === '' ? null : Number(slot));
  });
  sheet.el.querySelector('[data-clear]')?.addEventListener('click', () => save(null, null));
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
  columns: ['position', 'name', 'type', 'mana', 'set', 'cn', 'fin', 'price'],
  ownColumns: {
    position: {
      label: 'Pocket', w: '64px',
      cell: c => (c.page == null ? '<span class="muted">—</span>'
        : `<span class="num" title="Page ${c.page}, slot ${c.slot}">p${c.page} · ${c.slot}</span>`),
    },
    fin: {
      label: 'Finish', w: '64px', wide: true,
      cell: c => (c.finish === 'nonfoil' ? '<span class="muted">Non-foil</span>' : capitalised(c.finish)),
    },
  },
  copyState: pocketState,
  copyAct: (name, card, write) => pocketSheet(card, write),
  onClick: target => {
    const empty = target.closest('[data-fill]');
    if (empty) binderPage.openAdd(empty.dataset.fill);
    return !!empty;
  },
});
