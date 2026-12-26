"""검색 키워드 보정 — 짧은 단어 검색과 문장 질문을 다르게 다루는지 확인한다."""

LONG_README = "이 작업은 저장하지 않게 하는 방법과 사용자의 설정을 바꾼 기록이다. 위치를 확인한다."


def test_short_query_still_scores_body_match(app_modules):
    main = app_modules[0]
    assert main._keyword_boost("XGBoost", "모델 기록", "XGBoost로 학습했다") == 0.5
    assert main._keyword_boost("xgboost 학습 결과", "모델 기록", "XGBoost 학습 결과를 적는다") == 0.5


def test_sentence_query_ignores_scattered_common_words_in_body(app_modules):
    main = app_modules[0]
    question = "사용자의 위치를 저장하지 않게 바꾼 작업"
    assert main._keyword_boost(question, "README.md", LONG_README) == 0.0


def test_sentence_query_still_scores_title_and_source_name(app_modules):
    main = app_modules[0]
    question = "golden 병원 시간순 정렬 문제"
    assert main._keyword_boost(question, "fix: 시간순 정렬 수정", "") == 0.4
    assert main._keyword_boost(question, "", "", "YunhuPark/golden-time") == 0.3


def test_pasted_sentence_found_verbatim_in_body_still_scores(app_modules):
    main = app_modules[0]
    message = "Failed to fetch: connection refused by host"
    assert main._keyword_boost(message, "장애 기록", f"화면에 '{message}' 가 떴다") == 0.5
    # 벡터 후보에 못 든 문서도 이 점수로 최소 관련도를 넘어 결과에 남는다
    assert 0.27 * 0.65 + 0.5 * 0.35 >= main.MIN_SEARCH_RELEVANCE
