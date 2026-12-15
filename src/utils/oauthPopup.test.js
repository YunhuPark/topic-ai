import assert from 'node:assert/strict';
import test from 'node:test';
import { callbackOrigins, isExpectedOAuthMessage, socialLoginSession } from './oauthPopup.js';

test('production trusts only its API origin, never loopback or sibling ports', () => {
  const origins = callbackOrigins('https://api.example.invalid/path');
  assert.deepEqual(origins, ['https://api.example.invalid']);
  const popup = {};
  for (const origin of ['http://127.0.0.1:8000', 'http://localhost:8000', 'https://api.example.invalid:8443', 'null']) {
    assert.equal(isExpectedOAuthMessage({ source: popup, origin, data: { provider: 'google_login', ok: true } }, popup, 'google_login', origins), false);
  }
});

test('loopback aliases preserve the configured protocol and port only in development', () => {
  assert.deepEqual(callbackOrigins('http://localhost:8000'), ['http://localhost:8000', 'http://127.0.0.1:8000']);
  assert.deepEqual(callbackOrigins('https://127.0.0.1:9443'), ['https://127.0.0.1:9443', 'https://localhost:9443']);
  assert.deepEqual(callbackOrigins('https://localhost.example.invalid'), ['https://localhost.example.invalid']);
});

test('only the exact opened popup with the expected provider and boolean result is accepted', () => {
  const popup = {};
  const origins = callbackOrigins('https://api.example.invalid');
  const event = { source: popup, origin: origins[0], data: { provider: 'kakao_login', ok: true } };
  assert.equal(isExpectedOAuthMessage(event, popup, 'kakao_login', origins), true);
  for (const changed of [{ source: {} }, { source: null }, { data: { provider: 'google_login', ok: true } }, { data: { provider: 'kakao_login', ok: 'true' } }, { data: null }]) {
    assert.equal(isExpectedOAuthMessage({ ...event, ...changed }, popup, 'kakao_login', origins), false);
  }
  assert.equal(isExpectedOAuthMessage({ ...event, source: null }, null, 'kakao_login', origins), false);
  assert.equal(isExpectedOAuthMessage({ ...event, data: { ...event.data, ok: false } }, popup, 'kakao_login', origins), true);
});

test('malformed success cannot become a stored login session', () => {
  const result = { ok: true, token: 'fixture-token', email: 'fixture@example.invalid' };
  assert.deepEqual(socialLoginSession(result), { token: result.token, email: result.email });
  for (const changed of [{ ok: false }, { token: undefined }, { token: {} }, { token: ' ' }, { email: undefined }, { email: {} }, { email: ' ' }, { email: 'x'.repeat(255) }]) {
    assert.throws(() => socialLoginSession({ ...result, ...changed }));
  }
});
