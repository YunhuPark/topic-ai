"""Notion 워크스페이스에서 이 통합(Integration)에 공유된 페이지와 데이터베이스를 읽어와
Topic Thread AI의 공통 문서 포맷(dict)으로 변환한다. 쓰기 작업은 하지 않는다.

페이지 본문에서는 표(table)와 이미지 캡션도 읽는다(2026-09-22 추가) — 그 외 임베드/북마크/
파일 블록은 아직 범위 밖. 데이터베이스는 "안의 행(페이지)"뿐 아니라 "컨테이너 자체"(이름/
설명/컬럼 구성)도 문서 하나로 만든다 — 예전엔 데이터베이스 이름으로 검색해도 안 걸렸다.

사전 준비 (사용자가 Notion에서 직접 해야 하는 것):
1. https://www.notion.so/my-integrations 에서 Internal Integration 생성 후 토큰 발급
2. backend/.env 의 NOTION_TOKEN 에 그 토큰 입력
3. 인덱싱하고 싶은 Notion 페이지/데이터베이스를 열어 우측 상단 '연결 추가'에서
   방금 만든 통합을 공유(Share) — 공유하지 않은 페이지는 API에 보이지 않는다.
"""

import os
import time
from typing import Optional

import requests
from dotenv import load_dotenv
from connectors.provider_http import request as provider_request

load_dotenv()

NOTION_API_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

# rich_text를 가진 블록 타입만 텍스트로 뽑는다. 표/이미지/파일 등은 건너뛴다.
_TEXT_BLOCK_TYPES = {
    "paragraph", "heading_1", "heading_2", "heading_3",
    "bulleted_list_item", "numbered_list_item", "to_do",
    "toggle", "quote", "callout", "code",
}

_user_name_cache: dict[str, str] = {}


def _headers(token: Optional[str] = None) -> dict:
    """token을 명시하면 그 토큰(계정 연동으로 받은 사용자 본인 OAuth access token)을 쓰고,
    없으면 관리자가 .env에 미리 넣어둔 정적 NOTION_TOKEN(Internal Integration)을 쓴다."""
    token = token or os.getenv("NOTION_TOKEN")
    if not token or token == "your_notion_token_here":
        raise RuntimeError(
            "NOTION_TOKEN이 설정되지 않았습니다. backend/.env 에 Notion Integration 토큰을 입력하세요."
        )
    return {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def _request(method: str, path: str, headers: dict, **kwargs) -> dict:
    """Notion API 요청 공통 래퍼. 429(rate limit)면 Retry-After만큼 기다렸다 재시도."""
    url = f"{NOTION_API_BASE}{path}"
    for attempt in range(3):
        resp = provider_request(method, url, trusted_base=NOTION_API_BASE, headers=headers, timeout=30, **kwargs)
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", "1"))
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()
    return {}


def _list_shared_pages(headers: dict) -> list[dict]:
    """이 토큰이 접근 가능한 모든 페이지를 가져온다 (검색어 없이 search하면 전체 목록).
    정적 Internal Integration 토큰이면 관리자가 미리 공유해둔 페이지 전체, 사용자 본인
    OAuth 토큰이면 동의 화면에서 그 사람이 직접 고른 페이지 전체가 나온다."""
    pages = []
    start_cursor: Optional[str] = None
    while True:
        body = {
            "filter": {"property": "object", "value": "page"},
            "page_size": 100,
        }
        if start_cursor:
            body["start_cursor"] = start_cursor
        data = _request("POST", "/search", headers, json=body)
        pages.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        start_cursor = data.get("next_cursor")
    return pages


def _list_shared_databases(headers: dict) -> list[dict]:
    """이 통합에 공유된 데이터베이스 "컨테이너" 자체를 가져온다. 데이터베이스 안의 개별
    행(페이지)은 _list_shared_pages가 이미 잡으므로(Notion search가 행도 object="page"로
    돌려줌), 여기서는 데이터베이스라는 상위 개념 자체를 검색 대상에 넣는다."""
    databases = []
    start_cursor: Optional[str] = None
    while True:
        body = {
            "filter": {"property": "object", "value": "database"},
            "page_size": 100,
        }
        if start_cursor:
            body["start_cursor"] = start_cursor
        data = _request("POST", "/search", headers, json=body)
        databases.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        start_cursor = data.get("next_cursor")
    return databases


def _resolve_user_name(user_id: Optional[str], headers: dict) -> str:
    if not user_id:
        return "알 수 없음"
    if user_id in _user_name_cache:
        return _user_name_cache[user_id]
    try:
        data = _request("GET", f"/users/{user_id}", headers)
        name = data.get("name") or "알 수 없음"
    except requests.HTTPError:
        name = "알 수 없음"
    _user_name_cache[user_id] = name
    return name


def _extract_page_title(page: dict) -> str:
    for prop in page.get("properties", {}).values():
        if prop.get("type") == "title":
            title_parts = prop.get("title", [])
            text = "".join(t.get("plain_text", "") for t in title_parts)
            return text.strip() or "제목 없음"
    return "제목 없음"


def _rich_text_to_plain(rich_text: list[dict]) -> str:
    return "".join(t.get("plain_text", "") for t in rich_text)


def _property_value_to_text(prop: dict) -> Optional[str]:
    """데이터베이스 행(페이지)의 속성값 하나를 사람이 읽을 텍스트로 바꾼다. title은 이미
    문서 제목으로 따로 쓰이므로 호출부에서 건너뛴다. 실사용에서 흔한 타입 위주로만 다루고,
    relation/formula/rollup처럼 값을 읽으려면 추가 API 호출이 필요한 타입은 범위 밖 —
    지원하지 않는 타입은 조용히 None을 반환해 건너뛴다."""
    ptype = prop.get("type")
    if ptype == "rich_text":
        return _rich_text_to_plain(prop.get("rich_text", [])) or None
    if ptype == "number":
        value = prop.get("number")
        return str(value) if value is not None else None
    if ptype in ("select", "status"):
        value = prop.get(ptype)
        return value.get("name") if value else None
    if ptype == "multi_select":
        names = [v.get("name", "") for v in prop.get("multi_select", [])]
        return ", ".join(n for n in names if n) or None
    if ptype == "date":
        value = prop.get("date")
        if not value:
            return None
        start = value.get("start", "")
        end = value.get("end")
        return f"{start} ~ {end}" if end else start
    if ptype == "checkbox":
        return "예" if prop.get("checkbox") else "아니오"
    if ptype == "url":
        return prop.get("url") or None
    if ptype == "email":
        return prop.get("email") or None
    if ptype == "phone_number":
        return prop.get("phone_number") or None
    if ptype == "people":
        names = [p.get("name", "") for p in prop.get("people", [])]
        return ", ".join(n for n in names if n) or None
    if ptype == "files":
        names = [f.get("name", "") for f in prop.get("files", [])]
        return ", ".join(n for n in names if n) or None
    return None


def _extract_property_lines(page: dict) -> list[str]:
    """title을 제외한 나머지 속성들을 "컬럼명: 값" 줄 목록으로 만든다 — 표(데이터베이스) 행의
    실제 컬럼 값이 검색 본문에 들어가게 하는 부분. 예전엔 데이터베이스 컨테이너 문서에 컬럼
    "이름"만 색인되고, 각 행 문서에는 제목(title 속성)과 페이지 본문만 들어가서, "4주차"
    같은 다른 컬럼 값으로는 검색해도 전혀 안 걸렸다."""
    lines = []
    for name, prop in page.get("properties", {}).items():
        if prop.get("type") == "title":
            continue
        text = _property_value_to_text(prop)
        if text:
            lines.append(f"{name}: {text}")
    return lines


def _extract_database_title(db: dict) -> str:
    """페이지와 달리 데이터베이스는 title이 properties 안이 아니라 최상위에 바로 있다."""
    text = _rich_text_to_plain(db.get("title", []))
    return text.strip() or "제목 없음"


def _block_to_text(block: dict) -> str:
    block_type = block.get("type")

    # 표 안의 행(table_row)은 rich_text가 아니라 cells(열별 rich_text 배열)라 별도 처리—
    # 이게 없으면 표 내용이 통째로 안 읽혔다.
    if block_type == "table_row":
        cells = block.get("table_row", {}).get("cells", [])
        return "\t".join(_rich_text_to_plain(cell) for cell in cells)

    # 이미지 자체 내용은 못 읽지만(OCR 범위 밖 — gdrive_connector와 동일한 결정), 캡션이
    # 있으면 그것만이라도 색인해서 최소한 캡션 텍스트로는 검색되게 한다.
    if block_type == "image":
        caption = _rich_text_to_plain(block.get("image", {}).get("caption", []))
        return f"[이미지: {caption}]" if caption else ""

    if block_type not in _TEXT_BLOCK_TYPES:
        return ""
    payload = block.get(block_type, {})
    text = _rich_text_to_plain(payload.get("rich_text", []))
    if block_type == "to_do":
        checked = "[x]" if payload.get("checked") else "[ ]"
        return f"{checked} {text}"
    if block_type in ("bulleted_list_item", "numbered_list_item"):
        return f"- {text}"
    return text


def _fetch_block_children_text(block_id: str, headers: dict, depth: int = 0, max_depth: int = 6) -> list[str]:
    """블록 하위 자식들을 재귀적으로 순회하며 텍스트 라인 목록을 만든다."""
    if depth > max_depth:
        return []
    lines: list[str] = []
    start_cursor: Optional[str] = None
    while True:
        params = {"page_size": 100}
        if start_cursor:
            params["start_cursor"] = start_cursor
        data = _request("GET", f"/blocks/{block_id}/children", headers, params=params)
        for block in data.get("results", []):
            text = _block_to_text(block)
            if text:
                lines.append(text)
            if block.get("has_children"):
                lines.extend(_fetch_block_children_text(block["id"], headers, depth + 1, max_depth))
        if not data.get("has_more"):
            break
        start_cursor = data.get("next_cursor")
    return lines


def database_document_id(database_id: str) -> str:
    return f"notion-db-{database_id}"


def _database_to_document(db: dict, headers: dict) -> dict:
    title = _extract_database_title(db)
    description = _rich_text_to_plain(db.get("description", []))
    # 컬럼(속성) 이름도 본문에 넣어서, "이 데이터베이스에 어떤 필드가 있는지"로도 검색되게
    # 한다 — 예: "상태", "담당자", "마감일" 같은 컬럼 이름.
    property_names = ", ".join(db.get("properties", {}).keys())
    content = "\n\n".join(
        part for part in (description, f"속성: {property_names}" if property_names else "") if part
    ) or "(설명 없음)"
    author = _resolve_user_name((db.get("created_by") or {}).get("id"), headers)
    date = (db.get("created_time") or "")[:10]
    last_edited = db.get("last_edited_time") or ""

    return {
        "id": database_document_id(db["id"]),
        "title": f"{title} (데이터베이스)",
        "source": "notion",
        "author": author,
        "authorAvatar": author[:2],
        "date": date or "1970-01-01",
        "content": content,
        "tags": ["notion", "database"],
        "freshness": "fresh",
        "relevance": 1.0,
        "sourceUrl": db.get("url", ""),
        "sourceUpdatedAt": last_edited,
    }


def _fetch_documents(
    headers: dict, known: Optional[dict[str, str]] = None
) -> tuple[list[dict], set[str]]:
    """(본문을 새로 가져온 문서들, 원본에 현재 존재하는 전체 문서 id).

    known({id: 지난번 last_edited_time})을 주면 수정되지 않은 페이지는 블록 순회를 통째로
    건너뛴다 — 페이지 하나당 블록 조회가 여러 번 나가므로 여기가 Notion 쪽 비용의 대부분이다."""
    known = known or {}
    documents = []
    seen_ids = set()

    # 데이터베이스 컨테이너 자체 — 안의 행(페이지)과 별개로, 이름/설명/컬럼 구성으로
    # 검색되게 한다. 실패해도 이미 seen_ids에 넣어뒀으니 일시적 오류로 삭제되지 않는다.
    for db in _list_shared_databases(headers):
        db_doc_id = database_document_id(db["id"])
        seen_ids.add(db_doc_id)
        db_last_edited = db.get("last_edited_time") or ""
        if db_last_edited and known.get(db_doc_id) == db_last_edited:
            continue
        try:
            documents.append(_database_to_document(db, headers))
        except Exception as e:
            print(f"Notion 데이터베이스 '{db.get('id')}' 처리 실패, 건너뜁니다: {e}")

    for page in _list_shared_pages(headers):
        page_id = page["id"]
        doc_id = f"notion-{page_id}"
        seen_ids.add(doc_id)

        last_edited = page.get("last_edited_time") or ""
        if last_edited and known.get(doc_id) == last_edited:
            continue

        try:
            title = _extract_page_title(page)
            author = _resolve_user_name((page.get("created_by") or {}).get("id"), headers)
            date = (page.get("created_time") or "")[:10]
            # 데이터베이스 행(페이지)이면 title 외 컬럼 값들도 같이 넣는다 — 그래야 "4주차"
            # 같은 select/date 등 컬럼 값으로도 검색된다. 일반 페이지는 properties가
            # title 하나뿐이라 property_lines가 그냥 빈 리스트가 된다.
            property_lines = _extract_property_lines(page)
            content_lines = _fetch_block_children_text(page_id, headers)
        except Exception as e:
            # 페이지 하나가 실패해도 나머지는 계속 수집한다. 이 페이지는 이미 seen_ids에
            # 들어가 있으므로(위에서 추가) 일시적 실패로 기존 문서가 삭제되지는 않는다.
            print(f"Notion 페이지 '{page_id}' 수집 실패, 이번 주기에는 건너뜁니다: {e}")
            continue
        all_lines = property_lines + content_lines
        content = "\n".join(all_lines) if all_lines else "(본문 없음)"

        documents.append({
            "id": doc_id,
            "title": title,
            "source": "notion",
            "author": author,
            "authorAvatar": author[:2],
            "date": date or "1970-01-01",
            "content": content,
            "tags": ["notion"],
            "freshness": "fresh",
            "relevance": 1.0,
            "sourceUrl": page.get("url", ""),
            "sourceUpdatedAt": last_edited,
        })
    return documents, seen_ids


def fetch_notion_documents() -> list[dict]:
    """공유된 모든 Notion 페이지를 Topic Thread AI 공통 문서 포맷으로 변환해 반환한다."""
    documents, _ = _fetch_documents(_headers())
    return documents


def fetch_notion_documents_for_user(
    access_token: str, known: Optional[dict[str, str]] = None
) -> tuple[list[dict], set[str]]:
    """계정 연동으로 받은 이 사람 본인의 OAuth access token으로, 동의 화면에서 그 사람이
    직접 고른 페이지 전체를 가져온다."""
    return _fetch_documents(_headers(access_token), known)


if __name__ == "__main__":
    docs = fetch_notion_documents()
    print(f"공유된 Notion 페이지 {len(docs)}개를 가져왔습니다.")
    for d in docs:
        print(f" - [{d['id']}] {d['title']} ({d['author']}, {d['date']})")
