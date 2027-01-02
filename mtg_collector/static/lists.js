// lists.js: the index page of decks, cubes, binders, boxes, batches, sets and orders, and the page
// of one deck group (its decks, with the group's own actions). The address says the kind. Each kind gives its rows, columns, groups, search terms, tile and actions; the page
// around them is one. Needs components.js, card-table.js, deck-list.js, the binder and box forms and
// order-delivery.js.
(async () => {
  const { esc, money } = DD;
  const ctl = DD.ctable;
  const byId = id => document.getElementById(id);
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

  const call = async (url, body, method = body === undefined ? 'GET' : 'POST') => {
    const res = await fetch(url, { method, ...(body === undefined ? {}
      : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
    if (res.ok) return res.json();
    const refusal = await res.json().catch(() => ({}));
    throw new Error(refusal.error || `${url}: HTTP ${res.status}`);
  };

  // ── Shared vocabulary ──
  const FORMATS = [['commander', 'Commander'], ['jumpstart', 'Jumpstart'], ['standard', 'Standard'], ['modern', 'Modern'],
    ['pioneer', 'Pioneer'], ['legacy', 'Legacy'], ['vintage', 'Vintage'], ['pauper', 'Pauper']];
  const FORMAT = Object.fromEntries(FORMATS);
  const formatName = f => FORMAT[f] || capitalize(f);
  const WUBRG = ['W', 'U', 'B', 'R', 'G'];
  const COLOUR = { W: 'White', U: 'Blue', B: 'Black', R: 'Red', G: 'Green', M: 'Multicolour', C: 'Colourless' };
  // "R:27,B:25": the pips of each colour. A colour is the deck's when it has a sixth of them or more; the rest is a splash.
  const pips = s => (s || '').split(',').filter(Boolean).map(x => x.split(':')).map(([c, n]) => [c, +n]).sort((a, b) => b[1] - a[1]);
  const mainColours = s => {
    const all = pips(s), total = all.reduce((t, [, n]) => t + n, 0);
    return all.filter(([, n]) => n * 6 >= total).map(([c]) => c).sort((a, b) => WUBRG.indexOf(a) - WUBRG.indexOf(b));
  };
  const colourLead = s => {
    const all = pips(s), main = mainColours(s);
    const symbols = [...main, ...all.map(([c]) => c).filter(c => !main.includes(c))].map(c =>
      `<i class="ms ms-${c.toLowerCase()} ms-cost${main.includes(c) ? '' : ' splash'}"></i>`).join('');
    const title = all.map(([c, n]) => `${COLOUR[c]} ${n}`).join(', ') || 'No coloured cards';
    return `<span class="lead pips" title="${esc(title)}">${symbols || '<span class="nocol">—</span>'}</span>`;
  };

  const thisYear = new Date().getFullYear();
  // A bare day is local; alone it would be read as UTC midnight.
  const parseDay = iso => new Date(iso.length === 10 ? `${iso}T00:00` : iso);
  const day = iso => {
    if (!iso) return '—';
    const d = parseDay(iso);
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', ...(d.getFullYear() === thisYear ? {} : { year: 'numeric' }) });
  };
  const month = key => parseDay(`${key}-15`).toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
  const count = (n, word, words = `${word}s`) => `${n.toLocaleString()} ${n === 1 ? word : words}`;
  const stat = (n, word, words = `${word}s`) => ({ value: n.toLocaleString(), label: n === 1 ? word : words });
  const total = (rows, field) => rows.reduce((t, r) => t + (r[field] || 0), 0);
  const dash = '<span class="muted">—</span>';
  const badge = (text, cls = '') => `<span class="badge${cls && ' ' + cls}">${esc(text)}</span>`;
  const oneGroup = name => ({ label: 'None', key: () => 'all', order: () => ['all'], name: () => name });
  const note = field => ({ label: 'Description', w: 'minmax(0, 1fr)', wide: true, cell: r => `<span title="${esc(r[field])}">${esc(r[field])}</span>` });

  // The columns every container shares.
  const COLUMNS = {
    name: { w: 'minmax(0, 1.4fr)' },
    cards: { label: 'Cards', w: '64px', r: true, cell: (r, o) => `<span class="num">${o.kind.cards(r).toLocaleString()}</span>` },
    price: { label: 'Value', w: '84px', r: true, sort: 'value', phone: false, cell: (r, o) => `<span class="num">${money(r.total_value)}</span><span class="sub">${count(o.kind.cards(r), 'card')}</span>` },
    changed: { label: 'Changed', w: '96px', wide: true, cell: r => day(r.updated_at) },
  };
  // Every sort, as [label, first direction]; a kind names the ones it offers, by column.
  const SORT = {
    name: ['Name', 'asc'], value: ['Value', 'desc'], cards: ['Cards', 'desc'], changed: ['Last changed', 'desc'],
    format: ['Format', 'asc'], state: ['State', 'asc'], colors: ['Colors', 'asc'], notes: ['Description', 'asc'],
    held: ['Held', 'desc'], need: ['To get', 'desc'], packs: ['Packs', 'desc'], btype: ['Type', 'asc'], color: ['Color', 'asc'],
    made: ['Newest', 'desc'], bkind: ['Type', 'asc'], released: ['Release date', 'desc'], base: ['Completion', 'desc'],
    all: ['All printings', 'desc'], odate: ['Newest', 'desc'], odue: ['Expected delivery', 'asc'], ototal: ['Total', 'desc'],
    scode: ['Code', 'asc'],
  };
  const share = (owned, of) => of ? owned / of : 0;
  // What each sort compares; an array compares part by part.
  const VALUE = {
    name: r => r.name, value: r => r.total_value, cards: (r, k) => k.cards(r), changed: r => r.updated_at || '',
    format: d => d.format || '', state: d => STATE_ORDER.indexOf(d.state), colors: d => d.deck_colors || d.color || '',
    notes: r => r.plan || r.description || '', held: c => c.held, need: c => [c.to_buy, c.on_order], packs: c => c.packs.length,
    btype: b => b.binder_type || '', color: b => b.color || '', made: r => r.created_at || '', bkind: b => batchType(b.batch_type),
    released: s => s.released_at || '', base: s => [share(s.owned_base ?? s.owned_all, s.total_base || s.total_all), s.owned_all],
    all: s => [share(s.owned_all, s.total_all), s.owned_all], odate: o => o.created_at || '',
    odue: o => { const t = deliveryTime(o.estimated_delivery); return Number.isNaN(t) ? Number.MAX_VALUE : t; },
    ototal: o => o.total ?? -1, scode: s => s.set_code,
  };
  // These leave ties in the order the server sent: newest first.
  const KEEPS_ORDER = ['made', 'released', 'odate', 'odue'];
  const compare = (a, b) => Array.isArray(a) ? compare(a[0], b[0]) || compare(a[1], b[1])
    : typeof a === 'number' ? a - b : collator.compare(a, b);

  // ── The kinds ──
  const BATCH_TYPES = { corner: 'Corners', ocr: 'Photos', csv_import: 'CSV import', manual_id: 'Manual', binder_click: 'Binder',
    deck_acquire: 'Deck added', sealed_open: 'Sealed opened', jumpstart_crack: 'Jumpstart' };
  const batchType = t => BATCH_TYPES[t] || t;

  // Scryfall adds set types over time; one this list has never heard of sorts to the end.
  const SET_TYPES = ['expansion', 'core', 'commander', 'masters', 'draft_innovation', 'masterpiece', 'eternal', 'alchemy', 'box',
    'duel_deck', 'from_the_vault', 'planechase', 'archenemy', 'spellbook', 'premium_deck', 'arsenal', 'starter', 'funny',
    'vanguard', 'treasure_chest', 'minigame', 'memorabilia', 'token', 'promo'];
  const setRank = t => SET_TYPES.includes(t) ? SET_TYPES.indexOf(t) : SET_TYPES.length;
  const setType = t => t ? t.split('_').map(capitalize).join(' ') : 'Other';
  const meter = (owned, of, label) => of ? `<span class="progress${owned >= of ? ' done' : ''}" title="${label}: ${owned} of ${of} printings">
    <span class="bar"><i style="width:${Math.round(owned / of * 100)}%"></i></span><span class="num">${owned}<span class="muted"> / ${of}</span></span></span>` : dash;

  const SOURCE = { tcgplayer: ['TCGplayer', 'tcg'], cardkingdom: ['Card Kingdom', 'ck'], other: ['Other', 'other'] };
  const sourceName = s => SOURCE[s]?.[0] || s || '';
  const overdue = o => isOverdue(o.estimated_delivery, o.ordered_count);
  // An order is on the way, overdue, received, or canceled with nothing received; a cancel lets go of
  // the copies still on order, so the copies left on a canceled order are the ones that arrived.
  const orderState = o => !o.ordered_count ? (o.shipping_status === 'canceled' && !o.card_count ? 'canceled' : 'received')
    : overdue(o) ? 'late' : 'way';
  const ORDER_STATES = [['way', 'on the way', 'is:pending -is:overdue'], ['late', 'overdue', 'is:overdue'],
    ['received', 'received', 'is:received'], ['canceled', 'canceled', 'is:canceled']];
  const orderKey = rows => ORDER_STATES.filter(([s]) => rows.some(o => orderState(o) === s)).map(([s, label, q]) => ({
    html: `<button type="button" class="statekey st-${s}" data-q="${q}" title="Search ${q}"><i></i><b class="num">${rows.filter(o => orderState(o) === s).length}</b> ${label}</button>` }));
  const orderDay = o => o.order_date || o.created_at;

  const standing = c => [c.to_buy ? badge(`${c.to_buy} to buy`, 'badge-danger-soft') : '', c.on_order ? badge(`${c.on_order} on order`, 'badge-accent') : ''].join('');
  // Constructed is what most decks are, so it carries no badge.
  const stateChip = d => d.state === 'constructed' ? `<span class="muted" data-q="state:constructed">Constructed</span>`
    : `<span class="badge${d.state === 'ready' ? ' badge-accent' : ''}" data-q="state:${d.state}">${STATE_LABELS[d.state]}</span>`;

  // One count for each state that has a deck, in STATE_ORDER; each is the search for its state.
  const stateKey = rows => STATE_ORDER.filter(s => rows.some(d => d.state === s)).map(s => ({
    html: `<button type="button" class="statekey st-${s}" data-q="state:${s}" title="Search state:${s}"><i></i><b class="num">${rows.filter(d => d.state === s).length}</b> ${STATE_LABELS[s].toLowerCase()}</button>` }));
  const deckFacts = rows => [...containerFacts('deck')(rows), ...stateKey(rows)];
  const containerFacts = (word, words) => rows => [stat(rows.length, word, words), stat(total(rows, 'card_count'), 'card'), { value: money(total(rows, 'total_value')), label: '' }];

  // serverSearch: the list endpoint takes ?q= (db/container_search.py). The other kinds are
  // matched here, against their own terms, flags and text.
  const KINDS = {
    decks: {
      title: 'Decks', one: 'deck', many: 'decks', url: '/api/decks', serverSearch: true,
      placeholder: 'Search decks (e.g. f:commander c:b)',
      empty: 'A deck is a list of cards, built from your copies or planned to buy. Start blank, from a preconstructed decklist, or from a Jumpstart theme.',
      href: d => `/decks/${d.id}`,
      cards: getCardCount,
      facts: deckFacts,
      actions: () => [{ label: 'New deck', primary: true, onSelect: () => newDeck() }, { label: 'New group', onSelect: newGroup }],
      more: [{ label: 'New Commander deck…', href: '/deck-builder' }],
      lead: d => colourLead(d.deck_colors),
      // Decks in a deck group or a cube are filed under it, first and folded.
      folder: d => d.deck_group_id ? `g${d.deck_group_id}` : d.cube_id ? `c${d.cube_id}` : null,
      groups: {
        format: { label: 'Format', key: d => d.format || 'none', order: rows => [...new Set([...FORMATS.map(f => f[0]), ...rows.map(d => d.format || 'none')])].filter(k => k !== 'none').concat('none'), name: k => k === 'none' ? 'No format' : formatName(k) },
        state: { label: 'State', key: d => d.state, order: () => STATE_ORDER, name: k => STATE_LABELS[k] },
        colour: { label: 'Colours', key: d => { const m = mainColours(d.deck_colors); return m.length > 1 ? 'M' : m[0] || 'C'; }, order: () => [...WUBRG, 'M', 'C'], name: k => COLOUR[k] },
        none: oneGroup('All decks'),
      },
      columns: ['name', 'format', 'cards', 'price', 'notes', 'changed'],
      own: {
        name: { label: 'Deck', fit: true },
        format: { label: 'Format', w: '104px', cell: d => d.format ? `<span data-q="f:${esc(d.format)}">${esc(formatName(d.format))}</span>` : dash },
        notes: { label: 'Notes', w: 'minmax(0, 1fr)', wide: true, cell: d => `<span title="${esc(d.plan || d.description)}">${esc(getNotes(d))}</span>` },
      },
      sorts: ['name', 'value', 'cards', 'changed', 'format', 'state', 'colors', 'notes'],
      // Constructed is the normal state and carries no mark.
      mark: d => d.state === 'constructed' ? '' : `st-${d.state}`,
      tags: d => d.is_precon ? '<span class="tag" data-q="is:precon" title="Preconstructed">P</span>' : '',
      phoneLine: d => esc([d.format ? formatName(d.format) : 'No format', STATE_LABELS[d.state], d.is_precon ? 'precon' : ''].filter(Boolean).join(' · ')),
      meta: d => [d.format ? `<span class="badge" data-q="f:${esc(d.format)}">${esc(formatName(d.format))}</span>` : '',
        d.state !== 'constructed' ? stateChip(d) : '', d.is_precon ? '<span class="badge" data-q="is:precon">Precon</span>' : '',
        d.storage_location ? badge(d.storage_location) : ''].join(''),
      notes: getNotes,
    },

    cubes: {
      title: 'Cubes', one: 'cube', many: 'cubes', url: '/api/cubes', serverSearch: true,
      placeholder: 'Search cubes (e.g. is:rule)',
      empty: 'A cube is a list of cards to draft or deal packs from: build one from a set rule, or from packs.',
      href: c => `/cubes/${c.id}`,
      cards: c => c.card_count,
      facts: containerFacts('cube'),
      actions: () => [{ label: 'New cube', primary: true, onSelect: () => newCube() }],
      lead: c => c.source_rule ? `<span class="lead pips" title="${esc(c.source_rule.set_name)}"><i class="ss ss-${esc(DD.keyrune(c.source_rule.set_code))}"></i></span>` : colourLead(c.colours),
      groups: {
        none: oneGroup('All cubes'),
        kind: { label: 'Kind', key: c => c.source_rule ? 'rule' : 'packs', order: () => ['rule', 'packs'], name: k => k === 'rule' ? 'Set cubes' : 'Pack cubes' },
      },
      columns: ['name', 'notes', 'cards', 'held', 'need', 'packs', 'price', 'changed'],
      own: {
        name: { label: 'Cube' },
        notes: note('description'),
        held: { label: 'Held', w: '64px', r: true, cell: c => `<span class="num">${c.held.toLocaleString()}</span>` },
        need: { label: 'To get', w: '108px', r: true, cell: c => standing(c) || dash, under: standing },
        packs: { label: 'Packs', w: '64px', r: true, cell: c => c.packs.length ? `<span class="num" title="${esc(c.packs.map(p => p.name).join(', '))}">${c.packs.length}</span>` : dash },
      },
      sorts: ['name', 'value', 'cards', 'changed', 'held', 'need', 'packs', 'notes'],
      tags: c => c.storage_location ? `<span class="loc">${esc(c.storage_location)}</span>` : '',
      phoneLine: c => esc([c.source_rule ? 'Set cube' : count(c.packs.length, 'pack'), `${c.held} held`].join(' · ')),
      meta: c => `${c.source_rule ? badge(`Set rule · ${c.source_rule.set_code.toUpperCase()}`) : badge(count(c.packs.length, 'pack'))}${standing(c)}${c.storage_location ? badge(c.storage_location) : ''}`,
    },

    binders: {
      title: 'Binders', one: 'binder', many: 'binders', url: '/api/binders', serverSearch: true,
      placeholder: 'Search binders (e.g. type:9)',
      empty: 'A binder holds copies by page and slot. Add copies from the collection, or from an order as it arrives.',
      href: b => `/binders/${b.id}`,
      cards: b => b.card_count,
      facts: containerFacts('binder'),
      actions: () => [{ label: 'New binder', primary: true, onSelect: () => newContainer('binder', binderFieldsHtml, binderFormFill, binderFormRead) }],
      lead: b => `<span class="lead">${b.color && CSS.supports('color', b.color)
        ? `<span class="swatch" style="background:${esc(b.color)}" title="${esc(b.color)}"></span>`
        : `<span class="swatch" title="${esc(b.color || 'No colour')}"></span>`}</span>`,
      groups: { none: oneGroup('All binders') },
      columns: ['name', 'btype', 'notes', 'cards', 'price', 'changed'],
      own: {
        name: { label: 'Binder' },
        btype: { label: 'Type', w: '128px', cell: b => b.binder_type ? `<span data-q="type:${esc(b.binder_type.toLowerCase())}">${esc(b.binder_type)}</span>${b.slots_per_page ? ` <span class="muted">· ${b.slots_per_page}/page</span>` : ''}` : dash },
        notes: note('description'),
      },
      sorts: ['name', 'value', 'cards', 'changed', 'btype', 'color', 'notes'],
      tags: b => b.storage_location ? `<span class="loc">${esc(b.storage_location)}</span>` : '',
      phoneLine: b => esc([b.binder_type, b.color, b.storage_location].filter(Boolean).join(' · ') || 'Binder'),
      meta: b => [b.binder_type, b.color, b.storage_location].filter(Boolean).map(t => badge(t)).join(''),
    },

    boxes: {
      title: 'Boxes', one: 'box', many: 'boxes', url: '/api/boxes', serverSearch: true,
      placeholder: 'Search boxes',
      empty: 'A box holds copies loose: bulk, overflow, things to sort.',
      href: b => `/boxes/${b.id}`,
      cards: b => b.card_count,
      facts: containerFacts('box', 'boxes'),
      actions: () => [{ label: 'New box', primary: true, onSelect: () => newContainer('box', boxFieldsHtml, boxFormFill, boxFormRead) }],
      lead: () => '',
      groups: { none: oneGroup('All boxes') },
      columns: ['name', 'notes', 'cards', 'price', 'changed'],
      own: { name: { label: 'Box' }, notes: note('description') },
      sorts: ['name', 'value', 'cards', 'changed', 'notes'],
      phoneLine: b => esc(b.description || 'Box'),
      meta: () => '',
    },

    batches: {
      title: 'Batches', one: 'batch', many: 'batches', url: '/api/batches', nav: '/upload',
      placeholder: 'Search batches (e.g. type:corner s:fin)',
      empty: 'A batch is one pass of adding cards: photos, corners, a card list or numbers typed by hand.',
      prepare: rows => rows.map(b => ({ ...b, name: b.name || `Batch #${b.id}` })),
      href: b => `/batches/${b.id}`,
      cards: b => b.card_count,
      facts: rows => [stat(rows.length, 'batch', 'batches'), stat(total(rows, 'card_count'), 'card')],
      actions: () => [{ label: 'Add by corners', primary: true, href: '/ingest-corners' }, { label: 'Add photos', href: '/upload' }],
      more: [{ label: 'Import a card list…', href: '/import?k=list' }, { label: 'Add by number…', href: '/import?k=ids' }],
      lead: () => '',
      terms: {
        type: (b, v) => b.batch_type.startsWith(v) || batchType(b.batch_type).toLowerCase().startsWith(v),
        s: (b, v) => (b.set_code || '').toLowerCase() === v,
        deck: (b, v) => (b.deck_name || '').toLowerCase().includes(v),
      },
      flags: { deck: b => !!b.deck_id, empty: b => !b.card_count },
      text: b => [b.name, b.deck_name, b.notes, b.product_type, b.set_code],
      groups: {
        month: { label: 'Month', key: b => b.created_at.slice(0, 7), name: month },
        type: { label: 'Type', key: b => b.batch_type, order: rows => [...new Set([...Object.keys(BATCH_TYPES), ...rows.map(b => b.batch_type)])], name: batchType },
        none: oneGroup('All batches'),
      },
      sort: 'made',
      columns: ['name', 'bkind', 'bset', 'bdeck', 'cards', 'made'],
      phoneCol: 'cards',
      own: {
        name: { label: 'Batch' },
        bkind: { label: 'Type', w: '120px', cell: b => `<span data-q="type:${esc(b.batch_type)}">${esc(batchType(b.batch_type))}</span>` },
        bset: { label: 'Set', w: '64px', nosort: true, cell: b => b.set_code ? `<span class="num" data-q="s:${esc(b.set_code.toLowerCase())}">${esc(b.set_code.toUpperCase())}</span>` : '' },
        bdeck: { label: 'Deck', w: 'minmax(0, 1fr)', nosort: true, wide: true, cell: b => b.deck_name ? esc(b.deck_name) : '' },
        made: { label: 'Made', w: '96px', cell: b => `<span title="${esc(new Date(b.created_at).toLocaleString())}">${day(b.created_at)}</span>` },
      },
      sorts: ['made', 'name', 'cards', 'bkind'],
      tags: b => b.product_type ? `<span class="loc">${esc(b.product_type.replace(/_/g, ' '))}</span>` : '',
      phoneLine: b => esc([batchType(b.batch_type), b.set_code?.toUpperCase(), b.deck_name, day(b.created_at)].filter(Boolean).join(' · ')),
      meta: b => [batchType(b.batch_type), b.set_code?.toUpperCase(), b.deck_name].filter(Boolean).map(t => badge(t)).join(''),
      foot: b => `<span><b class="num">${b.card_count}</b> cards</span><span class="v">${day(b.created_at)}</span>`,
    },

    sets: {
      title: 'Sets', one: 'set', many: 'sets', url: '/api/sets/index',
      placeholder: 'Search sets (e.g. t:commander is:owned year:2025)',
      empty: 'No sets are cached yet. Run: mtg cache all',
      prepare: rows => rows.map(s => ({ ...s, id: s.set_code, name: s.set_name || s.set_code.toUpperCase() })),
      href: s => `/sets/${encodeURIComponent(s.set_code)}`,
      cards: s => s.owned_all,
      facts: rows => [stat(rows.length, 'set'), stat(rows.filter(s => s.owned_all).length, 'with a card owned', 'with a card owned'),
        stat(rows.filter(s => s.total_base && s.owned_base >= s.total_base).length, 'base set complete', 'base sets complete')],
      actions: () => [{ label: 'Set value', href: '/set-value' }],
      lead: s => `<span class="lead"><i class="ss ss-${esc(DD.keyrune(s.set_code))}" title="${esc(s.set_code.toUpperCase())}"></i></span>`,
      terms: {
        t: (s, v) => (s.set_type || '').startsWith(v),
        s: (s, v) => s.set_code === v,
        year: (s, v) => (s.released_at || '').startsWith(v),
      },
      flags: {
        owned: s => s.owned_all > 0,
        complete: s => s.total_base > 0 && s.owned_base >= s.total_base,
        incomplete: s => s.owned_all > 0 && s.owned_base < s.total_base,
        digital: s => !!s.digital,
      },
      text: s => [s.set_name, s.set_code],
      groups: {
        type: {
          label: 'Type', key: s => s.set_type || 'other', name: setType,
          // Array sort is stable, so types the list has not heard of keep the newest-first order.
          order: rows => [...new Set(rows.map(s => s.set_type || 'other'))].sort((a, b) => setRank(a) - setRank(b)),
          // Expansion, Core, Commander and Masters start open.
          folded: k => setRank(k) >= 4,
          end: rows => { const n = rows.filter(s => s.owned_all).length; return `<span title="Sets in this group with a card owned">${n} owned</span>`; },
        },
        year: { label: 'Year', key: s => (s.released_at || 'Unreleased').slice(0, 4), name: k => k },
        none: oneGroup('All sets'),
      },
      sort: 'released',
      columns: ['name', 'scode', 'released', 'base', 'all'],
      phoneCol: 'base', phoneEnd: '112px',
      own: {
        name: { label: 'Set' },
        scode: { label: 'Code', w: '64px', cell: s => `<span class="num">${esc(s.set_code.toUpperCase())}</span>` },
        released: { label: 'Released', w: '96px', wide: true, cell: s => s.released_at ? `<span data-q="year:${s.released_at.slice(0, 4)}">${day(s.released_at)}</span>` : '<span class="muted">Unreleased</span>' },
        base: { label: 'Set', w: '150px', cell: s => meter(s.owned_base, s.total_base, 'Base set') },
        all: { label: 'All printings', w: '150px', phone: false, cell: s => meter(s.owned_all, s.total_all, 'All printings') },
      },
      sorts: ['released', 'base', 'all', 'name', 'scode'],
      phoneLine: s => esc([s.set_code.toUpperCase(), s.released_at ? day(s.released_at) : 'unreleased', `${s.owned_all} / ${s.total_all} of all`].join(' · ')),
      meta: s => badge(s.set_code.toUpperCase()) + badge(s.released_at ? day(s.released_at) : 'Unreleased'),
      foot: s => `<span style="flex:1">${s.total_base ? meter(s.owned_base, s.total_base, 'Base set') : meter(s.owned_all, s.total_all, 'All printings')}</span>`,
    },

    orders: {
      title: 'Orders', one: 'order', many: 'orders', url: '/api/orders',
      placeholder: 'Search orders (e.g. is:pending seller:arts src:ck)',
      empty: 'An order is cards bought from a seller, on their way or arrived. Import one from TCGplayer or Card Kingdom, by pasting the order page or dropping its saved HTML.',
      prepare: rows => rows.map(o => ({ ...o, name: o.seller_name || 'Unknown seller', ordered_count: o.ordered_count || 0 })),
      href: o => `/orders/${o.id}`,
      cards: o => o.card_count,
      facts: rows => {
        const coming = total(rows, 'ordered_count');
        return [stat(rows.length, 'order'), coming ? stat(coming, 'card awaiting delivery', 'cards awaiting delivery') : { label: 'nothing awaiting delivery' },
          { value: money(total(rows, 'total')), label: 'spent' }, ...orderKey(rows)];
      },
      mark: o => ({ way: 'o-way', late: 'o-late', canceled: 'o-canceled' })[orderState(o)] || '',
      actions: () => [{ label: 'Import an order', primary: true, href: '/import?k=order' }],
      more: [{ label: 'Record an order by hand…', onSelect: () => newOrder() }],
      lead: () => '',
      terms: {
        seller: (o, v) => (o.seller_name || '').toLowerCase().includes(v),
        src: (o, v) => (SOURCE[o.source]?.[1] || '').startsWith(v) || (o.source || '').startsWith(v),
        year: (o, v) => orderDay(o).startsWith(v),
      },
      flags: { pending: o => o.ordered_count > 0, received: o => orderState(o) === 'received', canceled: o => orderState(o) === 'canceled', overdue },
      text: o => [o.seller_name, o.order_number, o.notes],
      groups: {
        state: {
          label: 'Delivery', key: o => o.ordered_count ? 'pending' : orderState(o), order: () => ['pending', 'received', 'canceled'],
          name: k => ({ pending: 'Awaiting delivery', received: 'Received', canceled: 'Canceled' })[k],
          end: rows => rows[0].ordered_count ? `<span>${count(total(rows, 'ordered_count'), 'card')} coming</span>` : '',
        },
        month: { label: 'Month', key: o => orderDay(o).slice(0, 7), name: month },
        seller: { label: 'Seller', key: o => o.name, order: rows => [...new Set(rows.map(o => o.name))].sort(collator.compare), name: k => k },
        none: oneGroup('All orders'),
      },
      sort: 'odate',
      columns: ['name', 'onum', 'odate', 'odue', 'cards', 'ototal'],
      phoneCol: 'odue', phoneEnd: '104px',
      own: {
        name: { label: 'Seller', w: 'minmax(0, 1fr)' },
        onum: { label: 'Order', fit: true, wide: true, nosort: true, cell: o => !o.order_number ? dash
          : o.seller_url ? `<a class="num ext" href="${esc(o.seller_url)}" target="_blank" rel="noopener" title="Open order ${esc(o.order_number)} on the seller's site">${esc(o.order_number)}</a>`
          : `<span class="num muted" title="${esc(o.order_number)}">${esc(o.order_number)}</span>` },
        odate: { label: 'Ordered', w: '72px', cell: o => day(orderDay(o)) },
        // Always the expected date; the row's mark says whether it is on the way, overdue or received.
        odue: { label: 'Expected', w: '72px', cell: o => o.estimated_delivery ? day(o.estimated_delivery)
          : `<span${orderState(o) === 'way' || orderState(o) === 'late' ? '' : ' class="muted"'}>No date</span>` },
        ototal: { label: 'Total', w: '72px', r: true, wide: true, cell: o => `<span class="num">${money(o.total)}</span>` },
      },
      sorts: ['odate', 'odue', 'ototal', 'cards', 'name'],
      phoneLine: o => esc([sourceName(o.source), day(orderDay(o)), count(o.card_count, 'card'), o.total != null ? money(o.total) : ''].filter(Boolean).join(' · ')),
      meta: o => `${o.source ? badge(sourceName(o.source)) : ''}${o.ordered_count ? (overdue(o) ? badge('Overdue', 'badge-danger-soft')
        : badge(`${o.ordered_count} coming${o.estimated_delivery ? ' ' + day(o.estimated_delivery) : ''}`, 'badge-accent')) : ''}`,
      foot: o => `<span><b class="num">${o.card_count}</b> cards</span><span>${day(orderDay(o))}</span><span class="v num">${money(o.total)}</span>`,
    },
  };

  // A deck group: its decks in one list, not filed under folders, with the group's own actions.
  KINDS.group = {
    ...KINDS.decks,
    title: 'Group', nav: '/decks', placeholder: 'Search this group (e.g. c:r)',
    empty: 'No decks in this group yet. A new deck made here is filed in the group.',
    folder: null,
    groups: { none: KINDS.decks.groups.none, ...KINDS.decks.groups },
    actions: () => [...(group?.draft_id ? [{ label: 'Pull list', href: `/drafts/${group.draft_id}` }] : []),
      { label: 'New deck', primary: true, onSelect: () => newDeck() }, { label: 'Edit', onSelect: () => editGroup() }],
    get more() {
      return [{ label: 'Release all decks…', onSelect: () => releaseGroup() },
        { label: 'Delete group…', danger: true, onSelect: () => deleteGroup() },
        ...(group?.draft_id ? [{ label: 'Delete this draft…', danger: true, onSelect: () => deleteDraft() }] : [])];
    },
    facts: rows => [stat(group.decks.length, 'deck'), stat(group.card_count, 'card'), { value: money(group.total_value), label: '' }, ...stateKey(rows)],
  };

  const path = location.pathname.replace(/\/+$/, '').slice(1);
  const [root, groupId] = path.split('/');
  const name = root === 'corner-batches' ? 'batches' : root === 'deck-groups' ? 'group' : root;
  const kind = KINDS[name];
  const groupUrl = `/api/deck-groups/${groupId}`;

  document.title = `${kind.title} — deckdumpster`;
  document.querySelector('.site').dataset.current = kind.nav || `/${name}`;

  // The view, group and sort are kept per kind.
  const key = `dd-list-${name}`;
  const firstSort = kind.sort || 'name';
  const firstGroup = Object.keys(kind.groups)[0];
  const VIEWS = ['list', 'grid'], sortKeys = [...kind.sorts, ...kind.columns].filter(k => SORT[k]);
  const saved = JSON.parse(localStorage.getItem(key) || '{}');
  const fromUrl = new URLSearchParams(location.search);
  // The URL wins; a sort in it brings its own direction, else the saved sort comes with its saved direction.
  const S = { view: 'list', group: firstGroup, sort: firstSort, dir: SORT[firstSort][1], ...saved, q: fromUrl.get('q') || '' };
  if (fromUrl.get('view') && VIEWS.includes(fromUrl.get('view'))) S.view = fromUrl.get('view');
  if (fromUrl.get('group') && kind.groups[fromUrl.get('group')]) S.group = fromUrl.get('group');
  if (sortKeys.includes(fromUrl.get('sort'))) {
    S.sort = fromUrl.get('sort');
    S.dir = ['asc', 'desc'].includes(fromUrl.get('sort_dir')) ? fromUrl.get('sort_dir') : SORT[S.sort][1];
  }
  // A parameter at its default is left out; sort_dir only when the sort is reversed.
  function syncUrl() {
    const p = new URLSearchParams();
    if (S.q) p.set('q', S.q);
    if (S.sort !== firstSort || S.dir !== SORT[firstSort][1]) {
      p.set('sort', S.sort);
      if (S.dir !== SORT[S.sort][1]) p.set('sort_dir', S.dir);
    }
    if (S.view !== 'list') p.set('view', S.view);
    if (S.group !== firstGroup) p.set('group', S.group);
    const qs = p.toString();
    history.replaceState(null, '', qs ? `?${qs}` : location.pathname);
  }
  const save = () => {
    localStorage.setItem(key, JSON.stringify({ view: S.view, group: S.group, sort: S.sort, dir: S.dir }));
    syncUrl();
  };
  const open = new Set();
  let rows = [], deckGroups = [], matched = null, group = null;

  async function load() {
    const [list, extra] = await Promise.all([call(name === 'group' ? groupUrl : kind.url),
      name === 'decks' || name === 'group' ? call('/api/deck-groups') : name === 'cubes' ? call('/api/decks') : null]);
    if (name === 'group') group = list;
    rows = name === 'group' ? list.decks : kind.prepare ? kind.prepare(list) : list;
    if (name === 'decks' || name === 'group') deckGroups = extra;
    // A pack cube's colours are its packs' colours.
    if (name === 'cubes') {
      rows = rows.map(c => {
        const sum = {};
        for (const d of extra.filter(d => d.cube_id === c.id)) for (const [colour, n] of pips(d.deck_colors)) sum[colour] = (sum[colour] || 0) + n;
        return { ...c, colours: Object.entries(sum).map(([colour, n]) => `${colour}:${n}`).join(',') };
      });
    }
    rows.forEach((r, i) => { r.i = i; });
    drawHeader();
    await search();
  }

  // ── Search ──
  // The same language db/container_search.py reads: every term must match, "quoted runs" are one
  // term, - negates, is:flag and key:value use the kind's own, anything else is looked for in its text.
  function localMatch(q) {
    const terms = (q.toLowerCase().match(/-?(?:[a-z-]+[:=])?"[^"]*"|\S+/g) || []).map(t => {
      const bare = t.replace(/"/g, '');
      return bare.startsWith('-') ? [bare.slice(1), true] : [bare, false];
    });
    const hit = (r, t) => {
      const flag = t.startsWith('is:') && kind.flags[t.slice(3)];
      if (flag) return flag(r);
      const keyed = t.match(/^([a-z]+)[:=](.+)$/);
      if (keyed && kind.terms[keyed[1]]) return kind.terms[keyed[1]](r, keyed[2]);
      return kind.text(r).some(w => (w || '').toLowerCase().includes(t));
    };
    return rows.filter(r => terms.every(([t, negated]) => hit(r, t) !== negated));
  }

  let asked = 0;
  async function search() {
    const q = S.q.trim(), mine = ++asked;
    let found = null;
    if (q) {
      found = new Set((kind.serverSearch ? await call(`${kind.url}?q=${encodeURIComponent(q)}`) : localMatch(q)).map(r => r.id));
      if (mine !== asked) return;
    }
    matched = found;
    drawList();
  }

  function setQuery(q) {
    S.q = q;
    byId('q').value = q;
    syncUrl();
    search();
  }

  // ── Groups: folders first (a deck group, a cube's packs), then the chosen grouping ──
  const sorted = list => [...list].sort((a, b) => {
    const value = VALUE[S.sort];
    let by = compare(value(a, kind), value(b, kind));
    if (!by && !KEEPS_ORDER.includes(S.sort)) by = collator.compare(a.name, b.name) || compare(a.id, b.id);
    return by * (S.dir === 'asc' ? 1 : -1);
  });

  const foldButton = (id, isOpen, n) => `<button type="button" data-fold="${esc(id)}" aria-expanded="${isOpen}">${isOpen ? 'Hide' : `Show ${n}`}</button>`;

  // A folder is a row among the decks': what it is called and leads to, and its decks' totals.
  // Open, its decks are the rows after it.
  function folders(shown) {
    const found = new Map();
    const add = (id, type, name, href) => found.set(id, { id, folder: type, name, href, rows: [], peek: false });
    // An empty group is listed too, but not by a search.
    if (!matched) for (const g of deckGroups) add(`g${g.id}`, 'Group', g.name, `/deck-groups/${g.id}`);
    for (const r of shown) {
      const id = kind.folder(r);
      if (!id) continue;
      if (!found.has(id)) {
        if (id[0] === 'g') add(id, 'Group', r.deck_group, `/deck-groups/${r.deck_group_id}`);
        else add(id, 'Cube', r.cube_name, `/cubes/${r.cube_id}`);
      }
      found.get(id).rows.push(r);
    }
    return [...found.values()].sort((a, b) => collator.compare(a.name, b.name)).map(f => ({ ...f, isOpen: f.rows.length > 0 && (!!matched || open.has(f.id)),
      card_count: f.rows.reduce((n, r) => n + kind.cards(r), 0), total_value: total(f.rows, 'total_value') }));
  }
  const deckCount = f => count(f.rows.length, 'deck');

  function groups(shown) {
    const filed = kind.folder ? folders(shown) : [];
    const out = filed.length ? [{ id: 'folders', name: 'Cubes and groups', n: filed.length,
      rows: filed.flatMap(f => [f, ...(f.isOpen && S.view === 'list' ? sorted(f.rows).map(r => ({ ...r, filed: true })) : [])]) }] : [];
    const loose = kind.folder ? shown.filter(r => !kind.folder(r)) : shown;
    const g = kind.groups[S.group] || Object.values(kind.groups)[0];
    const by = new Map();
    for (const r of loose) {
      const k = g.key(r);
      if (!by.has(k)) by.set(k, []);
      by.get(k).push(r);
    }
    const many = by.size > 1 || out.length > 0;
    // A grouping with no order of its own (months, years) runs newest first.
    for (const k of (g.order ? g.order(loose) : [...by.keys()].sort().reverse()).filter(k => by.has(k))) {
      const id = `${S.group}-${k}`, folds = !matched && g.folded?.(k), isOpen = !folds || open.has(id);
      out.push({ id, name: many || g !== kind.groups.none ? g.name(k) : '', n: by.get(k).length, rows: isOpen ? sorted(by.get(k)) : [],
        end: `${g.end ? g.end(by.get(k)) : ''}${folds ? foldButton(id, isOpen, by.get(k).length) : ''}` });
    }
    return out;
  }

  const STACK = '<span class="stack" aria-hidden="true"><i></i><i></i><i></i></span>';
  // The chevron is there while there is something to open; a search holds its folders open.
  const folderLead = f => `<button type="button" class="fold" data-fold="${esc(f.id)}" aria-expanded="${f.isOpen}" aria-label="Decks in ${esc(f.name)}"${matched || !f.rows.length ? ' disabled' : ''}>›</button>${STACK}`;

  const fits = new WeakMap();
  function table(list) {
    // A folder's row says its deck count where a deck has its format, and nothing where it has nothing to say.
    const inFolder = { format: deckCount, notes: () => '', changed: () => '' };
    const columns = ctl.resolve(kind.columns, Object.fromEntries(kind.columns.map(k => {
      const col = { ...COLUMNS[k], ...kind.own[k] };
      return [k, inFolder[k] && kind.folder ? { ...col, cell: (r, o) => r.folder ? inFolder[k](r) : col.cell(r, o) } : col];
    })));
    const solo = list.length === 1 && !list[0].name;
    const row = { kind, lead: r => r.folder ? folderLead(r) : kind.lead(r), href: r => r.folder ? r.href : kind.href(r),
      tags: r => r.folder ? `<span class="tag">${r.folder}</span>` : kind.tags?.(r) ?? '' };
    // Measured over every row the page can show, so a search holds the widths still.
    if (!fits.has(rows)) fits.set(rows, ctl.measure(kind.folder ? [...rows, ...folders(rows)] : rows, columns, row));
    return ctl.render({ ...(solo ? { rows: list[0].rows } : { groups: list }), cols: columns, fit: fits.get(rows),
      sort: S.sort, dir: S.dir, ...row, phoneLine: r => r.folder ? deckCount(r) : kind.phoneLine(r),
      phoneCol: kind.phoneCol, phoneEnd: kind.phoneEnd || '84px',
      rowClass: r => r.folder ? 'folder' : [kind.cards(r) ? '' : 'empty0', r.filed ? 'filed' : '', kind.mark?.(r)].filter(Boolean).join(' ') });
  }

  const folderTile = f => `<a class="itile folder" href="${esc(f.href)}">
    <div class="top"><h3>${esc(f.name)}</h3>${STACK}</div>
    <div class="meta">${badge(f.folder)}${badge(deckCount(f))}</div>
    <div class="foot"><span><b class="num">${f.card_count.toLocaleString()}</b> cards</span><span class="v num">${money(f.total_value)}</span></div></a>`;
  const tile = r => r.folder ? folderTile(r) : `<a class="itile" href="${esc(kind.href(r))}">
    <div class="top"><h3>${esc(r.name)}</h3>${kind.lead(r)}</div>
    ${kind.meta(r) ? `<div class="meta">${kind.meta(r)}</div>` : ''}
    ${(kind.notes ? kind.notes(r) : r.description) ? `<div class="notes">${esc(kind.notes ? kind.notes(r) : r.description)}</div>` : ''}
    <div class="foot">${kind.foot ? kind.foot(r) : `<span><b class="num">${kind.cards(r).toLocaleString()}</b> cards</span><span>${day(r.updated_at)}</span><span class="v num">${money(r.total_value)}</span>`}</div></a>`;

  const tiles = list => `<div class="itiles-wrap">${list.map(g => `<section class="group">${g.name ? `<h2>${g.icon || ''}${esc(g.name)}<span class="num">${g.n}</span>${g.end ? `<span class="end">${g.end}</span>` : ''}</h2>` : ''}
    ${g.rows.length ? `<div class="itiles">${g.rows.map(tile).join('')}</div>` : ''}</section>`).join('')}</div>`;

  function drawList() {
    const shown = matched ? rows.filter(r => matched.has(r.id)) : rows;
    byId('tcount').innerHTML = matched ? `<b class="num">${shown.length}</b> of ${rows.length}` : '';
    const main = byId('list');
    // The decks page lists its empty groups, so a group with no deck is not an empty page there.
    if (!rows.length && !(kind.folder && deckGroups.length)) {
      const add = kind.actions().find(a => a.primary);
      main.innerHTML = `<div class="empty"><p><b>No ${kind.many} yet.</b></p><p>${kind.empty}</p>${!add ? ''
        : add.href ? `<a class="btn btn-primary" href="${add.href}">${add.label}</a>`
        : `<button type="button" class="btn btn-primary" data-new>${add.label}</button>`}</div>`;
    } else if (matched && !shown.length) {
      main.innerHTML = `<div class="empty"><p>No ${kind.many} match <b>${esc(S.q.trim())}</b>.</p><button type="button" class="btn" data-reset>Clear search</button></div>`;
    } else {
      main.innerHTML = (S.view === 'grid' ? tiles : table)(groups(shown));
    }
    document.documentElement.style.setProperty('--stickyh', `${byId('stickybar').offsetHeight}px`);
  }

  function drawHeader() {
    const head = byId('head');
    DD.pageHeader(head, { title: group ? group.name : kind.title,
      stats: group || rows.length ? kind.facts(rows) : [], actions: kind.actions(), more: kind.more || [] });
    if (!group) return;
    document.title = `${group.name} — deckdumpster`;
    if (group.description) head.querySelector('.titles').insertAdjacentHTML('beforeend', `<p class="desc">${esc(group.description)}</p>`);
  }

  function drawViews() {
    byId('view').innerHTML = [['list', '☰', 'List'], ['grid', '▦', 'Grid']].map(([k, icon, label]) =>
      `<button type="button" data-view="${k}" aria-pressed="${S.view === k}" aria-label="${label}" title="${label}">${icon}<span class="not-phone"> ${label}</span></button>`).join('');
  }

  function sortBy(sort, dir) {
    S.sort = sort;
    S.dir = dir;
    save();
    drawList();
  }

  const flipped = () => S.dir === 'asc' ? 'desc' : 'asc';

  byId('viewmore').addEventListener('click', e => {
    const grouping = Object.entries(kind.groups);
    DD.menu(e.currentTarget, [
      ...(grouping.length > 1 ? [{ heading: 'Group by' }, ...grouping.map(([k, g]) => ({ label: g.label, checked: S.group === k,
        onSelect: () => { S.group = k; save(); drawList(); } })), '-'] : []),
      // Choosing the sort already on turns it around.
      { heading: 'Sort by' },
      ...kind.sorts.map(k => ({ label: SORT[k][0] + (S.sort === k ? (S.dir === 'asc' ? ' ▲' : ' ▼') : ''), checked: S.sort === k,
        onSelect: () => sortBy(k, S.sort === k ? flipped() : SORT[k][1]) })),
    ]);
  });

  byId('view').addEventListener('click', e => {
    const button = e.target.closest('[data-view]');
    if (!button) return;
    S.view = button.dataset.view;
    save();
    drawViews();
    drawList();
  });

  byId('q').addEventListener('input', e => setQuery(e.target.value));

  // The key's counts are searches; one that is already the search clears it.
  byId('head').addEventListener('click', e => {
    const key = e.target.closest('.statekey');
    if (key) setQuery(S.q.trim() === key.dataset.q ? '' : key.dataset.q);
  });

  const follow = row => { location.href = row.querySelector('a.nm').href; };
  byId('list').addEventListener('click', async e => {
    const t = e.target;
    const fold = t.closest('[data-fold]');
    if (fold) {
      const id = fold.dataset.fold;
      if (!open.delete(id)) open.add(id);
      drawList();
      byId('list').querySelector(`[data-fold="${CSS.escape(id)}"]`).focus();
      return;
    }
    const head = t.closest('.chead [data-sort]');
    if (head) {
      const sort = head.dataset.sort;
      sortBy(sort, S.sort === sort ? flipped() : SORT[sort][1]);
      return;
    }
    const term = t.closest('[data-q]');
    if (term) { e.preventDefault(); setQuery(term.dataset.q); return; }
    if (t.closest('[data-reset]')) { setQuery(''); return; }
    if (t.closest('[data-new]')) { kind.actions().find(a => a.primary).onSelect(); return; }
    const row = t.closest('.trow[data-i]');
    if (row && !t.closest('a, button')) follow(row);
  });
  byId('list').addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.matches('.trow')) follow(e.target);
  });

  // ── Forms: one sheet for every create ──
  // submit() does the write and returns where to go, or nothing to stay and redraw; a refusal is said
  // in the form.
  function formSheet(title, body, button, submit, buttonClass = 'btn-primary') {
    const sheet = DD.sheet(`<h2>${title}</h2><form class="form" novalidate>${body}<p class="err" role="alert" hidden></p>
      <div class="foot"><button type="button" class="btn btn-ghost" data-close>Cancel</button><button class="btn ${buttonClass}">${button}</button></div></form>`);
    const form = sheet.el.querySelector('form');
    form.addEventListener('submit', async e => {
      e.preventDefault();
      const save = form.querySelector('.foot button:last-child'), err = form.querySelector('.err');
      err.hidden = true;
      save.disabled = true;
      try {
        const to = await submit(form);
        if (to) {
          location.href = to;
        } else {
          sheet.close();
          await load();
        }
      } catch (failure) {
        err.textContent = failure.message;
        err.hidden = false;
        save.disabled = false;
      }
    });
    form.querySelector('input, select')?.focus();
    return sheet;
  }
  const need = (value, message) => { if (!value) throw new Error(message); return value; };
  const value = id => byId(id).value.trim() || null;
  const field = (id, label, attrs = '') => `<div class="form-group"><label for="${id}">${label}</label><input id="${id}" ${attrs}></div>`;
  const select = (id, label, options) => `<div class="form-group"><label for="${id}">${label}</label><select id="${id}">${options}</select></div>`;
  const option = (v, label) => `<option value="${esc(v)}">${esc(label)}</option>`;
  const segment = (attr, choices, on) => choices.map(([k, label]) => `<button type="button" data-${attr}="${k}" aria-pressed="${k === on}">${label}</button>`).join('');
  const press = button => { for (const b of button.parentNode.children) b.setAttribute('aria-pressed', String(b === button)); };

  function newContainer(noun, fields, fill, read) {
    formSheet(`New ${noun}`, fields(), `Create ${noun}`, async () => {
      const data = read();
      need(data.name, 'Name is required');
      const made = await call(`/api/${noun === 'box' ? 'boxes' : 'binders'}`, data);
      return `/${noun === 'box' ? 'boxes' : 'binders'}/${made.id}`;
    });
    fill({});
  }

  function newGroup() {
    formSheet('New group', `<p class="muted">A group files decks together: a set of packs, a gauntlet.</p>
      ${field('g-name', 'Name', 'required')}
      <div class="form-group"><label for="g-description">Description</label><textarea id="g-description"></textarea></div>`,
    'Create group', async () => {
      const made = await call('/api/deck-groups', { name: need(value('g-name'), 'Name is required'), description: value('g-description') });
      return `/deck-groups/${made.id}`;
    });
  }

  function editGroup() {
    formSheet('Edit group', `${field('g-name', 'Name', 'required')}
      <div class="form-group"><label for="g-description">Description</label><textarea id="g-description"></textarea></div>
      ${field('g-format', 'Format label (optional)', 'placeholder="Jumpstart"')}`,
    'Save', async () => {
      await call(groupUrl, { name: byId('g-name').value, description: value('g-description'), format: value('g-format') }, 'PUT');
    });
    byId('g-name').value = group.name;
    byId('g-description').value = group.description || '';
    byId('g-format').value = group.format || '';
  }

  function releaseGroup() {
    const decks = count(group.decks.length, 'deck');
    formSheet('Release all decks?', `<p>Every deck in ${esc(group.name)} gives up its cards, which go back to the collection:
      ${decks}, ${count(group.card_count, 'card')}. Each deck keeps its list, so it can be built again.</p>`,
    `Release ${decks}`, async () => {
      await call(`${groupUrl}/release`, {});
    });
  }

  function deleteDraft() {
    formSheet('Delete this draft?', `<p>The draft's decks and ${esc(group.name)} are deleted. Your cube and collection are not changed.</p>`,
    'Delete draft', async () => {
      await call(`/api/drafts/${group.draft_id}`, undefined, 'DELETE');
      return '/decks';
    }, 'btn-danger');
  }

  function deleteGroup() {
    const decks = count(group.decks.length, 'deck');
    const choice = (mode, label, hint) => `<label class="choice"><input type="radio" name="del-mode" value="${mode}"${mode === 'ungroup' ? ' checked' : ''}>
      <span>${label}</span><small>${hint}</small></label>`;
    formSheet(`Delete ${esc(group.name)}?`, `${choice('ungroup', 'Keep the decks', `${decks} stay, ungrouped, with their cards.`)}
      ${choice('delete_decks', 'Delete the decks too', `${decks} are deleted; their cards go back to the collection.`)}`,
    'Delete group', async form => {
      await call(`${groupUrl}?decks=${new FormData(form).get('del-mode')}`, undefined, 'DELETE');
      return '/decks';
    }, 'btn-danger');
  }

  // A blank deck, or one imported from a preconstructed or Jumpstart decklist.
  function newDeck() {
    let mode = 'blank', state = 'idea', chosen = null, listed = [];
    const sheet = formSheet('New deck', `<div class="seg" role="group" aria-label="Start from">${segment('mode', [['blank', 'Blank'], ['precon', 'Preconstructed'], ['jumpstart', 'Jumpstart']], mode)}</div>
      <div class="form" id="mode-blank">${blankDeckFieldsHtml()}${select('f-group', 'Group', option('', 'None') + deckGroups.map(g => option(g.name, g.name)).join(''))}</div>
      <div class="form" id="mode-import" hidden>
        <div class="two">${select('f-set', 'Set', '')}${select('f-deck', 'Deck', '')}</div>
        <div class="chips" id="f-variations" role="group" aria-label="Variation" hidden></div>
        ${field('f-custom', 'Custom name (optional)', 'placeholder="The deck\'s own name"')}
        <p class="preview" id="f-preview" hidden></p>
      </div>
      <div class="form-group"><span class="label">State</span><div class="seg" role="group" aria-label="State">${segment('state', STATE_ORDER.map(s => [s, STATE_LABELS[s]]), state)}</div></div>
      <details><summary>Sleeves, deck box, storage</summary><div class="form">${field('f-sleeve', 'Sleeve color')}${field('f-deckbox', 'Deck box')}${field('f-location', 'Storage location')}</div></details>`,
    'Create deck', async () => {
      const where = { state, sleeve_color: value('f-sleeve'), deck_box: value('f-deckbox'), storage_location: value('f-location') };
      if (mode === 'blank') {
        const data = { ...blankDeckRead(), deck_group: value('f-group'), ...where };
        need(data.name, 'Name is required');
        return `/decks/${(await call('/api/decks', data)).id}`;
      }
      const made = await call('/api/precons/import', { set_code: need(value('f-set'), 'Pick a set and a deck'),
        deck_name: need(chosen, 'Pick a set and a deck'), custom_name: value('f-custom'), ...where });
      // The import takes no group, so a deck made on a group's page is filed there after.
      if (group) await call(`/api/decks/${made.deck.id}`, { deck_group: group.name }, 'PUT');
      return `/decks/${made.deck.id}`;
    });
    if (group) byId('f-group').value = group.name;
    const form = sheet.el.querySelector('form');
    const save = form.querySelector('.foot .btn-primary');
    const preview = byId('f-preview'), variations = byId('f-variations');

    // The deck picked, and how many cards it brings.
    function pick(deckName) {
      chosen = deckName;
      const decks = mode === 'jumpstart' ? listed.flatMap(g => g.variations) : listed;
      const deck = decks.find(d => d.name === deckName);
      preview.hidden = !deck;
      if (deck) preview.textContent = `Will import ${deck.main_count} cards from ${deck.name} (${value('f-set').toUpperCase()}) into a new deck with the expected list filled in.`;
    }

    async function pickSets() {
      const kindAsked = mode;
      byId('f-set').innerHTML = option('', 'Loading…');
      byId('f-deck').innerHTML = '';
      byId('f-custom').value = '';
      variations.hidden = true;
      listed = [];
      pick(null);
      const sets = await call(`/api/precons/sets?kind=${kindAsked}`);
      if (mode !== kindAsked) return;
      byId('f-set').innerHTML = sets.length
        ? option('', 'Pick a set') + sets.map(s => option(s.set_code, `${s.set_name} — ${count(s.deck_count, 'deck')}`)).join('')
        : option('', 'No decklists found — run `mtg data fetch`');
    }

    form.addEventListener('click', e => {
      const modeButton = e.target.closest('[data-mode]'), stateButton = e.target.closest('[data-state]'), variation = e.target.closest('[data-variation]');
      if (modeButton) {
        press(modeButton);
        mode = modeButton.dataset.mode;
        byId('mode-blank').hidden = mode !== 'blank';
        byId('mode-import').hidden = mode === 'blank';
        save.textContent = mode === 'blank' ? 'Create deck' : 'Import deck';
        form.querySelector('[for="f-deck"]').textContent = mode === 'jumpstart' ? 'Theme' : 'Deck';
        if (mode !== 'blank') pickSets();
      }
      if (stateButton) { press(stateButton); state = stateButton.dataset.state; }
      if (variation) { press(variation); pick(variation.dataset.variation); }
    });
    byId('f-set').addEventListener('change', async () => {
      const set = value('f-set'), kindAsked = mode;
      variations.hidden = true;
      pick(null);
      byId('f-deck').innerHTML = '';
      if (!set) return;
      const decks = await call(`/api/precons/decks?kind=${kindAsked}&set_code=${encodeURIComponent(set)}`);
      if (mode !== kindAsked || value('f-set') !== set) return;
      listed = decks;
      byId('f-deck').innerHTML = mode === 'jumpstart'
        ? option('', 'Pick a theme') + decks.map(g => option(g.base_name, g.base_name + (g.variations.length > 1 ? ` (${g.variations.length} variants)` : ''))).join('')
        : option('', 'Pick a deck') + decks.map(d => option(d.name, `${d.name} — ${d.type || ''}`)).join('');
    });
    byId('f-deck').addEventListener('change', () => {
      if (mode !== 'jumpstart') { pick(value('f-deck')); return; }
      const theme = listed.find(g => g.base_name === value('f-deck'));
      variations.hidden = !theme || theme.variations.length === 1;
      variations.innerHTML = theme ? theme.variations.map((v, i) => `<button type="button" class="chip" data-variation="${esc(v.name)}" aria-pressed="${i === 0}">${
        esc(v.distinct?.length ? v.distinct.join(', ') : v.variation != null ? `#${v.variation}` : v.name)}</button>`).join('') : '';
      pick(theme ? theme.variations[0].name : null);
    });
  }

  function newCube() {
    const RARITIES = [['common', 2], ['uncommon', 2], ['rare', 1], ['mythic', 1]];
    let mode = 'empty';
    const sheet = formSheet('New cube', `${field('nc-name', 'Name', 'required')}${field('nc-description', 'Description')}
      <div class="form-group"><span class="label">List</span><div class="seg" role="group" aria-label="List">${segment('mode', [['empty', 'Empty'], ['rule', 'From a set rule']], mode)}</div></div>
      <div class="form" id="nc-rule" hidden>
        <div class="two">${field('nc-set', 'Set code', 'maxlength="6"')}<label class="inline"><input type="checkbox" id="nc-no-basics" checked> No basic lands</label></div>
        <div class="form-group"><span class="label">Copies of each card, by rarity</span><div class="four">${RARITIES.map(([r, n]) => field(`nc-qty-${r}`, capitalize(r), `type="number" min="0" step="1" value="${n}"`)).join('')}</div></div>
      </div>`,
    'Create cube', async () => {
      const cube = { name: need(value('nc-name'), 'Name is required'), description: value('nc-description') || '' };
      const qty = Object.fromEntries(RARITIES.map(([r]) => [r, value(`nc-qty-${r}`)]));
      if (mode === 'rule' && Object.values(qty).some(n => n === null || !Number.isInteger(Number(n)))) throw new Error('each quantity must be a whole number');
      const { id } = await call('/api/cubes', cube);
      if (mode === 'rule') {
        try {
          await call(`/api/cubes/${id}/build`, { set_code: value('nc-set') || '', no_basics: byId('nc-no-basics').checked,
            qty: Object.fromEntries(Object.entries(qty).map(([r, n]) => [r, Number(n)])) });
        } catch (refused) {
          const gone = await fetch(`/api/cubes/${id}?packs=detach`, { method: 'DELETE' });
          if (!gone.ok) throw new Error(`${refused.message} (and the half-made cube ${id} could not be removed)`);
          throw refused;
        }
      }
      return `/cubes/${id}`;
    });
    sheet.el.querySelector('form').addEventListener('click', e => {
      const button = e.target.closest('[data-mode]');
      if (!button) return;
      press(button);
      mode = button.dataset.mode;
      byId('nc-rule').hidden = mode !== 'rule';
      sheet.el.querySelector('.foot .btn-primary').textContent = mode === 'rule' ? 'Create and build' : 'Create cube';
    });
  }

  function newOrder() {
    const now = new Date();
    const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    formSheet('Record an order', `<p class="muted">For an order with no page to import: its cards are added as ordered, and arrive when you receive them.</p>
      <div class="two">${field('o-seller', 'Seller', 'required')}${select('o-source', 'Source', Object.entries(SOURCE).map(([k, [label]]) => option(k, label)).join(''))}</div>
      <div class="two">${field('o-number', 'Order number')}${field('o-date', 'Date', `type="date" value="${today}"`)}</div>
      <div class="form-group"><label for="o-lines">Cards, one a line: quantity, name, (SET), number, *F* for foil, price each</label>
        <textarea id="o-lines" rows="5" placeholder="1 Laboratory Maniac (ISD) 61 2.13"></textarea></div>
      <div class="two">${field('o-due', 'Expected delivery', 'type="date"')}${field('o-total', 'Total', 'type="number" min="0" step="0.01"')}</div>`,
    'Record order', async () => {
      const made = await call('/api/orders', { seller_name: need(value('o-seller'), 'Seller is required'), source: value('o-source'),
        order_number: value('o-number'), order_date: value('o-date'), estimated_delivery: value('o-due'),
        total: value('o-total') === null ? null : Number(value('o-total')), lines: byId('o-lines').value });
      return `/orders/${made.id}`;
    });
  }

  const input = byId('q');
  input.placeholder = kind.placeholder;
  input.value = S.q;
  drawViews();
  try {
    await load();
  } catch (failure) {
    // A group that is gone, or was never there, says so where its decks would be.
    byId('list').innerHTML = `<div class="empty"><p>${esc(failure.message)}</p><a class="btn" href="/decks">All decks</a></div>`;
    throw failure;
  }

  // /cubes?set=<code> (a set page's "Build a set cube") opens New cube on that set's rule.
  const fromSet = name === 'cubes' && new URLSearchParams(location.search).get('set');
  if (fromSet) {
    newCube();
    document.querySelector('.sheet [data-mode="rule"]').click();
    byId('nc-set').value = fromSet;
  }
})();
