#!/usr/bin/env python3
"""간단 입력 사례 6건: estimate → (입지 가정값) → screen.py → 요구 법령 채점 + 크기 표 (check 소유).
사용: python -X utf8 -I tests/screening/run_simple.py [--web http://127.0.0.1:8765]  (--web 이면 /api/check 로 보낸다 = 실주소 조회 포함)
"""
import json, subprocess, sys, tempfile, importlib.util, re, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]; H = Path(__file__).resolve().parent; C = H / "cases" / "simple"
spec = importlib.util.spec_from_file_location("est", ROOT / "scripts/estimate.py"); est = importlib.util.module_from_spec(spec); spec.loader.exec_module(est)
sc = importlib.util.spec_from_file_location("sc", H / "score_cases.py"); score = importlib.util.module_from_spec(sc); sc.loader.exec_module(score)
FORM = json.loads((ROOT / "curated/screening/input-form.json").read_text(encoding="utf8"))["항목"]
web = sys.argv[sys.argv.index("--web") + 1] if "--web" in sys.argv else None
tot = ok = 0; rows = []
for f in sorted((C / "inputs").glob("[ST]*.json")):
    sid = f.stem; inp = json.loads(f.read_text(encoding="utf8")); ans = json.loads((C / "answers" / f.name).read_text(encoding="utf8"))
    simple = {k: v for k, v in inp.items() if k not in ("id", "문장")}
    simple.update({k: v for k, v in (inp.get("더_아는_것") or {}).items()}); simple.pop("더_아는_것", None)
    if web:
        r = urllib.request.Request(web + "/api/check", data=json.dumps(simple, ensure_ascii=False).encode("utf8"), headers={"Content-Type": "application/json"})
        res = json.loads(urllib.request.urlopen(r, timeout=300).read().decode("utf8"))
        body = res; summ = res.get("summary", {})
    else:
        card, info = est.estimate(simple)
        au = json.loads((C / "assume" / f.name).read_text(encoding="utf8"))["자동조회_가정"]
        if "--partial" not in sys.argv:  # 현실판: 자동조회 49키를 모두 채움(조회 성공 가정)
            for x in FORM:
                if x["입력방식"] == "자동조회" and x["키"] not in au:
                    au[x["키"]] = "아니오" if x["유형"] == "예아니오" else (["해당 없음"] if x["유형"] == "복수" else "해당 없음")
        card["자동조회"] = au
        with tempfile.TemporaryDirectory() as td:
            cf = Path(td) / "c.json"; cf.write_text(json.dumps(card, ensure_ascii=False), encoding="utf8")
            subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(cf), "--out", td, "--format", "json"], cwd=ROOT, capture_output=True, timeout=300)
            out = [p for p in Path(td).glob("*.json") if p.name != "c.json"]
            body = json.loads(out[0].read_text(encoding="utf8")) if out else {}
        summ = body.get("요약", {})
    laws = set(score.collect(body))
    if web: laws = {norm(res.get("md", ""))}  # 웹 응답에는 구조화 법령 목록이 없어 md 본문 포함 여부로 본다
    miss = []
    for r_ in ans["반드시_나와야_함"]:
        if web and r_.get("입지의존"): continue  # 실주소 조회에서는 입지가 실제 값이라 가정 입지 의존 요구는 제외
        tot += 1; nl = norm(r_["법령"])
        if (nl in next(iter(laws), "") if web else nl in laws): ok += 1
        else: miss.append(r_["법령"] + " " + r_["조문"])
    rows.append((sid, inp["문장"][:26], summ.get("법령수"), summ.get("해당_법령"), summ.get("꼭확인_법령"), summ.get("입력확인_법령"), summ.get("공통_법령"), summ.get("첫화면_법령"), miss))
print("| 사례 | 문장 | 법령 | 해당 | 꼭 확인 | 입력 확인 | 공통 | 첫화면 | 빠짐 |\n|---|---|---|---|---|---|---|---|---|")
for r_ in rows: print("|", " | ".join(str(x) if not isinstance(x, list) else (", ".join(x) or "0") for x in r_), "|")
print(f"\n요구 {tot}건 중 {ok}건 포함, 빠짐 {tot-ok}건")
if "--strict" in sys.argv and ok < tot:
    sys.exit(1)
