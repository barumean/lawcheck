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
    sido = I.get("기본.소재지_시도")
    s = str(sido[0]) if sido else UNKNOWN
    if s == UNKNOWN:
        I.derived("파생.특별시_광역시", UNKNOWN, "소재지 시·도 미입력")
        I.derived("파생.도", UNKNOWN, "소재지 시·도 미입력")
    else:
        I.derived("파생.특별시_광역시", "예" if s in METRO else "아니오", f"소재지 {s}")
        I.derived("파생.도", "예" if s in DO else "아니오", f"소재지 {s}")
    I.derived("파생.대도시권", UNKNOWN, "대도시권 범위(시행령 별표 1)가 laws/ 원문에서 표(이미지)라 자동 판정하지 않음")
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
    if "교량" in fac:
        why.append("교량 — 최대 지간 50m 이상 여부는 입력에 없음(제3호)")
    if why and not (len(why) == 1 and why[0].startswith("교량")):
        I.derived("공사.유해위험방지계획서대상", "예", "; ".join(why))
    elif not has_work or h is None or depth is None or area is None or why:
        I.derived("공사.유해위험방지계획서대상", UNKNOWN,
                  "높이·연면적·굴착깊이 중 입력이 없거나 교량 지간 확인 필요" if (why or True) else "")
    else:
        I.derived("공사.유해위험방지계획서대상", "아니오", "높이·연면적·굴착깊이가 모두 기준 미만")

    # 개발사업 해당(경관법 제27조·개발이익환수법 제5조·자연재해대책법 제19조의6): 개발형 시설
    if fac & DEV_FACILITIES:
        I.derived("공사.개발사업_해당", "예", "시설 분류: " + ", ".join(sorted(fac & DEV_FACILITIES)))
    elif fac and fac <= {"건축물"} and not (acts & {"형질변경(땅 깎기·메우기·부지조성)"}):
        I.derived("공사.개발사업_해당", "아니오", "건축물만 짓고 부지 형질변경 없음")
    else:
        I.derived("공사.개발사업_해당", UNKNOWN, "개발사업 범위(대통령령) 판정 불가")

    # 규모·기계 확인이 필요한 것: 모름 (검토 필요로 남긴다)
    for k, why in (("공사.비산먼지발생", "비산먼지 발생사업 해당(대통령령·환경부령 규모·공정)은 자동 판정하지 않음"),
                   ("공사.소음진동_특정공사", "특정공사(시행규칙 별표: 사용 기계·장비) 여부는 입력에 없음"),
                   ("공사.비점오염유발사업", "비점오염원 설치신고 대상(시행령 규모) 판정 불가")):
        I.derived(k, UNKNOWN, why)


# ---------- 평가 ----------
def key_state(I, key, values):
    """입력 한 개의 상태: ('match'|'unknown'|'no', 설명)"""
    ans = I.get(key)
    src = I.src.get(key, "미입력")
    vs = set(values)
    clean = {str(x) for x in ans} - {UNKNOWN}
    unknown = I.is_unknown(key) and not (clean - NONE_WORDS)
    shown = ", ".join(map(str, ans)) if ans else "(비어 있음)"
    if "*" in vs:
        return "match", ""   # 무조건 걸리는 입력(이유 표시 생략)
    if "*지정됨" in vs:
        if clean - NONE_WORDS:
            return "match", f"{key}={shown} [{src}]"
        return ("unknown", f"{key} 모름·미입력") if unknown else ("no", "")
    if "*복수" in vs:
        if len(clean - NONE_WORDS) >= 2:
            return "match", f"{key}={shown} [{src}]"
        return ("unknown", f"{key} 모름·미입력") if unknown else ("no", "")
    hit = clean & (vs - {UNKNOWN})
    if hit:
        return "match", f"{key}={', '.join(sorted(hit))} [{src}]"
    if unknown:
        return "unknown", f"{key} 모름·미입력"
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
        return "unknown", ["규모 기준이 문장형(원문 확인): " + crit], [], True
    notes, st, miss = [], [], []
    for r in crit:
        if not isinstance(r, dict):
            continue
        key, op, val = r.get("키"), r.get("비교"), r.get("값")
        label = r.get("표기") or f"{key} {op} {val}"
        n = I.num(key) if key else None
        rg = I.rng(key) if key else None
        if rg and op is not None and val is not None and key in I.form_keys:
            lo, hi, v = rg[0], rg[1], float(val)
            u = unit_of(key)
            if cmp_ok(op, lo, v) and cmp_ok(op, hi, v):
                st.append("met")
                notes.append(f"추정 범위 {lo:g}~{hi:g}{u}가 모두 {label} 충족")
            elif not cmp_ok(op, lo, v) and not cmp_ok(op, hi, v):
                st.append("unmet")
                notes.append(f"추정 범위 {lo:g}~{hi:g}{u}가 모두 {label} 미충족")
            else:
                st.append("unknown")
                notes.append(f"추정 범위 {lo:g}~{hi:g}{u}가 기준 {v:g}{u}에 걸림({label}) — 실제 규모 확인")
            continue
        if key is None or op is None or val is None or key not in I.form_keys:
            st.append("unknown")
            notes.append(f"{label} — 입력 칸 없음(원문 확인)")
        elif n is None:
            st.append("unknown")
            miss.append(key)
            notes.append(f"{label} — {key} 모름·미입력")
        elif cmp_ok(op, n, float(val)):
            st.append("met")
            notes.append(f"{key}={n:g} → {label} 충족")
        else:
            st.append("unmet")
            notes.append(f"{key}={n:g} → {label} 미충족")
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
        verify.append("규모 기준이 자동 추출본(사람 검수 전)이라 원문 확인")

    sure = (r_in == "match" and r_act in (None, "match") and sc in ("none", "met") and not auto_extract)
    if sure:
        return "해당", why, [], []
    reasons = list(why)
    if r_in == "unknown" or r_act == "unknown" or miss:
        reasons.append("입력 모름·미입력: " + ", ".join(sorted(set(unk))))
    return "검토 필요", reasons, sorted(set(unk)), verify


def eval_item(I, item):
    best = ("없음", [], [], [])
    scale_fail = []
    for c in item["조건"]:
        g, why, unk, ver = eval_condition(I, item, c)
        if g == "미달":
            scale_fail.append(why)
        if RANK[g] > RANK[best[0]] or (g == best[0] == "검토 필요" and len(unk) + len(ver) < len(best[2]) + len(best[3])):
            best = (g, why, unk, ver)
    if best[0] == "없음" and scale_fail:
        return "미달", scale_fail[0], [], []
    return best


def work_scope(I):
    v = I.get("공사.구분")
    s = str(v[0]) if v else UNKNOWN
    return {"토목": {"토목"}, "건축": {"건축"}}.get(s, {"토목", "건축"}), s


# ---------- 결과 묶기 ----------
# 공사 중 공통 의무: 사업 내용(입지와 무관)만으로 걸리는 항목을 한 묶음으로 접는다.
COMMON_LAWS = {"도시가스사업법", "토양환경보전법", "매장유산 보호 및 조사에 관한 법률", "건설폐기물의 재활용촉진에 관한 법률", "폐기물관리법", "대기환경보전법", "소음ㆍ진동관리법",
               "산업안전보건법", "중대재해 처벌 등에 관한 법률", "건설기술 진흥법", "건설산업기본법",
               "석면안전관리법", "화재의 예방 및 안전관리에 관한 법률"}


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


def screen(raw, merged=None, form=None):
    merged = merged or json.loads(Path(MERGED).read_text(encoding="utf-8"))
    form = form or json.loads(Path(FORM).read_text(encoding="utf-8"))
    fkeys = {i["키"] for i in form["항목"]}
    finfo = {i["키"]: i for i in form["항목"]}
    I = Inputs(raw, fkeys)
    compute_derived(I)
    scope, scope_s = work_scope(I)

    recs, excluded = [], []
    for it in merged["항목"]:
        if not (set(it.get("공사구분") or ["토목", "건축"]) & scope):
            continue
        g, why, unk, ver = eval_item(I, it)
        if g == "없음":
            continue
        rec = {"법령": it["법령"], "인허가": it["인허가"], "종류": it["종류"], "조문": it["조문"], "등급": g,
               "이유": why, "확인사항": it.get("확인사항") or [], "제외·예외": it.get("제외·예외") or [],
               "원문": (it.get("원문") or [""])[0], "id": it["id"], "확인키": unk, "요건확인": ver}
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
        if is_common(it):
            r["구분"] = "공통"
        elif r["등급"] == "해당":
            r["구분"] = "해당"
        elif r["확인키"]:
            r["구분"] = "입력확인"
            r["묶음키"] = max(r["확인키"], key=lambda k: (len(kfreq[k]), k))
        else:
            r["구분"] = "꼭확인"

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
    return {
        "사업명": raw.get("사업명", ""), "주소": raw.get("주소", "") or (raw.get("답") or {}).get("기본.사업지주소", "") or raw.get("기본.사업지주소", ""), "공사구분": scope_s,
        "자동조회": lookup_status(I, raw, form),
        "요약": summary, "항목": items, "입력확인_묶음": gl, "법령": laws, "제외": excluded,
        "입력_출처": {k: I.src[k] for k in sorted(I.src)},
        "파생_계산": {k: {"값": I.val[k], "근거": I.note[k]} for k in sorted(I.note)},
        "양식에_없는_키": I.unknown_form_keys,
        "추정": estimate_lines(raw, I),
    }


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


def law_table(rs, with_reason=True):
    """법령 기준으로 묶은 표(법령명은 첫 줄에만)"""
    o = ["| 법령 | 인허가 | 조문 | " + ("걸린 이유 | " if with_reason else "") + "확인사항 | 의제 |",
         "|---|---|---|" + ("---|" if with_reason else "") + "---|---|"]
    prev = None
    for r in sorted(rs, key=lambda r: (r["법령"], r["조문"])):
        why = "; ".join(dict.fromkeys(r["이유"])) or "-"
        chk = "; ".join(r["확인사항"]) + ("; " if r["확인사항"] and r["요건확인"] else "") + "; ".join(dict.fromkeys(r["요건확인"]))
        if r["제외·예외"]:
            chk += (" / " if chk else "") + "예외: " + "; ".join(r["제외·예외"])
        dm = ("‘" + "’, ‘".join(r["의제"][:2]) + "’ 허가를 받으면 갈음될 수 있음") if r["의제"] else ""
        o.append(f"| {esc(r['법령']) if r['법령'] != prev else ''} | {esc('·'.join(r['인허가']))}({esc('·'.join(r['종류']))}) | "
                 f"{esc(cut(r['조문'], 40))} | " + (f"{esc(cut(why, 220))} | " if with_reason else "") + f"{esc(cut(chk, 220))} | {esc(dm)} |")
        prev = r["법령"]
    return o


def render_lookup_detail(A):
    """입지 조회 상세: 미매핑·정보성·행위제한·호출. 조회된 값이 없으면 빈 목록"""
    if not (A["공급자"] or A["호출"] or A["미매핑_지역지구"] or A["정보성_지역지구"] or A["행위제한"] is not None):
        return []
    o = ["## 입지 조회 상세", ""]
    if A["공급자"]:
        o.append("- 공급자: " + " / ".join(f"{k}: {v}" for k, v in A["공급자"].items()))
    if A["호출"]:
        o.append("- 호출: " + ", ".join(f"{k} {v}" for k, v in A["호출"].items()))
    if A["공급자"] or A["호출"]:
        o.append("")
    if A["미매핑_지역지구"]:
        o += ["### 미매핑 지역·지구 (우리 입력 키에 없음 — 별도 확인)", "", "조회된 지역·지구인데 걸리는 법을 정하지 못한 것입니다. 토지이음에서 근거 법령을 확인하세요.", "",
              "| 이름 | 코드 | 저촉여부 |", "|---|---|---|"]
        o += [f"| {esc(x.get('이름',''))} | {esc(x.get('코드',''))} | {esc(x.get('저촉여부',''))} |" for x in A["미매핑_지역지구"]]
        o.append("")
    if A["정보성_지역지구"]:
        o += ["### 참고 지역·지구 (이미 걸린 법으로 갈음되거나 해당 사업만 관련)", "", "| 지역지구 | 설명 | 근거 |", "|---|---|---|"]
        o += [f"| {esc(x.get('이름',''))} | {esc(x.get('설명',''))} | {esc(cut(x.get('근거',''), 160))} |" for x in A["정보성_지역지구"]]
        o.append("")
    H = A["행위제한"]
    if H is not None:
        o += ["### 행위제한 — 이 땅의 지역·지구에서 이 용도로 짓는 것", "",
              "토지이용규제 행위제한정보 API 결과입니다(참고용). 행위명이 건축법 시행령 별표의 세부 용도 단위라, **조회되지 않았다고 해서 불가·허용을 뜻하지 않습니다.**", ""]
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
                o += ["같은 지역지구·용도에 `가능`과 `금지`가 함께 나오면 건축법 시행령 별표 1의 호·목별 결과가 섞인 것입니다. 근거 조항(호·목)을 보고 어느 용도 분류에 해당하는지 확인하세요.", ""]
        else:
            o += ["조회된 규정이 없습니다.", ""]
        for u, zs in H["조회되지_않음"].items():
            o.append(f"- **조회되지 않음 — 토지이음에서 확인** ({esc(u)}): " + ", ".join(esc(z) for z in zs))
        if H["실패"]:
            o.append(f"- 조회 실패 {len(H['실패'])}건(호출 제한·오류 — 다시 실행): " + ", ".join(esc(f"{x['지역지구']}·{x['행위명']}") for x in H["실패"][:10]))
        for x in H["기타"]:
            o.append(f"- {esc(x['용도'] or '-')} {esc(x['지역지구'])}: {esc(x['상태'])}")
        o.append("")
    return o


def render_md(r):
    S = r["요약"]
    items = r["항목"]
    o = [f"# 스크리닝 결과 — {r['사업명'] or '(사업명 없음)'}", ""]
    if r["주소"]:
        o.append(f"- 사업지: {r['주소']}")
    if r.get("추정"):
        o += ["", "> **이렇게 추정했습니다** (입력하지 않은 값 — 실제와 다르면 자세히 입력해 다시 실행)"] + [f"> - {x}" for x in r["추정"]] + [""]
    A = r["자동조회"]
    o += [f"- 공사 구분: {r['공사구분']}",
          f"- **입지 자동조회: {A['상태']}** — 입지 키 {A['자동조회_키수']}개 중 값 {A['값있음']}개, 모름 {A['모름']}개"
          + (f" (조회 대상이 아닌 키 {len(A['조회불가_키'])}개는 항상 모름)" if A["조회불가_키"] else "")]
    if A["입지모름_경고"]:
        o.append("- ⚠ **입지를 확인하지 못했습니다.** 용도지역·하천·산지·농지·문화유산 등 입지로 걸리는 법은 모두 3번 '입력을 확인하면 풀리는 것'에 모름 상태로 모여 있습니다. 토지이용계획확인서(토지이음)로 직접 확인하거나 주소 자동조회를 다시 실행하세요.")
    elif A["모름"]:
        o.append(f"- 값이 비어 있는 입지 키 {A['모름']}개는 3번에서 확인할 수 있습니다.")
    o += [f"- {x}" for x in A["주의"]]
    if A["공급자"] or A["호출"] or A["미매핑_지역지구"] or A["행위제한"] is not None:
        sup = " / ".join(f"{k} {v}" for k, v in A["공급자"].items())
        bits = ([f"공급자 {sup}"] if sup else []) + ([f"미매핑 지역·지구 {len(A['미매핑_지역지구'])}건"] if A["미매핑_지역지구"] else [])
        if A["행위제한"] is not None:
            bits.append(f"행위제한 규정 {len(A['행위제한']['조회된_규정'])}건 조회")
        o.append("- 입지 조회 상세: " + ", ".join(bits) + " → 맨 아래 **입지 조회 상세** 절")
    o += [
          "- 걸릴 수 있는 법을 **빠짐없이 짚는** 스크리닝이며 대상 여부를 단정하지 않는다. 근거 조문·시행령은 원문으로 확인할 것.", "",
          "## 한눈에", "",
          "| 구분 | 법령 | 항목 | 읽는 방법 |", "|---|---|---|---|",
          f"| **1. 해당** | {S['해당_법령']} | {S['해당_항목']} | 입력한 사업 내용으로 걸리는 것 — 받아야 할 허가·신고·평가 |",
          f"| **2. 꼭 확인할 것** | {S['꼭확인_법령']} | {S['꼭확인_항목']} | 입력은 갖췄고 규모·요건만 원문으로 확인하면 되는 것 |",
          f"| 3. 입력을 확인하면 풀리는 것 | {S['입력확인_법령']} | {S['입력확인_항목']} | 모르는 칸 {S['입력확인_칸수']}개를 확인하면 해당 여부가 정해짐(맨 아래 접힘) |",
          f"| 4. 공사 중 공통 의무 | {S['공통_법령']} | {S['공통_항목']} | 폐기물·비산먼지·소음·산안·건설기술 등 — 한 묶음(접힘) |", "",
          f"- **첫 화면에서 볼 법령: {S['첫화면_법령']}개** (1+2). 규모 기준에 못 미쳐 뺀 항목 {S['규모미달_제외_항목']}건, 의제로 갈음될 수 있어 표시한 항목 {S['의제표시_항목']}건", ""]

    hit = [x for x in items if x["구분"] == "해당"]
    o += ["## 1. 해당 — 받아야 할 것", ""]
    o += law_table(hit) if hit else ["없음"]
    o.append("")

    chk = [x for x in items if x["구분"] == "꼭확인"]
    o += ["## 2. 꼭 확인할 것", "", "입력한 내용으로는 걸릴 수 있으나 규모·요건을 원문으로 확인해야 한다.", ""]
    o += law_table(chk) if chk else ["없음"]
    o.append("")

    o += ["## 3. 입력을 확인하면 풀리는 것", "",
          "칸마다 확인 한 번으로 아래 법령이 걸리는지 정해진다. 확인 결과가 `아니오`면 그 법은 사라지고, `예`면 1번으로 올라간다.", ""]
    for g in r["입력확인_묶음"]:
        laws = sorted({x["법령"] for x in g["항목"]})
        o += [f"<details><summary><b>{esc(g['질문'])}</b> (<code>{g['키']}</code>) → {g['법령수']}개 법령 · {len(g['항목'])}건"
              f"{' · 확인처: ' + esc(g['확인처']) if g['확인처'] else ''}</summary>", ""]
        o += [f"- {esc(x['법령'])} {esc(cut(x['조문'], 30))} — {esc('·'.join(x['인허가']))}" for x in sorted(g["항목"], key=lambda x: (x["법령"], x["조문"]))]
        o += ["", "</details>", ""]
    if not r["입력확인_묶음"]:
        o += ["없음", ""]

    com = [x for x in items if x["구분"] == "공통"]
    o += [f"## 4. 공사 중 공통 의무 ({S['공통_법령']}개 법령 · {S['공통_항목']}건)", "",
          "<details><summary>펼쳐 보기</summary>", ""]
    o += law_table(com) if com else ["없음"]
    o += ["", "</details>", ""]

    if r["제외"]:
        o += [f"## 5. 규모 기준에 못 미쳐 뺀 항목 ({S['규모미달_제외_항목']}건)", "",
              "<details><summary>펼쳐 보기 — 규모 입력이 틀렸거나 합산·분할 규정이 있으면 다시 확인할 것</summary>", "",
              "| 법령 | 인허가 | 조문 | 이유 |", "|---|---|---|---|"]
        for e in sorted(r["제외"], key=lambda e: (e["법령"], e["조문"])):
            o.append(f"| {esc(e['법령'])} | {esc('·'.join(e['인허가']))} | {esc(cut(e['조문'], 60))} | {esc(cut('; '.join(e['이유']), 180))} |")
        o += ["", "</details>", ""]
    o += render_lookup_detail(r["자동조회"])
    if r["양식에_없는_키"]:
        o += ["## 주의", "", "양식에 없는 입력 키(무시됨): " + ", ".join(f"`{k}`" for k in r["양식에_없는_키"]), ""]
    return "\n".join(o)


# ---------- HTML 출력 (외부 CDN·스크립트 없음, 접기는 <details>) ----------
HTML_CSS = """
.lc-result{font-family:"Malgun Gothic","Apple SD Gothic Neo",sans-serif;color:#1f2933;line-height:1.55;font-size:15px}
.lc-result h1{font-size:1.35em;margin:.2em 0 .6em}.lc-result h2{font-size:1.15em;margin:1.4em 0 .5em;padding-bottom:.25em;border-bottom:2px solid #d9e2ec}
.lc-result h3{font-size:1.02em;margin:1em 0 .4em}
.lc-result table{border-collapse:collapse;width:100%;margin:.4em 0 1em;font-size:.92em}
.lc-result th,.lc-result td{border:1px solid #d9e2ec;padding:.4em .55em;vertical-align:top;text-align:left}
.lc-result th{background:#f0f4f8;white-space:nowrap}
.lc-result td.law{font-weight:600;white-space:nowrap}
.lc-result .cards{display:flex;flex-wrap:wrap;gap:.6em;margin:.6em 0 1em}
.lc-result .card{flex:1 1 150px;border:1px solid #d9e2ec;border-radius:8px;padding:.6em .8em;background:#fff}
.lc-result .card b{display:block;font-size:1.7em;line-height:1.1}
.lc-result .card.hit{border-color:#2b6cb0;background:#ebf4ff}.lc-result .card.chk{border-color:#b7791f;background:#fffaf0}
.lc-result .warn{border:1px solid #e53e3e;background:#fff5f5;color:#9b2c2c;border-radius:6px;padding:.6em .8em;margin:.6em 0}
.lc-result .note{border:1px solid #d9e2ec;background:#f7fafc;border-radius:6px;padding:.5em .8em;margin:.5em 0;font-size:.92em}
.lc-result details{border:1px solid #d9e2ec;border-radius:6px;margin:.5em 0;padding:.3em .7em;background:#fcfdfe}
.lc-result details>summary{cursor:pointer;font-weight:600;padding:.2em 0}
.lc-result ul{margin:.3em 0 .6em 1.2em;padding:0}
.lc-result .est{border-color:#2b6cb0;background:#ebf4ff}
.lc-result .tag{display:inline-block;border-radius:4px;padding:0 .4em;font-size:.85em;margin-right:.3em}
.lc-result .tag.hit{background:#bee3f8}.lc-result .tag.chk{background:#feebc8}
.lc-result .small{color:#52606d;font-size:.9em}
@media print{.lc-result details{border:none}.lc-result details>summary{display:none}}
"""


def _h(x):
    return html_lib.escape(str(x), quote=True)


def _html_law_table(rs):
    rows = ["<table><thead><tr><th>법령</th><th>인허가</th><th>조문</th><th>걸린 이유</th><th>확인사항</th><th>의제</th></tr></thead><tbody>"]
    prev = None
    for r in sorted(rs, key=lambda r: (r["법령"], r["조문"])):
        why = "; ".join(dict.fromkeys(r["이유"])) or "-"
        chk = "; ".join(r["확인사항"]) + ("; " if r["확인사항"] and r["요건확인"] else "") + "; ".join(dict.fromkeys(r["요건확인"]))
        if r["제외·예외"]:
            chk += (" / " if chk else "") + "예외: " + "; ".join(r["제외·예외"])
        dm = ("‘" + "’, ‘".join(r["의제"][:2]) + "’ 허가를 받으면 갈음될 수 있음") if r["의제"] else ""
        rows.append("<tr><td class=law>%s</td><td>%s(%s)</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            _h(r["법령"]) if r["법령"] != prev else "", _h("·".join(r["인허가"])), _h("·".join(r["종류"])), _h(cut(r["조문"], 60)),
            _h(cut(why, 300)), _h(cut(chk, 400)), _h(dm)))
        prev = r["법령"]
    rows.append("</tbody></table>")
    return "".join(rows)


def render_html(r, standalone=False):
    """결과를 HTML로. 기본은 화면에 끼워 넣는 조각(<style> 포함), standalone=True면 저장·인쇄용 전체 문서."""
    S, A, items = r["요약"], r["자동조회"], r["항목"]
    o = ['<div class="lc-result"><style>%s</style>' % HTML_CSS, "<h1>스크리닝 결과 — %s</h1>" % _h(r["사업명"] or "(사업명 없음)")]
    meta = []
    if r["주소"]:
        meta.append("사업지: " + _h(r["주소"]))
    meta.append("공사 구분: " + _h(r["공사구분"]))
    o.append('<p class="small">%s</p>' % " · ".join(meta))
    if r.get("추정"):
        o.append('<div class="note est"><b>이렇게 추정했습니다</b> <span class=small>(입력하지 않은 값 — 실제와 다르면 자세히 입력해 다시 실행)</span><ul>%s</ul></div>' % "".join("<li>%s</li>" % _h(x) for x in r["추정"]))
    st = "<b>입지 자동조회: %s</b> — 입지 키 %d개 중 값 %d개, 모름 %d개" % (_h(A["상태"]), A["자동조회_키수"], A["값있음"], A["모름"])
    if A["조회불가_키"]:
        st += " (조회 대상이 아닌 키 %d개는 항상 모름)" % len(A["조회불가_키"])
    o.append('<div class="note">%s</div>' % st)
    if A["입지모름_경고"]:
        o.append('<div class="warn">⚠ <b>입지를 확인하지 못했습니다.</b> 용도지역·하천·산지·농지·문화유산 등 입지로 걸리는 법은 모두 3번 ‘입력을 확인하면 풀리는 것’에 모름 상태로 모여 있습니다. 토지이용계획확인서(토지이음)로 직접 확인하거나 주소 자동조회를 다시 실행하세요.</div>')
    for x in A["주의"]:
        o.append('<div class="note">%s</div>' % _h(x))
    o.append('<p class="small">걸릴 수 있는 법을 <b>빠짐없이 짚는</b> 스크리닝이며 대상 여부를 단정하지 않습니다. 근거 조문·시행령은 원문으로 확인하세요.</p>')
    o.append('<div class="cards">'
             '<div class="card hit"><b>%d</b>해당 — 받아야 할 것<span class=small><br>법령 %d개 · 항목 %d건</span></div>'
             '<div class="card chk"><b>%d</b>꼭 확인할 것<span class=small><br>법령 %d개 · 항목 %d건</span></div>'
             '<div class="card"><b>%d</b>입력 확인으로 풀리는 것<span class=small><br>법령 %d개 · 칸 %d개</span></div>'
             '<div class="card"><b>%d</b>공사 중 공통 의무<span class=small><br>법령 %d개 · 항목 %d건</span></div></div>' % (
                 S["해당_법령"], S["해당_법령"], S["해당_항목"], S["꼭확인_법령"], S["꼭확인_법령"], S["꼭확인_항목"],
                 S["입력확인_법령"], S["입력확인_법령"], S["입력확인_칸수"], S["공통_법령"], S["공통_법령"], S["공통_항목"]))
    o.append('<p><b>첫 화면에서 볼 법령: %d개</b> (1+2). 규모 기준에 못 미쳐 뺀 항목 %d건, 의제로 갈음될 수 있어 표시한 항목 %d건</p>' % (
        S["첫화면_법령"], S["규모미달_제외_항목"], S["의제표시_항목"]))

    hit = [x for x in items if x["구분"] == "해당"]
    o.append("<h2>1. 해당 — 받아야 할 것</h2>" + (_html_law_table(hit) if hit else "<p>없음</p>"))
    chk = [x for x in items if x["구분"] == "꼭확인"]
    o.append("<h2>2. 꼭 확인할 것</h2><p class=small>입력한 내용으로는 걸릴 수 있으나 규모·요건을 원문으로 확인해야 합니다.</p>" + (_html_law_table(chk) if chk else "<p>없음</p>"))

    o.append("<h2>3. 입력을 확인하면 풀리는 것</h2><p class=small>칸마다 확인 한 번으로 아래 법령이 걸리는지 정해집니다. 확인 결과가 ‘아니오’면 그 법은 사라지고 ‘예’면 1번으로 올라갑니다.</p>")
    for g in r["입력확인_묶음"]:
        o.append("<details><summary>%s <span class=small>(%s) → %d개 법령 · %d건%s</span></summary><ul>%s</ul></details>" % (
            _h(g["질문"]), _h(g["키"]), g["법령수"], len(g["항목"]), (" · 확인처: " + _h(g["확인처"])) if g["확인처"] else "",
            "".join("<li>%s %s — %s</li>" % (_h(x["법령"]), _h(cut(x["조문"], 40)), _h("·".join(x["인허가"]))) for x in sorted(g["항목"], key=lambda x: (x["법령"], x["조문"])))))
    if not r["입력확인_묶음"]:
        o.append("<p>없음</p>")

    com = [x for x in items if x["구분"] == "공통"]
    o.append("<h2>4. 공사 중 공통 의무 (%d개 법령 · %d건)</h2><details><summary>펼쳐 보기</summary>%s</details>" % (
        S["공통_법령"], S["공통_항목"], _html_law_table(com) if com else "<p>없음</p>"))
    if r["제외"]:
        rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (_h(e["법령"]), _h("·".join(e["인허가"])), _h(cut(e["조문"], 60)), _h(cut("; ".join(e["이유"]), 200)))
                       for e in sorted(r["제외"], key=lambda e: (e["법령"], e["조문"])))
        o.append("<h2>5. 규모 기준에 못 미쳐 뺀 항목 (%d건)</h2><details><summary>펼쳐 보기 — 규모 입력이 틀렸거나 합산·분할 규정이 있으면 다시 확인하세요</summary>"
                 "<table><thead><tr><th>법령</th><th>인허가</th><th>조문</th><th>이유</th></tr></thead><tbody>%s</tbody></table></details>" % (S["규모미달_제외_항목"], rows))
    o.append(_html_lookup_detail(A))
    if r["양식에_없는_키"]:
        o.append("<h2>주의</h2><p>양식에 없는 입력 키(무시됨): %s</p>" % ", ".join("<code>%s</code>" % _h(k) for k in r["양식에_없는_키"]))
    o.append("</div>")
    body = "".join(o)
    if not standalone:
        return body
    return ('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>스크리닝 결과</title><style>body{max-width:1100px;margin:1.5em auto;padding:0 1em}</style></head><body>" + body + "</body></html>")


def _html_lookup_detail(A):
    if not (A["공급자"] or A["호출"] or A["미매핑_지역지구"] or A["정보성_지역지구"] or A["행위제한"] is not None):
        return ""
    o = ["<h2>입지 조회 상세</h2>"]
    if A["공급자"]:
        o.append("<p class=small>공급자: " + _h(" / ".join(f"{k}: {v}" for k, v in A["공급자"].items())) + "</p>")
    if A["호출"]:
        o.append("<p class=small>호출: " + _h(", ".join(f"{k} {v}" for k, v in A["호출"].items())) + "</p>")
    if A["미매핑_지역지구"]:
        o.append("<h3>미매핑 지역·지구 (우리 입력 키에 없음 — 별도 확인)</h3><p class=small>조회된 지역·지구인데 걸리는 법을 정하지 못한 것입니다. 토지이음에서 근거 법령을 확인하세요.</p>"
                 "<table><thead><tr><th>이름</th><th>코드</th><th>저촉여부</th></tr></thead><tbody>" +
                 "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (_h(x.get("이름", "")), _h(x.get("코드", "")), _h(x.get("저촉여부", ""))) for x in A["미매핑_지역지구"]) + "</tbody></table>")
    if A["정보성_지역지구"]:
        o.append("<h3>참고 지역·지구 (이미 걸린 법으로 갈음되거나 해당 사업만 관련)</h3><table><thead><tr><th>지역지구</th><th>설명</th><th>근거</th></tr></thead><tbody>" +
                 "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (_h(x.get("이름", "")), _h(x.get("설명", "")), _h(cut(x.get("근거", ""), 200))) for x in A["정보성_지역지구"]) + "</tbody></table>")
    H = A["행위제한"]
    if H is not None:
        o.append("<h3>행위제한 — 이 땅의 지역·지구에서 이 용도로 짓는 것</h3><p class=small>토지이용규제 행위제한정보 API 결과입니다(참고용). 행위명이 건축법 시행령 별표의 세부 용도 단위라, "
                 "<b>조회되지 않았다고 해서 불가·허용을 뜻하지 않습니다.</b></p>")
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
                o.append("<p class=small>같은 지역지구·용도에 ‘가능’과 ‘금지’가 함께 나오면 건축법 시행령 별표 1의 호·목별 결과가 섞인 것입니다. 근거 조항(호·목)을 보고 어느 용도 분류에 해당하는지 확인하세요.</p>")
        else:
            o.append("<p>조회된 규정이 없습니다.</p>")
        o.append("<ul>")
        for u, zs in H["조회되지_않음"].items():
            o.append("<li><b>조회되지 않음 — 토지이음에서 확인</b> (%s): %s</li>" % (_h(u), _h(", ".join(zs))))
        if H["실패"]:
            o.append("<li>조회 실패 %d건(호출 제한·오류 — 다시 실행): %s</li>" % (len(H["실패"]), _h(", ".join(f"{x['지역지구']}·{x['행위명']}" for x in H["실패"][:10]))))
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
