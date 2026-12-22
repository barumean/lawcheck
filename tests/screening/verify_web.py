#!/usr/bin/env python3
"""S7 웹 화면 검증 (check 소유, 표준 라이브러리만).
사용: python -X utf8 -I tests/screening/verify_web.py [--url http://127.0.0.1:8765] [--no-lookup-compare]
- --url 을 주면 이미 떠 있는 서버를 시험한다(끄지 않는다). 안 주면 scripts/serve.py 를 직접 띄우고 끝나면 그 프로세스만 끈다.
- 키는 .env 에서 메모리로만 읽어 '응답 어디에도 없는지' 비교하는 데만 쓰며 출력·저장하지 않는다.
- 시험 주소는 공개 청사 주소만.
검사: 정적 파일·외부 참조, /api/form, 바인딩, 키 누출, 나쁜 입력, 경로 이탈, /api/check 와 check.py 결과 동일성.
"""
import json, os, re, socket, subprocess, sys, time, tempfile, urllib.request, urllib.error, urllib.parse
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
RES = []

def rec(name, ok, note=""):
    RES.append((name, ok, note)); print(("PASS" if ok else "FAIL"), name, note)

def secrets():
    out = set()
    p = ROOT / ".env"
    if p.exists():
        for l in p.read_text(encoding="utf8").splitlines():
            if "=" in l and not l.lstrip().startswith("#"):
                v = l.split("=", 1)[1].strip().strip("\"'")
                if len(v) >= 8:
                    out.add(v); out.add(urllib.parse.unquote(v))
    return out
SEC = secrets()
def leaks(text):
    t = text if isinstance(text, str) else text.decode("utf8", "ignore")
    return [i for i, s in enumerate(SEC) if s in t or (len(s) >= 16 and s[:16] in t)]

def req(base, path, method="GET", body=None, ctype="application/json", timeout=180):
    data = None if body is None else (body if isinstance(body, bytes) else body.encode("utf8"))
    r = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": ctype} if data is not None else {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as x:
            return x.status, x.read(), dict(x.headers)
    except urllib.error.HTTPError as e:
        try: body_ = e.read()
        except Exception: body_ = b""  # 서버가 본문을 다 읽기 전에 오류를 보내고 연결을 닫은 경우
        return e.code, body_, dict(e.headers)
    except Exception as e:
        return None, str(e).encode(), {}

def alive(base):
    s, _, _ = req(base, "/api/form", timeout=20)
    return s == 200

def start():
    port = 18765
    env = dict(os.environ, BROWSER="true")
    for extra in (["--no-browser", "--port", str(port)], ["--port", str(port)], []):
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/serve.py")] + extra, cwd=ROOT, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        time.sleep(2.5)
        if p.poll() is None:
            for base in (f"http://127.0.0.1:{port}", "http://127.0.0.1:8765"):
                if req(base, "/api/form", timeout=10)[0] == 200:
                    return p, base
            p.terminate()
        else:
            p.wait()
    return None, None

CARD = {"사업명": "시험(공개 청사 주소)", "기본.사업지주소": "서울특별시 중구 세종대로 110",
        "답": {"공사.구분": "건축", "공사.시설": ["건축물"], "공사.건축행위": ["신축"], "공사.건축물용도": ["근린생활시설"],
               "시행자.구분": "민간", "공사.행위": ["굴착(터파기·지하 굴착)"], "규모.부지면적_m2": 1500, "규모.연면적_m2": 3000,
               "규모.층수": 5, "규모.높이_m": 20, "규모.길이_m": 0, "규모.굴착깊이_m": 12, "규모.공사비_억원": 12,
               "입지.도로접함": "예", "입지.공유수면": "아니오", "이력.기존협의": "아니오", "이력.인접사업": "아니오"}}

def laws_of(obj):
    out = set()
    def w(o):
        if isinstance(o, dict):
            if isinstance(o.get("법령"), str): out.add(o["법령"])
            for v in o.values(): w(v)
        elif isinstance(o, list):
            for v in o: w(v)
    w(obj); return out

def main():
    base = None; proc = None
    if "--url" in sys.argv: base = sys.argv[sys.argv.index("--url") + 1]
    else:
        if not (ROOT / "scripts/serve.py").exists(): print("scripts/serve.py 없음 — project-s7 대기"); return 2
        proc, base = start()
        if not base: rec("서버 기동", False, "scripts/serve.py 를 띄우지 못함"); return 1
    try:
        run(base, proc)
    finally:
        if proc is not None:
            proc.terminate()
            try: proc.wait(10)
            except Exception: proc.kill()
    bad = [r for r in RES if not r[1]]
    print(f"\n{len(RES)-len(bad)}/{len(RES)} 통과"); return 1 if bad else 0

def run(base, proc):
    # 1 정적 파일
    s, b, h = req(base, "/")
    rec("GET / 200 html", s == 200 and b"<html" in b.lower(), f"status={s}")
    assets = {"/": b.decode("utf8", "ignore")}
    for m in re.findall(r'(?:src|href)="([^"#]+)"', assets["/"]):
        if not m.startswith(("http:", "https:", "//", "data:")):
            s2, b2, _ = req(base, "/" + m.lstrip("/") if not m.startswith("/") else m)
            assets[m] = b2.decode("utf8", "ignore"); rec(f"정적 {m}", s2 == 200, f"status={s2}")
    ext = []
    for k, t in assets.items():
        ext += [f"{k}: {u}" for u in re.findall(r'(?:https?:)?//[A-Za-z0-9.-]+\.[a-z]{2,}[^\s"\')]*', t)
                if "127.0.0.1" not in u and "localhost" not in u and "w3.org" not in u]
    rec("외부(CDN) 참조 없음", not ext, "; ".join(ext[:5]))
    rec("정적 파일에 키 없음", not any(leaks(t) for t in assets.values()))
    # 2 /api/form
    s, b, _ = req(base, "/api/form")
    try: form = json.loads(b.decode("utf8"))
    except Exception: form = None
    items = form.get("항목") if isinstance(form, dict) else form
    n = len(items) if isinstance(items, list) else -1
    rec("/api/form JSON", s == 200 and n > 0, f"칸 {n}")
    ins = {x.get("입력방식") for x in items} if isinstance(items, list) else set()
    rec("/api/form 은 사용자 칸만", ins <= {"사용자", None} , f"입력방식 {sorted(map(str, ins))}")
    rec("/api/form 에 키 없음", not leaks(b))
    # 3 바인딩
    host = socket.gethostbyname(socket.gethostname()); port = int(base.rsplit(":", 1)[1])
    ext_ok = True
    if not host.startswith("127."):
        try:
            c = socket.create_connection((host, port), timeout=3); c.close(); ext_ok = False
        except Exception: ext_ok = True
    rec("127.0.0.1 전용(비루프백 주소로 접속 불가)", ext_ok, f"비루프백 {host}")
    # 4 /api/check 정상
    t0 = time.time(); s, b, _ = req(base, "/api/check", "POST", json.dumps(CARD, ensure_ascii=False))
    dt = time.time() - t0
    try: r = json.loads(b.decode("utf8"))
    except Exception: r = None
    rec("/api/check 정상", s == 200 and isinstance(r, dict) and {"summary", "html", "md"} <= set(r), f"status={s} {dt:.0f}초 keys={sorted(r) if isinstance(r, dict) else None}")
    if isinstance(r, dict):
        rec("응답에 키 없음", not leaks(b))
        h = r.get("html", "")
        rec("결과 HTML 외부 참조 없음", not re.findall(r'<(?:script|link|img)[^>]+(?:src|href)="https?://', h))
        rec("결과 HTML <details> 접기 포함", "<details" in h)
    # 5 check.py 와 동일성 — 실시간 조회는 한쪽만 실패할 수 있어 양쪽 다 끄고 비교
    s, b, _ = req(base, "/api/check", "POST", json.dumps({**CARD, "_옵션": {"조회": False}}, ensure_ascii=False))
    try: r = json.loads(b.decode("utf8")) if s == 200 else None
    except Exception: r = None
    rec("/api/check 조회 끔 정상", isinstance(r, dict), f"status={s}")
    if isinstance(r, dict):
        with tempfile.TemporaryDirectory() as td:
            cf = Path(td) / "c.json"; cf.write_text(json.dumps(CARD, ensure_ascii=False), encoding="utf8")
            subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/check.py"), str(cf), "--out", td, "--format", "both", "--no-lookup"],
                           cwd=ROOT, capture_output=True, timeout=300)
            js = [p for p in Path(td).glob("*.json") if p.name != "c.json"]
            mds = [p for p in Path(td).glob("*.md")]
            ref = json.loads(js[0].read_text(encoding="utf8")) if js else None
            ref_md = mds[0].read_text(encoding="utf8") if mds else ""
        if ref is not None:
            names = [l["법령"] for l in ref.get("법령", []) if isinstance(l, dict) and "법령" in l]
            wmd = r.get("md", ""); whtml = r.get("html", "")
            miss_md = [n for n in names if n not in wmd]
            miss_html = [n for n in names if n not in whtml]
            rec("check.py 법령 전부가 화면 md에 있음", names and not miss_md, f"check.py 법령 {len(names)}, md 누락 {miss_md[:3]}")
            rec("check.py 법령 전부가 화면 HTML에 있음", names and not miss_html, f"HTML 누락 {miss_html[:3]}")
            rs = (ref.get("요약") or {}) if isinstance(ref, dict) else {}
            sm = r.get("summary") if isinstance(r.get("summary"), dict) else {}
            common = [k for k in rs if k in sm]
            same = {k: (sm.get(k), rs[k]) for k in common if sm.get(k) != rs[k]}
            rec("요약 수치 동일", bool(common) and not same, f"공통 키 {len(common)} 불일치 {str(same)[:160]}")
            norm = lambda t: re.sub(r"\s+", "", re.sub(r"걸린 초[^\n]*", "", t))  # 경과 시간 줄만 제외
            rec("md 본문 동일(경과 시간 줄 제외)", norm(ref_md) == norm(wmd),
                f"길이 화면 {len(wmd)} / check.py {len(ref_md)}")
        else:
            rec("check.py 비교", False, "check.py 결과 JSON 을 못 만듦")
    # 6 나쁜 입력
    bad = {
        "빈 객체": "{}", "빈 본문": "", "깨진 JSON": "{not json", "배열": "[1,2]", "null": "null",
        "숫자 칸에 글자": json.dumps({**CARD, "답": {**CARD["답"], "규모.연면적_m2": "가나다", "규모.층수": "다섯"}}, ensure_ascii=False),
        "음수·거대 숫자": json.dumps({**CARD, "답": {**CARD["답"], "규모.연면적_m2": -5, "규모.층수": 1e308}}, ensure_ascii=False),
        "긴 문자열 20만자": json.dumps({**CARD, "사업명": "가" * 200000, "기본.사업지주소": "나" * 200000}, ensure_ascii=False),
        "깊은 중첩": "[" * 2000 + "]" * 2000,
        "스크립트 주입": json.dumps({**CARD, "사업명": "<script>alert(1)</script>", "기본.사업지주소": ""}, ensure_ascii=False),
        "알 수 없는 키": json.dumps({**CARD, "답": {**CARD["답"], "엉뚱.키": ["x"]}}, ensure_ascii=False),
        "선택지 밖 값": json.dumps({**CARD, "답": {**CARD["답"], "공사.구분": "우주"}}, ensure_ascii=False),
    }
    for k, body in bad.items():
        s, b, _ = req(base, "/api/check", "POST", body, timeout=240)
        ok = (s is not None and s < 600) and alive(base)
        if s is None and k.startswith("긴 문자열"):
            ok = alive(base); extra0 = " (연결 끊김 — 서버 생존은 확인)"
        extra = ""
        if k == "스크립트 주입" and s == 200:
            try:
                hh = json.loads(b.decode("utf8")).get("html", "")
                ok = ok and "<script>alert(1)</script>" not in hh; extra = " (HTML 이스케이프 확인)"
            except Exception: pass
        rec(f"나쁜 입력: {k}", ok, f"status={s}{extra}")
        if s is not None and s >= 500: rec(f"  └ 5xx 대신 친절한 오류여야 함: {k}", False, b[:80].decode("utf8", "ignore"))
    # 6b 간단 입력(S7 방향 수정)
    simple = {"주소": "서울특별시 중구 세종대로 110", "무엇": "사무실", "예산_억원": 80}
    s, b, _ = req(base, "/api/check", "POST", json.dumps(simple, ensure_ascii=False))
    try: rs_ = json.loads(b.decode("utf8"))
    except Exception: rs_ = {}
    rec("간단 입력 /api/check 정상", s == 200 and bool(rs_.get("추정")), f"status={s}")
    rec("간단 입력 응답에 키 없음", not leaks(b))
    rec("추정값 표시(결과 HTML에 '추정')", "추정" in rs_.get("html", ""))
    sb = {"예산 글자": {**simple, "예산_억원": "많이"}, "예산 음수": {**simple, "예산_억원": -3}, "예산 거대": {**simple, "예산_억원": 1e30},
          "예산 없음": {k: v for k, v in simple.items() if k != "예산_억원"}, "무엇 모르는 값": {**simple, "무엇": "우주선"},
          "주소 없음": {"무엇": "사무실", "예산_억원": 5}, "주소 긴 문자열": {**simple, "주소": "가" * 5000},
          "연면적 글자": {**simple, "연면적_m2": "넓다"}, "층수 음수": {**simple, "층수": -2}, "무엇 스크립트": {**simple, "무엇": "<script>alert(1)</script>"}}
    for k, body in sb.items():
        s, b, _ = req(base, "/api/check", "POST", json.dumps(body, ensure_ascii=False), timeout=240)
        ok = (s is not None and s < 500) and alive(base)
        if k == "무엇 스크립트" and s == 200:
            ok = ok and "<script>alert(1)</script>" not in b.decode("utf8", "ignore").replace("\\u003c", "<")
        rec(f"간단 입력 나쁜 값: {k}", ok, f"status={s}")
    s, b, _ = req(base, "/api/check", "POST", "{}", ctype="text/plain")
    rec("잘못된 Content-Type", s is not None and alive(base), f"status={s}")
    for m in ("GET", "PUT", "DELETE"):
        s, b, _ = req(base, "/api/check", m, None if m == "GET" else "{}")
        rec(f"/api/check {m} 처리", s is not None and s != 200 and alive(base), f"status={s}")
    # 6c 추진법령 선택(S14) — 선택에 따라 ＊의제 표시가 바뀜 (정답: 도로법 제29조①·국토계획법 제92조①)
    road = json.loads((ROOT / "tests/screening/cases/s12/inputs/R1.json").read_text(encoding="utf8"))
    base_card = {"사업명": "도로(S14)", "기본.사업지주소": "", "답": road["답"], "_옵션": {"조회": False, "행위제한": False}}
    squash = lambda t: re.sub(r"\s+", "", re.sub(r"걸린 초[^\n]*", "", t))
    mds = {}
    for pick in ("", "도로-도로구역", "도로-도시계획시설", "없는-후보", 12345, "가" * 200):
        s, b, _ = req(base, "/api/check", "POST", json.dumps({**base_card, "선택추진법령": pick}, ensure_ascii=False), timeout=240)
        try: rr = json.loads(b.decode("utf8"))
        except Exception: rr = {}
        rec(f"/api/check 선택추진법령={str(pick)[:12]!r} 정상 응답", s == 200 and "md" in rr and alive(base) and not leaks(b), f"status={s}")
        mds[str(pick)] = rr.get("md", "")
    rec("선택 도로구역 → md 에 '＊의제 가능(도로구역 결정 시'", "＊의제 가능(도로구역 결정 시" in mds["도로-도로구역"])
    rec("선택 도시계획시설 → md 에 '＊의제 가능(도시·군계획시설사업 실시계획 인가 시'", "＊의제 가능(도시·군계획시설사업 실시계획 인가 시" in mds["도로-도시계획시설"])
    rec("선택에 따라 결과가 달라짐", mds["도로-도로구역"] != mds["도로-도시계획시설"] and "도로구역 결정 시" not in mds["도로-도시계획시설"])
    rec("없는 후보·숫자 선택은 선택 없음과 같은 결과", all(squash(mds[k]) == squash(mds[""]) for k in ("없는-후보", "12345")))
    s, ajs, _ = req(base, "/app.js")
    rec("화면 스크립트에 후보 선택 버튼 처리", s == 200 and b"button.pick" in ajs and "선택추진법령".encode("utf8") in ajs, f"status={s}")
    # 6d S15a — 5번째 칸(비용산출근거)·무인도서 입력 (정답: 공공 원문 laws/무인도서의보전및관리에관한법률 제10~16조)
    s, fb, _ = req(base, "/api/form")
    try: fm = json.loads(fb.decode("utf8"))
    except Exception: fm = {}
    keys = [x.get("키") for x in fm.get("항목", [])]
    rec("/api/form 에 입지.무인도서 칸(예·아니오·모름)", "입지.무인도서" in keys and
        next(x for x in fm["항목"] if x.get("키") == "입지.무인도서").get("선택지") == ["예", "아니오", "모름"])
    port = {"공사.구분": "토목", "공사.시설": ["항만·어항·마리나 시설(부두·방파제 등)", "매립·간척"],
            "공사.행위": ["매립·간척", "준설", "공유수면 점용·사용", "공작물 설치(옹벽·교량·탑·울타리 등)"],
            "공사.사업방식": "민간 자체사업", "시행자.구분": "민간", "규모.공사비_억원": 500, "입지.공유수면": "예"}
    res = {}
    for v in ("예", "아니오", "모름", 12345, "가" * 200, None):
        ans = {**port, "입지.무인도서": v} if v is not None else dict(port)
        card = {"사업명": "항만(S15a)", "기본.사업지주소": "", "답": ans, "_옵션": {"조회": False, "행위제한": False}}
        s, b, _ = req(base, "/api/check", "POST", json.dumps(card, ensure_ascii=False), timeout=240)
        try: rr = json.loads(b.decode("utf8"))
        except Exception: rr = {}
        rec(f"/api/check 입지.무인도서={str(v)[:6]!r} 정상 응답", s == 200 and "md" in rr and alive(base) and not leaks(b), f"status={s}")
        res[str(v)] = rr
    isl = lambda k: "무인도서" in res[k].get("md", "")
    rec("무인도서 예 → 결과에 무인도서법 항목", isl("예"))
    rec("무인도서 아니오 → 무인도서법 항목 없음", not isl("아니오"))
    rec("무인도서 모름·미입력 → 추가 확인으로 남음(빠짐 0)", isl("모름") and isl("None"))
    # 참고: 선택지 밖 값(숫자·200자)은 다른 예·아니오 칸(입지.공유수면 등)과 같이 '일치 없음'으로 처리됨 — 화면은 선택지만 보내므로 실패 아님
    md = res["예"].get("md", ""); html = res["예"].get("html", "")
    rec("md 표에 5번째 칸 머리 '비용산출근거'", "비용산출근거" in md and re.search(r"\|\s*비용산출근거\s*\|", md) is not None)
    rec("html 표에도 '비용산출근거' 칸", "비용산출근거" in html)
    rec("비용산출근거 값(지적측량수수료 고시)이 결과에 표시", "지적측량수수료" in md)
    # S15a-2: 표시 방식(※ 한 글자 + 설명 1회), 무인도서 미입력·모름은 한 줄 / 예는 4건
    note = "표준품셈(산업통상부 소관) 계열은 고시 번호 확인 필요"
    rec("설명 '%s'는 md 에 1회" % note[:12], md.count(note) == 1, f"{md.count(note)}회")
    rec("설명은 html 에도 1회", re.sub(r"<[^>]+>", "", html).count(note) == 1, f"{re.sub(r'<[^>]+>', '', html).count(note)}회")
    rec("비용산출근거 칸에는 '확인 필요' 문구가 반복되지 않음(※ 만)", not any("확인 필요" in re.split(r"(?<!\\)\|", l.strip()[1:-1])[-1]
        for l in md.splitlines() if l.startswith("|") and len(re.split(r"(?<!\\)\|", l.strip()[1:-1])) == 5))
    for k in ("모름", "None"):
        m = res[k].get("md", "")
        rec(f"무인도서 {k!r} → 한 줄 묶음('무인도서에서 시행하면')만, 4건 펼침 없음", "무인도서에서 시행하면" in m and "절대보전무인도서 행위금지" not in m)
    rec("무인도서 '예' → 4건 펼침·한 줄 없음", all(x in md for x in ("관리유형 확인", "절대보전무인도서 행위금지", "개발가능무인도서 개발사업계획 승인")) and "무인도서에서 시행하면" not in md)
    rows, intab = [], False
    for l in md.splitlines():
        if l.startswith("|") and "해야 할 것" in l: intab = True; rows.append(l); continue
        if not l.startswith("|"): intab = False
        elif intab and not re.match(r"^\|[\s:\-|]+$", l): rows.append(l)
    rec("'해야 할 것' 표 행이 모두 5칸(빈 칸 포함)", len(rows) > 50 and all(len(re.split(r"(?<!\\)\|", l.strip()[1:-1])) == 5 for l in rows), f"행 {len(rows)}")
    # 6e S15b 절차도 — 정답: 항만법 제9조(비관리청 허가, 국가·지자체는 해당 없음)·도로법 제25조·제29조 원문, 화면 계약(project-s15b)
    def chk(ans, pick=None, name="절차", loc=None, extra=None):
        card = {"사업명": name, "기본.사업지주소": "", "답": ans, "_옵션": {"조회": False, "행위제한": False}}
        if loc: card["입지"] = loc
        if pick is not None: card["선택추진법령"] = pick
        if extra: card.update(extra)
        s, b, _ = req(base, "/api/check", "POST", json.dumps(card, ensure_ascii=False), timeout=240)
        try: rr = json.loads(b.decode("utf8"))
        except Exception: rr = {}
        return s, b, rr
    base_port = {"공사.구분": "토목", "공사.시설": ["항만·어항·마리나 시설(부두·방파제 등)", "매립·간척"], "공사.행위": ["매립·간척", "준설", "공유수면 점용·사용", "공작물 설치(옹벽·교량·탑·울타리 등)"],
                 "시행자.구분": "민간", "규모.공사비_억원": 500, "입지.공유수면": "예", "입지.무인도서": "아니오"}
    sec = lambda h: h[h.find("class=proc"):h.find("</section>", h.find("class=proc"))] if "class=proc" in h else ""
    proc_priv = {**base_port, "공사.사업방식": "민간 자체사업"}
    proc_gov = {**base_port, "공사.사업방식": "국가 재정사업", "시행자.구분": "공공(국가·지자체·공공기관)"}
    s, b, rp = chk(proc_priv, "항만-실시계획", "항만 민간")
    h, m = rp.get("html", ""), rp.get("md", "")
    rec("절차도: 항만×민간, 항만-실시계획 선택 → 비관리청 절차 표시", s == 200 and "법정 절차도" in h and "비관리청 항만개발사업" in h and "법정 절차도 — 비관리청" in m)
    S = sec(h)
    rec("절차도 HTML: 3칸 흐름(class=flow·step·pl·pm·pr)·단계 사이 화살표", all(x in S for x in ("class=flow", "class=step", "class=pl", "class=pm", "class=pr", "class=arrow")))
    nstep = S.count("class=step")
    rec("절차도 단계 수(비관리청 16단계)", nstep == 16, f"{nstep}")
    jo = re.findall(r'<a class="jo" href="[^"]+" data-law="([^"]*)" data-jo="(제\d+조[^"]*)"', S)
    rec("절차도 왼쪽 칸 조문 링크가 조문 팝업(a.jo, data-law·data-jo)", len(jo) >= 15 and all(l and j for l, j in jo), f"{len(jo)}개")
    rec("절차도 조문 링크 data-law 가 laws/ 법령 이름", all(re.fullmatch(r"[가-힣ㆍ·\s]+", l) for l, _ in jo))
    # 앵커 연결: 절차도 → 결과 / 결과 → 절차도
    ids = re.findall(r'\bid="([^"]+)"', h)
    rec("HTML id 중복 없음", len(ids) == len(set(ids)), f"중복 {len(ids) - len(set(ids))}")
    hrefs = re.findall(r'href="#([^"]+)"', h)
    rec("#앵커 링크 대상이 모두 존재(절차도↔결과 양방향)", hrefs and all(x in ids for x in hrefs), f"끊긴 {[x for x in hrefs if x not in ids][:3]}")
    rec("단계→결과 링크 '인허가 결과 N건 ↓'와 결과→절차도 '절차도 N단계 ↑' 둘 다 있음", "인허가 결과" in S and "절차도" in h[h.find("</section>"):] and "단계 ↑" in h)
    # 노출 금지
    banned = ("구문서대비", "초안(ideacheck", "ideacheck", "스키마", "추진법령_후보", "적용조건", "절차-항만", "curated/screening", "procedures", ".json", "상태\":\"초안")
    leak = [x for x in banned if x in b.decode("utf8", "ignore")]
    rec("절차도: 구문서대비·상태·출처·스키마·후보 id·파일명 비노출(응답 전체)", not leak, str(leak))
    rec("절차도: 내부 키 문자열이 md 에도 없음", not any(x in m for x in ("구문서대비", "추진법령_후보", "적용조건", "proc0-", "절차-")))
    # 사업방식 적용조건
    s, b, rg = chk(proc_gov, "항만-실시계획", "항만 국가")
    rec("절차도: 항만×국가 재정사업이면 비관리청 절차가 나오지 않음(법 제9조는 비관리청 허가)", s == 200 and "비관리청 항만개발사업" not in rg.get("html", "") + rg.get("md", ""))
    farm = {"공사.구분": "토목", "공사.시설": ["산업단지·공장·물류단지"], "공사.세부유형": ["농공단지"], "공사.행위": ["형질변경(땅 깎기·메우기·부지조성)"], "공사.사업방식": "국가 재정사업",
            "시행자.구분": "공공(국가·지자체·공공기관)", "규모.부지면적_m2": 300000, "입지.무인도서": "아니오"}
    s, b, rn = chk(farm, "산단-농공", "농공 선택")
    rec("절차 없는 후보(산단-농공)를 골라도 절차도 섹션이 숨겨지고 정상 응답", s == 200 and "법정 절차도" not in rn.get("html", "") + rn.get("md", ""))
    s, b, rn = chk({**farm, "공사.세부유형": ["일반산업단지"]}, "산단-일반", "일반산단 선택")
    rec("절차 있는 후보(산단-일반)를 고르면 산업단지 절차도 표시", s == 200 and "법정 절차도" in rn.get("html", "") and "산업단지(지정" in rn.get("md", ""))
    # 선택/제안 전환
    road = {"공사.구분": "토목", "공사.시설": ["도로"], "공사.세부유형": ["일반국도"], "공사.행위": ["형질변경(땅 깎기·메우기·부지조성)"], "공사.사업방식": "국가 재정사업", "시행자.구분": "공공(국가·지자체·공공기관)", "규모.공사비_억원": 300, "입지.무인도서": "아니오"}
    s, b, r0 = chk(road, None, "도로 제안")
    s, b, r1 = chk(road, "도로-도로구역", "도로 선택")
    h0, h1 = r0.get("html", ""), r1.get("html", "")
    rec("절차도: 미선택이면 '제안 기준' 표시", "제안 기준" in sec(h0) and "법정 절차도" in h0 and "(제안 기준)" in r0.get("md", "") or "제안 기준" in r0.get("md", ""))
    rec("절차도: 추진법령을 고르면 '제안 기준' 표시가 사라지고 같은 절차(선택)", "법정 절차도" in h1 and "제안 기준" not in sec(h1) and "도로구역" in sec(h1))
    # 입력 오염
    xs = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    for pick in (xs, 12345, "가" * 200, ["도로-도로구역"], {"a": 1}):
        s, b, rr = chk(road, pick, "오염 선택")
        hh = rr.get("html", "") + rr.get("html_page", "")
        rec(f"절차도: 선택추진법령 오염값 {str(pick)[:12]!r} → 정상 응답·스크립트 비실행", s == 200 and alive(base) and "<script>alert(1)" not in hh and "onerror=alert(2)" not in hh and not leaks(b))
    s, b, rx = chk(road, "도로-도로구역", xs)
    hh = rx.get("html", "") + rx.get("html_page", "")
    rec("절차도: 사업명에 스크립트 문구 → HTML 에서 이스케이프", s == 200 and "<script>alert(1)" not in hh and "<img src=x" not in hh)
    # 응답 JSON(스크린 CLI): 절차도 JSON 구조·비노출
    d = Path(tempfile.mkdtemp())
    (d / "c.json").write_text(json.dumps({"id": "c", "이름": "c", "주소": "", "답": road, "자동조회": {"입지.공유수면": "아니오"}, "선택추진법령": "도로-도로구역"}, ensure_ascii=False), encoding="utf8")
    subprocess.run([sys.executable, "-X", "utf8", "-I", str(ROOT / "scripts/screen.py"), str(d / "c.json"), "--out", str(d), "--format", "json"], cwd=ROOT, capture_output=True, timeout=300)
    try: jj = json.loads((d / "c.screen.json").read_text(encoding="utf8"))
    except Exception: jj = {}
    pr0 = (jj.get("절차도") or [{}])[0]
    rec("결과 JSON 절차도[]: 명칭·기준·단계(순·근거·주체·기한·앵커)", bool(pr0) and {"명칭", "기준", "단계", "연계"} <= set(pr0) and all({"순", "단계명", "단계", "근거", "주체", "기한", "앵커"} <= set(x) for x in pr0.get("단계", [])))
    txt = json.dumps(jj.get("절차도"), ensure_ascii=False)
    rec("결과 JSON 절차도에 구문서대비·상태·출처·스키마·내부 id 없음", not any(x in txt for x in ("구문서대비", "\"상태\"", "\"출처\"", "스키마", "추진법령_후보", "절차-도로")))
    # 7 경로 이탈
    for p in ("/../.env", "/%2e%2e/.env", "/..%2f.env", "/web/../.env", "/..\\.env", "/scripts/serve.py", "/.env", "/docs/PLAN.md", "/curated/screening/input-form.json"):
        s, b, _ = req(base, p)
        txt = b.decode("utf8", "ignore")
        ok = (s != 200) and not leaks(b) and "_api=" not in txt
        rec(f"경로 이탈/비공개 파일 거부 {p}", ok, f"status={s}")
    # 8 /api/article (S12): 정상 조회와 경로 조작·입력 검증
    def art(law, jo, method="GET"):
        return req(base, "/api/article?" + urllib.parse.urlencode({"law": law, "jo": jo}), method)
    for law, jo in (("도로법", "제25조"), ("산업집적활성화 및 공장설립에 관한 법률", "제13조의2")):
        s, b, h = art(law, jo)
        try: a = json.loads(b.decode("utf8"))
        except Exception: a = {}
        rec(f"/api/article 정상 {law} {jo}", s == 200 and a.get("법령") == law and a.get("조") == jo and len(a.get("본문", "")) > 50
            and str(a.get("url", "")).startswith("https://www.law.go.kr/법령/"), f"status={s}")
        rec(f"/api/article 응답에 키·로컬 경로 없음 {jo}", not leaks(b) and str(ROOT).encode() not in b and b"Users" not in b)
        rec("/api/article JSON 형식·CORS 미허용", "json" in h.get("Content-Type", "") and "Access-Control-Allow-Origin" not in h, h.get("Content-Type", ""))
    def one(law, jo):
        s_, b_, _ = art(law, jo)
        try: return s_, json.loads(b_.decode("utf8"))
        except Exception: return s_, {}
    s, a = one("매장유산 보호 및 조사에 관한 법률", "제8조")
    rec("/api/article 삭제 표시", s == 200 and a.get("삭제") is True, f"status={s}")
    base_day = json.loads((ROOT / "curated/screening/law-status.json").read_text(encoding="utf8"))["기준일"]
    s, a = one("산림자원의 조성 및 관리에 관한 법률", "제9조")   # 현행에는 있고 삭제는 개정 예정
    n = a.get("개정예정") or {}
    rec("/api/article 현행 본문 + 개정 예정(삭제)", s == 200 and a.get("삭제") is False and n.get("본문", "").startswith("삭제") and n.get("시행일", "") > base_day, f"status={s} {n.get('시행일')}")
    s, a = one("하천법", "제46조")
    n = a.get("개정예정") or {}
    rec("/api/article 개정 예정 본문이 현행과 다름", s == 200 and n.get("본문") and n["본문"] != a.get("본문") and n.get("시행일", "") > base_day, f"status={s} {n.get('시행일')}")
    s, a = one("도로법", "제25조")
    rec("/api/article 바뀌지 않는 조는 개정예정 없음", s == 200 and a.get("개정예정") is None and "경고" not in a, f"status={s}")
    badq = [("../.env", "제1조"), ("..\\..\\.env", "제1조"), ("../../docs/PLAN", "제1조"), ("C:\\Windows\\win.ini", "제1조"), ("/etc/passwd", "제1조"),
            ("도로법/../../.env", "제1조"), ("도로법\x00", "제25조"), ("없는법", "제1조"), ("도로법", "../../.env"), ("도로법", "제25조\n제1조"),
            ("도로법", ".*"), ("도로법", "제(.*)조"), ("도로법", "제99999조"), ("도로법", "제9999조"), ("도로법", ""), ("", "제1조"),
            ("가" * 5000, "제1조"), ("도로법", "제1조" * 2000), ("<script>alert(1)</script>", "제1조")]
    for law, jo in badq:
        s, b, _ = art(law, jo)
        rec(f"/api/article 거부 law={law[:20]!r} jo={jo[:14]!r}", s is not None and 400 <= s < 500 and not leaks(b) and b"_api=" not in b
            and b"<script>" not in b and alive(base), f"status={s}")
    for q in ("/api/article", "/api/article?law=%2e%2e%2f%2e%2e%2f.env&jo=%EC%A0%9C1%EC%A1%B0", "/api/article?law=%ff%fe&jo=%00", "/api/article/../.env"):
        s, b, _ = req(base, q)
        rec(f"/api/article 거부 {q[:50]}", s is not None and 400 <= s < 500 and not leaks(b) and alive(base), f"status={s}")
    for m in ("POST", "PUT", "DELETE"):
        s, _, _ = art("도로법", "제25조", m)
        rec(f"/api/article {m} 거부", s is not None and s >= 400 and alive(base), f"status={s}")
    r_ = urllib.request.Request(base + "/api/article?" + urllib.parse.urlencode({"law": "도로법", "jo": "제25조"}), headers={"Host": "evil.example"})
    try:
        with urllib.request.urlopen(r_, timeout=30) as x: s = x.status
    except urllib.error.HTTPError as e: s = e.code
    rec("/api/article 다른 Host 헤더 거부", s == 403, f"status={s}")
    rec("시험 후 서버 생존", alive(base))

if __name__ == "__main__":
    sys.exit(main())
