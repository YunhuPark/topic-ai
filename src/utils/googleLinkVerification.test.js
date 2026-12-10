import assert from 'node:assert/strict';
import test from 'node:test';
import { isExpectedLinkMessage, verifiedGoogleLink, googleVerificationRequest } from './googleLinkVerification.js';

test('only the exact opened popup and trusted origin may deliver a result', () => {
  const popup = {};
  const event = { origin: 'https://api.example.invalid', source: popup, data: { provider: 'google', ok: true } };
  const origins = [event.origin];
  assert.ok(isExpectedLinkMessage(event, popup, 'google', origins));
  assert.equal(isExpectedLinkMessage({ ...event, source: {} }, popup, 'google', origins), false);
  assert.equal(isExpectedLinkMessage({ ...event, origin: 'https://other.invalid' }, popup, 'google', origins), false);
});

test('verified callback produces memory-only pending state, never a saved result', () => {
  const input = { ok: true, state: 'verified_pending_save', verificationId: 'x'.repeat(43), expiresIn: 180, login: 'fixture@example.invalid' };
  assert.deepEqual(verifiedGoogleLink(input, 1000), { verificationId: input.verificationId, login: input.login, deadline: 181000 });
  for (const altered of [{ state: 'saved' }, { expiresIn: 181 }, { verificationId: 'short' }, { ok: false }]) {
    assert.throws(() => verifiedGoogleLink({ ...input, ...altered }, 1000));
  }
});

test('save/cancel requests contain only the pending ID and reject expired saves', () => {
  const pending = { verificationId: 'x'.repeat(43), deadline: 2000 };
  const request = googleVerificationRequest('confirm', pending, 1000);
  assert.equal(request.path, '/api/v1/auth/link/google/confirm');
  assert.deepEqual(JSON.parse(request.options.body), { verificationId: pending.verificationId });
  assert.throws(() => googleVerificationRequest('confirm', pending, 2000));
  assert.equal(googleVerificationRequest('cancel', pending, 2000).options.method, 'POST');
});
