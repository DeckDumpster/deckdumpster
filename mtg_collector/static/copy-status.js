/* copy-status.js — what a copy's change of status is called. What a copy may become
   (allowed_statuses) comes with the copy from the server; this file holds no rule of its own. */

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
})();
