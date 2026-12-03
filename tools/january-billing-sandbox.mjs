import { createHmac, timingSafeEqual } from 'node:crypto';

// Local rehearsal only. No HTTP listener, checkout, provider API or database writes.
export function createBillingSandbox({ secret, priceId, now = Date.now }) {
  if (!secret || !priceId) throw new Error('Sandbox secret and price are required');
  const bindings = new Map();
  const seen = new Set();
  const subscriptions = new Map();
  const transactions = new Map();
  const refunds = new Map();

  function verify(body, header) {
    const parts = (header || '').split(';').map(part => part.trim());
    const timestamps = parts.filter(part => /^ts=\d+$/.test(part));
    if (timestamps.length !== 1) return false;
    const timestamp = timestamps[0].slice(3);
    if (Math.abs(now() / 1000 - Number(timestamp)) > 5) return false;
    const expected = createHmac('sha256', secret).update(timestamp + ':').update(body).digest();
    return parts.filter(part => /^h1=[0-9a-f]{64}$/i.test(part))
      .some(part => timingSafeEqual(expected, Buffer.from(part.slice(3), 'hex')));
  }

  function receive(body, header) {
    if (!verify(body, header)) return 'bad-signature';
    const event = JSON.parse(body);
    if (!/^evt_[a-z0-9]+$/i.test(event.event_id) || !Number.isFinite(Date.parse(event.occurred_at))) {
      return 'invalid-event';
    }
    if (seen.has(event.event_id)) return 'duplicate';
    const data = event.data;
    if (!data || typeof data.id !== 'string' || typeof event.event_type !== 'string') return 'invalid-event';
    const when = Date.parse(event.occurred_at);
    if (event.event_type.startsWith('subscription.') &&
        ['active', 'past_due', 'canceled', 'paused', 'trialing'].includes(data.status)) {
      if (!bindings.has(data.customer_id)) return 'unbound-customer';
      const previous = subscriptions.get(data.id);
      if (previous?.customerId && previous.customerId !== data.customer_id) return 'customer-mismatch';
      if (!previous || when > previous.when) {
        subscriptions.set(data.id, {
          when, customerId: data.customer_id, status: data.status,
          isProPrice: data.items?.some(item => item.price?.id === priceId),
          until: Date.parse(data.current_billing_period?.ends_at),
          cancelAt: data.scheduled_change?.action === 'cancel'
            ? Date.parse(data.scheduled_change.effective_at) : NaN
        });
      }
    } else if (event.event_type === 'transaction.completed' && data.subscription_id) {
      const binding = subscriptions.get(data.subscription_id);
      if (!binding || binding.customerId !== data.customer_id) return 'subscription-unverified';
      if (!transactions.has(data.id)) transactions.set(data.id, { subscriptionId: data.subscription_id, when });
    } else if (event.event_type.startsWith('adjustment.') && data.action === 'refund' &&
        data.status === 'approved' && data.type === 'full') {
      const transaction = transactions.get(data.transaction_id);
      if (!transaction) return 'transaction-unverified';
      const previous = refunds.get(transaction.subscriptionId) ?? -Infinity;
      refunds.set(transaction.subscriptionId, Math.max(previous, transaction.when));
    }
    seen.add(event.event_id);
    return 'processed';
  }

  function entitlement(userId) {
    for (const [id, subscription] of subscriptions) {
      if (bindings.get(subscription.customerId) !== userId || !subscription.isProPrice ||
          subscription.status !== 'active' || !(now() < subscription.until) || now() >= subscription.cancelAt) continue;
      const revokedAt = refunds.get(id) ?? -Infinity;
      if ([...transactions.values()].some(t => t.subscriptionId === id && t.when > revokedAt)) return 'pro';
    }
    return 'free';
  }

  return {
    receive, entitlement,
    checkoutEnabled: false,
    bindCustomer(customerId, userId) {
      if (!customerId || !userId || bindings.has(customerId)) throw new Error('Customer binding must be unique');
      bindings.set(customerId, userId);
    }
  };
}
