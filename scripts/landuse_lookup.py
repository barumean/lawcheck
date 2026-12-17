#!/usr/bin/env python3
"""사업지 주소 → 입지 자동 조회 (S3). 표준 라이브러리만.

흐름  : 주소 --(VWorld 지오코더 2.0)--> 좌표 --(VWorld 2D 데이터: 연속지적도)--> 필지(PNU, 지번·지목)
        --(VWorld NED: 토지이용계획 속성)--> 지역·지구명 --(curated/screening/zone-map.json)--> 입지.* 값
인증키: 환경변수 VWORLD_KEY 로만 받는다(파일·로그·출력에 쓰지 않는다). 인증키 발급 때 도메인을 등록했다면 VWORLD_DOMAIN 도 설정한다.
        키가 없으면 '조회 불가'로 동작: 자동조회 대상 입지 키를 전부 모름으로 돌려준다(스크리닝은 관련 법을 검토 필요로 남김).
사용  : python -X utf8 scripts/landuse_lookup.py --address "세종특별자치시 도움6로 11" [--address ...] [--out result.json] [--strict]
        python -X utf8 scripts/landuse_lookup.py --card input.json [--out merged.json]   # 카드의 기본.사업지주소(줄바꿈 구분)를 읽어 입지 자동값을 채움
        python -X utf8 scripts/landuse_lookup.py --selftest                              # 네트워크·키 없이 매핑 시험(가정 응답)
출력  : {"상태", "주소들", "소재지", "입지":{키: 값}, "근거":{키: [..]}, "미조회":[..], "주의":[..]}
        값 형식은 input-form.json 유형을 따른다: 예아니오 → "예|아니오|모름", 복수 → 선택지 배열, 선택1 → 문자열(필지가 여럿이고 값이 다르면 배열)
주의  : 지오코더·데이터 API 응답은 저장·재배포가 약관상 제한될 수 있다(VWorld 지오코더 문서: 실시간 사용, 별도 저장장치·DB 저장 금지). 이 스크립트는 결과를 캐시하지 않는다.
"""
import argparse, json, os, re, sys, time, urllib.parse, urllib.request, urllib.error
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZM_PATH = os.path.join(ROOT, "curated", "screening", "zone-map.json")
FORM_PATH = os.path.join(ROOT, "curated", "screening", "input-form.json")
HOST = "https://api.vworld.kr"
DK = "모름"
NONE = "해당 없음"
TIMEOUT = 15
CALLS = []   # (이름, 걸린 초) — 호출 수·시간 기록용. URL·키는 담지 않는다


# ───────────── 설정·유틸 ─────────────
def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)

def redact(s, key):
    return s.replace(key, "***") if key else s

def http_json(url, params, key):
    """GET → JSON. 오류 메시지에서 인증키를 가린다."""
    q = urllib.parse.urlencode(params)
    req = urllib.request.Request(url + "?" + q, headers={"User-Agent": "lawcheck-screening/0.1"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            body = r.read()
        CALLS.append((url.rsplit("/", 1)[-1], round(time.time() - t0, 2)))
        return json.loads(body.decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}")
    except Exception as e:  # 네트워크·JSON 오류
        raise RuntimeError(type(e).__name__)

def walk(o):
    """중첩 JSON의 모든 dict를 순회."""
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


# ───────────── .env (표준 라이브러리로 직접 파싱; 값은 어디에도 출력·기록하지 않는다) ─────────────
ENV_PATH = os.path.join(ROOT, ".env")
SECRET_VARS = ("info_arLandUseInfoService_api", "JUSO_KEY", "VWORLD_KEY", "VWORLD_DOMAIN")

# 사용자가 정한 변수 이름(오타 포함)을 표준 이름으로. 파일의 이름은 바꾸지 않는다.
ENV_ALIAS = {"vwolrd_api": "VWORLD_KEY", "vworld_api": "VWORLD_KEY", "vworld_key": "VWORLD_KEY", "juso_api": "JUSO_KEY", "juso_key": "JUSO_KEY"}

def load_env(path=ENV_PATH):
    """저장소 루트 .env를 읽어 os.environ에 넣는다. 이미 설정된 환경변수가 우선. 읽은 변수 이름 목록만 돌려준다(값 아님)."""
    got = []
    if not os.path.exists(path):
        return got
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            k = ENV_ALIAS.get(k.lower(), k)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            if k and v and k not in os.environ:
                os.environ[k] = v
                got.append(k)
    return got

def decode_body(b, header_charset=None):
    """응답 바이트 → 문자열. XML 선언·헤더의 인코딩 우선, 없으면 UTF-8 시도 후 CP949(EUC-KR 확장)."""
    cands = []
    m = re.match(rb'\s*<\?xml[^>]*encoding=["\']([\w-]+)["\']', b)
    if m: cands.append(m.group(1).decode("ascii"))
    if header_charset: cands.append(header_charset)
    cands += ["utf-8", "cp949"]
    for enc in cands:
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", "replace")

def http_text(url, params, key=None):
    """GET → 문자열(인코딩 자동). 오류 메시지에서 키를 가린다. params의 값은 이미 quote된 것이 아니라 원문 값."""
    q = "&".join(f"{k}={urllib.parse.quote(str(v), safe='')}" for k, v in params.items())
    req = urllib.request.Request(url + "?" + q, headers={"User-Agent": "lawcheck-screening/0.1"})
    t0 = time.time()
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                body = decode_body(r.read(), r.headers.get_content_charset())
            CALLS.append((url.rsplit("/", 1)[-1], round(time.time() - t0, 2)))
            return body
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:   # 호출 한도: 잠시 쉬고 재시도
                time.sleep(1.0 * (attempt + 1)); continue
            raise RuntimeError(f"HTTP {e.code}")
        except Exception as e:
            raise RuntimeError(type(e).__name__)

def service_key(raw):
    """data.go.kr 키: .env 값은 인코딩된 키 → unquote 후 호출 때 quote(safe='')로 다시 인코딩한다(README 확인 사항)."""
    return urllib.parse.unquote(raw or "")


# ───────────── API 호출 (HTTP는 http 인자로 바꿀 수 있음: 시험용) ─────────────
def geocode(addr, key, domain, http=http_json):
    """주소 → {x,y,시도,시군구,정제주소}. 도로명 먼저, 안 되면 지번. (VWorld 지오코더 API 2.0 getCoord — 공식 문서 확인됨)"""
    last = None
    for typ in ("ROAD", "PARCEL"):
        p = {"service": "address", "request": "getcoord", "version": "2.0", "crs": "epsg:4326", "address": addr,
             "refine": "true", "simple": "false", "format": "json", "type": typ, "key": key}
        if domain: p["domain"] = domain
        js = http(HOST + "/req/address", p, key)
        resp = js.get("response", js)
        st = resp.get("status")
        if st == "OK":
            pt = (resp.get("result") or {}).get("point") or {}
            st_ = (resp.get("refined") or {}).get("structure") or {}
            return {"x": pt.get("x"), "y": pt.get("y"), "시도": st_.get("level1"), "시군구": " ".join(x for x in (st_.get("level2"),) if x),
                    "정제주소": (resp.get("refined") or {}).get("text"), "유형": typ}
        last = st or ((resp.get("error") or {}).get("code"))
    raise RuntimeError(f"지오코딩 실패({last})")

def find_parcels(x, y, key, domain, http=http_json):
    """좌표 → 필지 목록 [{pnu, jibun, addr}]. (VWorld 2D 데이터 API: 연속지적도 LP_PA_CBND_BUBUN — 서비스ID만 공식 문서 확인, 요청·응답 형식은 미확인)"""
    p = {"service": "data", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN", "key": key, "format": "json", "size": "10",
         "geomFilter": f"POINT({x} {y})", "crs": "EPSG:4326"}
    if domain: p["domain"] = domain
    js = http(HOST + "/req/data", p, key)
    out = []
    for d in walk(js):
        pr = d.get("properties") if isinstance(d.get("properties"), dict) else None
        if pr and pr.get("pnu"):
            out.append({"pnu": str(pr["pnu"]), "jibun": pr.get("jibun") or "", "addr": pr.get("addr") or ""})
    if not out:
        raise RuntimeError("필지 없음(연속지적도 응답에 pnu가 없음)")
    return out

def parcel_by_pnu(pnu, key, domain, http=http_json):
    """PNU → 지번(지목 한 글자 포함). 연속지적도 attrFilter 사용(2026-12-16 실제 응답 확인: properties.jibun='31대')."""
    p = {"service": "data", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN", "key": key, "format": "json", "size": "1",
         "attrFilter": f"pnu:=:{pnu}", "geometry": "false", "crs": "EPSG:4326"}
    if domain: p["domain"] = domain
    js = http(HOST + "/req/data", p, key)
    for d in walk(js):
        pr = d.get("properties") if isinstance(d.get("properties"), dict) else None
        if pr and pr.get("pnu"):
            return {"pnu": str(pr["pnu"]), "jibun": pr.get("jibun") or "", "addr": pr.get("addr") or ""}
    raise RuntimeError("필지 없음(PNU 조회)")

def land_use(pnu, key, domain, http=http_json):
    """PNU → 토지이용계획 레코드 [{name, 저촉}]. (VWorld NED getLandUseAttr — 요청·응답 형식 공식 문서 미확인, 방어적으로 파싱)"""
    p = {"key": key, "pnu": pnu, "format": "json", "numOfRows": "200", "pageNo": "1"}
    if domain: p["domain"] = domain
    js = http(HOST + "/ned/data/getLandUseAttr", p, key)
    out = []
    for d in walk(js):
        nm = d.get("prposAreaDstrcCodeNm") or d.get("prposAreaDstrcNm")
        if nm:
            out.append({"name": str(nm), "저촉": d.get("cnflcAtNm") or d.get("cnflcAt") or "", "code": str(d.get("prposAreaDstrcCode") or "")})
    return out


def ownership(pnu, key, domain, http=http_json):
    """PNU → 소유구분명 목록. (VWorld NED 토지소유정보 — 요청·응답 형식 공식 문서 미확인, 가정. 실패해도 조회 전체는 계속)"""
    p = {"key": key, "pnu": pnu, "format": "json", "numOfRows": "50", "pageNo": "1"}
    if domain: p["domain"] = domain
    js = http(HOST + "/ned/data/getPossessionAttr", p, key)
    out = []
    for d in walk(js):
        for f in ("posesnSeCodeNm", "posesnSeNm", "ownerSeNm"):
            if d.get(f): out.append(str(d[f]))
    return out


def resolve_juso(addr, juso_key, http=http_json):
    """주소 → 필지. 도로명주소 개발자센터 검색 API(addrLinkApi). PNU = 행정구역코드(admCd 10자리) + 산여부(대지 1·산 2) + 본번 4자리 + 부번 4자리.
    (응답 필드명 admCd·mtYn·lnbrMnnm·lnbrSlno·siNm·sggNm 은 공식 문서를 읽지 못해 알려진 형태를 가정 — 실제 응답으로 보정 필요)"""
    js = http("https://business.juso.go.kr/addrlink/addrLinkApi.do",
              {"confmKey": juso_key, "currentPage": "1", "countPerPage": "5", "keyword": addr, "resultType": "json"}, juso_key)
    r = js.get("results", js)
    ec = (r.get("common") or {}).get("errorCode")
    if ec not in (None, "0"):
        raise RuntimeError(f"도로명주소 오류코드 {ec}")
    rows = r.get("juso") or []
    if not rows:
        raise RuntimeError("도로명주소 검색 결과 없음")
    j = rows[0]
    adm = str(j.get("admCd", ""))
    if len(adm) != 10:
        raise RuntimeError("도로명주소 응답에 admCd(10자리) 없음")
    mt = "2" if str(j.get("mtYn", "0")) == "1" else "1"
    pnu = adm + mt + str(j.get("lnbrMnnm", "0")).zfill(4) + str(j.get("lnbrSlno", "0")).zfill(4)
    return {"pnu": pnu, "admCd": adm, "areaCd": adm[:5], "시도": j.get("siNm"), "시군구": j.get("sggNm") or "",
            "정제주소": j.get("roadAddr") or j.get("jibunAddr"), "jibun": ""}

def eum_landuse(pnu, key, http=http_text):
    """data.go.kr 토지이용계획정보(WMS/WFS/속성정보) 어댑터 자리 — 명세가 도착하면 여기에 구현. 지금은 사용 불가."""
    raise RuntimeError("data.go.kr 토지이용계획정보 명세 미도착(어댑터 미구현)")

def parse_act_xml(xml_text):
    """토지이용규제 행위제한정보 응답 XML → 구조화. 태그 위치가 명세 예시와 조금 달라도 읽도록 느슨하게 파싱."""
    root = ET.fromstring(xml_text)
    def t(e, tag):
        x = e.find(tag)
        return (x.text or "").strip() if x is not None and x.text else ""
    code = t(root, ".//resultCode"); msg = t(root, ".//resultMsg")
    out = {"결과코드": code, "결과메시지": msg, "총건수": t(root, ".//totalCount"), "지역지구": []}
    # 조건 설명은 <items> 안에서 item과 같은 층의 <QnodeCond>(RNUM → QNODE_DESC)로 온다(2026-12-16 실제 응답 확인)
    qdesc = {}
    for qc in root.iter("QnodeCond"):
        rn = t(qc, "RNUM"); ds = t(qc, "QNODE_DESC")
        if rn and ds: qdesc.setdefault(rn, []).append(ds)
    for it in root.iter("item"):
        z = {"이름": t(it, "UNAME"), "코드": t(it, "UCODE"), "행위": []}
        for a in it.findall("actRegList"):
            rnum = [c.text.strip() for c in a.iter("RNUM") if c.text and c.text.strip()]
            conds = [d for c in a.iter("QNODE_DESC") if c.text and c.text.strip() for d in [c.text.strip()]]
            for rn in rnum:
                conds += qdesc.get(rn, [])
            uses = []
            for l in a.findall("luInfoList"):
                uses.append({"이름": t(l, "NODE_DESC"), "법령": [x for x in (t(l, "LU_REF_LAW_NM1"), t(l, "LU_REF_LAW_NM2"), t(l, "LU_REF_LAW_NM3")) if x],
                             "정의": re.sub(r"\s+", " ", t(l, "DEF_REF"))})
            row = {"행위": t(a, "ACT_NM"), "가능여부": t(a, "REG_NM"), "조건번호": rnum, "조건": conds, "용도": uses}
            if not row["행위"] and uses and uses[0]["이름"] == "검색결과 없음":
                row = {"행위": "", "가능여부": "", "조건번호": [], "조건": [], "용도": [], "비고": "이 지역·지구에는 해당 행위명 규정이 없음(검색결과 없음) — 행위명 확인"}
            z["행위"].append(row)
        out["지역지구"].append(z)
    return out

ACT_URL = "https://apis.data.go.kr/1613000/arLandUseInfoService/DTarLandUseInfo"
LUN_URL = "https://apis.data.go.kr/1613000/arLandUseInfoService/DTsearchLunCd"

def act_restrictions(area_cd, ucodes, land_use, raw_key=None, http=http_text):
    """행위제한정보(토지이음): 시군구코드 + 지역지구코드(들) + 토지이용행위명 → 가능여부·조건·근거 법령.
    raw_key 는 .env 값(인코딩된 키) 그대로. 키가 없으면 None 대신 예외."""
    k = raw_key if raw_key is not None else os.environ.get("info_arLandUseInfoService_api", "")
    if not k:
        raise RuntimeError("info_arLandUseInfoService_api 없음")
    ucodes = [ucodes] if isinstance(ucodes, str) else list(ucodes)
    txt = http(ACT_URL, {"serviceKey": service_key(k), "areaCd": area_cd, "ucodeList": ",".join(ucodes), "landUseNm": land_use}, k)
    try:
        r = parse_act_xml(txt)
    except ET.ParseError:
        raise RuntimeError("행위제한 응답이 XML이 아님")
    r.update({"시군구코드": area_cd, "토지이용행위": land_use})
    return r

def search_land_use_code(name, raw_key=None, http=http_text):
    """토지이용행위명 조회(DTsearchLunCd): 행위명 → [{LUN_NM, LUN_CD}]"""
    k = raw_key if raw_key is not None else os.environ.get("info_arLandUseInfoService_api", "")
    if not k:
        raise RuntimeError("info_arLandUseInfoService_api 없음")
    txt = http(LUN_URL, {"serviceKey": service_key(k), "pageNum": "1", "numOfRows": "20", "landUseNm": name}, k)
    root = ET.fromstring(txt)
    return [{"LUN_NM": (i.findtext("LUN_NM") or "").strip(), "LUN_CD": (i.findtext("LUN_CD") or "").strip()} for i in root.iter("item")]

def ucode_table():
    p = os.path.join(ROOT, "curated", "screening", "ucode-table.json")
    return load_json(p)["코드"] if os.path.exists(p) else {}

def ucodes_for_names(names, table=None):
    """토지이용계획에서 나온 지역지구 이름 → 표준 지역지구코드(이름이 코드표와 정확히 같은 것만)"""
    table = table or ucode_table()
    inv = {}
    for c, n in table.items(): inv.setdefault(n.strip(), []).append(c)
    out = {}
    for n in names:
        if n.strip() in inv: out[n] = inv[n.strip()][0]
    return out

# 건축물 용도(양식 선택지) → 토지이용행위명 후보. 행위명은 DTsearchLunCd(토지이용행위 조회)에 나오는 이름과 정확히 같아야 한다(2026-12-16 확인).
# 공동주택·근린생활시설처럼 지역지구별로 세분 행위명(아파트·연립주택·제1종 근린생활시설 등)으로만 규정된 곳이 있어 후보를 모두 조회한다.
USE_TO_ACT = {"단독주택": ["단독주택"], "공동주택": ["공동주택", "아파트", "연립주택", "다세대주택"],
              "근린생활시설": ["제1종 근린생활시설", "제2종 근린생활시설", "휴게음식점", "일반음식점"], "업무시설": ["업무시설", "오피스텔", "사무소", "금융업소"],
              "판매시설": ["판매시설", "상점"], "숙박시설": ["숙박시설", "관광호텔"], "교육연구시설": ["교육연구시설"], "의료시설": ["의료시설", "병원", "종합병원"],
              "공장": ["공장"], "창고": ["창고", "창고시설"], "위락·문화·집회·종교시설": ["위락시설", "문화 및 집회시설", "종교시설"], "운수·자동차 관련 시설": ["운수시설"]}
# 주의: 이 API의 행위명은 건축법 시행령 별표의 세부 용도 단위다. 대분류(업무시설 등)로는 규정이 안 나오는 지역지구가 많아 대표 세부 용도를 함께 조회한다(확인된 이름만).

def restrictions_for(res, uses, raw_key=None, http=http_text, workers=1):
    """lookup() 결과 + 건축물 용도 → 지역지구×용도 행위제한. **토지이용계획이 준 지역지구코드(prposAreaDstrcCode)를 우선** 쓰고,
    코드가 없는 이름만 코드표(ucode-table.json)로 바꾼다. 한 번의 호출에 코드 여러 개(ucodeList)를 넣어 호출 수를 줄인다(2026-12-16 실측: 쉼표 구분 동작).
    동시 호출은 HTTP 429가 나서 순차(workers=1), 429는 재시도한다."""
    out = []
    for ad in res.get("주소들", []):
        area = ad.get("시군구코드"); names = ad.get("지역지구") or []
        if not area or not names:
            continue
        pairs = [tuple(x) for x in (ad.get("지역지구_코드목록") or [])]
        have = {n for n, _ in pairs}
        for n, c in ucodes_for_names([n for n in names if n not in have]).items():
            pairs.append((n, c))
        pairs = sorted(set(pairs))
        if not pairs:
            out.append({"주소": ad["입력"], "상태": "지역지구코드 없음(토지이용계획 응답에 코드가 없고 코드표에도 없음)", "이름": names}); continue
        name_of = {c: n for n, c in pairs}; codes = sorted(name_of)
        for u in uses:
            acts = USE_TO_ACT.get(u)
            if not acts:
                out.append({"주소": ad["입력"], "용도": u, "상태": "행위명 대응 없음(기타·모름) — 토지이음에서 직접 확인"}); continue
            for an in acts:
                found = set()
                for k in range(0, len(codes), 8):      # 한 호출에 코드 8개까지
                    chunk = codes[k:k + 8]
                    try:
                        r = act_restrictions(area, chunk, an, raw_key, http)
                    except RuntimeError as e:
                        for c in chunk:
                            out.append({"주소": ad["입력"], "지역지구": name_of[c], "코드": c, "용도": u, "행위명": an, "상태": f"실패: {e}"})
                        continue
                    for z in r["지역지구"]:
                        rows = [a for a in z["행위"] if a["행위"]]
                        if rows:
                            found.add(z["코드"])
                            out.append({"주소": ad["입력"], "지역지구": name_of.get(z["코드"], z["이름"]), "코드": z["코드"], "용도": u, "행위명": an,
                                        "결과": [{"행위": a["행위"], "가능여부": a["가능여부"], "조건": a["조건"], "근거": [l for x in a["용도"] for l in x["법령"]]} for a in rows]})
            for c in codes:
                if not any(o.get("코드") == c and o.get("용도") == u and o.get("주소") == ad["입력"] and o.get("결과") for o in out) and \
                   not any(o.get("코드") == c and o.get("용도") == u and o.get("주소") == ad["입력"] and o.get("상태") for o in out):
                    out.append({"주소": ad["입력"], "지역지구": name_of[c], "코드": c, "용도": u, "상태": "이 지역·지구에 이 용도의 행위제한 규정이 조회되지 않음 — 토지이음에서 확인"})
    return out

# 수도권정비계획법 제2조제1호·시행령 제2조(수도권 = 서울·인천·경기), 시행령 별표 1(과밀억제권역; 2026-12-16 원문 확인)
GWAMIL_CITIES = ("의정부", "구리", "하남", "고양", "수원", "성남", "안양", "부천", "광명", "과천", "의왕", "군포")
GWAMIL_PARTIAL = ("남양주", "시흥")          # 일부 동·지역만 해당 → 모름
INCHEON_NOT = ("강화", "옹진")               # 별표 1 과밀억제권역에서 제외

SIDO_OPTIONS = ("서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주")

def derive_region(sido, sigungu):
    """시·도(선택지 표기: 서울·인천·경기… 또는 목록에 없는 새 이름)와 시·군·구 → 파생 키.
    새 이름(예: 행정구역 개편)이면: 파생.특별시_광역시·파생.도 = 모름, 파생.수도권 = 이름에 서울·인천·경기가 있으면 예 아니면 아니오(master 결정, S6)."""
    if not sido:
        return {"파생.수도권": DK, "파생.과밀억제권역": DK}
    sg = (sigungu or "").strip()
    known = sido in SIDO_OPTIONS
    extra = {}
    if not known:   # '기타(새 행정구역)' 선택 또는 새 이름
        extra = {"파생.특별시_광역시": DK, "파생.도": DK}
        cap = "예" if sido != "기타(새 행정구역)" and any(x in sido for x in ("서울", "인천", "경기")) else ("모름" if sido == "기타(새 행정구역)" else "아니오")
        gm = "아니오" if cap == "아니오" else DK
        return {"파생.수도권": cap, "파생.과밀억제권역": gm, **extra}
    cap = "예" if sido in ("서울", "인천", "경기") else "아니오"
    if cap == "아니오": gm = "아니오"
    elif sido == "서울": gm = "예"
    elif not sg: gm = DK
    elif sido == "인천": gm = "아니오" if sg.startswith(INCHEON_NOT) else DK   # 서구·연수구 등은 일부 동만 해당 → 모름
    elif sg.startswith(GWAMIL_PARTIAL): gm = DK
    elif sg.startswith(GWAMIL_CITIES): gm = "예"
    else: gm = "아니오"
    return {"파생.수도권": cap, "파생.과밀억제권역": gm}


# ───────────── 매핑 (네트워크 없이 시험 가능) ─────────────
class Mapper:
    def __init__(self, zm=None, form=None):
        self.zm = zm or load_json(ZM_PATH)
        form = form or load_json(FORM_PATH)
        self.spec = {f["키"]: f for f in form["항목"]}
        self.rules = [(z["키"], z["값"], [re.compile(p) for p in z["패턴"]]) for z in self.zm["지역지구"]]
        self.auto_keys = sorted({z["키"] for z in self.zm["지역지구"]} | {k for c in self.zm["지목"].values() for k in c if k.startswith("입지.")}
                                | set(self.zm["부재_아니오"]) | set(self.zm["부재_해당없음"]) | set(self.zm["부재_모름"]))

    def classify(self, name):
        """토지이용계획 지역지구 이름 → '매핑' | '정보' | '미매핑'(우리 키에 없음)"""
        if any(p.search(name) for _, _, pats in self.rules for p in pats): return "매핑", None
        for x in self.zm.get("정보성", []):
            if any(re.search(p, name) for p in x["패턴"]): return "정보", x
        return "미매핑", None

    def kind(self, k):
        return (self.spec.get(k) or {}).get("유형", "예아니오")

    def parcel(self, records, jibun="", pnu="", strict=False):
        """한 필지의 조회 결과 → {키: 값}, {키: [근거]}"""
        found = {}; why = {}
        ok_flags = set(self.zm.get("해당_저촉여부", []))
        for r in records:
            fl = r.get("저촉") or ""
            if fl and ok_flags and fl not in ok_flags:   # '제외' 등은 해당 아님
                continue
            for k, v, pats in self.rules:
                if any(p.search(r["name"]) for p in pats):
                    found.setdefault(k, set()).add(v)
                    why.setdefault(k, []).append(r["name"] + (f"({fl})" if fl else ""))
        # 지목 (연속지적도 지번 끝 글자)
        m = re.search(r"([가-힣])\s*$", jibun or "")
        jm = self.zm["지목"].get(m.group(1)) if m else None
        if jm:
            for k, v in jm.items():
                if k.startswith("입지.") and k not in found:
                    found.setdefault(k, set()).add(v)
                    why.setdefault(k, []).append(f"지목 {m.group(1)}({jm['지목']})")
        if len(pnu) >= 11 and pnu[10] == "2" and "입지.산지" not in found:   # PNU 대지구분 2 = 산
            found["입지.산지"] = {"예"}; why.setdefault("입지.산지", []).append("산 지번(PNU 대지구분 2)")
        res = {}
        for k in self.auto_keys:
            kd = self.kind(k)
            if k in found:
                vals = found[k]
                if kd in ("복수",):
                    res[k] = sorted(vals)
                elif kd == "선택1":
                    res[k] = sorted(vals)[0] if len(vals) == 1 else sorted(vals)
                else:   # 예아니오: 예 > 모름 > 아니오
                    res[k] = "예" if "예" in vals else (DK if DK in vals else "아니오")
            else:
                if strict or k in self.zm["부재_모름"]:
                    res[k] = [DK] if kd == "복수" else DK
                elif k in self.zm["부재_아니오"]:
                    res[k] = "아니오"; why.setdefault(k, []).append("조회 결과에 없음(미고시 지역지구는 안 나올 수 있음)")
                elif k in self.zm["부재_해당없음"]:
                    res[k] = [NONE] if kd == "복수" else NONE; why.setdefault(k, []).append("조회 결과에 없음")
                else:
                    res[k] = [DK] if kd == "복수" else DK
            if k in found and why.get(k) is None: why[k] = []
        return res, why

    def merge(self, parts):
        """필지별 결과 합치기: 예 > 모름 > 아니오, 복수는 합집합(모름 있으면 유지)"""
        out = {}; why = {}
        for res, w in parts:
            for k, v in res.items():
                kd = self.kind(k)
                if k not in out: out[k] = v
                else:
                    a = out[k]
                    if kd == "예아니오":
                        rank = {"예": 2, DK: 1, "아니오": 0}
                        out[k] = a if rank[a] >= rank[v] else v
                    else:
                        la = a if isinstance(a, list) else [a]; lb = v if isinstance(v, list) else [v]
                        u = []
                        for e in la + lb:
                            if e not in u: u.append(e)
                        if len(u) > 1 and NONE in u: u.remove(NONE)
                        out[k] = u if (kd == "복수" or len(u) > 1) else u[0]
            for k, v in w.items():
                why.setdefault(k, [])
                for e in v:
                    if e not in why[k]: why[k].append(e)
        return out, why

    def unavailable(self):
        """조회 불가 시: 자동조회 키 전부 모름"""
        return {k: ([DK] if self.kind(k) == "복수" else DK) for k in self.auto_keys}


def sido_option(zm, name):
    return zm["시도"].get(name or "", None)


# ───────────── 실행 ─────────────
def lookup(addresses, key=None, domain=None, strict=False, http=http_json, mapper=None, juso_key=None, providers=None):
    """주소 → 입지. 공급자 선택: 주소→필지는 도로명주소(JUSO_KEY) 우선·VWorld 대안, 필지→지역지구는 data.go.kr 토지이용계획정보(어댑터 자리) 우선·VWorld 대안.
    providers={"주소":"juso|vworld|auto","지역지구":"eum|vworld|auto"} 또는 환경변수 ADDR_PROVIDER·LANDUSE_PROVIDER."""
    mp = mapper or Mapper()
    key = key if key is not None else os.environ.get("VWORLD_KEY", "")
    domain = domain if domain is not None else os.environ.get("VWORLD_DOMAIN", "")
    juso_key = juso_key if juso_key is not None else os.environ.get("JUSO_KEY", "")
    pv = providers or {}
    ap = pv.get("주소") or os.environ.get("ADDR_PROVIDER", "auto")
    lp = pv.get("지역지구") or os.environ.get("LANDUSE_PROVIDER", "auto")
    use_juso = bool(juso_key) and ap in ("auto", "juso")
    use_vw_addr = bool(key) and ap in ("auto", "vworld") and not use_juso
    use_eum = lp in ("auto", "eum")
    use_vw_land = bool(key) and lp in ("auto", "vworld")
    res = {"상태": "", "주소들": [], "소재지": {}, "입지": {}, "근거": {}, "미조회": [], "주의": [], "공급자": {}}
    notes = res["주의"]
    adrs = [a.strip() for a in addresses if a and a.strip()]
    if not adrs:
        res["상태"] = "조회 불가(주소 없음)"; res["입지"] = mp.unavailable()
        notes.append("주소가 없어 입지를 모름으로 처리했다.")
    elif not (use_juso or use_vw_addr):
        res["상태"] = "조회 불가(인증키 없음)"; res["입지"] = mp.unavailable(); res["주소들"] = [{"입력": a, "상태": "조회 안 함"} for a in adrs]
        notes.append("주소 조회용 키(JUSO_KEY 또는 VWORLD_KEY)가 없어 조회하지 않았다. 입지 자동조회 키는 모두 모름이며 관련 법은 검토 필요로 남는다.")
    else:
        res["공급자"]["주소"] = "도로명주소(JUSO)" if use_juso else "VWorld 지오코더"
        parts = []; okc = 0; land_ok = False
        for a in adrs:
            info = {"입력": a}
            try:
                if use_juso:
                    g = resolve_juso(a, juso_key, http)
                    info.update({"정제주소": g["정제주소"], "pnu": g["pnu"], "시군구코드": g["areaCd"]})
                    p = {"pnu": g["pnu"], "jibun": g["jibun"]}
                    if key:   # 도로명주소는 지목을 주지 않아 연속지적도에서 지번(지목 포함)을 보충
                        try: p = parcel_by_pnu(g["pnu"], key, domain, http)
                        except RuntimeError: pass
                    sido_name, sgg = g["시도"], g["시군구"]
                else:
                    g = geocode(a, key, domain, http)
                    info.update({"정제주소": g["정제주소"], "좌표": [g["x"], g["y"]]})
                    sido_name, sgg = g["시도"], g["시군구"]
                    p = find_parcels(g["x"], g["y"], key, domain, http)[0]   # 좌표가 가리키는 첫 필지(여러 필지는 주소를 줄마다)
                    info.update({"pnu": p["pnu"], "시군구코드": p["pnu"][:5] if len(p["pnu"]) >= 5 else None})
                sido = sido_option(mp.zm, sido_name)
                if not res["소재지"] and (sido or sido_name):
                    # 목록에 없는 새 이름(행정구역 개편 등)은 이름을 그대로 기록한다. 특별시·광역시/도 파생은 모름(derive_region), 수도권은 이름으로 판단
                    res["소재지"] = {"기본.소재지_시도": sido or sido_name, "기본.소재지_시군구": sgg}
                if not sido and sido_name:
                    notes.append(f"{a}: 시·도 이름 '{sido_name}'은(는) 양식 선택지에 없는 새 행정구역 — 그대로 기록하고 파생.특별시_광역시·파생.도는 모름(검토 필요)으로 둔다")
                info["지번"] = p["jibun"]
                # 필지 → 지역·지구
                recs = None
                if use_eum:
                    try:
                        recs = eum_landuse(p["pnu"], os.environ.get("info_arLandUseInfoService_api", ""))
                        res["공급자"]["지역지구"] = "data.go.kr 토지이용계획정보"
                    except RuntimeError as e:
                        if lp == "eum": notes.append(f"{a}: {e}")
                if recs is None and use_vw_land:
                    recs = land_use(p["pnu"], key, domain, http)
                    res["공급자"]["지역지구"] = "VWorld NED 토지이용계획"
                if recs is None:
                    info["상태"] = "주소 조회됨, 지역·지구 조회 공급자 없음"
                    notes.append(f"{a}: 필지(PNU)까지만 조회됨 — 지역·지구 조회 공급자(data.go.kr 토지이용계획정보 명세 또는 VWORLD_KEY)가 없어 입지는 모름 처리")
                    parts.append((mp.unavailable(), {})); res["주소들"].append(info); continue
                land_ok = True
                info["지역지구"] = [r["name"] for r in recs]
                info["지역지구_코드"] = {r["name"]: r["code"] for r in recs if r.get("code")}
                info["지역지구_코드목록"] = sorted({(r["name"], r["code"]) for r in recs if r.get("code")})
                for r in recs:
                    cl, x = mp.classify(r["name"])
                    if cl == "미매핑":
                        res.setdefault("미매핑_지역지구", []).append({"주소": a, "이름": r["name"], "코드": r.get("code", ""), "저촉여부": r.get("저촉", "")})
                    elif cl == "정보" and x["설명"] not in [i["설명"] for i in res.setdefault("정보성_지역지구", [])]:
                        res["정보성_지역지구"].append({"이름": r["name"], "설명": x["설명"], "근거": x["근거"]})
                if not recs: notes.append(f"{a}: 토지이용계획 레코드가 비어 있음 — 지목 외 입지는 모름 또는 조회결과 없음 처리")
                pr = mp.parcel(recs, p["jibun"], p["pnu"], strict)
                ow = []
                if key:
                    try: ow = ownership(p["pnu"], key, domain, http)
                    except RuntimeError: ow = []
                if ow:
                    pub = any(x in o for o in ow for x in mp.zm["소유구분"]["국공유_패턴"])
                    pr[0]["입지.국공유지"] = "예" if pub else "아니오"; pr[1]["입지.국공유지"] = ["소유구분: " + ", ".join(ow)]
                    info["소유구분"] = ow
                else:
                    pr[0]["입지.국공유지"] = DK; pr[1]["입지.국공유지"] = ["소유구분 조회 안 됨 — 토지대장 소유자란 확인"]
                parts.append(pr)
                info["상태"] = "조회됨"; okc += 1
            except RuntimeError as e:
                info["상태"] = f"실패: {redact(redact(str(e), key), juso_key)}"
                notes.append(f"{a}: {info['상태']}")
            res["주소들"].append(info)
        if parts:
            res["입지"], res["근거"] = mp.merge(parts)
            if okc < len(adrs):   # 일부 주소 실패 → 보수적으로 실패 필지는 모름 합치기
                res["입지"], _ = mp.merge([(res["입지"], {}), (mp.unavailable(), {})])
            res["상태"] = ("조회됨" if okc == len(adrs) else f"일부 조회됨({okc}/{len(adrs)})") if land_ok else "주소만 조회됨(입지는 모름)"
        else:
            res["입지"] = mp.unavailable(); res["상태"] = "조회 실패"
    dr = derive_region(res["소재지"].get("기본.소재지_시도"), res["소재지"].get("기본.소재지_시군구")) if res["소재지"] else derive_region(None, None)
    for k, v in dr.items():
        if res["입지"].get(k) != "예":   # 토지이용계획에 '과밀억제권역'이 직접 나오면 그 값(예)을 우선
            res["입지"][k] = v
    if "입지.국공유지" not in res["입지"]: res["입지"]["입지.국공유지"] = DK
    res["미조회"] = [{"키": z["키"], "이유": z["이유"], "확인처": z["확인처"]} for z in mp.zm["조회불가"]]
    notes.append("자동 조회 값은 참고용이다. 토지이용계획확인서(토지이음)와 대조해 확인할 것. 조회 결과에 없는 지역·지구를 '아니오'로 본 키가 있다(부재 해석은 zone-map.json).")
    return res

def merge_into_card(card, res):
    """카드에 자동값 채우기: 사용자가 이미 적은 입지 값은 그대로 둔다."""
    card = dict(card)
    for k, v in res["입지"].items():
        if k not in card or card[k] in (None, "", [], DK):
            card[k] = v
    for k, v in res["소재지"].items():
        card.setdefault(k, v)
    sd = card.get("기본.소재지_시도"); sd = sd[0] if isinstance(sd, list) and sd else sd
    if sd:   # 주소 조회가 없어도 카드의 시·도·시군구로 계산
        for k, v in derive_region(sd, card.get("기본.소재지_시군구")).items():
            if k not in card or card[k] in (None, "", [], DK): card[k] = v
    card["입지자동조회"] = {"상태": res["상태"], "근거": res["근거"], "주의": res["주의"], "공급자": res.get("공급자", {}), "미매핑_지역지구": res.get("미매핑_지역지구", []), "정보성_지역지구": res.get("정보성_지역지구", []), "호출": res.get("호출", {}), "지역지구": [ad.get("지역지구") for ad in res.get("주소들", [])]}
    if res.get("행위제한") is not None: card["행위제한"] = res["행위제한"]
    return card


# ───────────── 자체 시험(네트워크·키 없이; 응답은 공식 예시가 아니라 가정 응답) ─────────────
def _fake_http(url, params, key):
    if "addrLinkApi" in url:
        return {"results": {"common": {"errorCode": "0", "errorMessage": "정상", "totalCount": "1"},
                            "juso": [{"admCd": "3611010100", "mtYn": "0", "lnbrMnnm": "12", "lnbrSlno": "3", "siNm": "세종특별자치시", "sggNm": "", "roadAddr": "가정 주소"}]}}
    if url.endswith("/req/address"):
        if params["type"] == "ROAD":
            return {"response": {"service": {"name": "address"}, "status": "OK", "input": {"type": "ROAD", "address": params["address"]},
                                 "refined": {"text": params["address"], "structure": {"level1": "세종특별자치시", "level2": ""}},
                                 "result": {"crs": "EPSG:4326", "point": {"x": "127.0", "y": "36.5"}}}}
        return {"response": {"status": "NOT_FOUND"}}
    if url.endswith("/req/data"):
        jb = "산 12-3임" if "임야시험" in str(params.get("_t", "")) else "100-1대"
        return {"response": {"status": "OK", "result": {"featureCollection": {"features": [{"properties": {"pnu": "3611012500101000001", "jibun": jb, "addr": "가정"}}]}}}}
    if "getLandUseAttr" in url:
        return {"landUses": {"field": [
            {"prposAreaDstrcCodeNm": "일반상업지역", "cnflcAtNm": "포함"}, {"prposAreaDstrcCodeNm": "지구단위계획구역", "cnflcAtNm": "포함"},
            {"prposAreaDstrcCodeNm": "방화지구", "cnflcAtNm": "포함"}, {"prposAreaDstrcCodeNm": "상대보호구역(교육환경 보호에 관한 법률)", "cnflcAtNm": "포함"},
            {"prposAreaDstrcCodeNm": "소로3류(폭 8m~10m)", "cnflcAtNm": "접함"}, {"prposAreaDstrcCodeNm": "가축사육제한구역", "cnflcAtNm": "포함"}]}}
    if "getPossessionAttr" in url:
        return {"possessions": {"field": [{"posesnSeCodeNm": "국유지"}]}}
    raise RuntimeError("fake")

def selftest():
    mp = Mapper()
    bad = 0
    def check(c, msg):
        nonlocal bad
        print(("OK   " if c else "FAIL ") + msg); bad += (not c)
    r = lookup(["세종특별자치시 도움6로 11"], key="TESTKEY", domain="", http=_fake_http, mapper=mp, juso_key="", providers={"주소": "vworld", "지역지구": "vworld"})
    ip = r["입지"]
    check(r["상태"] == "조회됨", "조회됨 상태")
    check(ip["입지.용도지역"] == ["도시지역(상업)"], f"용도지역 → {ip['입지.용도지역']}")
    check(ip["입지.용도지구"] == ["방화지구"], f"용도지구 → {ip['입지.용도지구']}")
    check(ip["입지.지구단위계획구역"] == "예", "지구단위계획구역 예")
    check(ip["입지.교육환경보호구역"] == "예", "교육환경보호구역(상대보호구역) 예")
    check(ip["입지.도시계획시설부지"] == "예", "도시계획시설(소로, 접함) 예 — 접함은 보수적으로 해당")
    check(ip["입지.개발제한구역"] == "아니오", "개발제한구역 부재 → 아니오")
    check(ip["입지.농지"] == "아니오" and ip["입지.산지"] == "아니오", "지목 대 → 농지·산지 아니오")
    check(ip["입지.용도구역"] == [NONE], "용도구역 부재 → 해당 없음")
    check(r["소재지"].get("기본.소재지_시도") == "세종", "소재지 시도 세종")
    check(ip["입지.국공유지"] == "예" and ip["파생.수도권"] == "아니오" and ip["파생.과밀억제권역"] == "아니오", "소유구분 국유지 → 예, 세종은 수도권 아님")
    dr = derive_region("경기", "수원시 팔달구"); check(dr["파생.과밀억제권역"] == "예" and dr["파생.수도권"] == "예", "경기 수원 → 과밀억제권역")
    check(derive_region("경기", "화성시")["파생.과밀억제권역"] == "아니오" and derive_region("경기", "시흥시")["파생.과밀억제권역"] == DK, "경기 화성 아니오 / 시흥(일부) 모름")
    check(derive_region("서울", "")["파생.과밀억제권역"] == "예" and derive_region("인천", "서구")["파생.과밀억제권역"] == DK, "서울 예 / 인천 서구(일부) 모름")
    check("env" not in json.dumps(r) and "TESTKEY" not in json.dumps(r, ensure_ascii=False), "결과에 키 문자열 없음")
    r2 = lookup(["세종특별자치시 도움6로 11"], key="", domain="", mapper=mp, juso_key="")
    check(r2["상태"].startswith("조회 불가") and r2["입지"]["입지.개발제한구역"] == DK and r2["입지"]["입지.용도지역"] == [DK], "키 없음 → 전부 모름")
    r3 = lookup([], key="X", mapper=mp, juso_key="")
    check(r3["상태"].startswith("조회 불가"), "주소 없음 → 조회 불가")
    # 지목 임 + 산 지번
    ps = mp.parcel([], "산 12-3임", "3611012500201200003")
    check(ps[0]["입지.산지"] == "예", "지목 임 → 산지 예")
    ps2 = mp.parcel([{"name": "농업진흥구역", "저촉": "포함"}, {"name": "임업용산지", "저촉": "포함"}], "5-1답")
    check(ps2[0]["입지.농업진흥지역"] == "농업진흥구역" and ps2[0]["입지.농지"] == "예" and ps2[0]["입지.보전산지"] == "임업용산지", "농업진흥구역·임업용산지 매핑")
    mg = mp.merge([ps, ps2])[0]
    check(mg["입지.산지"] == "예" and mg["입지.농지"] == "예", "여러 필지 병합: 예 우선")
    # 도로명주소 → PNU (가정 응답): 대지 1 + 본번 0012 + 부번 0003
    rj = lookup(["세종특별자치시 도움6로 11"], key="", domain="", mapper=mp, juso_key="JK", http=_fake_http)
    check(rj["주소들"][0].get("pnu") == "3611010100100120003" and rj["주소들"][0]["시군구코드"] == "36110", "JUSO → PNU 조립(admCd+산여부+본번+부번)")
    check(rj["상태"] == "주소만 조회됨(입지는 모름)" and rj["입지"]["입지.개발제한구역"] == DK and rj["소재지"].get("기본.소재지_시도") == "세종", "지역지구 공급자 없으면 입지 모름·소재지는 채움")
    check("JK" not in json.dumps(rj, ensure_ascii=False), "결과에 JUSO 키 없음")
    # 행위제한 XML 파싱(명세 PDF 예시 구조를 줄여 만든 합성 응답) + 인코딩
    xml = ('<?xml version="1.0" encoding="EUC-KR"?><response><header><resultCode>0</resultCode><resultMsg>OK</resultMsg></header><body><items><item>'
           '<UNAME>자연녹지지역</UNAME><UCODE>UQA430</UCODE><actRegList><ACT_NM>건축</ACT_NM><REG_NM>가능</REG_NM><QNODE_CONDS><RNUM>06006</RNUM></QNODE_CONDS>'
           '<luInfoList><NODE_DESC>다세대주택</NODE_DESC><LU_REF_LAW_NM1>건축법 시행령 별표 1 제2호다목</LU_REF_LAW_NM1><DEF_REF>가정 정의</DEF_REF></luInfoList></actRegList>'
           '</item><QnodeCond><QNODE_DESC>4층 이하의 건축물에 한한다</QNODE_DESC><RNUM>06006</RNUM></QnodeCond></items><totalCount>1</totalCount></body></response>')
    txt = decode_body(xml.encode("euc-kr"))
    ar = parse_act_xml(txt)
    check(txt == xml and ar["총건수"] == "1", "EUC-KR 응답 디코딩")
    z0 = ar["지역지구"][0]
    check(z0["코드"] == "UQA430" and z0["행위"][0]["가능여부"] == "가능" and z0["행위"][0]["조건번호"] == ["06006"] and z0["행위"][0]["용도"][0]["법령"] == ["건축법 시행령 별표 1 제2호다목"] and z0["행위"][0]["조건"] == ["4층 이하의 건축물에 한한다"], "행위제한 XML 파싱(조건 설명은 QnodeCond를 RNUM으로 연결)")
    check(service_key("a%2Bb%3D") == "a+b=", "서비스키 unquote")
    check(ucodes_for_names(["자연녹지지역", "없는지구"]) == {"자연녹지지역": "UQA430"}, "지역지구 이름 → 코드(코드표)")
    # 새 시·도 이름(S6): 그대로 기록, 특별시·광역시/도는 모름, 수도권은 이름으로
    d1 = derive_region("전남광주통합특별시", "신안군")
    check(d1 == {"파생.수도권": "아니오", "파생.과밀억제권역": "아니오", "파생.특별시_광역시": DK, "파생.도": DK}, "새 시·도 이름: 수도권 아니오·특별시광역시/도 모름")
    d2 = derive_region("서울경기통합시", "")
    check(d2["파생.수도권"] == "예" and d2["파생.과밀억제권역"] == DK and d2["파생.도"] == DK, "새 이름에 서울·경기가 있으면 수도권 예")
    check(derive_region("기타(새 행정구역)", "")["파생.수도권"] == DK, "'기타(새 행정구역)' 선택만으로는 수도권 모름")
    # 행위제한: 토지이용계획 코드 우선 + 한 호출에 여러 코드
    calls = []
    def fake_txt(url, params, key=None):
        calls.append(params["ucodeList"])
        return ('<response><header><resultCode>0</resultCode><resultMsg>OK</resultMsg></header><body><items>'
                '<item><UNAME>가정구역A</UNAME><UCODE>UQA430</UCODE><actRegList><ACT_NM>건축</ACT_NM><REG_NM>가능</REG_NM></actRegList></item>'
                '<item><UNAME>가정구역B</UNAME><UCODE>ZZZ999</UCODE><actRegList><luInfoList><NODE_DESC>검색결과 없음</NODE_DESC></luInfoList></actRegList></item>'
                '</items><totalCount>2</totalCount></body></response>')
    rr = restrictions_for({"주소들": [{"입력": "시험", "시군구코드": "11110", "지역지구": ["가정구역A", "가정구역B"],
                                     "지역지구_코드목록": [["가정구역A", "UQA430"], ["가정구역B", "ZZZ999"]]}]}, ["단독주택"], raw_key="K", http=fake_txt)
    check(calls == ["UQA430,ZZZ999"], "코드 2개를 한 호출에(코드는 토지이용계획 응답의 것, 코드표에 없는 ZZZ999도 사용)")
    check(any(o.get("코드") == "UQA430" and o.get("결과") for o in rr) and any(o.get("코드") == "ZZZ999" and o.get("상태") for o in rr), "규정 있는 코드/없는 코드 구분")
    print("자체 시험", "통과" if not bad else f"실패 {bad}건")
    return 1 if bad else 0

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--address", action="append", default=[])
    ap.add_argument("--card"); ap.add_argument("--out"); ap.add_argument("--strict", action="store_true", help="조회 결과에 없는 지역·지구도 모름으로 둔다")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--restrict", action="store_true", help="행위제한 API 직접 조회: --area 시군구코드 --ucode 지역지구코드 --use 행위명 (예: 11110 UQA430 주택)")
    ap.add_argument("--area"); ap.add_argument("--ucode"); ap.add_argument("--use")
    ap.add_argument("--with-restrictions", action="store_true", help="--card 모드에서 건축물 용도별 행위제한을 결과에 붙인다")
    a = ap.parse_args()
    load_env()
    if a.selftest: return selftest()
    if a.restrict:
        try:
            r = act_restrictions(a.area, a.ucode.split(","), a.use)
        except RuntimeError as e:
            print(json.dumps({"상태": f"실패: {e}"}, ensure_ascii=False)); return 1
        print(json.dumps(r, ensure_ascii=False, indent=1)); return 0
    card = None; adrs = list(a.address)
    if a.card:
        card = load_json(a.card)
        adrs += [s for s in re.split(r"[\n;]", str(card.get("기본.사업지주소", ""))) if s.strip()]
    t0 = time.time(); n0 = len(CALLS)
    r = lookup(adrs, strict=a.strict)
    n1 = len(CALLS)
    if a.with_restrictions and card is not None:
        us = card.get("답", card).get("공사.건축물용도") or []
        r["행위제한"] = restrictions_for(r, us if isinstance(us, list) else [us]) if us else []
    r["호출"] = {"주소·입지 조회 횟수": n1 - n0, "행위제한 조회 횟수": len(CALLS) - n1, "걸린 초(전체, 응답 대기 합이 아닌 실제 경과)": round(time.time() - t0, 2)}
    out = merge_into_card(card, r) if card is not None else r
    txt = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        open(a.out, "w", encoding="utf-8", newline="\n").write(txt)
        print(f"저장: {a.out} — 상태: {r['상태']}")
    else:
        print(txt)
    return 0

if __name__ == "__main__":
    sys.exit(main())
