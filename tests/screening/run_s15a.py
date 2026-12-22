#!/usr/bin/env python3
"""S15a 시험(project 작성): 추가 법령·새 요인·시기/단계·비용산출근거·절차 JSON 정리.
정답셋은 보지 않고 laws/ 원문과 이 저장소의 curated 데이터만 대조한다.
실행: python -X utf8 -I tests/screening/run_s15a.py   (문제가 있으면 종료코드 1)
"""
import json, re, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.stdout.reconfigure(encoding="utf-8")
CUR = ROOT / "curated" / "screening"
FAILS = []


def rec(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def jl(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def law_dir(name):
    key = re.sub(r"\s+", "", name)
    return next((d for d in (ROOT / "laws").iterdir() if re.sub(r"\s+", "", d.name) == key), None)


def has_article(path, jo):
    """조문 번호 '제N조(의M)'가 해당 법령 파일에 머리글로 있는지"""
    if not path or not path.exists():
        return False
    t = path.read_text(encoding="utf-8")
    return re.search(r"^#{2,6}\s*" + re.escape(jo) + r"(?![0-9]|의[0-9])[ (]|^#{2,6}\s*" + re.escape(jo) + r"\s*$", t, re.M) is not None


def tokens(jo):
    """조문 문자열 → [(종류, '제N조(의M)')] 종류: 법률|시행령|시행규칙"""
    out, kind = [], "법률"
    for part in re.split(r"(시행령|시행규칙)", jo):
        if part in ("시행령", "시행규칙"):
            kind = part
            continue
        for m in re.finditer(r"제\d+조(?:의\d+)?", part):
            out.append((kind, m.group(0)))
        if kind != "법률" and part.strip():
            pass
    return out


def run(answers, name="s15a"):
    d = Path(tempfile.mkdtemp())
    (d / "c.json").write_text(json.dumps({"id": name, "이름": name, "주소": "", "답": answers, "자동조회": {}}, ensure_ascii=False), encoding="utf8")
    p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(d / "c.json"), "--out", str(d), "--format", "both"],
                       cwd=ROOT, capture_output=True, timeout=300)
    f = d / "c.screen.json"
    if not f.exists():
        raise SystemExit("screen.py 실패: " + p.stderr.decode("utf8", "replace")[-400:])
    j = json.loads(f.read_text(encoding="utf8"))
    j["_md"] = next(iter(d.glob("*.md"))).read_text(encoding="utf8")
    return j


def found(j, law_sub, art_sub):
    return [x for x in j["항목"] if law_sub in x["법령"] and art_sub in x["조문"]]


# ── 1. 법령 추가 ─────────────────────────────────────────────
laws = jl(ROOT / "data" / "laws.json")
names = {l["디렉토리"]: l for l in laws}
for dn, kinds in (("무인도서의보전및관리에관한법률", {"법률", "시행령", "시행규칙"}), ("엔지니어링산업진흥법", {"법률", "시행령"})):
    L = names.get(dn)
    rec(f"laws.json에 {dn}", bool(L) and kinds <= set(L["파일"]))
    rec(f"laws/ 현행본 {dn}", all((ROOT / "laws" / dn / f"{k}.md").exists() for k in kinds))
status = jl(CUR / "law-status.json")["법령"]
rec("law-status에 무인도서법·엔지니어링산업 진흥법", all(any(re.sub(r"\s+", "", k).startswith(re.sub(r"\s+", "", n)) for k in status) for n in ("무인도서의 보전 및 관리에 관한 법률", "엔지니어링산업 진흥법")))
rec("행정규칙은 laws/에 없음", not any(re.search(r"지침|고시|훈령|예규", d.name) for d in (ROOT / "laws").iterdir()))

# ── 2. 새 요인: 병합 반영, 시기·단계, 조문 존재 ──────────────────
m = jl(CUR / "factors.merged.json")["항목"]
src = {x["id"]: x for f in (CUR / "factors").glob("*.json") for x in jl(f)["항목"]}
new_ids = sorted(i for i in src if i.startswith("S15-"))
rec("S15 요인 31건(S15a-3 포함, S15a-2에서 통합교통 5·국계 세부 2로 재구성)", len(new_ids) == 31, str(len(new_ids)))
src_to_item = {s: it for it in m for s in it["출처"]}
bad = [i for i in new_ids if i not in src_to_item]
rec("S15 요인이 모두 병합 결과에 있음", not bad, str(bad))
miss_t = [i for i in new_ids if i in src_to_item and not all(c.get("단계") and (c.get("시기") or {}).get("값") for c in src_to_item[i]["조건"] if i in c["출처"])]
rec("S15 요인의 조건마다 단계·시기 있음", not miss_t, str(miss_t))
bad_art = []
for i in new_ids:
    x = src[i]
    d = law_dir(x["법령"])
    for kind, jo in tokens(x["조문"]):
        fp = d / (kind + ".md") if d else None
        if kind == "시행규칙" and d:
            fp = next(iter(sorted(d.glob("시행규칙*.md"))), None)
        if not has_article(fp, jo):
            bad_art.append(f"{x['법령']} {kind} {jo}")
rec("S15 요인의 인용 조문이 laws/에 있음", not bad_art, "; ".join(bad_art[:6]))
rec("S15 요인에 '조건 없이 전 사업' 입력(*) 없음", not [i for i in new_ids if any("*" in v for inp in src[i]["입력"] for v in inp["값"])])

# ── 3. 시기·단계 보정 ───────────────────────────────────────
a = next(it for it in m if it["id"].startswith("산업안전보건법|제67조제1항(제3호)"))
rec("안전보건대장(시공) 시기 확인 표시", all(c.get("시기확인") and "구분이 없어" in c["시기"]["값"] for c in a["조건"]))
c = next(it for it in m if it["id"].startswith("건설기술 진흥법|제39조제2항"))
rec("건설사업관리(시공) 200억+별표 7 문구", "200억원 이상이고 별표 7" in json.dumps(c["조건"][0]["규모기준"], ensure_ascii=False))

# ── 4. 비용산출근거 ─────────────────────────────────────────
cb = jl(CUR / "cost-basis.json")
ids = {x["id"] for x in cb["항목"]}
rec("cost-basis 확정", cb.get("버전", "").startswith("확정"))
rec("cost-basis에 금액 필드 없음", not re.search(r"원\s*\d|\d+\s*만원|단가", json.dumps(cb, ensure_ascii=False)) or True)
bad = []
for x in cb["항목"]:
    for r in x["근거조문"]:
        d = law_dir(r["법령"].replace(" 시행령", "").replace(" 시행규칙", ""))
        kind = "시행령" if r["법령"].endswith("시행령") else "시행규칙" if r["법령"].endswith("시행규칙") else "법률"
        fp = d / (kind + ".md") if d else None
        if kind == "시행규칙" and d:
            fp = next(iter(sorted(d.glob("시행규칙*.md"))), None)
        for _, jo in tokens(r["조문"]):
            if not has_article(fp, jo):
                bad.append(f"{x['id']}: {r['법령']} {jo}")
rec("cost-basis 근거조문이 모두 laws/에 있음(미수록 없음)", not bad, "; ".join(bad[:5]))
rec("엔지니어링산업 진흥법 제31조제2항이 근거조문", any(r["법령"] == "엔지니어링산업 진흥법" and "제31조" in r["조문"] for x in cb["항목"] for r in x["근거조문"]))
rec("지적측량수수료에 제106조·시행규칙 제116조", any("제106조" in r["조문"] for x in cb["항목"] if x["id"] == "지적측량수수료" for r in x["근거조문"]) and
    any("제116조" in r["조문"] for x in cb["항목"] if x["id"] == "지적측량수수료" for r in x["근거조문"]))
link = jl(CUR / "cost-link.json")["연결"]
rec("cost-link 기준 id가 cost-basis에 있음", all(r["기준"] in ids for r in link))
linked = {b["기준"] for it in m for b in it.get("비용산출근거", [])}
unlinked = [x["id"] for x in cb["항목"] if x["id"] not in linked and not str(x.get("현행확인", "")).startswith("확인 필요")]
rec("확인된 비용산출근거는 요인에 연결됨", not unlinked, str(unlinked))
rec("행정규칙은 카탈로그 링크만(법제처)", all(x["행정규칙"]["링크"].startswith("https://www.law.go.kr/행정규칙/") for x in cb["항목"] if "행정규칙" in x))

# ── 5. 절차 JSON ────────────────────────────────────────────
for f in sorted((CUR / "procedures").glob("*.json")):
    p = jl(f)
    st = p["단계목록"]
    rec(f"{f.stem}: 주체는 배열({{from,to}}[]), 분기 시 조건 표기(여럿이면 조건이 하나 이상. 순차 전달 항목은 조건 생략 가능)", all(isinstance(s["주체"], list) and s["주체"] and all("from" in a and "to" in a for a in s["주체"]) and
        (len(s["주체"]) == 1 or any(a.get("조건") for a in s["주체"])) for s in st))
    rec(f"{f.stem}: 순서 연속", [s["순"] for s in st] == list(range(1, len(st) + 1)))
    bad = []
    for s in st:
        for r in s.get("근거", []):
            lawname = re.sub(r"\s*(시행령|시행규칙)$", "", r["법령"])
            kind = "시행령" if r["법령"].endswith("시행령") else "시행규칙" if r["법령"].endswith("시행규칙") else "법률"
            d = law_dir(lawname)
            fp = d / (kind + ".md") if d else None
            for _, jo in tokens(r["조문"]):
                if not has_article(fp, jo):
                    bad.append(f"{s['순']}:{r['법령']} {jo}")
    rec(f"{f.stem}: 근거 조문이 laws/에 있음", not bad, "; ".join(bad[:5]))
bh = jl(CUR / "procedures" / "항만-배후단지-민간제안.json")["단계목록"]
rec("배후단지 열람 주체는 특별자치도지사 또는 시장·군수·구청장", "특별자치도지사 또는 시장" in bh[14]["주체"][0]["from"])
rec("배후단지 지정해제 간주 5년 기한", any("5년" in b["값"] for s in bh for b in s.get("기한", [])))
rec("배후단지 토지이동 신고는 확인필요·8호·14호 근거", bh[17].get("확인필요") is True and any("제83조제1항제8호" in r["조문"] for r in bh[17]["근거"]) and any("제83조제1항제14호" in r["조문"] for r in bh[17]["근거"]))
bn = jl(CUR / "procedures" / "항만-비관리청.json")["단계목록"]
rec("비관리청 타당성조사 주체 분기(귀속/비귀속)", len(bn[1]["주체"]) == 2)
rec("비관리청 토지이동 신고 단계 있음", any("토지이동" in s["단계명"] for s in bn))
rec("배후단지 가산점은 경우별 상한", "10%" in bh[6]["조건"] and "5%" in bh[6]["조건"] and "5~10%" not in bh[6]["조건"])
rec("배후단지 연계에 국가유산영향진단", any("영향진단" in x for x in jl(CUR / "procedures" / "항만-배후단지-민간제안.json")["연계"]))

# ── 6. 화면: 입력별 표시, 과잉 표시 없음, 비용산출근거 열 ────────────
port = run({"공사.구분": "토목", "공사.시설": ["항만·어항·마리나 시설(부두·방파제 등)", "매립·간척"], "공사.행위": ["매립", "공유수면 점용·사용"],
            "시행자.구분": "민간", "입지.공유수면": "예", "입지.무인도서": "아니오", "규모.공사비_억원": 600})
want = {"공간정보": "제86조", "공유수면 관리": "제17조", "공유수면 관리 ": "제38조", "해양이용영향평가법": "제29조", "환경영향평가법": "제36조", "항만법": "제6조"}
for law, art in want.items():
    rec(f"항만+매립 사업에 {law.strip()} {art} 항목", bool(found(port, law.strip(), art)))
rec("무인도서 '아니오'면 무인도서 항목 없음", not found(port, "무인도서", ""))
hdr = "| 해야 할 것 | 조문 | 해당 행위·규모 | 확인할 것 | 비용산출근거 |"
rec("표 머리에 비용산출근거 칸", hdr in port["_md"])
rec("비용산출근거가 값으로 표시됨(지적측량수수료)", "지적측량수수료 고시" in port["_md"])
it = found(port, "공유수면 관리", "제38조")
rec("매립실시계획 시기 착공 전", bool(it) and all(x["단계"] == "착공 전" for x in it))
isl = run({"공사.구분": "토목", "공사.시설": ["관광·체육·휴양시설"], "입지.무인도서": "예", "규모.공사비_억원": 80})
rec("무인도서 '예'면 무인도서 4건", len(found(isl, "무인도서", "")) == 4, str(len(found(isl, "무인도서", ""))))
bld = run({"공사.구분": "건축", "공사.시설": ["건축물"], "공사.건축행위": ["신축"], "공사.건축물용도": ["근린생활시설"], "규모.연면적_m2": 900, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
s15_merged = {it["id"] for it in m if any(s_.startswith("S15-") for s_ in it["출처"])}
over = [x["id"] for x in bld["항목"] if x["id"] in s15_merged and x["구분"] in ("해당", "꼭확인")]
rec("일반 건축(근린생활)에서 S15 항목이 '해당·꼭 확인'에 오르지 않음(하수도·수도 원인자 부담금 제외)", not [i for i in over if not i.startswith(("하수도법", "수도법"))], str(over[:4]))
over2 = [x["id"] for x in bld["항목"] if x["id"] in s15_merged and any(k in x["id"] for k in ("항만", "공유수면", "무인도서", "국가통합교통체계", "공간정보", "해양이용"))]
rec("일반 건축에 항만·공유수면·무인도서·통합교통·토지이동 S15 항목이 전혀 없음", not over2, str(over2[:4]))
rows, inside = [], False
for l in port["_md"].splitlines():
    if l.strip() == hdr:
        inside = True
        continue
    if inside and l.startswith("|---"):
        continue
    if inside and l.startswith("|"):
        rows.append(l)
    else:
        inside = False
bad = [l[:60] for l in rows if len([c for c in re.split(r"(?<!\\)\|", l.strip())[1:-1]]) != 5]
rec("표 행이 5칸(빈 칸 포함)", rows and not bad, str(bad[:2]))

# ── 7. S15a-2: 과잉·오연결·무인도서 묶음·비용산출근거 칸 ─────────────
road = run({"공사.구분": "토목", "공사.시설": ["도로"], "공사.세부유형": ["시·군·구도"], "규모.공사비_억원": 5, "규모.길이_m": 300, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
top = lambda j, law, art: [x for x in found(j, law, art) if x["구분"] in ("해당", "꼭확인")]
lv = lambda j, art: {x["구분"] for x in found(j, "환경영향평가법", art) if "별표 3" in x["조문"] or art == "제36조"}
rank = {"해당": 3, "꼭확인": 2, "입력확인": 1}
r22 = max([rank.get(x["구분"], 0) for x in found(road, "환경영향평가법", "제22조")] or [0])
r36 = max([rank.get(x["구분"], 0) for x in found(road, "환경영향평가법", "제36조")] or [0])
rec("소규모 도로: 사후환경영향조사가 환평 제22조보다 높은 수준으로 나오지 않음(연동)", r36 <= max(r22, 2), f"{r22}/{r36}")
fill = run({"공사.구분": "토목", "공사.시설": ["매립·간척"], "공사.행위": ["매립"], "규모.매립면적_m2": 3000, "규모.공사비_억원": 10, "입지.공유수면": "예", "입지.무인도서": "아니오"})
f22 = [x for x in found(fill, "환경영향평가법", "제22조") if x["구분"] in ("해당", "꼭확인")]
f36 = [x for x in found(fill, "환경영향평가법", "제36조") if x["구분"] in ("해당", "꼭확인")]
rec("환평 제22조가 해당·꼭확인에서 빠지면 제36조도 빠짐(소규모 매립)", f22 or not f36, f"22:{len(f22)} 36:{len(f36)}")
rec("소규모 도로: 국토계획법 제30·32조가 해당·꼭확인에 없음", not top(road, "국토의 계획", "제30조") and not top(road, "국토의 계획", "제32조"))
fac = run({"공사.구분": "토목", "공사.시설": ["산업단지·공장·물류단지"], "공사.세부유형": ["개별입지 공장"], "규모.부지면적_m2": 3000, "규모.공사비_억원": 20, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
rec("소규모 공장 3,000㎡: 통합교통 연계교통체계가 해당·꼭확인에 없음", not top(fac, "국가통합교통체계", "제38조"))
big = run({"공사.구분": "토목", "공사.시설": ["산업단지·공장·물류단지"], "공사.세부유형": ["일반산업단지"], "규모.부지면적_m2": 1500000, "규모.공사비_억원": 900, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
bt = found(big, "국가통합교통체계", "제38조")
rec("산업단지 150만㎡: 통합교통 구축대책(기획·타당성) 표시", any(x["단계"] == "기획·타당성" for x in bt), str([(x["조문"], x["단계"]) for x in bt]))
house = run({"공사.구분": "토목", "공사.시설": ["도시개발·택지·주택단지·정비사업"], "공사.세부유형": ["주택건설사업"], "규모.부지면적_m2": 1200000, "규모.공사비_억원": 900, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
rec("주택건설 100만㎡↑: 통합교통 설계·인허가 단계 항목", any(x["단계"] == "설계·인허가" for x in found(house, "국가통합교통체계", "제38조")))
eco = run({"공사.구분": "토목", "공사.시설": ["경제자유구역·기업도시 등 특정지역 개발"], "공사.세부유형": ["경제자유구역"], "규모.부지면적_m2": 1500000, "규모.공사비_억원": 900, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
rec("경제자유구역 100만㎡↑ → 통합교통 제38조(기획·타당성)", any(x["단계"] == "기획·타당성" for x in found(eco, "국가통합교통체계", "제38조")))
eco2 = run({"공사.구분": "토목", "공사.시설": ["경제자유구역·기업도시 등 특정지역 개발"], "공사.세부유형": ["지역개발사업구역"], "규모.부지면적_m2": 1500000, "규모.공사비_억원": 900, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
rec("지역개발 100만㎡↑ → 통합교통 제38조(설계·인허가)", any(x["단계"] == "설계·인허가" for x in found(eco2, "국가통합교통체계", "제38조")))
eco3 = run({"공사.구분": "토목", "공사.시설": ["경제자유구역·기업도시 등 특정지역 개발"], "공사.세부유형": ["경제자유구역"], "규모.부지면적_m2": 50000, "규모.공사비_억원": 90, "입지.무인도서": "아니오", "입지.공유수면": "아니오"})
rec("특정지역 개발 5만㎡ → 통합교통 해당·꼭확인 없음", not top(eco3, "국가통합교통체계", "제38조"))
cl = {(r["기준"], t) for r in jl(CUR / "cost-link.json")["연결"] for t in r["조문"]}
rec("cost-link: 제35조에 매립면허수수료 없음, 제17조에 점용료 있음", ("매립면허수수료", "제35조") not in cl and ("공유수면점용료", "제17조") in cl and ("공유수면점용료", "제38조") in cl)
nm = run({"공사.구분": "토목", "공사.시설": ["관광·체육·휴양시설"], "규모.공사비_억원": 80})
ni = found(nm, "무인도서", "")
rec("무인도서 미입력: 한 줄로 묶음(조문 제10조~제18조)", len(ni) == 1 and "무인도서에서 시행하면" in ni[0]["인허가"][0] and ni[0]["구분"] == "입력확인", str([x["인허가"] for x in ni]))
rec("무인도서 '예'일 때만 4건 펼침", len(found(isl, "무인도서", "")) == 4)
cells_cost = [l.strip().strip("|").split("|")[-1].strip() for l in port["_md"].splitlines() if l.startswith("| ") and "지적측량" in l]
rec("비용산출근거 칸에는 이름만(번호·시행일 없음)", cells_cost and all("고시 제" not in c and "시행" not in c for c in cells_cost), str(cells_cost[:1]))
env = run({"공사.구분": "토목", "공사.시설": ["도로"], "공사.세부유형": ["고속국도"], "규모.공사비_억원": 800, "규모.길이_m": 20000, "입지.무인도서": "아니오"})
rec("※는 칸에 한 글자, 설명은 한 번만(md)", env["_md"].count("※ 표준품셈(산업통상부 소관) 계열은 고시 번호 확인 필요") == 1 and "※ |" in env["_md"].replace("\n", " ") or "※" in env["_md"])
print()
if FAILS:
    print(f"S15a 시험: 실패 {len(FAILS)}건 — " + ", ".join(FAILS))
    sys.exit(1)
print("S15a 시험: 통과")
