import { createHash, randomBytes } from 'node:crypto';

// Offline confirmation flow. A hosted implementation must replace both maps
// with a transactional store and explicitly wire a staging-only mail sender.
export function createConfirmationRehearsal(now = Date.now) {
  const pending = new Map();
  const confirmed = new Set();
  const digest = value => createHash('sha256').update(value).digest('hex');
  return {
    issue(email) {
      const address = email.trim().toLowerCase();
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) throw new Error('Invalid address');
      const token = randomBytes(32).toString('base64url');
      pending.set(digest(token), { address: digest(address), expires: now() + 30 * 60 * 1000 });
      return token;
    },
    confirm(token, method) {
      // Link previews and prefetchers can GET a confirmation screen.
      if (method !== 'POST' || typeof token !== 'string' || token.length !== 43) return false;
      const key = digest(token);
      const request = pending.get(key);
      pending.delete(key);
      if (!request || request.expires <= now() || confirmed.has(request.address)) return false;
      confirmed.add(request.address);
      return true;
    },
    get count() { return confirmed.size; }
  };
}
