"""검색 평가용 문서 모음 만들기 — 공개 저장소만, 앱의 GitHub 커넥터가 만드는 형식 그대로.

저장소 개요(설명+README), Issue/PR(본문), 마크다운 파일을 모은다. `gh` 로그인이 필요하다.
결과(corpus.jsonl.gz)를 저장소에 같이 넣어 두므로, 평가만 다시 돌릴 때는 실행할 필요가 없다.
"""
import gzip
import json
import re
import subprocess
import sys
from pathlib import Path

OWNER = "YunhuPark"
# 이 앱 저장소(topic-ai)는 뺀다 — 문서 안에 검색 예시와 평가 질문이 적혀 있어 결과가 오염된다.
REPOS = [
    "Gift-Genie", "Medi-Matrix", "Medical-Content-Optimizer", "algo-pipeline", "algo-site",
    "amore-marketing-agent", "devorch", "golden-time", "portfolio", "shorts-studio",
    "smart-travel-calc", "tactile-ui", "youth-policy-recommender", "yt-growth-coach",
]
# 앱이 요약/표시에 저장하는 상한보다 넉넉하다. 초대형 문서 하나가 파일 크기를 다 차지하지 않게만 자른다.
MAX_CHARS = 40_000
HERE = Path(__file__).parent
# 커밋 서명 줄의 메일 주소는 검색과 무관한 개인정보라 저장하지 않는다.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def gh(path, *args):
    return subprocess.run(["gh", "api", path, *args], capture_output=True, check=True).stdout


def file_text(full, path, sha):
    """앱 커넥터(_fetch_blob_text)와 같은 규칙 — UTF-8로 못 읽는 파일은 이름으로만 색인한다."""
    raw = gh(f"repos/{full}/git/blobs/{sha}", "-H", "Accept: application/vnd.github.raw+json")
    try:
        if b"\x00" not in raw[:8000]:
            return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    return f"(미리보기를 지원하지 않는 파일이라 본문 내용은 없습니다 — 파일명으로만 검색됩니다: {path})"


def gh_pages(path):
    items = []
    page = 1
    while True:
        batch = json.loads(gh(f"{path}&per_page=100&page={page}"))
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def document(doc_id, title, content, tags):
    return {"id": doc_id, "title": title, "source": "github",
            "content": EMAIL.sub("(메일)", content.replace("\r\n", "\n"))[:MAX_CHARS], "tags": tags}


def main():
    docs = []
    for repo in REPOS:
        full = f"{OWNER}/{repo}"
        meta = json.loads(gh(f"repos/{full}"))
        if meta["private"]:
            sys.exit(f"{full}: 비공개 저장소는 넣지 않는다")
        readme = gh(f"repos/{full}/readme", "-H", "Accept: application/vnd.github.raw+json").decode()
        content = "\n\n".join(p for p in (meta.get("description") or "", readme) if p)
        docs.append(document(f"github-{full}#readme", f"{full} — 저장소 개요", content, ["github", full, "repo"]))
        for issue in gh_pages(f"repos/{full}/issues?state=all"):
            kind = "pr" if "pull_request" in issue else "issue"
            author = issue["user"]["login"]
            stamp = issue["created_at"][:16].replace("T", " ")
            body = f"**{author}** ({stamp}): {issue.get('body') or '(본문 없음)'}"
            docs.append(document(f"github-{full}#{issue['number']}",
                                 f"{full}#{issue['number']} — {issue['title']}", body, ["github", full, kind]))
        tree = json.loads(gh(f"repos/{full}/git/trees/{meta['default_branch']}?recursive=1"))["tree"]
        for item in tree:
            path = item["path"]
            if item["type"] != "blob" or not path.lower().endswith(".md"):
                continue
            docs.append(document(f"github-{full}::{path}", f"{full} — {path}",
                                 file_text(full, path, item["sha"]), ["github", full, "file"]))
        print(full, len(docs))
    docs.sort(key=lambda d: d["id"])
    with open(HERE / "corpus.jsonl.gz", "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as f:
        for d in docs:
            f.write((json.dumps(d, ensure_ascii=False) + "\n").encode())


if __name__ == "__main__":
    main()
