import { useState, useEffect, useRef } from 'react';
import './GoogleLinkPanel.css';
import { apiFetch, API_BASE } from '../utils/apiClient';
import { isTerminalSyncStatus, syncProgress } from '../utils/syncStatus';
import { isExpectedLinkMessage, verifiedGoogleLink, googleVerificationRequest } from '../utils/googleLinkVerification';

// Slack은 OAuth redirect URL로 "localhost"를 유효하지 않다고 거부해서 백엔드 콜백을
// 127.0.0.1로 등록했다 — 같은 로컬 서버지만 브라우저 입장에서는 다른 origin이라
// postMessage 발신처 검증 때 둘 다 허용해야 한다.
const TRUSTED_CALLBACK_ORIGINS = [new URL(API_BASE).origin, 'http://127.0.0.1:8000'];

// 5개 소스 전부 같은 팝업 + postMessage 패턴을 쓴다 (Google도 서버 사이드 OAuth로 바뀌면서
// 여기에 합류했다). 토큰은 서버에 저장되므로 매 세션 재동의가 필요 없다.
// 연동 직후 이 정도 시간 동안만 진행 상태를 폴링한다 — 그 뒤로도 안 끝나면 폴링을 접고
// 기존 안내 문구(가져오는 대로 문서 수가 올라간다)로 남겨둔다.
const SYNC_POLL_TIMEOUT_MS = 120_000;
const SYNC_POLL_INTERVAL_MS = 2_000;

export default function PopupLinkPanel({ provider, displayName, icon, linkedLogin, onLinked, onUnlinked, note }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [justLinked, setJustLinked] = useState(false);
  const [unlinking, setUnlinking] = useState(false);
  const [syncInfo, setSyncInfo] = useState(null); // { status, lastCount, error } | null
  const [pendingVerification, setPendingVerification] = useState(null);
  const [verificationBusy, setVerificationBusy] = useState(false);

  useEffect(() => {
    if (!pendingVerification) return undefined;
    const timer = setTimeout(() => {
      setPendingVerification(null);
      setError('인증 검증이 만료되었습니다. 기존 연결은 유지됩니다. 다시 인증해 주세요.');
    }, Math.max(0, pendingVerification.deadline - Date.now()));
    return () => clearTimeout(timer);
  }, [pendingVerification]);

  // 언마운트(사이드바 접기 등) 시 정리하기 위해 보관 — 예전엔 인터벌/리스너가 남아
  // "연결 중..."에 갇히거나 리스너가 새는 경우가 있었다.
  const cleanupRef = useRef(null);
  useEffect(() => () => cleanupRef.current?.(), []);

  // 연동된 상태로 화면을 열었을 때, 이미 백그라운드 자동 재동기화가 실패하고 있었을 수도
  // 있다(예: Google refresh_token 만료) — 그래도 "연결됨" 배지는 DB에 기록이 있다는 것만
  // 보고 그냥 초록색으로 뜬다. 열릴 때 한 번 조회해서 조용히 죽어있던 연동을 드러낸다.
  useEffect(() => {
    if (!linkedLogin || justLinked) return;
    let cancelled = false;
    apiFetch('/api/v1/sync-status')
      .then((data) => {
        if (cancelled) return;
        const mine = data.items.find((item) => item.provider === provider);
        if (mine) setSyncInfo(mine);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [linkedLogin, provider, justLinked]);

  // 연동 성공 직후 /api/v1/sync-status를 짧게 폴링해서 "가져오는 중"이라는 막연한 문구 대신
  // 실제로 몇 개를 가져왔는지/실패했는지 보여준다.
  useEffect(() => {
    if (!justLinked) return;
    let cancelled = false;
    const startedAt = Date.now();

    const poll = async () => {
      if (cancelled) return;
      try {
        const data = await apiFetch('/api/v1/sync-status');
        const mine = data.items.find((item) => item.provider === provider);
        if (mine && !cancelled) {
          setSyncInfo(mine);
          if (isTerminalSyncStatus(mine.status)) return; // 폴링 종료
        }
      } catch {
        // 상태 조회 실패는 조용히 무시하고 다음 틱에 재시도 — 진행 상태 표시는 부가 기능이라
        // 이것 때문에 연동 자체가 실패한 것처럼 보이면 안 된다.
      }
      if (!cancelled && Date.now() - startedAt < SYNC_POLL_TIMEOUT_MS) {
        setTimeout(poll, SYNC_POLL_INTERVAL_MS);
      }
    };
    poll();

    return () => { cancelled = true; };
  }, [justLinked, provider]);

  const handleClick = async () => {
    setError('');
    setSyncInfo(null);
    setLoading(true);
    try {
      const data = await apiFetch(`/api/v1/auth/link/${provider}/start`);

      const popup = window.open(data.authorizeUrl, `${provider}-link`, 'width=600,height=700');
      if (!popup) {
        throw new Error('팝업이 차단되었습니다. 팝업 차단을 해제해주세요.');
      }

      await new Promise((resolve, reject) => {
        let settled = false;   // 성공 후 사용자가 팝업을 닫아도 실패로 처리하지 않도록
        let checkClosed;

        const cleanup = () => {
          window.removeEventListener('message', handleMessage);
          clearInterval(checkClosed);
          cleanupRef.current = null;
        };

        const handleMessage = (event) => {
          // 콜백 페이지는 우리 백엔드가 직접 그려서 보내므로, 발신 origin이 그 목록에 있어야 한다.
          if (!isExpectedLinkMessage(event, popup, provider, TRUSTED_CALLBACK_ORIGINS)) return;
          settled = true;
          cleanup();
          if (event.data.ok) {
            try {
              if (provider === 'google') {
                setPendingVerification(verifiedGoogleLink(event.data));
              } else {
                setJustLinked(true);
                onLinked(event.data.login);
              }
              resolve();
            } catch (err) { reject(err); }
          } else {
            reject(new Error(event.data.error || `${displayName} 연결에 실패했습니다.`));
          }
        };
        window.addEventListener('message', handleMessage);

        checkClosed = setInterval(() => {
          if (popup.closed && !settled) {
            settled = true;
            cleanup();
            reject(new Error('연결 창이 닫혔습니다.'));
          }
        }, 500);

        cleanupRef.current = cleanup;
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleVerification = async (action) => {
    setVerificationBusy(true);
    setError('');
    try {
      const request = googleVerificationRequest(action, pendingVerification);
      const result = await apiFetch(request.path, request.options);
      if (action === 'confirm') {
        if (!result?.ok || result.state !== 'saved' || result.indexingHeld !== true) {
          throw new Error('저장 결과를 확인하지 못했습니다. 연결 상태를 다시 확인해 주세요.');
        }
        setSyncInfo({ status: 'held', authentication: 'token_refreshed' });
        setJustLinked(true);
        onLinked(result.login);
      }
      setPendingVerification(null);
      setError('');
    } catch (err) {
      setError(err.message);
    } finally { setVerificationBusy(false); }
  };

  const handleUnlink = async () => {
    setError('');
    setUnlinking(true);
    try {
      await apiFetch(`/api/v1/auth/link/${provider}`, { method: 'DELETE' });
      setJustLinked(false);
      onUnlinked?.(provider);
    } catch (err) {
      setError(err.message);
    } finally {
      setUnlinking(false);
    }
  };

  const hasBackgroundError = syncInfo?.status === 'error';

  return (
    <div className="google-link">
      {linkedLogin && (
        <div className="google-link__status-row">
          <span className={`google-link__status ${hasBackgroundError ? 'google-link__status--error' : ''}`}>
            <span className={`google-link__status-dot ${hasBackgroundError ? 'google-link__status-dot--error' : ''}`} />
            {hasBackgroundError ? `${displayName} 재연동 필요` : `${displayName} 연결됨`}
          </span>
          <span className="google-link__email">{linkedLogin}</span>
        </div>
      )}
      {!justLinked && hasBackgroundError && (
        <p className="google-link__error">
          자동 동기화가 계속 실패하고 있어요: {syncInfo.error} — 위 버튼으로 다시 연결해주세요.
        </p>
      )}
      <button className="google-link__button" onClick={handleClick} disabled={loading || unlinking || !!pendingVerification || verificationBusy}>
        {loading && <span className="google-link__button-spinner" />}
        {loading ? '연결 중...' : linkedLogin ? `🔄 ${displayName} 다시 연결` : `${icon} ${displayName} 연결`}
      </button>
      {linkedLogin && (
        <button
          className="google-link__button google-link__button--secondary"
          onClick={handleUnlink}
          disabled={loading || unlinking || !!pendingVerification || verificationBusy}
        >
          {unlinking ? '해제 중...' : '연동 해제'}
        </button>
      )}
      {/* 연동 전후 상관없이 항상 보여야 하는 소스별 고정 안내(예: Notion의 개별 공유 필요
          안내) — 동기화 진행 상황 안내와 달리 justLinked 상태에 묶이지 않는다. */}
      {pendingVerification && (
        <div className="google-link__hint" role="status">
          <p className="google-link__hint-title">인증 검증 완료 · 아직 저장하지 않았습니다</p>
          <p>{pendingVerification.login} — 3분 안에 저장 여부를 선택해 주세요. 저장해도 Google 문서 색인은 보류됩니다.</p>
          <button className="google-link__button" disabled={verificationBusy} onClick={() => handleVerification('confirm')}>
            검증한 연결 저장
          </button>
          <button className="google-link__button google-link__button--secondary" disabled={verificationBusy} onClick={() => handleVerification('cancel')}>
            저장하지 않고 취소
          </button>
        </div>
      )}
      {note && (
        <div className="google-link__hint">
          {note.title && <p className="google-link__hint-title">{note.title}</p>}
          <ol className="google-link__steps">
            {note.steps.map((step) => <li key={step}>{step}</li>)}
          </ol>
        </div>
      )}
      {syncInfo?.status === 'held' && (
        <p className="google-link__hint">{syncProgress(syncInfo).text} — 기존 문서는 유지됩니다.</p>
      )}
      {justLinked && syncInfo?.status === 'done' && (
        <p className="google-link__hint">
          ✅ 동기화 완료 — {syncInfo.lastCount > 0 ? `새 문서 ${syncInfo.lastCount}개를 가져왔어요.` : '가져온 문서 중 바뀐 내용은 없었어요.'}
        </p>
      )}
      {justLinked && syncInfo?.status === 'error' && (
        <p className="google-link__error">
          동기화 중 문제가 발생했어요: {syncInfo.error} (다음 자동 재동기화 때 다시 시도합니다)
        </p>
      )}
      {justLinked && (!syncInfo || syncInfo.status === 'running') && (
        <div className="google-link__hint">
          <p className="google-link__hint-title">문서를 가져오는 중이에요</p>
          <ul className="google-link__bullets">
            <li>처음에는 모든 문서를 가져와서 오래 걸려요 (많으면 수십 분).</li>
            <li>이후에는 바뀐 문서만 가져와 빨라요.</li>
            <li>가져오는 대로 홈 화면의 문서 수가 올라갑니다.</li>
          </ul>
        </div>
      )}
      {error && <p className="google-link__error">{error}</p>}
    </div>
  );
}
