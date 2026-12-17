"""자체 로그인(이메일+비밀번호) 시스템. 세션은 우리가 직접 서명하는 JWT로 유지한다.

Phase 6a: 회원가입/로그인/세션 검증
Phase 6b: 로그인한 계정에 Google 신원을 연결(link_google_account)해서 권한 인지형 검색에 사용
"""

import base64
import hashlib
from functools import wraps
import json
import math
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
import requests as http_requests
from dotenv import load_dotenv

from oauth_http import request_json, OAuthResponseError, IDENTITY_RESPONSE_MAX_BYTES
import db
import runtime_locks
import http_deadline
import refresh_recovery
import security_audit
from db import get_connection
from google_link_flow import GoogleLinkStore
from google_link_worker import run_verification as _run_google_verification

_google_link_store = GoogleLinkStore()

load_dotenv()

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    # 예전엔 기본값으로 조용히 넘어갔는데, 그 상태로 배포되면 누구나 아무 user_id로 세션을
    # 위조할 수 있다. 설정이 빠졌으면 기동 자체를 막는다.
    raise RuntimeError(
        "JWT_SECRET이 설정되지 않았습니다. backend/.env에 임의의 긴 문자열을 넣어주세요 "
        '(예: python -c "import secrets; print(secrets.token_hex(32))").'
    )
JWT_ALGORITHM = "HS256"
JWT_EXPIRES_DAYS = 7

# 로그인 방어 — SQLite에서 기존 사용자별/미등록 공통 시도를 해시 검증 전에 원자적으로 예약한다.
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECONDS = 300
LOGIN_FAILURE_MESSAGE = "이메일 또는 비밀번호가 올바르지 않거나 로그인 시도가 너무 많습니다. 잠시 후 다시 시도해 주세요."
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

GITLAB_URL = os.getenv("GITLAB_URL", "https://gitlab.com").rstrip("/")

# GitHub/GitLab은 둘 다 "클라이언트 시크릿이 필요한 표준 OAuth Authorization Code" 플로우라
# (Google Identity Services 같은 클라이언트 전용 플로우가 없음) 하나의 일반화된 흐름으로 처리한다.
OAUTH_PROVIDERS = {
    "github": {
        "authorize_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "user_url": "https://api.github.com/user",
        "scope": "repo read:user",
        "client_id": os.getenv("GITHUB_OAUTH_CLIENT_ID"),
        "client_secret": os.getenv("GITHUB_OAUTH_CLIENT_SECRET"),
        "redirect_uri": os.getenv(
            "GITHUB_OAUTH_REDIRECT_URI", "http://localhost:8000/api/v1/auth/link/github/callback"
        ),
        "extra_headers": {"Accept": "application/vnd.github+json"},
        "login_field": "login",
    },
    "gitlab": {
        "authorize_url": f"{GITLAB_URL}/oauth/authorize",
        "token_url": f"{GITLAB_URL}/oauth/token",
        "user_url": f"{GITLAB_URL}/api/v4/user",
        "scope": "read_api",
        "client_id": os.getenv("GITLAB_OAUTH_CLIENT_ID"),
        "client_secret": os.getenv("GITLAB_OAUTH_CLIENT_SECRET"),
        "redirect_uri": os.getenv(
            "GITLAB_OAUTH_REDIRECT_URI", "http://localhost:8000/api/v1/auth/link/gitlab/callback"
        ),
        "extra_headers": {},
        "login_field": "username",
    },
}


SLACK_OAUTH_CLIENT_ID = os.getenv("SLACK_OAUTH_CLIENT_ID")
SLACK_OAUTH_CLIENT_SECRET = os.getenv("SLACK_OAUTH_CLIENT_SECRET")
SLACK_OAUTH_REDIRECT_URI = os.getenv(
    "SLACK_OAUTH_REDIRECT_URI", "http://localhost:8000/api/v1/auth/link/slack/callback"
)
# 채널 접근 권한 확인(conversations.history)과, 계정 연동 시점의 자동 수집(채널 목록/대화 내역/
# 작성자 이름 조회)에 쓸 "사용자 토큰" 스코프. 봇 토큰(SLACK_BOT_TOKEN, 수집용)과 별개로,
# 로그인한 사람 본인 권한을 나타내는 토큰을 받는다.
SLACK_USER_SCOPE = "channels:history,groups:history,channels:read,groups:read,users:read"

NOTION_OAUTH_CLIENT_ID = os.getenv("NOTION_OAUTH_CLIENT_ID")
NOTION_OAUTH_CLIENT_SECRET = os.getenv("NOTION_OAUTH_CLIENT_SECRET")
NOTION_OAUTH_REDIRECT_URI = os.getenv(
    "NOTION_OAUTH_REDIRECT_URI", "http://localhost:8000/api/v1/auth/link/notion/callback"
)


def _oauth_config(provider: str) -> dict:
    config = OAUTH_PROVIDERS[provider]
    placeholder_id = f"your_{provider}_oauth_client_id_here"
    placeholder_secret = f"your_{provider}_oauth_client_secret_here"
    if not config["client_id"] or config["client_id"] == placeholder_id:
        raise AuthError(f"{provider.upper()}_OAUTH_CLIENT_ID가 설정되지 않았습니다. backend/.env를 확인하세요.")
    if not config["client_secret"] or config["client_secret"] == placeholder_secret:
        raise AuthError(f"{provider.upper()}_OAUTH_CLIENT_SECRET이 설정되지 않았습니다. backend/.env를 확인하세요.")
    return config

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_CREDENTIAL_EMAIL_CHARS = 254
MAX_PASSWORD_UTF8_BYTES = 72
SIGNUP_PASSWORD_INPUT_MESSAGE = "비밀번호는 UTF-8 기준 72바이트 이하의 올바른 문자로 입력해 주세요."


class AuthError(Exception):
    """가입/로그인 실패를 사용자에게 보여줄 메시지와 함께 표현한다."""


def _sync_after_link(provider: str, stored_token: str, user_id: int) -> Optional[int]:
    """계정 연결 직후, 그 사람 본인 토큰으로 접근 가능한 문서 전체를 즉시 수집해 적재한다.
    (계정 연동이 곧 "그 사이트의 내 문서 전부 검색 가능"으로 이어지도록 하는 부분 — 이걸 안 하면
    연동해도 검색 결과는 관리자가 .env로 미리 적재해둔 것만 보이게 된다.)
    수집 실패는 연결 자체를 실패시키지 않는다 — 연결은 됐지만 이번 동기화만 실패한 것으로 취급하고,
    다음 검색 때 이미 적재된 다른 소스 결과는 그대로 보여준다."""
    try:
        # google은 linked_accounts에 refresh_token을 저장해두고(만료 없이 오래 씀), 실제
        # Drive API 호출에 쓸 짧은 수명 access_token은 그때그때 새로 발급받아야 한다.
        import rag_pipeline
        from sync_supervisor import sync_user
        return sync_user(provider, stored_token, user_id, status_callback=rag_pipeline._set_sync_status,
                         refresh_google=provider == "google")
    except Exception:
        print("연동 후 문서 동기화 실패")
        return None


def _sync_after_link_background(provider: str, stored_token: str, user_id: int) -> None:
    """_sync_after_link를 백그라운드 스레드에서 돌린다 — 문서가 많으면(예: 저장소 100개대
    GitHub 계정, 시트 수십 개짜리 Google Drive에서 분당 요청 한도에 걸려 재시도까지 겹치면)
    전체 수집에 몇 분씩 걸릴 수 있는데, 이걸 계정 연결 응답(OAuth 팝업)에서 동기로 기다리게
    하면 그동안 팝업이 그대로 멈춰 있는 것처럼 보인다. 그래서 연결 자체는 즉시 완료 처리하고,
    수집은 뒤에서 계속 진행해 다음 검색 때 자연스럽게 반영되게 한다."""
    def _run():
        count = _sync_after_link(provider, stored_token, user_id)
        if count is not None:
            print(f"[연동 직후 백그라운드 동기화 완료] user_id={user_id} provider={provider} 문서 {count}개")

    threading.Thread(target=_run, daemon=True).start()


def _signup_allowed_domains() -> set[str]:
    raw = os.getenv("SIGNUP_ALLOWED_DOMAINS", "")
    return {d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip()}


def _check_signup_domain(email: str) -> None:
    """SIGNUP_ALLOWED_DOMAINS(.env, 콤마로 여러 개)가 설정돼 있으면 그 도메인의 이메일만
    가입을 허용한다. 설정 안 하면(기본값) 예전처럼 아무 이메일이나 가입 가능 — 사내 배포
    전에는 꼭 설정할 것을 권장하지만, 로컬 개발/테스트 흐름을 막지 않도록 기본은 무제한이다."""
    allowed = _signup_allowed_domains()
    if not allowed:
        return
    domain = email.rsplit("@", 1)[-1]
    if domain not in allowed:
        raise AuthError(f"{', '.join(sorted(allowed))} 도메인 이메일만 가입할 수 있습니다.")


def _credential_email(email: str) -> str:
    normalized = email.strip().lower()
    if len(normalized) > MAX_CREDENTIAL_EMAIL_CHARS:
        raise ValueError("Credential email exceeds input limit")
    normalized.encode("utf-8")  # Reject lone surrogates before SQLite encoding.
    return normalized


def _credential_password(password: str) -> bytes:
    # Bound characters before encoding, then check bytes for multibyte input.
    # Do not truncate: distinct passwords must never share a bcrypt prefix.
    if len(password) > MAX_PASSWORD_UTF8_BYTES:
        raise ValueError("Password exceeds input limit")
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_UTF8_BYTES:
        raise ValueError("Password exceeds UTF-8 byte limit")
    return encoded


def signup(email: str, password: str) -> tuple[str, str]:
    try:
        email = _credential_email(email)
    except ValueError:
        raise AuthError("올바른 이메일 형식이 아닙니다.") from None
    if not EMAIL_RE.match(email):
        raise AuthError("올바른 이메일 형식이 아닙니다.")
    if len(password) < 8:
        raise AuthError("비밀번호는 8자 이상이어야 합니다.")
    try:
        password_bytes = _credential_password(password)
    except ValueError:
        raise AuthError(SIGNUP_PASSWORD_INPUT_MESSAGE) from None
    _check_signup_domain(email)

    conn = get_connection()
    try:
        if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
            raise AuthError("이미 가입된 이메일입니다.")
        password_hash = bcrypt.hashpw(password_bytes, bcrypt.gensalt()).decode("utf-8")
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            (email, password_hash, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        user_id = cur.lastrowid
    finally:
        conn.close()

    return _issue_token(user_id, email), email


# ── Google 로그인(앱 자체 인증) ──────────────────────────────────────────
# 아래 "Google Drive 연결"(link_google_account, GOOGLE_OAUTH_REDIRECT_URI)과는 완전히 별개다 —
# 저건 이미 로그인한 계정에 Drive 읽기 권한을 추가로 붙이는 것이고, 이건 애초에 로그인 자체를
# 이메일+비밀번호 대신 Google 계정으로 하는 것이다. 같은 Google OAuth 클라이언트(ID/시크릿)를
# 재사용하되, 콜백 경로와 스코프(openid email만 — Drive 접근 범위 없음)를 분리해서 "로그인하려고
# 눌렀는데 Drive 접근까지 한꺼번에 동의하라고 뜨는" 과한 동의 요청을 피한다.
GOOGLE_LOGIN_REDIRECT_URI = os.getenv(
    "GOOGLE_LOGIN_REDIRECT_URI", "http://localhost:8000/api/v1/auth/google/callback"
)
GOOGLE_LOGIN_SCOPE = "openid email"


def get_google_login_authorize_url() -> str:
    """로그인 흐름엔 아직 로그인된 계정이 없어 user_id가 없다 — 기존 oauth_states가
    user_id를 요구하므로(FK 제약은 있지만 SQLite가 기본적으로 강제하지 않음) 0을
    "아직 user_id 없음"을 나타내는 sentinel로 쓴다. provider 값도 "google_login"으로 구분해서
    기존 Drive 연결(state.provider == "google")과 섞이지 않게 한다."""
    client_id, _ = _google_oauth_config()
    state = db.create_oauth_state(0, "google_login")
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": GOOGLE_LOGIN_REDIRECT_URI,
        "response_type": "code",
        "scope": GOOGLE_LOGIN_SCOPE,
        "state": state,
    })
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


def _get_or_create_social_user(provider: str, subject: str, email: Optional[str]) -> int:
    """A provider subject is identity; a claimed email never grants an existing account."""
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 255:
        raise AuthError("소셜 계정 식별자가 없습니다.")
    email = email.strip().lower() if email else None
    account_email = email or f"{provider}-{subject}@no-email.topicthread.local"
    conn = get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        identity = conn.execute(
            "SELECT user_id FROM login_identities WHERE provider = ? AND subject = ?",
            (provider, subject),
        ).fetchone()
        if identity:
            return identity["user_id"]
        if conn.execute("SELECT 1 FROM users WHERE lower(email) = ?", (account_email,)).fetchone():
            raise AuthError(
                "이 이메일의 기존 계정에는 자동 연결할 수 없습니다. "
                "기존 로그인 방법을 사용하거나 관리자에게 소유권 확인 복구를 요청하세요."
            )
        if email:
            _check_signup_domain(email)
        elif _signup_allowed_domains():
            raise AuthError("도메인 제한이 설정되어 인증된 이메일이 필요합니다.")
        unusable_hash = bcrypt.hashpw(os.urandom(32), bcrypt.gensalt()).decode("utf-8")
        cur = conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            (account_email, unusable_hash, datetime.now(timezone.utc).isoformat()),
        )
        user_id = cur.lastrowid
        conn.execute(
            "INSERT INTO login_identities (provider, subject, user_id) VALUES (?, ?, ?)",
            (provider, subject, user_id),
        )
        conn.commit()
        return user_id
    finally:
        conn.close()


def _get_or_create_google_user(email: str, subject: str) -> int:
    return _get_or_create_social_user("google", subject, email)


def _account_email(user_id: int) -> str:
    conn = get_connection()
    try:
        return conn.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()["email"]
    finally:
        conn.close()


OAUTH_RESPONSE_FAILURE = "인증 응답을 확인하지 못했습니다. 다시 시도해 주세요."


def _safe_oauth_callback(callback):
    @wraps(callback)
    def wrapped(*args, **kwargs):
        try:
            return callback(*args, **kwargs)
        except (OAuthResponseError, ValueError, RecursionError):
            return {"ok": False, "error": OAUTH_RESPONSE_FAILURE}
    return wrapped


def _oauth_text(value, limit=255):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid OAuth identity")
    value.encode("utf-8")
    return value


def _oauth_object(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Invalid OAuth identity")
    return value


def _oauth_access_token(value):
    if not _valid_refreshed_token(value):
        raise ValueError("Invalid OAuth credential")
    return value


def _oauth_optional_text(value):
    return None if value is None or value == "" else _oauth_text(value)


@_safe_oauth_callback
def complete_google_login(code: str, state: str) -> dict:
    pending = db.consume_oauth_state(state)
    if not pending or pending["provider"] != "google_login":
        return {"ok": False, "error": "유효하지 않거나 만료된 로그인 요청입니다."}
    try:
        client_id, client_secret = _google_oauth_config()
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    token_data = request_json(http_requests.post, "https://oauth2.googleapis.com/token", data={
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "redirect_uri": GOOGLE_LOGIN_REDIRECT_URI, "grant_type": "authorization_code"})
    access_token = _oauth_access_token(token_data.get("access_token"))
    info = request_json(http_requests.get, GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"}, max_bytes=IDENTITY_RESPONSE_MAX_BYTES)
    email = _oauth_text(info.get("email"), 254).strip().lower()
    subject = _oauth_text(info.get("sub"))
    if not EMAIL_RE.fullmatch(email) or info.get("email_verified") is not True:
        return {"ok": False, "error": "Google 계정의 이메일이 아직 인증되지 않았습니다."}
    try:
        user_id = _get_or_create_google_user(email, subject)
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    account_email = _account_email(user_id)
    return {"ok": True, "token": _issue_token(user_id, account_email), "email": account_email}


# ── 카카오 로그인(앱 자체 인증) ─────────────────────────────────────────
# Google 로그인과 같은 역할(이메일+비밀번호 대신 소셜 계정으로 로그인)이지만, 카카오는
# 이메일 동의항목이 "비즈 앱 전환" 없이는 막혀 있을 수 있어 이메일을 아예 못 받는 경우가
# 흔하다 — 그래서 이메일이 아니라 카카오 고유 숫자 id를 진짜 식별자로 쓴다. 이메일을 받으면
# 그 이메일로, 못 받으면 "kakao-{id}@no-email.topicthread.local" 형태의 가짜(수신 불가)
# 이메일로 계정을 만든다 — users.email UNIQUE 제약을 그대로 쓰면서도 이메일 동의 여부와
# 무관하게 항상 동작하게 하기 위함(스키마 변경 없음, Google 로그인의 "비밀번호 해시 무효화"
# 트릭과 같은 결의 우회).
KAKAO_CLIENT_ID = os.getenv("KAKAO_CLIENT_ID")
KAKAO_CLIENT_SECRET = os.getenv("KAKAO_CLIENT_SECRET")
KAKAO_LOGIN_REDIRECT_URI = os.getenv(
    "KAKAO_LOGIN_REDIRECT_URI", "http://localhost:8000/api/v1/auth/kakao/callback"
)


def _kakao_oauth_config() -> tuple[str, str]:
    if not KAKAO_CLIENT_ID or KAKAO_CLIENT_ID == "your_kakao_client_id_here":
        raise AuthError("KAKAO_CLIENT_ID가 설정되지 않았습니다. backend/.env를 확인하세요.")
    # Client Secret은 카카오 콘솔에서 선택 사항(비활성화도 가능)이라 비어 있어도 그냥 넘어간다 —
    # 콘솔에서 활성화해놓고 안 보내면 카카오가 토큰 발급을 거부하므로, 값이 있으면 항상 같이 보낸다.
    return KAKAO_CLIENT_ID, KAKAO_CLIENT_SECRET or ""


def get_kakao_login_authorize_url() -> str:
    client_id, _ = _kakao_oauth_config()
    state = db.create_oauth_state(0, "kakao_login")
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": KAKAO_LOGIN_REDIRECT_URI,
        "response_type": "code",
        "state": state,
    })
    return f"https://kauth.kakao.com/oauth/authorize?{params}"


def _get_or_create_kakao_user(kakao_id: int, email: Optional[str]) -> int:
    return _get_or_create_social_user("kakao", str(kakao_id), email)


@_safe_oauth_callback
def complete_kakao_login(code: str, state: str) -> dict:
    pending = db.consume_oauth_state(state)
    if not pending or pending["provider"] != "kakao_login":
        return {"ok": False, "error": "유효하지 않거나 만료된 로그인 요청입니다."}
    try:
        client_id, client_secret = _kakao_oauth_config()
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    data = {"grant_type": "authorization_code", "client_id": client_id,
            "redirect_uri": KAKAO_LOGIN_REDIRECT_URI, "code": code}
    if client_secret:
        data["client_secret"] = client_secret
    token_data = request_json(http_requests.post, "https://kauth.kakao.com/oauth/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"}, data=data)
    access_token = _oauth_access_token(token_data.get("access_token"))
    info = request_json(http_requests.get, "https://kapi.kakao.com/v2/user/me",
        headers={"Authorization": f"Bearer {access_token}"}, max_bytes=IDENTITY_RESPONSE_MAX_BYTES)
    kakao_id = info.get("id")
    if type(kakao_id) is not int or not 0 < kakao_id <= 9223372036854775807:
        return {"ok": False, "error": "카카오 계정 식별에 실패했습니다."}
    account = _oauth_object(info.get("kakao_account"));email = account.get("email")
    if email:
        try:
            email = _oauth_text(email, 254)
            if not EMAIL_RE.fullmatch(email.strip()) or account.get("is_email_verified") is not True or account.get("is_email_valid") is False:
                email = None
        except ValueError:
            email = None
    try:
        user_id = _get_or_create_kakao_user(kakao_id, email)
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    final_email = _account_email(user_id)
    return {"ok": True, "token": _issue_token(user_id, final_email), "email": final_email}


def login(email: str, password: str) -> tuple[str, str]:
    try:
        email = _credential_email(email)
        password_bytes = _credential_password(password)
    except ValueError:
        raise AuthError(LOGIN_FAILURE_MESSAGE) from None

    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()
    finally:
        conn.close()

    bucket = row["id"] if row else 0
    if db.reserve_login_attempt(bucket, LOGIN_MAX_ATTEMPTS, LOGIN_LOCKOUT_SECONDS) is not None:
        raise AuthError(LOGIN_FAILURE_MESSAGE)
    try:
        valid = bool(row) and bcrypt.checkpw(password_bytes, row["password_hash"].encode("utf-8"))
    except ValueError:
        valid = False
    if not valid:
        raise AuthError(LOGIN_FAILURE_MESSAGE)
    db.clear_login_attempts(bucket)
    return _issue_token(row["id"], email), email


def _issue_token(user_id: int, email: str) -> str:
    payload = {
        "sub": str(user_id),  # JWT 스펙상 sub는 문자열이어야 함
        "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=JWT_EXPIRES_DAYS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


JWT_TOKEN_MAX_CHARS = 4096


def verify_token(token: str) -> Optional[dict]:
    if (not isinstance(token,str) or not 1<=len(token)<=JWT_TOKEN_MAX_CHARS
            or re.fullmatch(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+',token) is None):
        return None
    try:
        payload=jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM],
                           options={'require':['exp','sub','email']})
        subject=payload['sub'];email=payload['email'];expires=payload['exp']
        if (not isinstance(subject,str) or re.fullmatch(r'[1-9][0-9]{0,18}',subject) is None
                or int(subject)>9223372036854775807):return None
        if (not isinstance(email,str) or len(email)>MAX_CREDENTIAL_EMAIL_CHARS
                or not EMAIL_RE.fullmatch(email) or any(ord(c)<32 or ord(c)==127 for c in email)):return None
        email.encode('utf-8')
        if type(expires) not in (int,float) or isinstance(expires,float) and not math.isfinite(expires):return None
        return payload
    except (jwt.PyJWTError,ValueError,TypeError,OverflowError,RecursionError):
        return None


def get_current_user(authorization: Optional[str]) -> Optional[dict]:
    """`Authorization: Bearer <token>` 헤더에서 로그인 사용자 정보를 추출한다. 없거나 무효하면 None."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    payload = verify_token(authorization[len("Bearer "):])
    if not payload:
        return None
    return {"id": int(payload["sub"]), "email": payload["email"]}


def _google_oauth_config() -> tuple[str, str]:
    client_id = os.getenv("GOOGLE_OAUTH_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET")
    if not client_id or client_id == "your_google_oauth_client_id_here":
        raise AuthError("GOOGLE_OAUTH_CLIENT_ID가 설정되지 않았습니다. backend/.env를 확인하세요.")
    if not client_secret or client_secret == "your_google_oauth_client_secret_here":
        raise AuthError("GOOGLE_OAUTH_CLIENT_SECRET이 설정되지 않았습니다. backend/.env를 확인하세요.")
    return client_id, client_secret


GOOGLE_OAUTH_REDIRECT_URI = os.getenv(
    "GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:8000/api/v1/auth/link/google/callback"
)
# drive.readonly만으로 Drive API + Sheets API 문서 읽기가 다 된다 (gdrive_connector.py 참고).
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly openid email"


def get_google_authorize_url(user_id: int) -> str:
    """Start a RAM-only, PKCE-protected verification; do not change a link."""
    client_id, _ = _google_oauth_config()
    try:
        state,verifier=_google_link_store.begin(user_id,db.get_google_link_snapshot(user_id))
    except ValueError:
        raise AuthError("인증 요청이 많습니다. 잠시 후 다시 시도해 주세요.") from None
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    params=urllib.parse.urlencode({'client_id':client_id,'redirect_uri':GOOGLE_OAUTH_REDIRECT_URI,
        'response_type':'code','scope':GOOGLE_DRIVE_SCOPE,'access_type':'offline','prompt':'consent',
        'state':state,'code_challenge':challenge,'code_challenge_method':'S256'})
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


REFRESH_RESPONSE_MAX_BYTES = 32768
REFRESH_TOKEN_MAX_CHARS = 4096


def _refresh_response_hook(response, *_args, **_kwargs):
    # Close rejected responses at headers, before requests prepares redirect
    # bookkeeping or a decoder expands an unsolicited compressed body.
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if response.status_code != 200 or encoding not in ("", "identity"):
        response.close()
    return response


def _valid_refreshed_token(value) -> bool:
    return (isinstance(value, str) and 1 <= len(value) <= REFRESH_TOKEN_MAX_CHARS
            and not value.startswith(db.TOKEN_PREFIX)
            and all(33 <= ord(character) <= 126 for character in value))


def _request_refreshed_tokens(url: str, *, data: dict, headers=None, deadline=None,recovery=None) -> tuple[str, Optional[str]]:
    response = http_deadline.request(http_requests.post,
        url, data=data, headers={**(headers or {}), "Accept": "application/json", "Accept-Encoding": "identity"},
        timeout=10, allow_redirects=False, stream=True, hooks={"response": _refresh_response_hook},
        max_bytes=REFRESH_RESPONSE_MAX_BYTES,deadline=deadline,recovery=recovery,
    )
    try:
        if response.status_code != 200 or response.headers.get("Content-Encoding", "").strip().lower() not in ("", "identity"):
            raise ValueError("Invalid token refresh response")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            if len(body) + len(chunk) > REFRESH_RESPONSE_MAX_BYTES:
                raise ValueError("Invalid token refresh response")
            body.extend(chunk)
        value = json.loads(body)
        if not isinstance(value, dict) or "error" in value:
            raise ValueError("Invalid token refresh response")
        access = value.get("access_token")
        refresh = value.get("refresh_token")
        if not _valid_refreshed_token(access) or (refresh is not None and not _valid_refreshed_token(refresh)):
            raise ValueError("Invalid token refresh response")
        return access, refresh
    finally:
        response.close()


def refresh_google_access_token(refresh_token: str) -> str:
    """서버에 저장해둔 refresh_token으로 Drive API 호출에 쓸 짧은 수명의 access_token을 새로 발급받는다.
    검색 시점 권한 확인, 백그라운드 자동 재동기화 둘 다 여기를 거친다."""
    try:
        access_token, _ = _request_refreshed_tokens(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": os.getenv("GOOGLE_OAUTH_CLIENT_ID"),
                "client_secret": os.getenv("GOOGLE_OAUTH_CLIENT_SECRET"),
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    except (http_requests.RequestException, ValueError, RecursionError):
        raise AuthError("Google access token 갱신에 실패했습니다. 다시 연결해 주세요.") from None
    return access_token


GOOGLE_VERIFY_ERROR = "Google 인증을 검증하지 못했습니다. 기존 연결은 변경하지 않았습니다. 다시 시도해 주세요."


def complete_google_link(code: str, state: str) -> dict:
    """Validate new credentials in RAM. Only confirm_google_link can persist."""
    attempt=None
    try:
        if not isinstance(state,str) or len(state)>128 or not isinstance(code,str) or not 1<=len(code)<=4096:
            raise ValueError('Invalid callback')
        attempt=_google_link_store.consume_state(state)
        import sync_policy
        if not sync_policy.is_indexing_held('google'):raise ValueError('Indexing hold is required')
        client_id,client_secret=_google_oauth_config()
        validated=_run_google_verification({'client_id':client_id,'client_secret':client_secret,
            'code':code,'code_verifier':attempt.verifier,'redirect_uri':GOOGLE_OAUTH_REDIRECT_URI,
            'expected_email':attempt.snapshot['email']})
        email=validated['email'];refresh=validated['refresh_token']
        ticket=_google_link_store.stage(state,attempt,email,refresh)
        return {'ok':True,'state':'verified_pending_save','login':email,'verificationId':ticket,
                'expiresIn':_google_link_store.candidate_ttl,'indexingHeld':True}
    except Exception:
        return {'ok':False,'error':GOOGLE_VERIFY_ERROR}
    finally:
        if attempt is not None:_google_link_store.discard_state(state)


def confirm_google_link(user_id: int, verification_id: str) -> dict:
    """Explicit authenticated save; never run sync or fall back to an old token."""
    try:
        import sync_policy
        candidate=_google_link_store.take(verification_id,user_id)
        if not sync_policy.is_indexing_held('google'):raise ValueError('Indexing hold is required')
        if not db.save_verified_google_link(user_id,candidate.email,candidate.refresh_token,candidate.snapshot):
            raise ValueError('Google connection changed during verification')
        return {'ok':True,'state':'saved','login':candidate.email,'indexingHeld':True}
    except Exception:
        raise AuthError("검증 요청이 만료되었거나 연결이 변경되어 저장하지 못했습니다. 다시 인증해 주세요.") from None


def cancel_google_link(user_id: int, verification_id: str) -> dict:
    _google_link_store.cancel(verification_id,user_id)
    return {'ok':True}


def get_oauth_authorize_url(provider: str, user_id: int) -> str:
    """GitHub/GitLab은 Google Identity Services 같은 순수 클라이언트 플로우가 없어서(클라이언트
    시크릿이 꼭 필요한 표준 OAuth Authorization Code 방식), 우리 백엔드가 콜백을 직접 받는다.
    state에 이 요청을 시작한 user_id를 연결해뒀다가, 콜백 때(브라우저 리다이렉트라 우리 로그인
    헤더가 없음) 그 state로 어느 계정인지 복구한다."""
    config = _oauth_config(provider)
    state = db.create_oauth_state(user_id, provider)
    params = urllib.parse.urlencode({
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "scope": config["scope"],
        "response_type": "code",
        "state": state,
    })
    return f"{config['authorize_url']}?{params}"


@_safe_oauth_callback
def complete_oauth_link(provider: str, code: str, state: str) -> dict:
    pending = db.consume_oauth_state(state)
    if not pending or pending["provider"] != provider:
        return {"ok": False, "error": "유효하지 않거나 만료된 연결 요청입니다."}
    try:
        config = _oauth_config(provider)
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    token_data = request_json(http_requests.post, config["token_url"],
        headers=config["extra_headers"], data={"client_id": config["client_id"],
        "client_secret": config["client_secret"], "code": code,
        "redirect_uri": config["redirect_uri"], "grant_type": "authorization_code"})
    access_token = _oauth_access_token(token_data.get("access_token"))
    refresh_token = token_data.get("refresh_token")
    if refresh_token is not None:
        _oauth_access_token(refresh_token)
    info = request_json(http_requests.get, config["user_url"],
        headers={"Authorization": f"Bearer {access_token}", **config["extra_headers"]},
        max_bytes=IDENTITY_RESPONSE_MAX_BYTES)
    login = _oauth_text(info.get(config["login_field"]))
    db.link_account(pending["user_id"], provider, login,
        access_token=access_token, refresh_token=refresh_token)
    _sync_after_link_background(provider, access_token, pending["user_id"])
    return {"ok": True, "login": login, "synced": None}


def refresh_provider_access_token(user_id: int, provider: str, failed_access_token=None) -> Optional[str]:
    """저장해둔 refresh_token으로 새 access_token을 받아 DB에 갱신하고 반환한다.
    refresh_token이 없거나(예: 만료 없는 GitHub OAuth App) 갱신에 실패하면 None —
    그 경우 사용자가 직접 다시 연결해야 한다.

    Google은 전용 경로(refresh_google_access_token)를 따로 쓰고, 여기는 OAUTH_PROVIDERS
    (GitHub/GitLab)의 표준 refresh_token 그랜트를 처리한다."""
    if provider not in OAUTH_PROVIDERS:
        return None
    snapshot = db.get_refresh_snapshot(user_id, provider)
    if not snapshot or not snapshot['refresh_token']:
        return None
    def newer(current):
        if current and all(current[key]==snapshot[key] for key in ('id','provider_email','linked_at')) and current!=snapshot:
            return db.dec(current['access_token'])
        return None
    access=db.dec(snapshot['access_token'])
    if failed_access_token is not None and access and access!=failed_access_token:
        return access
    deadline=time.monotonic()+30
    try:
        config=_oauth_config(provider)
        with runtime_locks.acquire(db.DB_PATH,f'refresh:{user_id}:{provider}',deadline=deadline):
            current=db.get_refresh_snapshot(user_id,provider)
            if current!=snapshot:return newer(current)
            recovery=refresh_recovery.context(db.DB_PATH,user_id,provider,snapshot)
            def resume():
                value=refresh_recovery.read(recovery)
                if value is None:return False,None
                if value['snapshot']!=recovery['snapshot']:
                    refresh_recovery.discard(recovery,stale=True);return False,None
                if value['state']=='inflight':return True,None
                if db.save_refresh_if_unchanged(user_id,provider,snapshot,value['access_token'],value.get('refresh_token'),deadline=deadline):
                    security_audit.refresh_committed(provider,recovered=True)
                    refresh_recovery.discard(recovery);return True,value['access_token']
                latest=db.get_refresh_snapshot(user_id,provider)
                if latest!=snapshot:refresh_recovery.discard(recovery)
                return True,newer(latest)
            handled,result=resume()
            if handled:return result
            try:
                access_token,new_refresh_token=_request_refreshed_tokens(config['token_url'],
                    headers={"Accept":"application/json",**config['extra_headers']},
                    data={'client_id':config['client_id'],'client_secret':config['client_secret'],
                          'refresh_token':db.dec(snapshot['refresh_token']),'grant_type':'refresh_token',
                          'redirect_uri':config['redirect_uri']},deadline=deadline,recovery=recovery)
                refresh_recovery.received(recovery,access_token,new_refresh_token)
                if db.save_refresh_if_unchanged(user_id,provider,snapshot,access_token,new_refresh_token,deadline=deadline):
                    security_audit.refresh_committed(provider)
                    refresh_recovery.discard(recovery);return access_token
                latest=db.get_refresh_snapshot(user_id,provider)
                if latest!=snapshot:refresh_recovery.discard(recovery)
                return newer(latest)
            except (http_requests.RequestException,ValueError,RecursionError,TimeoutError,OSError):
                latest=db.get_refresh_snapshot(user_id,provider)
                if latest!=snapshot:
                    refresh_recovery.discard(recovery);return newer(latest)
                handled,result=resume()
                if handled:return result
                return newer(latest)
    except (http_requests.RequestException, ValueError, RecursionError, TimeoutError, OSError, AuthError):
        print(f"{provider} 토큰 갱신 실패: 유효한 응답을 받지 못했습니다.")
        return newer(db.get_refresh_snapshot(user_id,provider))


def _slack_oauth_config() -> tuple[str, str]:
    if not SLACK_OAUTH_CLIENT_ID or SLACK_OAUTH_CLIENT_ID == "your_slack_oauth_client_id_here":
        raise AuthError("SLACK_OAUTH_CLIENT_ID가 설정되지 않았습니다. backend/.env를 확인하세요.")
    if not SLACK_OAUTH_CLIENT_SECRET or SLACK_OAUTH_CLIENT_SECRET == "your_slack_oauth_client_secret_here":
        raise AuthError("SLACK_OAUTH_CLIENT_SECRET이 설정되지 않았습니다. backend/.env를 확인하세요.")
    return SLACK_OAUTH_CLIENT_ID, SLACK_OAUTH_CLIENT_SECRET


def get_slack_authorize_url(user_id: int) -> str:
    """Slack은 봇 토큰과 사용자 토큰을 같은 앱에서 함께 발급할 수 있어서(수집용 SLACK_BOT_TOKEN과는
    별개 앱을 새로 만들 필요 없이), 기존 Slack 앱의 OAuth & Permissions에 User Token Scopes만
    추가하면 된다. user_scope로 요청해 `authed_user.access_token`(사용자 본인 권한 토큰)을 받는다."""
    client_id, _ = _slack_oauth_config()
    state = db.create_oauth_state(user_id, "slack")
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": SLACK_OAUTH_REDIRECT_URI,
        "user_scope": SLACK_USER_SCOPE,
        "state": state,
    })
    return f"https://slack.com/oauth/v2/authorize?{params}"


@_safe_oauth_callback
def complete_slack_link(code: str, state: str) -> dict:
    pending = db.consume_oauth_state(state)
    if not pending or pending["provider"] != "slack":
        return {"ok": False, "error": "유효하지 않거나 만료된 연결 요청입니다."}
    try:
        client_id, client_secret = _slack_oauth_config()
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    token_data = request_json(http_requests.post, "https://slack.com/api/oauth.v2.access", data={
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "redirect_uri": SLACK_OAUTH_REDIRECT_URI})
    if token_data.get("ok") is not True:
        return {"ok": False, "error": OAUTH_RESPONSE_FAILURE}
    user = _oauth_object(token_data.get("authed_user"))
    access_token = _oauth_access_token(user.get("access_token"))
    user_id = _oauth_text(user.get("id"));display_name = user_id
    try:
        bot_token = os.getenv("SLACK_BOT_TOKEN")
        if bot_token:
            info = request_json(http_requests.get, "https://slack.com/api/users.info",
                headers={"Authorization": f"Bearer {bot_token}"}, params={"user": user_id},
                max_bytes=IDENTITY_RESPONSE_MAX_BYTES)
            if info.get("ok") is True:
                profile = _oauth_object(info.get("user"))
                if profile.get("id", user_id) != user_id:
                    raise ValueError("Different Slack profile")
                display_name = _oauth_optional_text(profile.get("real_name")) or _oauth_optional_text(profile.get("name")) or user_id
    except (OAuthResponseError, ValueError, RecursionError):
        pass  # Optional display metadata cannot invalidate the verified token.
    db.link_account(pending["user_id"], "slack", display_name, access_token=access_token)
    _sync_after_link_background("slack", access_token, pending["user_id"])
    return {"ok": True, "login": display_name, "synced": None}


def _notion_oauth_config() -> tuple[str, str]:
    if not NOTION_OAUTH_CLIENT_ID or NOTION_OAUTH_CLIENT_ID == "your_notion_oauth_client_id_here":
        raise AuthError("NOTION_OAUTH_CLIENT_ID가 설정되지 않았습니다. backend/.env를 확인하세요.")
    if not NOTION_OAUTH_CLIENT_SECRET or NOTION_OAUTH_CLIENT_SECRET == "your_notion_oauth_client_secret_here":
        raise AuthError("NOTION_OAUTH_CLIENT_SECRET이 설정되지 않았습니다. backend/.env를 확인하세요.")
    return NOTION_OAUTH_CLIENT_ID, NOTION_OAUTH_CLIENT_SECRET


def get_notion_authorize_url(user_id: int) -> str:
    """Notion Public Integration은 동의 화면에서 사용자가 '이 통합에 공유할 페이지'를 직접
    고르기 때문에(내부 통합처럼 관리자가 미리 다 공유해두는 방식과 다름), 이 OAuth로 받는 토큰은
    그 사람이 그 순간 고른 페이지에만 접근할 수 있다 — 검색 시 권한 확인이 Drive/GitHub/GitLab과
    동일한 패턴(본인 토큰으로 건별 GET)이 되는 이유."""
    client_id, _ = _notion_oauth_config()
    state = db.create_oauth_state(user_id, "notion")
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": NOTION_OAUTH_REDIRECT_URI,
        "response_type": "code",
        "owner": "user",
        "state": state,
    })
    return f"https://api.notion.com/v1/oauth/authorize?{params}"


@_safe_oauth_callback
def complete_notion_link(code: str, state: str) -> dict:
    pending = db.consume_oauth_state(state)
    if not pending or pending["provider"] != "notion":
        return {"ok": False, "error": "유효하지 않거나 만료된 연결 요청입니다."}
    try:
        client_id, client_secret = _notion_oauth_config()
    except AuthError as e:
        return {"ok": False, "error": str(e)}
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    token_data = request_json(http_requests.post, "https://api.notion.com/v1/oauth/token",
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/json"},
        json={"grant_type": "authorization_code", "code": code, "redirect_uri": NOTION_OAUTH_REDIRECT_URI})
    access_token = _oauth_access_token(token_data.get("access_token"))
    owner = _oauth_object(token_data.get("owner"));user = _oauth_object(owner.get("user"))
    person = _oauth_object(user.get("person"))
    display_name = (_oauth_optional_text(user.get("name")) or _oauth_optional_text(person.get("email"))
                    or _oauth_optional_text(token_data.get("workspace_name")) or "Notion 사용자")
    db.link_account(pending["user_id"], "notion", display_name, access_token=access_token)
    _sync_after_link_background("notion", access_token, pending["user_id"])
    return {"ok": True, "login": display_name, "synced": None}
