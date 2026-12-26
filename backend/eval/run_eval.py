"""검색 순위 평가 — 벡터 유사도만 쓸 때(전)와 지금 검색(후)을 같은 문서·질문으로 비교한다.

앱의 search_documents()를 그대로 부른다. 로그인·권한 확인·AI 요약만 건너뛰고, 문서 분할과 저장,
후보 뽑기, 점수 계산, 기준값은 실제 코드다. "전"은 키워드 보정과 제목·본문 일치 구제만 끈 상태다.

    python eval/run_eval.py --embedding openai              # 서비스와 같은 모델 (OPENAI_API_KEY 필요)
    python eval/run_eval.py --embedding BAAI/bge-m3         # 키 없이 돌릴 수 있는 공개 모델
    python eval/run_eval.py --embedding selftest            # 채점 프로그램 점검용. 이 숫자는 성능이 아니다
"""
import argparse
import gzip
import json
import os
import random
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
TYPES = ["이름", "제목", "본문", "문장"]
MODES = ["전", "후"]
SETS = ["첫", "새"]


class SentenceTransformerEmbeddings:
    def __init__(self, name):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(name)

    def embed_documents(self, texts):
        return self.model.encode(texts, normalize_embeddings=True, batch_size=8).tolist()

    def embed_query(self, text):
        return self.embed_documents([text])[0]


class SelfTestEmbeddings:
    """글자 조각을 세는 간단한 벡터. 모델을 못 받는 곳에서 채점 흐름만 확인한다."""

    def __init__(self, corpus):
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import Normalizer
        self.model = make_pipeline(
            TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True, max_features=60000),
            TruncatedSVD(256, random_state=0), Normalizer())
        self.model.fit([d["title"] + " " + d["content"] for d in corpus])

    def embed_documents(self, texts):
        # 아는 글자 조각이 하나도 없으면 0 벡터가 되므로, 저장소가 거부하지 않게 아주 작은 값을 둔다.
        return (self.model.transform(texts) + 1e-9).tolist()

    def embed_query(self, text):
        return self.embed_documents([text])[0]


def load_app(workdir, vectors=None):
    os.environ.update({"JWT_SECRET": "eval-only-" * 8, "GOOGLE_OAUTH_CLIENT_ID": "eval",
                       "GOOGLE_OAUTH_CLIENT_SECRET": "eval", "DB_PATH": str(workdir / "eval.db"),
                       "CHROMA_PERSIST_DIR": str(vectors or workdir / "vectors"), "LLM_BACKEND": "openai"})
    os.environ.setdefault("OPENAI_API_KEY", "not-used")
    import main
    import rag_pipeline
    # 검색과 무관한 부분: 로그인, 하루 한도, 원본 서비스 권한 확인, AI 요약
    main.auth.get_current_user = lambda _authorization: {"id": 1}
    main._require_team_access = lambda *_a: None
    main._check_daily_llm_quota = lambda *_a: None
    main._resolve_permissions = lambda _uid, resources, _tokens: {r: main.ACCESS_ALLOWED for r in resources}
    main.db.get_linked_access_token = lambda *_a: None
    main.db.record_search = lambda *_a: None
    main.db.get_people = lambda *_a, **_k: []
    main.db.get_workspace_authors = lambda *_a, **_k: []
    rag_pipeline.generate_ai_summary = lambda *_a, **_k: None
    return main, rag_pipeline


def search(main, query, mode):
    originals = main._keyword_boost, main._title_match_candidates
    if mode == "전":
        main._keyword_boost = lambda *_a, **_k: 0.0
        main._title_match_candidates = lambda *_a, **_k: []
    try:
        return [d.id for d in main.search_documents(q=query, team_id=None, authorization="eval").documents]
    finally:
        main._keyword_boost, main._title_match_candidates = originals


def top_chunks(main, rag, chunk_ids, query):
    """벡터 후보와 관련도. 모델 없이도 다른 점수 방식을 비교해 볼 수 있게 남긴다(--pools)."""
    return [[chunk_ids[d.metadata["id"]], round(1 - score / 2, 5)]
            for d, score in rag.get_vectorstore().similarity_search_with_score(query, k=main.SEARCH_CANDIDATE_POOL)]


def rank_of(found, gold):
    return next((i for i, doc_id in enumerate(found, 1) if doc_id in gold), None)


def summarize(rows, mode):
    ranks = [r[mode]["rank"] for r in rows]
    n = len(ranks)
    return {"n": n,
            "hit1": sum(r == 1 for r in ranks),
            "hit4": sum(r is not None and r <= 4 for r in ranks),
            "hit12": sum(r is not None for r in ranks),
            "mrr": round(sum(1 / r for r in ranks if r) / n, 3)}


def paired_interval(rows, value, rounds=10000):
    """질문을 다시 뽑아 본 '후 - 전' 차이의 95% 구간. 질문이 적어 생기는 흔들림을 보여 준다."""
    rng = random.Random(0)
    diffs = [value(r["후"]["rank"]) - value(r["전"]["rank"]) for r in rows]
    means = sorted(sum(rng.choices(diffs, k=len(diffs))) / len(diffs) for _ in range(rounds))
    return [round(means[int(rounds * p)], 3) for p in (0.025, 0.975)]


def score(rows):
    answerable = [r for r in rows if r["gold"]]
    unanswerable = [r for r in rows if not r["gold"]]
    return {
        "overall": {m: summarize(answerable, m) for m in MODES},
        "byType": {t: {m: summarize([r for r in answerable if r["type"] == t], m) for m in MODES} for t in TYPES},
        "interval95": {
            "hit1": paired_interval(answerable, lambda r: r == 1),
            "hit4": paired_interval(answerable, lambda r: r is not None and r <= 4),
            "mrr": paired_interval(answerable, lambda r: 1 / r if r else 0)},
        "improved": sum((r["후"]["rank"] or 99) < (r["전"]["rank"] or 99) for r in answerable),
        "worsened": sum((r["후"]["rank"] or 99) > (r["전"]["rank"] or 99) for r in answerable),
        "emptyWhenNoAnswer": {m: sum(not r[m]["found"] for r in unanswerable) for m in MODES},
        "noAnswerQuestions": len(unanswerable)}


def report(name, s):
    print(f"\n### {name} 질문 묶음 — 답이 있는 질문 {s['overall']['전']['n']}개\n")
    print("| 질문 종류 | 1위 전 → 후 | 4위 안 전 → 후 | 12위 안 전 → 후 | MRR 전 → 후 |\n|---|---|---|---|---|")
    for label, x in [("전체", s["overall"]), *s["byType"].items()]:
        a, b = x["전"], x["후"]
        cells = [f"{a[k]} → {b[k]} / {a['n']}" for k in ("hit1", "hit4", "hit12")]
        print(f"| {label} | " + " | ".join(cells) + f" | {a['mrr']} → {b['mrr']} |")
    print(f"\n순위가 좋아진 질문 {s['improved']}개, 나빠진 질문 {s['worsened']}개")
    print("후 - 전 95% 구간:", s["interval95"])
    print(f"답이 없는 질문 {s['noAnswerQuestions']}개 중 빈 결과: 전 {s['emptyWhenNoAnswer']['전']}개, "
          f"후 {s['emptyWhenNoAnswer']['후']}개")


def main_cli():
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedding", required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--vectors", type=Path, help="임베딩을 남겨 두고 다음 실행에서 다시 쓸 폴더")
    parser.add_argument("--pools", type=Path, help="질문별 벡터 후보를 저장할 파일")
    args = parser.parse_args()
    corpus = [json.loads(line) for line in gzip.open(HERE / "corpus.jsonl.gz", "rt", encoding="utf-8")]
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory() as tmp:
        main, rag = load_app(Path(tmp), args.vectors)
        if args.embedding == "selftest":
            rag.embeddings = SelfTestEmbeddings(corpus)
        elif args.embedding != "openai":
            rag.embeddings = SentenceTransformerEmbeddings(args.embedding)
        rag.ingest_documents([{**d, "author": "eval", "date": "2026-12-26"} for d in corpus], synced_by_user_id=1)
        chunk_ids = {c: i for i, c in enumerate(rag.get_vectorstore().get(include=[])["ids"])}
        chunks = len(chunk_ids)
        if args.pools:
            pools = [top_chunks(main, rag, chunk_ids, item["q"]) for item in questions]
            args.pools.write_text(json.dumps(pools), encoding="utf-8")
        rows = []
        for item in questions:
            row = dict(item)
            for mode in MODES:
                found = search(main, item["q"], mode)
                row[mode] = {"rank": rank_of(found, item["gold"]), "found": found}
            rows.append(row)

    result = {"embedding": rag.EMBEDDING_MODEL if args.embedding == "openai" else args.embedding,
              "documents": len(corpus), "chunks": chunks,
              "sets": {name: score([r for r in rows if r["set"] == name]) for name in SETS}, "rows": rows}
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"\n임베딩 {result['embedding']} · 문서 {len(corpus)}개({chunks}조각)")
    if args.embedding == "selftest":
        print("※ 채점 프로그램 점검용 숫자입니다. 검색 성능이 아닙니다.")
    for name in SETS:
        report(name, result["sets"][name])


if __name__ == "__main__":
    main_cli()
