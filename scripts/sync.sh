#!/usr/bin/env bash
# legalize-kr 저장소를 받아 data/law-list.tsv 법령의 현행본(laws/)과 시행 예정본(laws-pending/)을
# 만들고(scripts/build_current.py) 인덱스·그래프·상태·lawcode 를 다시 만든다.
# legalize-kr 파일을 laws/ 로 그대로 복사하지 않는다(시행 전 개정이 섞여 있다).
#
# 사용법: scripts/sync.sh [legalize-kr 클론 경로]
#   경로를 주지 않으면 .cache/legalize-kr 를 이력 포함(파일 내용은 필요할 때)으로 clone/fetch 한다.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${1:-$ROOT/.cache/legalize-kr}"
REPO_URL="https://github.com/legalize-kr/legalize-kr.git"

if [ ! -d "$SRC/.git" ]; then
  mkdir -p "$(dirname "$SRC")"
  git clone --filter=blob:none "$REPO_URL" "$SRC"
else
  # legalize-kr는 force-push가 있을 수 있어 fetch + hard reset으로 동기화한다
  if [ "$(git -C "$SRC" rev-parse --is-shallow-repository)" = "true" ]; then
    git -C "$SRC" fetch --unshallow --filter=blob:none origin
  fi
  git -C "$SRC" fetch origin main
  git -C "$SRC" reset --hard origin/main
fi

PY="$(command -v python3 || command -v python)"   # Windows에는 python3가 없는 경우가 있다
missing=0
"$PY" -X utf8 "$ROOT/scripts/build_current.py" --src "$SRC" || missing=1
"$PY" -X utf8 "$ROOT/scripts/build_index.py"
"$PY" -X utf8 "$ROOT/scripts/build_consolidation_graph.py"
"$PY" -X utf8 "$ROOT/scripts/build_law_status.py"
"$PY" -X utf8 "$ROOT/scripts/build_lawcode.py"
[ "$missing" -eq 0 ] && echo "동기화 완료" || { echo "일부 법령 누락 — 위 로그 확인" >&2; exit 1; }
