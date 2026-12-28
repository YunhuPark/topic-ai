#!/usr/bin/env bash
# 구형 한글(.hwp) 본문 검색 켜기. 자동 업데이트(update.sh)가 부르며, 직접 실행해도 된다.
#   bash ~/topic-ai/deploy/oracle/install-hwp.sh
# backend/hwp 폴더 안에만 설치한다(sudo 필요 없음, 서버를 다시 켜지 않아도 됨). 실패하면 이전 상태 그대로 둔다.
set -euo pipefail
app="${1:-$HOME/topic-ai}"
hwp="$app/backend/hwp"
new="$hwp/.new"

free_mb=$(df -Pm "$hwp" | awk 'NR == 2 { print $4 }')
if [ "$free_mb" -lt 1000 ]; then echo "디스크 여유가 ${free_mb}MB라 설치하지 않습니다 (1000MB 필요)."; exit 1; fi

trap 'rm -rf "$new"' EXIT
rm -rf "$new"
mkdir "$new"
"$app/backend/venv/bin/pip" install -q --no-deps --require-hashes --target "$new/.node" -r "$hwp/node-requirements.txt"
node="$new/.node/nodejs_wheel/bin/node"
cp "$hwp"/package.json "$hwp"/package-lock.json "$hwp"/*.mjs "$new/"
(cd "$new" && "$node" .node/nodejs_wheel/lib/node_modules/npm/bin/npm-cli.js ci --omit=optional --ignore-scripts --no-audit --no-fund --loglevel=error)

# 새로 설치한 것으로 시험 문서를 읽은 뒤에만 바꿔 넣는다
"$node" "$new/convert.mjs" < "$app/backend/tests/fixtures/sample.hwp" | grep -q '숙박비' || { echo "설치했지만 시험 문서를 읽지 못했습니다."; exit 1; }
rm -rf "$hwp/node_modules" "$hwp/.node"
mv "$new/.node" "$hwp/.node"
mv "$new/node_modules" "$hwp/node_modules"  # 앱은 이 폴더가 생기면 .hwp를 읽기 시작한다
cat "$hwp/package-lock.json" "$hwp/node-requirements.txt" | sha256sum > "$hwp/.installed"
echo ".hwp 본문 추출 준비 완료. 다음 Drive 동기화 때 기존 .hwp도 한 번 다시 읽습니다."
