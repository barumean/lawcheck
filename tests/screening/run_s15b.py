#!/usr/bin/env python3
"""S15b 시험(project 작성): 법정 절차도 — 절차 JSON 구조·근거 조문·기한 숫자 대조, 후보 연결, 화면·md·JSON 노출, 연결 링크.
정답셋은 보지 않는다. laws/ 원문과 curated 데이터만 대조한다.
실행: python -X utf8 -I tests/screening/run_s15b.py   (문제가 있으면 종료코드 1)

기한 숫자 대조 규칙(ideacheck-s15b #24 반영)
 1. 기한[].근거는 {법령, 조문} 구조(또는 그 배열)여야 한다. 문자열(약칭)은 위반.
 2. 대조 범위 = 그 기한의 근거 조문들 '조 전체' 원문의 합집합(2년+6월처럼 나뉜 숫자는 합집합에서 찾는다).
 3. 값에서 뽑는 숫자: N일·N개월·N월·N년·N%·N억원·N만원·N원·N분의 M·N제곱미터(㎡)·N회. 숫자 없는 값("지체 없이" 등)은 통과.
 4. 정규화: 공백·쉼표 제거, N% = 100분의 N·N퍼센트, N개월 = N월, N회 = 한 번·1회·한 차례, N㎡ = N제곱미터·(N/1000)천제곱미터·(N/10000)만제곱미터.
 5. 단계 조건·주체.조건의 숫자(일·월·년·%·억원·분의)도 그 단계의 근거(단계 근거 + 기한 근거) 합집합과 대조한다.
"""
import json, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.stdout.reconfigure(encoding="utf-8")
import screen  # noqa: E402

PROC = ROOT / "curated" / "screening" / "procedures"
STAGES = ["기획·타당성", "설계·인허가", "착공 전", "시공 중", "준공·유지관리"]
FAILS = []


def rec(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def jl(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


files = sorted(PROC.glob("*.json"))
procs = {f.name: jl(f) for f in files}
drivers = {c["id"]: c for c in jl(ROOT / "curated/screening/driver-map.json")["후보"]}
JO = re.compile(r"제\d+조(?:의\d+)?")
CIRC = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def ref_list(v):
    return v if isinstance(v, list) else [v] if v else []


def art_text(law, jo):
    m = JO.search(str(jo))
    a = screen.article(law, m.group()) if m else None
    return a["본문"] if a else None


# ── 1. 구조 ──────────────────────────────────────────────────────────
bad = []
for n, p in procs.items():
    for k in ("id", "명칭", "추진법령_후보", "단계목록"):
        if not p.get(k):
            bad.append(f"{n}: {k} 없음")
    if not isinstance(p.get("추진법령_후보"), list) or not all(isinstance(x, str) for x in p.get("추진법령_후보", [])):
        bad.append(f"{n}: 추진법령_후보가 문자열 배열이 아님")
    orders = [s.get("순") for s in p["단계목록"]]
    if orders != list(range(1, len(orders) + 1)):
        bad.append(f"{n}: 순번이 1부터 연속이 아님 {orders}")
    for s in p["단계목록"]:
        if s.get("단계") not in STAGES:
            bad.append(f"{n} 순{s.get('순')}: 단계 값 {s.get('단계')}")
        if not s.get("단계명"):
            bad.append(f"{n} 순{s.get('순')}: 단계명 없음")
        if not isinstance(s.get("주체"), list) or not s["주체"]:
            bad.append(f"{n} 순{s.get('순')}: 주체가 배열이 아니거나 비어 있음")
            continue
        pairs = [(z.get("from"), z.get("to"), z.get("조건", "")) for z in s["주체"]]
        if any(not z.get("from") or not z.get("to") for z in s["주체"]):
            bad.append(f"{n} 순{s.get('순')}: 주체 from/to 비어 있음")
        if len(pairs) != len(set(pairs)):
            bad.append(f"{n} 순{s.get('순')}: 주체 중복")
        if not s.get("근거"):
            bad.append(f"{n} 순{s.get('순')}: 근거 없음")
    ap = p.get("적용조건")
    if ap is not None and not (isinstance(ap, dict) and isinstance(ap.get("사업방식"), list)):
        bad.append(f"{n}: 적용조건 형식")
rec("절차 JSON 구조(필수 키·순번 연속·단계 5값·주체 배열·후보 배열)", not bad, "; ".join(bad[:6]) + (f" 외 {len(bad) - 6}건" if len(bad) > 6 else ""))
print(f"  (절차 파일 {len(procs)}개, 단계 {sum(len(p['단계목록']) for p in procs.values())}개)")

# ── 2. 근거 조문 존재(조·항 단위) ──────────────────────────────────────
miss = []
for n, p in procs.items():
    for s in p["단계목록"]:
        refs = [(g.get("법령"), g.get("조문")) for g in s.get("근거", []) if isinstance(g, dict)]
        for d in s.get("기한", []):
            refs += [(g.get("법령"), g.get("조문")) for g in ref_list(d.get("근거")) if isinstance(g, dict)]
        for law, jo in refs:
            t = art_text(law, jo) if law and jo else None
            if t is None:
                miss.append(f"{n} 순{s['순']}: {law} {jo}")
                continue
            m = re.match(r"제\d+조(?:의\d+)?제(\d+)항", str(jo))
            if m and int(m.group(1)) > 1 and CIRC[int(m.group(1)) - 1] not in t:
                miss.append(f"{n} 순{s['순']}: {law} {jo} 항 없음")
rec("모든 근거 조문(항 포함)이 laws/ 원문에 있음", not miss, "; ".join(miss[:6]) + (f" 외 {len(miss) - 6}건" if len(miss) > 6 else ""))

# ── 3. 기한 숫자 ↔ 근거 조문 원문 ─────────────────────────────────────
UNIT = re.compile(r"(\d+)\s*분의\s*(\d+)|(\d[\d,]*)\s*(개월|일|월|년|%|퍼센트|억원|만원|원|㎡|제곱미터|회)")


def nums(text):
    out = []
    for m in UNIT.finditer(text):
        out.append(("분의", m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3).replace(",", "")))
    return out


def present(num, src):
    flat = re.sub(r"[\s,]", "", src)
    if num[0] == "분의":
        return f"{num[1]}분의{num[2]}" in flat
    u, v = num
    if u == "개월" or u == "월":
        return f"{v}월" in flat or f"{v}개월" in flat
    if u in ("%", "퍼센트"):
        return f"100분의{v}" in flat or f"{v}퍼센트" in flat or f"{v}%" in flat
    if u == "회":
        return v == "1" and any(w in flat for w in ("한번", "1회", "한차례")) or f"{v}회" in flat
    if u in ("㎡", "제곱미터"):
        n = int(v)
        cands = [f"{n}제곱미터", f"{n}㎡"] + ([f"{n // 1000}천제곱미터"] if n % 1000 == 0 else []) + ([f"{n // 10000}만제곱미터"] if n % 10000 == 0 else [])
        return any(c in flat for c in cands)
    return f"{v}{u}" in flat


def union(refs):
    texts = [art_text(g["법령"], g["조문"]) for g in refs if isinstance(g, dict) and g.get("법령") and g.get("조문")]
    return "\n".join(t for t in texts if t)


nobj, nbad, checked = [], [], 0
for n, p in procs.items():
    for s in p["단계목록"]:
        step_refs = [g for g in s.get("근거", []) if isinstance(g, dict)]
        for d in s.get("기한", []):
            raw = d.get("근거")
            refs = [g for g in ref_list(raw) if isinstance(g, dict)]
            if raw is not None and (not refs or any(not isinstance(g, dict) for g in ref_list(raw))):
                nobj.append(f"{n} 순{s['순']}: 근거 {raw!r}")
                continue
            if not nums(d.get("값", "")):
                continue
            src = union(refs)
            for num in nums(d["값"]):
                checked += 1
                if not present(num, src):
                    nbad.append(f"{n} 순{s['순']}: '{d['값'][:30]}'의 {num}")
        # 조건·주체 조건의 숫자
        pool = union(step_refs + [g for d in s.get("기한", []) for g in ref_list(d.get("근거")) if isinstance(g, dict)])
        for txt in [s.get("조건", "")] + [z.get("조건", "") for z in s.get("주체", [])]:
            for num in nums(txt):
                if num[0] in ("㎡", "제곱미터", "회", "원", "만원"):
                    continue
                checked += 1
                if not present(num, pool):
                    nbad.append(f"{n} 순{s['순']}: 조건의 {num}")
rec("기한[].근거가 {법령, 조문} 구조", not nobj, "; ".join(nobj[:6]) + (f" 외 {len(nobj) - 6}건" if len(nobj) > 6 else ""))
rec(f"기한·조건의 숫자가 근거 조문 원문에 있음(대조 {checked}건)", not nbad, "; ".join(nbad[:8]) + (f" 외 {len(nbad) - 8}건" if len(nbad) > 8 else ""))

# 대조 규칙 자체 시험(정규화)
rec("정규화 규칙: 10% = 100분의 10, 6월 = 6개월, 1회 = 한 번, 숫자 없는 값 통과",
    present(("%", "10"), "100분의 10 이내") and present(("월", "6"), "6개월 범위") and present(("회", "1"), "한 번만 연장")
    and not nums("지체 없이") and not present(("일", "14"), "열람기간 15일"))

# ── 4. 후보 연결 ─────────────────────────────────────────────────────
badc = [f"{n}: {c}" for n, p in procs.items() for c in p.get("추진법령_후보", []) if c not in drivers]
rec("추진법령_후보가 driver-map 후보 id에 존재", not badc, "; ".join(badc))
bh = drivers.get("항만-배후단지", {})
rec("항만-배후단지 후보: 항만법 제51조·의제 제98조", bh.get("법령") == "항만법" and bh.get("조문") == "제51조"
    and any(u["조문"] == "제98조" for u in bh.get("의제조항", [])))
rec("후보 id가 중복되지 않음", len([c for c in jl(ROOT / "curated/screening/driver-map.json")["후보"]]) == len(drivers))

# ── 5. 화면·md·JSON ──────────────────────────────────────────────────
def run(ans, sel=""):
    raw = {"답": {"공사.구분": "토목", **ans}}
    if sel:
        raw["선택추진법령"] = sel
    r = screen.screen(raw)
    return r, screen.render_md(r), screen.render_html(r)


def expected_steps(fname, biz):
    p = procs[fname]
    ok = lambda c: not (c or {}).get("사업방식") or biz in c["사업방식"]
    return len(p["단계목록"]) if ok(p.get("적용조건")) and True else 0


ROAD = {"공사.시설": ["도로"], "공사.세부유형": ["고속국도"], "공사.사업방식": ["국가 재정사업"], "규모.공사비_억원": 800, "규모.길이_m": 20000}
r, md, html = run(ROAD, "도로-도로구역")
pr = r["절차도"]
rec("절차도 섹션은 기본 접힘(<details> 안, 제목·단계 수·기한 요약만 보임)",
    '<details class=procd><summary>' in html and "<details class=procd open" not in html and f"{len(pr[0]['단계'])}단계" in html[html.index("<details class=procd>"):][:600])
rec("선택 후보의 절차도가 응답에 있고 단계 수가 파일과 같음",
    len(pr) == 1 and pr[0]["기준"] == "선택" and len(pr[0]["단계"]) == len(procs["도로-도로구역결정.json"]["단계목록"]), str([(p["명칭"], len(p["단계"])) for p in pr]))
rec("md에 '## 법정 절차도 — 명칭' 표", f"## 법정 절차도 — {pr[0]['명칭']}" in md and "| 순 | 단계 | 단계명 | 주체 | 기한 | 근거 | 포함내용·구비서류 |" in md)
rec("HTML에 단계 행과 ↓ 연결", html.count("class=step") == len(pr[0]["단계"]) and html.count('<div class=arrow>') == len(pr[0]["단계"]) - 1)
rec("HTML 3칸(근거·순번/단계명/기한·내용) 구조", all(x in html for x in ("class=pl", "class=pm", "class=pr")))

# 비노출
dump = json.dumps(r, ensure_ascii=False)
hid = []
for n, p in procs.items():
    for s in p["단계목록"]:
        if s.get("구문서대비"):
            hid.append(s["구문서대비"])
leak = [h[:20] for h in hid if h in dump or h in md or h in html]
rec("구문서대비 문구가 응답 JSON·md·HTML에 없음", not leak and '"구문서대비"' not in dump, str(leak[:3]))
sec_md = md[md.index("## 법정 절차도"):]
sec_md = sec_md.split("\n## ")[0]
sec_html = "".join(re.findall(r"<section class=proc>.*?</section>", html, re.S))
internal = [w for w in ("초안(ideacheck", "스키마", "출처", ".json", "도로-도로구역", "항만-배후단지", "절차-") if w in sec_md or w in sec_html]
rec("절차도 화면·md에 내부 용어(상태·스키마·파일명·후보 id)가 없음", not internal, str(internal))
rec("절차 JSON의 상태·출처·기준일 필드가 응답에 없음", not any(k in json.dumps(r["절차도"], ensure_ascii=False) for k in ('"상태"', '"출처"', '"스키마"', '"기준일"')))

# 선택 전환
r0, md0, html0 = run(ROAD)
rec("미선택: 1순위 제안 후보 기준('제안'), 선택하면 '선택'으로 바뀜",
    all(p["기준"] == "제안" for p in r0["절차도"]) and (not r0["절차도"] or "(제안 기준" in md0) and all(p["기준"] == "선택" for p in pr))
r1, _, _ = run({**ROAD, "공사.세부유형": ["도시·군계획도로"]}, "도로-도시계획시설")
rec("후보를 바꾸면 절차도가 바뀜(도로구역 → 도시·군계획시설사업)",
    r1["절차도"] and r1["절차도"][0]["명칭"] != pr[0]["명칭"], str([p["명칭"] for p in r1["절차도"]]))

# 절차 없는 후보·사업방식 적용조건
nof = next((d["id"] for d in r0["추진법령"] if not any(d["id"] in p.get("추진법령_후보", []) for p in procs.values())), None)
if nof:
    rn, mdn, htn = run({**ROAD, "공사.세부유형": ["고속국도"]}, nof)
    rec("(전제) 고른 절차 없는 후보가 선택으로 인정됨", rn["선택추진법령"] == nof, nof)
    rec("절차 없는 후보를 고르면 절차도 섹션이 없음", rn["절차도"] == [] and "법정 절차도" not in mdn and "class=proc" not in htn, nof)
rb, _, _ = run({**ROAD, "공사.사업방식": ["민간 자체사업"]}, "도로-도로구역")
rec("사업방식이 적용조건과 맞지 않으면(민간 자체사업 × 도로구역결정) 그 절차가 나오지 않음",
    all("도로구역" not in p["명칭"] for p in rb["절차도"]))
rv, _, _ = run({**ROAD, "공사.사업방식": ["모름"]}, "도로-도로구역")
rec("(적용조건 경계) 사업방식 모름이면 도로구역 절차 남김", len(rv["절차도"]) == 1)
PORT = {"공사.시설": ["항만·어항·마리나 시설(부두·방파제 등)"], "공사.세부유형": ["무역항·연안항"]}
rg, _, _ = run({**PORT, "공사.사업방식": ["국가 재정사업"]}, "항만-실시계획")
rp, _, _ = run({**PORT, "공사.사업방식": ["민간 자체사업"]}, "항만-실시계획")
rec("항만-실시계획: 국가 재정사업은 비관리청 절차 없음, 민간 자체사업은 있음", rg["절차도"] == [] and len(rp["절차도"]) == 1, f"{len(rg['절차도'])}/{len(rp['절차도'])}")
rq, _, _ = run({**PORT, "공사.사업방식": ["민간 자체사업"]}, "항만-배후단지")
rec("항만-배후단지 선택 → 배후단지 절차", len(rq["절차도"]) == 1 and "배후단지" in rq["절차도"][0]["명칭"], str([p["명칭"] for p in rq["절차도"]]))
rm, _, _ = run({**PORT, "공사.사업방식": ["모름"]}, "항만-배후단지")
rec("사업방식을 모르면 적용조건 절차도 남김(빠짐 방지)", len(rm["절차도"]) == 1)
rsn, _, _ = run({"공사.시설": ["산업단지·공장·물류단지"], "공사.세부유형": ["도시첨단산업단지"], "공사.사업방식": ["민간 자체사업"]}, "산단-도시첨단") if "산단-도시첨단" in drivers else (None, None, None)
if rsn is not None:
    rec("도시첨단산업단지 후보: 절차도 섹션 없음(미작성)", rsn["절차도"] == [])
rsd, _, _ = run({"공사.시설": ["산업단지·공장·물류단지"], "공사.세부유형": ["국가산업단지"], "공사.사업방식": ["민간 자체사업"]}, "산단-국가")
rec("산단-국가 선택 → 산업단지 절차", len(rsd["절차도"]) == 1, str(len(rsd["절차도"])))

# ── 6. 절차 단계 ↔ 인허가 결과 항목 연결 ───────────────────────────────
links = [(s, lk) for p in pr for s in p["단계"] for lk in s["연결"]]
rec("단계 근거와 같은 (법령, 제N조) 결과 항목이 있으면 연결(건수·앵커)이 응답에 포함", bool(links), f"연결 {len(links)}건")
keys = {(screen.norm_law(x["법령"]), x["조"]) for it in r["항목"] for x in it["조문링크"] if x.get("조")}
rec("연결된 조문은 실제 결과 항목에 있고, 연결이 없는 단계의 조문은 결과 항목에 없음",
    all((screen.norm_law(lk["법령"]), lk["조"]) in keys for _, lk in links)
    and all((screen.norm_law(g["법령"]), g["조"]) not in keys for p in pr for s in p["단계"] if not s["연결"] for g in s["근거"] if g["조"]))
hrefs = set(re.findall(r'class="jump pj" href="#(jo-[0-9a-f]+)"', html))
ids = re.findall(r'id="(jo-[0-9a-f]+)"', html)
rec("절차 단계의 결과 이동 링크마다 결과 표에 같은 앵커가 있고 앵커는 중복 없음", bool(hrefs) and hrefs <= set(ids) and len(ids) == len(set(ids)), f"링크 {len(hrefs)} 앵커 {len(ids)}")
tagged = [it for it in r["항목"] if it.get("절차단계")]
back = set(re.findall(r'class="jump rp" href="#(proc\d+-s\d+)"', html))
rec("결과 항목 쪽에도 절차 단계 순번이 역으로 표시(응답·HTML)", bool(tagged) and bool(back) and all(b in html for b in back) and
    all(any(t["앵커"] == b for it in tagged for t in it["절차단계"]) for b in back), f"항목 {len(tagged)} 역링크 {len(back)}")

# ── 6b. S15b-2: 제안 기준 규칙, 항 단위 연결, md 긴 셀 분리 ───────────────
rh, mdh, htmlh = run({**PORT, "공사.사업방식": ["민간 자체사업"]})
rec("항만 민간 사업: 도시·군계획시설 절차가 기본으로 뜨지 않고 항만 절차가 제안됨",
    rh["절차도"] and all("도시·군계획시설" not in p["명칭"] for p in rh["절차도"]) and any("항만" in p["명칭"] for p in rh["절차도"]), str([p["명칭"] for p in rh["절차도"]]))
rec("1순위가 아닌 후보 기준이면 제목에 추진법령·순위 표기, 1순위 절차 없음 안내",
    all(p["기준_순위"] > 1 for p in rh["절차도"]) and "절차도 안내" in mdh and "(1순위 제안)의 절차도는 아직 없음" in mdh and "제안 기준:" in mdh and rh["절차도_안내"], rh["절차도_안내"])
rg2, mdg, htg = run({**PORT, "공사.사업방식": ["국가 재정사업"]})
rec("항만 국가 재정사업: 맞는 절차 없으면 숨기고 안내 한 줄만(도시·군계획시설 절차 없음)",
    rg2["절차도"] == [] and "법정 절차도 —" not in mdg and "class=procd" not in htg and "절차도 안내" in mdg and rg2["절차도_안내"])
rbto, _, _ = run({**ROAD, "공사.사업방식": ["민간투자사업(BTO·BTL 등)"]})
rec("도로 BTO: 1순위(도로구역)는 적용조건 불일치라 비관리청 도로공사 절차가 제안됨", any("비관리청" in p["명칭"] or "도로관리청이 아닌" in p["명칭"] for p in rbto["절차도"]), str([p["명칭"] for p in rbto["절차도"]]))
rpk, _, _ = run({"공사.시설": ["공원·녹지"], "공사.사업방식": ["민간 자체사업"]})
rec("공원 민간: 범용 후보만 있으면 도시·군계획시설 절차가 제안됨", any("도시" in p["명칭"] and "시설" in p["명칭"] for p in rpk["절차도"]), str([p["명칭"] for p in rpk["절차도"]]))
# 항 단위 연결
it = lambda i, h: {"id": i}
km = {("a", "제9조"): [("3", {"id": "x3"}, ("a", "제9조", "3")), (None, {"id": "x0"}, ("a", "제9조", "")), ("1", {"id": "x1"}, ("a", "제9조", "1"))]}
ids = lambda jo: sorted(i["id"] for i, _ in screen.proc_match(km, "a", jo))
rec("항 단위 연결: 양쪽에 항이 있으면 같을 때만, 한쪽만 있으면 연결", ids("제9조제1항") == ["x0", "x1"] and ids("제9조제2항") == ["x0"] and ids("제9조") == ["x0", "x1", "x3"], str(ids("제9조제1항")))
bigp = run({**PORT, "공사.사업방식": ["민간 자체사업"]}, "항만-배후단지")[1]
sec = bigp[bigp.index("## 법정 절차도"):].split("\n## ")[0]
rows = [l for l in sec.splitlines() if l.startswith("| ") and not l.startswith("| 순") and not l.startswith("|---")]
rec("md 표 셀이 짧고(≤100자 본문) 긴 포함내용·구비서류는 표 아래 단계별 목록", rows and all(len(l.split(" | ")[-1]) <= 140 for l in rows) and "포함내용·구비서류·조건**" in sec and "- 구비서류:" in sec, str(max(len(l.split(" | ")[-1]) for l in rows)))

# ── 7. 화면 코드: 스크롤 처리 유지 ────────────────────────────────────
js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
rec("app.js: 접기·펼치기 시 스크롤 복원(fit) 유지, 절차 이동 링크 처리 추가",
    'f.style.height = "0"' in js and "window.scrollTo(x, y)" in js and 'addEventListener("toggle", fit' in js and 'a.jump' in js)

print()
if FAILS:
    print(f"S15b 시험: 실패 {len(FAILS)}건 — " + "; ".join(FAILS))
    sys.exit(1)
print("S15b 시험: 통과")
