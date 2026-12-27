"""서비스 계정(또는 계정 연동한 사용자 본인)에 공유된 Google Drive 파일을 읽어와
Topic Thread AI의 공통 문서 포맷(dict)으로 변환한다. 쓰기 작업은 하지 않는다.

공유된 파일은 폴더를 뺀 전부가 색인 대상이다(계정을 연동하면 그 안의 파일이 전부 검색돼야
한다는 요구 때문 — 형식으로 목록 자체를 제한하지 않는다). 다만 본문을 실제로 읽어오는 건
아래 형식만 가능하고, 그 외는 파일명만으로 색인된다(내용 미리보기는 없음):

본문 추출 지원 (PRD.md FR-5/Phase 7 참고):
- Google 네이티브: Docs, Sheets, Slides
- 업로드된 원본 파일: PDF, MS Word(.docx), MS Excel(.xlsx), MS PowerPoint(.pptx), 한글 HWPX(.hwpx)
- 구형 한글(.hwp): backend/hwp를 설치한 서버에서만 (deploy/oracle/SETUP.md). 없으면 파일명만 색인

본문 추출 미지원(파일명만 색인됨, 알려진 한계):
- 이미지/동영상/오디오, zip 등 일반 바이너리 파일
- 스캔 이미지로만 이뤄진 PDF: 텍스트 레이어가 없어 본문을 못 뽑음 (OCR은 범위 밖)
- 구버전 MS Office(.doc/.xls/.ppt)와 암호가 걸린 .hwp:
  신뢰할 만한 순수 파이썬 파서가 없음 — 회사에서 최신 한글/오피스로 다시 저장하거나
  PDF로 내보내면 본문까지 검색 대상이 됨

사전 준비 (사용자가 Google Cloud Console에서 직접 해야 하는 것):
1. GCP 프로젝트 생성 후 "Google Drive API"와 "Google Sheets API" 활성화 (Sheets 문서를
   읽으려면 Sheets API도 켜야 한다 — 계정 연동 시 사용자 OAuth 토큰은 이미 Drive 스코프로
   충분하지만, 서비스 계정 경로에서는 이 API 자체가 프로젝트에서 켜져 있어야 함)
2. IAM & 관리자 > 서비스 계정 > 서비스 계정 만들기 (역할 부여 불필요, 그냥 생성)
3. 만든 서비스 계정 > 키 > 새 키 만들기 > JSON 다운로드
4. 다운받은 JSON 파일을 backend/gdrive_service_account.json 으로 저장 (.gitignore에 이미 포함됨)
5. 서비스 계정 상세 페이지에 있는 이메일(xxx@xxx.iam.gserviceaccount.com)을 복사해서,
   검색되길 원하는 Drive 파일/폴더를 "공유"할 때 뷰어(Viewer) 권한으로 추가
"""

import io
import os
import re
import time
from typing import Optional

from dotenv import load_dotenv
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials as UserCredentials
from types import SimpleNamespace
from googleapiclient.errors import HttpError
from connectors.document_archive import DocumentArchiveError
from connectors.document_download import DocumentDownloadError, DocumentTransportError, download_drive_file, download_native_sheet, download_drive_listing
from connectors.document_parser import DocumentParserBusyError, DocumentResourceError, extract_document, hwp_supported

load_dotenv()

# drive.readonly 하나로 Drive API뿐 아니라 Sheets API도 호출 가능하다 (Google이 문서화한
# Sheets API 허용 스코프 목록에 drive.readonly가 포함돼 있음) — 그래서 계정 연동(OAuth) 쪽
# 스코프는 그대로 두고 서비스 계정 쪽에서만 API를 추가로 켜면 된다.
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
DEFAULT_KEY_FILE = os.path.join(os.path.dirname(__file__), "..", "gdrive_service_account.json")

MIME_DOC = "application/vnd.google-apps.document"
MIME_SHEET = "application/vnd.google-apps.spreadsheet"
MIME_SLIDES = "application/vnd.google-apps.presentation"
MIME_PDF = "application/pdf"

_KIND_LABELS = {
    MIME_DOC: "doc",
    MIME_SHEET: "sheet",
    MIME_SLIDES: "slides",
    MIME_PDF: "pdf",
}
_EXTENSION_KIND_LABELS = {
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pptx": "pptx",
    ".hwpx": "hwpx",
}


def _get_drive_service():
    key_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", DEFAULT_KEY_FILE)
    if not os.path.exists(key_file):
        raise RuntimeError(
            "Google 서비스 계정 키 파일을 찾을 수 없습니다. "
            f"'{key_file}' 위치에 JSON 키 파일을 두거나 backend/.env의 GOOGLE_SERVICE_ACCOUNT_FILE로 경로를 지정하세요."
        )
    credentials = service_account.Credentials.from_service_account_file(key_file, scopes=SCOPES)
    return _transport_services(credentials)


def _transport_services(credentials):
    # Only credentials are needed: no discovery HTTP before the supervisor.
    service = SimpleNamespace(_http=SimpleNamespace(credentials=credentials, request=lambda: None))
    return service, service


def _build_services_for_user(access_token: str):
    credentials = UserCredentials(token=access_token)
    return _transport_services(credentials)


# 검색 대상이 될 이유가 없는 코드/빌드 산출물 확장자 — 실사용 중 사용자 Drive에 프로젝트
# 폴더(venv/node_modules/빌드 결과물 포함)가 통째로 들어있는 걸 발견함: 이걸 그대로
# 색인했더니 .pyc/.class 같은 파일 4900여 개가 실제 임베딩 비용을 태우며 쌓였다(본문 추출도
# 안 되니 파일명으로만 색인되는데, "main.py"처럼 흔한 이름은 검색에 아무 도움이 안 됨).
# 소스코드/설정/컴파일 산출물 모두 제외 — 문서(doc/sheet/pdf 등)로 보기 어려운 범주다.
_JUNK_EXTENSIONS = (
    # 컴파일/빌드 산출물, 바이너리
    ".pyc", ".pyo", ".pyd", ".class", ".exe", ".dll", ".so", ".dylib", ".o", ".obj",
    ".bin", ".a", ".lib", ".jar", ".whl", ".egg", ".egg-info", ".pdb", ".ilk", ".exp",
    ".wasm", ".node",
    # 소스 코드
    ".py", ".pyi", ".java", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rb", ".php", ".rs", ".swift", ".kt",
    ".scala", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".sql",
    # 패키지/의존성 트리의 설정·잠금·메타 파일
    ".lock", ".gradle", ".cmake", ".mk", ".toml", ".cfg", ".ini", ".conf",
    ".properties", ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore",
    ".typed", ".sample", ".pem", ".apache", ".bsd", ".mit", ".gpl", ".env",
)

# .git 폴더나 파이썬 venv의 .dist-info 폴더 내부 파일은 확장자가 없어서(HEAD, master, 40자리
# SHA-1 객체 파일명, RECORD/METADATA/WHEEL 등) 위 확장자 목록으로 못 거른다 — 실사용 중 실제로
# 800여 개가 .git 객체로, 이어서 또 다른 수백 개가 pip 패키지 메타데이터로 잡힌 걸 확인함.
# 이름 자체로 판별한다.
_DEPENDENCY_ARTIFACT_NAMES = {
    # .git 내부
    "head", "master", "index", "commit_editmsg", "merge_head", "orig_head",
    "fetch_head", "packed-refs", "description", "config",
    # pip .dist-info 메타데이터
    "record", "installer", "requested", "metadata", "wheel", "license",
    "authors", "changelog", "changes", "top_level.txt", "entry_points.txt",
}
_GIT_OBJECT_HASH_RE = re.compile(r"^[0-9a-f]{30,40}$")


def _looks_like_git_internal(name: str) -> bool:
    n = name.strip().lower()
    return n in _DEPENDENCY_ARTIFACT_NAMES or bool(_GIT_OBJECT_HASH_RE.match(n))


def _list_shared_files(drive_service) -> list[dict]:
    """서비스 계정(또는 이 사람 본인)에 공유된 파일을 폴더·코드빌드산출물만 빼고 전부
    가져온다 — 계정을 연동하면 그 안의 파일이 전부 검색 대상이 돼야 한다는 요구 때문에,
    예전처럼 지원 형식으로 목록 조회 자체를 제한하지는 않는다. 본문을 추출할 수 있는 형식
    (Docs/Sheets/Slides/PDF/docx/xlsx/pptx/hwpx/hwp)은 실제 내용을, 그 외(이미지/동영상/zip
    등)는 파일명만 색인한다 — 어느 쪽이든 _convert_files에서 결정된다."""
    files = download_drive_listing(drive_service)
    return [
        f for f in files
        if not (f.get("name") or "").lower().endswith(_JUNK_EXTENSIONS)
        and not _looks_like_git_internal(f.get("name") or "")
    ]


def _export_plain_text(drive_service, file_id: str) -> str:
    """Docs/Slides 둘 다 Drive의 text/plain 내보내기를 지원한다 (Slides는 슬라이드 안의
    텍스트 상자 내용을 순서대로 뽑아준다)."""
    content = download_drive_file(drive_service, file_id, export=True).getvalue()
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else str(content)
    # Google 내보내기가 앞에 BOM을 붙이고 줄바꿈을 \r\n으로 주는 것을 정리
    return text.lstrip("﻿").replace("\r\n", "\n")


def _export_sheet_text(sheets_service, file_id: str) -> str:
    return download_native_sheet(sheets_service, file_id)


def _download_binary(drive_service, file_id: str) -> io.BytesIO:
    return download_drive_file(drive_service, file_id)


def _extract_pdf_text(drive_service, file_id: str) -> str:
    return extract_document('pdf', _download_binary(drive_service, file_id))


def _extract_docx_text(drive_service, file_id: str) -> str:
    return extract_document('docx', _download_binary(drive_service, file_id))


def _extract_xlsx_text(drive_service, file_id: str) -> str:
    return extract_document('xlsx', _download_binary(drive_service, file_id))


def _extract_pptx_text(drive_service, file_id: str) -> str:
    return extract_document('pptx', _download_binary(drive_service, file_id))


def _extract_hwpx_text(drive_service, file_id: str) -> str:
    return extract_document('hwpx', _download_binary(drive_service, file_id))



def _extract_content(drive_service, sheets_service, f: dict) -> Optional[str]:
    """None을 반환하면 지원하지 않는 형식이라는 뜻으로, 호출 쪽에서 이 파일 자체를 건너뛴다
    (빈 문자열 ""은 "지원은 하지만 이 문서엔 텍스트가 없었다"는 뜻이라 구분한다)."""
    mime = f.get("mimeType")
    name = (f.get("name") or "").lower()

    if mime in (MIME_DOC, MIME_SLIDES):
        return _export_plain_text(drive_service, f["id"])
    if mime == MIME_SHEET:
        return _export_sheet_text(sheets_service, f["id"])
    if mime == MIME_PDF:
        return _extract_pdf_text(drive_service, f["id"])
    try:
        if name.endswith(".docx"):
            return _extract_docx_text(drive_service, f["id"])
        if name.endswith(".xlsx"):
            return _extract_xlsx_text(drive_service, f["id"])
        if name.endswith(".pptx"):
            return _extract_pptx_text(drive_service, f["id"])
        if name.endswith(".hwpx"):
            return _extract_hwpx_text(drive_service, f["id"])
        if name.endswith(".hwp") and hwp_supported():
            return extract_document('hwp', _download_binary(drive_service, f["id"]))
    except DocumentParserBusyError:
        raise  # Transient contention must retry next sync, not cache filename-only.
    except (DocumentArchiveError, DocumentResourceError, DocumentDownloadError):
        return None  # Keep filename indexing without parsing the rejected archive.
    return None


_HWP_BODY_MARK = "|hwp-body"


def _source_version(f: dict) -> str:
    """다음 동기화 때 다시 받을지 정하는 값. .hwp는 본문을 읽을 수 있게 된 뒤 한 번은 다시 받아야 한다 —
    수정 시각만 보면, 예전에 파일명으로만 색인된 문서가 고쳐지기 전까지 그대로 남는다."""
    modified_at = f.get("modifiedTime") or ""
    if modified_at and (f.get("name") or "").lower().endswith(".hwp") and hwp_supported():
        return modified_at + _HWP_BODY_MARK
    return modified_at


def _resolve_kind(f: dict) -> str:
    """태그용 종류 라벨. 본문 추출 가능 여부와는 별개다(그건 _extract_content가 판단) —
    모르는 형식이라도 라벨은 항상 뭔가 반환해서(mime 대분류나 확장자) 파일명 기반 색인이
    가능하게 한다."""
    mime = f.get("mimeType") or ""
    if mime in _KIND_LABELS:
        return _KIND_LABELS[mime]
    name = (f.get("name") or "").lower()
    for ext, kind in _EXTENSION_KIND_LABELS.items():
        if name.endswith(ext):
            return kind
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    if "." in name:
        return name.rsplit(".", 1)[-1]
    return "file"


def _convert_files(
    drive_service, sheets_service, files: list[dict], known: Optional[dict[str, str]] = None
) -> tuple[list[dict], set[str]]:
    """(새로 본문을 받아온 문서들, 원본에 현재 존재하는 전체 문서 id) 를 반환한다.

    known({id: 지난번 modifiedTime})을 주면 수정 시각이 그대로인 파일은 **본문을 아예 받지 않는다** —
    PDF/DOCX 원본을 15분마다 통째로 다시 내려받고 Sheets 할당량을 태우던 문제가 여기서 사라진다.
    전체 id 집합은 항상 반환해야 원본에서 삭제된 문서를 정리할 수 있다."""
    known = known or {}
    documents = []
    seen_ids = set()

    for f in files:
        kind = _resolve_kind(f)

        doc_id = f"gdrive-{f['id']}"
        seen_ids.add(doc_id)
        modified_at = f.get("modifiedTime") or ""
        source_version = _source_version(f)
        # 본문까지 읽어 둔 .hwp는 Node가 잠깐 없어져도 파일명만 남은 문서로 덮어쓰지 않는다.
        if modified_at and known.get(doc_id) in (source_version, modified_at + _HWP_BODY_MARK):
            continue  # 원본이 그대로 → 본문 재수집/재임베딩 불필요

        try:
            content = _extract_content(drive_service, sheets_service, f)
        except (DocumentParserBusyError, DocumentTransportError):
            continue  # Keep the old indexed version; retry this modified file next sync.
        except (DocumentResourceError, DocumentDownloadError):
            content = None  # Preserve filename when download/parser budgets reject input.
        except Exception as e:
            # HttpError뿐 아니라 손상된 PDF(pypdf), 잘린 hwpx(BadZipFile), XML 파싱 오류 등도
            # 여기서 잡아야 한다 — 예전엔 파일 하나 때문에 그 주기의 Drive 수집 전체가 날아갔다.
            print(f"'{f.get('name')}' 내보내기 실패, 건너뜁니다: {e}")
            continue
        if content is None:
            # 본문을 추출할 수 없는 형식(이미지/동영상/zip 등)이라도 색인 자체는
            # 한다 — 검색은 파일명으로만 되고, AI 요약은 내용이 없다는 걸 그대로 알려준다.
            content = "(미리보기를 지원하지 않는 파일 형식이라 본문 내용은 없습니다 — 파일명으로만 검색됩니다.)"

        owners = f.get("owners") or []
        author = owners[0]["displayName"] if owners else "알 수 없음"
        date = modified_at[:10] or "1970-01-01"

        documents.append({
            "id": doc_id,
            "title": f.get("name") or "제목 없음",
            "source": "gdrive",
            "author": author,
            "authorAvatar": author[:2],
            "date": date,
            "content": content if content.strip() else "(본문 없음)",
            "tags": ["gdrive", kind],
            "freshness": "fresh",
            "relevance": 1.0,
            "sourceUrl": f.get("webViewLink", ""),
            "sourceUpdatedAt": source_version,
        })
    return documents, seen_ids


def fetch_gdrive_documents() -> list[dict]:
    """서비스 계정에 공유된 모든 지원 파일을 공통 문서 포맷으로 변환해 반환한다 (관리자 일괄 적재용)."""
    drive_service, sheets_service = _get_drive_service()
    try:
        files = _list_shared_files(drive_service)
    except HttpError as e:
        raise RuntimeError(f"Google Drive API 호출 실패: {e}") from e
    documents, _ = _convert_files(drive_service, sheets_service, files)
    return documents


def fetch_gdrive_documents_for_user(
    access_token: str, known: Optional[dict[str, str]] = None
) -> tuple[list[dict], set[str]]:
    """계정 연동으로 받은 이 사람 본인의 Drive OAuth access token으로, 이 사람 소유이거나
    공유받은 지원 파일 전체를 가져온다. 서비스 계정에 파일을 일일이 공유해야 하는
    fetch_gdrive_documents()와 달리 별도 공유 작업이 필요 없다.

    known({id: 지난번 modifiedTime})을 주면 바뀐 파일만 본문을 받아온다."""
    drive_service, sheets_service = _build_services_for_user(access_token)
    try:
        files = _list_shared_files(drive_service)
    except HttpError as e:
        raise RuntimeError(f"Google Drive API 호출 실패: {e}") from e
    return _convert_files(drive_service, sheets_service, files, known)


if __name__ == "__main__":
    docs = fetch_gdrive_documents()
    print(f"공유된 Drive 파일 {len(docs)}개를 가져왔습니다.")
    for d in docs:
        print(f" - [{d['id']}] {d['title']} ({d['author']}, {d['date']})")
