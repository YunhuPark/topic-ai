#!/usr/bin/env bash
# 구형 한글(.hwp) 본문 검색 켜기 (선택). 사용: bash ~/topic-ai/deploy/oracle/install-hwp.sh
# 설치하지 않으면 .hwp는 지금처럼 파일명으로만 검색된다.
set -euo pipefail
app="${1:-$HOME/topic-ai}"

if ! node -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 13) ? 0 : 1)' 2>/dev/null; then
  echo "Node 22.13 이상이 필요합니다. 먼저 설치하세요 (deploy/oracle/SETUP.md의 '구형 한글(.hwp) 본문 검색')."
  exit 1
fi
cd "$app/backend/hwp"
npm ci --omit=optional --ignore-scripts --no-audit --no-fund --loglevel=error
node convert.mjs < ../tests/fixtures/sample.hwp | grep -q '숙박비' || { echo "설치했지만 시험 문서를 읽지 못했습니다."; exit 1; }
echo ".hwp 본문 추출 준비 완료. 다음 Drive 동기화 때 기존 .hwp도 한 번 다시 읽습니다."
