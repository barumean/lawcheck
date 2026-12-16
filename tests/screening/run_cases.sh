#!/bin/sh
# 사용: sh tests/screening/run_cases.sh <입력폴더 inputs|inputs-full> <출력폴더>
# 각 사례를 scripts/screen.py 로 돌려 <출력>/Cxx.json 으로 복사한 뒤 score_cases.py 로 채점한다.
in="tests/screening/cases/$1"; out="$2"; mkdir -p "$out"
for f in "$in"/C*.json; do
  b=$(basename "$f" .json)
  python -X utf8 -I scripts/screen.py "$f" --out "$out" --format json >/dev/null 2>&1
  [ -f "$out/$b.screen.json" ] && cp "$out/$b.screen.json" "$out/$b.json"
done
python -X utf8 -I tests/screening/score_cases.py "$out"
