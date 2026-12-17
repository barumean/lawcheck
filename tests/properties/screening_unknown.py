#!/usr/bin/env python3
"""속성 시험 (check 소유): 입력 한 칸을 '모름'(선택 칸) 또는 미입력(숫자·글 칸)으로 바꿔도 결과 (법령, 조문)이 사라지면 안 된다.
사라지는 방향만 위반(늘어나거나 '해당→검토 필요'는 허용). '제외' 목록으로 옮겨 간 것도 사라진 것으로 센다.
대상: cases/inputs-full·inputs(C*), 간단 사례(S*·T*, 입지 가정 포함). 정답 파일은 읽지 않는다. 사용: python -X utf8 -I tests/properties/screening_unknown.py [-v] [--strict]
--strict: 아래 보정 없이 그대로 비교(굴착깊이·매립면적 등 규모 값에서 추론한 행위가 사라지는 것까지 셈).
"""
import copy, json, sys, collections
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import script  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import boundary as Bd  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
S = script("screen"); E = script("estimate")
CASES = Path(__file__).resolve().parents[1] / "screening" / "cases"
FORM = {x["키"]: x for x in json.loads(Path(S.FORM).read_text(encoding="utf-8"))["항목"]}
MERGED = json.loads(Path(S.MERGED).read_text(encoding="utf-8")); FORMJ = json.loads(Path(S.FORM).read_text(encoding="utf-8"))

def cards():
    for d in ("inputs-full", "inputs"):
        for f in sorted((CASES / d).glob("C*.json")):
            yield f"{d}/{f.stem}", json.loads(f.read_text(encoding="utf8"))
    for f in sorted((CASES / "simple" / "inputs").glob("*.json")):
        i = json.loads(f.read_text(encoding="utf8"))
        simple = {k: v for k, v in i.items() if k not in ("id", "문장", "더_아는_것")}; simple.update(i.get("더_아는_것") or {})
        card, _ = E.estimate(simple)
        card["자동조회"] = json.loads((CASES / "simple" / "assume" / f.name).read_text(encoding="utf8"))["자동조회_가정"]
        yield f"simple/{f.stem}", card
    for name, base, key, lo, hi, *_ in Bd.T:  # 경계값 카드(기준값)도 바탕으로 쓴다
        yield f"boundary/{name}", {"답": dict(base, **{key: hi})}

def places(card):
    """(그릇, 키) 목록: 답·자동조회·최상위의 입력 키"""
    for box in [card, card.get("답"), card.get("자동조회")]:
        if isinstance(box, dict):
            for k in list(box):
                if k in FORM: yield box, k

def run(card):
    return {(i["법령"], i["조문"]) for i in S.screen(card, MERGED, FORMJ)["항목"]}

def unknown_value(k):
    t = str(FORM[k].get("유형", ""))
    if t == "예아니오" or t == "단일": return "모름"
    if t == "복수": return ["모름"]
    return None  # 숫자·글: 지운다

def main():
    viol = []; n = 0; strict = "--strict" in sys.argv
    for name, card in cards():
        base = run(card)
        for key in sorted({k for _, k in places(card)}):
            if key == "기본.사업지주소": continue
            v = copy.deepcopy(card)
            ref = base
            act = getattr(S, "ACT_BY_SIZE", {}).get(key)
            if act and not strict:  # 규모 값에서 행위를 추론하는 칸: 지우면 '그 행위를 한다'는 정보 자체가 없어지므로, 행위를 명시한 카드끼리 비교
                e = copy.deepcopy(card)
                box = e.setdefault("답", {})
                acts = box.get("공사.행위") or []
                if "모름" not in acts and act not in acts: box["공사.행위"] = list(acts) + [act]
                ref = run(e); v = copy.deepcopy(e)
            for box, k in list(places(v)):
                if k == key:
                    u = unknown_value(key)
                    if u is None: del box[k]
                    else: box[k] = u
            n += 1
            for law, jo in sorted(ref - run(v)):
                viol.append((name, key, law, jo))
    print(f"변형 {n}회: 사라진 결과(위반) {len(viol)}건")
    by = collections.Counter((k, l, j) for _, k, l, j in viol)
    for (k, l, j), c in by.most_common():
        ex = next(x[0] for x in viol if x[1:] == (k, l, j))
        print(f"  위반 {c:>3}건: {k} 모름 → {l} {j} 사라짐 (예: {ex})")
    if "-v" in sys.argv:
        for x in viol: print("   ", *x)
    return 1 if viol else 0

if __name__ == "__main__":
    sys.exit(main())
