#!/usr/bin/env bash
# legalize-kr 저장소를 받아 data/law-list.tsv 법령의 현행본(laws/)과 시행 예정본(laws-pending/)을
# 만들고(scripts/build_current.py) 인덱스·그래프·상태·lawcode 를 다시 만든다.
# 마지막에 시행일 판정과 정리본의 인용 조문을 확인해 고칠 곳을 알려준다. 원본 커밋과 기준일은 data/sync-meta.json.
# legalize-kr 파일을 laws/ 로 그대로 복사하지 않는다(시행 전 개정이 섞여 있다).
#
# 사용법: scripts/sync.sh [legalize-kr 클론 경로]
#   경로를 주지 않으면 .cache/legalize-kr 를 이력 포함(파일 내용은 필요할 때)으로 clone/fetch 한다.
#   클론에서는 git 이력만 읽는다. 클론의 브랜치와 작업 파일은 건드리지 않는다.
set -euo pipefail
export TZ=KST-9   # 시행 여부는 한국 날짜로 따진다

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${1:-$ROOT/.cache/legalize-kr}"
REPO_URL="https://github.com/legalize-kr/legalize-kr.git"

if [ ! -d "$SRC/.git" ]; then
  mkdir -p "$(dirname "$SRC")"
  git clone --filter=blob:none --no-checkout "$REPO_URL" "$SRC"
else
  if [ "$(git -C "$SRC" rev-parse --is-shallow-repository)" = "true" ]; then
    git -C "$SRC" fetch --unshallow --filter=blob:none origin
  fi
  git -C "$SRC" fetch origin "+main:refs/remotes/origin/main"   # legalize-kr는 force-push가 있을 수 있다
fi

PY="$(command -v python3 || command -v python)"   # Windows에는 python3가 없는 경우가 있다
failed=0
"$PY" -X utf8 "$ROOT/scripts/build_current.py" --src "$SRC" || failed=1
"$PY" -X utf8 "$ROOT/scripts/build_index.py"
"$PY" -X utf8 "$ROOT/scripts/build_consolidation_graph.py"
"$PY" -X utf8 "$ROOT/scripts/build_law_status.py"
"$PY" -X utf8 "$ROOT/scripts/build_lawcode.py"
"$PY" -X utf8 "$ROOT/tests/screening/check_current.py" | grep -v "^  수동 확인" || failed=1
"$PY" -X utf8 "$ROOT/scripts/verify_citations.py" || failed=1
[ "$failed" -eq 0 ] && echo "동기화 완료" || { echo "동기화는 했지만 확인할 것이 있음 — 위 로그 참고" >&2; exit 1; }
