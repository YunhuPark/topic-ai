// Local callback aliases are for local development only. A deployed API must
// never accept a callback from a different service running on the user's PC.
export function callbackOrigins(apiBase) {
  const api = new URL(apiBase);
  const origins = [api.origin];
  if (api.hostname === 'localhost' || api.hostname === '127.0.0.1') {
    api.hostname = api.hostname === 'localhost' ? '127.0.0.1' : 'localhost';
    origins.push(api.origin);
  }
  return origins;
}

export function isExpectedOAuthMessage(event, popup, provider, origins) {
  return popup != null && event.source === popup && origins.includes(event.origin)
    && event.data?.provider === provider && typeof event.data.ok === 'boolean';
}

export function socialLoginSession(result) {
  if (result?.ok !== true || typeof result.token !== 'string' || !result.token.trim()
      || typeof result.email !== 'string' || !result.email.trim() || result.email.length > 254) {
    throw new Error('로그인 응답을 확인하지 못했습니다. 다시 시도해 주세요.');
  }
  return { token: result.token, email: result.email };
}
