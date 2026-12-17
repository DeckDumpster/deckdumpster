// What a list of decks shows, on /decks and on a deck group's page (lists.js).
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
