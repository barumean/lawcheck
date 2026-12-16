#!/usr/bin/env python3
"""S4 채점기 (check 소유). 실행기 결과(JSON) 가 cases/answers 의 '반드시_나와야_함' 을 담았는지 본다.
사용: python -X utf8 -I tests/screening/score_cases.py <결과 디렉터리>   (결과 디렉터리에 C01.json … 가 있어야 함)
결과 JSON 의 구조는 몰라도 된다: 안에 나오는 모든 '법령' 값과 '조문' 값을 재귀적으로 모은다.
판정: 법령이 있으면 통과, 조문까지 맞으면 '조문일치' 표시. 법령이 없으면 빠짐(FAIL).
"""
import json, sys, re
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent

def norm(s): return re.sub(r"[\s·ㆍ・「」,()]", "", s)

def collect(o, laws, arts, cur=None):
    if isinstance(o, dict):
        law = o.get("법령") if isinstance(o.get("법령"), str) else cur
        if isinstance(o.get("법령"), str): laws.add(norm(o["법령"]))
        for k, v in o.items():
            if k in ("조문", "근거조문") and isinstance(v, str) and law: arts.add((norm(law), re.sub(r"\s", "", v)))
            collect(v, laws, arts, law)
    elif isinstance(o, list):
        for v in o: collect(v, laws, arts, cur)
    elif isinstance(o, str) and "법령" not in o:
        pass

def main():
    if len(sys.argv) < 2: raise SystemExit(__doc__)
    rd = Path(sys.argv[1])
    tot = ok = art = 0; fails = []
    for af in sorted((HERE / "cases" / "answers").glob("C*.json")):
        a = json.loads(af.read_text(encoding="utf8"))
        rf = rd / af.name
        if not rf.exists():
            print(a["id"], "결과 파일 없음"); fails += [(a["id"], "결과없음")]; continue
        laws, arts = set(), set()
        collect(json.loads(rf.read_text(encoding="utf8")), laws, arts)
        for r in a["반드시_나와야_함"]:
            tot += 1
            nl = norm(r["법령"])
            hit = any(nl == x or nl in x or x in nl for x in laws)
            ah = hit and any((nl == l or nl in l or l in nl) and r["조문"] in t for l, t in arts)
            ok += hit; art += ah
            if not hit: fails.append((a["id"], r["법령"] + " " + r["조문"]))
    print(f"반드시 {tot}건 중 법령 포함 {ok}건 (조문까지 일치 {art}건). 빠짐 {tot-ok}건")
    for f in fails: print("  빠짐:", *f)
    return 0 if ok == tot else 1
if __name__ == "__main__":
    sys.exit(main())
