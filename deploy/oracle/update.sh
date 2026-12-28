#!/usr/bin/env bash
# 새 코드를 받아 반영한다. 데이터(~/data)와 .env 는 건드리지 않는다.
#   bash update.sh          지금 바로 업데이트하고, 자동 업데이트(30분마다)도 켠다
#   bash update.sh --auto   타이머가 부른다. main 에 새 코드가 있고 GitHub 검사가 모두 통과했을 때만 반영
# 새 버전이 켜지지 않으면 직전 버전으로 되돌리고, 같은 버전은 자동으로 다시 시도하지 않는다.
set -euo pipefail

main() {
  local app="${APP_DIR:-$HOME/topic-ai}" repo="YunhuPark/topic-ai" auto="${1:-}"
  local skip="$app/.git/auto-update-failed" health="${HEALTH_URL:-http://127.0.0.1:8000/}"
  exec 9>"$app/.git/auto-update.lock"
  flock -n 9 || { echo "다른 업데이트가 진행 중입니다."; exit 0; }

  git -C "$app" fetch -q origin main
  local old new
  old=$(git -C "$app" rev-parse HEAD)
  new=$(git -C "$app" rev-parse origin/main)

  if [ "$auto" = "--auto" ]; then
    [ "$old" != "$new" ] || { ensure_hwp "$app"; exit 0; }
    if [ "$(cat "$skip" 2>/dev/null || true)" = "$new" ]; then exit 0; fi
    checks_passed "$repo" "$new" || { echo "GitHub 검사가 아직 통과하지 않아 기다립니다: ${new:0:7}"; exit 0; }
  fi

  git -C "$app" merge -q --ff-only "$new"
  echo "업데이트: ${old:0:7} → ${new:0:7}"
  if ! install_packages "$app"; then
    git -C "$app" reset -q --keep "$old"
    echo "패키지를 설치하지 못해 멈췄습니다. 서버는 ${old:0:7} 그대로 돌고 있습니다."
    exit 1
  fi
  if restart "$health"; then
    rm -f "$skip"
    [ "$auto" = "--auto" ] || enable_timer "$app"
    ensure_hwp "$app"
    echo "완료: 새 버전이 켜졌습니다."
    return
  fi

  echo "$new" > "$skip"
  if [ "$old" = "$new" ]; then echo "실패: 서버가 켜지지 않습니다. journalctl -u topic-thread 를 확인하세요."; exit 1; fi
  echo "새 버전이 켜지지 않아 ${old:0:7} 로 되돌립니다."
  git -C "$app" reset -q --keep "$old"
  install_packages "$app" || true
  if restart "$health"; then echo "되돌렸습니다. 로그: journalctl -u topic-thread"; else echo "되돌린 버전도 켜지지 않습니다. journalctl -u topic-thread 를 확인하세요."; fi
  exit 1
}

install_packages() { "$1/backend/venv/bin/pip" install -q -r "$1/backend/requirements.txt"; }

# 구형 .hwp 본문 추출을 설치하거나 새 버전에 맞춘다. 실패해도 .hwp가 파일명으로만 검색될 뿐이라
# 서버는 그대로 두고, 같은 버전은 다시 시도하지 않는다. 끄기: touch ~/topic-ai/.git/hwp-off
ensure_hwp() {
  local hwp="$1/backend/hwp" failed="$1/.git/hwp-install-failed" want
  [ ! -e "$1/.git/hwp-off" ] || return 0
  want=$(cat "$hwp/package-lock.json" "$hwp/node-requirements.txt" | sha256sum)
  [ "$(cat "$hwp/.installed" 2>/dev/null || true)" != "$want" ] || return 0
  [ "$(cat "$failed" 2>/dev/null || true)" != "$want" ] || return 0
  if bash "$1/deploy/oracle/install-hwp.sh" "$1"; then rm -f "$failed"; else
    echo "$want" > "$failed"
    echo "주의: .hwp 본문 추출을 설치하지 못했습니다. 서버는 그대로 돌고 있습니다."
  fi
}

# 다시 켠 뒤, 최대 2분 동안 응답을 기다린다
restart() {
  sudo systemctl restart topic-thread || return 1
  for _ in $(seq 1 "${HEALTH_TRIES:-40}"); do
    sleep "${HEALTH_WAIT:-3}"
    if curl -fsS -m 5 -o /dev/null "$1" 2>/dev/null; then return 0; fi
  done
  return 1
}

# main 의 해당 커밋에 걸린 GitHub 검사가 하나 이상 있고, 모두 끝나 실패가 없는지 확인
checks_passed() {
  curl -fsS -m 20 "https://api.github.com/repos/$1/commits/$2/check-runs?per_page=100" | python3 -c '
import json, sys
runs = json.load(sys.stdin)["check_runs"]
sys.exit(0 if runs and all(r["conclusion"] in ("success", "skipped", "neutral") for r in runs) else 1)'
}

enable_timer() {
  local unit
  for unit in topic-thread-update.service topic-thread-update.timer; do
    sed -e "s#__USER__#$(id -un)#g" -e "s#__APP_DIR__#$1#g" "$1/deploy/oracle/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
  done
  sudo systemctl daemon-reload
  sudo systemctl enable -q --now topic-thread-update.timer
  echo "자동 업데이트를 켰습니다 (30분마다 확인)."
}

# 실행 도중 git 이 이 파일을 바꿔도 안전하도록, 전부 읽은 뒤에 시작한다
main "$@"; exit
