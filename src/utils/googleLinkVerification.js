export function isExpectedLinkMessage(event, popup, provider, origins) {
  return event.source === popup && origins.includes(event.origin)
    && event.data?.provider === provider && typeof event.data.ok === 'boolean';
}

export function verifiedGoogleLink(result, now = Date.now()) {
  if (result?.ok !== true || result.state !== 'verified_pending_save'
      || typeof result.verificationId !== 'string' || !/^[A-Za-z0-9_-]{43,128}$/.test(result.verificationId)
      || typeof result.login !== 'string' || !result.login || result.login.length > 254
      || !Number.isFinite(result.expiresIn) || result.expiresIn <= 0 || result.expiresIn > 180) {
    throw new Error('인증 검증 결과를 확인하지 못했습니다. 다시 시도해 주세요.');
  }
  return { verificationId: result.verificationId, login: result.login, deadline: now + result.expiresIn * 1000 };
}

export function googleVerificationRequest(action, pending, now = Date.now()) {
  if (!['confirm', 'cancel'].includes(action) || !pending
      || (action === 'confirm' && now >= pending.deadline)) {
    throw new Error('인증 검증이 만료되었습니다. 다시 인증해 주세요.');
  }
  return {
    path: `/api/v1/auth/link/google/${action}`,
    options: { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ verificationId: pending.verificationId }) },
  };
}
