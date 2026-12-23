#!/usr/bin/env python3
"""판정 엔진: 사업 카드(JSON, docs/CONTRACT.md 1절) -> 판정 결과(JSON + Markdown, 2절).

표준 라이브러리만 사용한다. 규칙 데이터는 curated/rules/, 기준 수치는 curated/thresholds/.

  python scripts/lawcheck.py 카드.json                  # JSON을 stdout으로
  python scripts/lawcheck.py 카드.json --format md      # Markdown을 stdout으로
  python scripts/lawcheck.py 카드.json --out 결과폴더    # <id>.json, <id>.md 저장
  python scripts/lawcheck.py --selfcheck                # 규칙·근거 조문·별표 노드 실재 검사

원칙(CONTRACT 3절): 근거 있을 때만 단정, 카드 값이 null이면 '확인 필요', 모든 결론에 근거.
"""
import argparse
import copy
import json
import re
import sys
from pathlib import Path

ENGINE_VERSION = "0.3.0"
ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "curated" / "rules"
THR = ROOT / "curated" / "thresholds"

# ───────────────────────── 데이터 적재 ─────────────────────────


def jload(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


class Data:
    def __init__(self):
        self.permits = jload(ROOT / "data" / "permits.json")
        self.permit_by_name = {p["인허가명"]: p for p in self.permits}
        self.graph = jload(ROOT / "curated" / "consolidations" / "graph.json")
        # 한 조문에 항별 항목이 여럿이면 앞의 것(호 목록이 있는 본 조항)을 쓴다
        self.graph_by_key = {(g["법령"], g["조문"]): g for g in reversed(self.graph)}
        self.main = jload(RULES / "main-permits.json")["규칙"]
        self.triggers = jload(RULES / "triggers.json")["규칙"]
        self.assess = jload(RULES / "assessments.json")
        self.decls = jload(RULES / "declarations.json")["선언"]
        self.tables = {}
        self.nodes = {}
        for f in sorted(THR.glob("*.json")):
            t = jload(f)
            self.tables[t["id"]] = t
            for sec in t["구간"]:
                for n in sec["노드"]:
                    self.nodes[n["id"]] = (t["id"], n)
                for n in sec.get("비고", []):
                    self.nodes[n["id"]] = (t["id"], n)
        laws = jload(ROOT / "data" / "laws.json")
        self.law_dir = {}
        for l in laws:
            for kind, meta in l["파일"].items():
                if kind == "법률":
                    self.law_dir[norm(meta["제목"])] = l["디렉토리"]
        self._arts = {}

    def articles(self, law, kind="법률"):
        """(법령명, 종류) -> {조번호: 제목}. 법령명이 '… 시행령'이면 모법 디렉토리의 시행령.md"""
        m = re.match(r"^(.*?)\s*시행(령|규칙)$", law)
        base, k = (m.group(1), "시행" + m.group(2)) if m else (law, kind)
        d = self.law_dir.get(norm(base))
        if not d:
            return None
        key = (d, k)
        if key not in self._arts:
            p = ROOT / "laws" / d / (k + ".md")
            arts = {}
            if p.exists():
                for mm in re.finditer(r"^#{5} (제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\))?", p.read_text(encoding="utf-8"), re.M):
                    arts[mm.group(1)] = mm.group(2) or ""
            self._arts[key] = arts if p.exists() else None
        return self._arts[key]

    def law_file(self, law):
        d = self.law_dir.get(norm(law))
        return f"laws/{d}/법률.md" if d else None


def norm(s):
    return re.sub(r"[\s·ㆍᆞ]", "", s)


# ───────────────────────── 카드 접근·삼치 논리 ─────────────────────────
# True / False / None(카드에 값이 없어 알 수 없음)


GENERIC_ZONES = {"공유수면", "해상", "육상"}


def normalize_card(card):
    """CONTRACT v2 카드를 내부 형식으로. v1(문자열 구역·문자열 이력)도 읽는다.
    입지.구역은 이름 목록으로 유지하고 면적은 _zones에, 이력은 _이력에 둔다. v1 문자열 이력은 '모름'."""
    c = copy.deepcopy(card)
    ip = c.get("입지")
    if not isinstance(ip, dict):
        ip = {}
        c["입지"] = ip
    z = ip.get("구역")
    zones = None
    if z is not None:
        zones = []
        for e in z:
            if isinstance(e, str):
                zones.append({"이름": e, "면적_m2": None, "관할": None})
            else:
                zones.append({"이름": e.get("이름", ""), "면적_m2": e.get("면적_m2"), "관할": e.get("관할")})
    c["_zones"] = zones
    ip["구역"] = None if zones is None else [e["이름"] for e in zones]
    h = c.get("이력")
    if isinstance(h, dict):
        c["_이력"] = {"기존협의": h.get("기존협의"), "인접사업": h.get("인접사업"), "v1": False}
    else:
        c["_이력"] = {"기존협의": None, "인접사업": None, "v1": h is not None}
    return c


def zone_matches(z, pats):
    return any(p in z["이름"] for p in pats)


PAT_관할 = {"항만구역": "항만", "신항만": "항만", "어항구역": "어항", "마리나": "마리나"}


def zones_in_out(D, card, pats):
    """적용구역(pats) 안의 구역들과, 그 구역 밖에 걸친 다른 관할 구역들.
    CONTRACT v2.1: 구역[].관할이 있으면 관할로 판정한다(중첩규제는 관할을 바꾸지 않으므로 밖이 아님).
    관할이 없는 v2 카드 호환용으로만 이름 패턴(구역 밖·관할 구역명)을 쓴다."""
    zs = card.get("_zones") or []
    want = {PAT_관할[p] for p in pats if p in PAT_관할}
    J = D.assess["구역_관할"]
    inside, outside = [], []
    for z in zs:
        k = z.get("관할")
        if k:
            if k in want or zone_matches(z, pats):
                inside.append(z)
            elif k != "중첩규제":
                outside.append(z)
        elif zone_matches(z, pats):
            inside.append(z)
        elif z["이름"] not in GENERIC_ZONES and any(m in z["이름"] for m in J["표지"] + J["관할구역"]):
            outside.append(z)
    return inside, outside


def zone_has(card, pats):
    """카드 구역에 pats 구역이 있는가(관할 또는 이름). 구역 정보가 없으면 None"""
    zs = card.get("_zones")
    if zs is None:
        return None
    want = {PAT_관할[p] for p in pats if p in PAT_관할}
    return any(zone_matches(z, pats) or (z.get("관할") in want) for z in zs)


def zdesc(zs):
    return ", ".join(f"{z['이름']} {fmt(z['면적_m2'])}㎡" if z["면적_m2"] is not None else f"{z['이름']}(면적 미기재)" for z in zs)


def cget(card, path):
    cur = card
    for k in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def tri_and(vals):
    if any(v is False for v in vals):
        return False
    if any(v is None for v in vals):
        return None
    return True


def tri_or(vals):
    if any(v is True for v in vals):
        return True
    if any(v is None for v in vals):
        return None
    return False


def any_contains(items, pats):
    return any(p in str(i) for i in items for p in pats)


def match_when(when, card, missing):
    """when 조건을 카드에 대해 평가. 값이 없어 모르는 필드는 missing에 기록."""
    checks = []
    for k, v in when.items():
        if k == "_or":
            continue
        r = None
        if k == "사업유형":
            t = card.get("사업유형")
            r = None if t is None else t in v
            if r is None:
                missing.add("사업유형")
        elif k == "사업유형_not":
            t = card.get("사업유형")
            r = None if t is None else t not in v
            if r is None:
                missing.add("사업유형")
        elif k == "관리청":
            x = cget(card, "시행자.관리청")
            r = None if x is None else (x == v)
            if r is None:
                missing.add("시행자.관리청")
        elif k == "구역_any":
            z = cget(card, "입지.구역")
            if z is None:
                r = None
                missing.add("입지.구역")
            else:
                names = list(z) + [u.get("이름", "") for u in (cget(card, "입지.용도지역") or [])]
                r = any_contains(names, v)
        elif k == "행위_any":
            a = card.get("행위")
            if a is None:
                r = None
                missing.add("행위")
            else:
                r = any(x in a for x in v)
        elif k == "행위_not_any":
            a = card.get("행위")
            if a is None:
                r = None
                missing.add("행위")
            else:
                r = not any(x in a for x in v)
        elif k == "해상":
            x = cget(card, "입지.해상")
            r = None if x is None else (bool(x) == v)
            if r is None:
                missing.add("입지.해상")
        elif k == "해상_not":
            x = cget(card, "입지.해상")
            r = None if x is None else (not bool(x))
            if r is None:
                missing.add("입지.해상")
        elif k == "시설구분_any":
            x = cget(card, "시설.구분")
            r = None if x is None else x in v
            if r is None:
                missing.add("시설.구분")
        elif k in ("시설종류_any", "시설종류_not_any"):
            x = cget(card, "시설.종류")
            if x is None:
                r = None
                missing.add("시설.종류")
            else:
                has = any(w in x for w in v)
                r = has if k == "시설종류_any" else (not has)
        elif k in ("세부유형_any", "세부유형_not_any"):
            x = card.get("세부유형")
            if x is None:
                r = None
                missing.add("세부유형")
            else:
                r = (x in v) if k == "세부유형_any" else (x not in v)
        elif k == "신항만_해당":
            x = card.get("세부유형")
            zs = zone_has(card, ["신항만"])
            r = True if (x == "신항만" or zs) else False
            if v is False:
                r = not r
        elif k == "구역관할_any":
            zs = card.get("_zones")
            if zs is None:
                r = None
                missing.add("입지.구역")
            else:
                r = any(z.get("관할") in v for z in zs)
        elif k == "구역관할_not_any":
            zs = card.get("_zones")
            if zs is None:
                r = None
                missing.add("입지.구역")
            elif any(z.get("관할") is None for z in zs):
                r = None   # 관할 없는 구역이 있으면 단정하지 않는다
                missing.add("입지.구역[].관할")
            else:
                r = not any(z.get("관할") in v for z in zs)
        elif k == "단계":
            x = card.get("단계")
            r = None if x is None else x in v
            if r is None:
                missing.add("단계")
        else:
            raise ValueError("알 수 없는 when 키: " + k)
        checks.append(r)
    return tri_or(checks) if when.get("_or") else tri_and(checks)


# ───────────────────────── 별표 노드·수치 ─────────────────────────

UNIT = {"미터": 1, "m": 1, "킬로미터": 1000, "㎞": 1000, "km": 1000, "제곱미터": 1, "㎡": 1, "세제곱미터": 1, "㎥": 1, "차로": 1}
FIELD_LABEL = {
    "규모.길이_m": ("길이", "m"), "규모.폭_m": ("폭", "m"), "규모.부지면적_m2": ("사업면적(부지면적)", "㎡"),
    "규모.매립면적_m2": ("매립면적", "㎡"), "규모.준설면적_m2": ("준설면적", "㎡"), "규모.준설량_m3": ("준설량", "㎥"),
    "규모.점용면적_m2": ("점용면적", "㎡"), "규모.차로수": ("차로수", "차로"), "규모.연면적_m2": ("연면적", "㎡"),
}


def fmt(n):
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"


def scale_of(D, node_id, label, op=None):
    """노드의 규모기준에서 표기가 같은 항목의 (값(기본단위), 비교, 표기).
    노드에 비교어가 추출되지 않은 항목(문맥상 '이상')은 규칙의 비교 값을 쓰되, 노드 또는 상위 노드 원문에 그 비교어가 있어야 한다."""
    tid, n = D.nodes[node_id]
    for s in n["규모기준"]:
        if s["표기"] == label:
            cmpop = s["비교"] or op
            if cmpop is None:
                raise KeyError(f"{node_id} '{label}': 비교어가 노드에서 추출되지 않았고 규칙에도 없음")
            if not s["비교"]:
                ctx = n["원문"] + " " + (D.nodes[n["상위행"]][1]["원문"] if n.get("상위행") in D.nodes else "")
                if cmpop not in ctx:
                    raise KeyError(f"{node_id} '{label}': 노드·상위행 원문에 '{cmpop}' 없음")
            return s["값"] * UNIT.get(s["단위"], 1), cmpop, s["표기"]
    raise KeyError(f"{node_id}에 규모기준 '{label}' 없음")


def compare(v, thr, op):
    return {"이상": v >= thr, "초과": v > thr, "이하": v <= thr, "미만": v < thr}[op]


def eval_criterion(D, card, node_id, c, missing, premise_fn):
    """기준 하나 평가 -> (결과, 비교문구). 전제가 거짓이면 비해당(False)."""
    prem = c.get("전제")
    if prem:
        pv = premise_fn(prem)
        if pv is False:
            return False, f"기준 {c['표기']}은 '{prem}' 요건이 있어 본 사업(카드 행위·매립면적 기준)에는 해당 없음"
        if pv is None:
            return None, None
    thr, op, lab = scale_of(D, node_id, c["표기"], c.get("비교"))
    f = c["필드"]
    if f == "규모.차로수":  # 카드에 차로수 항목이 없다
        missing.add("규모.차로수(CONTRACT 카드에 없음)")
        return None, f"기준 {lab} 대 본 사업 미기재({f})"
    v = cget(card, f)
    name, unit = FIELD_LABEL.get(f, (f, ""))
    if v is None:
        missing.add(f)
        return None, f"기준 {lab} 대 본 사업 미기재({f})"
    r = compare(v, thr, op)
    return r, f"기준 {name} {lab} 대 본 사업 {fmt(v)}{unit}"


def premise_factory(card):
    def fn(p):
        act = card.get("행위")
        area = cget(card, "규모.매립면적_m2")
        if p in ("매립수반", "매립없음"):
            if (act is not None and "매립" in act) or (area or 0) > 0:
                has = True
            elif act is not None:
                has = False
            else:
                has = None
            if has is None:
                return None
            return has if p == "매립수반" else (not has)
        raise ValueError(p)
    return fn


def node_trace(D, node_id):
    tid, n = D.nodes[node_id]
    own = n.get("협의요청시기_원문")
    if own:
        return own
    up = n.get("상위행")
    if up and up in D.nodes:
        return D.nodes[up][1].get("협의요청시기_원문") or []
    return []


def review_tag(D, tid):
    st = D.tables[tid].get("검토상태", "")
    return "자동추출 기준(사람 검수 전)" if "검수 전" in st else ""


def categories(D, card):
    """시설.종류 -> 시설범주 집합. None=종류 미기재, set()=미분류"""
    kind = cget(card, "시설.종류")
    if not kind:
        return None
    cats = set()
    for name, spec in D.assess["시설범주"].items():
        if any(k in kind for k in spec["키워드"]):
            cats.add(name)
    return cats


def gate_for(D, card, nd):
    """노드 적용 여부(시설 분류 등): True/False/None"""
    g = nd.get("게이트")
    if g:
        ins, outs = zones_in_out(D, card, ["항만구역", "신항만"])
        if ins and outs:
            return True  # 구역 걸침: 항만구역 기준(1)과 그 밖(2) 모두 후보 — 호출부에서 단정하지 않음
        zones = cget(card, "입지.구역")
        lu = cget(card, "입지.용도지역")
        zp = zone_has(card, ["항만구역", "신항만"])
        if zones is None or lu is None:
            hit = bool(zp) or (lu is not None and any_contains([u.get("이름", "") for u in lu], ["자연환경보전지역"]))
            port = True if hit else None
        else:
            port = bool(zp) or any_contains([u.get("이름", "") for u in lu], ["자연환경보전지역"])
        return port if g == "매립_항만등" else (None if port is None else (not port))
    cat = nd.get("범주")
    if cat is None:
        return True
    cats = categories(D, card)
    if cats is None or (not cats):
        return None
    if cat == "그밖":
        return not (cats & {"외곽시설", "계류시설"})
    return cat in cats


def eval_node(D, card, nd, missing):
    """노드 평가 -> dict(결과, 비교, 노드)"""
    pf = premise_factory(card)
    crits = []
    cmp_txt = []
    for c in nd["기준"]:
        r, t = eval_criterion(D, card, nd["노드"], c, missing, pf)
        crits.append(r)
        if t:
            cmp_txt.append(t)
    comb = tri_and(crits) if nd.get("결합") == "and" else tri_or(crits)
    if "전제노드" in nd:
        pn = nd["전제노드"]
        pr, pt = eval_criterion(D, card, pn["노드"], {"필드": pn["필드"], "표기": pn["표기"]}, missing, pf)
        comb = tri_and([pr, comb])
        if pt:
            cmp_txt.insert(0, f"[{pn['노드']}] " + pt)
    note = None
    if "도시지역폭" in nd and comb is True:
        comb, note = urban_width(D, card, nd, missing)
    return {"결과": comb, "비교": "; ".join(cmp_txt), "노드": nd["노드"], "단서": nd.get("단서"), "메모": note, "nd": nd}


def urban_width(D, card, nd, missing):
    w = nd["도시지역폭"]
    tid, n = D.nodes[nd["노드"]]
    assert w["원문표기"] in n["원문"], "도시지역폭 원문표기가 노드 원문에 없음"
    lu = cget(card, "입지.용도지역")
    if lu is None:
        missing.add("입지.용도지역")
        urban = None
    else:
        urban = any_contains([u.get("이름", "") for u in lu], D.assess["소규모환경영향평가"]["도시지역_패턴"])
    if urban is False:
        return True, "도시지역이 아니므로 폭 요건 없음(용도지역 기준)"
    width = cget(card, w["필드"])
    if width is None:
        missing.add(w["필드"])
        return None, "도시지역이면 폭 25미터 이상이어야 대상(노드 원문). 폭 미기재"
    if width >= w["값"]:
        return True, f"폭 {fmt(width)}m ≥ {w['값']}m"
    return None, f"도시지역이면 폭 {w['값']}m 미만이라 비대상이나, 고속국도·자동차전용도로·지하도로는 폭 요건 제외(노드 단서) — 도로 종류 확인 필요"


def gate_history(card):
    """합산·연계(비고 3·4·9·11) 확인에 필요한 이력. CONTRACT v2: 빈 배열=없음 확인, null=모름. (ok, 사유)"""
    h = card["_이력"]
    if h["v1"]:
        return False, "v1 카드의 문자열 이력은 '모름'으로 취급한다 — 별표 비고의 합산·누적 규정(같은 사업자의 동일 영향권역 사업 합산 등) 확인 불가"
    ex, ad = h["기존협의"], h["인접사업"]
    miss = [n for n, v in (("이력.기존협의", ex), ("이력.인접사업", ad)) if v is None]
    if miss:
        return False, "카드의 " + ", ".join(miss) + "이(가) null(모름)이라 별표 비고의 합산·누적 규정을 확인할 수 없다"
    if ex or ad:
        parts = []
        if ex:
            parts.append("기존 협의 " + "; ".join(f"{e.get('평가')}({e.get('일자')})" for e in ex))
        if ad:
            tot = sum(a.get("면적_m2") or 0 for a in ad)
            parts.append("인접 사업 " + "; ".join(str(a.get("내용"))[:40] for a in ad) + (f" (면적 합 {fmt(tot)}㎡)" if tot else ""))
        return False, "기존 협의·인접 사업이 있어 합산·누적 규정(같은 사업자·동일 영향권역·같은 종류 여부)을 확인해야 한다: " + " / ".join(parts)
    return True, ""


def b3_remarks(D, extra=()):
    ids = ["env-eia-b3:비고:3.", "env-eia-b3:비고:4.", "env-eia-b3:비고:9.", "env-eia-b3:비고:11."] + list(extra)
    out = []
    for i in ids:
        if i in D.nodes:
            out.append(f"{i} — {D.nodes[i][1]['원문'][:70]}…")
    return out


def strict_area_ok(D, card, nd, ins):
    """구역 걸침 시, 노드의 면적(부지면적) 기준을 적용구역 안 면적만으로도 충족하는가"""
    area = None
    for z in ins:
        if z["면적_m2"] is None:
            return False
        area = (area or 0) + z["면적_m2"]
    if area is None:
        return False
    for c in nd["기준"]:
        if c["필드"] == "규모.부지면적_m2" and not c.get("전제"):
            thr, op, lab = scale_of(D, nd["노드"], c["표기"], c.get("비교"))
            if compare(area, thr, op):
                return True
    return False


def eia_empty(pan, reason, 근거=None):
    return {"판정": pan, "근거": 근거 or "", "비교": "", "원문": "", "비고확인": [], "사유": reason}


# ───────────────────────── 환경영향평가 ─────────────────────────


def match_decl(D, card, 평가, missing):
    """CONTRACT 원칙 9: 규칙 파일이 '해당 호 없음'을 선언한 사업만 비대상 후보. 조건이 모두 참인 선언을 돌려준다(없으면 None)."""
    for d in D.decls:
        if d["평가"] != 평가:
            continue
        m = set()
        if match_when(d["when"], card, m) is True:
            return d
    return None


def decl_result(D, card, d, base_remarks, tag):
    ok, why = gate_history(card)
    tid = d["별표"]
    out = {"근거": f"{d['id']} ({d['별표']}: {d['검토한_호']})", "비교": "", "원문": "", "비고확인": base_remarks,
           "협의요청시기_원문": [], "검토상태": tag, "선언": {k: d[k] for k in ("id", "별표", "검토한_호", "결론", "대조")}}
    if ok:
        out["판정"] = "비대상"
        out["사유"] = f"원칙 9 선언 {d['id']}: {d['근거']} 카드 이력(기존협의·인접사업 모두 [] = 없음 확인)상 합산·누적 대상도 없다."
    else:
        out["판정"] = "확인 필요"
        out["사유"] = f"선언 {d['id']}(해당 호 없음)이 적용되나 비대상으로 단정할 수 없음: {why}"
    return out


def judge_eia(D, card, missing):
    A = D.assess["환경영향평가"]
    base = f"{A['근거']['법령']} {A['근거']['조문']}, {A['근거']['시행령']}"
    groups = []
    for g in A["그룹"]:
        m = set()
        w = match_when(g["when"], card, m)
        capped = False
        if w is False and "조건부_when" in g:
            m2 = set()
            w2 = match_when(g["조건부_when"], card, m2)
            if w2 is not False:
                w, capped, m = w2, True, m2
        if w is False:
            continue
        groups.append((g, w, capped, m))
    if card.get("사업유형") is None:
        missing.add("사업유형")
        return eia_empty("확인 필요", "사업유형이 없어 별표3 대응 행을 정할 수 없다", base)
    if not groups:
        d = match_decl(D, card, "환경영향평가", missing)
        if d:
            return decl_result(D, card, d, b3_remarks(D), review_tag(D, "env-eia-b3"))
        return eia_empty("확인 필요", f"사업유형 '{card.get('사업유형')}'에 대응하는 별표3 규칙이 없고 원칙 9 '해당 호 없음' 선언의 조건도 충족하지 않는다(선언 조건: 사업유형·시설종류·행위·구역 관할이 모두 확인되어야 함) — 별표3(env-eia-b3) 원문에서 해당 호를 직접 찾아야 한다", base)

    results = []  # (group, outcome, node_res, reasons)
    spans = []
    for g, w, capped, wm in groups:
        miss = set()
        nres = []
        for nd in g["노드"]:
            gv = gate_for(D, card, nd)
            if gv is False:
                continue
            r = eval_node(D, card, nd, miss)
            r["gate"] = gv
            nres.append(r)
        out, hit, reason = None, None, ""
        trues = [r for r in nres if r["결과"] is True]
        if w is None:
            out, reason = "확인 필요", "그룹 적용 여부를 알 수 없음(카드 미기재: " + ", ".join(sorted(wm)) + ")"
            missing |= wm
        elif trues:
            hit = trues[0]
            if hit["gate"] is None:
                out, reason = "확인 필요", "시설 종류가 법 정의 시설범주에 분류되지 않아 어느 노드가 적용되는지 확정할 수 없음(기준 이상 노드 있음)"
            elif hit.get("단서") and not (g.get("세부유형_제외") and card.get("세부유형") is not None and card.get("세부유형") not in g["세부유형_제외"]["값"]):
                out, reason = "확인 필요", "기준은 넘으나 노드 단서 확인 필요: " + hit["단서"]
            elif hit.get("메모") and "확인" in hit["메모"]:
                out, reason = "확인 필요", hit["메모"]
            else:
                out = "대상"
            if out == "대상" and capped:
                out, reason = "확인 필요", f"사업유형이 '{card.get('사업유형')}'로 기재되어 별표3 항만·어항시설 건설사업에 해당하는지(시설이 법상 항만시설·어항시설인지) 확인 필요"
        elif any(r["결과"] is None for r in nres):
            out, reason = "확인 필요", "카드 값 부족: " + ", ".join(sorted(miss))
            missing |= miss
        elif not nres:
            out, reason = "확인 필요", "시설 범주 게이트로 모든 노드가 제외되어 대응 노드를 확정할 수 없음"
        else:
            out = "비대상"
        # CONTRACT v2.1 세부유형: 호 원문이 종류를 제외하거나 별표3 적용 여부가 불분명한 종류
        sd = card.get("세부유형")
        sx, sc = g.get("세부유형_제외"), g.get("세부유형_확인")
        if sx and sd in sx["값"]:
            out, reason, hit = "비대상", f"세부유형 '{sd}': {sx['근거']}", None
        elif sx and sd is None and out == "대상":
            out, reason = "확인 필요", f"세부유형이 없다 — {sx['근거']}. 제외 종류인지 확인 필요(카드 세부유형 필요)"
            missing.add("세부유형")
        elif sc and sd in sc["값"]:
            out, reason = "확인 필요", f"세부유형 '{sd}': {sc['사유']}"
        # 원칙 6: 구역 걸침 — 대상은 구역 안 면적으로 확인되는 경우에만, 비대상은 총량이 모든 기준 미만일 때만(아래 종합에서 확인)
        pats = g.get("적용구역")
        if pats:
            ins, outs = zones_in_out(D, card, pats)
            if ins and outs:
                spans.append(g["id"])
                if out == "대상" and not strict_area_ok(D, card, hit["nd"], ins):
                    out = "확인 필요"
                    reason = (f"구역 걸침: 카드 구역이 {zdesc(ins)}(적용구역)와 {zdesc(outs)}(구역 밖)에 걸친다. 별표3 제4호는 {'·'.join(pats)} 안의 시설 건설사업을 대상으로 하나 "
                              "구역 밖 부분과의 합산·분리를 정하지 않아 총량 기준 초과만으로 대상이라 단정하지 않는다(CONTRACT 원칙 6). 총량 비교: " + hit["비교"])
        results.append((g, out, nres, reason, hit))

    # 종합
    dec = next((x for x in results if x[1] == "대상"), None)
    if dec:
        g, _, nres, _, hit = dec
        n = hit["노드"]
        tid, node = D.nodes[n]
        return {"판정": "대상", "근거": n, "비교": hit["비교"] + ("; " + hit["메모"] if hit.get("메모") else ""),
                "원문": node["원문"], "비고확인": b3_remarks(D), "사유": f"{g['설명']}에 해당. 협의 요청시기는 별표 노드의 협의요청시기 참조",
                "협의요청시기_원문": node_trace(D, n), "검토상태": review_tag(D, tid)}
    unc = [x for x in results if x[1] == "확인 필요"]
    if unc:
        g, _, nres, _r, hit = unc[0]
        reason = " / ".join(f"[{x[0]['설명']}] {x[3]}" for x in unc)
        r0 = hit or (nres[0] if nres else None)
        n = r0["노드"] if r0 else g["노드"][0]["노드"]
        tid, node = D.nodes[n]
        return {"판정": "확인 필요", "근거": ", ".join(sorted({r["노드"] for x in unc for r in x[2]})) or n,
                "비교": "; ".join(r["비교"] for x in unc for r in x[2] if r["비교"]), "원문": node["원문"],
                "비고확인": b3_remarks(D), "사유": reason, "협의요청시기_원문": node_trace(D, n), "검토상태": review_tag(D, tid)}
    # 모두 비대상 — 비대상 단정 게이트
    ok, why = gate_history(card)
    if card.get("행위") is None:   # 모름 ≠ 행위 없음: 비대상 단정 금지
        missing.add("행위")
        ok, why = False, "카드의 행위가 미기재(모름)라 별표3 다른 호 해당 여부를 확인할 수 없음"
    scope = card.get("행위") or []
    out_scope = [a for a in scope if a in ("산지전용", "농지전용", "벌채")]
    allnodes = [r for x in results for r in x[2]]
    cmp_txt = "; ".join(r["비교"] for r in allnodes if r["비교"])
    ids = ", ".join(sorted({r["노드"] for r in allnodes}))
    tid, node = D.nodes[allnodes[0]["노드"]]
    if not ok or out_scope:
        reason = why if not ok else f"행위 {out_scope}는 별표3 다른 호(산지·농지 개발 등)에 해당할 수 있으나 엔진이 대응 규칙을 갖고 있지 않다"
        return {"판정": "확인 필요", "근거": ids, "비교": cmp_txt + " → 해당 호 기준 미달", "원문": node["원문"],
                "비고확인": b3_remarks(D), "사유": "별표3 대응 호의 규모 기준에는 미달하나 비대상으로 단정할 수 없음: " + reason,
                "협의요청시기_원문": [], "검토상태": review_tag(D, tid)}
    return {"판정": "비대상", "근거": ids, "비교": cmp_txt, "원문": node["원문"], "비고확인": b3_remarks(D),
            "사유": ("; ".join(x[3] for x in results if x[3].startswith("세부유형")) + ". " if any(x[3].startswith("세부유형") for x in results) else "")
                    + "대응 호의 모든 규모 기준 미달(또는 제외 종류)이며, 카드 이력(기존협의·인접사업 모두 [] = 없음 확인)상 합산·누적 대상 없음. "
                    + ("구역이 걸쳐 있으나 총량이 모든 후보 기준 미만이라 어느 구역 기준을 적용해도 미달. " if spans else "")
                    + "엔진이 대응시키지 않은 다른 호의 부대사업은 별도 확인",
            "협의요청시기_원문": [], "검토상태": review_tag(D, tid)}


# ───────────────────────── 소규모환경영향평가 ─────────────────────────


def judge_small(D, card, eia, missing):
    S = D.assess["소규모환경영향평가"]
    base = f"{S['근거']['법령']} {S['근거']['조문']}, {S['근거']['시행령']}"
    tid = "env-eia-b4"
    tag = review_tag(D, tid)
    rem = [f"{i} — {D.nodes[i][1]['원문'][:60]}…" for i in ("env-eia-b4:비고:2.", "env-eia-b4:비고:4.", "env-eia-b4:비고:9.", "env-eia-b4:비고:11.") if i in D.nodes]
    if eia["판정"] == "대상":
        return {"판정": "비대상", "근거": "환경영향평가법 제43조제1항제2호", "비교": "", "원문": "",
                "비고확인": [], "사유": "소규모 환경영향평가는 환경영향평가 대상사업에 해당하지 아니하는 개발사업이 대상(제43조제1항제2호) — 환경영향평가 대상이므로 해당 없음", "검토상태": tag}
    if eia["판정"] == "확인 필요":
        return {"판정": "확인 필요", "근거": base, "비교": "", "원문": "", "비고확인": [],
                "사유": "환경영향평가 대상 여부가 확정되지 않아(제43조제1항제2호) 소규모 환경영향평가 대상 여부도 확정할 수 없다", "검토상태": tag}
    lu = cget(card, "입지.용도지역")
    zs = card.get("_zones")
    if lu is None and zs is None:
        missing.add("입지.용도지역")
        return {"판정": "확인 필요", "근거": base, "비교": "", "원문": "", "비고확인": [], "사유": "용도지역·구역 정보가 없어 별표4의 지역별 기준을 적용할 수 없다", "검토상태": tag}
    if card.get("행위") is None:
        missing.add("행위")
        return {"판정": "확인 필요", "근거": base, "비교": "", "원문": "", "비고확인": [],
                "사유": "카드의 행위가 미기재(모름) — 산지전용 등 별표4 다른 호의 적용 여부를 확인할 수 없다", "검토상태": tag}
    if any(x in card["행위"] for x in ("산지전용", "벌채")):
        return {"판정": "확인 필요", "근거": "env-eia-b4:4./가., env-eia-b4:4./나., env-eia-b4:비고:8.", "비교": "", "원문": "", "비고확인": rem,
                "사유": "산지전용 수반 — 별표4 제4호(산지)와 비고 8의 적용 구분을 확인해야 한다", "검토상태": tag}
    total = cget(card, "규모.부지면적_m2")
    unknown = []
    rows = []        # 용도지역 행: (노드, 기준, 면적, 이름)
    zone_rows = []   # 구역 행(개발제한구역·하천구역 등)
    lus = lu or []
    for u in lus:
        name, area = u.get("이름", ""), u.get("면적_m2")
        if area is None and len(lus) == 1:
            area = total
        spec = next((x for x in S["용도지역_노드"] if any(pp in name for pp in x["패턴"])), None)
        if spec is None:
            if any(pp in name for pp in S["도시지역_패턴"]):
                unknown.append(f"{name}: 도시지역은 별표4 제1호가목(6만㎡, 녹지 1만㎡)이 체육시설·골재채취·어항시설기본계획 개발사업 등 열거 사업에만 적용되어 사업 종류 확인 필요 ({S['도시지역_노드']})")
            else:
                unknown.append(f"{name}: 별표4 대응 노드 없음")
            continue
        if area is None:
            unknown.append(f"{name}: 해당 용도지역 면적 미기재")
            missing.add("입지.용도지역[].면적_m2")
            continue
        thr, op, lab = scale_of(D, spec["노드"], spec["표기"], spec.get("비교"))
        rows.append((spec["노드"], thr, area, name))
    for spec in S["구역_노드"]:
        for z in (zs or []):
            if any(pp in z["이름"] for pp in spec["패턴"]):
                a = z["면적_m2"] if z["면적_m2"] is not None else total
                if a is None:
                    unknown.append(f"{z['이름']}: 해당 구역 면적(또는 부지면적) 미기재")
                    missing.add("입지.구역[].면적_m2")
                    continue
                thr, op, lab = scale_of(D, spec["노드"], spec["표기"], spec.get("비교"))
                zone_rows.append((spec["노드"], thr, a, z["이름"]))
    allrows = rows + zone_rows
    cmp_parts = [f"[{n}] {nm} 기준 {fmt(t)}㎡ 대 본 사업(해당 구역·용도지역 면적) {fmt(a)}㎡" for n, t, a, nm in allrows]
    sum_ratio = sum(a / t for _, t, a, _ in rows)
    if len(rows) > 1:
        cmp_parts.append(f"비고 9 합산식 Σ(면적/기준)={sum_ratio:.2f} (1 이상이면 대상)")
    ids = [r[0] for r in allrows]
    ids_s = ", ".join(ids) or base
    nd0 = D.nodes[ids[0]][1] if ids else {"원문": ""}
    hit = None
    if rows and sum_ratio >= 1:
        hit = rows[0][0]
    for n, t, a, nm in zone_rows:
        if a >= t:
            hit = n
    if hit:
        return {"판정": "대상", "근거": hit, "비교": "; ".join(cmp_parts), "원문": D.nodes[hit][1]["원문"], "비고확인": rem,
                "사유": "별표4 지역별 기준 이상(용도지역 사이는 비고 9 합산식, 중복 시 비고 2). 개발사업 해당 여부와 비고 4(제외사업) 확인", "협의요청시기_원문": node_trace(D, hit), "검토상태": tag}
    if unknown:
        return {"판정": "확인 필요", "근거": ids_s, "비교": "; ".join(cmp_parts), "원문": nd0["원문"], "비고확인": rem,
                "사유": "; ".join(unknown), "검토상태": tag}
    if not allrows:
        return {"판정": "확인 필요", "근거": base, "비교": "", "원문": "", "비고확인": rem, "사유": "별표4에 대응하는 지역 구분이 카드에 없다(보호구역 등 미구조화 구역 확인 필요)", "검토상태": tag}
    # 전부 기준 미달. 원칙 6: 용도지역과 구역(또는 구역 둘 이상)이 겹치면 비고 9는 용도지역 사이 합산만 정하므로 총량을 가장 작은 기준과 비교
    thr_min = min(t for _, t, _, _ in allrows)
    mixed = len(allrows) >= 2 and bool(zone_rows)
    tot = total
    if tot is None and rows and not zone_rows and len(rows) == len(lus):
        tot = sum(a for _, _, a, _ in rows)
    if mixed and (tot is None or tot >= 0.6 * thr_min):
        missing.add("규모.부지면적_m2") if tot is None else None
        return {"판정": "확인 필요", "근거": ids_s + ", env-eia-b4:비고:2., env-eia-b4:비고:9.", "비교": "; ".join(cmp_parts), "원문": nd0["원문"], "비고확인": rem,
                "사유": "구역 걸침(원칙 6): 용도지역과 개발제한구역·하천구역 등이 겹치는데, 비고 9의 합산식은 용도지역 사이만 정하고 비고 2(중복 시 면적이 작은 기준 적용)가 구역별 면적에 어떻게 적용되는지 정해져 있지 않다. 구역별 기준은 각각 미달이나 총량("
                        + (fmt(tot) + "㎡" if tot is not None else "부지면적 미기재") + f")이 가장 작은 기준 {fmt(thr_min)}㎡의 60%를 넘거나 알 수 없어 단정하지 않는다", "검토상태": tag}
    ratio_max = max(a / t for _, t, a, _ in allrows)
    if ratio_max >= 0.6 or sum_ratio >= 0.6:
        return {"판정": "확인 필요", "근거": ids_s + ", " + S["조례_노드"], "비교": "; ".join(cmp_parts), "원문": nd0["원문"], "비고확인": rem,
                "사유": "기준에는 미달하나 최소 대상면적의 60% 이상이어서 시·도 조례가 정하는 지역이면 대상이 될 수 있다(별표4 제9호) — 조례 확인 필요", "검토상태": tag}
    ok, why = gate_history(card)
    if not ok:
        return {"판정": "확인 필요", "근거": ids_s, "비교": "; ".join(cmp_parts), "원문": nd0["원문"], "비고확인": rem,
                "사유": "규모는 미달하나 비대상 단정 불가: " + why, "검토상태": tag}
    return {"판정": "비대상", "근거": ids_s, "비교": "; ".join(cmp_parts), "원문": nd0["원문"], "비고확인": rem,
            "사유": "별표4 지역별 기준 미달, 최소 대상면적의 60% 미만(제9호 조례 해당 가능성 낮음), 카드 이력(기존협의·인접사업 [] = 없음 확인)상 합산 대상 없음. 보호구역 등 카드에 없는 구역 지정 여부는 별도 확인", "검토상태": tag}


# ───────────────────────── 재해영향평가 ─────────────────────────


def judge_disaster(D, card, missing):
    R = D.assess["재해영향평가"]
    base = f"{R['근거']['법령']} {R['근거']['조문']}, {R['근거']['시행령']}"
    tid = "disaster-b1"
    tag = review_tag(D, tid)
    t = card.get("사업유형")
    def _row_ok(r):
        ts = r["사업유형"] if isinstance(r["사업유형"], list) else [r["사업유형"]]
        if t not in ts:
            return False
        if r.get("시설종류_any"):
            k = cget(card, "시설.종류")
            return bool(k) and any(w in k for w in r["시설종류_any"])
        return True
    cands = [r for r in R["행_매핑"] if _row_ok(r)]
    row = next((r for r in cands if r.get("시설종류_any")), None) or (cands[0] if cands else None)
    rem = [f"{R['규모_노드']} — {D.nodes[R['규모_노드']][1]['원문'][:70]}…",
           "자연재해대책법 시행령 제6조제1항 단서(재해복구사업·부지조성 완료 지구의 개발사업 제외)"]
    for i in ("disaster-b1:비고:3.#2", "disaster-b1:비고:4."):
        if i in D.nodes:
            rem.append(f"{i} — {D.nodes[i][1]['원문'][:60]}…")
    if t is None:
        missing.add("사업유형")
        return {"판정": "확인 필요", "근거": base, "비교": "", "원문": "", "비고확인": [], "사유": "사업유형 미기재", "검토상태": tag}
    if row is None:
        d = match_decl(D, card, "재해영향평가", missing)
        if d:
            return decl_result(D, card, d, rem, tag)
    if row is None:
        return {"판정": "확인 필요", "근거": base + " (별표1 제2호 개발사업 열거표)", "비교": "", "원문": "", "비고확인": rem,
                "사유": f"사업유형 '{t}'에 대응하는 별표1 개발사업 행을 엔진이 정하지 못했다. 열거표에 없는 사업은 대상이 아닐 수 있으나 단정하지 않는다. 주된 인허가가 열거 행에 해당하는지 확인", "검토상태": tag}
    sd = card.get("세부유형")
    nid = row["노드"]
    if row.get("세부유형_노드") and sd in row["세부유형_노드"]:
        nid = row["세부유형_노드"][sd]
    node = D.nodes[nid][1]
    sub = {"근거": nid, "원문": node["원문"], "비고확인": rem, "검토상태": tag, "협의요청시기_원문": node_trace(D, nid)}
    if row.get("세부유형_제외") and sd in row["세부유형_제외"]:
        ok, why = gate_history(card)
        return dict(sub, 판정="비대상" if ok else "확인 필요", 비교=f"세부유형 '{sd}'는 행 범위({'·'.join(row['세부유형_해당'])}) 밖",
                    사유="별표1 행 원문의 범위 제한(" + row["단서"] + ")에 해당하지 않음" + ("" if ok else "; 단 " + why))
    if row.get("세부유형_해당") and sd is None:
        missing.add("세부유형")
        return dict(sub, 판정="확인 필요", 비교="", 사유="행 범위 제한(" + row["단서"] + ")을 확인하려면 세부유형이 필요")
    if row.get("시설구분_any") and sd not in row.get("세부유형_시설구분_면제", []):
        kd = cget(card, "시설.구분")
        if kd is None:
            missing.add("시설.구분")
            return dict(sub, 판정="확인 필요", 비교="", 사유="행 범위 제한(" + row["단서"] + ")을 확인하려면 시설.구분이 필요")
        if kd not in row["시설구분_any"]:
            ok, why = gate_history(card)
            return dict(sub, 판정="비대상" if ok else "확인 필요", 비교=f"시설구분 '{kd}'는 행 범위({'·'.join(row['시설구분_any'])}) 밖",
                        사유="별표1 행 원문의 범위 제한(" + row["단서"] + ")에 해당하지 않음" + ("" if ok else "; 단 " + why))
    if row.get("확인필요"):
        return dict(sub, 판정="확인 필요", 비교="", 사유=row["단서"])
    crit = []
    cmp = []
    for c in R["규모_기준"]:
        if c["필드"] == "규모.부지면적_m2" and row.get("부지기준"):
            c = dict(c, 표기=row["부지기준"], 비교="이상")  # 공장설립 승인은 1만㎡(비고 1 괄호)
        thr, op, lab = scale_of(D, R["규모_노드"], c["표기"], c.get("비교"))
        v = cget(card, c["필드"])
        name, unit = FIELD_LABEL.get(c["필드"], (c["필드"], ""))
        if v is None:
            missing.add(c["필드"])
            crit.append(None)
            cmp.append(f"기준 {name} {lab} 대 본 사업 미기재")
        else:
            crit.append(compare(v, thr, op))
            cmp.append(f"기준 {name} {lab} 대 본 사업 {fmt(v)}{unit}")
    r = tri_or(crit)
    zones = cget(card, "입지.구역")
    zs = card.get("_zones") or []
    total = cget(card, "규모.부지면적_m2")
    risk = [z for z in zs if any(w in z["이름"] for w in R["위험지구"])]
    if risk:
        ra = sum(z["면적_m2"] for z in risk if z["면적_m2"] is not None)
        if all(z["면적_m2"] is not None for z in risk) and total is not None and ra >= total:
            return dict(sub, 판정="대상", 비교="; ".join(cmp) + f"; 위험지구 면적 {fmt(ra)}㎡ ≥ 부지면적 {fmt(total)}㎡(전부 포함)", 사유="비고 1 단서: 개발사업 부지의 전부가 자연재해위험개선지구·해일위험지구에 포함되면 규모와 무관하게 모든 대상 개발사업에 협의")
    if r is True:
        return dict(sub, 판정="대상", 비교="; ".join(cmp), 사유="비고 1: 부지면적 5천㎡ 이상 또는 길이 2km 이상(원문). 행 범위·시행령 제6조제1항 제외사유·위험지구 특례는 별도 확인")
    if r is None:
        return dict(sub, 판정="확인 필요", 비교="; ".join(cmp), 사유="카드 값 부족으로 비고 1의 규모 기준을 비교할 수 없다")
    # 기준 미달
    if zones is None:
        missing.add("입지.구역")
        return dict(sub, 판정="확인 필요", 비교="; ".join(cmp), 사유="규모는 미달하나 비고 1 단서(부지 전부가 자연재해위험개선지구·해일위험지구에 포함되면 모두 대상) 확인을 위한 구역 정보가 없다")
    if risk and (any(z["면적_m2"] is None for z in risk) or total is None):
        return dict(sub, 판정="확인 필요", 비교="; ".join(cmp), 사유="규모는 미달하나 위험지구 포함 — 위험지구 면적 또는 부지면적이 없어 부지 전부가 위험지구에 포함되는지(비고 1 단서) 판단할 수 없다")
    ok, why = gate_history(card)
    if not ok:
        return dict(sub, 판정="확인 필요", 비교="; ".join(cmp), 사유="규모는 미달하나 비대상 단정 불가: " + why)
    return dict(sub, 판정="비대상", 비교="; ".join(cmp), 사유="비고 1 규모 기준 미달, 부지 전부가 위험지구에 포함되지는 않음(단서 미해당), 카드 이력(기존협의·인접사업 [] = 없음 확인)상 합산 대상 없음")


# ───────────────────────── 주된 인허가·의제·별도 인허가 ─────────────────────────


def cite(law, art, hang=None):
    return f"{law} {art}" + (f"{hang}" if hang else "")


def select_main(D, card, missing, confirm):
    t = card.get("사업유형")
    if t is None:
        missing.add("사업유형")
        confirm.append({"항목": "사업유형", "사유": "사업유형이 없어 주된 인허가를 정할 수 없음", "확인방법": "카드 보완"})
        return []
    chosen = []
    cand = [r for r in D.main if t in r["when"]["사업유형"]]
    if not cand:
        confirm.append({"항목": f"주된 인허가({t})", "사유": f"사업유형 '{t}'에 대한 주된 인허가 규칙이 엔진에 없음", "확인방법": "원문 조문 / permit-law 스킬로 근거법 검색"})
        return []
    for r in cand:
        cond = ""
        extra = {k: v for k, v in r["when"].items() if k not in ("사업유형", "관리청")}
        if extra:
            m = set()
            ev = match_when(extra, card, m)
            if ev is False:
                continue
            if ev is None:
                missing |= m
                lab = r.get("후보표지")
                cond = "[조건부 — " + (lab if lab else ", ".join(sorted(m)) + " 미확정") + "] "
                key = "주된 인허가 선택 조건(" + ", ".join(sorted(m)) + ")"
                if not any(c["항목"] == key for c in confirm):
                    confirm.append({"항목": key, "사유": ("사업유형 안에서 종류(세부유형)에 따라 주된 인허가 조문이 다른데 카드에 세부유형이 없다 — 종류별 후보를 조건부로 모두 제시함. " if "세부유형" in m else "") + f"규칙 {r['id']}의 적용 조건을 카드로 알 수 없어 조건부로 제시함", "확인방법": "카드 보완(세부유형) / 원문 조문"})
        w = r["when"].get("관리청")
        if w is not None:
            x = cget(card, "시행자.관리청")
            if x is None:
                cond += "[조건부 — " + ("관리청이면" if w else "관리청이 아니면") + "] "
            elif x != w:
                continue
        chosen.append((r, cond))
    if any("관리청" in c for _, c in chosen):
        missing.add("시행자.관리청")
        confirm.append({"항목": "시행자가 관리청인지", "사유": "카드의 시행자.관리청이 null — 관리청 여부에 따라 주된 인허가가 달라져 두 경우를 모두 제시함", "확인방법": "원문 조문(해당 법의 관리청 정의)"})
    return chosen


def build_main(D, chosen, confirm):
    mains, deems = [], []
    for r, cond in chosen:
        pre = cond
        for m in r["주된"]:
            mains.append({"명칭": m["명칭"], "근거": cite(m["법령"], m["조문"], m["항"]), "파일": D.law_file(m["법령"]) or "", "선정사유": pre + m["선정사유"], "_rule": r["id"]})
        for e in r["의제"]:
            g = D.graph_by_key.get((e["법령"], e["조문"]))
            hos = []
            note = e["비고"]
            if g and g["항목"]:
                for h in g["항목"]:
                    pied = ", ".join(f"{c['법령']} " + "·".join(c["조문"]) for c in h["인용"])
                    hos.append({"호": int(h["호"]) if str(h["호"]).isdigit() else h["호"], "피의제": pied, "인허가": h["원문"][:240], "인허가_원문": h["원문"], "_cites": h["인용"]})
            else:
                note = (note + " " if note else "") + "graph.json에 호 목록이 없어(파싱 불가 또는 항목 0) 원문 확인 필요"
            pn = partial_notes(hos)
            deems.append({"모조항": cite(e["법령"], e["조문"]), "호": hos, "시점": pre + e["시점"],
                          "비고": ("의제 효과는 관계 행정기관과 협의한 사항에 한정됨. " if hos else "") + (note or "") + (" " + " ".join(pn) if pn else ""),
                          "_rule": r["id"], "_적용구역": r.get("적용구역")})
        for c in r.get("확인필요", []):
            confirm.append(c)
    merged = []
    for d in deems:
        same = next((x for x in merged if x["모조항"] == d["모조항"]), None)
        if same:
            if d["시점"] not in same["시점"]:
                same["시점"] += " / " + d["시점"]
        else:
            merged.append(d)
    return mains, merged


W56 = [(1, ["건축", "공작물"]), (2, ["형질변경", "형질 변경"]), (3, ["토석"]), (4, ["분할"]), (5, ["물건", "쌓아"])]
N56 = {1: "건축물의 건축·공작물 설치", 2: "토지의 형질변경", 3: "토석의 채취", 4: "토지 분할", 5: "물건 적치"}


def art_segments(text, art):
    """원문에서 art(예: 제56조)가 나오는 곳마다 그 뒤 범위 문구(다음 '같은 법 제'·'「' 전까지)를 돌려준다"""
    out = []
    for m in re.finditer(re.escape(art) + r"(?!의\d)", text):
        tail = text[m.start():m.start() + 170]
        cut = len(tail)
        for k in ("같은 법 제", "「", "및 같은 법"):
            j = tail.find(k, len(art))
            if j != -1:
                cut = min(cut, j)
        out.append(tail[:cut])
    return out


def scope56(seg):
    """국토계획법 제56조 인용 문구가 의제하는 제1항 호 집합. 제한 문구가 없으면 전부(1~5)"""
    m = re.search(r"제56조제1항제(\d+)호((?:\s*[ㆍ·및,]\s*(?:제)?\d+호)*)", seg)
    if m:
        return {int(m.group(1))} | {int(x) for x in re.findall(r"\d+", m.group(2))}
    m = re.search(r"제56조제1항\(제(\d+)호는 제외한다\)", seg)
    if m:
        return {1, 2, 3, 4, 5} - {int(m.group(1))}
    w = {n for n, ws in W56 if any(x in seg for x in ws)}
    return w or {1, 2, 3, 4, 5}


def scope_of_hos(h):
    """호 h가 국토계획법 제56조를 어떤 범위로 의제하는지 (집합, 원문 구절). 인용이 없으면 None"""
    if not any(norm(c["법령"]) == norm("국토의 계획 및 이용에 관한 법률") and "제56조" in c["조문"] for c in h["_cites"]):
        return None
    segs = art_segments(h["인허가_원문"], "제56조")
    if not segs:
        return {1, 2, 3, 4, 5}, ""
    sc = set()
    for sg in segs:
        sc |= scope56(sg)
    return sc, segs[0]


def partial_notes(hos):
    notes = []
    for h in hos:
        r = scope_of_hos(h)
        if r and r[0] != {1, 2, 3, 4, 5}:
            nums = sorted(r[0])
            desc = "·".join(N56[n] for n in nums)
            h["범위"] = f"국토계획법 제56조제1항 제{'·'.join(map(str, nums))}호({desc})만 의제"
            notes.append(f"[부분 의제] 호 {h['호']}: 개발행위허가(국토의 계획 및 이용에 관한 법률 제56조) 중 제1항 제{'·'.join(map(str, nums))}호({desc})만 의제된다(원문: \"{r[1].strip()[:70]}\"). 나머지 개발행위(" + "·".join(N56[n] for n in range(1, 6) if n not in nums) + ")는 별도 허가.")
    return notes


def covered_by(deems, law, art, needed=None):
    """의제 호 인용에 (법령, 조문)이 있으면 (모조항, 호, 부모)를 반환. needed(제56조 호 집합)가 있으면 그 범위를 모두 덮는 호만 인정.
    덮는 호는 없고 일부만 덮는 호가 있으면 ('부분', [...])"""
    partial = []
    for d in deems:
        for h in d["호"]:
            for c in h["_cites"]:
                if norm(c["법령"]) == norm(law) and art in c["조문"]:
                    if needed is not None and "제56조" == art:
                        r = scope_of_hos(h)
                        if r and not needed <= r[0]:
                            partial.append((d["모조항"], h["호"], r[0]))
                            continue
                    return d["모조항"], h["호"], d
    if partial:
        return "부분", partial, None
    return None


def partial_qualifier(deems, hit, art):
    """일반 호에서 그 조문 뒤에 붙은 '만 해당'·'한정'·'제외' 같은 범위 문구(부분 의제 가능성) 발췌"""
    d_name, hn, d = hit
    for h in d["호"]:
        if h["호"] != hn:
            continue
        for sg in art_segments(h["인허가_원문"], art):
            if any(k in sg for k in ("만 해당", "한정", "제외")):
                return sg.strip()[:90]
    return None


def trigger_target(D, tr):
    if "인허가" in tr and tr["인허가"] in D.permit_by_name and "법령" not in tr:
        p = D.permit_by_name[tr["인허가"]]
        return p["법령"], p["조문"]
    return tr["법령"], tr["조문"]


def build_separate(D, card, deems, mains, missing, confirm):
    out, merged = [], {}
    has_deem_parent = any(d["호"] for d in deems)
    unk_fields = set()
    unk_names = []   # 값이 없어 평가하지 못한 인허가
    acts = card.get("행위") or []
    for tr in D.triggers:
        m = set()
        r = match_when(tr["when"], card, m)
        if r is None:
            unk_fields |= m
            unk_names.append(tr["인허가"])
            continue
        if r is False:
            continue
        law, art = trigger_target(D, tr)
        main_arts = {(x["근거"].split(" 제")[0], "제" + x["근거"].split(" 제")[1].split("조")[0] + "조") for x in mains if " 제" in x["근거"]}
        if (law, art) in main_arts:
            continue  # 주된 인허가 자체
        needed = None
        if tr.get("호범위"):
            needed = set()
            for a in acts:
                needed |= set(tr["호범위"].get(a, []))
            needed = needed or None
        cov = covered_by(deems, law, art, needed)
        note_extra = ""
        reason = "의제 조항에 없음" if has_deem_parent else "행위·구역 트리거"
        pan = tr["판정"]
        if cov and cov[0] != "부분":
            d = cov[2]
            pats = d.get("_적용구역")
            outs = zones_in_out(D, card, pats)[1] if pats else []
            ins = zones_in_out(D, card, pats)[0] if pats else []
            if outs and ins:
                names = zdesc(outs)
                note_extra = (f"의제 효과는 {'·'.join(pats)} 안 부분에만 미친다. 카드 구역이 구역 밖({names})에 걸쳐 있어 그 부분은 {cov[0]} 제{cov[1]}호로 의제되지 않으므로 "
                              "별도 허가가 " + ("필요하다" if tr["id"] in ("T-공유수면점용", "T-공유수면매립") else "필요한지 구역별로 확인해야 한다") + "(CONTRACT 원칙 6)")
                if all("공유수면" in z["이름"] and z["면적_m2"] for z in outs) and tr["id"] in ("T-공유수면점용", "T-공유수면매립"):
                    pan = "필요"
                else:
                    pan = "확인 필요"
                merged.setdefault((cov[0], cov[1]), []).append(tr["id"] + "(구역 안만)")
            else:
                merged.setdefault((cov[0], cov[1]), []).append(tr["id"])
                q = partial_qualifier(deems, cov, art)
                if q:
                    for dd in deems:
                        if dd["모조항"] == cov[0] and f"[범위 문구] 호 {cov[1]}" not in dd["비고"]:
                            dd["비고"] += f" [범위 문구] 호 {cov[1]}에 '{q}' 같은 범위 제한이 있어 {tr['인허가']}가 전부 의제되는지 원문 확인 필요."
                continue
        elif cov and cov[0] == "부분":
            mp, hn, sc = cov[1][0]
            note_extra = (f"의제 호({mp} 제{hn}호)는 개발행위허가 중 제1항 제{'·'.join(map(str, sorted(sc)))}호만 의제하나 카드 행위는 제{'·'.join(map(str, sorted(needed)))}호에 해당해 범위 밖이다(부분 의제)")
        item = {"인허가": tr["인허가"], "근거": f"{law} {art}", "사유": reason, "판정": pan,
                "설명": tr["사유"] + (f" / 비고: {tr['비고']}" if tr.get("비고") else "") + (" / " + note_extra if note_extra else ""), "_id": tr["id"]}
        if tr["인허가"] in [o["인허가"] for o in out]:
            continue
        out.append(item)
    if unk_fields:
        missing |= unk_fields
        names = [n for n in dict.fromkeys(unk_names) if n not in {o["인허가"] for o in out}]
        confirm.append({"항목": "별도 인허가 판정에 필요한 카드 값: " + ", ".join(sorted(unk_fields)), "사유": "해당 값이 null이라 일부 행위·구역 트리거(별도 인허가 후보)를 평가하지 못했다" + (" — 평가하지 못한 인허가(해당 여부 확인 필요): " + ", ".join(names) if names else ""), "확인방법": "카드 보완"})
    for d in deems:
        for h in d["호"]:
            h["카드관련"] = [tid for (mp, hn), ids in merged.items() if mp == d["모조항"] and hn == h["호"] for tid in ids]
    return out


EVAL_KEYS = [
    ("소규모환경영향평가", lambda t: "소규모 환경영향평가" in t or "소규모환경영향평가" in t),
    ("환경영향평가", lambda t: "환경영향평가" in t and "소규모" not in t and "전략" not in t),
    ("재해영향평가", lambda t: "재해영향" in t),
    ("교통영향평가", lambda t: "교통영향평가" in t),
    ("에너지사용계획 협의", lambda t: "에너지사용계획" in t),
    ("해양이용협의", lambda t: "해양이용" in t),
]


def eval_deems(deems):
    """CONTRACT 원칙 7: 선정된 주된 인허가의 의제 호 중 평가·협의를 의제하는 호. {평가: ["모조항 제N호: 원문"]}"""
    res = {}
    for d in deems:
        for h in d["호"]:
            t = h["인허가_원문"]
            for name, f in EVAL_KEYS:
                if f(t):
                    res.setdefault(name, []).append(f"{d['모조항']} 제{h['호']}호: {t[:100]}")
    return res


def other_assessments(D, card, deems, missing):
    res = []
    cov_marine = any(covered_by(deems, "공유수면 관리 및 매립에 관한 법률", a) for a in ("제8조", "제28조"))
    for e in D.assess["기타"]:
        m = set()
        r = match_when(e["when"], card, m)
        if r is False:
            continue
        reason = e["사유"]
        if r is None:
            reason += " (카드 미기재 값: " + ", ".join(sorted(m)) + " — 해당 여부 미확정)"
        if e["평가"] == "해양이용협의" and cov_marine:
            reason += " ※ 이 사업은 선정된 주된 인허가의 의제 조항에 공유수면 점용·사용허가 또는 매립면허가 있어, 의제되더라도 협의 대상이다(제9조제3항)."
        res.append({"평가": e["평가"], "판정": "확인 필요", "근거": f"{e['법령']} {e['조문']}", "사유": reason})
    return res


NOTE7 = " ※ 협의 의제(CONTRACT 원칙 7): 선정된 주된 인허가의 의제 조항이 이 협의를 받은 것으로 본다고 정한다. 이는 협의 절차에 대한 의제이며 대상 여부는 별표 기준으로 따로 판정한 결과다(환경영향평가 별표3 비고 1·소규모 별표4 비고 3·재해 별표1 비고 4)."


def annotate_eval_deems(card, deems, eia, small, dis, others):
    ev = eval_deems(deems)
    for key, x in (("환경영향평가", eia), ("소규모환경영향평가", small), ("재해영향평가", dis)):
        if key in ev:
            x["협의의제"] = ev[key]
            x["사유"] = x["사유"] + NOTE7
    names = {o["평가"]: o for o in others}
    for key in ("교통영향평가", "에너지사용계획 협의", "해양이용협의"):
        if key in ev:
            if key not in names:
                src = {"교통영향평가": "도시교통정비 촉진법 제16조", "에너지사용계획 협의": "에너지이용 합리화법", "해양이용협의": "해양이용영향평가법 제9조"}[key]
                o = {"평가": key, "판정": "확인 필요", "근거": src, "사유": "별표 미구조화 — 대상 여부는 별표로 확인한다."}
                others.append(o)
            else:
                o = names[key]
            o["협의의제"] = ev[key]
            o["사유"] += NOTE7
    if "전략환경영향평가" in ev:
        pass
    return ev


def build_procedure(D, card, mains, deems, sep, eia, small, dis, others):
    steps = []
    pre = []
    for name, x, ref in (("환경영향평가", eia, None), ("소규모 환경영향평가", small, None), ("재해영향평가등", dis, None)):
        if x["판정"] in ("대상", "확인 필요"):
            tm = x.get("협의요청시기_원문") or []
            pre.append(name + f"({x['판정']})" + ("[협의 의제]" if x.get("협의의제") else "") + (": " + " / ".join(tm) if tm else ""))
    for o in others:
        pre.append(o["평가"] + "(확인 필요)" + ("[협의 의제]" if o.get("협의의제") else ""))
    n = 1
    if pre:
        basis = []
        for x in (eia, small, dis):
            if x["판정"] in ("대상", "확인 필요") and x.get("근거"):
                basis.append(x["근거"])
        steps.append({"단계": n, "이름": "영향평가·협의 이행(주된 인허가 승인 전 — 협의 요청시기는 각 별표 노드 참조)", "근거": "; ".join(basis[:3]) or "환경영향평가법 제22조", "동시진행": pre})
        n += 1
    need = [s for s in sep if s["판정"] == "필요"]
    if need:
        steps.append({"단계": n, "이름": "의제되지 않는 인허가 취득", "근거": "; ".join(s["근거"] for s in need), "동시진행": [s["인허가"] for s in need]})
        n += 1
    return steps, n


def add_rule_steps(D, chosen, steps, n):
    for r, cond in chosen:
        for s in r["절차"]:
            steps.append({"단계": n, "이름": ("[조건부] " if cond else "") + s["이름"], "근거": cite(s["법령"], s["조문"], s.get("항")), "동시진행": s.get("동시진행", [])})
            n += 1
    return n


# ───────────────────────── 실행 ─────────────────────────


SEA_NOTE = " ※ 해상 면적을 부지면적으로 봄(해석 확인): 카드 규모.부지면적_m2는 육상 부지+점용·사용 수면+매립 면적의 합이고, 이것이 평가 법령의 '부지면적·사업면적'과 같은지는 법령 해석 사항이다."


def sea_note(card, eia, small, dis, confirm):
    """CONTRACT v2.1: 해상 사업에서 규모.부지면적_m2를 판정에 쓰면 사유에 표기하고 확인_필요에 올린다."""
    if cget(card, "입지.해상") is not True:
        return
    a = cget(card, "규모.부지면적_m2")
    if a is None:
        return
    used = []
    for nm, x in (("환경영향평가", eia), ("소규모 환경영향평가", small), ("재해영향평가", dis)):
        c = x.get("비교") or ""
        if "부지면적" in c or "사업면적" in c or fmt(a) + "㎡" in c:
            if SEA_NOTE not in x["사유"]:
                x["사유"] += SEA_NOTE
            used.append(nm)
    if used:
        confirm.append({"항목": "해상 사업의 부지면적 정의", "사유": "판정(" + ", ".join(used) + ")에 부지면적 " + fmt(a) + "㎡를 썼다. " + SEA_NOTE.strip(" ※"), "확인방법": "원문 조문 / 법령 해석(환경영향평가법 시행령 별표3 '사업면적' 정의)"})


def run(card, D=None):
    D = D or Data()
    card = normalize_card(card)
    missing, confirm = set(), []
    chosen = select_main(D, card, missing, confirm)
    mains, deems = build_main(D, chosen, confirm)
    t = card.get("사업유형")
    zones = cget(card, "입지.구역")
    if t == "항만" and (zones is None or not zone_has(card, ["항만구역", "신항만"])):
        confirm.append({"항목": "항만구역 해당 여부", "사유": "사업유형이 항만이나 카드 구역에 항만구역이 없다 — 구역에 따라 근거법이 달라진다(항만법 제2조제4호)", "확인방법": "원문 조문 / 항만구역 고시"})
    if t == "어항" and (zones is None or not zone_has(card, ["어항구역"])):
        confirm.append({"항목": "어항구역 해당 여부", "사유": "사업유형이 어항이나 카드 구역에 어항구역이 없다(어촌ㆍ어항법 제2조제4호)", "확인방법": "원문 조문 / 어항구역 고시"})
    if t == "공유수면점용" and zones is not None and zone_has(card, ["항만구역", "어항구역"]):
        confirm.append({"항목": "입지별 근거법 선택", "사유": "공유수면 점용이지만 항만구역·어항구역에 걸쳐 있어 항만법 제9조(항만개발사업 허가) 또는 어촌ㆍ어항법 제23조·제38조가 주된 근거일 수 있다 — 별도 인허가 후보에 표시함", "확인방법": "원문 조문"})
    sep = build_separate(D, card, deems, mains, missing, confirm)
    eia = judge_eia(D, card, missing)
    small = judge_small(D, card, eia, missing)
    dis = judge_disaster(D, card, missing)
    others = other_assessments(D, card, deems, missing)
    ev = annotate_eval_deems(card, deems, eia, small, dis, others)
    sea_note(card, eia, small, dis, confirm)
    for r_, _c in chosen:
        pats = r_.get("적용구역")
        if pats:
            ins, outs = zones_in_out(D, card, pats)
            if ins and outs:
                confirm.append({"항목": "구역 걸침(원칙 6)", "사유": f"카드 구역이 {zdesc(ins)}와 {zdesc(outs)}에 걸쳐 있다. 주된 인허가({r_['id']})와 그 의제는 {'·'.join(pats)} 안 부분에 적용되고, 구역 밖 부분은 해당 구역의 법령(예: 공유수면 점용·사용허가)으로 따로 처리해야 한다. 별표의 합산·분리 규정이 없으면 구역별로 각각 판단한다", "확인방법": "원문 조문 / 구역 고시"})
                break
    steps, n = build_procedure(D, card, mains, deems, sep, eia, small, dis, others)
    n = add_rule_steps(D, chosen, steps, n)
    for d in deems:
        if d["호"]:
            steps.append({"단계": n, "이름": "의제 효과 발생: " + d["시점"], "근거": d["모조항"], "동시진행": []})
            n += 1
    if any(o["평가"] == "해양이용협의" for o in others):
        for s in steps:
            if s["이름"].startswith("의제 효과"):
                s["이름"] += " (공유수면 인허가 의제 시 해양이용협의를 먼저 마칠 것 — 해양이용영향평가법 제9조제3항)"
    # 미판정 평가 → 확인_필요
    for nm, x in (("환경영향평가", eia), ("소규모 환경영향평가", small), ("재해영향평가", dis)):
        if x["판정"] == "확인 필요":
            confirm.append({"항목": nm + " 대상 여부", "사유": x["사유"], "확인방법": "별표 원문 / 시행령 / 조례"})
    for s in sep:
        if s["판정"] == "확인 필요":
            confirm.append({"항목": s["인허가"] + " 해당 여부", "사유": s["설명"], "확인방법": "원문 조문"})
    for o in others:
        confirm.append({"항목": o["평가"] + " 대상 여부", "사유": o["사유"], "확인방법": "원문 조문 / 시행령 별표"})
    confirm.append({"항목": "지역·조례·고시", "사유": "시·도·시군구 조례의 강화 기준, 고시·업무처리요령, 권한 위임은 이 엔진이 다루지 않는다", "확인방법": "조례 / 고시"})
    thr_info = {tid: {"확인일": t.get("확인일"), "법령_현행": t.get("법령_현행"), "검토상태": t.get("검토상태")} for tid, t in D.tables.items()}
    sync = jload(ROOT / "data" / "sync-meta.json")
    for d in deems:
        for h in d["호"]:
            h.pop("_cites", None)
            h.pop("인허가_원문", None)
    clean = lambda lst: [{k: v for k, v in x.items() if not k.startswith("_")} for x in lst]
    return {
        "card_id": card.get("id"),
        "엔진버전": ENGINE_VERSION,
        "데이터기준": {"laws_sync": f"기준일 {sync['기준일']} (legalize-kr {sync['원본커밋'][:7]})", "thresholds": thr_info, "카드_기준일": card.get("기준일")},
        "주된_인허가": clean(mains),
        "의제": clean(deems),
        "별도_인허가": [{k: v for k, v in s.items() if not k.startswith("_")} for s in sep],
        "영향평가": {"환경영향평가": eia, "소규모환경영향평가": small, "재해영향평가": dis, "기타": others},
        "절차": steps,
        "확인_필요": confirm,
        "카드_미기재_값": sorted(missing),
    }


# ───────────────────────── Markdown ─────────────────────────


def to_md(r):
    L = [f"# 판정 결과 — {r['card_id']}", "",
         f"엔진 {r['엔진버전']} · 카드 기준일 {r['데이터기준'].get('카드_기준일')} · 법령 데이터 {r['데이터기준']['laws_sync']}", "",
         "> 별표 수치는 `curated/thresholds/`의 자동추출본(사람 검수 전)에서 읽었다. 판정은 보조 자료이며 결론에 쓰는 조문·별표는 원문으로 확인한다.", "",
         "## 1. 주된 인허가", ""]
    if r["주된_인허가"]:
        L += ["| 인허가 | 근거 | 선정사유 |", "|---|---|---|"]
        L += [f"| {x['명칭']} | {x['근거']} | {x['선정사유']} |" for x in r["주된_인허가"]]
    else:
        L.append("(선정하지 못함 — 확인 필요 참조)")
    L += ["", "## 2. 의제", ""]
    if not r["의제"]:
        L.append("선정된 주된 인허가에 대해 `graph.json`에서 찾은 의제 조항이 없다.")
    for d in r["의제"]:
        L += [f"### {d['모조항']}", f"- 의제 시점: {d['시점']}", f"- 비고: {d['비고']}", ""]
        if d["호"]:
            L += ["| 호 | 피의제 | 인허가(원문 발췌) | 카드 관련 |", "|---|---|---|---|"]
            for h in d["호"]:
                L.append(f"| {h['호']} | {h['피의제']} | {h['인허가'][:110].replace('|', '/')} | {', '.join(h.get('카드관련', [])) or ''} |")
        L.append("")
    L += ["## 3. 별도 인허가", ""]
    if r["별도_인허가"]:
        L += ["| 인허가 | 근거 | 사유 | 판정 | 설명 |", "|---|---|---|---|---|"]
        L += [f"| {s['인허가']} | {s['근거']} | {s['사유']} | {s['판정']} | {s['설명']} |" for s in r["별도_인허가"]]
    else:
        L.append("없음(카드의 행위·구역 기준)")
    L += ["", "## 4. 영향평가", ""]
    for k in ("환경영향평가", "소규모환경영향평가", "재해영향평가"):
        x = r["영향평가"][k]
        tag = f" ({x['검토상태']})" if x.get("검토상태") else ""
        L += [f"### {k}: **{x['판정']}**{tag}", f"- 근거: {x['근거']}", f"- 비교: {x['비교'] or '-'}", f"- 사유: {x['사유']}"]
        if x.get("원문"):
            L.append(f"- 별표 원문: {x['원문'][:200]}")
        if x.get("협의요청시기_원문"):
            L.append("- 협의 요청시기(원문): " + " / ".join(x["협의요청시기_원문"]))
        if x.get("협의의제"):
            L.append("- **협의 의제(원칙 7)**: " + " / ".join(x["협의의제"]))
        if x.get("비고확인"):
            L.append("- 확인할 비고:")
            L += [f"  - {b}" for b in x["비고확인"]]
        L.append("")
    if r["영향평가"]["기타"]:
        L += ["### 기타 평가·협의", "", "| 평가 | 판정 | 근거 | 사유 |", "|---|---|---|---|"]
        L += [f"| {o['평가']}{' [협의 의제]' if o.get('협의의제') else ''} | {o['판정']} | {o['근거']} | {o['사유']} |" for o in r["영향평가"]["기타"]]
        L.append("")
    L += ["## 5. 절차", "", "| 단계 | 이름 | 근거 | 동시진행 |", "|---|---|---|---|"]
    L += [f"| {s['단계']} | {s['이름']} | {s['근거']} | {'; '.join(s['동시진행'])} |" for s in r["절차"]]
    L += ["", "## 6. 확인 필요", "", "| 항목 | 사유 | 확인방법 |", "|---|---|---|"]
    L += [f"| {c['항목']} | {c['사유']} | {c['확인방법']} |" for c in r["확인_필요"]]
    if r["카드_미기재_값"]:
        L += ["", "카드에서 비어 있어 판정에 쓰지 못한 값: " + ", ".join(r["카드_미기재_값"])]
    return "\n".join(L) + "\n"


# ───────────────────────── 자체 검사 ─────────────────────────


def selfcheck():
    D = Data()
    errs = []

    def art(law, a, where):
        arts = D.articles(law)
        if arts is None:
            errs.append(f"{where}: 법령 '{law}'을 laws/에서 찾지 못함")
        elif a not in arts:
            errs.append(f"{where}: {law} {a} 조문 없음")

    for r in D.main:
        for m in r["주된"]:
            art(m["법령"], m["조문"], r["id"] + " 주된")
        for e in r["의제"]:
            art(e["법령"], e["조문"], r["id"] + " 의제")
            if (e["법령"], e["조문"]) not in D.graph_by_key:
                errs.append(f"{r['id']}: graph.json에 {e['법령']} {e['조문']} 없음")
        for s in r["절차"]:
            art(s["법령"], s["조문"], r["id"] + " 절차")
    for t in D.triggers:
        if "법령" in t:
            art(t["법령"], t["조문"], t["id"])
        elif t["인허가"] not in D.permit_by_name:
            errs.append(f"{t['id']}: permits.json에 '{t['인허가']}' 없음")
        else:
            p = D.permit_by_name[t["인허가"]]
            art(p["법령"], p["조문"], t["id"])
    A = D.assess
    for g in A["환경영향평가"]["그룹"]:
        for nd in g["노드"]:
            nid = nd["노드"]
            if nid not in D.nodes:
                errs.append(f"{g['id']}: 노드 {nid} 없음")
                continue
            for c in nd["기준"]:
                try:
                    scale_of(D, nid, c["표기"], c.get("비교"))
                except KeyError as e:
                    errs.append(f"{g['id']}: {e}")
            if "전제노드" in nd:
                p = nd["전제노드"]
                try:
                    scale_of(D, p["노드"], p["표기"], p.get("비교"))
                except KeyError as e:
                    errs.append(f"{g['id']} 전제노드: {e}")
            if "도시지역폭" in nd and nd["도시지역폭"]["원문표기"] not in D.nodes[nid][1]["원문"]:
                errs.append(f"{g['id']}: 도시지역폭 원문표기가 노드 원문에 없음")
    S = A["소규모환경영향평가"]
    for s in S["용도지역_노드"] + S["구역_노드"]:
        try:
            scale_of(D, s["노드"], s["표기"], s.get("비교"))
        except (KeyError, ValueError) as e:
            errs.append(f"소규모 {s['노드']}: {e}")
    for k in (S["도시지역_노드"], S["조례_노드"]):
        if k not in D.nodes:
            errs.append(f"소규모 노드 {k} 없음")
    R = A["재해영향평가"]
    for row in R["행_매핑"]:
        if row["노드"] not in D.nodes:
            errs.append(f"재해 노드 {row['노드']} 없음")
    for row in R["행_매핑"]:
        if row.get("부지기준"):
            try:
                scale_of(D, R["규모_노드"], row["부지기준"], "이상")
            except KeyError as e:
                errs.append(f"재해 부지기준: {e}")
    for c in R["규모_기준"]:
        try:
            scale_of(D, R["규모_노드"], c["표기"], c.get("비교"))
        except KeyError as e:
            errs.append(f"재해 규모: {e}")
    for e in A["기타"]:
        art(e["법령"], e["조문"], "기타:" + e["평가"])
    SD_KEYS = ("세부유형_any", "세부유형_not_any")
    for r in D.main:
        if any(k in r["when"] for k in SD_KEYS) and not r.get("후보표지"):
            errs.append(f"{r['id']}: 세부유형 조건 규칙에 후보표지가 없다(세부유형 null일 때 조건부 후보로 표시할 문구)")
    for g in A["환경영향평가"]["그룹"]:
        for k in ("세부유형_제외", "세부유형_확인"):
            if k in g and not g[k].get("값"):
                errs.append(f"{g['id']}: {k}.값 없음")
    for row in R["행_매핑"]:
        for n in (row.get("세부유형_노드") or {}).values():
            if n not in D.nodes:
                errs.append(f"재해 세부유형 노드 {n} 없음")
        if row.get("세부유형_제외") and not row.get("세부유형_해당"):
            errs.append(f"재해 행 {row['노드']}: 세부유형_제외에는 세부유형_해당이 필요")
    ids = set()
    for d in D.decls:
        if d["id"] in ids:
            errs.append(f"선언 id 중복 {d['id']}")
        ids.add(d["id"])
        for k in ("평가", "별표", "when", "검토한_호", "결론", "근거", "대조"):
            if not d.get(k):
                errs.append(f"선언 {d['id']}: {k} 없음(원칙 9는 검토한 호 목록과 근거를 요구한다)")
        if d["별표"] not in D.tables:
            errs.append(f"선언 {d['id']}: 별표 {d['별표']} 없음")
        if d["평가"] not in ("환경영향평가", "재해영향평가", "소규모환경영향평가"):
            errs.append(f"선언 {d['id']}: 알 수 없는 평가 {d['평가']}")
        try:
            match_when(d["when"], {}, set())
        except ValueError as e:
            errs.append(f"선언 {d['id']}: {e}")
        # 선언이 대응 그룹/행과 겹치면 안 된다(규칙이 이미 있는 사업은 선언으로 비대상을 내지 않는다)
        if d["평가"] == "환경영향평가":
            for g in A["환경영향평가"]["그룹"]:
                if any(t in g["when"].get("사업유형", []) for t in d["when"].get("사업유형", [])):
                    errs.append(f"선언 {d['id']}: 사업유형이 평가 그룹 {g['id']}과 겹친다")
        if d["평가"] == "재해영향평가":
            for row in R["행_매핑"]:
                ts = row["사업유형"] if isinstance(row["사업유형"], list) else [row["사업유형"]]
                if any(t in ts for t in d["when"].get("사업유형", [])):
                    errs.append(f"선언 {d['id']}: 사업유형이 재해 행 {row['노드']}과 겹친다")
    # 비고 노드(출력에 인용)
    for i in ("env-eia-b3:비고:3.", "env-eia-b3:비고:4.", "env-eia-b3:비고:9.", "env-eia-b3:비고:11.", "env-eia-b4:비고:2.", "env-eia-b4:비고:4.", "env-eia-b4:비고:9.", "env-eia-b4:비고:11.", "disaster-b1:비고:3.#2", "disaster-b1:비고:4."):
        if i not in D.nodes:
            errs.append(f"비고 노드 {i} 없음")
    print(f"규칙: 주된 {len(D.main)}, 별도 트리거 {len(D.triggers)}, EIA 그룹 {len(A['환경영향평가']['그룹'])}, 기타 {len(A['기타'])}, 원칙9 선언 {len(D.decls)}; 별표 노드 {len(D.nodes)}")
    if errs:
        print("실패:")
        for e in errs:
            print(" -", e)
        return 1
    print("selfcheck 통과: 모든 근거 조문·의제 모조항·별표 노드·표기가 실재한다")
    return 0


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("card", nargs="?", help="사업 카드 JSON 경로")
    ap.add_argument("--out", help="결과 저장 폴더(<id>.json, <id>.md)")
    ap.add_argument("--format", choices=["json", "md", "both"], default=None)
    ap.add_argument("--selfcheck", action="store_true")
    a = ap.parse_args()
    if a.selfcheck:
        sys.exit(selfcheck())
    if not a.card:
        ap.error("카드 경로가 필요합니다")
    card = jload(a.card)
    res = run(card)
    fmt_ = a.format or ("both" if a.out else "json")
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        cid = card.get("id", Path(a.card).stem)
        if fmt_ in ("json", "both"):
            (out / f"{cid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        if fmt_ in ("md", "both"):
            (out / f"{cid}.md").write_text(to_md(res), encoding="utf-8")
        print(f"저장: {out}/{cid}.(json|md)")
    else:
        if fmt_ in ("json", "both"):
            print(json.dumps(res, ensure_ascii=False, indent=2))
        if fmt_ in ("md", "both"):
            print(to_md(res))


if __name__ == "__main__":
    main()
