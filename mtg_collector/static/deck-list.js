// What a list of decks shows, on /decks and on a deck group's page. Needs shared.js.
const STATE_LABELS = {idea: 'Idea', ready: 'Ready', constructed: 'Constructed'};
const STATE_ORDER = ['idea', 'ready', 'constructed'];

const capitalize = s => s ? s.charAt(0).toUpperCase() + s.slice(1) : '';

function getCardCount(d) {
  const isVirtual = (d.state || 'idea') !== 'constructed';
  return isVirtual && d.card_count === 0 && d.expected_card_count ? d.expected_card_count : d.card_count;
}

function getNotes(d) {
  const text = d.plan || d.description || '';
  const words = text.split(/\s+/);
  return words.length > 25 ? words.slice(0, 25).join(' ') + '...' : text;
}

function renderDeckColors(deck) {
  const colorsStr = deck.deck_colors;
  if (!colorsStr) return '';
  const valid = ['W', 'U', 'B', 'R', 'G'];
  // Format: "R:12,B:8,G:3" — already sorted by count desc from SQL
  const entries = colorsStr.split(',')
    .map(s => { const [c, n] = s.split(':'); return [c, parseInt(n) || 1]; })
    .filter(([c]) => valid.includes(c));
  if (!entries.length) return '';
  const maxCount = entries[0][1];
  return entries.map(([color, count]) => {
    const ratio = maxCount > 1 ? (count - 1) / (maxCount - 1) : 1;
    const size = (0.7 + ratio * 0.5).toFixed(2);
    return `<i class="ms ms-${color.toLowerCase()} ms-cost ms-shadow" style="font-size:${size}rem"></i>`;
  }).join('');
}

const deckColorsHtml = d => d.deck_colors ? `<span class="deck-mana">${renderDeckColors(d)}</span>` : '';

// The fields a blank deck is made from, in every New Deck form.
function blankDeckFieldsHtml() {
  const formats = [['', '-- None --'], ['commander', 'Commander / EDH'], ['jumpstart', 'Jumpstart'],
    ['standard', 'Standard'], ['modern', 'Modern'], ['pioneer', 'Pioneer'], ['legacy', 'Legacy'],
    ['vintage', 'Vintage'], ['pauper', 'Pauper']];
  return `
    <div class="form-group"><label for="f-name">Name *</label><input type="text" id="f-name" placeholder="My Commander Deck"></div>
    <div class="form-group"><label for="f-format">Format</label><select id="f-format">${
      formats.map(([value, label]) => `<option value="${value}">${label}</option>`).join('')}</select></div>
    <div class="form-group"><label for="f-description">Description</label><textarea id="f-description" rows="2"></textarea></div>`;
}

// The POST /api/decks body of those fields.
function blankDeckRead() {
  const text = id => document.getElementById(id).value.trim() || null;
  return {name: text('f-name'), format: text('f-format'), description: text('f-description')};
}

// The part of containerList's options that is about decks.
const DECK_LIST = {
  href: d => `/decks/${d.id}`,
  cards: getCardCount,
  before: [
    {key: 'colors', label: 'Colors', sort: d => d.deck_colors, cell: deckColorsHtml},
    {key: 'format', label: 'Format', sort: d => d.format, cell: d => esc(capitalize(d.format))},
    {key: 'state', label: 'State', sort: d => STATE_ORDER.indexOf(d.state || 'idea'),
      cell: d => esc(STATE_LABELS[d.state || 'idea'])},
  ],
  after: [
    {key: 'notes', label: 'Notes', sort: getNotes, cls: 'notes-col',
      cell: d => `<span title="${esc(d.plan || d.description).replace(/"/g, '&quot;')}">${esc(getNotes(d))}</span>`},
  ],
  meta: d => {
    const st = d.state || 'idea';
    return `${deckColorsHtml(d)}
      ${d.is_precon ? '<span><span class="badge precon">Precon</span></span>' : ''}
      <span><span class="badge state-${st}">${esc(STATE_LABELS[st] || st)}</span></span>
      ${d.format ? `<span><span class="badge">${esc(d.format)}</span></span>` : ''}
      ${d.storage_location ? `<span>${esc(d.storage_location)}</span>` : ''}
      ${d.plan ? `<span class="deck-plan">${esc(d.plan)}</span>` : ''}
      ${!d.plan && d.description ? `<span>${esc(d.description)}</span>` : ''}`;
  },
};
