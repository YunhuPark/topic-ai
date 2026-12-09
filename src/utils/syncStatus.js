export function isTerminalSyncStatus(status) {
  return ['done', 'error', 'held'].includes(status);
}

export function syncProgress(item) {
  if (item.status === 'held') {
    return {
      state: 'held', value: 0,
      text: item.authentication === 'token_refreshed'
        ? '토큰 갱신 확인 · 색인 보류' : '색인 보류 · 인증 미확인',
    };
  }
  if (item.status === 'error') return { state: 'error', value: 100, text: '실패' };
  if (item.status === 'done') {
    return { state: 'done', value: 100, text: item.lastCount > 0 ? `${item.lastCount}개 가져옴` : '최신 상태' };
  }
  if (item.phase === 'embedding' && item.total) {
    return { state: 'running', value: Math.round((item.done / item.total) * 100), text: `${item.done}/${item.total}` };
  }
  if (item.phase === 'queued') return { state: 'running', value: 0, text: '대기 중' };
  return { state: 'running', value: null, text: '문서 확인 중' };
}
