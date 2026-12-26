"""평가 질문과 정답. 검색을 한 번도 돌려 보기 전에 적고 고정했다 — 결과를 보고 고치지 않는다.

정답은 "이 문서가 나오면 찾던 것을 찾은 것"인 문서를 전부 적는다. 저장소 이름은 줄여 쓴다.
"""
import json
from pathlib import Path

OWNER = "github-YunhuPark/"


def readme(repo):
    return [f"{repo}#readme", f"{repo}::README.md"]


QUESTIONS = [
    # 이름 — 프로젝트 이름의 일부나 한국어 이름만 넣는 짧은 검색
    ("이름", "tactile", readme("tactile-ui")),
    ("이름", "여행더치", readme("smart-travel-calc")),
    ("이름", "medi matrix", readme("Medi-Matrix")),
    ("이름", "devorch", readme("devorch")),
    ("이름", "shorts", readme("shorts-studio")),
    ("이름", "gift genie", readme("Gift-Genie")),
    ("이름", "청년정책", readme("youth-policy-recommender")),
    ("이름", "algo site", readme("algo-site")),
    ("이름", "yt-growth", readme("yt-growth-coach")),
    ("이름", "amore", readme("amore-marketing-agent")),
    ("이름", "골든타임", readme("golden-time")),
    ("이름", "포트폴리오", readme("portfolio")),
    # 제목 — 찾는 문서 제목에 있는 단어
    ("제목", "geofencing", ["golden-time#93"]),
    ("제목", "CORS", ["smart-travel-calc#17"]),
    ("제목", "react-router", ["golden-time#116"]),
    ("제목", "NPY", ["Medi-Matrix#44", "Medi-Matrix#45", "Medi-Matrix::backend/docs/npy-header-budget.md"]),
    ("제목", "gooey", ["tactile-ui#1", "tactile-ui#2"]),
    ("제목", "google oauth setup", ["golden-time::docs/GOOGLE_OAUTH_SETUP.md"]),
    ("제목", "emergency qr", ["golden-time::docs/EMERGENCY_QR_SETUP.md"]),
    ("제목", "dogfood", ["devorch::docs/DOGFOOD_LOG.md", "devorch::docs/DOGFOOD_PLAN.md"]),
    ("제목", "telemetry", ["golden-time#26", "golden-time#45"]),
    ("제목", "rebinding", ["yt-growth-coach#10"]),
    ("제목", "interview", ["devorch::docs/INTERVIEW_GUIDE.md", "devorch::docs/INTERVIEW_REHEARSAL.md"]),
    ("제목", "source maps", ["golden-time#40"]),
    # 본문 — 제목에는 없고 본문에만 있는 단어
    ("본문", "Remotion", ["shorts-studio::docs/open-source-decisions.md"]),
    ("본문", "온통청년", readme("youth-policy-recommender")),
    ("본문", "ChromaDB", ["amore-marketing-agent#3"]),
    ("본문", "Haversine", ["golden-time#84"]),
    ("본문", "하버사인", ["golden-time#93"]),
    ("본문", "XGBoost", ["Medi-Matrix#14", "Medi-Matrix::docs/AI_CHAMPIONSHIP_2026_SUBMISSION.md"]),
    ("본문", "Catbox", ["algo-pipeline#5", "algo-pipeline::docs/runbooks/instagram-auth-setup.md",
                      "algo-pipeline::docs/runbooks/staged-rollout.md"]),
    ("본문", "Upstash", ["Gift-Genie::docs/PAID_AI.md", "golden-time#106",
                       "golden-time::docs/PRODUCTION_CHECKLIST.md", "smart-travel-calc::docs/PAID_AI.md"]),
    ("본문", "change blindness", ["tactile-ui#3", "tactile-ui::packages/skills/MOBILE_ANTI_SLOP.md",
                                "tactile-ui::packages/skills/react-native/MOBILE_ANTI_SLOP.md"]),
    ("본문", "서울시청", ["golden-time#123", "golden-time#124", "golden-time#125", "golden-time#129",
                       "golden-time#90", "golden-time#92"]),
    # 문장 — 제목 단어를 그대로 쓰지 않고 뜻으로 묻는 질문. 단어 일치 보정이 도움을 못 주거나 방해할 수 있다.
    ("문장", "위치 권한 창에 답하지 않으면 로딩이 계속되던 문제", ["golden-time#123"]),
    ("문장", "빈 병상이 없는 응급실이 맨 위에 나오던 문제", ["golden-time#126"]),
    ("문장", "무료 서버가 잠들어 있어서 첫 실행이 실패하던 문제", ["Medi-Matrix#60", "Medi-Matrix#61"]),
    ("문장", "사용자의 정확한 위치를 브라우저에 저장하지 않게 바꾼 작업", ["golden-time#44", "golden-time#50"]),
    ("문장", "네트워크가 잠깐 끊겼을 때 다시 시도하지 않던 버그", ["algo-pipeline#16"]),
    ("문장", "AI가 만든 글을 화면에 넣을 때 스크립트가 실행되는 걸 막은 작업", ["amore-marketing-agent#3"]),
    ("문장", "로그인 코드 없이 누구나 AI 추천을 쓸 수 있게 공개한 작업", ["Gift-Genie#13", "Gift-Genie::docs/PAID_AI.md"]),
    ("문장", "AI 호출 비용이 하루 한도를 넘지 않게 막는 방법",
     ["Gift-Genie#1", "Gift-Genie::docs/PAID_AI.md", "smart-travel-calc#2", "smart-travel-calc::docs/PAID_AI.md"]),
    ("문장", "회원가입할 때 비밀번호를 몇 글자 이상으로 해야 하나", ["Medi-Matrix#37", "golden-time#108"]),
    ("문장", "3D가 안 되는 기기에서는 캐릭터 대신 무엇을 보여 주나", ["portfolio#32"]),
    ("문장", "스토어에서 받은 앱이 오프라인이라고 잘못 표시되던 원인", ["smart-travel-calc#17"]),
    ("문장", "일부 지역 병원 조회가 실패했을 때 사용자에게 알려 주는 방법",
     ["golden-time#76", "golden-time#77", "golden-time#91", "golden-time#98"]),
    ("문장", "사람이 승인하지 않았는데 SNS에 글이 올라갈 수 있던 경로를 막은 작업", ["algo-pipeline#12"]),
    ("문장", "AI 리뷰가 실제 결함을 몇 개나 찾아냈는지",
     readme("devorch") + ["devorch::docs/CASE_STUDY.md", "devorch::docs/EVAL_DESIGN.md"]),
    ("문장", "좁은 화면에서 왼쪽 메뉴 글자가 겹쳐 보이던 문제", ["Medi-Matrix#58"]),
    ("문장", "지도 서버 응답이 늦어서 자동 테스트가 가끔 실패하던 문제", ["golden-time#127"]),
    ("문장", "자기소개에서 졸업 관련 문구를 뺀 작업", ["portfolio#30"]),
    ("문장", "유튜브 키가 오류 메시지에 드러나지 않게 막은 작업",
     ["yt-growth-coach#12", "yt-growth-coach::docs/SECURITY_GOOGLE_TRANSPORT.md"]),
    # 없음 — 모아 둔 문서 어디에도 답이 없는 검색. 아무것도 안 나와야 맞다.
    ("없음", "김치찌개 레시피", []),
    ("없음", "asdfqwer123", []),
    ("없음", "회사 연차 신청 방법", []),
    ("없음", "축구 경기 결과", []),
    ("없음", "부산 아파트 전세 시세", []),
    ("없음", "plugh xyzzy", []),
]

if __name__ == "__main__":
    rows = [{"type": t, "q": q, "gold": [OWNER + g for g in gold]} for t, q, gold in QUESTIONS]
    Path(__file__).with_name("questions.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(rows))
