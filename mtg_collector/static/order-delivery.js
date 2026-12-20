/* order-delivery.js — an order's expected delivery, as Orders and Order detail read it.
   estimated_delivery and order_date are ISO dates (YYYY-MM-DD) or null; shipping_status is
   one of the words in SHIPPING_STATUS_LABELS or null. */

/** How a person reads a stored shipping status. */
const SHIPPING_STATUS_LABELS = { not_confirmed: 'Shipping not confirmed', shipped: 'Shipped', canceled: 'Canceled' };
const shippingLabel = status => SHIPPING_STATUS_LABELS[status] || '';

/** The local day the text names, or NaN when it names none. */
function deliveryTime(text) {
  if (!text) return NaN;
  // The appended time keeps a bare day local; alone, it is read as UTC midnight.
  return Date.parse(`${text}T00:00`);
}

/** Copies still on order after the expected day. Shown, never stored. */
function isOverdue(estimatedDelivery, orderedCount) {
  return orderedCount > 0 && deliveryTime(estimatedDelivery) < new Date().setHours(0, 0, 0, 0);
}
