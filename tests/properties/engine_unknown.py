#!/usr/bin/env python3
"""속성 시험 (check 소유): 판정 엔진(lawcheck.py)에 주는 카드의 한 칸을 null(모름)로 바꿔도
(단, 사업유형이 null 이면 주된 인허가·의제는 정할 수 없으므로 확인_필요에 '사업유형'이 밝혀지면 위반이 아니다)
  - 주된·별도 인허가, 의제, 기타 평가의 이름이 결과에서 사라지면 안 되고(확인_필요에 이름이 남으면 허용)
  - 영향평가 판정이 대상·확인 필요 → 비대상 으로 바뀌면 안 된다.
대상: tests/scenarios/cards/*.json (입력 카드만; 정답은 읽지 않는다). 사용: python -X utf8 -I tests/properties/engine_unknown.py [-v]
"""
import copy, json, sys, collections
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import ROOT, norm, script  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
L = script("lawcheck")
SKIP = {"id", "기준일", "메모", "세부유형_메모"}

def names(r):
    out = {("주된", m["명칭"]) for m in r["주된_인허가"]} | {("별도", s["인허가"]) for s in r["별도_인허가"]}
    out |= {("의제", h["인허가"]) for d in r["의제"] for h in d["호"]}
    out |= {("기타평가", o["평가"]) for o in r["영향평가"]["기타"]}
    return out

def verdicts(r):
    return {k: r["영향평가"][k]["판정"] for k in ("환경영향평가", "소규모환경영향평가", "재해영향평가")}

def variants(card):
    for k, v in card.items():
        if k in SKIP or v is None: continue
        c = copy.deepcopy(card); c[k] = None; yield k, c
        if isinstance(v, dict):
            for k2, v2 in v.items():
                if k2 in SKIP or v2 is None: continue
                c = copy.deepcopy(card); c[k][k2] = None; yield f"{k}.{k2}", c

def main():
    viol = []; n = 0; D = L.Data(); inevitable = 0
    for f in sorted((ROOT / "tests" / "scenarios" / "cards").glob("*.json")):
        card = json.loads(f.read_text(encoding="utf8"))
        base = L.run(copy.deepcopy(card), D); bn, bv = names(base), verdicts(base)
        for key, c in variants(card):
            n += 1
            try:
                r = L.run(c, D)
            except Exception as e:
                viol.append((f.stem, key, "예외", type(e).__name__)); continue
            confirm = norm(" ".join(f"{x.get('항목','')} {x.get('사유','')}" for x in r["확인_필요"]))
            for kind, nm in sorted(bn - names(r)):
                if key == "사업유형" and kind in ("주된", "의제") and any(x.get("항목") == "사업유형" for x in r["확인_필요"]):
                    inevitable += 1; continue  # 주된 인허가를 정할 수 없다고 결과에 밝힌 경우
                if norm(nm) not in confirm: viol.append((f.stem, key, kind + " 사라짐", nm))
            for k, v in verdicts(r).items():
                if bv[k] != "비대상" and v == "비대상" and not (k == "소규모환경영향평가" and verdicts(r)["환경영향평가"] == "대상"):
                    viol.append((f.stem, key, "비대상 단정", f"{k}: {bv[k]} → 비대상"))
    by = collections.Counter(x[2] for x in viol)
    print(f"변형 {n}회: 위반 {len(viol)}건 {dict(by)}")
    if inevitable: print(f"  참고: 사업유형=null 로 주된 인허가·의제 {inevitable}건을 정하지 못함(결과에 '사업유형' 확인 필요로 표시됨, 위반 아님)")
    for (kind, key), c in collections.Counter((x[2], x[1]) for x in viol).most_common(15):
        ex = next(x for x in viol if (x[2], x[1]) == (kind, key))
        print(f"  {c:>3}건: {key}=null → {kind} (예: {ex[0]} {ex[3][:50]})")
    if "-v" in sys.argv:
        for x in viol: print("   ", *x)
    return 1 if viol else 0

if __name__ == "__main__":
    sys.exit(main())
