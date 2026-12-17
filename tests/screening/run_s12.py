#!/usr/bin/env python3
"""S12 채점 (check 소유). 정답: cases/s12 (make_s12_cases.py, 원문만으로 작성).
빠짐: 추진법령 후보·의제 조항·의제 법률·영향평가·국가유산 항목. 과다: 근거법이 아닌 추진법령, '없어야'·'미달' 항목이 해당으로 나옴.
실행: python -X utf8 -I tests/screening/run_s12.py [--strict]
"""
import json, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import ROOT, norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
CASES = Path(__file__).resolve().parent / "cases" / "s12"
STAGES = ["기획·타당성", "설계·인허가", "착공 전", "시공 중", "준공·유지관리"]

def run(path, out):
    p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(path), "--out", str(out), "--format", "json"],
                       cwd=ROOT, capture_output=True, timeout=300)
    j = list(out.glob("*.json"))
    if not j:
        raise SystemExit(f"screen.py 실패 {path.name}: {p.stderr.decode('utf8', 'replace')[-500:]}")
    body = json.loads(j[0].read_text(encoding="utf8"))
    if body.get("양식에_없는_키"):
        raise SystemExit(f"입력이 반영되지 않음 {path.name}: {body['양식에_없는_키']}")
    return body

def jo(n):
    a, _, b = n.partition("의")
    return f"제{a}조" + (f"의{b}" if b else "")

def same(link, d):
    return norm(link["법령"]) == norm(d["법령"]) and link["조"] == jo(d["조"])

def items_citing(body, d):
    return [x for x in body["항목"] if any(same(l, d) for l in x["조문링크"])]

def by_name(body, e):
    pat = norm(e["낱말"]) if not re.search(r"[\^?*]", e["낱말"]) else e["낱말"].replace(" ", "")
    return [x for x in body["항목"] if norm(x["법령"]) == norm(e["법령"])
            and any(re.search(pat, norm(n)) for n in x["인허가"])]

def score(a, body):
    miss, over, n = [], [], 0
    drivers = body["추진법령"]
    if "추진" in a:
        n += 1
        got = [c for c in drivers if any(same(c["조문"], d) for d in a["추진"])]
        if not got:
            miss.append(("추진법령", " 또는 ".join(f"{d['법령']} {jo(d['조'])}" for d in a["추진"]), a["추진"][0]["근거"]))
        u = a.get("의제조항")
        if u:
            n += 1
            owners = [c for c in drivers if any(same(x, u) for x in c["의제조항"])]
            if not owners:
                miss.append(("의제 조항", f"{u['법령']} {jo(u['조'])}", u["근거"]))
            targets = {norm(t["법령"]) for c in owners or got for t in c["의제대상"]}
            for law in a["의제법령"]:
                n += 1
                if norm(law) not in targets:
                    miss.append(("의제 법률", f"{law} ({u['법령']} {jo(u['조'])})", "의제 조항 각 호에 열거"))
        elif "의제조항" in a:
            for c in got:
                if c["의제대상"]:
                    over.append(("의제 없는 근거법에 의제 표시", c["법령"], f"{len(c['의제대상'])}개 법령"))
        for d in a.get("추진_아님", []):
            if any(same(c["조문"], d) for c in drivers):
                over.append(("근거법 아닌 후보", f"{d['법령']} {jo(d['조'])}", d["근거"]))
    for e in a.get("평가_해당", []):
        n += 1
        x = by_name(body, e)
        if not x:
            miss.append(("영향평가", f"{e['법령']} — {e['이름']}", e["근거"]))
        elif not any(i["영향평가"] for i in x):
            miss.append(("영향평가 구역 밖", f"{e['법령']} — {e['이름']}", "1. 영향평가 구역에 없음"))
    for e in a.get("평가_확인", []):
        n += 1
        if not by_name(body, e):
            miss.append(("영향평가(확인)", f"{e['법령']} — {e['이름']}", e["근거"]))
    for e in a.get("평가_미달", []):
        if any(i["등급"] == "해당" for i in by_name(body, e)):
            over.append(("규모 미달인데 해당", f"{e['법령']} — {e['이름']}", e["근거"]))
    for key in ("해당", "확인"):
        for d in a.get(key, []):
            n += 1
            x = items_citing(body, d)
            if not x:
                miss.append(("국가유산", f"{d['법령']} {jo(d['조'])}", d["근거"]))
            elif key == "해당" and not any(i["단계"] == a["단계"] for i in x):
                miss.append(("단계 다름", f"{d['법령']} {jo(d['조'])}", f"{a['단계']} 아님: {x[0]['단계']}"))
    for d in a.get("없어야", []):
        for i in items_citing(body, d):
            over.append(("해당 없는 입지에 표시", f"{d['법령']} {jo(d['조'])}", f"{i['등급']} · {i['인허가'][0]}"))
    return n, miss, over

def main():
    total, M, O, nostage = 0, [], [], 0
    with tempfile.TemporaryDirectory() as tmp:
        for f in sorted((CASES / "inputs").glob("*.json")):
            out = Path(tmp) / f.stem
            out.mkdir()
            body = run(f, out)
            a = json.loads((CASES / "answers" / f.name).read_text(encoding="utf8"))
            n, miss, over = score(a, body)
            total += n
            nostage += sum(x.get("단계") not in STAGES for x in body["항목"])
            M += [(f.stem, *m) for m in miss]
            O += [(f.stem, *o) for o in over]
            print(f"{f.stem}: 요구 {n} 빠짐 {len(miss)} 과다 {len(over)} | 후보 {len(body['추진법령'])} 항목 {len(body['항목'])}")
    print(f"\nS12 합계: 요구 {total} 빠짐 {len(M)} 과다 {len(O)} 단계없음 {nostage}")
    for title, rows in (("빠짐", M), ("과다", O)):
        if rows:
            print(f"\n## {title}\n| 사례 | 구분 | 법령·조문 | 이유(원문 근거) |\n|---|---|---|---|")
            print("\n".join("| " + " | ".join(r) + " |" for r in rows))
    if "--strict" in sys.argv and (M or O or nostage):
        sys.exit(1)

main()
