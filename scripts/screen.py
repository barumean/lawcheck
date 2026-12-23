#!/usr/bin/env python3
"""스크리닝 실행기: 사업 입력 → 걸릴 수 있는 법령 목록(해당 / 검토 필요), 걸린 이유, 확인사항, 조문.

사용:
  python -X utf8 scripts/screen.py <입력.json> [--out DIR] [--format json|md|both]
  python -X utf8 scripts/screen.py --selfcheck

입력 JSON(양식 curated/screening/input-form.json 의 키):
  {"사업명": "...", "주소": "...(표시용)",
   "답": {"공사.구분": "건축", "공사.시설": ["건축물"], "규모.연면적_m2": 1200, ...},
   "자동조회": {"입지.용도지역": ["관리지역"], "입지.하천구역": "아니오", ...}}   # 선택. landuse_lookup 결과
  "답"을 쓰지 않고 키를 최상위에 바로 적어도 된다. 사용자 "답"이 자동조회보다 우선한다.
  비어 있거나 "모름"이면 그 칸에 걸린 법은 '검토 필요'로 남는다(빠짐 방지).

데이터: curated/screening/factors.merged.json (요인), curated/screening/input-form.json (양식)
원칙: 단정하지 않는다. 걸릴 수 있으면 내고, 규모 기준에 확실히 못 미칠 때만 '제외(참고)'로 따로 적는다.
표준 라이브러리만 사용.
"""
import argparse
import html as html_lib
from datetime import date
from functools import lru_cache
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MERGED = ROOT / "curated" / "screening" / "factors.merged.json"
FORM = ROOT / "curated" / "screening" / "input-form.json"

UNKNOWN = "모름"
NONE_WORDS = {"해당 없음", "지정되지 않음", "아니오"}
METRO = {"서울", "부산", "대구", "인천", "광주", "대전", "울산"}
DO = {"경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"}
DEV_FACILITIES = {"도시개발·택지·주택단지·정비사업", "산업단지·공장·물류단지",
                  "관광·체육·휴양시설", "경제자유구역·기업도시 등 특정지역 개발"}
RANK = {"해당": 3, "검토 필요": 2, "미달": 1, "없음": 0}


# ---------- 입력 정규화 ----------
def as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple, set)):
        return [x for x in v if x not in (None, "")]
    if isinstance(v, str) and v.strip() == "":
        return []
    return [v]


def to_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.replace(",", "").strip()
        try:
            return float(s)
        except ValueError:
            return None
    return None


class Inputs:
    """사용자 답 + 자동조회 + 파생 키. 값마다 출처를 기억한다."""

    def __init__(self, raw, form_keys):
        self.raw = raw
        ans, auto = {}, {}
        if isinstance(raw.get("답"), dict):
            ans.update(raw["답"])
        for k, v in raw.items():
            if "." in k and (k not in ans or not as_list(ans[k])):   # 답이 비어 있으면 최상위(자동조회가 채운 값)로 보충
                ans[k] = v
        a = raw.get("자동조회") or {}
        if isinstance(a, dict) and isinstance(a.get("입지"), dict):
            a = a["입지"]
        if isinstance(a, dict):
            auto = {k: v for k, v in a.items() if "." in k}
        self.user, self.auto = ans, auto
        self.form_keys = form_keys
        self.src, self.val, self.note = {}, {}, {}
        for k in set(ans) | set(auto):
            u = as_list(ans.get(k))
            if u:
                self.val[k], self.src[k] = ans[k], "입력"
            elif as_list(auto.get(k)):
                self.val[k], self.src[k] = auto[k], "자동조회"
        self.unknown_form_keys = sorted(k for k in set(ans) | set(auto) if k not in form_keys)

    def get(self, key):
        return as_list(self.val.get(key))

    def rng(self, key):
        """규모 칸이 범위({"최소":a,"최대":b})면 (a, b), 아니면 None. 추정값 입력용."""
        v = self.val.get(key)
        if isinstance(v, list) and len(v) == 1:
            v = v[0]
        if isinstance(v, dict):
            lo, hi = to_num(v.get("최소")), to_num(v.get("최대"))
            if lo is None and hi is None:
                return None
            lo = hi if lo is None else lo
            hi = lo if hi is None else hi
            return (min(lo, hi), max(lo, hi))
        return None

    def num(self, key):
        """확정된 단일 값. 범위면 None(모름 취급 — 범위는 scale_state·num_hi가 따로 다룬다)."""
        v = self.val.get(key)
        return to_num(v if not isinstance(v, list) else (v[0] if v else None))

    def num_hi(self, key):
        """단일 값이면 그 값, 범위면 최댓값(파생 판정에서 '넘을 수 있는가'를 볼 때)."""
        r = self.rng(key)
        return r[1] if r else self.num(key)

    def has_range(self):
        return any(self.rng(k) for k in self.val)

    def derived(self, key, value, why):
        if key not in self.val:   # 사용자가 직접 준 값이 우선
            self.val[key], self.src[key], self.note[key] = value, "계산", why

    def is_unknown(self, key):
        v = self.get(key)
        return (not v) or UNKNOWN in [str(x) for x in v]


def compute_derived(I):
    """묻지 않는 파생 키(input-form.json '파생근거')를 계산. 확실한 것만 예/아니오, 나머지는 모름."""
    # 총사업비 미입력 → 공사비. 사업방식 ↔ 시행자(이전 입력 호환)
    def fill(key, value):
        I.val[key], I.src[key] = value, "계산"
    if I.is_unknown("규모.총사업비_억원") and I.val.get("규모.공사비_억원"):
        fill("규모.총사업비_억원", I.val["규모.공사비_억원"])
    biz = [str(v) for v in I.get("공사.사업방식")]
    owner = [str(v) for v in I.get("시행자.구분")]
    if biz and UNKNOWN not in biz and I.is_unknown("시행자.구분"):
        fill("시행자.구분", ["민간" if biz[0] == "민간 자체사업" else "공공(국가·지자체·공공기관)"])
    elif not biz and owner == ["민간"]:
        fill("공사.사업방식", ["민간 자체사업"])
    sido = I.get("기본.소재지_시도")
    s = str(sido[0]) if sido else UNKNOWN
    if s == UNKNOWN:
        I.derived("파생.특별시_광역시", UNKNOWN, "소재지 시·도 미입력")
        I.derived("파생.도", UNKNOWN, "소재지 시·도 미입력")
    else:
        I.derived("파생.특별시_광역시", "예" if s in METRO else "아니오", f"소재지 {s}")
        I.derived("파생.도", "예" if s in DO else "아니오", f"소재지 {s}")
    I.derived("파생.대도시권", UNKNOWN, "대도시권 범위(시행령 별표 1)가 표(이미지)라 자동 판정하지 않음")
    I.derived("파생.도시교통정비지역", UNKNOWN, "시군구별 지정 여부는 자동 판정하지 않음")

    kinds = I.get("공사.행위"), I.get("공사.건축행위"), I.get("공사.시설")
    has_work = any(x and x != [UNKNOWN] for x in kinds)
    # 폐기물: 건설공사는 대부분 해당(모름이어도 예로 본다 — 빠짐 방지)
    I.derived("공사.폐기물발생", "예", "건설공사는 대부분 건설폐기물이 발생한다고 보고 예로 처리")

    cost, area, h, depth = (I.num_hi("규모.공사비_억원"), I.num_hi("규모.연면적_m2"),
                            I.num_hi("규모.높이_m"), I.num_hi("규모.굴착깊이_m"))
    fl = I.num_hi("규모.층수")   # 추정 범위면 최댓값 기준(넘을 수 있으면 예 → 덜 거르는 쪽)
    fac = {str(x) for x in I.get("공사.시설")}
    uses = {str(x) for x in I.get("공사.건축물용도")}
    acts = {str(x) for x in I.get("공사.행위")}
    demol = any("해체" in a for a in acts)

    # 안전관리계획(건설기술 진흥법 시행령 제98조제1항): 지하 10m 이상 굴착, 10층 이상 건축물, 1·2종시설물 등
    why = []
    if depth is not None and depth >= 10:
        why.append(f"굴착깊이 {depth:g}m ≥ 10m(제2호)")
    if fl is not None and fl >= 10:
        why.append(f"{fl:g}층 ≥ 10층(제4호·제4호의2)")
    I.derived("공사.안전관리계획대상", "예" if why else UNKNOWN,
              "; ".join(why) if why else "타워크레인·천공기·가설구조물·1·2종시설물 여부는 입력에 없어 판정하지 않음")

    # 품질관리·품질시험계획(시행령 제89조): 총공사비 500억↑ 건설사업관리 대상, 연면적 3만㎡↑ 다중이용건축물, 토목 5억↑, 건축 660㎡↑
    why = []
    if cost is not None and cost >= 5 and not (I.get("공사.구분") and str(I.get("공사.구분")[0]) == "건축"):
        why.append(f"토목 총공사비 {cost:g}억 ≥ 5억(제2항제1호)")
    if cost is not None and cost >= 500:
        why.append(f"총공사비 {cost:g}억 ≥ 500억(제1항제1호)")
    if area is not None and area >= 660:
        why.append(f"건축 연면적 {area:g}㎡ ≥ 660㎡(제2항제2호)")
    I.derived("공사.품질관리계획대상", "예" if why else UNKNOWN,
              "; ".join(why) if why else "공사비·연면적이 기준 미만이거나 입력 없음(계약에 정한 경우도 대상이라 판정하지 않음)")

    # 산안 발주자 조치(시행령 제55조): 총공사금액 50억 이상
    if cost is None:
        I.derived("공사.산안_발주자조치대상", UNKNOWN, "공사비 미입력")
    else:
        I.derived("공사.산안_발주자조치대상", "예" if cost >= 50 else "아니오",
                  f"총공사금액 {cost:g}억 {'≥' if cost >= 50 else '<'} 50억")

    # 유해위험방지계획서(산업안전보건법 시행령 제42조제3항)
    why = []
    if h is not None and h >= 31:
        why.append(f"높이 {h:g}m ≥ 31m(제1호가목)")
    if area is not None and area >= 30000:
        why.append(f"연면적 {area:g}㎡ ≥ 3만㎡(제1호나목)")
    if area is not None and area >= 5000 and uses & {"판매시설", "위락·문화·집회·종교시설", "숙박시설", "의료시설", "운수·자동차 관련 시설", "창고"}:
        why.append(f"연면적 {area:g}㎡ ≥ 5천㎡ & 해당 용도 가능(제1호다목)")
    if depth is not None and depth >= 10:
        why.append(f"굴착깊이 {depth:g}m ≥ 10m(제6호)")
    if "터널" in fac:
        why.append("터널(제4호)")
    if "댐·저수지·수자원시설" in fac:
        why.append("댐(제5호)")
    buildings = {"건축물", "산업단지·공장·물류단지"}
    miss = []   # 판정에 필요한데 모르는 것만
    if not has_work:
        miss.append("공사 내용 미입력")
    if I.is_unknown("공사.시설"):
        miss.append("시설 미입력")
    if depth is None:
        miss.append("굴착깊이 미입력")
    if h is None:   # 층수로 높이를 추정하지 않는다(층고가 큰 건물은 저층도 31m 가능)
        miss.append("높이 미입력")
    if fac & buildings:
        if area is None:
            miss.append("연면적 미입력")
        elif 5000 <= area < 30000 and (I.is_unknown("공사.건축물용도") or "기타" in uses):
            miss.append("건축물 용도 확인")
    if "교량" in fac:
        miss.append("교량 최대 지간 50m 이상 여부 미확인")
    if why:
        I.derived("공사.유해위험방지계획서대상", "예", "; ".join(why))
    elif miss:
        I.derived("공사.유해위험방지계획서대상", UNKNOWN, ", ".join(miss))
    else:
        seen = [f"높이 {h:g}m", f"연면적 {area:,.0f}㎡" if area is not None else "", f"굴착깊이 {depth:g}m"]
        I.derived("공사.유해위험방지계획서대상", "아니오", ", ".join(x for x in seen if x) + " — 제출 대상 기준 미달")

    # 개발사업 해당(경관법 제27조·개발이익환수법 제5조·자연재해대책법 제19조의6): 개발형 시설
    if fac & DEV_FACILITIES:
        I.derived("공사.개발사업_해당", "예", "시설 분류: " + ", ".join(sorted(fac & DEV_FACILITIES)))
    elif fac and fac <= {"건축물"} and not I.is_unknown("공사.행위") and not (acts & {"형질변경(땅 깎기·메우기·부지조성)"}):
        I.derived("공사.개발사업_해당", "아니오", "건축물만 짓고 부지 형질변경 없음")
    else:
        I.derived("공사.개발사업_해당", UNKNOWN, "개발사업 범위(대통령령) 판정 불가")

    # 규모·기계 확인이 필요한 것: 모름 (검토 필요로 남긴다)
    for k, why in (("공사.비산먼지발생", "비산먼지 발생사업 해당(대통령령·환경부령 규모·공정)은 자동 판정하지 않음"),
                   ("공사.소음진동_특정공사", "특정공사(시행규칙 별표: 사용 기계·장비) 여부는 입력에 없음"),
                   ("공사.비점오염유발사업", "비점오염원 설치신고 대상(시행령 규모) 판정 불가")):
        I.derived(k, UNKNOWN, why)


# ---------- 평가 ----------
def klabel(key):
    """입력 키 → 사람이 읽는 이름(키 이름 노출 금지): '입지.하천구역' → '하천구역', '규모.연면적_m2' → '연면적'"""
    name = str(key).split(".", 1)[-1]
    name = re.sub(r"_(m2|m|억원)$", "", name)
    return name.replace("_", " ")


def match_text(key, vals, src):
    lab = klabel(key)
    tag = "(토지이용계획)" if src == "자동조회" and str(key).startswith("입지.") else ""
    vs = [str(v) for v in vals]
    if vs == ["예"]:
        return lab + tag
    return f"{lab}: {', '.join(vs)}{tag}"


# 규모·시설 입력이 있으면 그 행위는 있는 것으로 본다(행위 칸에서 빠뜨려도 걸리게)
ACT_BY_SIZE = {"규모.굴착깊이_m": "굴착(터파기·지하 굴착)", "규모.매립면적_m2": "매립", "규모.토석채취면적_m2": "토석 채취"}
ACT_BY_FACILITY = {"매립·간척": "매립", "토석·광물·골재 채취": "토석 채취"}


def implied_acts(I):
    acts = {a for k, a in ACT_BY_SIZE.items() if (I.num_hi(k) or 0) > 0}
    return acts | {ACT_BY_FACILITY[f] for f in map(str, I.get("공사.시설")) if f in ACT_BY_FACILITY}


def key_state(I, key, values):
    """입력 한 개의 상태: ('match'|'unknown'|'no', 설명)"""
    ans = I.get(key)
    src = I.src.get(key, "미입력")
    vs = set(values)
    clean = {str(x) for x in ans} - {UNKNOWN}
    unknown = I.is_unknown(key) and not (clean - NONE_WORDS)
    shown = ", ".join(map(str, ans)) if ans else "(비어 있음)"
    if key == "공사.행위" and vs & implied_acts(I):
        return "match", match_text(key, sorted(vs & implied_acts(I)), src)
    if "*" in vs:
        return "match", ""   # 무조건 걸리는 입력(이유 표시 생략)
    if "*지정됨" in vs:
        if clean - NONE_WORDS:
            return "match", match_text(key, ans, src)
        return ("unknown", f"{klabel(key)} 미확인") if unknown else ("no", "")
    if "*복수" in vs:
        if len(clean - NONE_WORDS) >= 2:
            return "match", match_text(key, ans, src)
        return ("unknown", f"{klabel(key)} 미확인") if unknown else ("no", "")
    hit = clean & (vs - {UNKNOWN})
    if hit:
        return "match", match_text(key, sorted(hit), src)
    if unknown:
        return "unknown", f"{klabel(key)} 미확인"
    return "no", ""


def combine(states, mode):
    """states: [(상태, 설명)] → 상태. 모두=AND, 하나라도=OR"""
    if not states:
        return "match"
    ss = [s for s, _ in states]
    if mode == "모두":
        if "no" in ss:
            return "no"
        return "unknown" if "unknown" in ss else "match"
    if "match" in ss:
        return "match"
    return "unknown" if "unknown" in ss else "no"


def cmp_ok(op, a, b):
    return {">=": a >= b, ">": a > b, "<=": a <= b, "<": a < b}.get(op, False)


def unit_of(key):
    """규모 키의 단위(이유 문구용)"""
    k = str(key)
    return "㎡" if k.endswith("_m2") else "억원" if k.endswith("_억원") else "m" if k.endswith("_m") else "층" if k.endswith("층수") else ""


def scale_state(I, crit):
    """규모기준 → (상태, 설명목록, 빠진_입력키, 문장형여부).
    상태: none|met|unknown|unmet. 기준 사이는 OR(원문 구조화 불가 → 덜 거르는 쪽)."""
    if crit in (None, [], ""):
        return "none", [], [], False
    if isinstance(crit, str):
        return "unknown", ["기준: " + crit], [], True
    notes, st, miss = [], [], []
    for r in crit:
        if not isinstance(r, dict):
            continue
        key, op, val = r.get("키"), r.get("비교"), r.get("값")
        label = r.get("표기") or f"{klabel(key)} {op} {val}{unit_of(key)}"
        n = I.num(key) if key else None
        rg = I.rng(key) if key else None
        cap = r.get("상한")   # 있으면 '상한 미만'까지만 해당(상위 평가 대상은 별도 항목)
        if cap is not None and key in I.form_keys and (rg[0] if rg else n) is not None and (rg[0] if rg else n) >= float(cap):
            st.append("unmet")
            notes.append(f"{klabel(key)} {rg[0] if rg else n:g}{unit_of(key)} → {label} 미충족")
            continue
        if rg and op is not None and val is not None and key in I.form_keys:
            lo, hi, v = rg[0], rg[1], float(val)
            u = unit_of(key)
            if cmp_ok(op, lo, v) and cmp_ok(op, hi, v):
                st.append("met")
                notes.append(f"추정 {lo:g}~{hi:g}{u} → {label} 충족")
            elif not cmp_ok(op, lo, v) and not cmp_ok(op, hi, v):
                st.append("unmet")
                notes.append(f"추정 {lo:g}~{hi:g}{u} → {label} 미충족")
            else:
                st.append("unknown")
                notes.append(f"추정 {lo:g}~{hi:g}{u}, 기준 {v:g}{u}에 걸림({label}) — 규모 확인")
            continue
        if key is None or op is None or val is None or key not in I.form_keys:
            st.append("unknown")
            notes.append(f"{label} — 원문 확인")
        elif n is None:
            st.append("unknown")
            miss.append(key)
            notes.append(f"{label} — {klabel(key)} 미입력")
        elif cmp_ok(op, n, float(val)):
            st.append("met")
            notes.append(f"{klabel(key)} {n:g}{unit_of(key)} → {label} 충족")
        else:
            st.append("unmet")
            notes.append(f"{klabel(key)} {n:g}{unit_of(key)} → {label} 미충족")
    if not st:
        return "unknown", [], [], True
    if "met" in st:
        return "met", [x for x, s in zip(notes, st) if s == "met"], [], False
    if "unknown" in st:
        return "unknown", [x for x, s in zip(notes, st) if s == "unknown"], miss, not miss
    return "unmet", notes, [], False


def eval_condition(I, item, c):
    """조건 하나 → (등급, 이유[], 모름 입력키[], 요건확인 사유[])
    요건확인 사유: 입력은 갖췄지만 규모·요건을 사람이 원문으로 확인해야 하는 이유."""
    why, unk, verify = [], [], []
    in_states = []
    for x in c.get("입력", []):
        st, msg = key_state(I, x["키"], x["값"])
        in_states.append((st, msg))
        if st == "unknown":
            unk.append(x["키"])
    r_in = combine(in_states, c.get("조합", "모두"))
    if r_in == "no":
        return "없음", [], [], []
    why += [m for s, m in in_states if s == "match" and m]

    acts = c.get("행위_조건") or []
    r_act = None
    if acts:
        a_states = [key_state(I, a["키"], a["값"]) for a in acts]
        r_act = combine(a_states, "하나라도")
        if r_act == "no":
            return "없음", [], [], []
        if r_act == "match":
            why += [m for s, m in a_states if s == "match" and m]
        else:
            # 공사.행위·공사.건축행위가 모두 비어 있으면 모름으로 처리(idea S2 요청)
            unk += [a["키"] for a in acts if I.is_unknown(a["키"])]

    sc, notes, miss, sentence = scale_state(I, c.get("규모기준"))
    if sc == "unmet":
        return "미달", notes, [], []
    if sc == "met":
        why += notes
    unk += miss
    if sentence:
        verify += [n for n in notes] or ["규모 기준을 원문에서 확인"]
    auto_extract = ("규모 확인" in " ".join(item.get("확인사항") or [])) and bool(c.get("규모기준")) and sc in ("met", "unknown")
    if auto_extract:
        verify.append("규모 기준 원문 확인")

    sure = (r_in == "match" and r_act in (None, "match") and sc in ("none", "met") and not auto_extract)
    note = c.get("확인사유")
    if sure and not note:
        return "해당", why, [], []
    reasons = list(why) + ([note] if note else [])
    if note:
        verify.insert(0, note)
    if r_in == "unknown" or r_act == "unknown" or miss:
        reasons.append("미확인: " + ", ".join(dict.fromkeys(klabel(k) for k in sorted(set(unk)))))
    return "검토 필요", reasons, sorted(set(unk)), verify


def cond_timing(it, cond):
    """맞은 조건의 (단계, 시기 문구, 시기 확인 필요). 분기가 있으면 '조건: 값'을 모두 적는다."""
    c = cond or {}
    br = c.get("시기분기") or []
    text = " / ".join(f"{b['조건']}: {b['값']}" for b in br) if br else (c.get("시기") or {}).get("값", "")
    return c.get("단계") or it.get("단계") or "설계·인허가", text, bool(c.get("시기확인"))


def cond_assess(it, cond):
    """영향평가 조건의 수행 단계 목록: 행정계획 / 사업·설계(분기가 있으면 둘 다)"""
    c = cond or {}
    if c.get("평가단계분기"):
        return list(dict.fromkeys(b["평가단계"] for b in c["평가단계분기"]))
    a = c.get("평가단계") or ""
    return ["행정계획", "사업·설계"] if "행정계획" in a and "사업" in a else ["행정계획"] if a == "행정계획" else ["사업·설계"]


def eval_item(I, item):
    best = ("없음", [], [], [], None)
    scale_fail = []
    for c in item["조건"]:
        g, why, unk, ver = eval_condition(I, item, c)
        if g == "미달":
            scale_fail.append((why, c))
        if RANK[g] > RANK[best[0]] or (g == best[0] == "검토 필요" and len(unk) + len(ver) < len(best[2]) + len(best[3])):
            best = (g, why, unk, ver, c)
    if best[0] == "없음" and scale_fail:
        return "미달", scale_fail[0][0], [], [], scale_fail[0][1]
    return best


ACT_SHORT = {"형질변경(땅 깎기·메우기·부지조성)": "부지조성"}


def short(v):
    return ACT_SHORT.get(v) or re.sub(r"\s*\([^()]*\)$", "", str(v))


def num_text(n):
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.1f}"


def derived_text(note):
    """파생 근거 문장 → 사람 말: 'a ≥ b(제1호)' → 'a (기준 b 이상)'"""
    out = []
    for s in str(note).split("; "):
        s = re.sub(r"\((?:제\d+[항호목][^()]*)\)", "", s).replace("시설 분류: ", "")
        out.append(re.sub(r"^(.+?) ≥ (.+?)$", r"\1 (기준 \2 이상)", s.strip()))
    return out


def scale_phrases(I, cond, excluded):
    """규모기준 → '부지면적 60,000㎡ (기준 660㎡ 이상)'. 입력이 없는 칸은 '미입력' 쪽에서 적는다."""
    by_key = {}
    crit = cond.get("규모기준")
    for r in crit if isinstance(crit, list) else []:
        if isinstance(r, dict) and r.get("비교") and r.get("값") is not None and r.get("키") in I.form_keys:
            by_key.setdefault(r["키"], []).append(r)
    out = []
    for key, rules in by_key.items():
        rg, n = I.rng(key), I.num(key)
        if rg is None and n is None:
            continue
        hi = rg[1] if rg else n
        if not excluded and not any(cmp_ok(r["비교"], hi, float(r["값"])) or (rg and cmp_ok(r["비교"], rg[0], float(r["값"]))) for r in rules):
            continue
        u = unit_of(key)
        name = "총공사비" if klabel(key) == "공사비" else klabel(key)
        val = f"추정 {num_text(rg[0])}~{num_text(rg[1])}{u}" if rg else f"{num_text(n)}{u}"
        vals = sorted({float(r["값"]) for r in rules})
        word = {">=": "이상", ">": "초과", "<=": "이하", "<": "미만"}[rules[0]["비교"]]
        cap = next((r["상한"] for r in rules if r.get("상한") is not None), None)
        if cap is not None:
            std = f"{num_text(vals[0])}{u} 이상 {num_text(cap)}{u} 미만"
        elif len(vals) == 1:
            std = f"{num_text(vals[0])}{u} {word}"
        else:
            std = f"용도·유형별 {num_text(vals[0])}~{num_text(vals[-1])}{u} {word}"
        out.append(f"{name} {val} (기준 {std}{', 미달' if excluded else ''})")
    return out


REGION = re.compile(r"←\s*(?:\d+\)\s*)?([^:：]+)[:：]")
DANGER_PARTS = (("높이", "높이 31m 이상"),
                ("연면적", "연면적 3만㎡ 이상 또는 판매·문화집회·숙박(관광숙박)·의료(종합병원)·운수·창고(냉동·냉장) 등 열거 용도 5천㎡ 이상"),
                ("굴착깊이", "굴착깊이 10m 이상"), ("교량", "교량 최대 지간 50m 이상"))
# 문장형 요건(조건·예외가 붙은 원문 요약)을 사람이 읽는 기준으로 바꾼다
SPECIAL_VER = {
    "건축법|제83조": "옹벽·담장 2m 초과, 광고탑·기념탑 등 4m 초과, 굴뚝 6m 초과, 고가수조 8m 초과, 지하대피호 바닥 30㎡ 초과, 태양광 5m 초과이면 신고(시행령 제118조①). 유형 모르면 조례 확인",
    "건축물관리법|제30조": "전체 해체가 연면적 500㎡ 미만·높이 12m 미만·3개 층 이하를 모두 충족하면 신고 검토, 하나라도 넘거나 일부 해체면 허가 검토(조례로 허가 전환 확인)",
}


def crit_range(y):
    u = unit_of(y["키"])
    v = num_text(float(y["값"])) + u
    op = y.get("비교") or ">="
    if op == ">=" and y.get("상한") is not None:
        return f"{v} 이상 {num_text(float(y['상한']))}{u} 미만"
    return f"{v} {({'>=': '이상', '>': '초과', '<': '미만', '<=': '이하'})[op]}"


@lru_cache(maxsize=1)
def phrase_override():
    try:
        return json.loads((ROOT / "curated" / "screening" / "phrase-override.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def unfilled_phrase(I, item, key):
    """입력이 비어 '검토 필요'가 된 칸 → '굴착깊이 미입력 — 10m 이상 20m 미만이면 소규모 지하안전평가'. 만들 수 없으면 None"""
    over = phrase_override().get(item["id"], {}).get(key)
    if over:   # 수작업 예외(phrase-override.json)가 자동 생성보다 먼저
        return f"{klabel(key)} 미입력 — {over}"
    zones = [] if I.is_unknown("입지.용도지역") else [str(v) for v in I.get("입지.용도지역")]
    name = re.sub(r"^[^:]{1,8}: ", "", item["인허가"][0])
    name = name if len(name) <= 22 else "대상"   # 긴 이름은 왼쪽 칸에 이미 있다
    parts = []
    for c in item["조건"]:
        g, _, unk, _ = eval_condition(I, item, c)
        crit = c.get("규모기준")
        if g != "검토 필요" or key not in unk or not isinstance(crit, list):
            continue
        for y in crit:
            if not isinstance(y, dict) or y.get("키") != key or y.get("값") is None or not y.get("비교"):
                continue
            m = REGION.search(y.get("표기") or "")
            region = m.group(1).strip() if m else ""
            if region and zones and not any(region in z or z in region for z in zones):
                continue
            parts.append((float(y["값"]), (region + " " if region else "") + crit_range(y)))
    parts = [p for _, p in sorted(dict.fromkeys(parts))] if parts else []
    if not parts:
        return None
    if len(parts) > 1 and all(p.endswith(("이상", "초과")) and not re.match(r"\D", p) for p in parts):
        parts, tail = parts[:1], "(용도·조건별로 기준이 달라 가장 낮은 값)"   # 같은 인허가에 기준이 여럿이면 가장 낮은 값부터 검토
    else:
        tail = ""
    extra = f" 외 {len(parts) - 3}건" if len(parts) > 3 else tail
    word = "미확인" if key.startswith(("입지.", "이력.")) else "미입력"
    return f"{klabel(key)} {word} — {' 또는 '.join(parts[:3])}{extra}이면 {name}" if name != "대상" else f"{klabel(key)} {word} — {' 또는 '.join(parts[:3])}{extra}이면 대상"


def danger_phrase(note):
    """유해위험방지계획서 파생 칸 → 모르는 칸마다 기준(산안법 시행령 제42조③)"""
    miss = [(lab, txt) for lab, txt in DANGER_PARTS if lab in str(note)]
    if not miss:
        return str(note)
    return f"{'·'.join(m[0] for m in miss)} 미입력 — {', '.join(m[1] for m in miss)}이면 유해위험방지계획서 대상(산안법 시행령 제42조③)"


def act_text(I, cond, unk, excluded=False, item=None):
    """이 사업의 어떤 행위·규모 때문에 걸렸는지"""
    out = []
    for x in (cond.get("입력") or []) + (cond.get("행위_조건") or []):
        key, vs = x["키"], set(x["값"])
        if "*" in vs or key.startswith("규모.") or key == "공사.구분" or key_state(I, key, x["값"])[0] != "match":
            continue
        if key in I.note:
            out += derived_text(I.note[key])
            continue
        have = [str(v) for v in I.get(key) if str(v) not in NONE_WORDS and str(v) != UNKNOWN]
        hit = [v for v in have if v in vs] or ([] if vs - {"*지정됨", "*복수", UNKNOWN} else have)
        if key == "공사.행위":
            hit = sorted(set(hit) | (vs & implied_acts(I)))
        if hit == ["예"]:
            out.append(klabel(key))
        elif key == "시행자.구분":
            out += [f"{short(v)} 시행" for v in hit]
        elif hit:
            out.append("·".join(dict.fromkeys(short(v) for v in hit)))
    scales = scale_phrases(I, cond, excluded)
    out += scales
    for k in unk:
        if k == "공사.유해위험방지계획서대상":
            out.append(danger_phrase(I.note[k]))
        elif item and (ph := unfilled_phrase(I, item, k)):
            out.append(ph)
        elif k in I.note:
            out.append(re.sub(r"\s*대상$", " 대상", klabel(k)) + " 여부 미확인")
        else:
            out.append(f"{klabel(k)} " + ("미확인" if k.startswith(("입지.", "이력.")) else "미입력"))
    text = ", ".join(dict.fromkeys(out)) or "공사 전반"
    # 사업방식만으로 걸리면 왜 걸리는지(요건)를 함께 적는다
    keys = {x["키"] for x in (cond.get("입력") or []) + (cond.get("행위_조건") or [])}
    if item and not excluded and not scales and "공사.사업방식" in keys and keys <= {"공사.사업방식", "공사.구분"}:
        need = cond.get("확인사유")
        need = re.sub(r"인 경우$", "", need) + "이면 대상" if need else (item.get("걸리는_조건") or [""])[0]
        if need:
            text += f" — {need}"
    return text


def load_focus():
    """curated/screening/focus.json(실무 빈발 항목 id 목록) → 집합. 없으면 빈 집합.
    형식: [id] 또는 {"항목": [id | {"id"}]}. id는 요인 id 또는 병합 id."""
    try:
        d = json.loads((ROOT / "curated" / "screening" / "focus.json").read_text(encoding="utf-8"))
        rows = d if isinstance(d, list) else d.get("항목") or d.get("id") or []
        return {str(x.get("id") if isinstance(x, dict) else x) for x in rows}
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


# ---------- 조문 원문(laws/)과 법제처 링크 ----------
def norm_law(name):
    return re.sub(r"[\s·ㆍ]", "", str(name))


@lru_cache(maxsize=1)
def law_index():
    """data/laws.json → {법령명(공백·가운뎃점 제거): (파일 경로, 제목, 법제처 주소)}. 파일 경로는 목록에서만 만든다."""
    out = {}
    for law in json.loads((ROOT / "data" / "laws.json").read_text(encoding="utf-8")):
        for kind, f in law["파일"].items():
            url = f.get("출처") or f"https://www.law.go.kr/법령/{norm_law(f['제목'])}"
            out[norm_law(f["제목"])] = (ROOT / "laws" / law["디렉토리"] / f"{kind}.md", f["제목"], url)
    return out


def article_in(path, jo):
    """laws 형식 파일에서 조 하나 → (제목, 본문) | None (부칙 앞까지)"""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    head = re.compile(rf"^#+\s*{jo}(?![의\d])\s*(?:\((.*)\))?\s*$")
    for i, line in enumerate(lines):
        if line.startswith("## 부칙"):
            break
        m = head.match(line)
        if m:
            body = []
            for x in lines[i + 1:]:
                if x.startswith("#"):
                    break
                body.append(x.replace("**", "").replace("\\.", "."))
            return m.group(1) or "", "\n".join(body).strip()
    return None


TAGS = r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]"   # 개정 표시


@lru_cache(maxsize=1)
def pending_dates():
    """(기준일, 조별 예정 시행일, 파일별 예정 시행일) — laws-pending/articles.json, dates.json(대체용)"""
    def load(path):
        try:
            return json.loads((ROOT / path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    base = str(load("curated/screening/law-status.json").get("기준일") or date.today().isoformat())
    return base, load("laws-pending/articles.json"), load("laws-pending/dates.json")


def pending_days(key, jo):
    """'법령디렉토리/종류.md'의 조 → (첫 예정일, 그 뒤 예정일들). 조별 날짜가 없으면 파일 첫 예정일만."""
    base, by_jo, by_file = pending_dates()
    own = sorted(d for d in by_jo.get(key, {}).get(jo, []) if d > base)
    days = own or sorted(d for d in by_file.get(key, []) if d > base)[:1]   # 파일 날짜 여러 개는 이 조의 것이 아닐 수 있음
    return (days[0], days[1:]) if days else ("", [])


def next_amendment(path, jo, title, body):
    """개정 예정본(laws-pending/)의 같은 조가 현행과 다르면 {"시행일", "본문"}. 개정 표시만 다른 것은 뺀다."""
    pend = ROOT / "laws-pending" / path.parent.name / path.name
    if not pend.exists():
        return None
    plain = lambda ti, b: re.sub(r"\s", "", ti + re.sub(TAGS, "", b))
    new = article_in(pend, jo)
    if new and plain(*new) == plain(title, body):
        return None
    text = "\n".join(x for x in ((f"({new[0]})" if new[0] and new[0] != title else ""), new[1]) if x) if new else "개정 후 이 조 없음"
    day, later = pending_days(f"{path.parent.name}/{path.name}", jo)
    return {"시행일": day, "추가시행일": later, "본문": text}


@lru_cache(maxsize=2000)
def article(law, jo):
    """조 하나의 현행 원문 → {"법령","조","제목","본문","url","삭제","개정예정"} | None.
    법령명은 목록과 일치해야 하고 조 번호는 '제N조(의M)'만."""
    info = law_index().get(norm_law(law))
    if not info or not re.fullmatch(r"제\d{1,4}조(의\d{1,3})?", str(jo)):
        return None
    path, title, url = info
    found = article_in(path, jo)
    if not found:
        return None
    head, body = found
    return {"법령": title, "조": jo, "제목": head, "본문": body, "url": f"{url}/{jo}",
            "삭제": body.startswith("삭제"), "개정예정": next_amendment(path, jo, head, body)}


REF = re.compile(r"「([^」]+)」|(같은 법 시행령|법 시행령|시행령)|(같은 법 시행규칙|법 시행규칙|시행규칙)|(같은 법)|(별표)|"
                 r"(제\d+(?:·\d+)+조|제\d+조(?:의\d+)?(?:제\d+항)?(?:제\d+호)?)")


def jo_refs(law, text):
    """조문 문자열 → [(표시, 법령명, 조, url)] — 원문에서 찾을 수 있는 것은 url, 아니면 빈 문자열"""
    base, ctx, out = law, law, []
    for m in REF.finditer(str(text)):
        other, decree, rule, same, annex, ref = m.groups()
        if other:
            base = ctx = other
        elif decree:
            ctx = f"{base} 시행령"
        elif rule:
            ctx = f"{base} 시행규칙"
        elif same:
            ctx = base
        elif annex:
            continue
        else:
            jo = re.match(r"제\d+(?:조(?:의\d+)?)?", ref).group(0)
            jo = jo if "조" in jo else jo + "조"
            a = article(ctx, jo)
            kind = "시행령 " if ctx.endswith(" 시행령") else "시행규칙 " if ctx.endswith(" 시행규칙") else ""
            item = (kind + ref, ctx, jo, a["url"] if a else "")
            if item not in out:
                out.append(item)
    return out


def md_ref(ref):
    return f"[{ref[0]}]({ref[3]})" if ref[3] else ref[0]


def html_ref(ref):
    label, law, jo, url = ref
    if not url:
        return html_lib.escape(label)
    return '<a class="jo" href="%s" data-law="%s" data-jo="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (
        html_lib.escape(url), html_lib.escape(law), jo, html_lib.escape(label))


# ---------- 추진법령(주된 인허가)과 그 의제 ----------
DRIVER_MAP = ROOT / "curated" / "screening" / "driver-map.json"
GRAPH = ROOT / "curated" / "consolidations" / "graph.json"


@lru_cache(maxsize=1)
def consolidation_index(extra=()):
    """(법령, 조) → 의제 항목 목록. graph.json + driver-map의 의제_보충"""
    g = json.loads(GRAPH.read_text(encoding="utf-8"))
    out = defaultdict(list)
    for e in g if isinstance(g, list) else g.get("항목", []):
        # 호 목록이 아닌 한 문장짜리 의제("본문")는 뺀다. 요건이 추진법령 인허가와 다를 수 있다(항만법 제98조②는 기본계획 고시)
        out[(norm_law(e["법령"]), e["조문"])] += [h for h in e.get("항목") or [] if h.get("호") != "본문"]
    return out


@lru_cache(maxsize=1)
def sub_type_groups():
    """세부 유형 → 묶음(도로·철도·하천 …)"""
    m = json.loads((ROOT / "curated" / "screening" / "simple-map.json").read_text(encoding="utf-8"))
    return {x["값"]: x["묶음"] for x in m.get("세부유형", [])}


def sub_type_facilities():
    """세부 유형이 있는 시설(교량·터널처럼 공용인 것 제외)"""
    m = json.loads((ROOT / "curated" / "screening" / "simple-map.json").read_text(encoding="utf-8"))
    return [[f for f in x["시설"] if f not in ("교량", "터널")] for x in m.get("세부유형", [])]


def proviso_own(text):
    """'다만, 제15조에 따른 …'처럼 법령 이름 없이 단서에만 나오는 조 = 의제 조항이 있는 법 자신의 조문"""
    i = text.find("다만")
    if i < 0 or "「" in text[i:] or "같은 법" in text[i:]:
        return set()
    jo = r"제\d+조(?:의\d+)?"
    return set(re.findall(jo, text[i:])) - set(re.findall(jo, text[:i]))


def driver_candidates(I):
    """시설 × 사업방식 → 후보 추진법령. 사업방식·조건을 모르면 후보에 남긴다(빠짐 방지)."""
    if not DRIVER_MAP.exists():
        return []
    d = json.loads(DRIVER_MAP.read_text(encoding="utf-8"))
    index = defaultdict(list, {k: list(v) for k, v in consolidation_index().items()})
    for e in d.get("의제_보충", []):
        index[(norm_law(e["법령"]), e["조문"])] += e.get("항목") or []
    facility = set(I.get("공사.시설"))
    biz = None if I.is_unknown("공사.사업방식") else set(I.get("공사.사업방식"))
    out = []
    group = sub_type_groups()
    chosen = set() if I.is_unknown("공사.세부유형") else set(I.get("공사.세부유형"))
    for c in d["후보"]:
        if not facility & set(c["시설"]) or (biz and not biz & set(c["사업방식"])):
            continue
        if chosen and c.get("세부유형"):
            mine = {group.get(x) for x in c["세부유형"]}
            picked = {x for x in chosen if group.get(x) in mine}
            # 같은 묶음에서 다른 유형을 골랐거나, 다른 묶음인데 교량·터널로만 걸리면 뺀다
            if (picked and not picked & set(c["세부유형"])) or (not picked and facility & set(c["시설"]) <= {"교량", "터널"}):
                continue
        if any(not I.is_unknown(q["키"]) and not set(I.get(q["키"])) & set(q["값"]) for q in c.get("조건", [])):
            continue
        targets = {}
        for u in c.get("의제조항", []):
            for x in index.get((norm_law(u["법령"]), u["조문"]), []):
                refs = [(q["법령"], jo) for q in x.get("인용") or [] for jo in q["조문"]] or \
                       [(law, jo) for _, law, jo, _ in jo_refs(u["법령"], x.get("원문", ""))]
                own = set(re.findall(r"이 법 (제\d+조(?:의\d+)?)", x.get("원문", "")))   # 괄호 속 '이 법 제N조'는 추진법령 자신의 조문
                own |= proviso_own(x.get("원문", ""))
                refs = [(law, jo) for law, jo in refs if jo not in own or law == u["법령"]]
                for law, jo in refs:
                    targets.setdefault(law, {})[jo] = True
        link = lambda law, jo: {"법령": law, "조": jo, "url": (article(law, jo) or {}).get("url", "")}
        out.append({"id": c["id"], "법령": c["법령"], "인허가": c["인허가"], "비고": c.get("비고", ""),
                    "조문": link(c["법령"], c["조문"]), "의제조항": [link(u["법령"], u["조문"]) for u in c.get("의제조항", [])],
                    "의제대상": [{"법령": law, "조문": [link(law, jo) for jo in jos]} for law, jos in targets.items()]})
    return out


DEEMED_MAP = ROOT / "curated" / "screening" / "deemed-map.json"
CHAIN = "근거법 실시계획 협의(제17조②) — 의제 범위 확인 필요"


@lru_cache(maxsize=1)
def deemed_map():
    """후보별 의제 요인 id(idea 산출물: 확정·미확정+사유). 없으면 빈 지도"""
    try:
        return json.loads(DEEMED_MAP.read_text(encoding="utf-8")).get("후보", {})
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=1)
def driver_defs():
    try:
        return {c["id"]: c for c in json.loads(DRIVER_MAP.read_text(encoding="utf-8"))["후보"]}
    except (OSError, ValueError, KeyError):
        return {}


def deemed_sets(cid, I, dm):
    """후보 하나의 (확정 id 집합, {미확정 id: 사유}). 연쇄(민간투자법 제17조①)는 시설의 근거 후보 의제를 모두 미확정으로 합친다"""
    e = dm.get(cid) or {}
    sure = set(e.get("확정", []))
    unsure = {x["id"]: x.get("사유", "") for x in e.get("미확정", [])}
    chain = (e.get("연쇄") or {}).get("시설별_근거후보")
    if chain:
        facs = [str(v) for v in I.get("공사.시설")]
        for f in facs or list(chain):
            for base in chain.get(f, []):
                s2, u2 = deemed_sets(base, I, {k: v for k, v in dm.items() if k != cid})
                for i in s2 | set(u2):
                    unsure.setdefault(i, CHAIN)
    return sure, unsure


def rank_drivers(I, drivers, rows, sel):
    """후보를 의제 범위가 넓은 순으로 정렬하고 상태·확정수·미확정수·순위를 붙인다. → {후보 id: (확정, 미확정)}
    상태 '확인됨' = 시설·사업방식·조건이 입력으로 확정되고 의제 목록이 구조화됨. 정렬: 상태 → 확정 수 → 미확정 수 → driver-map 순서"""
    dm, defs = deemed_map(), driver_defs()
    present = {r["id"] for r in rows if not r["영향평가"]}
    sets = {}
    for d in drivers:
        sure, unsure = deemed_sets(d["id"], I, dm)
        sets[d["id"]] = (sure, unsure)
        c = defs.get(d["id"], {})
        known = not I.is_unknown("공사.시설") and UNKNOWN not in I.get("공사.시설") and not I.is_unknown("공사.사업방식") \
            and all(not I.is_unknown(q["키"]) for q in c.get("조건", [])) and not (c.get("세부유형") and I.is_unknown("공사.세부유형"))
        structured = bool(sure or unsure) and not (dm.get(d["id"]) or {}).get("연쇄")
        d["상태"] = "확인됨" if known and structured else "확인 필요"
        d["확정수"], d["미확정수"] = len(sure & present), len(set(unsure) & present - sure)
    drivers.sort(key=lambda d: (d["상태"] != "확인됨", -d["확정수"], -d["미확정수"]))   # 정렬은 안정적이라 동률은 driver-map 순서
    prev = None
    for n, d in enumerate(drivers, 1):
        key = (d["상태"], d["확정수"], d["미확정수"])
        d["순위"], d["동률"], d["선택"] = n, key == prev or (n < len(drivers) and key == (drivers[n]["상태"], drivers[n]["확정수"], drivers[n]["미확정수"])), d["id"] == sel
        prev = key
    return sets


def mark_deemed_by_driver(rows, drivers, sets, sel):
    """항목이 추진법령 인허가로 의제될 수 있으면 '＊의제 가능(○○ 인허가 시, 관계기관 협의 필요)'. 고른 추진법령이 있으면 그것만 본다.
    협의된 사항에 한해 의제되므로(행정기본법 제24~26조) 단정하지 않고, 미확정은 사유와 함께 '확인 필요'로 적는다."""
    use = [d for d in drivers if d["id"] == sel] if sel else drivers
    for r in rows:
        sure = [d for d in use if r["id"] in sets[d["id"]][0]]
        unsure = [(d, sets[d["id"]][1][r["id"]]) for d in use if d not in sure and r["id"] in sets[d["id"]][1]]
        r["의제표시"] = [{"후보": d["id"], "추진법령": d["법령"], "인허가": d["인허가"], "구분": "확정"} for d in sure] + \
                    [{"후보": d["id"], "추진법령": d["법령"], "인허가": d["인허가"], "구분": "미확정", "사유": why} for d, why in unsure]
        r["추진의제"] = list(dict.fromkeys(d["법령"] for d in sure + [u[0] for u in unsure]))
        names = list(dict.fromkeys(d["인허가"] for d in sure))
        if sure:
            who = "추진법령 인허가" if not sel and len(sure) == len(use) and len(use) > 1 else \
                "·".join(names[:2]) + (" 등" if len(names) > 2 else "")
            r["추진의제_표시"] = f"＊의제 가능({who} 시, 관계기관 협의 필요)"
        elif unsure:
            d, why = unsure[0]
            r["추진의제_표시"] = f"＊의제 가능 여부 확인 필요({d['인허가']} 시" + (f", {why}" if why else "") + ")"
        else:
            r["추진의제_표시"] = ""


def work_scope(I):
    v = I.get("공사.구분")
    s = str(v[0]) if v else UNKNOWN
    return {"토목": {"토목"}, "건축": {"건축"}}.get(s, {"토목", "건축"}), s


# ---------- 결과 묶기 ----------
# 공사 중 공통 의무: 사업 내용(입지와 무관)만으로 걸리는 항목을 한 묶음으로 접는다.
COMMON_LAWS = {"도시가스사업법", "토양환경보전법", "매장유산 보호 및 조사에 관한 법률", "건설폐기물의 재활용촉진에 관한 법률", "폐기물관리법", "대기환경보전법", "소음ㆍ진동관리법",
               "산업안전보건법", "중대재해 처벌 등에 관한 법률", "건설기술 진흥법", "건설산업기본법",
               "석면안전관리법", "화재의 예방 및 안전관리에 관한 법률"}


FACILITY_LAW = "시설물의 안전 및 유지관리에 관한 특별법"
CLIENT_LAWS = {"건설기술 진흥법", "시설물의 안전 및 유지관리에 관한 특별법"}


def client_only(item):
    """발주청(재정·민간투자)만 지는 의무: 모든 조건이 사업방식을 보고, 민간 자체사업은 빠진다"""
    if item["법령"] not in CLIENT_LAWS:
        return False
    return all(any(x["키"] == "공사.사업방식" and "민간 자체사업" not in x["값"] and "*" not in x["값"] for x in c.get("입력", []))
               for c in item["조건"])


def is_common(item):
    if item["법령"] not in COMMON_LAWS:
        return False
    for c in item["조건"]:
        for x in c.get("입력", []) + (c.get("행위_조건") or []):
            if x["키"].startswith(("입지.", "이력.")):
                return False
    return True


def art_ids(jo):
    """조문 문자열 맨 앞의 '제N조(의N)'만 (시행령·별표 인용은 무시)"""
    m = re.match(r"\s*(제\d+조(?:의\d+)?)", jo)
    return m.group(1) if m else None


def load_deemed():
    """의제 그래프 → {(법령(공백제거), 조문): [출처 정보]}"""
    p = ROOT / "curated" / "consolidations" / "graph.json"
    out = defaultdict(list)
    if not p.exists():
        return out
    for e in json.loads(p.read_text(encoding="utf-8")):
        src = {"법령": e["법령"], "조문": e["조문"], "제목": e.get("조문제목", ""), "항": e.get("항", "")}
        if " 시 " in e.get("판단", "") and any(h.get("호") == "본문" for h in e.get("항목", [])):
            src["제목"] = e["판단"].split(" 시 ")[0]   # 한 문장짜리 의제: 조문 제목('행위제한 등') 대신 무엇을 받으면 의제되는지('정비구역 행위허가')
        for h in e.get("항목", []):
            for q in h.get("인용", []):
                for jo in q.get("조문", []):
                    out[(re.sub(r"\s+", "", q["법령"]), jo)].append(src)
    return out


def _cond_text(c):
    out = []
    for x in c or []:
        out.append(x if isinstance(x, str) else " ".join(str(v) for v in x.values()) if isinstance(x, dict) else str(x))
    return "; ".join(out)


def summarize_restrictions(rows):
    """landuse_lookup의 행위제한 → 화면용. '규정이 조회되지 않음'은 불가가 아니라 '조회되지 않음'으로 둔다."""
    if rows is None:
        return None
    found, not_found, failed, other = [], defaultdict(list), [], []
    for x in rows:
        if "결과" in x:
            for r in x["결과"]:
                found.append({"지역지구": x.get("지역지구", ""), "용도": x.get("용도", ""), "행위명": x.get("행위명", ""),
                              "행위": r.get("행위", ""), "가능여부": r.get("가능여부", ""),
                              "조건": _cond_text(r.get("조건")), "근거": list(dict.fromkeys(str(b).replace("  ", " ") for b in r.get("근거", [])))})
        elif "조회되지 않음" in str(x.get("상태", "")):
            if x.get("지역지구") not in not_found[x.get("용도", "")]:
                not_found[x.get("용도", "")].append(x.get("지역지구", ""))
        elif str(x.get("상태", "")).startswith("실패"):
            failed.append({"지역지구": x.get("지역지구", ""), "용도": x.get("용도", ""), "행위명": x.get("행위명", ""), "사유": x["상태"]})
        else:
            other.append({"용도": x.get("용도", ""), "지역지구": x.get("이름") or x.get("지역지구", ""), "상태": x.get("상태", "")})
    # 규정이 하나라도 조회된 (지역지구, 용도)는 '조회되지 않음'에서 뺀다(행위명 후보 중 일부만 나온 경우)
    got = {(f["지역지구"], f["용도"]) for f in found}
    nf = {u: [z for z in zs if (z, u) not in got] for u, zs in not_found.items()}
    return {"조회된_규정": found, "조회되지_않음": {u: zs for u, zs in nf.items() if zs}, "실패": failed, "기타": other}


def load_law_status():
    """curated/screening/law-status.json → {법령(공백제거): 시행 예정 판본의 시행일}. 파일이 없거나 못 읽으면 빈 값.
    받는 형식: {"기준일", "법령": {이름: 정보} 또는 [정보]} — 정보는 {"법령"?, "시행일"|"시행일자", "시행예정"?},
    또는 {"법률": 정보, "시행령": 정보, …}. '시행예정'이 없으면 시행일 > 기준일로 판단."""
    try:
        d = json.loads((ROOT / "curated" / "screening" / "law-status.json").read_text(encoding="utf-8"))
        base = str(d.get("기준일") or "")
        rows = d.get("법령") or d.get("항목") or {}
        pairs = rows.items() if isinstance(rows, dict) else [(x.get("법령") or x.get("이름"), x) for x in rows]
        out = {}
        for name, info in pairs:
            if not name or not isinstance(info, dict):
                continue
            subs = [info] + [v for v in info.values() if isinstance(v, dict)] + \
                   [v for l in info.values() if isinstance(l, list) for v in l if isinstance(v, dict)]
            dates = []
            for s in subs:
                day = str(s.get("시행일") or s.get("시행일자") or "")
                pending = s.get("시행예정", s.get("시행_예정"))
                if pending is None:
                    pending = bool(day and base and day.replace("-", "") > base.replace("-", ""))
                if pending and pending != "아니오":
                    dates.append(day or (pending if isinstance(pending, str) else ""))
            if dates:
                out[re.sub(r"\s+", "", str(name))] = min(filter(None, dates), default="")
        return out
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def lookup_status(I, raw, form):
    """입지 자동조회 상태: 조회됨 / 일부 / 조회 불가·실패(입지 모름). 키 값은 다루지 않는다."""
    auto_keys = [i["키"] for i in form["항목"] if "자동조회" in str(i.get("입력방식", "")) and "조회불가" not in str(i.get("입력방식", ""))]
    nolook = [i["키"] for i in form["항목"] if "조회불가" in str(i.get("입력방식", ""))]
    given = [k for k in auto_keys if not I.is_unknown(k)]
    unk = [k for k in auto_keys if I.is_unknown(k)]
    st, notes = "", []
    for name in ("입지자동조회", "자동조회"):
        cand = raw.get(name)
        if isinstance(cand, dict):
            if cand.get("상태") and not st:
                st = str(cand["상태"])
            if isinstance(cand.get("주의"), list):
                notes += [str(x) for x in cand["주의"]]
    if not st:
        if not given:
            st = "조회 안 함 — 입지 값이 하나도 없음"
        elif unk:
            st = f"일부 값만 있음({len(given)}/{len(auto_keys)})"
        else:
            st = "값이 모두 있음"
    failed = (not given) or st.startswith(("조회 불가", "조회 실패", "조회 안 함"))
    ex = raw.get("입지자동조회") if isinstance(raw.get("입지자동조회"), dict) else {}
    return {"상태": st, "자동조회_키수": len(auto_keys), "값있음": len(given), "모름": len(unk),
            "모름_키": unk, "조회불가_키": nolook, "입지모름_경고": failed, "주의": notes[:5],
            "공급자": ex.get("공급자") or {}, "미매핑_지역지구": ex.get("미매핑_지역지구") or [],
            "정보성_지역지구": ex.get("정보성_지역지구") or [], "호출": ex.get("호출") or {},
            "행위제한": summarize_restrictions(raw.get("행위제한"))}


def split_by_stage(it):
    """한 항목의 조건들이 서로 다른 단계(착공 전 / 시공 중 등)에 속하면 단계마다 항목을 나눈다(그 단계 조건의 인허가 이름만)."""
    stages = list(dict.fromkeys(c.get("단계") or it.get("단계") for c in it["조건"]))
    if len(stages) < 2 or it.get("영향평가"):   # 영향평가는 평가단계(1-2·2-1)로 나누므로 여기서 쪼개지 않는다
        return [it]
    out = []
    for s in stages:
        cs = [c for c in it["조건"] if (c.get("단계") or it.get("단계")) == s]
        names = list(dict.fromkeys(c["이름"] for c in cs if c.get("이름"))) or it["인허가"]
        out.append({**it, "조건": cs, "인허가": names, "단계": s})
    return out


def screen(raw, merged=None, form=None):
    merged = merged or json.loads(Path(MERGED).read_text(encoding="utf-8"))
    form = form or json.loads(Path(FORM).read_text(encoding="utf-8"))
    fkeys = {i["키"] for i in form["항목"]}
    finfo = {i["키"]: i for i in form["항목"]}
    I = Inputs(raw, fkeys)
    compute_derived(I)
    scope, scope_s = work_scope(I)

    recs, excluded = [], []
    focus = load_focus()
    for it in (v for it0 in merged["항목"] for v in split_by_stage(it0)):
        if not (set(it.get("공사구분") or ["토목", "건축"]) & scope):
            continue
        g, why, unk, ver, cond = eval_item(I, it)
        if it.get("연동판정") and g != "없음":   # S15a-2: 다른 판정 대상(예: 환경영향평가 제22조)에 연동 — 그쪽이 규모 미달이면 같이 빠지고, 검토 필요면 같은 수준
            lk = [(RANK[eval_item(I, y)[0]], eval_item(I, y)) for y in merged["항목"] if any(y["id"].startswith(pf) for pf in it["연동판정"])]
            best = max(lk, key=lambda t: t[0], default=None)
            if best and best[1][0] in ("없음", "미달"):
                g, why, unk, ver = "미달", ["연동 대상 규모 미달: " + (best[1][1][0] if best[1][1] else "해당 없음")], [], []
            elif best and best[1][0] == "검토 필요":
                unk = sorted(set(unk) | set(best[1][2]))
        small = ""   # 파생 판정이 '아니오'인 것은 규모 미달 제외로 남긴다
        if g == "없음" and [str(v) for v in I.get("공사.유해위험방지계획서대상")] == ["아니오"] and any(
                x["키"] == "공사.유해위험방지계획서대상" for c in it["조건"] for x in c.get("입력", [])):
            small = I.note["공사.유해위험방지계획서대상"]
            g, why, cond = "미달", [small], it["조건"][0]
        if g == "없음":
            continue
        # 경관법 제28조는 건축물 심의: 공사 구분을 모르면 단정하지 않는다
        if g == "해당" and it["법령"] == "경관법" and art_ids(it["조문"]) == "제28조" and scope_s == UNKNOWN:
            g, unk = "검토 필요", ["공사.구분"]
            why = why + ["미확인: 구분"]
        rec = {"법령": it["법령"], "인허가": it["인허가"], "종류": it["종류"], "조문": it["조문"], "등급": g,
               "이유": why, "확인사항": it.get("확인사항") or [], "제외·예외": it.get("제외·예외") or [],
               "원문": (it.get("원문") or [""])[0], "id": it["id"], "확인키": unk,
               "해당행위": small or act_text(I, cond, unk, excluded=g == "미달", item=it),
               "중점": bool(focus & ({it["id"]} | set(it.get("출처") or []))),
               "요건확인": [SPECIAL_VER[it["id"]] if it["id"] in SPECIAL_VER and v.startswith("기준: ") else v for v in ver],
               "영향평가": bool(it.get("영향평가"))}
        rec["단계"], rec["시기"], rec["시기확인"] = cond_timing(it, cond)
        rec["비용산출근거"] = cost_basis_of(it)
        rec["평가단계"] = cond_assess(it, cond) if rec["영향평가"] else []
        rec["조문링크"] = [{"표시": a, "법령": b, "조": c, "url": d} for a, b, c, d in jo_refs(it["법령"], it["조문"])]
        if g == "미달":
            excluded.append(rec)
            continue
        recs.append((it, rec))

    # 의제 표시: 이 항목을 다른 허가가 갈음할 수 있는지 (그 허가도 결과에 있을 때만)
    deemed = load_deemed()
    present = {(re.sub(r"\s+", "", r["법령"]), art_ids(r["조문"])) for _, r in recs}
    for it, r in recs:
        a = art_ids(r["조문"])
        srcs = deemed.get((re.sub(r"\s+", "", r["법령"]), a), []) if a else []
        seen, lst = set(), []
        for s in srcs:
            key = (re.sub(r"\s+", "", s["법령"]), s["조문"])
            if key in present and key != (re.sub(r"\s+", "", r["법령"]), a) and key not in seen:
                seen.add(key)
                lst.append(f"{s['법령']} {s['조문']}{s['항']}({s['제목']})")
        r["의제"] = lst

    # 키별 빈도 → 검토 필요 항목을 '무엇을 확인하면 풀리는지'로 묶는다(많이 걸린 키 우선)
    kfreq = defaultdict(set)
    for _, r in recs:
        if r["등급"] == "검토 필요":
            for k in r["확인키"]:
                kfreq[k].add(r["법령"])
    for it, r in recs:
        civil_cti = it["법령"] == "건설기술 진흥법" and scope_s in ("토목", "둘 다") and it.get("묶음") != "공통 의무 고정"   # 토목은 건진법을 접지 않는다
        if is_common(it) and not r["중점"] and not civil_cti:   # 중점 항목은 공통 묶음에 접지 않는다
            r["구분"] = "공통"
        elif r["등급"] == "해당":
            r["구분"] = "해당"
        elif r["확인키"]:
            r["구분"] = "입력확인"
            r["묶음키"] = max(r["확인키"], key=lambda k: (len(kfreq[k]), k))
        else:
            r["구분"] = "꼭확인"
        # 사업방식을 모르면 발주청 의무는 3번에 법령별 한 줄(화면)
        r["발주청"] = client_only(it) and I.is_unknown("공사.사업방식")
        if r["발주청"]:
            r["구분"], r["묶음키"] = "입력확인", "공사.사업방식"
        elif r["중점"] and r["구분"] == "입력확인":   # 중점 항목은 접힌 3번에 묻지 않는다
            r["구분"] = "꼭확인"
            r.pop("묶음키", None)

    # 시설물안전법이 층수·연면적 미입력만으로 걸리면(소규모 건축) 한 행으로 묶는다(law_rows). 한 구역에 모이게 구분을 맞춘다
    small = [r for _, r in recs if r["법령"] == FACILITY_LAW and r["확인키"] and set(r["확인키"]) <= {"규모.층수", "규모.연면적_m2"}]
    for r in small:
        r["소규모_묶음"] = True
        r["구분"] = "꼭확인" if any(x["중점"] for x in small) else "입력확인"
        if r["구분"] == "꼭확인":
            r.pop("묶음키", None)
        else:
            r["묶음키"] = r["확인키"][0]

    # 무인도서 여부를 모르면(미입력·모름) 무인도서법 4건을 한 줄로 묶어 보인다. '예'일 때만 4건을 펼친다(S15a-2)
    isl = [(it, r) for it, r in recs if it["법령"] == ISLAND_LAW and r["구분"] == "입력확인" and r["확인키"] == ["입지.무인도서"]]
    if len(isl) > 1:
        it0, r0 = isl[0]
        r0["인허가"] = [ISLAND_LINE]
        r0["종류"] = ["기타"]
        r0["조문"] = "제10조~제18조"
        r0["조문링크"] = [l for _, r in isl for l in r["조문링크"]]
        r0["확인사항"] = ["무인도서이면 관리유형(절대보전·준보전·이용가능·개발가능)에 따라 행위 제한·허가·개발사업계획 승인 대상이 달라짐"]
        r0["시기"], r0["단계"], r0["시기확인"] = "부지 확정·사업계획 수립 전", "기획·타당성", False
        r0["해당행위"] = "무인도서에서 시행하는 경우"
        r0["요건확인"], r0["제외·예외"], r0["의제"] = [], [], []
        drop = {id(r) for _, r in isl[1:]}
        recs = [(it, r) for it, r in recs if id(r) not in drop]

    drivers = driver_candidates(I)
    sel = raw.get("선택추진법령") or (raw.get("답") or {}).get("선택추진법령") or ""
    sel = sel[0] if isinstance(sel, list) and sel else sel
    sel = sel if any(d["id"] == sel for d in drivers) else ""   # 후보에 없는 값은 무시
    sets = rank_drivers(I, drivers, [x for _, x in recs], sel)
    mark_deemed_by_driver([x for _, x in recs] + excluded, drivers, sets, sel)

    pending = load_law_status()
    for r in [x for _, x in recs] + excluded:
        name, marks = re.sub(r"\s+", "", r["법령"]), []
        for kind in ("", "시행령", "시행규칙"):   # 시행령·시행규칙은 조문에 인용된 경우만
            if kind in r["조문"] and name + kind in pending:
                marks.append(f"{kind + ' ' if kind else ''}시행일 {pending[name + kind] or '미상'}")
        if marks:
            r["시행예정"] = f"시행 예정 판본({', '.join(marks)})"

    items = [r for _, r in recs]
    by_law = lambda rs: sorted({r["법령"] for r in rs})
    summary = {
        "법령수": len(by_law(items)), "항목수": len(items),
        "해당_법령": len(by_law([r for r in items if r["구분"] == "해당"])),
        "해당_항목": sum(1 for r in items if r["구분"] == "해당"),
        "꼭확인_법령": len(by_law([r for r in items if r["구분"] == "꼭확인"])),
        "꼭확인_항목": sum(1 for r in items if r["구분"] == "꼭확인"),
        "입력확인_법령": len(by_law([r for r in items if r["구분"] == "입력확인"])),
        "입력확인_항목": sum(1 for r in items if r["구분"] == "입력확인"),
        "입력확인_칸수": len({r["묶음키"] for r in items if r["구분"] == "입력확인"}),
        "공통_법령": len(by_law([r for r in items if r["구분"] == "공통"])),
        "공통_항목": sum(1 for r in items if r["구분"] == "공통"),
        "첫화면_법령": len(by_law([r for r in items if r["구분"] in ("해당", "꼭확인")])),
        "의제표시_항목": sum(1 for r in items if r["의제"]),
        "규모미달_제외_항목": len(excluded),
    }
    # 하위 호환(S3 형식): 법령 단위 목록
    law_map = defaultdict(lambda: {"등급": "검토 필요", "항목": []})
    for r in items:
        L = law_map[r["법령"]]
        L["항목"].append(r)
        if r["등급"] == "해당":
            L["등급"] = "해당"
    laws = [{"법령": n, **L} for n, L in sorted(law_map.items(), key=lambda t: (t[1]["등급"] != "해당", t[0]))]
    groups = defaultdict(list)
    for r in items:
        if r["구분"] == "입력확인":
            groups[r["묶음키"]].append(r)
    gl = []
    for k, rs in sorted(groups.items(), key=lambda t: (-len(by_law(t[1])), t[0])):
        fi = finfo.get(k, {})
        gl.append({"키": k, "질문": fi.get("질문") or (I.note.get(k) or k), "확인처": fi.get("확인처", ""),
                   "입력방식": fi.get("입력방식", "계산" if k.startswith(("파생.", "공사.")) and k in I.note else ""),
                   "법령수": len(by_law(rs)), "항목": rs})
    result = {
        "사업명": raw.get("사업명", ""), "주소": raw.get("주소", "") or (raw.get("답") or {}).get("기본.사업지주소", "") or raw.get("기본.사업지주소", ""), "공사구분": scope_s,
        "자동조회": lookup_status(I, raw, form),
        "요약": summary, "항목": items, "입력확인_묶음": gl, "법령": laws, "제외": excluded,
        "추진법령": drivers, "추진법령_시설미정": I.is_unknown("공사.시설"), "선택추진법령": sel,
        "추진법령후보": [{"id": d["id"], "순위": d["순위"], "상태": d["상태"], "확정수": d["확정수"], "미확정수": d["미확정수"], "동률": d["동률"]} for d in drivers],
        "세부유형_모름": I.is_unknown("공사.세부유형") and any(set(I.get("공사.시설")) & set(s) for s in sub_type_facilities()),
        "단계": STAGES,
        "영향평가": [{"법령": r["법령"], "인허가": r["인허가"], "조문": r["조문"], "id": r["id"], "평가단계": r["평가단계"],
                  "판정": "규모 미달" if r["등급"] == "미달" else r["등급"]}
                 for r in items + excluded if r["영향평가"]],
        "입력_출처": {k: I.src[k] for k in sorted(I.src)},
        "파생_계산": {k: {"값": I.val[k], "근거": I.note[k]} for k in sorted(I.note)},
        "양식에_없는_키": I.unknown_form_keys,
        "추정": estimate_lines(raw, I),
    }
    result["절차도"], result["절차도_안내"] = build_procedures(I, drivers, sel, items)
    result["대항목"] = [{"이름": major, "번호": m,
                      "소항목": [{"번호": no, "이름": name, "id": [x["id"] for x in rs]} for no, name, rs in subs]}
                     for m, major, subs in outline(result)]
    return result


def estimate_lines(raw, I):
    """'이렇게 추정했습니다' 상자 내용. 카드의 `추정`({"항목":[{"이름","값","근거"}], "가정":[문자열]} 또는 문자열 목록)을
    그대로 줄글로 옮기고, 범위로 들어온 규모 칸은 자동으로 덧붙인다(estimate.py가 없어도 범위만으로 표시)."""
    lines, e = [], raw.get("추정")
    if isinstance(e, dict):
        for it in e.get("항목") or []:
            if isinstance(it, dict):
                t = f"{it.get('이름', '')}: {it.get('값', '')}"
                if it.get("근거"):
                    t += f" — {it['근거']}"
                lines.append(t)
            else:
                lines.append(str(it))
        lines += [str(x) for x in (e.get("가정") or [])]
    elif isinstance(e, list):
        lines += [str(x) for x in e]
    have = " ".join(lines)
    for k in sorted(I.val):
        r = I.rng(k) if k.startswith("규모.") else None
        if r and k not in have and k.split(".")[1].split("_")[0] not in have:
            lines.append(f"{k}: 추정 {r[0]:g}~{r[1]:g}{unit_of(k)}")
    return lines


# ---------- 출력 ----------
def esc(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def cut(s, n):
    s = str(s)
    return s if len(s) <= n else s[:n - 1] + "…"


def scrub(t):
    """내부 파일·용어 노출 제거(laws/ 경로, zone-map, factors)"""
    t = re.sub(r"\s*\([^()]*(?:zone-map|laws/|factors)[^()]*\)", "", str(t))
    t = re.sub(r"\s*[—-]\s*[^;/]*(?:laws/|factors)[^;/]*", "", t)
    return t.strip()


def art_head(x):
    """조문 문자열의 첫 조항: '제4조제1항, 같은 법 시행령 …' → '제4조제1항'"""
    return str(x).split(",")[0].strip()


def deemed_names(r):
    """이 항목을 갈음하는 허가 이름 두 개까지(같은 이름은 한 번)"""
    names = [m.group(1) if (m := re.search(r"\(([^()]+)\)\s*$", x)) else x for x in r["의제"]]
    return list(dict.fromkeys(names))[:2]


def deemed_text(r):
    """의제 표시: '＊의제 가능(건축허가 시, 관계기관 협의 필요)' — 협의된 사항에 한해 의제되므로 단정하지 않는다"""
    return "; ".join(f"＊의제 가능({name} 시, 관계기관 협의 필요)" for name in deemed_names(r))


def deemed_lines(r):
    """＊의제 줄: 추진법령 기준 표시 + 이 결과의 다른 허가가 갈음하는 표시(같은 허가를 두 번 적지 않는다)"""
    first = r.get("추진의제_표시", "")
    out = [first] if first else []
    return out + [f"＊의제 가능({name} 시, 관계기관 협의 필요)" for name in deemed_names(r) if name[:4] not in first]


ISLAND_LAW = "무인도서의 보전 및 관리에 관한 법률"
ISLAND_LINE = "무인도서에서 시행하면: 관리유형 확인·행위제한·허가·개발사업계획 승인(무인도서법 제10~18조)"
COST_FILE = ROOT / "curated" / "screening" / "cost-basis.json"
_COST = None


def cost_basis_of(it):
    """항목에 연결된 비용산출근거 → [{기준, 이름, 적용, 링크}] (cost-basis.json의 표시명·행정규칙 링크). 연결이 없으면 []"""
    global _COST
    if _COST is None:
        try:
            _COST = {x["id"]: x for x in json.load(open(COST_FILE, encoding="utf-8"))["항목"]}
        except (OSError, ValueError):
            _COST = {}
    out = []
    for c in it.get("비용산출근거") or []:
        b = _COST.get(c["기준"])
        if b:
            out.append({"기준": c["기준"], "이름": b.get("표시명") or b["명칭"], "칸": b.get("칸표시") or b["명칭"], "적용": c.get("적용", ""),
                        "링크": (b.get("행정규칙") or {}).get("링크", ""), "확인필요": str(b.get("현행확인", "")).startswith("확인 필요")})
    return out


def cost_text(c):
    """'비용산출근거' 칸의 한 줄: 이름(번호·시행일) — 적용"""
    return c["칸"] + (" ※" if c.get("확인필요") else "")


COST_NOTE = "※ 표준품셈(산업통상부 소관) 계열은 고시 번호 확인 필요"


def timing_text(r):
    """'시기' 줄: 법정 시기 + (시기 확인 필요)"""
    t = r.get("시기") or ""
    return t + (" (시기 확인 필요)" if t and r.get("시기확인") else "") if t else ("시기 확인 필요" if r.get("시기확인") else "")


def duty_names(r):
    """'해야 할 것': 인허가·의무 이름 + 종류(허가/신고/협의/심의/계획 제출 …)"""
    out = []
    for n in r["인허가"]:
        kinds = [("계획 제출" if "계획" in n else "의무") if k == "기타" else k for k in r["종류"]]
        kinds = [k for k in dict.fromkeys(kinds) if k not in n]
        out.append(f"{n} [{'·'.join(kinds)}]" if kinds else n)
    return out


def check_text(s):
    s = re.sub(r"규모 확인\(수치 후보는.*?구조화되지 않음\)\.?\s*", "", str(s))
    s = re.sub(r"\s*\(규모 확인\)", "", s)
    return scrub(s).strip(" .;")


def law_rows(rs):
    """같은 법령 안에서 '해야 할 것'이 같은 행을 묶는다 → [(법령, [행])], 중점 항목이 있는 법령·행 먼저"""
    laws = {}
    n_small = sum(1 for r in rs if r.get("소규모_묶음"))
    small_name = f"16층 이상 또는 연면적 3만㎡ 이상이면: 설계도서 제출·안전점검 등 {n_small}건"
    for r in sorted(rs, key=lambda r: (not r.get("중점"), r["법령"], r["조문"])):
        names = (small_name,) if r.get("소규모_묶음") else tuple(dict.fromkeys(duty_names(r)))
        L = laws.setdefault(r["법령"], {"행": {}, "중점": False, "시행예정": []})
        L["중점"] |= bool(r.get("중점"))
        if r.get("시행예정"):
            L["시행예정"] += [x for x in r["시행예정"][r["시행예정"].index("(") + 1:-1].split(", ") if x not in L["시행예정"]]
        row = L["행"].setdefault(names, {"해야": list(names), "중점": False, "조문": [], "행위": [], "확인": [], "예외": [], "의제": [], "시기": [], "비용": [], "키": set(), "절차": []})
        row["중점"] |= bool(r.get("중점"))
        row["확인필요"] = row.get("확인필요", True) and r.get("구분") == "꼭확인"
        row["키"] |= {(norm_law(x["법령"]), x["조"], jo_hang(x.get("표시", "")) or "") for x in r["조문링크"] if x.get("조")}
        row["절차"] += [t for t in r.get("절차단계", []) if t not in row["절차"]]
        ver = [v for v in r["요건확인"] if v != "규모 기준 원문 확인"]
        refs = [(x["표시"], x["법령"], x["조"], x["url"]) for x in r["조문링크"]] or [(art_head(r["조문"]), r["법령"], "", "")]
        for key, vals in (("조문", refs), ("행위", r["해당행위"].split(", ") if "(기준" not in r["해당행위"] and " — " not in r["해당행위"] else [r["해당행위"]]),
                          ("확인", [check_text(v) for v in ver + r["확인사항"]]), ("예외", r["제외·예외"]),
                          ("의제", deemed_lines(r)), ("시기", [timing_text(r)]), ("비용", [cost_text(c) for c in r.get("비용산출근거", [])])):
            row[key] += [v for v in dict.fromkeys(vals) if v and v not in row[key]]
    out = []
    for name, L in sorted(laws.items(), key=lambda t: (not t[1]["중점"], t[0])):
        head = name + (f" — 시행 예정 판본({', '.join(L['시행예정'])})" if L["시행예정"] else "")
        out.append((head, list(L["행"].values())))
    return out


def cells(row):
    """5칸: 해야 할 것 / 조문 / 해당 행위·규모 / 확인할 것 / 비용산출근거(빈 칸 가능) — 각 칸은 줄 목록"""
    do = [("[확인 필요] " if row.get("확인필요") else "") + ("[중점] " if row["중점"] else "") + n for n in row["해야"]]
    do += [cut("시기: " + x, 100) for x in row["시기"][:2]] + [x if x.startswith("＊") else f"({x})" for x in row["의제"][:2]]
    art = row["조문"][:6] + ([(f"외 {len(row['조문']) - 6}개 조항", "", "", "")] if len(row["조문"]) > 6 else [])
    chk = [cut(x, 110) for x in row["확인"][:2]]
    if row["예외"]:
        arts = list(dict.fromkeys(re.findall(r"제\d+조(?:의\d+)?(?:제\d+항)?", " ".join(row["예외"]))))
        chk.append("예외: " + (", ".join(arts[:3]) if arts else "있음, 원문 확인"))
    return do, art, [cut("; ".join(row["행위"]), 160)], chk or ["-"], [cut(x, 120) for x in row["비용"][:2]]


COLS = ("해야 할 것", "조문", "해당 행위·규모", "확인할 것", "비용산출근거")   # 마지막 칸은 비어 있을 수 있다


STAGES = ["기획·타당성", "설계·인허가", "착공 전", "시공 중", "준공·유지관리"]


def stage_sections(items):
    """1·2번(해당·확인 필요) 항목 → (행정계획 단계 영향평가, 사업·설계 단계 영향평가), [(단계, 목록)].
    영향평가는 3번·공통에서 빼지 않는다. 한 제도가 두 단계에 걸치면(조건 분기) 두 목록에 모두 둔다."""
    first = [x for x in items if x["구분"] in ("해당", "꼭확인")]
    assess = [x for x in first if x["영향평가"]]
    plan = [x for x in assess if "행정계획" in x["평가단계"]]
    project = [x for x in assess if "사업·설계" in x["평가단계"]]
    return (plan, project), [(s, [x for x in first if x["단계"] == s and not x["영향평가"]]) for s in STAGES]


def under_names(ex):
    """영향평가 중 규모 미달 → 이름만 한 줄"""
    names = dict.fromkeys(e["인허가"][0] for e in ex if e["영향평가"])
    return "규모 미달: " + ", ".join(names) if names else ""


def law_table(rs, level=3):
    """법령마다 소제목 + 표"""
    o = []
    for head, rows in law_rows(rs):
        o += [f"{'#' * level} {head}", "", "| " + " | ".join(COLS) + " |", "|---|---|---|---|---|"]
        o += ["| " + " | ".join("<br>".join(md_ref(x) if isinstance(x, tuple) else esc(x) for x in c) for c in cells(row)) + " |" for row in rows]
        o.append("")
    return o


def excluded_rows(ex):
    """규모 미달 제외: (법령, 해야 할 것, 조문)마다 한 줄"""
    out = {}
    for e in sorted(ex, key=lambda e: (e["법령"], e["조문"])):
        k = (e["법령"] + (" — " + e["시행예정"] if e.get("시행예정") else ""), "; ".join(duty_names(e)), art_head(e["조문"]))
        v = out.setdefault(k, [])
        if e["해당행위"] not in v:
            v.append(e["해당행위"])
    return [(*k, cut(" / ".join(v), 200)) for k, v in out.items()]


PPP_LAW = "사회기반시설에 대한 민간투자법"


CLIENT_SHORT = {"건설기술 진흥법": ("건진법", "기본계획·설계심의·건설사업관리"),
                "시설물의 안전 및 유지관리에 관한 특별법": ("시설물안전법", "설계도서 제출·안전점검")}


def client_lines(folded):
    """발주청 의무 → 법령별 한 줄"""
    out = []
    for law, (short_name, examples) in CLIENT_SHORT.items():
        rs = [x for x in folded if x["법령"] == law]
        if not rs:
            continue
        names = " ".join(n for x in rs for n in x["인허가"])
        focus = [w for w, key in (("DFS", "DFS"), ("설계 VE", "VE")) if key in names]
        day = next((" — " + x["시행예정"] for x in rs if x.get("시행예정")), "")
        out.append(f"공공 발주이면: {short_name} 발주청 의무 {len(rs)}건 — {'·'.join(focus + [examples])} 등{day}")
    return out


def fold_lines(groups):
    """사업방식을 모를 때 민간투자법 절차·발주청 의무는 한 줄로(화면만; JSON 항목은 그대로) → (줄 목록, 남은 묶음)"""
    folded, client, rest = [], [], []
    for g in groups:
        keep = []
        for x in g["항목"]:
            (folded if x["법령"] == PPP_LAW and "공사.사업방식" in x["확인키"] else client if x.get("발주청") else keep).append(x)
        if len(keep) == len(g["항목"]):
            rest.append(g)
        elif keep:
            rest.append({**g, "항목": keep, "법령수": len({x["법령"] for x in keep})})
    lines = client_lines(client)
    if not folded:
        return lines, rest
    arts = sorted({a for x in folded if "시행령" not in x["조문"] for a in [art_ids(x["조문"])] if a},
                  key=lambda a: [int(n) for n in re.findall(r"\d+", a)])
    span = f"{arts[0]}~{arts[-1]}" if len(arts) > 1 else "".join(arts)
    day = next((" — " + x["시행예정"] for x in folded if x.get("시행예정")), "")
    return lines + [f"민간투자사업이면: 대상사업 지정·적격성조사·실시협약·실시계획 승인 등 — 민간투자법 {span}{day}"], rest


def head_lines(r):
    """상단 공통 정보(md·HTML 공통): 사업지/공사 구분/입지 상태, 추정(3줄), 입지 미확인 한 줄, 조회 주의"""
    A = r["자동조회"]
    meta = ([f"사업지 {r['주소']}"] if r["주소"] else []) + [f"공사 구분 {r['공사구분']}"]
    st = A["상태"].split(" — ")[0] if A["상태"] else ""
    meta.append(f"입지 조회 {st}" + (f"(미확인 {A['모름']}항목)" if A["모름"] and not A["입지모름_경고"] else ""))
    warn = "입지 미확인 — 입지로 걸리는 법령은 '추가 확인 시 판정'에 포함. 토지이음 토지이용계획확인서로 확인 필요." if A["입지모름_경고"] else ""
    return meta, (r.get("추정") or [])[:3], warn, list(dict.fromkeys(("토지이음 토지이용계획확인서와 대조 필요. 조회에 없는 지역·지구는 '아니오'로 처리됨." if "자동 조회 값" in x else scrub(x)) for x in A["주의"]))[:2]


# ---------- 대항목 4개 → 소항목. 번호·순서는 여기 한 곳 ----------
PLAN_ASSESS, PROJ_ASSESS = "영향평가·협의 — 행정계획 단계", "영향평가·협의 — 사업·설계 단계"
MAJORS = [("계획", ["추진법령", PLAN_ASSESS, "기획·타당성"]),
          ("설계", [PROJ_ASSESS, "설계·인허가"]),
          ("공사", ["착공 전", "시공 중"]),
          ("기타", ["준공·유지관리", "공통 의무", "추가 확인 시 판정", "규모 미달 제외"])]


def outline(r):
    """[(대항목 번호, 이름, [(소항목 번호, 이름, 항목 목록)])] — 추진법령은 후보, 규모 미달은 제외 목록"""
    items = r["항목"]
    (plan, project), stages = stage_sections(items)
    body = {"추진법령": r["추진법령"], PLAN_ASSESS: plan, PROJ_ASSESS: project, **dict(stages),
            "공통 의무": [x for x in items if x["구분"] == "공통"],
            "추가 확인 시 판정": [x for x in items if x["구분"] == "입력확인"], "규모 미달 제외": r["제외"]}
    return [(m, major, [(f"{m}-{n}", name, body[name]) for n, name in enumerate(subs, 1)])
            for m, (major, subs) in enumerate(MAJORS, 1)]


def sub_title(no, name):
    return f"{no}. {name}" + ("(주된 인허가)" if name == "추진법령" else "")


def summary_rows(r):
    out = []
    for m, major, subs in outline(r):
        for no, name, rs in subs:
            if name == "규모 미달 제외":
                continue
            need = sum(1 for x in rs if x.get("구분") == "꼭확인")
            note = {"추진법령": "후보 — 사업 근거법 확인", "공통 의무": "폐기물·비산먼지·소음·산안·건설기술 등",
                    "추가 확인 시 판정": "모르는 항목 확인 후 판정"}.get(name, f"확인 필요 {need}건 포함")
            out.append((f"{major} {no}. {name}", len({x["법령"] for x in rs}), len(rs), note if rs else "-"))
    return out


EXCLUDED_COLS = ("법령 · 해야 할 것", "조문", "해당 행위·규모")


def excluded_table_rows(ex):
    return [(f"{law} · {duty}", art, act) for law, duty, art, act in excluded_rows(ex)]


def render_lookup_detail(A):
    """입지 조회 상세: 미지정 지역지구·참고·행위제한"""
    if not (A["미매핑_지역지구"] or A["정보성_지역지구"] or A["행위제한"] is not None):
        return []
    o = ["## 입지 조회 상세", ""]
    if A["미매핑_지역지구"]:
        o += ["### 기타 지역·지구 (근거 법령 별도 확인)", "", "| 이름 | 코드 | 저촉여부 |", "|---|---|---|"]
        o += [f"| {esc(x.get('이름',''))} | {esc(x.get('코드',''))} | {esc(x.get('저촉여부',''))} |" for x in A["미매핑_지역지구"]]
        o.append("")
    if A["정보성_지역지구"]:
        o += ["### 참고 지역·지구", "", "| 지역지구 | 설명 | 근거 |", "|---|---|---|"]
        o += [f"| {esc(x.get('이름',''))} | {esc(x.get('설명',''))} | {esc(cut(scrub(x.get('근거','')), 160))} |" for x in A["정보성_지역지구"]]
        o.append("")
    H = A["행위제한"]
    if H is not None:
        o += ["### 행위제한", "", "미조회 항목은 불가·허용이 아니라 토지이음에서 확인 필요.", ""]
        if H["조회된_규정"]:
            o += ["| 지역지구 | 용도(행위명) | 가능여부 | 조건 | 근거 |", "|---|---|---|---|---|"]
            for f in sorted(H["조회된_규정"], key=lambda f: (f["지역지구"], f["용도"], f["행위명"])):
                nm = f["용도"] + (f"({f['행위명']})" if f["행위명"] and f["행위명"] != f["용도"] else "")
                o.append(f"| {esc(f['지역지구'])} | {esc(nm)} | {esc(f['가능여부'] or '-')} ({esc(f['행위'])}) | {esc(f['조건'] or '-')} | {esc(cut('; '.join(f['근거']) or '-', 200))} |")
            o.append("")
            seen = defaultdict(set)
            for f in H["조회된_규정"]:
                seen[(f["지역지구"], f["용도"], f["행위명"])].add(f["가능여부"])
            if any(len(v) > 1 for v in seen.values()):
                o += ["가능·금지가 함께 나오면 호·목별 결과가 섞인 것. 근거 조항으로 용도 분류 확인.", ""]
        for u, zs in H["조회되지_않음"].items():
            o.append(f"- 미조회, 토지이음 확인 ({esc(u)}): " + ", ".join(esc(z) for z in zs))
        if H["실패"]:
            o.append(f"- 조회 실패 {len(H['실패'])}건, 재실행 필요: " + ", ".join(esc(f"{x['지역지구']}·{x['행위명']}") for x in H["실패"][:10]))
        for x in H["기타"]:
            o.append(f"- {esc(x['용도'] or '-')} {esc(x['지역지구'])}: {esc(x['상태'])}")
        o.append("")
    return o


# ---------- 법정 절차도(S15b): 선택한(또는 1순위 제안) 추진법령 후보 → 절차 파일 ----------
PROC_DIR = ROOT / "curated" / "screening" / "procedures"
JO_RE = re.compile(r"제\d+조(?:의\d+)?")


@lru_cache(maxsize=1)
def load_procedures():
    """절차 파일 전체(idea 산출). 읽을 수 없거나 단계가 없는 파일은 건너뛴다."""
    out = []
    for p in sorted(PROC_DIR.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and isinstance(d.get("단계목록"), list) and d["단계목록"]:
            out.append(d)
    return out


def proc_candidates(p):
    """절차 파일이 연결된 추진법령 후보 id(배열. 문자열·추진법령_후보_추가도 받아 준다)"""
    ids = []
    for v in (p.get("추진법령_후보"), p.get("추진법령_후보_추가")):
        ids += [x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str)]
    return ids


def cond_applies(cond, I):
    """적용조건 {사업방식:[…]} — 없으면 전체. 사업방식을 모르면 남긴다(빠짐 방지)"""
    biz = cond.get("사업방식") if isinstance(cond, dict) else None
    if not biz or I.is_unknown("공사.사업방식"):
        return True
    return bool(set(I.get("공사.사업방식")) & set(biz))


def proc_key(law, jo):
    m = JO_RE.search(str(jo))
    return (norm_law(law), m.group()) if m else None


def proc_ref(law, jo):
    """근거 {법령, 조문} → {"표시","법령","조","url"} (조문 원문이 없는 법령은 url 빈 문자열)"""
    m = JO_RE.search(str(jo))
    a = article(law, m.group()) if m else None
    return {"표시": f"{law} {jo}".strip(), "법령": law, "조": m.group() if m else "", "조문": str(jo), "url": a["url"] if a else ""}


def proc_refs(v):
    """기한 근거(구조 {법령,조문} 또는 그 목록, 옛 문자열) → (링크 목록, 글자 근거)"""
    items = v if isinstance(v, list) else [v] if v else []
    refs = [proc_ref(x["법령"], x["조문"]) for x in items if isinstance(x, dict) and x.get("법령") and x.get("조문")]
    return refs, "; ".join(x for x in items if isinstance(x, str))


HANG_RE = re.compile(r"제\d+조(?:의\d+)?제(\d+)항")


def jo_hang(text):
    m = HANG_RE.search(str(text))
    return m.group(1) if m else None


def proc_match(keymap, law, jo):
    """단계 근거(법령, 조문)에 맞는 결과 항목 [(항목, 키)]. 같은 제N조에서 단계와 항목 양쪽에 항이 적혀 있으면 항까지 같을 때만 연결"""
    k = proc_key(law, jo)
    h = jo_hang(jo)
    return [(it, key) for hh, it, key in keymap.get(k, []) if not h or not hh or h == hh] if k else []


def proc_driver_generic(d):
    """시설 목록이 넓은 범용 후보(도시·군계획시설, 개발행위 등): 시설별 전용 후보가 있으면 제안 기준에서 뒤로 미룬다"""
    return len(driver_defs().get(d["id"], {}).get("시설", [])) >= 8


def procedures_for(cid, I):
    return [p for p in load_procedures() if cid in proc_candidates(p) and cond_applies(p.get("적용조건"), I)]


OWN_LAW_FACILITIES = {"항만·어항·마리나 시설(부두·방파제 등)", "공항·비행장", "산업단지·공장·물류단지", "하천공사(제방·호안 등)", "상수도·하수도",
                      "폐기물·분뇨·가축분뇨 처리시설", "관광·체육·휴양시설", "묘지·산림시설(산지에서 하는 사업)"}   # 시설 자체의 근거법·전용 후보가 있는 시설


def proposal_driver(I, drivers):
    """제안 기준 후보: 순위 순으로 '적용조건에 맞는 절차가 있는' 가장 높은 후보.
    시설 적합성: 사업 시설이 자체 근거법이 있는 시설(항만·산업단지 등)이면 범용 후보(시설 목록이 넓은 도시·군계획시설·개발행위)는 제외"""
    own = bool(set(I.get("공사.시설")) & OWN_LAW_FACILITIES)
    for d in drivers:
        if own and proc_driver_generic(d):
            continue
        if procedures_for(d["id"], I):
            return d["id"], "제안"
    return None, "제안"


def anchor_id(key):
    import hashlib
    return "jo-" + hashlib.md5("|".join(key).encode("utf-8")).hexdigest()[:8]


def build_procedures(I, drivers, sel, items):
    """결과의 '절차도' 목록. 선택한 후보가 없으면 1순위 제안 후보 기준. 절차가 없으면 빈 목록(섹션 숨김).
    단계 근거 조문이 결과 항목과 같은 (법령, 제N조)이면 '연결'(항목 수·앵커)을 달고, 그 항목에도 '절차단계'를 단다."""
    notice, rank = "", 1
    if sel:
        cid, basis = sel, "선택"
    elif drivers:
        cid, basis = proposal_driver(I, drivers)
        rank = next((d["순위"] for d in drivers if d["id"] == cid), 1) if cid else 1
        if cid != drivers[0]["id"]:
            notice = f"{drivers[0]['인허가']}(1순위 제안)의 절차도는 아직 없음"
        if not cid:
            return [], notice
    else:
        return [], ""
    dname = next((d["인허가"] for d in drivers if d["id"] == cid), "")
    keymap = defaultdict(list)   # (법령, 제N조) → [(항|None, 항목, 키)]
    for it in items:
        for x in it.get("조문링크", []):
            if x.get("조"):
                keymap[(norm_law(x["법령"]), x["조"])].append((jo_hang(x.get("표시", "")), it, (norm_law(x["법령"]), x["조"], jo_hang(x.get("표시", "")) or "")))
    out = []
    for p in procedures_for(cid, I):
        names = p.get("주체") if isinstance(p.get("주체"), dict) else {}
        who = lambda k: names.get(k, k) if isinstance(k, str) else ""
        steps = []
        for st in p["단계목록"]:
            if not cond_applies(st.get("적용조건"), I):
                continue
            refs = [proc_ref(g["법령"], g["조문"]) for g in (st.get("근거") or []) if isinstance(g, dict) and g.get("법령") and g.get("조문")]
            links, seen = [], set()
            for r in refs:
                k = proc_key(r["법령"], r["조문"])
                hits = proc_match(keymap, r["법령"], r["조문"])
                if k and hits and (k, r["조문"]) not in seen:
                    seen.add((k, r["조문"]))
                    links.append({"법령": r["법령"], "조": r["조"], "조문": r["조문"], "건수": len({it["id"] for it, _ in hits}), "앵커": anchor_id(hits[0][1])})
            deadlines = []
            for d in st.get("기한") or []:
                if isinstance(d, dict):
                    rr, tx = proc_refs(d.get("근거"))
                    deadlines.append({"값": d.get("값", ""), "기산": d.get("기산", ""), "근거": rr, "근거_글": tx})
            subj = [{"from": who(z.get("from")), "to": who(z.get("to")) if z.get("to") not in (None, "-", "") else "", "조건": z.get("조건", "")}
                    for z in st.get("주체") or [] if isinstance(z, dict)]
            steps.append({"순": st.get("순"), "단계명": st.get("단계명", ""), "단계": st.get("단계", ""), "근거": refs, "주체": subj, "기한": deadlines,
                          "포함내용": list(st.get("포함내용") or []), "구비서류": list(st.get("구비서류") or []),
                          "조건": st.get("조건", ""), "비고": st.get("비고", ""), "확인필요": bool(st.get("확인필요")), "연결": links})
        if steps:
            out.append({"명칭": p.get("명칭", ""), "기준": basis, "기준_추진법령": dname, "기준_순위": rank, "단계": steps, "연계": list(p.get("연계") or [])})
    for pi, pr in enumerate(out):
        for s in pr["단계"]:
            s["앵커"] = f"proc{pi}-s{s['순']}"
            for lk in s["연결"]:
                for it, _ in proc_match(keymap, lk["법령"], lk["조문"]):
                    tag = {"절차": pr["명칭"], "순": s["순"], "앵커": s["앵커"]}
                    if tag not in it.setdefault("절차단계", []):
                        it["절차단계"].append(tag)
    return out, notice


def proc_subject_text(subj):
    return [z["from"] + (f" → {z['to']}" if z["to"] else "") + (f"({z['조건']})" if z["조건"] else "") for z in subj]


def proc_deadline_text(d):
    inner = ", ".join(x for x in [d["기산"]] + [y["표시"] for y in d["근거"]] + ([d["근거_글"]] if d["근거_글"] else []) if x)
    return d["값"] + (f"({inner})" if inner else "")


def proc_title(pr):
    t = f"법정 절차도 — {pr['명칭']}"
    if pr["기준"] == "제안":
        t += " (제안 기준" + (f": {pr['기준_추진법령']}, 후보 {pr['기준_순위']}순위" if pr["기준_순위"] != 1 else "") + ")"
    return t


def proc_summary(pr):
    """접힌 제목 줄: 단계 수 + 주요 기한(숫자가 든 기한 앞 3개)"""
    dl = [d["값"] for s in pr["단계"] for d in s["기한"] if re.search(r"\d", d["값"])]
    short = [cut(re.sub(r"\s+", " ", v), 22) for v in dl[:3]]
    return f"{len(pr['단계'])}단계" + (" · 주요 기한: " + " / ".join(short) if short else "")


PROC_CELL_MAX = 100   # md 표 셀 길이 한도. 넘으면 표 아래 단계별 목록으로 뺀다


def proc_md(r):
    o = []
    if r.get("절차도_안내"):
        o += [f"절차도 안내: {r['절차도_안내']}.", ""]
    for pr in r.get("절차도", []):
        o += [f"## {proc_title(pr)}", "", proc_summary(pr), ""]
        if pr["기준"] == "제안":
            o += [f"추진법령을 아직 고르지 않아 제안 후보({pr['기준_추진법령']}) 기준으로 표시. 후보를 고르면 해당 절차로 바뀜.", ""]
        o += ["| 순 | 단계 | 단계명 | 주체 | 기한 | 근거 | 포함내용·구비서류 |", "|---|---|---|---|---|---|---|"]
        longs = []
        for s in pr["단계"]:
            body = [*s["포함내용"], *(["구비서류: " + ", ".join(s["구비서류"])] if s["구비서류"] else []),
                    *([f"조건: {s['조건']}"] if s["조건"] else []), *([f"비고: {s['비고']}"] if s["비고"] else [])]
            joined = "; ".join(body)
            if len(joined) > PROC_CELL_MAX:
                longs.append((s, body))
                joined = f"{len(body)}개 항목 — 표 아래 '순 {s['순']}' 목록 참조"
            o.append("| " + " | ".join([
                str(s["순"]), esc(s["단계"]), esc(s["단계명"] + (" (확인 필요)" if s["확인필요"] else "")),
                esc("; ".join(proc_subject_text(s["주체"])) or "-"), esc("; ".join(proc_deadline_text(d) for d in s["기한"]) or "-"),
                "<br>".join(md_ref((x["표시"], x["법령"], x["조"], x["url"])) for x in s["근거"]) or "-",
                esc(joined or "-")]) + " |")
        o.append("")
        for s, body in longs:
            o += [f"**순 {s['순']}. {s['단계명']} — 포함내용·구비서류·조건**", ""]
            for b in s["포함내용"]:
                o.append(f"- {b}")
            if s["구비서류"]:
                o += ["- 구비서류:"] + [f"  - {x}" for x in s["구비서류"]]
            o += [f"- 조건: {s['조건']}"] * bool(s["조건"]) + [f"- 비고: {s['비고']}"] * bool(s["비고"]) + [""]
        if pr["연계"]:
            o += ["연계·참고", ""] + [f"- {esc(x)}" for x in pr["연계"]] + [""]
    return o


def proc_html(r):
    o = []
    if r.get("절차도_안내"):
        o.append("<p class=small>절차도 안내: %s.</p>" % _h(r["절차도_안내"]))
    for pr in r.get("절차도", []):
        o.append("<section class=proc><details class=procd><summary><b>%s</b> <span class=small>— %s</span></summary>" % (_h(proc_title(pr)), _h(proc_summary(pr))))
        if pr["기준"] == "제안":
            o.append("<p class=small>추진법령을 아직 고르지 않아 제안 후보(%s) 기준으로 표시. 후보를 고르면 해당 절차로 바뀜.</p>" % _h(pr["기준_추진법령"]))
        o.append("<div class=flow>")
        for n, s in enumerate(pr["단계"]):
            left = "<br>".join(html_ref((x["표시"], x["법령"], x["조"], x["url"])) for x in s["근거"]) or "-"
            left += "".join('<br><a class="jump pj" href="#%s">인허가 결과 %d건 ↓</a>' % (lk["앵커"], lk["건수"]) for lk in s["연결"][:2])
            mid = "<b>%s. %s</b>%s<br><span class=badge>%s</span>" % (_h(s["순"]), _h(s["단계명"]), " <span class=need>확인 필요</span>" if s["확인필요"] else "", _h(s["단계"]))
            mid += "".join("<div class=small>%s</div>" % _h(t) for t in proc_subject_text(s["주체"]))
            rt = []
            for d in s["기한"]:
                parts = ([_h(d["기산"])] if d["기산"] else []) + [html_ref((x["표시"], x["법령"], x["조"], x["url"])) for x in d["근거"]] + ([_h(d["근거_글"])] if d["근거_글"] else [])
                rt.append("<div><b>기한</b> %s%s</div>" % (_h(d["값"]), " <span class=small>(%s)</span>" % ", ".join(parts) if parts else ""))
            if s["포함내용"]:
                rt.append("<ul>%s</ul>" % "".join("<li>%s</li>" % _h(x) for x in s["포함내용"]))
            if s["구비서류"]:
                rt.append("<details><summary>구비서류 %d종</summary><ul>%s</ul></details>" % (len(s["구비서류"]), "".join("<li>%s</li>" % _h(x) for x in s["구비서류"])))
            if s["조건"]:
                rt.append("<div class=small><b>조건</b> %s</div>" % _h(s["조건"]))
            if s["비고"]:
                rt.append("<div class=small><b>비고</b> %s</div>" % _h(s["비고"]))
            o.append('<div class=step id="%s"><div class=pl>%s</div><div class=pm>%s</div><div class=pr>%s</div></div>' % (_h(s["앵커"]), left, mid, "".join(rt)))
            if n < len(pr["단계"]) - 1:
                o.append("<div class=arrow>↓</div>")
        o.append("</div>")
        if pr["연계"]:
            o.append("<p class=small><b>연계·참고</b></p><ul class=small>%s</ul>" % "".join("<li>%s</li>" % _h(x) for x in pr["연계"]))
        o.append("</details></section>")
    return "".join(o)


def driver_line(d):
    """후보 한 줄: '1위 · 확인됨 · 의제 가능 확정 37건, 확인 필요 8건'"""
    return f"{d['순위']}위{'(동률)' if d['동률'] else ''} · {d['상태']} · 의제 가능 {d['확정수']}건" + (f" + 확인 필요 {d['미확정수']}건" if d["미확정수"] else "")


def driver_note(r):
    n = len(r["추진법령"])
    if n:
        pick = next((d for d in r["추진법령"] if d["선택"]), None)
        return ("%d개 후보를 의제 가능 범위가 넓은 순으로 제안. 선택 가능 여부는 사업 요건 확인 필요. %s%s" % (
            n, "세부 유형 모름 — 후보 전부. " if r.get("세부유형_모름") else "",
            f"선택: {pick['인허가']} — 아래 ＊의제는 이 기준." if pick else "하나를 고르면 ＊의제 표시가 그 기준으로 바뀜(CLI: --driver 후보id)."))
    return "시설을 고르면 후보 표시." if r["추진법령_시설미정"] else "이 시설·사업방식의 후보 없음. 사업 근거법 확인 필요."


def link_ref(x, fmt):
    return fmt((x["조"], x["법령"], x["조"], x["url"]))


def driver_md(r, head):
    o = [f"## {head}", "", driver_note(r), ""]
    for d in r["추진법령"]:
        o.append(f"- **{d['인허가']}**{' ◀ 선택' if d['선택'] else ''} — {d['법령']} {link_ref(d['조문'], md_ref)} — {driver_line(d)} [`{d['id']}`]" + (f" ({d['비고']})" if d["비고"] else ""))
        if d["의제대상"]:
            arts = ", ".join(link_ref(x, md_ref) for x in d["의제조항"])
            o += ["", f"  <details><summary>이 인허가로 의제되는 것 — {len(d['의제대상'])}개 법령 (의제 조항 {', '.join(x['조'] for x in d['의제조항'])})</summary>", "",
                  f"  의제 조항 {arts}", ""]
            o += [f"  - {t['법령']} " + "·".join(link_ref(x, md_ref) for x in t["조문"]) for t in d["의제대상"]]
            o += ["", "  </details>"]
    o.append("")
    return o + proc_md(r)


def driver_html(r, head):
    o = ["<h2>%s</h2><p class=small>%s</p><ul>" % (_h(head), _h(driver_note(r)))]
    for d in r["추진법령"]:
        o.append("<li><b>%s</b> — %s %s <span class=small>— %s</span>%s <button type=button class=pick data-driver=\"%s\"%s>%s</button>" % (
            _h(d["인허가"]), _h(d["법령"]), link_ref(d["조문"], html_ref), _h(driver_line(d)),
            _h(" (%s)" % d["비고"]) if d["비고"] else "", _h(d["id"]), " data-selected=1" if d["선택"] else "",
            "선택 해제" if d["선택"] else "이것으로 보기"))
        if d["의제대상"]:
            o.append("<details><summary>이 인허가로 의제되는 것 — %d개 법령</summary><p class=small>의제 조항 %s</p><ul>%s</ul></details>" % (
                len(d["의제대상"]), ", ".join(link_ref(x, html_ref) for x in d["의제조항"]),
                "".join("<li>%s %s</li>" % (_h(t["법령"]), " · ".join(link_ref(x, html_ref) for x in t["조문"])) for t in d["의제대상"])))
        o.append("</li>")
    o.append("</ul>")
    return "".join(o) + proc_html(r)


def section_md(r, no, name, rs):
    S = r["요약"]
    if name == "추진법령":
        return driver_md(r, sub_title(no, name))
    o = [f"## {sub_title(no, name)}", ""]
    if name == "추가 확인 시 판정":
        o += ["항목별 확인 결과가 '예'면 해당, '아니오'면 제외.", ""]
        lines, groups = fold_lines(r["입력확인_묶음"])
        if lines:
            o += [f"- {x}" for x in lines] + [""]
        for g in groups:
            o += [f"<details><summary><b>{esc(g['질문'])}</b> — {g['법령수']}개 법령 · {len(g['항목'])}건"
                  f"{' · 확인처 ' + esc(g['확인처']) if g['확인처'] else ''}</summary>", ""]
            o += law_table(g["항목"], 4) + ["</details>", ""]
        return o if r["입력확인_묶음"] else o + ["없음", ""]
    if name == "공통 의무":
        return o + [f"<details><summary>펼치기 — {S['공통_법령']}개 법령 · {S['공통_항목']}건</summary>", ""] + \
            (law_table(rs) if rs else ["없음", ""]) + ["</details>", ""]
    if name == "규모 미달 제외":
        if not rs:
            return o + ["없음", ""]
        o += [f"<details><summary>펼치기 — {S['규모미달_제외_항목']}건. 규모 입력 오류·합산 규정 시 재확인</summary>", "",
              "| " + " | ".join(EXCLUDED_COLS) + " |", "|---|---|---|"]
        return o + ["| " + " | ".join(esc(x) for x in row) + " |" for row in excluded_table_rows(rs)] + ["", "</details>", ""]
    o += law_table(rs) if rs else ["없음", ""]
    if name == PROJ_ASSESS and under_names(r["제외"]):
        o += [under_names(r["제외"]), ""]
    return o


def cost_note_needed(r):
    return any(c.get("확인필요") for x in r["항목"] for c in x.get("비용산출근거", []))


def render_md(r):
    S = r["요약"]
    meta, est, warn, notes = head_lines(r)
    o = [f"# 인허가 검토 대상 — {r['사업명'] or r['주소'] or '(사업명 없음)'}", "", " · ".join(meta), ""]
    if est:
        o += ["> **추정값**"] + [f"> - {x}" for x in est] + [""]
    if warn:
        o += [f"**{warn}**", ""]
    o += ["| 구분 | 법령 | 항목 | 내용 |", "|---|---|---|---|"]
    o += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in summary_rows(r)]
    o += ["", f"펼쳐 보이는 구역 {S['첫화면_법령']}개 법령. 규모 미달 제외 {S['규모미달_제외_항목']}건.", ""]
    if cost_note_needed(r):
        o += [COST_NOTE, ""]
    for m, major, subs in outline(r):
        o += [f"# {m}. {major}", ""]
        for no, name, rs in subs:
            o += section_md(r, no, name, rs)
    o += render_lookup_detail(r["자동조회"])
    if notes:
        o += ["## 주의", ""] + [f"- {x}" for x in notes] + [""]
    return "\n".join(o)


# ---------- HTML 출력 (외부 CDN·스크립트 없음, 접기는 <details>) ----------
HTML_CSS = """
.lc-result{font-family:"Malgun Gothic","Apple SD Gothic Neo",sans-serif;color:#1f2933;line-height:1.5;font-size:15px}
.lc-result h1{font-size:1.3em;margin:.2em 0 .4em}.lc-result h2{font-size:1.1em;margin:1.3em 0 .4em;padding-bottom:.2em;border-bottom:2px solid #d9e2ec}
.lc-result h3{font-size:1em;margin:1em 0 .4em}
.lc-result table{border-collapse:collapse;width:100%;margin:.4em 0 1em;font-size:.92em}
.lc-result th,.lc-result td{border:1px solid #d9e2ec;padding:.4em .55em;vertical-align:top;text-align:left}
.lc-result th{background:#f0f4f8;white-space:nowrap}
.lc-result table.duty{table-layout:fixed}.lc-result table.duty th:nth-child(1){width:30%}.lc-result table.duty th:nth-child(2){width:15%}.lc-result table.duty th:nth-child(3){width:25%}.lc-result table.duty td{overflow-wrap:anywhere}
.lc-result td.n{text-align:right}
.lc-result .warn{border:1px solid #c53030;background:#fff5f5;color:#9b2c2c;border-radius:6px;padding:.5em .8em;margin:.6em 0}
.lc-result .note{border:1px solid #d9e2ec;background:#f7fafc;border-radius:6px;padding:.4em .8em;margin:.5em 0;font-size:.92em}
.lc-result .est{border-color:#2b6cb0;background:#ebf4ff}
.lc-result details{border:1px solid #d9e2ec;border-radius:6px;margin:.5em 0;padding:.3em .7em;background:#fcfdfe}
.lc-result details>summary{cursor:pointer;font-weight:600;padding:.2em 0}
.lc-result ul{margin:.3em 0 .5em 1.2em;padding:0}
.lc-result .small{color:#52606d;font-size:.9em}
.lc-result a.jo{color:#2b6cb0}
.lc-result button.pick{font:inherit;font-size:.85em;margin-left:.4em;padding:.05em .6em;border:1px solid #2b6cb0;border-radius:4px;background:#fff;color:#2b6cb0;cursor:pointer}
.lc-result button.pick[data-selected]{background:#2b6cb0;color:#fff}
.lc-result details.major{border:0;padding:0;background:none;margin:1.2em 0}
.lc-result details.major>summary{font-size:1.25em;padding:.3em .6em;background:#e2e8f0;border-radius:6px}
.lc-result .flow{margin:.6em 0}
.lc-result .step{display:grid;grid-template-columns:24% 26% 1fr;gap:.6em;border:1px solid #cbd5e1;border-radius:6px;padding:.5em .7em;background:#fff}
.lc-result .step ul{margin:.2em 0;padding-left:1.2em}
.lc-result .arrow{text-align:center;color:#64748b;line-height:1.2}
.lc-result .badge{display:inline-block;font-size:.8em;background:#e2e8f0;border-radius:4px;padding:0 .4em}
.lc-result .need{font-size:.8em;color:#b45309;border:1px solid #b45309;border-radius:4px;padding:0 .3em}
.lc-result .tag{font-size:.6em;color:#475569;border:1px solid #94a3b8;border-radius:4px;padding:0 .4em;vertical-align:middle}
.lc-result .rp{font-size:.85em}
.lc-result tr.hit td{background:#fef9c3}
@media (max-width:700px){.lc-result .step{grid-template-columns:1fr}}
@media print{.lc-result details{border:none}.lc-result details>summary{display:none}}
"""


def _h(x):
    return html_lib.escape(str(x), quote=True)


ANCHORS_USED = set()   # 한 번 그리는 동안 이미 달린 앵커(같은 조문 키는 첫 행에만)


def _html_law_table(rs):
    o = []
    for head, rows in law_rows(rs):
        o.append("<h3>%s</h3><table class=duty><thead><tr>%s</tr></thead><tbody>" % (_h(head), "".join("<th>%s</th>" % c for c in COLS)))
        for row in rows:
            tds = ["<td>%s</td>" % "<br>".join(html_ref(x) if isinstance(x, tuple) else _h(x) for x in c) for c in cells(row)]
            ids = "".join('<span id="%s"></span>' % a for a in (anchor_id(k) for k in sorted(row.get("키", ())))
                          if a not in ANCHORS_USED and not ANCHORS_USED.add(a))
            back = "".join('<br><a class="jump rp" href="#%s">절차도 %s단계 ↑</a>' % (_h(t["앵커"]), _h(t["순"])) for t in row.get("절차", [])[:2])
            tds[0] = tds[0].replace("<td>", "<td>" + ids, 1).replace("</td>", back + "</td>", 1)
            o.append("<tr>%s</tr>" % "".join(tds))
        o.append("</tbody></table>")
    return "".join(o)


def section_html(r, no, name, rs):
    S = r["요약"]
    if name == "추진법령":
        return driver_html(r, sub_title(no, name))
    head = "<h2>%s</h2>" % _h(sub_title(no, name))
    if name == "추가 확인 시 판정":
        o = [head, "<p class=small>항목별 확인 결과가 ‘예’면 해당, ‘아니오’면 제외.</p>"]
        lines, groups = fold_lines(r["입력확인_묶음"])
        o += ["<p>%s</p>" % _h(x) for x in lines]
        for g in groups:
            o.append("<details><summary>%s <span class=small>— %d개 법령 · %d건%s</span></summary>%s</details>" % (
                _h(g["질문"]), g["법령수"], len(g["항목"]), (" · 확인처 " + _h(g["확인처"])) if g["확인처"] else "",
                _html_law_table(g["항목"])))
        return "".join(o) + ("" if r["입력확인_묶음"] else "<p>없음</p>")
    if name == "공통 의무":
        return head + "<details><summary>펼치기 — %d개 법령 · %d건</summary>%s</details>" % (
            S["공통_법령"], S["공통_항목"], _html_law_table(rs) if rs else "<p>없음</p>")
    if name == "규모 미달 제외":
        if not rs:
            return head + "<p>없음</p>"
        rows = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % _h(x) for x in row) for row in excluded_table_rows(rs))
        return head + ("<details><summary>펼치기 — %d건. 규모 입력 오류·합산 규정 시 재확인</summary><table><thead><tr>%s</tr></thead>"
                       "<tbody>%s</tbody></table></details>" % (S["규모미달_제외_항목"], "".join("<th>%s</th>" % c for c in EXCLUDED_COLS), rows))
    body = _html_law_table(rs) if rs else "<p>없음</p>"
    if name == PROJ_ASSESS and under_names(r["제외"]):
        body += "<p class=small>%s</p>" % _h(under_names(r["제외"]))
    return head + body


def render_html(r, standalone=False):
    """결과를 HTML로. 기본은 화면에 끼워 넣는 조각(<style> 포함), standalone=True면 저장·인쇄용 전체 문서."""
    S, A = r["요약"], r["자동조회"]
    ANCHORS_USED.clear()
    meta, est, warn, notes = head_lines(r)
    o = ['<div class="lc-result"><style>%s</style>' % HTML_CSS, "<h1>인허가 검토 대상 — %s</h1>" % _h(r["사업명"] or r["주소"] or "(사업명 없음)"),
         '<p class="small">%s</p>' % _h(" · ".join(meta))]
    if est:
        o.append('<div class="note est"><b>추정값</b><ul>%s</ul></div>' % "".join("<li>%s</li>" % _h(x) for x in est))
    if warn:
        o.append('<div class="warn"><b>%s</b></div>' % _h(warn))
    o.append("<table><thead><tr><th>구분</th><th>법령</th><th>항목</th><th>내용</th></tr></thead><tbody>%s</tbody></table>" % "".join(
        "<tr><td>%s</td><td class=n>%d</td><td class=n>%d</td><td>%s</td></tr>" % (_h(a), b, c, _h(d)) for a, b, c, d in summary_rows(r)))
    o.append('<p class="small">펼쳐 보이는 구역 %d개 법령. 규모 미달 제외 %d건.</p>' % (S["첫화면_법령"], S["규모미달_제외_항목"]))
    if cost_note_needed(r):
        o.append('<p class="small">%s</p>' % _h(COST_NOTE))
    for m, major, subs in outline(r):
        o.append("<details class=major open><summary>%d. %s</summary>%s</details>" % (
            m, _h(major), "".join(section_html(r, no, name, rs) for no, name, rs in subs)))
    o.append(_html_lookup_detail(A))
    if notes:
        o.append("<h2>주의</h2><ul>%s</ul>" % "".join("<li>%s</li>" % _h(x) for x in notes))
    o.append("</div>")
    body = "".join(o)
    if not standalone:
        return body
    return ('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>인허가 검토 대상</title><style>body{max-width:1100px;margin:1.5em auto;padding:0 1em}</style></head><body>" + body + "</body></html>")


def _html_lookup_detail(A):
    if not (A["미매핑_지역지구"] or A["정보성_지역지구"] or A["행위제한"] is not None):
        return ""
    o = ["<h2>입지 조회 상세</h2>"]
    if A["미매핑_지역지구"]:
        o.append("<h3>기타 지역·지구 (근거 법령 별도 확인)</h3><table><thead><tr><th>이름</th><th>코드</th><th>저촉여부</th></tr></thead><tbody>" +
                 "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (_h(x.get("이름", "")), _h(x.get("코드", "")), _h(x.get("저촉여부", ""))) for x in A["미매핑_지역지구"]) + "</tbody></table>")
    if A["정보성_지역지구"]:
        o.append("<h3>참고 지역·지구</h3><table><thead><tr><th>지역지구</th><th>설명</th><th>근거</th></tr></thead><tbody>" +
                 "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (_h(x.get("이름", "")), _h(x.get("설명", "")), _h(cut(scrub(x.get("근거", "")), 200))) for x in A["정보성_지역지구"]) + "</tbody></table>")
    H = A["행위제한"]
    if H is not None:
        o.append("<h3>행위제한</h3><p class=small>미조회 항목은 불가·허용이 아니라 토지이음에서 확인 필요.</p>")
        if H["조회된_규정"]:
            rows = []
            for f in sorted(H["조회된_규정"], key=lambda f: (f["지역지구"], f["용도"], f["행위명"])):
                nm = f["용도"] + (f"({f['행위명']})" if f["행위명"] and f["행위명"] != f["용도"] else "")
                rows.append("<tr><td>%s</td><td>%s</td><td>%s (%s)</td><td>%s</td><td>%s</td></tr>" % (
                    _h(f["지역지구"]), _h(nm), _h(f["가능여부"] or "-"), _h(f["행위"]), _h(f["조건"] or "-"), _h(cut("; ".join(f["근거"]) or "-", 240))))
            o.append("<table><thead><tr><th>지역지구</th><th>용도(행위명)</th><th>가능여부</th><th>조건</th><th>근거</th></tr></thead><tbody>%s</tbody></table>" % "".join(rows))
            seen = defaultdict(set)
            for f in H["조회된_규정"]:
                seen[(f["지역지구"], f["용도"], f["행위명"])].add(f["가능여부"])
            if any(len(v) > 1 for v in seen.values()):
                o.append("<p class=small>가능·금지가 함께 나오면 호·목별 결과가 섞인 것. 근거 조항으로 용도 분류 확인.</p>")
        o.append("<ul>")
        for u, zs in H["조회되지_않음"].items():
            o.append("<li>미조회, 토지이음 확인 (%s): %s</li>" % (_h(u), _h(", ".join(zs))))
        if H["실패"]:
            o.append("<li>조회 실패 %d건, 재실행 필요: %s</li>" % (len(H["실패"]), _h(", ".join(f"{x['지역지구']}·{x['행위명']}" for x in H["실패"][:10]))))
        for x in H["기타"]:
            o.append("<li>%s %s: %s</li>" % (_h(x["용도"] or "-"), _h(x["지역지구"]), _h(x["상태"])))
        o.append("</ul>")
    return "".join(o)


def selfcheck():
    merged = json.loads(MERGED.read_text(encoding="utf-8"))
    form = json.loads(FORM.read_text(encoding="utf-8"))
    fk = {i["키"]: i for i in form["항목"]}
    errs = []
    for it in merged["항목"]:
        for c in it["조건"]:
            for x in c["입력"] + (c.get("행위_조건") or []):
                if x["키"] not in fk:
                    errs.append(f"{it['id']}: 양식에 없는 키 {x['키']}")
                elif fk[x["키"]].get("선택지"):
                    for v in x["값"]:
                        if v not in fk[x["키"]]["선택지"] and not v.startswith("*"):
                            errs.append(f"{it['id']}: {x['키']} 값 '{v}' 가 선택지에 없음")
            if isinstance(c.get("규모기준"), list):
                for r in c["규모기준"]:
                    if isinstance(r, dict) and r.get("키") and r["키"] not in fk:
                        errs.append(f"{it['id']}: 규모 키 {r['키']} 양식에 없음(원문 확인으로 처리됨)")
    # 빈 입력(전부 모름)에서도 돌아가야 한다
    r = screen({"답": {"공사.구분": "둘 다"}}, merged, form)
    if r["요약"]["법령수"] == 0:
        errs.append("전부 모름인데 걸린 법령이 0개")
    print(f"selfcheck: 항목 {len(merged['항목'])}, 양식 키 {len(fk)}, 전부 모름 입력 → 법령 {r['요약']['법령수']}개")
    hard = [e for e in errs if "양식에 없음(원문" not in e]
    soft = len(errs) - len(hard)
    for e in hard[:30]:
        print(" -", e)
    print(f"문제: {len(hard)}건 (참고: 규모 키가 양식에 없어 '원문 확인'으로 처리되는 조건 {soft}건)")
    return 1 if hard else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="?")
    ap.add_argument("--out", help="결과 저장 폴더(없으면 표준출력에 md)")
    ap.add_argument("--format", choices=["json", "md", "both"], default="md")
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--driver", help="추진법령 후보 id(결과의 '추진법령' 목록). 고르면 ＊의제 표시가 그 기준으로 바뀐다")
    ap.add_argument("--merged", help="요인 파일 경로(기본 curated/screening/factors.merged.json)")
    ap.add_argument("--form", help="입력 양식 경로(기본 curated/screening/input-form.json)")
    a = ap.parse_args()
    global MERGED, FORM
    if a.merged:
        MERGED = Path(a.merged)
    if a.form:
        FORM = Path(a.form)
    if a.selfcheck:
        return selfcheck()
    if not a.input:
        ap.error("입력 JSON 경로가 필요하다")
    raw = json.loads(Path(a.input).read_text(encoding="utf-8"))
    if a.driver:
        raw["선택추진법령"] = a.driver
    r = screen(raw)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        stem = Path(a.input).stem
        if a.format in ("json", "both"):
            (out / f"{stem}.screen.json").write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        if a.format in ("md", "both"):
            (out / f"{stem}.screen.md").write_text(render_md(r), encoding="utf-8")
        print(f"저장: {out}  (첫 화면 법령 {r['요약']['첫화면_법령']}개: 해당 {r['요약']['해당_법령']}, 꼭 확인 {r['요약']['꼭확인_법령']} / 전체 {r['요약']['법령수']}개)")
    else:
        sys.stdout.write(json.dumps(r, ensure_ascii=False, indent=2) if a.format == "json" else render_md(r))
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
