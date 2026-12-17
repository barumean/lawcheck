#!/usr/bin/env python3
"""S4 채점기 (check 소유). 실행기 결과(JSON) 가 cases/answers 의 '반드시_나와야_함' 을 담았는지 본다.
사용: python -X utf8 -I tests/screening/score_cases.py <결과 디렉터리>   (결과 디렉터리에 C01.json … 가 있어야 함)
결과 JSON 의 '항목' 목록만 센다('제외' 목록·설명 문구는 세지 않음).
판정: 법령이 있으면 통과, 조문까지 맞으면 '조문일치' 표시. 법령이 없으면 빠짐(FAIL).
"""
import json, sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent

def collect(result):
    """결과의 '항목'(실제 결과 목록)만 센다. '제외'(규모 미달)·설명 문구의 법령 이름은 세지 않는다."""
    laws = {}
    for it in result.get("항목", []):
        laws.setdefault(norm(it["법령"]), []).append(it.get("조문", ""))
    return laws

def has_article(jo_list, want):
    """법률 조문만 비교(시행령·시행규칙·별표 인용 부분은 제외)."""
    rx = re.compile(re.escape(re.sub(r"\s", "", want)) + r"(?!의\d|\d)")
    for jo in jo_list:
        for seg in str(jo).split(","):
            seg = re.sub(r"\s", "", seg)
            if not re.search(r"시행령|시행규칙|별표", seg) and rx.search(seg):
                return True
    return False

def main():
    if len(sys.argv) < 2: raise SystemExit(__doc__)
    rd = Path(sys.argv[1])
    tot = ok = art = 0; fails = []; mism = []
    for af in sorted((HERE / "cases" / "answers").glob("C*.json")):
        a = json.loads(af.read_text(encoding="utf8"))
        rf = rd / af.name
        if not rf.exists():
            print(a["id"], "결과 파일 없음"); fails += [(a["id"], "결과없음")]; continue
        laws = collect(json.loads(rf.read_text(encoding="utf8")))
        for r in a["반드시_나와야_함"]:
            tot += 1
            jos = laws.get(norm(r["법령"]))
            if jos is None:
                fails.append((a["id"], r["법령"] + " " + r["조문"])); continue
            ok += 1
            if has_article(jos, r["조문"]): art += 1
            else: mism.append((a["id"], r["법령"] + " " + r["조문"], " / ".join(sorted(set(jos)))[:120]))
    print(f"반드시 {tot}건 중 법령 포함 {ok}건 (조문까지 일치 {art}건). 빠짐 {tot-ok}건")
    for f in fails: print("  빠짐:", *f)
    for c, want, got in mism: print(f"  조문 불일치: {c} 요구 {want} | 결과 {got}")
    return 0 if ok == tot else 1
if __name__ == "__main__":
    sys.exit(main())
