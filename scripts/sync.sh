#!/usr/bin/env bash
# legalize-kr 최신본으로 laws/를 갱신하고, 인덱스 재생성과 인용 검증까지 실행한다.
#
# 사용법: scripts/sync.sh [legalize-kr 클론 경로]
#   경로를 주지 않으면 최근 3년 이력만 임시 폴더에 받아 쓰고 지운다 (약 30MB, 1분 이내).
#   경로를 주면 그 클론의 HEAD를 읽는다. 브랜치나 작업 폴더는 바꾸지 않는다.
#
# 종료 코드: 0 정상 / 1 원본에 없는 법령이나 깨진 인용이 있음 (갱신 자체는 끝난 상태) / 2 실행하지 못함
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

if [ $# -ge 1 ]; then
  SRC="$1"
  git -C "$SRC" rev-parse --verify --quiet HEAD:kr > /dev/null 2>&1 || { echo "legalize-kr 클론이 아님: $SRC" >&2; exit 2; }
else
  SRC="$(mktemp -d)"
  trap 'rm -rf "$SRC"' EXIT
  git clone --quiet --no-checkout --filter=blob:none --single-branch --branch main \
    --shallow-since="3 years ago" https://github.com/legalize-kr/legalize-kr.git "$SRC" || exit 2
fi

rc=0
python3 "$ROOT/scripts/sync_laws.py" "$SRC" || rc=$?
[ $rc -le 1 ] || exit 2   # 목록 오류 등으로 laws/를 갱신하지 못함
python3 "$ROOT/scripts/build_index.py"
python3 "$ROOT/scripts/build_consolidation_graph.py"
python3 "$ROOT/scripts/verify_citations.py" || rc=1
exit $rc
