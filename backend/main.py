import sys

# Windows 콘솔(cp949)이 이모지를 못 그려서 로그 print가 예외를 던지고,
# 그 예외가 진짜 처리 결과를 mock 폴백으로 덮어써버리는 문제 방지
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import asyncio
import html
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone

import requests as http_requests
from fastapi import FastAPI, Query, Header, HTTPException, Response
from langchain_core.documents import Document
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from typing import Optional
from models import (
    SearchResponse, SearchTiming, StatsResponse,
    SignupRequest, LoginRequest, AuthResponse, MeResponse,
    LinkedAccount, SearchHistoryItem, ActionItemRecord, SearchCountResponse,
    AuthorizeUrlResponse, SyncStatusItem, SyncStatusResponse, SaveActionItemRequest,
    SummarizeDocumentRequest, Summary, PersonRecord, PersonCreateRequest,
    TeamRecord, TeamCreateRequest, TeamInviteResponse, TeamJoinRequest, TeamMemberRecord,
    GoogleLinkVerificationRequest,
)
import rag_pipeline
import llm_backend
import db
import auth
import security_audit
from response_security import PrivateResponseCacheControl

db.init_db()

# TOKEN_ENCRYPTION_KEY 가 설정돼 있으면, 예전에 평문으로 저장된 OAuth 토큰을 한 번 암호화한다.
if os.getenv("TOKEN_ENCRYPTION_KEY"):
    _migrated = db.migrate_plaintext_tokens()
    if _migrated:
        print(f"OAuth 토큰 {_migrated}건을 암호화해 저장했습니다.")

# LLM_BACKEND=ollama로 설정했는데 Ollama 서버가 안 떠 있거나 필요한 모델이 안 받아져 있으면,
# 검색 요청이 들어올 때 처음 500으로 알게 되는 대신 서버 기동 시점에 바로 알려준다.
if llm_backend.is_ollama_backend():
    _ollama_ok, _ollama_message = llm_backend.ollama_health_check()
    if not _ollama_ok:
        print(f"[경고] Ollama 백엔드 설정을 확인하세요 — {_ollama_message}")
    else:
        print(f"LLM 백엔드: ollama ({llm_backend.OLLAMA_CHAT_MODEL} / {llm_backend.OLLAMA_EMBED_MODEL})")

app = FastAPI(
    title="Topic Thread AI Backend API",
    description="사내 통합 검색 어시스턴트 API",
    version="0.1.0"
)


@app.exception_handler(RequestValidationError)
async def request_validation_error(_request, _error):
    # Framework errors can contain entire bodies, passwords, query/path values
    # and validator context. Do not inspect, stringify, log or reflect them.
    return JSONResponse(
        status_code=422,
        content={"detail": [{
            "loc": ["request"],
            "msg": "요청 형식이 올바르지 않습니다. 입력값을 확인해 주세요.",
            "type": "request_validation",
        }]},
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(db.OAuthStateCapacityError)
async def oauth_state_capacity_error(_request, _error):
    return JSONResponse(
        status_code=429,
        content={"detail": "OAuth 인증 요청이 많습니다. 잠시 후 다시 시도해 주세요."},
        headers={"Retry-After": str(db.OAUTH_STATE_TTL_SECONDS), "Cache-Control": "no-store"},
    )


SEARCH_CANDIDATE_POOL = 30  # 하이브리드 재정렬을 위해 벡터 유사도만으로 넉넉히 뽑아둘 후보 수
# 문서가 수백 개뿐이던 시절엔 4개로도 충분했지만, 지금은 수천 건이 쌓여 있어 같은 주제의
# 관련 문서가 4개보다 훨씬 많을 수 있다 — 목록에는 더 보여주되, AI 요약에 넣는 문서 수는
# 따로 더 적게 유지한다(문서를 늘릴수록 LLM 호출 비용·응답 시간이 같이 늘어나기 때문 —
# 지금 서버가 이미 느린 상황이라 요약 쪽까지 늘리는 건 피한다).
SEARCH_MAX_RESULTS = 12
SEARCH_SUMMARY_MAX_DOCS = 4

# similarity_search_with_score만으로는 검색어가 색인된 문서 어디에도 안 맞아도 "그나마 덜 먼"
# 후보를 억지로 내놓는다 — 이 기준 미만이면 순위/권한 확인 대상에서 아예 제외해서, 진짜 관련
# 문서가 없을 땐 정직하게 "결과 없음"을 보여준다.
#
# 0.3은 실사용 중 무의미한 검색어("asdfqwer123" 등)도 통과시키는 게 드러나서 0.35로 올림 —
# 다만 이 값 하나로 완벽히 가를 순 없다는 걸 실측으로 확인했다: 무의미한 검색어의 관련도
# (0.22~0.37)와 실제 존재하는 주제어의 관련도(0.32~0.52) 구간이 서로 겹친다(문서 수가
# 370개 정도로 작아서 벡터 거리만으로는 노이즈와 진짜 약한 매칭을 완전히 못 가름). 0.35는
# 실측한 무의미 검색어 대부분(0.22~0.3253)을 걸러내면서 진짜 검색어(0.318 이상)는 대부분
# 살리는 보수적 절충점 — "!@#$%^&*"(0.3738)처럼 극단적 예외가 드물게 남을 수 있다.
MIN_SEARCH_RELEVANCE = 0.35

# 검색/문서 재요약 둘 다 매번 LLM을 호출해 실제 비용(OpenAI API)이 드는 동작이다 — 특히
# 도메인 제한 없이(SIGNUP_ALLOWED_DOMAINS 비워둔) 포트폴리오/데모용으로 공개 배포하면 누구나
# 가입해서 검색을 반복할 수 있어, 계정당 하루 호출 수를 상한선으로 막아둔다. 기본값은 데모를
# 둘러보는 사람이 불편하지 않을 만큼 넉넉하게 잡았다 — 실제 운영 필요에 따라 .env로 조정.
DAILY_SEARCH_LIMIT = int(os.getenv("DAILY_SEARCH_LIMIT", "50"))

# 같은 로컬 서버라도 브라우저는 localhost와 127.0.0.1을 다른 origin으로 본다. 하나만 지정해두면
# 사용자가 다른 쪽 주소로 접속했을 때 OAuth 연결에 성공하고도 프론트가 postMessage를 못 받아
# "연결 창이 닫혔습니다" 오류로 보인다 — 그래서 알려진 프론트 origin 전부를 허용/발송 대상으로 쓴다.
FRONTEND_ORIGINS = [
    o.strip() for o in os.getenv(
        "FRONTEND_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",") if o.strip()
]

# 계정 연동 시점 자동 수집(FR-15)만으로는 그 이후 원본에 새로 쌓인 대화/문서가 반영 안 되므로,
# 서버에 (access 또는 refresh) 토큰을 저장해두는 5개 소스 전부를 주기적으로 백그라운드에서
# 다시 수집한다. Google도 refresh_token 방식으로 전환하면서 이 폴링에 들어왔다.
AUTO_RESYNC_PROVIDERS = ["google", "github", "gitlab", "slack", "notion"]
AUTO_RESYNC_INTERVAL_SECONDS = int(os.getenv("AUTO_RESYNC_INTERVAL_SECONDS", "900"))


async def _resync_accounts(accounts: list[dict], label: str):
    from sync_supervisor import resync_accounts
    await asyncio.to_thread(resync_accounts, accounts, status_callback=rag_pipeline._set_sync_status)


async def _auto_resync_loop():
    while True:
        await asyncio.sleep(AUTO_RESYNC_INTERVAL_SECONDS)
        await _resync_accounts(db.get_all_accounts_with_tokens(AUTO_RESYNC_PROVIDERS), "자동 재동기화")


# 사용자가 "지금 동기화"를 연타해도 같은 소스 수집이 겹쳐 돌지 않도록 사용자별로 막는다.
_manual_sync_running: set[int] = set()


@app.post("/api/v1/sync-now")
async def sync_now(authorization: Optional[str] = Header(None)):
    """15분 주기를 기다리지 않고, 로그인한 사용자의 연동 소스를 지금 바로 다시 수집한다.
    수집은 백그라운드로 돌고 바로 응답한다 — 진행 상황은 /api/v1/sync-status로 본다."""
    user = _require_user(authorization)
    if user["id"] in _manual_sync_running:
        return {"started": False, "reason": "already_running"}
    accounts = [
        a for a in db.get_all_accounts_with_tokens(AUTO_RESYNC_PROVIDERS) if a["user_id"] == user["id"]
    ]
    if not accounts:
        return {"started": False, "reason": "no_accounts"}

    async def run():
        try:
            await _resync_accounts(accounts, "수동 동기화")
        finally:
            _manual_sync_running.discard(user["id"])

    _manual_sync_running.add(user["id"])
    asyncio.create_task(run())
    return {"started": True, "providers": [a["provider"] for a in accounts]}


@app.on_event("startup")
async def _start_auto_resync():
    security_audit.ready()
    asyncio.create_task(_auto_resync_loop())


def _extract_source_name(source: str, tags_str: str) -> str:
    """github/gitlab/slack는 tags[1]에 저장소·프로젝트·채널 이름이 들어있다(각 커넥터가 만드는
    tags 순서 ["github", "owner/repo", kind] 등에 의존). notion/gdrive는 tags[1]이 "sheet"/"pdf"
    같은 파일 종류일 뿐 이름이 아니라서 여기 포함하지 않는다."""
    if source not in ("github", "gitlab", "slack"):
        return ""
    parts = (tags_str or "").split(",")
    return parts[1] if len(parts) > 1 else ""


# 이 개수부터는 "단어 검색"이 아니라 "문장으로 묻는 질문"으로 본다. (_keyword_boost 참고)
SENTENCE_QUERY_MIN_TOKENS = 4


def _keyword_boost(query: str, title: str, content: str, source_name: str = "") -> float:
    """벡터 유사도만으로는 "paper"처럼 짧고 뜻이 여러 개인 질의어가 제목에 그 단어가
    그대로 들어간 문서보다 의미상 막연히 가까운 다른 문서를 앞세우는 경우가 있어서
    (실제 검증: 19개 문서 중 제목이 "paper_draft"인 문서가 13위로 밀림), 제목/본문/출처 이름에
    질의어가 그대로 등장하면 가산점을 주는 가벼운 키워드 보정. 0~1 범위.

    출처 이름(저장소/프로젝트/채널명) 일치가 가장 강한 신호로 취급된다 — 실제 검증: "medi" 검색 시
    "Medi-Matrix" 저장소 자체의 PR보다, 그 저장소를 본문에서 언급만 한 다른 저장소("portfolio")의
    문서가 앞서는 문제를 발견함. 특정 프로젝트를 가리키는 것이 명백한 짧은 질의어는 그 프로젝트
    "자체"의 문서를 최우선해야 자연스럽다.

    분모는 항상 2.0으로 고정한다 — 예전엔 source_name이 있는 소스(Slack/GitHub/GitLab)는
    분모를 3.0으로 썼는데, 그러면 "출처 이름과는 무관하게 본문에만 이름이 언급된" 경우
    (예: Slack 대화 중 "승현님께 부탁드릴게요")가 Notion/Drive의 같은 본문 언급보다 부당하게
    낮은 점수를 받았다(0.333 vs 0.5) — 실제로 이것 때문에 관련도 임계값을 근소하게 못 넘겨
    검색 결과에서 빠지는 사례를 발견함. 출처 이름 일치는 여전히 가장 강한 신호이되(3.0점),
    그 경우 1.0을 넘을 수 있어 최종적으로 1.0에서 자른다 — 어차피 "완벽한 일치"라는 의미는
    그대로 유지된다.

    문장으로 묻는 질문(단어 4개 이상)은 본문에 있는 단어를 점수로 치지 않는다 — "작업", "방법",
    "않게" 같은 흔한 말은 README처럼 아주 긴 문서에 거의 다 들어 있어서, 뜻이 맞는 문서보다 긴
    문서가 앞서는 문제를 평가로 확인했다(backend/eval/README.md). 다만 오류 문구처럼 문장을
    통째로 붙여 넣은 검색은 본문에 그 문장이 그대로 있으면 계속 점수를 준다."""
    tokens = [t for t in re.findall(r"[\w가-힣]+", query.lower()) if len(t) >= 2]
    if not tokens:
        return 0.0
    title_l, content_l, source_l = title.lower(), content.lower(), source_name.lower()
    body_counts = len(tokens) < SENTENCE_QUERY_MIN_TOKENS or query.strip().lower() in content_l
    score = 0.0
    for t in tokens:
        if source_l and t in source_l:
            score += 3.0
        elif t in title_l:
            score += 2.0  # 제목 일치가 본문 일치보다 훨씬 강한 신호
        elif body_counts and t in content_l:
            score += 1.0
    return min(1.0, score / (len(tokens) * 2.0))


SEARCH_TITLE_RESCUE_LIMIT = int(os.getenv("SEARCH_TITLE_RESCUE_LIMIT", "60"))
# Chroma에서 실제로 긁어올 때는 이보다 훨씬 넉넉히 가져온다 — 문서가 수천 건으로 늘어나면서,
# 검색어가 포함된 청크가 60개 한도보다 훨씬 많아질 수 있는데(예: 같은 CSV의 데이터 행마다
# 검색어가 반복 등장), Chroma의 반환 순서가 관련도순이 아니라서 정작 제목에 검색어가 그대로
# 들어간 "진짜" 문서(예: 저장소 이름 자체)가 60개 안에 못 들고 밀려나는 사고가 실제로 있었다.
# 넉넉히 가져온 뒤 제목 일치를 앞으로 정렬해서 잘라내면, 그런 문서가 밀려날 일이 없다.
SEARCH_TITLE_RESCUE_FETCH_LIMIT = SEARCH_TITLE_RESCUE_LIMIT * 5


def _title_match_candidates(vectorstore, query: str, exclude_base_ids: set[str]) -> list[Document]:
    """벡터 유사도로는 상위 후보(SEARCH_CANDIDATE_POOL)에 아예 못 드는 문서를, 제목이나 본문에
    검색어가 그대로 들어있으면 구제한다. _keyword_boost는 이미 뽑힌 후보 안에서만 재정렬하므로,
    벡터 거리가 애초에 너무 멀면(예: 스캔 악보 PDF처럼 본문 텍스트가 의미 없는 문서) 제목이
    정확히 일치해도 후보에 들지 못해 키워드 보정이 손 쓸 기회조차 없다 — 실제 사례: "붕붕" 검색
    시 제목이 "김하온-붕붕.pdf"인 문서가 상위 40위 안에도 못 듦(본문이 악보 표기라 임베딩이
    질의어와 무관).
    본문도 같이 보는 이유: Slack 대화처럼 제목이 그 묶음의 "첫 메시지 요약"이라서, 실제로
    찾으려는 언급("승현님")이 제목이 아니라 대화 중간(본문)에만 있는 경우가 흔하다 — 제목만
    보면 이런 케이스를 계속 놓친다.
    컬렉션 전체를 훑는 건 지금 규모(수백 건)에서만 괜찮은 임시방편 — 문서가 훨씬 많아지면
    SQLite FTS 같은 진짜 텍스트 검색 인덱스로 바꿔야 한다."""
    query_lower = query.strip().lower()
    if not query_lower:
        return []
    # 컬렉션 전체를 파이썬으로 읽어 훑으면 문서가 수천 개일 때 작은 서버에서 20초 넘게 걸린다.
    # 그래서 "검색어가 그대로 포함된 청크"만 Chroma(DB) 쪽에서 걸러 가져온다. 임베딩 텍스트에는 제목이
    # 들어 있어(page_content는 "Title: 제목 + 본문 조각" 형태) 제목/본문 일치를 한 번에 처리한다.
    # $contains는 대소문자를 구분하므로 입력 그대로와 소문자 두 가지로 조회한다.
    variants = [query.strip()]
    if query_lower != variants[0]:
        variants.append(query_lower)
    matches = []
    seen_base_ids = set()
    for variant in variants:
        try:
            found = vectorstore._collection.get(
                where_document={"$contains": variant},
                include=["metadatas", "documents"],
                limit=SEARCH_TITLE_RESCUE_FETCH_LIMIT,
            )
        except Exception:
            print("[검색] 제목/본문 일치 조회 실패(건너뜀)")
            continue
        for meta, content in zip(found.get("metadatas") or [], found.get("documents") or []):
            doc_id = (meta or {}).get("id")
            # content가 같은 문서의 모든 청크 행에 중복 저장되므로 baseId로 중복 제거한다.
            base_id = meta.get("baseId") or doc_id
            if not doc_id or base_id in exclude_base_ids or base_id in seen_base_ids:
                continue
            matches.append(Document(page_content=content, metadata=meta))
            seen_base_ids.add(base_id)

    # 세 단계 우선순위로 앞에서부터 채운다 — 그래야 SEARCH_TITLE_RESCUE_LIMIT으로 잘라낼 때
    # 진짜 관련도 높은 문서가 먼저 살아남는다.
    #   0순위: 저장소/프로젝트 이름 자체에 검색어가 있음 (예: "busan" 검색 → "YunhuPark/busan_02")
    #   1순위: 제목(파일 경로·이슈 제목 등)에는 있지만 저장소 이름 자체엔 없음
    #          (예: "team-02-local" 저장소 안의 "busan_festivals.csv" 파일)
    #   2순위: 제목엔 없고 본문에만 있음
    # 커넥터들의 제목 형식이 전부 "{owner}/{repo} — ..." 또는 "{owner}/{repo}#{번호} — ..."라서
    # (github_connector.py 등), " — " 앞부분만 잘라내고 "#" 이전까지가 저장소 식별자다.
    def _repo_prefix(title: str) -> str:
        idx = title.find(" — ")
        prefix = title[:idx] if idx != -1 else title
        return prefix.split("#", 1)[0]

    def _match_tier(doc: Document) -> int:
        title_l = (doc.metadata.get("title") or "").lower()
        repo_l = _repo_prefix(doc.metadata.get("title") or "").lower()
        if any(v.lower() in repo_l for v in variants):
            return 0
        if any(v.lower() in title_l for v in variants):
            return 1
        return 2

    matches.sort(key=_match_tier)
    return matches[:SEARCH_TITLE_RESCUE_LIMIT]


def compute_freshness(date_str: str) -> str:
    """문서 날짜 기준으로 fresh(30일 이내)/moderate(90일 이내)/stale(그 이후)를 판정합니다."""
    try:
        doc_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return "moderate"
    age_days = (date.today() - doc_date).days
    if age_days <= 30:
        return "fresh"
    if age_days <= 90:
        return "moderate"
    return "stale"

# CORS 설정 (프론트엔드 통신 허용) — OAuth 콜백의 postMessage 대상과 같은 목록을 쓴다
app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(PrivateResponseCacheControl)

@app.get("/")
def read_root():
    return {"message": "Welcome to Topic Thread AI API"}


@app.post("/api/v1/auth/signup", response_model=AuthResponse)
def auth_signup(payload: SignupRequest):
    try:
        token, email = auth.signup(payload.email, payload.password)
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthResponse(token=token, email=email)


@app.post("/api/v1/auth/login", response_model=AuthResponse)
def auth_login(payload: LoginRequest):
    try:
        token, email = auth.login(payload.email, payload.password)
    except auth.AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    return AuthResponse(token=token, email=email)


@app.get("/api/v1/auth/me", response_model=MeResponse)
def auth_me(authorization: Optional[str] = Header(None)):
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return MeResponse(**user)


@app.get("/api/v1/auth/google/start", response_model=AuthorizeUrlResponse)
def google_login_start():
    """이메일+비밀번호 대신 Google 계정으로 로그인/가입한다 — 로그인 전이라 인증 헤더가
    없다는 점, Drive 접근 범위를 요구하지 않는다는 점이 아래 "Google Drive 연결"과 다르다."""
    try:
        url = auth.get_google_login_authorize_url()
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/google/callback", response_class=HTMLResponse)
def google_login_callback(code: str = "", state: str = ""):
    result = auth.complete_google_login(code, state)
    return _oauth_callback_html(
        "google_login", result,
        success_message="Google 로그인 완료! 이 창은 자동으로 닫힙니다...",
        failure_prefix="로그인에 실패했습니다",
    )


@app.get("/api/v1/auth/kakao/start", response_model=AuthorizeUrlResponse)
def kakao_login_start():
    """카카오 계정으로 로그인/가입 — Google 로그인과 같은 역할, 같은 패턴."""
    try:
        url = auth.get_kakao_login_authorize_url()
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/kakao/callback", response_class=HTMLResponse)
def kakao_login_callback(code: str = "", state: str = ""):
    result = auth.complete_kakao_login(code, state)
    return _oauth_callback_html(
        "kakao_login", result,
        success_message="카카오 로그인 완료! 이 창은 자동으로 닫힙니다...",
        failure_prefix="로그인에 실패했습니다",
    )


@app.get("/api/v1/auth/link/google/start", response_model=AuthorizeUrlResponse)
def link_google_start(response: Response, authorization: Optional[str] = Header(None)):
    """Google도 이제 GitHub/GitLab과 같은 팝업+콜백 패턴이라, 이 구체적인 경로를 아래의
    `/link/{provider}/start`보다 먼저 등록해 "google"이 그쪽으로 새지 않게 한다."""
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    response.headers['Cache-Control']='no-store'
    try:
        url = auth.get_google_authorize_url(user["id"])
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/link/google/callback", response_class=HTMLResponse)
def link_google_callback(code: str = "", state: str = ""):
    result = auth.complete_google_link(code, state)
    return _oauth_callback_html("google", result, success_message="인증 검증 완료. 아직 연결 정보를 저장하지 않았습니다.")


@app.post("/api/v1/auth/link/google/confirm")
def confirm_google_link(payload: GoogleLinkVerificationRequest, response: Response,
                        authorization: Optional[str] = Header(None)):
    user=_require_user(authorization)
    response.headers['Cache-Control']='no-store'
    try:
        result=auth.confirm_google_link(user['id'],payload.verificationId)
        # The verified credential was explicitly saved; indexing is still held.
        # A status-display failure must not turn a committed save into a retry.
        try:
            rag_pipeline._set_sync_status(user['id'],'google',status='held',phase='indexing_held',
                authentication='token_refreshed',lastCount=None,done=None,total=None,error=None,
                finishedAt=datetime.now(timezone.utc).isoformat())
        except Exception:pass
        return result
    except auth.AuthError as error:raise HTTPException(status_code=400,detail=str(error)) from None


@app.post("/api/v1/auth/link/google/cancel")
def cancel_google_link(payload: GoogleLinkVerificationRequest, response: Response,
                       authorization: Optional[str] = Header(None)):
    user=_require_user(authorization)
    response.headers['Cache-Control']='no-store'
    return auth.cancel_google_link(user['id'],payload.verificationId)


@app.delete("/api/v1/auth/link/{provider}", response_model=list[LinkedAccount])
def unlink_account(provider: str, authorization: Optional[str] = Header(None)):
    """연동을 해제하고, 그 사용자가 이 소스로 가져왔던 문서도 함께 정리한다."""
    user = _require_user(authorization)
    if provider not in rag_pipeline.PROVIDER_SOURCES:
        raise HTTPException(status_code=404, detail="지원하지 않는 연동입니다.")
    if not db.unlink_account(user["id"], provider):
        raise HTTPException(status_code=404, detail="연결된 계정이 없습니다.")
    try:
        removed = rag_pipeline.remove_user_documents(provider, user["id"])
        print(f"[연동 해제] user_id={user['id']} provider={provider} 문서 {removed}개 정리")
    except Exception:
        # 문서 정리가 실패해도 연동 해제 자체는 이미 끝났다 (다음 정리 때 걸린다)
        print("[연동 해제] 문서 정리 실패")
    return db.get_linked_accounts(user["id"])


@app.get("/api/v1/auth/linked", response_model=list[LinkedAccount])
def get_linked(authorization: Optional[str] = Header(None)):
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return db.get_linked_accounts(user["id"])


def _oauth_callback_html(
    provider: str, result: dict,
    success_message: Optional[str] = None, failure_prefix: str = "연결에 실패했습니다",
) -> HTMLResponse:
    payload = {"provider": provider, **result}
    # </script>가 섞인 값(제공자가 내려준 오류 문구, 표시 이름 등)이 스크립트 태그를 깨고 나오지
    # 않도록 이스케이프한다. 화면에 그대로 찍는 오류 문구도 HTML 이스케이프.
    message_json = json.dumps(payload).replace("<", "\\u003c").replace(">", "\\u003e")
    if result.get("ok"):
        message = html.escape(success_message or f"{provider} 연결 완료! 이 창은 자동으로 닫힙니다...")
    else:
        message = f"{failure_prefix}: " + html.escape(result.get("error", ""))
    origins_json = json.dumps(FRONTEND_ORIGINS)
    nonce = secrets.token_urlsafe(24)
    page = f"""
    <html><body style="background:#0a0b0f;color:#fff;font-family:sans-serif;
    display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
      <p>{message}</p>
      <script nonce="{nonce}">
        if (window.opener) {{
          for (const origin of {origins_json}) {{
            window.opener.postMessage({message_json}, origin);
          }}
        }}
        setTimeout(() => window.close(), 1200);
      </script>
    </body></html>
    """
    # Successful social callbacks contain the app session token. Apply the same
    # protections to every provider and to errors, not just Google linking.
    return HTMLResponse(page, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; "
            "style-src 'unsafe-inline'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        ),
    })


@app.get("/api/v1/auth/link/slack/start", response_model=AuthorizeUrlResponse)
def link_slack_start(authorization: Optional[str] = Header(None)):
    """Slack은 응답 형태가 GitHub/GitLab과 달라(authed_user 중첩 구조) 공용 {provider} 라우트에
    태우지 않고 따로 둔다. FastAPI는 라우트를 등록 순서대로 매칭하므로, 이 구체적인 경로를
    아래의 `/link/{provider}/start`보다 먼저 등록해야 "slack"이 그쪽으로 새지 않는다."""
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    try:
        url = auth.get_slack_authorize_url(user["id"])
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/link/slack/callback", response_class=HTMLResponse)
def link_slack_callback(code: str = "", state: str = ""):
    result = auth.complete_slack_link(code, state)
    return _oauth_callback_html("slack", result)


@app.get("/api/v1/auth/link/notion/start", response_model=AuthorizeUrlResponse)
def link_notion_start(authorization: Optional[str] = Header(None)):
    """Notion도 Slack처럼 응답 형태가 달라(토큰 교환이 Basic Auth, 신원 정보가 owner 안에 중첩)
    공용 {provider} 라우트를 타지 않고 구체적인 경로를 그보다 먼저 등록해둔다."""
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    try:
        url = auth.get_notion_authorize_url(user["id"])
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/link/notion/callback", response_class=HTMLResponse)
def link_notion_callback(code: str = "", state: str = ""):
    result = auth.complete_notion_link(code, state)
    return _oauth_callback_html("notion", result)


@app.get("/api/v1/auth/link/{provider}/start", response_model=AuthorizeUrlResponse)
def link_oauth_start(provider: str, authorization: Optional[str] = Header(None)):
    if provider not in auth.OAUTH_PROVIDERS:
        raise HTTPException(status_code=404, detail="지원하지 않는 연동입니다.")
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    try:
        url = auth.get_oauth_authorize_url(provider, user["id"])
    except auth.AuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return AuthorizeUrlResponse(authorizeUrl=url)


@app.get("/api/v1/auth/link/{provider}/callback", response_class=HTMLResponse)
def link_oauth_callback(provider: str, code: str = "", state: str = ""):
    """GitHub/GitLab이 사용자를 여기로 리다이렉트한다 (팝업 창). 우리 로그인 헤더는 없지만
    state로 어느 계정이 시작한 요청인지 복구해서 연결한 뒤, 팝업을 연 원래 창에
    postMessage로 결과를 알리고 창을 닫는다."""
    if provider not in auth.OAUTH_PROVIDERS:
        return HTMLResponse("지원하지 않는 연동입니다.", status_code=404)
    result = auth.complete_oauth_link(provider, code, state)
    return _oauth_callback_html(provider, result)


def _require_user(authorization: Optional[str]) -> dict:
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return user


@app.get("/api/v1/search-history", response_model=list[SearchHistoryItem])
def search_history(authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    return db.get_search_history(user["id"])


@app.get("/api/v1/search-history/count", response_model=SearchCountResponse)
def search_history_count(days: int = 7, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    since_iso = (datetime.now(tz=timezone.utc) - timedelta(days=days)).isoformat()
    return SearchCountResponse(count=db.count_searches_since(user["id"], since_iso))


def _require_team_access(team_id: Optional[int], user_id: int) -> None:
    """team_id가 주어졌는데 그 팀 멤버가 아니면 403. team_id가 None(개인 스코프)이면
    검사할 대상이 없으므로 그냥 통과."""
    if team_id is not None and not db.is_team_member(team_id, user_id):
        raise HTTPException(status_code=403, detail="이 팀의 멤버만 접근할 수 있습니다.")


def _check_daily_llm_quota(user_id: int) -> None:
    """검색/문서 재요약처럼 실제로 LLM을 호출하는 동작 직전에 호출한다. 비용이 드는 작업을
    시작하기 전에(벡터 검색·권한 확인보다도 먼저) 막아야 한도 초과 요청이 그 작업들까지
    낭비하지 않는다. 24시간 롤링 윈도우 — "오늘 자정" 기준보다 타임존 신경 쓸 일이 없다."""
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    used = db.count_llm_calls_since(user_id, since)
    if used >= DAILY_SEARCH_LIMIT:
        raise HTTPException(
            status_code=429,
            detail=f"하루 검색/요약 한도({DAILY_SEARCH_LIMIT}회)를 모두 사용했습니다. 내일 다시 시도해 주세요.",
        )


@app.get("/api/v1/action-items", response_model=list[ActionItemRecord])
def action_items(team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    return db.get_action_items(user["id"], team_id=team_id)


@app.post("/api/v1/action-items", response_model=list[ActionItemRecord])
def save_action_item(body: SaveActionItemRequest, authorization: Optional[str] = Header(None)):
    """검색 결과에 후보로 뜬 할 일 중 사용자가 직접 고른 것만 저장한다(자동 저장 폐지)."""
    user = _require_user(authorization)
    _require_team_access(body.team_id, user["id"])
    db.upsert_action_items(user["id"], body.query, [body.item.model_dump()], team_id=body.team_id)
    return db.get_action_items(user["id"], team_id=body.team_id)


@app.patch("/api/v1/action-items/{item_id}", response_model=list[ActionItemRecord])
def toggle_action_item(item_id: int, team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    result = db.toggle_action_item_status(user["id"], item_id, team_id=team_id)
    if not result:
        raise HTTPException(status_code=404, detail="할 일을 찾을 수 없습니다.")
    return db.get_action_items(user["id"], team_id=team_id)


@app.delete("/api/v1/action-items/{item_id}", response_model=list[ActionItemRecord])
def delete_action_item(item_id: int, team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    if not db.delete_action_item(user["id"], item_id, team_id=team_id):
        raise HTTPException(status_code=404, detail="할 일을 찾을 수 없습니다.")
    return db.get_action_items(user["id"], team_id=team_id)


@app.get("/api/v1/people", response_model=list[PersonRecord])
def people(team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    return db.get_people(user["id"], team_id=team_id)


@app.post("/api/v1/people", response_model=list[PersonRecord])
def create_person(body: PersonCreateRequest, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(body.team_id, user["id"])
    db.create_person(user["id"], body.display_name, body.aliases, team_id=body.team_id)
    return db.get_people(user["id"], team_id=body.team_id)


@app.patch("/api/v1/people/{person_id}", response_model=list[PersonRecord])
def update_person(person_id: int, body: PersonCreateRequest, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(body.team_id, user["id"])
    if not db.update_person(user["id"], person_id, body.display_name, body.aliases, team_id=body.team_id):
        raise HTTPException(status_code=404, detail="팀원을 찾을 수 없습니다.")
    return db.get_people(user["id"], team_id=body.team_id)


@app.delete("/api/v1/people/{person_id}", response_model=list[PersonRecord])
def delete_person(person_id: int, team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    if not db.delete_person(user["id"], person_id, team_id=team_id):
        raise HTTPException(status_code=404, detail="팀원을 찾을 수 없습니다.")
    return db.get_people(user["id"], team_id=team_id)


@app.post("/api/v1/teams", response_model=TeamRecord)
def create_team(body: TeamCreateRequest, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    return db.create_team(user["id"], body.name)


@app.get("/api/v1/teams", response_model=list[TeamRecord])
def list_teams(authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    return db.get_teams_for_user(user["id"])


@app.post("/api/v1/teams/{team_id}/invites", response_model=TeamInviteResponse)
def create_team_invite(team_id: int, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    if not db.is_team_owner(team_id, user["id"]):
        raise HTTPException(status_code=403, detail="이 팀의 소유자만 초대 코드를 만들 수 있습니다.")
    return db.create_team_invite(team_id, user["id"])


@app.post("/api/v1/teams/join", response_model=TeamRecord)
def join_team(body: TeamJoinRequest, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    team = db.get_team_by_invite_code(body.code)
    if not team:
        raise HTTPException(status_code=404, detail="유효하지 않은 초대 코드입니다.")
    return db.join_team(user["id"], team["id"])


@app.get("/api/v1/teams/{team_id}/members", response_model=list[TeamMemberRecord])
def list_team_members(team_id: int, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    if not db.is_team_member(team_id, user["id"]):
        raise HTTPException(status_code=403, detail="이 팀의 멤버만 조회할 수 있습니다.")
    return db.get_team_members(team_id)


@app.delete("/api/v1/teams/{team_id}/members/{member_user_id}", response_model=list[TeamMemberRecord])
def remove_team_member(team_id: int, member_user_id: int, authorization: Optional[str] = Header(None)):
    user = _require_user(authorization)
    is_self = member_user_id == user["id"]
    if is_self and db.is_team_owner(team_id, user["id"]):
        # owner가 스스로 나가면 팀에 owner가 하나도 안 남을 수 있다 — 위임 기능이 없는
        # v1에서는 이걸 막아둔다.
        raise HTTPException(status_code=400, detail="소유자는 아직 스스로 탈퇴할 수 없습니다.")
    if not is_self and not db.is_team_owner(team_id, user["id"]):
        raise HTTPException(status_code=403, detail="다른 멤버를 내보낼 권한이 없습니다.")
    if not db.remove_team_member(team_id, member_user_id):
        raise HTTPException(status_code=404, detail="멤버를 찾을 수 없습니다.")
    return db.get_team_members(team_id)

STATS_MAX_TOPICS = 50  # 문서가 수천 개로 늘어도 대시보드 응답이 무거워지지 않도록 상한


@app.get("/api/v1/stats", response_model=StatsResponse)
def get_stats(team_id: Optional[int] = None, authorization: Optional[str] = Header(None)):
    """대시보드용 통계: 인덱싱된 문서 수, 연동 소스 수, 신선도 분포, 문서(토픽) 목록.

    **본인이 연동해서 가져온 문서(syncedBy에 내 user_id가 있는 것)만** 집계한다 — 모든 사용자가
    Chroma 컬렉션 하나를 공유하기 때문에, 이 제한이 없으면 남의 비공개 Slack 대화·개인 Drive 파일
    제목이 그대로 보인다(검색은 요청마다 권한을 확인하는데 통계만 그 전제를 비켜가던 문제).

    team_id가 있으면 "나 혼자"가 아니라 그 팀 멤버 전원이 연동한 문서를 합쳐서 집계한다 —
    검색 결과 자체(search_documents)는 여전히 각자 실시간 토큰으로 확인하므로 이 집계와
    무관하게 그대로다(팀 통계는 "우리 팀이 연동해둔 문서 수"일 뿐, 지금 이 문서를 실제로
    열람할 수 있는지는 보는 사람 본인 권한에 달려 있다)."""
    user = _require_user(authorization)
    _require_team_access(team_id, user["id"])
    # 전체 메타데이터를 훑는 비싼 집계라서(문서가 많고 서버가 작으면 수십 초) 짧게 캐시하고,
    # 동시에 여러 요청이 와도 한 번만 계산한다(나머지는 기다렸다가 캐시를 쓴다).
    cache_key = (user["id"], team_id)
    with _stats_lock:
        hit = _stats_cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < STATS_CACHE_TTL_SECONDS:
            return hit[1]
        resp = _compute_stats(user["id"], team_id)
        _stats_cache[cache_key] = (time.monotonic(), resp)
        return resp


STATS_CACHE_TTL_SECONDS = 45
_stats_cache: dict = {}
_stats_lock = threading.Lock()
STATS_BATCH_SIZE = 500  # 메타데이터를 이 크기로 나눠 읽는다(한 번에 전부 올리면 메모리가 폭증)


def _iter_metadatas(vectorstore):
    offset = 0
    while True:
        data = vectorstore._collection.get(include=["metadatas"], limit=STATS_BATCH_SIZE, offset=offset)
        batch = data.get("metadatas") or []
        if not batch:
            return
        yield from batch
        if len(batch) < STATS_BATCH_SIZE:
            return
        offset += STATS_BATCH_SIZE


def _compute_stats(user_id: int, team_id: Optional[int]) -> StatsResponse:
    vectorstore = rag_pipeline.get_vectorstore()
    metadatas = _iter_metadatas(vectorstore)

    if team_id is None:
        markers = [f",{user_id},"]
    else:
        markers = [f",{m['userId']}," for m in db.get_team_members(team_id)]
    source_counts: dict[str, int] = {}
    freshness_counts = {"fresh": 0, "moderate": 0, "stale": 0}
    topics = []
    total = 0

    seen_base_ids = set()
    for m in metadatas:
        synced_by = (m or {}).get("syncedBy") or ""
        if not m or not any(marker in synced_by for marker in markers):
            continue
        # baseId로 중복 제거 — 문서가 여러 청크로 쪼개져 있으면 청크 행 수가 아니라 논리
        # 문서 수를 집계해야 한다(안 그러면 큰 파일 하나가 여러 개로 잡혀 통계가 부풀려진다).
        base_id = m.get("baseId") or m.get("id")
        if not base_id or base_id in seen_base_ids:
            continue
        seen_base_ids.add(base_id)

        total += 1
        source = m.get("source", "unknown")
        source_counts[source] = source_counts.get(source, 0) + 1

        doc_date = m.get("date", "")
        freshness = compute_freshness(doc_date)
        freshness_counts[freshness] += 1

        # "추천 주제"에는 저장소 개요/PR/Issue/일반 문서만 올린다 — GitHub/GitLab의 개별
        # 소스 코드 파일(kind="file")은 같은 저장소 전체가 "마지막 push 날짜" 하나를 공유해서
        # 날짜순 정렬에서 수백 개가 한꺼번에 최상단에 몰리고, ".gitignore" 같은 파일명이
        # "추천 주제"로 뜨는 게 사용자에게 아무 의미가 없다(전체 문서 수·통계에는 그대로 집계됨,
        # 추천 목록에서만 뺀다).
        tags_str = m.get("tags", "") or ""
        # Team membership shares aggregate counts, not another member's private
        # Drive/Slack titles. Only the importing user's topics are listed.
        if "file" not in tags_str.split(",") and f",{user_id}," in synced_by:
            topics.append({
                "id": base_id,
                "label": m.get("title", "문서"),
                "source": source,
                "date": doc_date,
            })

    topics.sort(key=lambda t: t["date"], reverse=True)

    return StatsResponse(
        totalDocuments=total,
        connectedSources=len(source_counts),
        sources=[{"source": s, "count": c} for s, c in source_counts.items()],
        freshness=freshness_counts,
        topics=topics[:STATS_MAX_TOPICS],
    )


@app.get("/api/v1/sync-status", response_model=SyncStatusResponse)
def sync_status(authorization: Optional[str] = Header(None)):
    """연동 직후 백그라운드 수집이나 15분 주기 재동기화가 지금 진행 중인 소스가 있는지,
    마지막 결과가 어땠는지 알려준다. 프론트가 연동 직후 이 엔드포인트를 짧은 간격으로 폴링해서
    "동기화 중..." 대신 실제 진행 상태(문서 몇 개 가져왔는지, 실패했는지)를 보여줄 수 있다.
    연동을 아직 안 했거나 이 서버 프로세스가 뜬 뒤로 한 번도 동기화가 안 돈 소스는 목록에 없다
    (휘발성 상태라 서버 재시작하면 비워짐 — DB에 영속할 만큼 중요한 정보는 아님)."""
    user = _require_user(authorization)
    statuses = rag_pipeline.get_sync_status(user["id"])
    items = [SyncStatusItem(provider=provider, **fields) for provider, fields in statuses.items()]
    return SyncStatusResponse(items=items)


# 권한 확인 결과. 예전엔 전부 bool이라 "권한 없음"과 "토큰이 죽었음"과 "일시적 오류"가 똑같이
# False로 뭉개져서, 사용자 입장에선 문서가 아무 설명 없이 사라지는 것처럼 보였다.
ACCESS_ALLOWED = "allowed"
ACCESS_DENIED = "denied"          # 실제로 접근 권한이 없음 (정상적인 제외)
ACCESS_AUTH_FAILED = "auth_failed"  # 토큰 만료/취소 → 재연결 필요
ACCESS_UNAVAILABLE = "unavailable"  # rate limit·서버 오류·타임아웃 등 일시적 실패

# 같은 저장소/채널이 여러 문서에 걸쳐 반복 조회되므로 짧게 캐시한다.
PERMISSION_CACHE_TTL_SECONDS = 300
PERMISSION_CACHE_MAX_ENTRIES = 4096
_permission_cache: dict[tuple, tuple[str, float, bytes]] = {}
_permission_cache_lock = threading.Lock()


def _classify_response(resp) -> str:
    if resp.status_code == 200:
        return ACCESS_ALLOWED
    if resp.status_code == 401:
        return ACCESS_AUTH_FAILED
    if resp.status_code == 403:
        # GitHub는 rate limit도 403으로 준다 — 남은 한도가 0이면 권한 문제가 아니라 일시적 실패다.
        if resp.headers.get("X-RateLimit-Remaining") == "0":
            return ACCESS_UNAVAILABLE
        return ACCESS_DENIED
    if resp.status_code == 404:
        return ACCESS_DENIED
    return ACCESS_UNAVAILABLE


def _close_permission_body(response, *_args, **_kwargs):
    # requests may consume even a non-followed redirect body while preparing
    # Response.next. Close at header arrival, before that bookkeeping runs.
    response.close()
    return response


def _permission_status_get(url: str, **kwargs) -> str:
    """Permission proof uses status/headers, never the document response body."""
    import http_deadline
    response = http_deadline.request(http_requests.get,url, timeout=10, allow_redirects=False, stream=True,
                                 max_bytes=0,status_only=True,
                                 hooks={"response": _close_permission_body}, **kwargs)
    try:
        return _classify_response(response)
    finally:
        response.close()


def _check_gdrive_access(file_id: str, google_access_token: str) -> str:
    """이 Google 계정(access token 소유자)이 실제로 이 파일에 접근 가능한지 Drive API로 직접 확인한다.
    서비스 계정으로는 파일의 전체 권한자 목록을 볼 수 없어서(403 insufficientFilePermissions),
    반대로 사용자 본인 토큰으로 파일 하나하나를 열어보는 방식으로 확인한다."""
    try:
        return _permission_status_get(
            f"https://www.googleapis.com/drive/v3/files/{file_id}",
            params={"fields": "id"},
            headers={"Authorization": f"Bearer {google_access_token}"},
        )
    except http_requests.RequestException:
        return ACCESS_UNAVAILABLE


def _check_github_access(repo_full_name: str, github_access_token: str) -> str:
    """이 GitHub 계정(access token 소유자)이 실제로 이 저장소에 접근 가능한지 직접 확인한다.
    GitHub는 access token이 오래 유지되므로(Google과 달리) 링크할 때 서버에 저장해두고 여기서 바로 쓴다."""
    try:
        return _permission_status_get(
            f"https://api.github.com/repos/{repo_full_name}",
            headers={"Authorization": f"Bearer {github_access_token}", "Accept": "application/vnd.github+json"},
        )
    except http_requests.RequestException:
        return ACCESS_UNAVAILABLE


def _check_gitlab_access(resource_path: str, gitlab_access_token: str) -> str:
    """이 GitLab 계정(access token 소유자)이 실제로 이 프로젝트에 접근 가능한지 직접 확인한다.
    GitHub와 동일한 패턴 — access token은 링크할 때 서버에 저장해두고 여기서 바로 쓴다."""
    try:
        parsed = urllib.parse.urlsplit(resource_path)
        if parsed.scheme or parsed.netloc or parsed.fragment or not re.fullmatch(
            r"/projects/[^/?#]+(?:(?:/issues|/merge_requests)/[1-9][0-9]*|/repository/files/[^/?#]+/raw)?",
            parsed.path,
        ):
            return ACCESS_DENIED
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.query and (not parsed.path.endswith("/raw") or set(query) != {"ref"}):
            return ACCESS_DENIED
        return _permission_status_get(
            f"{auth.GITLAB_URL}/api/v4{resource_path}",
            headers={"Authorization": f"Bearer {gitlab_access_token}"},
        )
    except http_requests.RequestException:
        return ACCESS_UNAVAILABLE


def _check_notion_access(resource_id: str, notion_access_token: str) -> str:
    """이 Notion 계정(사용자 토큰 소유자)이 실제로 이 페이지/데이터베이스에 접근 가능한지
    직접 확인한다. Public Integration은 동의 화면에서 그 사람이 고른 페이지에만 토큰이
    접근 가능해서, Drive/GitHub/GitLab과 동일하게 본인 토큰으로 건별 GET하는 패턴이 그대로
    맞는다. 데이터베이스 컨테이너는 _resource_of가 "db:{database_id}" 형태로 넘겨준다 —
    Notion API에서 페이지와 데이터베이스는 별개 엔드포인트라 여기서 구분해서 호출해야 한다."""
    if resource_id.startswith("db:"):
        url = f"https://api.notion.com/v1/databases/{resource_id[len('db:'):]}"
    else:
        url = f"https://api.notion.com/v1/pages/{resource_id}"
    try:
        return _permission_status_get(
            url,
            headers={"Authorization": f"Bearer {notion_access_token}", "Notion-Version": "2022-06-28"},
        )
    except http_requests.RequestException:
        return ACCESS_UNAVAILABLE


# Slack은 오류도 200 + {"ok": false, "error": "..."}로 주기 때문에 error 문자열로 구분해야 한다.
_SLACK_AUTH_ERRORS = {"invalid_auth", "not_authed", "token_revoked", "account_inactive"}
_SLACK_TRANSIENT_ERRORS = {"ratelimited", "fatal_error", "service_unavailable", "internal_error"}
SLACK_PERMISSION_MAX_BYTES = 1024 * 1024


def _slack_permission_response_hook(response, *_args, **_kwargs):
    # No error/redirect body is needed. Refuse unexpected compression before
    # requests/urllib3 can expand it outside the application byte budget.
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if response.status_code != 200 or encoding not in ("", "identity"):
        response.close()
    return response


def _check_slack_access(channel_id: str, slack_user_token: str) -> str:
    """이 Slack 계정(사용자 토큰 소유자) 본인이 실제로 이 채널의 메시지를 볼 수 있는지 확인한다.
    공개 채널이라도 멤버가 아니면 conversations.history가 not_in_channel로 실패하므로,
    "채널 존재 여부"가 아니라 "내가 이 토큰으로 이 채널 대화를 읽을 수 있는가"를 그대로 확인하는 셈이다."""
    resp = None
    try:
        import http_deadline
        resp = http_deadline.request(http_requests.get,
            "https://slack.com/api/conversations.history",
            max_bytes=SLACK_PERMISSION_MAX_BYTES,
            headers={"Authorization": f"Bearer {slack_user_token}", "Accept-Encoding": "identity"},
            params={"channel": channel_id, "limit": 1},
            timeout=10, allow_redirects=False, stream=True,
            hooks={"response": _slack_permission_response_hook},
        )
        if resp.status_code == 429:
            return ACCESS_UNAVAILABLE
        if resp.status_code != 200:
            return _classify_response(resp)
        if resp.headers.get("Content-Encoding", "").strip().lower() not in ("", "identity"):
            return ACCESS_UNAVAILABLE
        body = bytearray()
        for chunk in resp.iter_content(chunk_size=8192):
            if len(body) + len(chunk) > SLACK_PERMISSION_MAX_BYTES:
                return ACCESS_UNAVAILABLE
            body.extend(chunk)
        data = json.loads(body)
        if not isinstance(data, dict) or type(data.get("ok")) is not bool:
            return ACCESS_UNAVAILABLE
        if data["ok"] is True:
            return ACCESS_ALLOWED
        error = data.get("error")
        if not isinstance(error, str) or not error or len(error) > 128:
            return ACCESS_UNAVAILABLE
        if error in _SLACK_AUTH_ERRORS:
            return ACCESS_AUTH_FAILED
        if error in _SLACK_TRANSIENT_ERRORS:
            return ACCESS_UNAVAILABLE
        return ACCESS_DENIED  # not_in_channel, channel_not_found 등
    except (http_requests.RequestException, ValueError, RecursionError):
        return ACCESS_UNAVAILABLE
    finally:
        if resp is not None:
            resp.close()


def _resource_of(source: str, metadata: dict) -> Optional[str]:
    """문서 메타데이터에서 "권한을 확인할 대상"(저장소/프로젝트/채널/파일/페이지)을 뽑아낸다.
    여러 문서가 같은 저장소·채널을 공유하므로, 이 단위로 묶어야 확인 횟수를 크게 줄일 수 있다."""
    # baseId 우선 — 문서가 여러 청크로 쪼개져 있으면 id에 "::chunk-N" 접미사가 붙는데,
    # gdrive/notion처럼 id를 접두사만 잘라 리소스 키로 쓰는 소스는 그 접미사가 그대로
    # 남아 리소스 키가 오염된다(권한 캐시 키/실제 API 조회 모두 깨짐).
    doc_id = metadata.get("baseId") or metadata.get("id", "") or ""
    tags = (metadata.get("tags", "") or "").split(",")

    if source == "gdrive":
        return doc_id[len("gdrive-"):] if doc_id.startswith("gdrive-") else None
    if source == "gitlab":
        # Legacy indexed content may contain internal notes/README under a
        # project-only ACL. Deny until the versioned connector reindexes it.
        if metadata.get("permissionVersion") != 1:
            return None
        resource = metadata.get("permissionPath", "")
        project = urllib.parse.quote(tags[1], safe="") if len(tags) > 1 else ""
        if not resource or not project or not (
            resource == f"/projects/{project}" or resource.startswith(f"/projects/{project}/")
        ):
            return None
        return resource
    if source == "github":
        # 각 커넥터가 tags를 ["github", "owner/repo", kind] 순서로 만들어두는 것에 의존
        return tags[1] if len(tags) > 1 and tags[1] else None
    if source == "slack":
        # id 형식 "slack-{channelId}-{ts}" — 채널 ID엔 대시가 없고 ts는 점을 쓰므로 첫 "-"로 분리된다
        remainder = doc_id[len("slack-"):] if doc_id.startswith("slack-") else ""
        return remainder.split("-")[0] if remainder else None
    if source == "notion":
        # 데이터베이스 컨테이너 문서는 id가 "notion-db-{database_id}" 형식(더 구체적인
        # 접두사이므로 먼저 검사)이라, 일반 페이지("notion-{page_id}")와 구분해서 뽑아내야
        # 한다 — 안 그러면 "db-"까지 리소스 id에 섞여 들어가 권한 확인이 항상 실패한다.
        # Notion API에서 페이지와 데이터베이스는 별개 엔드포인트라 _check_notion_access가
        # 구분할 수 있게 "db:" 접두사를 붙여 반환한다.
        if doc_id.startswith("notion-db-"):
            return f"db:{doc_id[len('notion-db-'):]}"
        # id 형식 "notion-{page_id}" — page_id 자체가 대시 포함 UUID라 접두사만 잘라내면 된다
        return doc_id[len("notion-"):] if doc_id.startswith("notion-") else None
    return None


def _check_access(source: str, resource: str, tokens: dict) -> str:
    token = tokens.get(source)
    if not token:
        return ACCESS_DENIED  # 연동 안 된 소스는 기본 거부
    if source == "gdrive":
        return _check_gdrive_access(resource, token)
    if source == "github":
        return _check_github_access(resource, token)
    if source == "gitlab":
        return _check_gitlab_access(resource, token)
    if source == "slack":
        return _check_slack_access(resource, token)
    if source == "notion":
        return _check_notion_access(resource, token)
    return ACCESS_DENIED


def _prune_permission_cache(now: float) -> None:
    """Caller holds the cache lock; no background cleanup task is needed."""
    for key, entry in list(_permission_cache.items()):
        if entry[1] <= now:
            _permission_cache.pop(key, None)


def _check_access_cached(user_id: int, source: str, resource: str, tokens: dict) -> str:
    token = tokens.get(source)
    if not isinstance(token, str) or not token:
        return ACCESS_DENIED
    # Keep the existing per-resource slot, but only reuse decisions made with
    # this credential. No plaintext token is retained in cache keys or values.
    credential = hashlib.sha256(token.encode("utf-8")).digest()
    key = (user_id, source, resource)
    now = time.monotonic()
    with _permission_cache_lock:
        _prune_permission_cache(now)
        cached = _permission_cache.get(key)
        if cached and cached[1] > now and cached[2] == credential:
            # Dict insertion order provides LRU order without another index.
            _permission_cache.pop(key)
            _permission_cache[key] = cached
            return cached[0]

    # Bind the probe and its cache stamp to the same captured token even if the
    # caller updates its token mapping while this network request is running.
    result = _check_access(source, resource, {source: token})

    # 일시적 실패는 캐시하지 않는다 — 다음 검색 때 다시 확인해야 복구된 걸 알 수 있다.
    if result != ACCESS_UNAVAILABLE:
        with _permission_cache_lock:
            finished = time.monotonic()
            _prune_permission_cache(finished)
            deadline = now + PERMISSION_CACHE_TTL_SECONDS
            if deadline > finished and PERMISSION_CACHE_MAX_ENTRIES > 0:
                _permission_cache.pop(key, None)
                while len(_permission_cache) >= PERMISSION_CACHE_MAX_ENTRIES:
                    _permission_cache.pop(next(iter(_permission_cache)))
                _permission_cache[key] = (result, deadline, credential)
    return result


def _check_all(user_id: int, resources: set[tuple], tokens: dict) -> dict[tuple, str]:
    if not resources:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(resources))) as pool:
        futures = {
            pool.submit(_check_access_cached, user_id, source, resource, tokens): (source, resource)
            for source, resource in resources
        }
        return {futures[f]: f.result() for f in as_completed(futures)}


def _resolve_permissions(user_id: int, resources: set[tuple], tokens: dict) -> dict[tuple, str]:
    """(source, resource) 쌍들의 권한을 병렬로 확인한다. 예전엔 후보 문서마다 순차로 HTTP를
    호출해서 최악의 경우 20회 × 10초가 그대로 검색 지연이 됐다.

    토큰 만료로 실패한 소스는 저장된 refresh_token으로 한 번 갱신해서 다시 확인한다 —
    GitLab access token은 기본 2시간이면 만료되므로 이 재시도가 없으면 연동이 곧 죽는다."""
    results = _check_all(user_id, resources, tokens)

    expired_sources = {s for (s, _), v in results.items() if v == ACCESS_AUTH_FAILED}
    retry_resources = set()
    for source in expired_sources:
        provider = "google" if source == "gdrive" else source
        new_token = auth.refresh_provider_access_token(user_id, provider,failed_access_token=tokens.get(source))
        if not new_token:
            continue
        tokens[source] = new_token
        with _permission_cache_lock:
            for resource in {r for (s, r) in results if s == source}:
                _permission_cache.pop((user_id, source, resource), None)
        retry_resources |= {(s, r) for (s, r) in results if s == source}

    if retry_resources:
        results.update(_check_all(user_id, retry_resources, tokens))
    return results


@app.get("/api/v1/search", response_model=SearchResponse)
def search_documents(
    q: str = Query(..., description="검색 쿼리"),
    team_id: Optional[int] = None,
    authorization: Optional[str] = Header(None),
):
    """
    주어진 쿼리로 통합 검색을 수행하고 결과와 AI 요약을 반환합니다. 로그인이 필수입니다 —
    검색 기록과 액션아이템이 브라우저가 아니라 계정에 귀속되므로, 누구 계정인지 알아야 합니다.

    권한 인지형 검색 (다섯 다 토큰/연결이 없으면 검색 결과에서 제외한다 — 기본 거부):
    - Google Drive: 서버에 저장해둔 refresh_token으로 그때그때 짧은 수명 access token을 새로
      발급받아(auth.refresh_google_access_token) 그 파일을 실제로 열 수 있는지 실시간으로 확인한다
      (예전엔 프론트가 X-Google-Drive-Token 헤더로 매 요청 보내줘야 했지만, GitHub/GitLab처럼
      서버 저장 방식으로 바뀌면서 더 이상 필요 없다).
    - GitHub/GitLab: 계정 연결 시 서버에 저장해둔 access token으로 그
      저장소/프로젝트를 실제로 볼 수 있는지 실시간으로 확인한다.
    - Slack: 계정 연결 시 저장해둔 사용자 본인 토큰으로 그 채널 대화를
      실제로 읽을 수 있는지(conversations.history) 실시간으로 확인한다.
    - Notion: Public Integration 동의 화면에서 그 사람이 직접 고른 페이지에만
      토큰이 접근 가능하므로, Drive/GitHub/GitLab과 같은 패턴으로 본인 토큰으로 페이지를
      직접 GET해 확인한다.

    관련도(MIN_SEARCH_RELEVANCE) 미만인 후보는 권한 확인 전에 걸러진다 — 색인된 문서 어디에도
    안 맞는 검색어를 넣었을 때 "그나마 덜 먼" 문서를 억지로 보여주지 않기 위함.
    """
    user = auth.get_current_user(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    _require_team_access(team_id, user["id"])
    _check_daily_llm_quota(user["id"])

    tokens = {
        "github": db.get_linked_access_token(user["id"], "github"),
        "gitlab": db.get_linked_access_token(user["id"], "gitlab"),
        "slack": db.get_linked_access_token(user["id"], "slack"),
        "notion": db.get_linked_access_token(user["id"], "notion"),
    }
    google_refresh_token = db.get_linked_access_token(user["id"], "google")

    db.record_search(user["id"], q)

    # 응답 속도 실측 — 벡터 검색/재정렬, 소스별 실시간 권한 확인, LLM 요약 세 단계가
    # 전체 지연의 대부분을 차지해서 각각 따로 잰다(어디가 병목인지 구분하기 위함).
    t_start = time.time()

    # 1. RAG Vector DB에서 가장 관련성 높은 문서 검색
    try:
        vectorstore = rag_pipeline.get_vectorstore()

        # 아직 DB가 비어있는지 확인 로직은 생략 (데모용)
        # 최종 4개보다 넉넉히(20개) 후보를 뽑아서, 순수 벡터 거리 대신 (벡터 유사도 + 제목/본문
        # 키워드 일치) 하이브리드 점수로 재정렬한 뒤 상위 4개를 고른다 — 벡터 유사도만 쓰면
        # 검색어가 제목에 그대로 있는 문서도 밀려날 수 있다 (_keyword_boost 참고).
        results = vectorstore.similarity_search_with_score(q, k=SEARCH_CANDIDATE_POOL)

        if not results:
            # 아직 아무 문서도 색인되지 않은 상태 — 예전엔 mock 문서를 돌려줬지만, 사용자가
            # 진짜 사내 문서와 구분할 방법이 없어서 없앴다.
            return SearchResponse(documents=[], summary={
                "title": "아직 검색할 문서가 없습니다",
                "keyPoints": [
                    "사이드바의 '연동 관리'에서 Google Drive·GitHub·GitLab·Slack·Notion 중 하나를 연결하면"
                    " 그 계정에서 접근 가능한 문서를 자동으로 가져옵니다.",
                ],
                "decisionTrail": [],
                "actionItems": [],
            })

        # 벡터 후보만으로는 못 건지는 제목/본문 일치 문서를 구제한다. 처음엔 관련도를 0으로
        # 줬는데(distance=2.0), 그러면 제목 일치(keyword_score 최대 1.0 → combined 0.35로
        # 간신히 통과)만 우연히 넘어가고, 본문에만 일치하는 경우(keyword_score 최대 0.5 →
        # combined 0.175)는 임계값을 절대 못 넘어서 이 구제 로직 자체가 사실상 죽은 코드였다
        # (코드 리뷰로 발견).
        #
        # 관련도를 0.3으로 줬다가 또 다른 문제가 드러남: 이 앱 코드 저장소 자체가 GitHub
        # 색인 대상이라서, 오늘 이 버그를 고치며 코드 주석·PRD.md·HANDOFF.md에 "승현"을
        # 예시로 반복해서 적어놨는데, 그 파일들이 전부 구제 경로로 걸려 0.3 고정 관련도 +
        # keyword_score 0.5(본문 일치 최소값)로 정확히 같은 점수(0.37)를 받았다. 반면 진짜
        # 원인이었던 Slack 문서는 실제 벡터 관련도가 0.292(우연히 0.3보다 낮음)라 combined
        # 0.365로 그 인위적인 동점자들보다 밀려 상위 4개에서 잘렸다. 관련도를 "임계값을
        # 겨우 넘기는 최소값"(0.27)으로 낮추면, 진짜 벡터 유사도가 조금이라도 있는 문서가
        # 순수 구제 문서보다 항상 앞서게 된다 — 구제는 "0점을 최소 통과선까지만" 끌어올리는
        # 역할이지, 진짜 유사도보다 우대돼서는 안 된다.
        existing_ids = {(d.metadata.get("baseId") or d.metadata.get("id")) for d, _ in results}
        title_matches = _title_match_candidates(vectorstore, q, existing_ids)
        RESCUE_BASE_RELEVANCE = 0.27
        results = results + [(d, 2 * (1 - RESCUE_BASE_RELEVANCE)) for d in title_matches]

        scored_results = []
        for d, distance in results:
            # Chroma 기본 거리(0~2 범위)를 0~1 관련도로 정규화
            relevance = max(0.0, min(1.0, 1 - distance / 2))
            source_name = _extract_source_name(d.metadata.get("source", ""), d.metadata.get("tags", ""))
            keyword_score = _keyword_boost(
                q, d.metadata.get("title", ""), d.metadata.get("content", d.page_content), source_name
            )
            combined_score = relevance * 0.65 + keyword_score * 0.35
            scored_results.append((combined_score, relevance, d))
        scored_results.sort(key=lambda item: item[0], reverse=True)

        # 문서가 여러 청크로 쪼개져 있으면 같은 baseId를 가진 여러 청크 행이 각각 독립적인
        # 후보로 들어올 수 있다 — combined_score 내림차순 정렬 직후라, baseId별로 1등(최고점)
        # 청크만 남기면 나머지 파이프라인(권한 확인·결과 조립)은 기존과 동일하게 동작한다.
        def _dedup_by_base_id(scored):
            seen, deduped = set(), []
            for item in scored:
                base_id = item[2].metadata.get("baseId") or item[2].metadata.get("id")
                if base_id in seen:
                    continue
                seen.add(base_id)
                deduped.append(item)
            return deduped

        scored_results = _dedup_by_base_id(scored_results)

        # 관련도 자체가 너무 낮은 후보는 권한 확인·순위 대상에서 아예 제외한다 — 안 그러면
        # 색인된 문서 어디에도 안 맞는 검색어("xyz123" 등)도 "그나마 덜 먼" 문서 4개를 억지로
        # 보여주게 된다.
        #
        # 순수 벡터 관련도(r[1])가 아니라 max(combined_score, relevance)로 걸러야 한다 — 실제
        # 발견된 문제: "fox"로 검색하면 제목이 "fox-devil"인 문서가 벡터 유사도만으로는 0.29로
        # 임계값(0.3)에 살짝 못 미쳐, 제목에 검색어가 그대로 들어있는데도 _keyword_boost가 적용될
        # 기회조차 없이 걸러졌다. combined_score는 키워드 일치 시에만 relevance보다 높아지므로
        # (키워드 일치가 없으면 relevance*0.65로 오히려 더 낮음) 이 기준을 순수 벡터 매칭
        # 결과에 대해서는 그대로 유지하면서, "검색어가 제목/출처명에 그대로 들어간" 경우만
        # 구제한다.
        relevant_results = [r for r in scored_results if max(r[0], r[1]) >= MIN_SEARCH_RELEVANCE]

        t_retrieval = time.time()

        # 후보들이 참조하는 "권한 확인 대상"을 먼저 모아서 중복을 없앤다 — 같은 저장소·채널의
        # 문서가 여러 개 걸리는 게 보통이라, 이것만으로도 실제 확인 횟수가 크게 준다.
        needed_resources = set()
        for _, _, d in relevant_results:
            source = d.metadata.get("source", "notion")
            resource = _resource_of(source, d.metadata)
            if resource:
                needed_resources.add((source, resource))

        # gdrive 문서가 후보에 있을 때만 Google access token을 갱신한다
        if any(source == "gdrive" for source, _ in needed_resources) and google_refresh_token:
            try:
                tokens["gdrive"] = auth.refresh_google_access_token(google_refresh_token)
            except auth.AuthError:
                tokens["gdrive"] = None

        permissions = _resolve_permissions(user["id"], needed_resources, tokens)
        disconnected = sorted({s for (s, _), v in permissions.items() if v == ACCESS_AUTH_FAILED})
        degraded = sorted({s for (s, _), v in permissions.items() if v == ACCESS_UNAVAILABLE})

        t_permission = time.time()

        def _build_timing(llm_end: float) -> SearchTiming:
            return SearchTiming(
                retrievalMs=int((t_retrieval - t_start) * 1000),
                permissionCheckMs=int((t_permission - t_retrieval) * 1000),
                llmSummaryMs=int((llm_end - t_permission) * 1000),
                totalMs=int((llm_end - t_start) * 1000),
            )

        # 프론트엔드 포맷(List[dict])에 맞게 변환 (권한 없는 문서는 여기서 제외)
        formatted_docs = []
        visible_docs = []
        for combined_score, relevance, d in relevant_results:
            if len(formatted_docs) >= SEARCH_MAX_RESULTS:
                break
            source = d.metadata.get("source", "notion")
            resource = _resource_of(source, d.metadata)
            if not resource or permissions.get((source, resource)) != ACCESS_ALLOWED:
                continue

            # metadata.content가 임베딩용 접두사("Title: ...\n\nContent:\n") 없는 원본 본문
            content = d.metadata.get("content", d.page_content)
            doc_date = d.metadata.get("date", "2026-09-01")
            tags_str = d.metadata.get("tags", "")
            # d.page_content는 이 문서가 청킹됐다면 이긴 청크 하나의 슬라이스일 뿐이다 —
            # AI 요약이 문서 전체가 아니라 그 조각만 보는 회귀를 막기 위해, 항상 전체 원문인
            # content로 page_content를 다시 만들어 넣는다.
            # relevant_results는 이미 관련도순으로 정렬돼 있으므로, 목록보다 적은 상한을 걸어도
            # 요약에는 항상 "그중 가장 관련도 높은 문서들"이 들어간다.
            if len(visible_docs) < SEARCH_SUMMARY_MAX_DOCS:
                visible_docs.append(Document(
                    page_content=f"Title: {d.metadata.get('title', '')}\n\nContent:\n{content}",
                    metadata=d.metadata,
                ))
            formatted_docs.append({
                # baseId 우선 — 프론트가 항상 청크 접미사 없는 안정적인 id를 받게 한다
                # (summarize-document는 어느 청크 id로 조회해도 content가 전체 원문으로 동일해
                # 안전하다).
                "id": d.metadata.get("baseId") or d.metadata.get("id", "unknown"),
                "title": d.metadata.get("title", "문서"),
                "source": source,
                "author": d.metadata.get("author", "알 수 없음"),
                "authorAvatar": d.metadata.get("author", "알")[0:2],
                "date": doc_date,
                "snippet": content[:150] + ("..." if len(content) > 150 else ""),
                "content": content,
                "tags": tags_str.split(",") if tags_str else [],
                "freshness": compute_freshness(doc_date),
                "relevance": round(relevance, 2),
                "sourceUrl": d.metadata.get("sourceUrl", "")
            })

        if not formatted_docs:
            # 빈 결과 사유를 구분해서 안내한다 — mock으로 채우지 않고 정직하게 빈 결과를 반환
            if not relevant_results:
                reason = "검색어와 관련성이 높은 문서를 찾지 못했습니다. 다른 검색어로 다시 시도해보세요."
            elif disconnected:
                reason = (
                    f"{', '.join(disconnected)} 연동이 만료되었거나 해제된 것 같습니다. "
                    "사이드바에서 다시 연결해 주세요."
                )
            elif degraded:
                reason = f"{', '.join(degraded)} 확인에 일시적으로 실패했습니다. 잠시 후 다시 시도해 주세요."
            else:
                reason = "검색된 문서가 있었지만, 현재 계정에 접근 권한이 없어 결과에서 제외됐습니다."
            return SearchResponse(
                documents=[],
                summary={
                    "title": "표시할 수 있는 결과가 없습니다",
                    "keyPoints": [reason],
                    "decisionTrail": [],
                    "actionItems": [],
                },
                disconnectedSources=disconnected,
                degradedSources=degraded,
                timing=_build_timing(time.time()),
            )

        # 2. LLM을 통한 요약 및 액션 아이템 추출
        known_people = db.get_people(user["id"], team_id=team_id)
        workspace_authors = db.get_workspace_authors(team_id=team_id)
        summary_dict = rag_pipeline.generate_ai_summary(
            q, visible_docs, known_people=known_people, workspace_authors=workspace_authors
        )
        t_llm = time.time()

        if summary_dict is None:
            # 요약만 실패한 경우 — 찾은 문서는 그대로 보여주되, 가짜 요약으로 채우지 않는다.
            # (할 일 저장도 건너뛴다 — 예전엔 mock 요약의 액션아이템이 진짜처럼 저장됐다.)
            return SearchResponse(
                documents=formatted_docs,
                summary={
                    "title": "AI 요약을 생성하지 못했습니다",
                    "keyPoints": ["검색된 문서는 아래에 그대로 표시했습니다. 잠시 후 다시 시도해 주세요."],
                    "decisionTrail": [],
                    "actionItems": [],
                },
                disconnectedSources=disconnected,
                degradedSources=degraded,
                timing=_build_timing(t_llm),
            )

        # 예전엔 검색할 때마다 추출된 할 일을 전부 자동 저장했는데, 그 결과 테스트 삼아 돌린
        # 검색("asdfqwer123" 등)까지 할 일 목록에 영구적으로 쌓였다. 이제는 검색 결과에
        # 후보로만 보여주고(summary.actionItems), 사용자가 직접 고른 것만
        # POST /api/v1/action-items로 저장한다.

        timing = _build_timing(t_llm)
        print(
            f"검색 응답 시간 — 검색 {timing.retrievalMs}ms / 권한확인 {timing.permissionCheckMs}ms "
            f"/ LLM요약 {timing.llmSummaryMs}ms / 총 {timing.totalMs}ms"
        )

        return SearchResponse(
            documents=formatted_docs,
            summary=summary_dict,
            disconnectedSources=disconnected,
            degradedSources=degraded,
            timing=timing,
        )

    except HTTPException:
        raise
    except Exception:
        # 예전엔 여기서 mock 문서를 반환해서, 백엔드가 고장난 상황이 "가짜 사내 문서"로 보였다.
        # 실패는 실패로 알린다.
        print("검색 처리 실패")
        raise HTTPException(status_code=500, detail="검색 처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.") from None


@app.post("/api/v1/summarize-document", response_model=Summary)
def summarize_document(body: SummarizeDocumentRequest, authorization: Optional[str] = Header(None)):
    """검색 결과에서 문서 하나를 클릭했을 때 그 문서만 다시 요약한다. 검색 시점의
    summary.actionItems/keyPoints는 검색된 문서 전체(최대 4개)를 합친 것이라, 문서를
    클릭해도 다른 문서 내용이 "핵심 포인트"에 섞여 나오는 문제가 있었다.

    body.document의 content/source/author는 클라이언트가 보낸 값이라 그대로 믿지 않는다
    (코드 리뷰로 발견 — 그대로 믿으면 아무 텍스트나 보내서 이 앱의 OpenAI 키로 무제한
    요약을 돌리거나, 권한 없는 출처인 척 라벨을 붙일 수 있었다). id로 서버가 실제로 갖고
    있는 문서를 다시 찾고, 검색과 동일하게 그 사람 본인 토큰으로 권한을 재확인한 뒤,
    서버가 가진 원본 내용으로만 요약한다."""
    user = _require_user(authorization)
    _require_team_access(body.team_id, user["id"])
    _check_daily_llm_quota(user["id"])
    # search_documents의 db.record_search와 같은 카운터(search_history)를 공유한다 — 안 그러면
    # 문서 재요약만 반복 호출해서 위 하루 한도를 우회할 수 있다(검색 없이도 LLM이 호출되는 유일한
    # 다른 경로). kind='resummarize'라 "최근 검색" UI에는 안 뜨고 한도 계산에만 들어간다.
    db.record_search(user["id"], body.query, kind="resummarize")
    vectorstore = rag_pipeline.get_vectorstore()
    res = vectorstore._collection.get(where={"id": body.document.id}, include=["metadatas"])
    if not res["ids"]:
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    meta = res["metadatas"][0]
    source = meta.get("source", "notion")
    resource = _resource_of(source, meta)

    tokens = {
        "github": db.get_linked_access_token(user["id"], "github"),
        "gitlab": db.get_linked_access_token(user["id"], "gitlab"),
        "slack": db.get_linked_access_token(user["id"], "slack"),
        "notion": db.get_linked_access_token(user["id"], "notion"),
    }
    if source == "gdrive":
        google_refresh_token = db.get_linked_access_token(user["id"], "google")
        if google_refresh_token:
            try:
                tokens["gdrive"] = auth.refresh_google_access_token(google_refresh_token)
            except auth.AuthError:
                tokens["gdrive"] = None

    if not resource or _check_access(source, resource, tokens) != ACCESS_ALLOWED:
        raise HTTPException(status_code=403, detail="이 문서에 접근할 권한이 없습니다.")

    doc = Document(
        page_content=meta.get("content", ""),
        metadata={"source": source, "author": meta.get("author", "알 수 없음")},
    )
    known_people = db.get_people(user["id"], team_id=body.team_id)
    workspace_authors = db.get_workspace_authors(team_id=body.team_id)
    summary_dict = rag_pipeline.generate_ai_summary(
        body.query, [doc], known_people=known_people, workspace_authors=workspace_authors
    )
    if summary_dict is None:
        raise HTTPException(status_code=502, detail="AI 요약을 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.")
    return summary_dict
