#!/bin/sh
# 네트워크 없이 도는 시험 전부. 하나라도 실패하면 1. 사용: sh tests/properties/run_all.sh
fail=0
run() { echo "== $*"; "$@" || fail=1; }
run python -X utf8 -I scripts/screen.py --selfcheck
run python -X utf8 -I scripts/lawcheck.py --selfcheck
run python -X utf8 -I scripts/landuse_lookup.py --selftest
run python -X utf8 -I tests/check_curated.py
run python -X utf8 -I tests/score.py --selftest
run python -X utf8 -I tests/test_tools.py
tmp=$(mktemp -d)
run sh tests/screening/run_cases.sh inputs "$tmp/inputs"
run sh tests/screening/run_cases.sh inputs-full "$tmp/full"
run python -X utf8 -I tests/screening/run_simple.py --strict
run python -X utf8 -I tests/screening/run_s10.py --strict
run python -X utf8 -I tests/screening/run_s10.py s11 --strict
run python -X utf8 -I tests/screening/run_s12.py --strict
run python -X utf8 -I tests/screening/check_links.py
run python -X utf8 -I tests/screening/check_current.py
run python -X utf8 -I tests/screening/run_s14.py
run python -X utf8 -I tests/screening/run_s15a.py
run python -X utf8 -I tests/screening/run_s15b.py
run python -X utf8 -I tests/properties/boundary.py
run python -X utf8 -I tests/properties/screening_unknown.py
run python -X utf8 -I tests/properties/engine_unknown.py
rm -rf "$tmp"
exit $fail
