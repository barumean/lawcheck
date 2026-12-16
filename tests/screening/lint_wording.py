#!/usr/bin/env python3
"""S8 문구 점검 (check 소유, 읽기 전용). 화면 정적 파일과 /api/check 결과(md·HTML 본문)에서 군더더기·내부 용어·키 이름·중복 문구를 찾는다.
사용: python -X utf8 -I tests/screening/lint_wording.py [--url http://127.0.0.1:8765] [--no-lookup]
서버를 직접 띄우면 시험 후 그 프로세스만 끈다. 입력은 공개 청사 주소 3건(건축·토목 구조물).
"""
import json, re, subprocess, sys, time, urllib.request, collections
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
RULES = {
 "이모지·느낌표": re.compile(r"[\U0001F300-\U0001FAFF☀-➿⭐✅⚠]|!(?![=\w])"),
 "친절체": re.compile(r"(드립니다|해 드려|해 주세요|해주세요|하세요|바랍니다|보세요|입력해 주|확인해 주|주세요)"),
 "설명 반복": re.compile(r"(빠짐없이|단정하지|단정 하지|참고용|스크리닝)"),
 "내부 용어": re.compile(r"(파생 ?키|요인|매핑|메타|공급자|입력방식|zone-map|factors|\bJSON\b|자동조회 키|부재 해석|모름 처리)"),
 "키 이름": re.compile(r"\b(?:입지|공사|규모|파생|이력|기본|시행자)\.[가-힣A-Za-z0-9_]+"),
}
def text_of(html):
    h = re.sub(r"<(script|style)[^>]*>.*?</\\1>".replace("\\\\1", "\\1"), " ", html, flags=re.S | re.I)
    h = re.sub(r"<[^>]+>", "\n", h)
    return re.sub(r"&nbsp;|&amp;|&lt;|&gt;|&quot;", " ", h)
def js_strings(code):
    return "\n".join(re.findall(r'"((?:[^"\\\n]|\\.){6,})"|`([^`]{6,})`', code) and [a or b for a, b in re.findall(r'"((?:[^"\\\n]|\\.){6,})"|`([^`]{6,})`', code)])
def form_strings(js):
    o = []
    def w(x, k=None):
        if isinstance(x, dict):
            for a, b in x.items(): w(b, a)
        elif isinstance(x, list):
            for b in x: w(b, k)
        elif isinstance(x, str) and k not in ("키", "입력방식", "영역", "유형", "공사구분"): o.append(x)
    w(js); return "\n".join(o)
def scan(name, text, out, skip=()):
    for rule, rx in RULES.items():
        if rule in skip: continue
        hits = rx.findall(text)
        for m in rx.finditer(text):
            a = max(0, m.start() - 18); b = min(len(text), m.end() + 22)
            out[rule].append((name, text[a:b].replace("\n", " ").strip()))
def dup_lines(text):
    c = collections.Counter(l.strip() for l in text.splitlines() if len(l.strip()) >= 25)
    return [(l, n) for l, n in c.items() if n >= 2][:10]
def get(url, data=None):
    r = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    return urllib.request.urlopen(r, timeout=300).read()
CASES = [{"주소": "서울특별시 중구 세종대로 110", "무엇": "사무실", "예산_억원": 80},
         {"주소": "경기도 수원시 팔달구 효원로 1", "무엇": "진입로", "예산_억원": 20},
         {"주소": "제주특별자치도 제주시 문연로 6", "무엇": "어항", "발주": "공공"}]
def main():
    proc = None
    base = sys.argv[sys.argv.index("--url") + 1] if "--url" in sys.argv else None
    if not base:
        proc = subprocess.Popen([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/serve.py"), "--no-browser", "--port", "18771"], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        base = "http://127.0.0.1:18771"; time.sleep(3)
    out = collections.defaultdict(list); stats = {}
    try:
        idx = get(base + "/").decode("utf8")
        for m in ["/"] + [x for x in re.findall(r'(?:src|href)="(/?[^"#:]+\.(?:js|css))"', idx)]:
            body = idx if m == "/" else get(base + (m if m.startswith("/") else "/" + m)).decode("utf8")
            if m == "/": scan("화면:/", text_of(body), out)
            elif m.endswith(".js"): scan("화면:" + m, js_strings(body), out, skip=("키 이름", "이모지·느낌표"))  # 코드가 아닌 화면 문자열만
        scan("화면:/api/form", form_strings(json.loads(get(base + "/api/form").decode("utf8"))), out)
        for i, c in enumerate(CASES, 1):
            res = json.loads(get(base + "/api/check", json.dumps(c, ensure_ascii=False).encode("utf8")).decode("utf8"))
            md = res.get("md", ""); ht = text_of(res.get("html", ""))
            scan(f"결과{i} md", md, out); scan(f"결과{i} html", ht, out)
            box = res.get("추정")
            stats[f"결과{i}"] = {"md 줄수": len(md.splitlines()), "추정 상자 줄수": len(box) if isinstance(box, (list, dict)) else None,
                                  "중복 줄": dup_lines(md)[:3], "첫 600자": md[:600].replace("\n", " / ")}
    finally:
        if proc is not None: proc.terminate()
    print("## 문구 점검 결과\n")
    for rule in RULES:
        hits = out.get(rule, [])
        by = collections.Counter(h[0].split(" ")[0].split(":")[0] for h in hits)
        print(f"- {rule}: {len(hits)}건 {dict(by)}")
        seen = set()
        for n, ctx in hits:
            if ctx in seen: continue
            seen.add(ctx)
            if len(seen) > 5: break
            print(f"    · [{n}] …{ctx}…")
    print("\n## 결과 구조")
    for k, v in stats.items(): print(k, {a: b for a, b in v.items() if a != "첫 600자"})
    return stats
if __name__ == "__main__":
    main()
