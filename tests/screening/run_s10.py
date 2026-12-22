#!/usr/bin/env python3
"""S10 채점 + 새 결과 형식 점검 (check 소유).
사용: python -X utf8 -I tests/screening/run_s10.py [s11] [--strict]   (s11: 토목 사례 cases/s11)
- 빠짐: 요구 법령의 '항목' 중 '인허가' 이름에 낱말이 하나라도 있어야 함(설명·확인사항 문구는 세지 않음).
- 과다: '해당이면_과다' 항목이 등급 '해당'으로 나오면 목록에 적음(빠짐 아님).
- 형식(PLAN S10): 한 묶음(1~4번, 3번은 입력별 접힌 묶음) 안에서 법령 소제목 하나 + 5칸 표(해야 할 것|조문|해당 행위·규모|확인할 것|비용산출근거, 마지막 칸은 빈 칸 가능).
--strict: 빠짐 또는 형식 위반이 있으면 종료코드 1.
"""
import json, re, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import ROOT, norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
CASES = Path(__file__).resolve().parent / "cases" / ("s11" if "s11" in sys.argv else "s10")
HEAD = ["해야 할 것", "조문", "해당 행위·규모", "확인할 것", "비용산출근거"]   # S15a: 마지막 칸 추가(빈 칸 허용)
INTERNAL = re.compile(r"(공사|규모|입지|시행자|기본|파생)\.[가-힣]|미확인\s*:|(건축행위|공사\.행위|행위|시설|용도|시행자|구분)\s*[:=]")

def screen(path, out):
    p = subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(path), "--out", str(out), "--format", "both"],
                       cwd=ROOT, capture_output=True, timeout=300)
    j, m = list(out.glob("*.json")), list(out.glob("*.md"))
    if not j or not m:
        raise SystemExit(f"screen.py 실패 {path.name}: {p.stderr.decode('utf8', 'replace')[-500:]}")
    return json.loads(j[0].read_text(encoding="utf8")), m[0].read_text(encoding="utf8")

def hits(body, r):
    return [it for it in body.get("항목", []) if norm(it["법령"]) == norm(r["법령"])
            and any(re.search(norm(w) if ".*" not in w else w.replace(" ", ""), norm(json.dumps(it.get("인허가"), ensure_ascii=False))) for w in r["낱말"])]

def check_format(md):
    """위반 문구 목록. 표는 앞의 가장 가까운 소제목(법령)에 속한다."""
    bad, law, seen, tables, names, pending = [], None, set(), 0, set(), 0
    for line in md.splitlines():
        if line.startswith("## 5."):  # 규모 미달 제외 부록은 다른 표
            break
        h = re.match(r"^#{2,5}\s+(.*)", line)
        if h:
            if line.startswith("## "):  # 묶음(1~4번)마다 법령 소제목 1개
                seen = set()
            law, names = h.group(1), set()
            pending = law.count("시행 예정 판본")
            continue
        if line.startswith("<details"):  # 3번 묶음의 입력별 접힌 묶음
            seen = set()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if "해야 할 것" in cells:
            tables += 1
            if cells != HEAD:
                bad.append(f"표 머리 다름: {cells}")
            key = re.sub(r"\s*(—|\(|시행 예정 판본).*$", "", law or "")
            if key in seen:
                bad.append(f"같은 법령 소제목 반복: {key}")
            seen.add(key)
            if pending > 1:
                bad.append(f"소제목에 '시행 예정 판본' 반복: {law}")
            continue
        if not tables or len(cells) != 5 or set(cells[0]) <= set("-: "):
            continue
        name, jo, act, chk, _cost = cells
        where = f"[{(law or '?')[:20]}] {name[:30]}"
        if name:
            if name in names:
                bad.append(f"해야 할 것 반복: {where}")
            names.add(name)
        if not act:
            bad.append(f"해당 행위·규모 빈칸: {where}")
        for col, v in zip(HEAD, cells):
            if INTERNAL.search(v):
                bad.append(f"내부 용어({col}): {where} → {v[:60]}")
            if "시행 예정 판본" in v:
                bad.append(f"표 안에 '시행 예정 판본': {where}")
        parts = [p.strip() for p in re.split(r"<br\s*/?>| / ", chk) if p.strip()]
        if len(parts) != len(set(parts)):
            bad.append(f"확인할 것 중복: {where}")
        if len([p for p in parts if not p.startswith("예외")]) > 2:
            bad.append(f"확인할 것 3개 이상: {where}")
    if not tables:
        bad.append("'해야 할 것' 5칸 표가 없음(새 형식 미적용)")
    return bad

def main():
    tot = ok = nbad = 0; miss = []; over = []
    for f in sorted((CASES / "inputs").glob("*.json")):
        a = json.loads((CASES / "answers" / f.name).read_text(encoding="utf8"))
        with tempfile.TemporaryDirectory() as td:
            body, md = screen(f, Path(td))
        card = json.loads(f.read_text(encoding="utf8"))["답"]
        if card["공사.구분"] not in str(body.get("공사구분")) or body.get("양식에_없는_키"):
            raise SystemExit(f"{a['id']}: 입력이 반영되지 않음 — 공사구분 {body.get('공사구분')}, 양식에 없는 키 {body.get('양식에_없는_키')}")
        for r in a["반드시_나와야_함"]:
            tot += 1
            if hits(body, r): ok += 1
            else: miss.append(f"{a['id']} {r['법령']} — {r['낱말'][0]} ({r['근거']})")
        for r in a["해당이면_과다"]:
            if any(it.get("등급") == "해당" for it in hits(body, r)):
                over.append(f"{a['id']} {r['법령']} — {r['낱말'][0]}")
        bad = check_format(md); nbad += len(bad)
        unknown = body.get("양식에_없는_키")
        print(f"{a['id']} {a['이름']}: 형식 위반 {len(bad)}건" + (f", 양식에 없는 키 {unknown}" if unknown else ""))
        for b in bad[:8]: print("    ", b)
    print(f"\n요구 {tot}건 중 {ok}건 포함, 빠짐 {tot-ok}건 / 과다('해당') {len(over)}건 / 형식 위반 {nbad}건")
    for m in miss: print("  빠짐:", m)
    for o in over: print("  과다:", o)
    return 1 if "--strict" in sys.argv and (ok < tot or nbad) else 0

if __name__ == "__main__":
    sys.exit(main())
