#!/usr/bin/env python3
"""data/laws.json 의 시행일자를 기준일과 비교해 curated/screening/law-status.json 을 만든다.

수록 md 는 공포된 최신 판본이라 시행일이 아직 오지 않은 것이 있다. 그런 법령은 '시행 예정 판본'이며
지금 적용되는 조문과 다를 수 있다. 키는 법령 제목(법률·시행령·시행규칙 각각).
사용: python -X utf8 scripts/build_law_status.py [--date YYYY-MM-DD]   (기준일 기본값: 실행 당일)
동기화(sync) 뒤와 기준일이 바뀔 때 다시 실행한다. 표준 라이브러리만.
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAWS = ROOT / "data" / "laws.json"
OUT = ROOT / "curated" / "screening" / "law-status.json"
# 판본의 시행일자는 지났지만 더 늦게 시행되는 개정이 본문에 이미 반영된 파일: 제목 → 그 개정의 시행일
PREAPPLIED = {
    "산림자원의 조성 및 관리에 관한 법률": "2027-05-13",   # 법률 제21621호: 제9조 삭제 등(임도법 분리)
}


def build(laws, base):
    """(law-status dict, 시행일자를 읽지 못한 제목 목록)"""
    res, unknown = {}, []
    for law in laws:
        for f in law["파일"].values():
            name = f.get("제목")
            try:
                eff = date.fromisoformat(f.get("시행일자", ""))
            except ValueError:
                unknown.append(name)
                continue
            later = PREAPPLIED.get(name)
            if later and date.fromisoformat(later) > base:
                eff = date.fromisoformat(later)
            res[name] = {"시행일": eff.isoformat(), "시행예정": eff > base}
    return {"기준일": base.isoformat(), "법령": dict(sorted(res.items()))}, unknown


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", type=date.fromisoformat, default=date.today(), help="기준일 YYYY-MM-DD")
    a = ap.parse_args()
    out, unknown = build(json.loads(LAWS.read_text(encoding="utf-8")), a.date)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    n = sum(v["시행예정"] for v in out["법령"].values())
    print(f"{OUT.relative_to(ROOT)}: 기준일 {out['기준일']}, 파일 {len(out['법령'])}건 중 시행 예정 {n}건, 시행일자 없음 {len(unknown)}건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
