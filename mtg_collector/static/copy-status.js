/* copy-status.js — one copy's status and delete controls, shared by Card detail
   and Collection's card modal. What a copy may become (allowed_statuses) and
   whether its status allows deleting it (status_allows_delete) come with the copy from
   /api/collection/copies; this file holds no rule of its own. */

(function () {
  const LABELS = {
    listed: 'Listed', sold: 'Sold', traded: 'Traded', gifted: 'Gifted', lost: 'Lost',
    removed: 'Removed', ordered: 'Ordered',
  };
  // Going back to owned reads differently depending on where the copy is.
  const TO_OWNED = { listed: 'Unlist', lost: 'Found', ordered: 'Owned' };

  function label(from, to) {
    return to === 'owned' ? TO_OWNED[from] || 'Back to owned' : LABELS[to];
  }

  window.copyStatusLabel = label;

  window.copyStatusControls = function (copy) {
    const allowed = copy.allowed_statuses;
    const price = allowed.includes('sold')
      ? '<input type="number" step="0.01" placeholder="Price" class="dispose-price">'
      : '';
    const change = `<select class="dispose-select">
          <option value="">Dispose...</option>
          ${allowed.map(to => `<option value="${to}">${label(copy.status, to)}</option>`).join('')}
        </select>
        ${price}
        <input type="text" placeholder="Note" class="dispose-note">
        <button class="dispose-btn" data-id="${copy.id}" disabled>Dispose</button>`;
    const remove = copy.status_allows_delete
      ? `<button class="delete-copy-btn" data-id="${copy.id}">Delete</button>`
      : '';
    return `<div class="dispose-controls">${change}${remove}</div>`;
  };

  /* Wire every control under `container`; `onDone` runs after a change lands.
     A refusal shows the server's message. */
  window.wireCopyStatusControls = function (container, onDone) {
    async function send(btn, idle, busy, url, options) {
      btn.disabled = true;
      btn.textContent = busy;
      const r = await fetch(url, options);
      if (r.ok) {
        onDone();
        return;
      }
      const err = await r.json();
      alert(err.error || `${idle} failed`);
      btn.disabled = false;
      btn.textContent = idle;
    }

    container.querySelectorAll('.dispose-select').forEach(sel => {
      sel.addEventListener('change', () => {
        sel.closest('.dispose-controls').querySelector('.dispose-btn').disabled = !sel.value;
      });
    });
    container.querySelectorAll('.dispose-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const controls = btn.closest('.dispose-controls');
        const newStatus = controls.querySelector('.dispose-select').value;
        if (!newStatus) return;
        const priceInput = controls.querySelector('.dispose-price');
        const noteInput = controls.querySelector('.dispose-note');
        const body = { new_status: newStatus };
        if (priceInput && priceInput.value) body.sale_price = parseFloat(priceInput.value);
        if (noteInput.value) body.note = noteInput.value;
        send(btn, 'Dispose', 'Saving...', `/api/collection/${btn.dataset.id}/dispose`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
      });
    });
    container.querySelectorAll('.delete-copy-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        if (!confirm(`Delete copy #${btn.dataset.id}? This cannot be undone.`)) return;
        send(btn, 'Delete', 'Deleting...', `/api/collection/${btn.dataset.id}?confirm=true`,
          { method: 'DELETE' });
      });
    });
  };
})();
