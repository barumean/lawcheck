#!/usr/bin/env python3
"""S12 ②③: 조문 링크 전수 검사 + 단계 미지정 검사 (check 소유).
대상: 병합 요인 전체(입력과 무관) + driver-map 후보 전체의 조문·의제 조항·의제 대상 + s12 사례 출력(JSON·md).
링크는 laws/ 원문의 조로 풀려야 하고, 주소는 law.go.kr/법령/<법령명>/<제N조>.
삭제된 조는 KNOWN_DELETED(원문이 그 조를 인용하거나 시행 예정 삭제)이면서 화면에 표시(삭제·'시행 전' 경고)가 붙을 때만 허용.
실행: python -X utf8 -I tests/screening/check_links.py
"""
import json, re, subprocess, sys, tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import screen  # noqa: E402
from common import norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
STAGES = ["기획·타당성", "설계·인허가", "착공 전", "시공 중", "준공·유지관리"]
KNOWN_DELETED = {("매장유산 보호 및 조사에 관한 법률", "제8조"),      # 도로법 제29조 의제 원문이 인용
                 ("산림자원의 조성 및 관리에 관한 법률", "제45조"),  # 도시개발법 제19조 등 의제 원문이 인용
                 ("산림자원의 조성 및 관리에 관한 법률", "제46조"),
                 ("체육시설의 설치ㆍ이용에 관한 법률", "제15조"),
                 ("산림자원의 조성 및 관리에 관한 법률", "제9조")}   # 삭제 2027-05-13 시행(시행 전)
have = {norm(p.name) for p in (ROOT / "laws").iterdir()}
bad, checked, unlinked = Counter(), set(), Counter()

def check(law, jo, where):
    checked.add((norm(law), jo))
    a = screen.article(law, jo)
    if not a:
        bad[(law, jo, "원문에서 못 찾음", where)] += 1
        return
    text = a.get("본문") or a.get("text") or a.get("원문") or ""
    marked = a.get("삭제") or "시행 전" in a.get("경고", "")
    if re.match(r"\s*(#+.*\n)?\s*삭제\s*<", text) and not ((norm(law), jo) in {(norm(a), b) for a, b in KNOWN_DELETED} and marked):
        bad[(law, jo, "삭제된 조", where)] += 1
    m = re.match(r"https://www\.law\.go\.kr/법령/([^/]+)/(제\d+조(?:의\d+)?)$", unquote(a.get("url", "")))
    if not m or norm(m.group(1)) != norm(law) or m.group(2) != jo:
        bad[(law, jo, "주소 형식 " + a.get("url", ""), where)] += 1

merged = json.loads((ROOT / "curated/screening/factors.merged.json").read_text(encoding="utf-8"))
items = merged if isinstance(merged, list) else merged.get("항목") or merged.get("items")
for it in items:
    refs = screen.jo_refs(it["법령"], it["조문"])
    for _, law, jo, url in refs:
        if url:
            check(law, jo, "요인")
    if not any(r[3] for r in refs):
        unlinked[(it["법령"], str(it["조문"]))] += 1
nostage = [it["id"] for it in items if it.get("단계") not in STAGES]

dm = json.loads((ROOT / "curated/screening/driver-map.json").read_text(encoding="utf-8"))["후보"]
class Every:   # 모든 시설, 나머지는 모름 → 후보 전부
    def get(self, k): return sorted({s for c in dm for s in c["시설"]}) if k == "공사.시설" else []
    def is_unknown(self, k): return k != "공사.시설"
drivers = screen.driver_candidates(Every())
assert len(drivers) == len(dm), (len(drivers), len(dm))
for d in drivers:
    for l in [d["조문"], *d["의제조항"], *(x for t in d["의제대상"] for x in t["조문"])]:
        if l["url"]:
            check(l["법령"], l["조"], "driver-map " + d["id"])
        elif norm(l["법령"]) in have:
            bad[(l["법령"], l["조"], "원문이 있는데 링크 없음", d["id"])] += 1
        else:
            unlinked[(l["법령"], l["조"])] += 1

with tempfile.TemporaryDirectory() as tmp:
    for f in sorted((ROOT / "tests/screening/cases/s12/inputs").glob("*.json")):
        out = Path(tmp) / f.stem
        subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(f), "--out", str(out), "--format", "both"],
                       cwd=ROOT, capture_output=True, timeout=300, check=True)
        body = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
        nostage += [x["id"] for x in body["항목"] if x.get("단계") not in STAGES]
        links = [l for x in body["항목"] for l in x["조문링크"]]
        for d in body["추진법령"]:
            links += [d["조문"], *d["의제조항"], *(x for t in d["의제대상"] for x in t["조문"])]
        for l in links:
            if l["url"]:
                check(l["법령"], l["조"], "출력")
            elif norm(l["법령"]) in have:
                bad[(l["법령"], l["조"], "원문이 있는데 링크 없음", "출력")] += 1
            else:
                unlinked[(l["법령"], l["조"])] += 1
        md = next(out.glob("*.md")).read_text(encoding="utf-8")
        for url in re.findall(r"\]\((https://www\.law\.go\.kr/법령/[^)\s]+)\)", unquote(md)):
            m = re.match(r".*/법령/([^/]+)/(제\d+조(?:의\d+)?)$", url)
            if m:
                check(m.group(1), m.group(2), "md")
            else:
                bad[(url, "", "md 주소 형식", "md")] += 1

print(f"driver-map 후보 {len(drivers)}개, 요인 {len(items)}항목. 조문 링크 확인 {len(checked)}종, 문제 {len(bad)}건, 단계 미지정 {len(set(nostage))}, 링크 없는 조문 표기 {len(unlinked)}종")
for (law, jo, why, where), n in sorted(bad.items()):
    print(f"| {law} | {jo} | {why} | {where} |")
print("링크 없음:", "; ".join(f"{a} {b}" for a, b in sorted(unlinked)))
sys.exit(1 if bad or nostage else 0)
