import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import { test } from 'node:test';
import { createBillingSandbox } from '../tools/january-billing-sandbox.mjs';
import { createConfirmationRehearsal } from '../tools/january-confirmation-rehearsal.mjs';

test('waitlist confirmation counts one address only after explicit, fresh consent', () => {
  let now = 0;
  const flow = createConfirmationRehearsal(() => now);
  const token = flow.issue('Alice@example.test');
  assert.equal(flow.confirm(token, 'GET'), false);
  assert.equal(flow.count, 0);
  assert.equal(flow.confirm(token, 'POST'), true);
  assert.equal(flow.confirm(token, 'POST'), false);
  assert.equal(flow.confirm(flow.issue('alice@EXAMPLE.test'), 'POST'), false);
  const expired = flow.issue('bob@example.test');
  now += 30 * 60 * 1000;
  assert.equal(flow.confirm(expired, 'POST'), false);
  assert.equal(flow.count, 1);
});

test('signed sandbox lifecycle keeps the other account and checkout disabled', () => {
  let now = Date.parse('2026-12-03T12:00:00Z');
  const fixture = createBillingSandbox({ secret: 'fixture-only', priceId: 'price_test', now: () => now });
  fixture.bindCustomer('customer_a', 'account_a');
  assert.equal(fixture.checkoutEnabled, false);
  const send = (id, type, data, offset = 0, stale = false, changeBody = false) => {
    const body = JSON.stringify({ event_id: 'evt_' + id, event_type: type,
      occurred_at: new Date(now + offset).toISOString(), data });
    const ts = Math.floor(now / 1000) - (stale ? 10 : 0);
    const signature = createHmac('sha256', 'fixture-only').update(ts + ':' + body).digest('hex');
    return fixture.receive(changeBody ? body + ' ' : body, 'ts=' + ts + ';h1=' + signature);
  };
  const subscription = { id: 'sub_a', customer_id: 'customer_a', status: 'active',
    items: [{ price: { id: 'price_test' } }],
    current_billing_period: { ends_at: new Date(now + 60000).toISOString() } };
  const invoice = { id: 'txn_a', subscription_id: 'sub_a', customer_id: 'customer_a' };
  assert.equal(send('1', 'subscription.created', subscription, 0, false, true), 'bad-signature');
  assert.equal(send('1', 'subscription.created', subscription, 0, true), 'bad-signature');
  assert.equal(send('1', 'subscription.created', subscription), 'processed');
  assert.equal(fixture.entitlement('account_a'), 'free');
  assert.equal(send('2', 'transaction.completed', invoice, 10), 'processed');
  assert.equal(send('2', 'transaction.completed', invoice, 10), 'duplicate');
  assert.equal(fixture.entitlement('account_a'), 'pro');
  assert.equal(fixture.entitlement('account_b'), 'free');
  send('3', 'subscription.past_due', { ...subscription, status: 'past_due' }, 20);
  send('4', 'subscription.updated', subscription, 15);
  assert.equal(fixture.entitlement('account_a'), 'free');
  send('5', 'subscription.updated', { ...subscription, scheduled_change: {
    action: 'cancel', effective_at: new Date(now + 1000).toISOString()
  } }, 30);
  assert.equal(fixture.entitlement('account_a'), 'pro');
  now += 1000;
  assert.equal(fixture.entitlement('account_a'), 'free');
  send('6', 'subscription.updated', subscription);
  assert.equal(fixture.entitlement('account_a'), 'pro');
  send('7', 'adjustment.updated', { id: 'adj_a', action: 'refund',
    type: 'full', status: 'approved', transaction_id: 'txn_a' });
  assert.equal(fixture.entitlement('account_a'), 'free');
});
