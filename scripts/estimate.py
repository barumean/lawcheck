#!/usr/bin/env python3
"""간단 입력(어디에·무엇을·예산) → 전체 입력 카드 + '이렇게 추정했습니다' 정보.

사업자는 보통 '얼마로, 어디에, 무엇을 짓고 싶다'만 안다. 나머지 칸은 curated/screening/simple-map.json 의 기본값과
예산→연면적 범위 추정으로 채우고, 추정한 것은 결과에 '추정값'으로 밝힌다(판정이 아니라 검토 대상 목록용).

간단 입력(dict):
  {"주소": "...", "무엇": "카페"(id 또는 라벨), "예산_억원": 5,
   "연면적_m2": 선택, "층수": 선택, "부지면적_m2": 선택, "길이_m": 선택, "사업명": 선택,
   "사업방식": 선택(BUSINESS 중 하나, 없으면 모름), "총사업비_억원": 선택(없으면 예산), "국고_억원": 선택,
   "시행자": 선택("민간"/"공공") — 이전 입력 호환용}
반환: (card, info)
  card = {"사업명", "기본.사업지주소", "답": {...}}   # 연면적은 알면 숫자, 모르면 {"최소":a,"최대":b} 범위
  info = {"무엇", "구분", "용도", "기본행위", "규모": {...}, "가정": [문장...], "추정": {칸: 사유}}
CLI: python -X utf8 scripts/estimate.py --what 카페 --budget 5 --address "..." [--json]
표준 라이브러리만. 키·네트워크 사용 없음.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP = ROOT / "curated" / "screening" / "simple-map.json"
FLOOR_FACTOR = 0.7   # 예산 일부가 설계·부대비일 수 있어 연면적 최소는 이만큼 줄인다
BUSINESS = ["국가 재정사업", "지방자치단체 재정사업", "공공기관 재정사업", "민간투자사업(BTO·BTL 등)", "민간 자체사업", "모름"]


def business_of(s):
    """사업방식 → (사업방식, 시행자.구분). 이전 입력(시행자)도 받는다."""
    v = str(s.get("사업방식") or "").strip()
    old = str(s.get("시행자") or "")
    if v not in BUSINESS:
        v = "민간 자체사업" if old.startswith("민간") else "모름"
    if v == "민간 자체사업":
        return v, "민간"
    if v == "모름" and not old.startswith("공공"):
        return v, "모름"
    return v, "공공(국가·지자체·공공기관)"


def load_map():
    return json.loads(MAP.read_text(encoding="utf-8"))


def options():
    """화면용 '무엇을' 선택지 [{id,라벨,설명,구분}] + 메타 문구"""
    m = load_map()
    return {"무엇": [{"id": w["id"], "라벨": w["라벨"], "설명": w["설명"], "구분": w["구분"], "묶음": w.get("묶음", "")} for w in m["무엇"]],
            "예산_해석": m["메타"]["예산_해석"], "기본_시행자": m["메타"]["기본_시행자"], "사업방식": BUSINESS}


def find_what(m, v):
    v = str(v or "").strip()
    for w in m["무엇"]:
        if v in (w["id"], w["라벨"]):
            return w
    for w in m["무엇"]:               # 부분 일치(예: '카페' → 음식점카페)
        if v and (v in w["라벨"] or v in w["id"]):
            return w
    return None


def num(v):
    if v in (None, "") or isinstance(v, bool):
        return None
    try:
        n = float(str(v).replace(",", ""))
    except ValueError:
        return None
    return n if 0 <= n < 1e12 else None


def _r(x):   # 보기 좋게 반올림
    return int(round(x, -1)) if x >= 100 else int(round(x))


def estimate(simple):
    m = load_map(); meta = m["메타"]
    s = simple if isinstance(simple, dict) else {}
    w = find_what(m, s.get("무엇"))
    assume, guess = [], {}
    if w is None:
        w = next(x for x in m["무엇"] if x["id"] == "모르겠음")
    biz, owner = business_of(s)
    who = biz if biz != "모름" else ("공공 시행(사업방식 미입력)" if owner != "모름" else "사업방식 미입력(재정·민간투자 요건 포함)")
    ans = {"공사.구분": w["구분"], "공사.시설": list(w["시설"]),
           "시행자.구분": owner, "공사.사업방식": biz}
    if w["구분"] == "건축":
        ans["공사.건축행위"] = list(meta["기본_건축행위"]); ans["공사.건축물용도"] = list(w["건축물용도"])
        acts = ["굴착(터파기·지하 굴착)", "형질변경(땅 깎기·메우기·부지조성)"]
        assume.append("용도: " + ", ".join(w["건축물용도"]) + " / 신축·굴착·형질변경으로 봄 / " + who)
    elif w["구분"] == "토목":
        acts = list(w["행위"])
        assume.append("시설: " + ", ".join(w["시설"]) + " / 행위: " + ", ".join(a.split("(")[0] for a in acts) + "으로 봄 / " + who)
    else:
        ans["공사.건축행위"] = ["모름"]; ans["공사.건축물용도"] = ["모름"]; acts = ["모름"]
        assume.append("무엇을 짓는지 미정 — 구분·시설·용도·행위 모름 처리")
    ans["공사.행위"] = acts

    b = num(s.get("예산_억원"))
    if b is None and s.get("예산_억원") not in (None, ""):
        assume.append("예산 값을 읽지 못해 비움")
    if b is not None:
        ans["규모.공사비_억원"] = b
    total, state = num(s.get("총사업비_억원")), num(s.get("국고_억원"))
    if total is None:
        total = b
    if total is not None:
        ans["규모.총사업비_억원"] = total
    if state is not None:
        ans["규모.국고_억원"] = state
    area, scale = num(s.get("연면적_m2")), {}
    if w["구분"] == "건축":
        if area is not None:
            ans["규모.연면적_m2"] = area; scale["연면적"] = f"{area:g}㎡(입력값)"
        elif b is not None and w.get("단가"):
            lo, hi = w["단가"]
            mx = b * 1e8 / (lo * 1e4); mn = b * 1e8 / (hi * 1e4) * FLOOR_FACTOR
            ans["규모.연면적_m2"] = {"최소": _r(mn), "최대": _r(mx)}
            scale["연면적"] = f"추정 {_r(mn):,}~{_r(mx):,}㎡"
            src = w.get("단가_출처") or {}
            guess["규모.연면적_m2"] = f"예산 ÷ ㎡당 공사비({lo}~{hi}만원)로 추정, 최소는 설계·부대비 감안 ×{FLOOR_FACTOR}" + (" | 출처: " + "; ".join(f"{k} {v}" for k, v in src.items()) if src else "")
            assume.append(f"예산 {b:g}억원 = 공사비로 봄. 연면적 {_r(mn):,}~{_r(mx):,}㎡ 추정(㎡당 {lo}~{hi}만원, 하한 행안부 2025 건물신축가격기준액·상한 임시값)")
        else:
            assume.append("예산 미입력 — 연면적 모름")
        for lab, key, src_k, u in (("층수", "규모.층수", "층수", "층"), ("부지면적", "규모.부지면적_m2", "부지면적_m2", "㎡")):
            v = num(s.get(src_k))
            if v is not None:
                ans[key] = v; scale[lab] = f"{v:g}{u}(입력값)"
            else:
                scale[lab] = "모름"
    else:   # 토목: 규모 추정 없음
        got = []
        for lab, key, src_k, u in (("길이", "규모.길이_m", "길이_m", "m"), ("사업면적", "규모.부지면적_m2", "부지면적_m2", "㎡")):
            v = num(s.get(src_k))
            if v is not None:
                ans[key] = v; scale[lab] = f"{v:g}{u}(입력값)"; got.append(lab)
            else:
                scale[lab] = "모름"
        if b is not None:
            assume.append(f"예산 {b:g}억원 = 공사비로 봄")
        if not got:
            assume.append("규모 미입력")
    scale["공사비"] = f"{b:g}억원" if b is not None else "모름"
    scale["총사업비"] = f"{total:g}억원" if total is not None else "모름"
    if state is not None:
        scale["국고"] = f"{state:g}억원"
    card = {"사업명": str(s.get("사업명") or "")[:200], "기본.사업지주소": str(s.get("주소") or s.get("기본.사업지주소") or "").strip(), "답": ans}
    info = {"무엇": w["라벨"], "무엇_id": w["id"], "구분": w["구분"], "용도": w.get("건축물용도", []), "시설": w["시설"], "기본행위": acts, "사업방식": biz,
            "규모": scale, "가정": assume, "추정": guess,
            "단가_상태": meta["단가_상태"] if w["구분"] == "건축" else ""}
    return card, info


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--what", default=""); ap.add_argument("--budget"); ap.add_argument("--address", default="")
    ap.add_argument("--area"); ap.add_argument("--length"); ap.add_argument("--public", action="store_true"); ap.add_argument("--floors"); ap.add_argument("--site"); ap.add_argument("--json", action="store_true")
    ap.add_argument("--list", action="store_true"); ap.add_argument("--business", default=""); ap.add_argument("--total"); ap.add_argument("--state")
    a = ap.parse_args()
    if a.list:
        print(json.dumps(options(), ensure_ascii=False, indent=1)); return 0
    card, info = estimate({"주소": a.address, "무엇": a.what, "예산_억원": a.budget, "연면적_m2": a.area, "층수": a.floors, "부지면적_m2": a.site, "길이_m": a.length, "시행자": "공공" if a.public else "", "사업방식": a.business, "총사업비_억원": a.total, "국고_억원": a.state})
    print(json.dumps({"card": card, "info": info}, ensure_ascii=False, indent=1) if a.json else "\n".join(["추정 내용"] + ["- " + x for x in info["가정"]]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
