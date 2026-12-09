import assert from 'node:assert/strict';
import test from 'node:test';
import { syncProgress, isTerminalSyncStatus } from './syncStatus.js';

test('refreshed Google token renders held, never a completed sync', () => {
  const result = syncProgress({ status: 'held', authentication: 'token_refreshed', lastCount: 8 });
  assert.equal(result.state, 'held');
  assert.equal(result.value, 0);
  assert.match(result.text, /토큰 갱신 확인.*색인 보류/);
  assert.equal(isTerminalSyncStatus('held'), true);
});

test('a hold without authentication does not claim token verification', () => {
  const result = syncProgress({ status: 'held', authentication: 'not_checked' });
  assert.equal(result.text, '색인 보류 · 인증 미확인');
  assert.equal(isTerminalSyncStatus('running'), false);
});

test('other provider completion and error retain their meanings', () => {
  assert.equal(syncProgress({ status: 'done', lastCount: 4 }).text, '4개 가져옴');
  assert.equal(syncProgress({ status: 'done', lastCount: 0 }).text, '최신 상태');
  assert.equal(syncProgress({ status: 'error' }).state, 'error');
  assert.equal(isTerminalSyncStatus('error'), true);
});
