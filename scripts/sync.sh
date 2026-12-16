#!/usr/bin/env bash
# legalize-kr 저장소에서 data/law-list.tsv에 등재된 법령을 다시 받아와 laws/를 갱신하고
# 인덱스(data/laws.json, data/consolidations.json)를 재생성한다.
#
# 사용법: scripts/sync.sh [legalize-kr 클론 경로]
#   경로를 주지 않으면 .cache/legalize-kr에 shallow clone/pull 한다.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="${1:-$ROOT/.cache/legalize-kr}"
REPO_URL="https://github.com/legalize-kr/legalize-kr.git"

if [ ! -d "$SRC/.git" ]; then
  mkdir -p "$(dirname "$SRC")"
  git clone --depth 1 "$REPO_URL" "$SRC"
else
  # legalize-kr는 force-push가 있을 수 있어 fetch + hard reset으로 동기화한다
  git -C "$SRC" fetch --depth 1 origin main
  git -C "$SRC" reset --hard origin/main
fi

missing=0
while IFS=$'\t' read -r _cat name; do
  name="${name%$'\r'}"   # CRLF 체크아웃 방어: \r이 붙으면 기존 폴더를 전부 지우게 된다
  [ -z "$name" ] && continue
  if [ -d "$SRC/kr/$name" ]; then
    mkdir -p "$ROOT/laws/$name"
    rm -f "$ROOT/laws/$name"/*.md
    cp "$SRC/kr/$name"/*.md "$ROOT/laws/$name/"
  else
    echo "누락: $name (legalize-kr에 디렉토리 없음)" >&2
    missing=1
  fi
done < "$ROOT/data/law-list.tsv"

# 목록에서 빠진 법령 디렉토리는 정리한다
for d in "$ROOT"/laws/*/; do
  name="$(basename "$d")"
  if ! tr -d '\r' < "$ROOT/data/law-list.tsv" | grep -q $'\t'"$name"'$'; then
    echo "목록에 없어 삭제: laws/$name" >&2
    rm -rf "$d"
  fi
done

PY="$(command -v python3 || command -v python)"   # Windows에는 python3가 없는 경우가 있다
"$PY" "$ROOT/scripts/build_index.py"
"$PY" "$ROOT/scripts/build_consolidation_graph.py"
"$PY" "$ROOT/scripts/build_lawcode.py"
[ "$missing" -eq 0 ] && echo "동기화 완료" || { echo "일부 법령 누락 — 위 로그 확인" >&2; exit 1; }
