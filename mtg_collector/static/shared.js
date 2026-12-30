/* shared.js — formatting and escaping helpers, and the empty state's markup. */

/** Format a numeric value as USD with thousands separators (e.g. 3667.51 → "$3,667.51").
    Returns "$0.00" for null/undefined/NaN inputs. */
function formatPrice(value) {
  const n = parseFloat(value);
  if (!Number.isFinite(n)) return '$0.00';
  return '$' + n.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

/** HTML-escape a string. */
function esc(s) {
  if (s == null) return '';
  const d = document.createElement('div');
  d.textContent = String(s);
  return d.innerHTML;
}

/** The one empty state: a sentence saying what is absent, then the action that fills it.
    action is {label, href} for a link or {label, onclick} for a button; omit it only
    where no action fills the state (loading, errors). */
function emptyState(sentence, action) {
  const attr = s => esc(s).replace(/"/g, '&quot;');
  let control = '';
  if (action) {
    control = action.href
      ? `<a class="empty-state-action" href="${attr(action.href)}">${esc(action.label)}</a>`
      : `<button type="button" class="empty-state-action" onclick="${attr(action.onclick)}">${esc(action.label)}</button>`;
  }
  return `<div class="empty-state"><p>${esc(sentence)}</p>${control}</div>`;
}

/** Safely parse a JSON field (stored as TEXT in SQLite). Returns [] on failure. */
function parseJsonField(val) {
  if (!val) return [];
  if (Array.isArray(val)) return val;
  try { return JSON.parse(val); } catch { return []; }
}

// The words for a stored value history that is behind: when it was written, if it ever was.
function valueHistoryAge(history) {
  if (history.written_at === null) return 'The value history has not been worked out yet. It is written overnight.';
  const when = new Date(history.written_at).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  return `Value history as of ${when}`;
}
