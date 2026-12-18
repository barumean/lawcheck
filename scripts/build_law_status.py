#!/usr/bin/env python3
"""data/laws.json 의 시행일자를 기준일과 비교해 curated/screening/law-status.json 을 만든다.

laws/ 는 기준일 현행 판본, laws-pending/ 은 공포됐으나 미시행 판본(같은 폴더 구조)이다.
"시행일"·"시행예정" 은 laws/ 파일, "개정예정" 은 laws-pending/ 에 판본이 있는 법령의 다음 시행일이다.
개정 시행일 목록은 laws-pending/dates.json (경로 → 시행일들). laws/ 에 현행본을 두지 못한 법령은 "현행본": "없음".
키는 법령 제목(법률·시행령·시행규칙 각각).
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
PENDING = ROOT / "laws-pending" / "dates.json"


def build(laws, base, pending=None):
    """(law-status dict, 시행일자를 읽지 못한 제목 목록)"""
    res, unknown, pending = {}, [], pending or {}
    for law in laws:
        for kind, f in law["파일"].items():
            name = f.get("제목")
            try:
                eff = date.fromisoformat(f.get("시행일자", ""))
            except ValueError:
                unknown.append(name)
                continue
            row = {"시행일": eff.isoformat(), "시행예정": eff > base}
            days = pending.get(f"{law['디렉토리']}/{kind}.md", [])
            later = [d for d in days if date.fromisoformat(d) > base]
            if later:
                row["개정예정"] = min(later)
            if eff > base:
                row["현행본"] = "없음"
            old = res.get(name)   # 같은 제목의 파일이 둘(전파법·정보통신공사업법 시행규칙): 시행일이 늦은 판본
            if not old or row["시행일"] > old["시행일"]:
                res[name] = row
    return {"기준일": base.isoformat(), "법령": dict(sorted(res.items()))}, unknown


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--date", type=date.fromisoformat, default=date.today(), help="기준일 YYYY-MM-DD")
    a = ap.parse_args()
    pending = json.loads(PENDING.read_text(encoding="utf-8")) if PENDING.exists() else {}
    out, unknown = build(json.loads(LAWS.read_text(encoding="utf-8")), a.date, pending)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    n = sum(v["시행예정"] for v in out["법령"].values())
    m = sum("개정예정" in v for v in out["법령"].values())
    print(f"{OUT.relative_to(ROOT)}: 기준일 {out['기준일']}, 파일 {len(out['법령'])}건 중 현행본 없음 {n}건, 개정 예정 {m}건, 시행일자 없음 {len(unknown)}건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
