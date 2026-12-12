/* order-delivery.js — an order's expected delivery, as Orders and Order detail read it.
   estimated_delivery is free text from the order parser or the person: it is shown as
   stored, and read as a date only to sort and to say whether it has passed. */

/** The local day the text names, or NaN when it names none. */
function deliveryTime(text) {
  if (!text) return NaN;
  // The appended time keeps a bare day local; alone, some forms are read as UTC midnight.
  const t = Date.parse(`${text} 00:00`);
  // The browser supplies 2001 for a day written without a year.
  return new Date(t).getFullYear() > 2001 ? t : NaN;
}

/** Copies still on order after the expected day. Shown, never stored. */
function isOverdue(estimatedDelivery, orderedCount) {
  return orderedCount > 0 && deliveryTime(estimatedDelivery) < new Date().setHours(0, 0, 0, 0);
}
