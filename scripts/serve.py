#!/usr/bin/env python3
"""스크리닝 입력 화면 서버 — 내 PC(127.0.0.1)에서만 동작. 표준 라이브러리만 사용.

  python -X utf8 scripts/serve.py            # http://127.0.0.1:8765 를 브라우저로 연다
  python -X utf8 scripts/serve.py --port 9000 --no-browser

  GET  /             web/index.html (없으면 안내 페이지)
  GET  /<파일>       web/ 안의 정적 파일(app.js, style.css …)
  GET  /api/simple   간단 입력의 '무엇' 선택지(estimate.options(): id·라벨·설명·구분, 예산 해석 문구)
  GET  /api/article?law=<법령명>&jo=<제N조>   laws/ 원문의 조 전체 + 법제처 주소(법령명은 data/laws.json 목록만)
  GET  /api/form     input-form.json 중 입력방식=사용자 칸 → {"메타":…, "항목":[…]}
  POST /api/check    (선택 키 "선택추진법령": 후보 id — 결과의 ＊의제 표시가 그 추진법령 기준으로 바뀜)
                     카드 JSON → {"summary", "html", "html_page", "md", "추정", "notes", "상태"}
                     [기본] 간단 입력 {"주소","무엇을","예산_억원","더_알면":{"연면적_m2","층수","부지면적_m2"}} →
                            estimate.py 로 전체 카드 추정 → 입지 조회 → 스크리닝 (결과 맨 위에 '이렇게 추정했습니다')
                     [자세히] 아래 상세 카드
                     카드: card-template.json 형식({"사업명","기본.사업지주소","답":{…}}) 또는 키를 최상위에 평평하게.
                     선택 옵션: {"_옵션": {"조회": true, "행위제한": true}} (기본 둘 다 true)

보안: 127.0.0.1에만 바인딩. Host/Origin 검사(다른 사이트가 이 서버를 부르지 못하게), 본문 1MB 제한, 값 길이 제한.
인증키는 landuse_lookup.py 가 서버 프로세스 안에서만 읽고 이 서버는 읽지 않는다 — 화면·응답·로그·파일에 키를 쓰지 않는다.
결과는 저장소에 저장하지 않는다(브라우저에서 보고 사용자가 저장).
"""
import argparse
import json
import re
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import check  # noqa: E402
import screen  # noqa: E402

HOST = "127.0.0.1"
WEB = ROOT / "web"
FORM = ROOT / "curated" / "screening" / "input-form.json"
MAX_BODY = 1_000_000
MAX_STR = 2000          # 값 하나의 최대 글자 수
MAX_LIST = 60           # 복수 선택 최대 개수
LOCK = threading.Lock()  # 조회·행위제한은 순차로(429 방지)
MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8"}

GUIDE = """<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>스크리닝 서버</title>
<style>body{font-family:"Malgun Gothic",sans-serif;max-width:760px;margin:2em auto;padding:0 1em;line-height:1.6}code,pre{background:#f0f4f8;padding:.1em .3em;border-radius:4px}pre{padding:.6em;overflow:auto}</style></head>
<body><h1>스크리닝 서버가 실행 중입니다</h1>
<p>입력 화면(<code>web/index.html</code>)이 아직 없어 이 안내만 보입니다. 서버 자체는 동작합니다.</p>
<ul><li><a href="/api/form">/api/form</a> — 입력 양식(사용자 칸)</li><li><code>POST /api/check</code> — 카드 JSON을 보내면 결과(HTML·마크다운·요약)를 돌려줍니다</li></ul>
<p>명령줄에서 시험:</p>
<pre>curl -s -X POST http://127.0.0.1:%PORT%/api/check -H "Content-Type: application/json" ^
  -d "{\\"기본.사업지주소\\":\\"\\",\\"답\\":{\\"공사.구분\\":\\"건축\\",\\"공사.시설\\":[\\"건축물\\"]},\\"_옵션\\":{\\"조회\\":false}}"</pre>
<p>카드 양식은 <code>curated/screening/card-template.json</code>, 한 번에 실행하려면 <code>scripts/check.py</code>를 쓰세요.</p></body></html>"""


def form_payload():
    f = json.loads(FORM.read_text(encoding="utf-8"))
    items = []
    for i in f["항목"]:
        if i.get("입력방식") != "사용자":
            continue
        d = {k: (re.sub(r"\s*공공기관 청사 같은 공개 주소로 시험하세요\.?", "", v) if isinstance(v, str) else v) for k, v in i.items()}   # 시험용 안내 문구만 제거, 나머지는 그대로
        d.setdefault("형식", i.get("유형"))   # 별칭(유형=형식, 도움말=설명)
        if "도움말" in d:
            d.setdefault("설명", d["도움말"])
        if d["키"] == "공사.세부유형":   # 화면에서 고른 시설의 유형만 보이게
            m = json.loads((ROOT / "curated" / "screening" / "simple-map.json").read_text(encoding="utf-8"))
            d["선택지_시설"] = {x["값"]: x["시설"] for x in m.get("세부유형", [])}
        items.append(d)
    return {"메타": {k: f["메타"].get(k) for k in ("기준일", "버전", "사용자_칸_수", "설명")}, "항목": items}


def clean_card(obj, allowed):
    """카드 검증·정리. 문제가 있으면 (None, 메시지). 값 길이·타입을 제한하고 문자열 숫자는 숫자로."""
    if not isinstance(obj, dict):
        return None, "카드는 JSON 객체여야 함"
    opt = obj.get("_옵션") if isinstance(obj.get("_옵션"), dict) else {}
    ans_src = obj.get("답") if isinstance(obj.get("답"), dict) else {}
    flat = {k: v for k, v in obj.items() if "." in k and k != "기본.사업지주소"}
    msgs, ans = [], {}
    for k, v in {**flat, **ans_src}.items():
        if not isinstance(k, str) or len(k) > 60:
            continue
        if k not in allowed:
            msgs.append(f"알 수 없는 칸 '{k[:40]}' 무시")
            continue
        t = allowed[k]
        if isinstance(v, list):
            if len(v) > MAX_LIST:
                return None, f"'{k}' 선택 개수 초과"
            v = [str(x)[:MAX_STR] for x in v if isinstance(x, (str, int, float)) and not isinstance(x, bool)]
        elif isinstance(v, bool) or isinstance(v, (dict,)):
            msgs.append(f"'{k}' 형식 오류 — 비움")
            v = None
        elif isinstance(v, str):
            if len(v) > MAX_STR:
                return None, f"'{k}' 값이 너무 김({MAX_STR}자 이하)"
        if t == "숫자" and v not in (None, ""):
            n = screen.to_num(v if not isinstance(v, list) else (v[0] if v else None))
            if n is None or n < 0 or n > 1e12:
                msgs.append(f"'{k}' 숫자 아님 — 비움(모름 처리)")
                v = None
            else:
                v = n
        ans[k] = v
    addr = obj.get("기본.사업지주소", ans_src.get("기본.사업지주소", ""))
    if not isinstance(addr, str):
        addr = ""
    if len(addr) > MAX_STR:
        return None, "주소가 너무 김"
    name = obj.get("사업명", "")
    name = name[:200] if isinstance(name, str) else ""
    card = {"사업명": name, "기본.사업지주소": addr.strip(), "답": ans}
    return card, {"조회": bool(opt.get("조회", True)), "행위제한": bool(opt.get("행위제한", True)), "msgs": msgs}


def clean_simple(obj):
    """간단 입력 정리: 주소·무엇을·예산·더_알면(연면적·층수·부지면적)만 통과시키고 길이·형식을 제한."""
    if not isinstance(obj, dict):
        return None, "입력은 JSON 객체여야 함"
    opt = obj.get("_옵션") if isinstance(obj.get("_옵션"), dict) else {}
    msgs = []

    def text(v, n=MAX_STR):
        return v.strip()[:n] if isinstance(v, str) else ""

    def number(v, name):
        if v in (None, ""):
            return None
        n = screen.to_num(v)
        if n is None or n < 0 or n > 1e12:
            msgs.append(f"'{name}' 숫자 아님 — 비움(모름 처리)")
            return None
        return n

    what = obj.get("무엇", obj.get("무엇을"))
    if isinstance(what, list):
        what = [text(x, 100) for x in what[:10] if isinstance(x, str)]
    else:
        what = text(what, 100)
    more_src = obj.get("더_알면") if isinstance(obj.get("더_알면"), dict) else obj
    more = {}
    for k in ("연면적_m2", "층수", "부지면적_m2", "길이_m"):
        n = number(more_src.get(k), k)
        if n is not None:
            more[k] = n
    simple = {"사업명": text(obj.get("사업명"), 200), "주소": text(obj.get("주소", obj.get("기본.사업지주소"))),
              "무엇": what, "예산_억원": number(obj.get("예산_억원"), "예산_억원"), "더_알면": more}
    for k in ("시행자", "사업방식"):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            simple[k] = v.strip()[:40]
    sub = obj.get("세부유형")
    if isinstance(sub, list):
        sub = [text(x, 40) for x in sub[:MAX_LIST] if isinstance(x, str) and text(x, 40) not in ("", "모름")]
        if sub:
            simple["세부유형"] = sub
    for k in ("총사업비_억원", "국고_억원"):
        n = number(obj.get(k), k)
        if n is not None:
            simple[k] = n
    if not simple["무엇"]:
        return None, "'무엇을' 선택 필요"
    # 간단 입력은 행위제한(호출 12회 이상, 수십 초)을 기본 생략 — _옵션.행위제한=true 일 때만 조회
    return simple, {"조회": bool(opt.get("조회", True)), "행위제한": opt.get("행위제한") is True, "msgs": msgs}


def run_check(body):
    pick = body.get("선택추진법령") if isinstance(body, dict) else None   # 화면에서 고른 추진법령 후보 id(결과가 그 기준으로 다시 그려짐)
    pick = pick[:60] if isinstance(pick, str) else ""
    if isinstance(body, dict) and isinstance(body.get("간단"), dict):   # 화면(web/app.js)은 {"간단": {...}} 로 감싸 보낸다
        inner = dict(body["간단"])
        if isinstance(body.get("_옵션"), dict):
            inner.setdefault("_옵션", body["_옵션"])
        body = inner
    simple_mode = isinstance(body, dict) and check.is_simple(body)
    if simple_mode:
        simple, info = clean_simple(body)
        if simple is None:
            return None, info
        try:
            card = check.from_simple(simple)
        except check.SimpleUnavailable as e:
            return None, str(e)
        card = {**card, "선택추진법령": pick}
        with LOCK:
            r, notes = check.process(card, lookup=info["조회"], restrictions=info["행위제한"], log=lambda m: None)
        return pack(r, notes, info["msgs"]), None
    form = json.loads(FORM.read_text(encoding="utf-8"))
    allowed = {i["키"]: i.get("유형") for i in form["항목"] if i.get("입력방식") == "사용자"}
    allowed["시행자.구분"] = "선택1"   # 이전 화면·카드 호환
    card, info = clean_card(body, allowed)
    if card is None:
        return None, info
    card = {**card, "선택추진법령": pick}
    with LOCK:
        r, notes = check.process(card, lookup=info["조회"], restrictions=info["행위제한"], log=lambda m: None)
    return pack(r, notes, info["msgs"]), None


def pack(r, notes, msgs):
    S = r["요약"]
    A = r["자동조회"]
    summary = dict(S)
    summary.update({"입지상태": A["상태"], "입지모름_경고": A["입지모름_경고"], "입지_값있음": A["값있음"], "입지_모름": A["모름"],
                    "공사구분": r["공사구분"], "사업명": r["사업명"], "추정_있음": bool(r.get("추정"))})
    return {"summary": summary, "html": screen.render_html(r), "html_page": screen.render_html(r, standalone=True),
            "md": screen.render_md(r), "추정": r.get("추정", []),
            "notes": msgs + [n for n in notes if "조회 실패" in n or "미입력" in n or "주소 없음" in n], "상태": A["상태"]}


class Handler(BaseHTTPRequestHandler):
    server_version = "lawcheck"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):   # 요청 경로만, 본문·쿼리·키는 남기지 않는다
        sys.stderr.write("%s %s\n" % (self.command, urlparse(self.path).path))

    # -- 공통
    def _host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return h in (f"{HOST}:{port}", f"localhost:{port}")

    def _origin_ok(self):
        o = self.headers.get("Origin")
        if not o:
            return True
        port = self.server.server_address[1]
        return o.lower() in (f"http://{HOST}:{port}", f"http://localhost:{port}")

    def _send(self, code, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        elif isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _err(self, code, msg):
        self._send(code, {"오류": msg, "error": msg})

    # -- GET
    def do_GET(self):
        if not self._host_ok():
            return self._err(HTTPStatus.FORBIDDEN, "허용되지 않은 접속 주소. http://127.0.0.1 로 접속")
        path = unquote(urlparse(self.path).path)
        if path == "/api/form":
            try:
                return self._send(200, form_payload())
            except (OSError, ValueError, KeyError):
                return self._err(500, "입력 양식 읽기 실패(input-form.json)")
        if path == "/api/article":
            q = parse_qs(urlparse(self.path).query)
            law, jo = (q.get("law") or [""])[0], (q.get("jo") or [""])[0]
            a = screen.article(law, jo) if len(law) <= 100 and len(jo) <= 20 else None
            return self._send(200, a) if a else self._err(404, "원문에서 조문을 찾지 못함")
        if path == "/api/simple":
            try:
                import estimate
                out, m = estimate.options(), estimate.load_map()
                facility = {w["id"]: w["시설"] for w in m["무엇"]}
                for w in out["무엇"]:
                    w["시설"] = facility.get(w["id"], [])
                out["세부유형"] = m.get("세부유형", [])
                return self._send(200, out)
            except Exception as e:
                sys.stderr.write("simple 옵션 오류: %s\n" % type(e).__name__)
                return self._err(503, "간단 입력 선택지 읽기 실패(estimate.py·simple-map.json 확인)")
        if path in ("/", "/index.html"):
            f = WEB / "index.html"
            if f.is_file():
                return self._send(200, f.read_bytes(), MIME[".html"])
            return self._send(200, GUIDE.replace("%PORT%", str(self.server.server_address[1])), MIME[".html"])
        if path.startswith("/api/"):
            return self._err(404, "없는 경로")
        # 정적 파일: web/ 안에서만(상위 경로 이동 금지)
        rel = path.lstrip("/")
        f = (WEB / rel).resolve()
        try:
            f.relative_to(WEB.resolve())
        except ValueError:
            return self._err(404, "없는 파일")
        if f.is_file() and f.suffix.lower() in MIME:
            return self._send(200, f.read_bytes(), MIME[f.suffix.lower()])
        return self._err(404, "없는 파일")

    # -- POST
    def do_POST(self):
        if not self._host_ok() or not self._origin_ok():
            return self._err(HTTPStatus.FORBIDDEN, "허용되지 않은 요청")
        if urlparse(self.path).path != "/api/check":
            return self._err(404, "없는 경로")
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self._err(415, "Content-Type은 application/json 이어야 함")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return self._err(413, "요청이 너무 큼(1MB 이하)")
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return self._err(400, "JSON 형식 오류")
        try:
            res, err = run_check(body)
        except Exception as e:   # 서버가 죽지 않게 — 내용은 로그에 남기지 않고 형식만
            sys.stderr.write("check 처리 중 오류: %s\n" % type(e).__name__)
            return self._err(500, "처리 중 오류. 입력 확인 후 재시도")
        if res is None:
            return self._err(400, err if isinstance(err, str) else "입력 처리 실패")
        return self._send(200, res)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    try:
        srv = ThreadingHTTPServer((HOST, a.port), Handler)
    except OSError:
        print(f"포트 {a.port}를 쓸 수 없습니다. --port 로 다른 번호를 지정하세요.")
        return 1
    url = f"http://{HOST}:{a.port}"
    print(f"스크리닝 서버: {url}  (종료: Ctrl+C) — 이 PC에서만 접속됩니다.")
    if not WEB.joinpath("index.html").is_file():
        print("안내: web/index.html 이 아직 없어 안내 페이지를 보여 줍니다.")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
