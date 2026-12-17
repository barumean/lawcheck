#!/usr/bin/env python3
"""independent-list 의 행을 factors/*.json 과 대조한다 (check 소유, 읽기 전용).
각 행의 법령이 요인 표(법령 필드)에 있는지, 인허가 키워드가 요인의 인허가·걸리는_조건에 나오는지 본다.
출력: 행별 상태(법령없음 / 법령있음-인허가미확인 / 일치후보)와 일치 후보 id.
실행: python -X utf8 -I tests/screening/crosscheck.py [--json]
"""
import json, re, sys, glob
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib.util
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import norm  # noqa: E402
spec = importlib.util.spec_from_file_location("mil", Path(__file__).resolve().parent / "make_independent_list.py")
mil = importlib.util.module_from_spec(spec); spec.loader.exec_module(mil)

def load_factors():
    items = []
    for f in sorted(glob.glob(str(ROOT / "curated/screening/factors/*.json"))):
        d = json.load(open(f, encoding="utf8"))
        for i in d["항목"]:
            i["_파일"] = Path(f).name
            items.append(i)
    return items

STOP = set("허가 신고 승인 협의 인가 설치 심의 제출 확인 시 공사 사업 계획 및 의 에 이 등 안 행위 제한 구역 지정 해제 검토 평가".split())

def kw(s):
    toks = re.findall(r"[가-힣A-Za-z0-9]{2,}", s)
    return [t for t in toks if t not in STOP]

def main():
    items = load_factors()
    have = mil.laws_present()
    by_law = {}
    for i in items:
        by_law.setdefault(norm(i["법령"]), []).append(i)
    rows = []
    for cat, law, perm, why, kind in mil.L:
        status = []
        for name in [x.strip() for x in law.split(" / ") if x.strip()]:
            if "조례" in name:
                status.append((name, "조례(대상 외)", [])); continue
            nn = norm(name)
            cand = [i for k, v in by_law.items() if nn == k for i in v]
            kws = kw(perm)
            hit = []
            for i in cand:
                blob = i["인허가"] + i["걸리는_조건"] + i["원문"][:200]
                if any(t in blob for t in kws):
                    hit.append(i["id"])
            in_laws = any(norm(name) == norm(h) for h in have)
            status.append((name, "있음" if hit else ("법령만" if cand else ("미수록" if not in_laws else "빠짐")), hit[:4]))
        rows.append((cat, law, perm, status))
    if "--md" in sys.argv:
        # 행 단위 요약: 반영 / 일부 / 빠짐(laws 있음) / 못 넣음(laws 없음)
        def rowcls(st):
            js = [s_ for _, s_, _ in st]
            if all(j in ("있음", "조례(대상 외)") for j in js): return "반영"
            if any(j == "있음" for j in js): return "일부"
            if all(j == "미수록" for j in js): return "(b) laws 없음"
            if any(j == "미수록" for j in js) and not any(j in ("빠짐", "법령만") for j in js): return "(b) laws 없음"
            if any(j == "법령만" for j in js) and not any(j in ("빠짐", "미수록") for j in js): return "(a) 법령은 있으나 인허가 누락"
            return "(a) 빠진 것"
        import collections as C
        cc = C.Counter()
        for c, l, p, st in rows:
            k = rowcls(st); cc[k] += 1
            print(f"| {c[0]} | {l} | {p} | {k} | {', '.join(h[0] for _, _, h in st if h) or '-'} |")
        print(dict(cc)); return
    if "--json" in sys.argv:
        print(json.dumps([{"분류": c, "법령": l, "인허가": p, "상태": [{"법령": n, "판정": s, "후보": h} for n, s, h in st]} for c, l, p, st in rows], ensure_ascii=False, indent=1)); return
    import collections
    cnt = collections.Counter()
    for c, l, p, st in rows:
        for n, s, h in st: cnt[s] += 1
        print(f"[{c}] {l} | {p[:50]}")
        for n, s, h in st: print(f"    - {n}: {s} {h}")
    print(cnt)

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
