#!/usr/bin/env python3
"""영향평가 대상·규모 기준 별표를 law.go.kr 원본 PDF에서 구조화한다.

입력: law.go.kr 별표 PDF (각 법령 .md frontmatter의 `PDF링크`와 같은 주소 체계, flDownload.do?flSeq=...)
출력: curated/thresholds/{id}.json  (기계용)  +  {id}.md (요약)  +  README.md(색인)

원칙
  - 원문에 없는 값은 만들지 않는다. 모든 노드는 PDF 원문 텍스트(`원문`)를 그대로 보관한다.
  - 수치 후보(`규모기준`)는 원문에서 정규식으로 뽑은 것이며, `표기`가 원문에 실재하는지 스크립트가 검사한다.
  - 완전성 검사: 노드·비고에 담긴 글자(공백 제외)가 PDF 본문 글자(머리글 제외)와 일치하는지 센다.
  - 협의 요청시기 칸은 좌표(y)로 대응시킨 것이라 `협의요청시기_정렬: 좌표추정`으로 표시한다.

사용법: python scripts/build_thresholds.py [--refresh]
  PDF는 .cache/byeolpyo/에 내려받아 재사용한다. (신뢰할 수 없는 파일이므로 저장소에 넣지 않는다)
"""
import hashlib
import json
import re
import sys
import urllib.request
from collections import Counter
from pathlib import Path

import fitz  # PyMuPDF

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache" / "byeolpyo"
OUT = ROOT / "curated" / "thresholds"
CHECK_DATE = "2026-12-16"
DL = "https://www.law.go.kr/LSW/flDownload.do?flSeq={}"

# 법령 현행 정보: lifelaw MCP get_law_status / search_documents(법령 별표서식)로 확인한 값 (CHECK_DATE 기준)
TABLES = [
    {
        "id": "env-eia-b2", "법령": "환경영향평가법 시행령", "별표": "별표 2",
        "flSeq": 168109415, "lifelaw_id": 18378047,
        "법령_현행": {"공포일자": "2026-08-18", "공포번호": "36586", "시행일자": "2026-09-18"},
        "cols": (128, 332), "용도": "전략환경영향평가 대상계획",
    },
    {
        "id": "env-eia-b3", "법령": "환경영향평가법 시행령", "별표": "별표 3",
        "flSeq": 168109741, "lifelaw_id": 18378051,
        "법령_현행": {"공포일자": "2026-08-18", "공포번호": "36586", "시행일자": "2026-09-18"},
        "cols": (120, 340), "용도": "환경영향평가 대상사업",
    },
    {
        "id": "env-eia-b4", "법령": "환경영향평가법 시행령", "별표": "별표 4",
        "flSeq": 168109795, "lifelaw_id": 18378053,
        "법령_현행": {"공포일자": "2026-08-18", "공포번호": "36586", "시행일자": "2026-09-18"},
        "cols": (135, 420), "용도": "소규모 환경영향평가 대상사업",
    },
    {
        "id": "disaster-b1", "법령": "자연재해대책법 시행령", "별표": "별표 1",
        "flSeq": 161065491, "lifelaw_id": 17949057,
        "법령_현행": {"공포일자": "2025-09-23", "공포번호": "35770", "시행일자": "2026-09-24"},
        "cols": (170, 406), "용도": "재해영향평가등 협의 대상 행정계획·개발사업",
    },
]

MARKERS = [  # (레벨 이름, 정규식) — 앞에서부터 먼저 맞는 것. 마커 뒤에는 공백(또는 줄 끝)이 있어야 한다
    ("E", re.compile(r"^\((\d+)\)(?:\s+|$|(?=「))")),
    ("F", re.compile(r"^\(([가-힣])\)(?:\s+|$|(?=「))")),
    ("C", re.compile(r"^(\d+(?:의\d+)?)\)(?:\s+|$|(?=「))")),
    ("D", re.compile(r"^([가-힣])\)(?:\s+|$|(?=「))")),
    ("A", re.compile(r"^(\d+(?:의\d+)?)\.(?:\s+|$|(?=「))")),
    ("B", re.compile(r"^([가-힣])\.(?:\s+|$|(?=「))")),
]
HANGUL_SEQ = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"
LEVEL = {"A": 1, "B": 2, "X": 2, "C": 3, "D": 4, "E": 5, "F": 6}  # X = 마커 없는 암묵 행

UNITS = ("제곱킬로미터|제곱미터|세제곱미터|킬로미터|미터|킬로와트|메가와트|킬로볼트|킬로그램|㎞|㎡|㎥|㎢|㎾|㎿|km|ha|kW|MW|kV|톤|세대|가구|"
         "만원|억원|원|퍼센트|헥타르|킬로리터|리터|차로|개소|호|명|인|개|대|층|일|년|개월|시간")
NUM_RE = re.compile(
    rf"(?<![제\d,.])(?P<n>\d[\d,]*(?:\.\d+)?)(?P<m>천만|백만|만|억|천)?\s*(?P<u>{UNITS})(?P<c>\s*(?:이상|초과|이하|미만))?")
MULT = {"": 1, None: 1, "천": 1_000, "백만": 1_000_000, "천만": 10_000_000, "만": 10_000, "억": 100_000_000}
ITEM_WORDS = ["사업계획 면적", "사업계획면적", "사업면적", "개발면적", "조성면적", "매립면적", "처리능력", "처리용량",
              "총저수용량", "저수용량", "시설용량", "발전용량", "연장", "길이", "면적", "용량", "규모", "높이",
              "깊이", "폭", "거리", "세대수", "호수", "총량"]


def fetch(flseq, refresh=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{flseq}.pdf"
    if refresh or not f.exists():
        req = urllib.request.Request(DL.format(flseq), headers={"User-Agent": "Mozilla/5.0"})
        f.write_bytes(urllib.request.urlopen(req, timeout=90).read())
    return f


def join_raw(parts):
    """줄바꿈을 이어 붙인다. 줄 끝/시작에 실제 공백이 있으면 공백, 없으면 낱말 중간 줄바꿈으로 보고 붙인다."""
    out = ""
    for r in parts:
        if not out:
            out = r
        else:
            out += (" " if (out.endswith(" ") or r.startswith(" ")) else "") + r
    return re.sub(r"\s+", " ", out).strip()


def read_lines(pdf):
    """[(page, x0, y0, raw_text)] — PDF의 줄(셀 내부 줄) 단위"""
    lines = []
    doc = fitz.open(pdf)
    for pn, page in enumerate(doc):
        for b in page.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                t = "".join(s["text"] for s in l["spans"])
                if t.strip():
                    lines.append((pn, l["bbox"][0], l["bbox"][1], t))
    return lines


def classify(t):
    s = t.lstrip()
    for name, rx in MARKERS:
        m = rx.match(s)
        if m:
            return name, m.group(0).strip()
    return None, None


def marker_key(level, mk):
    """마커 -> (정수 순번, 가지번호). 한글 마커는 가나다 순번"""
    core = re.sub(r"[().\s]", "", mk)
    if level in ("B", "D", "F"):
        i = HANGUL_SEQ.find(core)
        return (i + 1, 0) if i >= 0 else None
    m = re.fullmatch(r"(\d+)(?:의(\d+))?", core)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


def seq_ok(level, mk, state):
    """줄바꿈된 문장 끝(예: '…말한/다. 이하…')이 마커로 오인되는 것을 막는다.
    같은 레벨의 직전 마커 다음 순번이거나 1(가)부터 다시 시작할 때만 인정."""
    k = marker_key(level, mk)
    if k is None:
        return False
    prev = state.get(level)
    if k == (1, 0):
        ok = True
    elif prev is None:
        # 첫 마커는 1/가부터. 한글 마커가 처음부터 '다)'면 '…해당한/다)'처럼 줄바꿈된 문장 끝이다
        ok = level not in ("B", "D", "F")
    elif k[0] == prev[0] + 1 and k[1] == 0:
        ok = True
    elif k[0] == prev[0] and k[1] > prev[1]:  # 8 -> 8의2
        ok = True
    else:
        ok = False
    if ok:
        state[level] = k
        for lv in LEVEL:  # 더 얕은 마커가 나오면 깊은 레벨의 순번을 초기화
            if LEVEL[lv] > LEVEL[level]:
                state.pop(lv, None)
    return ok


MARK_AT = re.compile(r"(?:\d+(?:의\d+)?\)|[가-힣]\)|[가-힣]\.)\s")


def split_merged(lines, c1, c2):
    """열이 한 줄로 합쳐진 경우(예: '체육 가. 「체육시설… 가) 「…')를 글자 x좌표 기준으로 쪼갠다.
    열이 바뀌는 지점이 마커 앞이거나 가로 공백이 클 때만 자른다."""
    col_of = lambda x: 1 if x < c1 else (2 if x < c2 else 3)
    out = []
    for pn, x0, y0, t, x1, chars in lines:
        cuts, cur = [], col_of(chars[0][1])
        for i in range(1, len(chars)):
            if chars[i][0].isspace():
                continue
            ci = col_of(chars[i][1])
            if ci > cur:
                gap = chars[i][1] - chars[i - 1][2]
                if MARK_AT.match(t[i:i + 12]) or gap >= 4:
                    cuts.append(i)
                    cur = ci
        pieces, prev = [], 0
        for i in cuts + [len(chars)]:
            seg = chars[prev:i]
            if seg and "".join(c[0] for c in seg).strip():
                pieces.append((pn, seg[0][1], y0, "".join(c[0] for c in seg), seg[-1][2]))
            prev = i
        out.extend(pieces)
    return out


def merge_same_y(lines, tol=6):
    """같은 열에서 같은 y의 조각(예: '가. ' + 본문)을 한 줄로 합친다."""
    lines = sorted(lines, key=lambda r: (r[0], round(r[2]), r[1]))
    out = []
    for r in lines:
        if out and out[-1][0] == r[0] and abs(out[-1][2] - r[2]) < tol:
            p = out[-1]
            out[-1] = (p[0], p[1], p[2], p[3] + r[3], r[4])
        else:
            out.append(r)
    return out


def segments(col_lines, forced=frozenset()):
    """한 열의 줄 -> 마커로 시작하는 노드 [{marker, level, y, text}] (마커 없는 앞부분은 level=None)
    forced: 마커가 없어도 새 노드(암묵 행, level X)로 시작해야 하는 줄의 (쪽, y)"""
    segs = []
    state = {}
    for pn, x0, y0, t, _x1 in col_lines:
        lvl, mk = classify(t)
        g = pn * 1000 + y0
        if lvl and not seq_ok(lvl, mk, state):
            lvl, mk = None, None
        if not lvl and (pn, round(y0)) in forced:
            lvl, mk = "X", None
        if lvl:
            segs.append({"marker": mk, "level": lvl, "y": g, "parts": [t]})
        elif segs:
            segs[-1]["parts"].append(t)
        else:
            segs.append({"marker": None, "level": None, "y": g, "parts": [t]})
    for s in segs:
        s["text"] = join_raw(s.pop("parts"))
    return segs


def extract_scales(text):
    out = []
    for m in NUM_RE.finditer(text):
        raw = m.group(0).strip()
        try:
            val = float(m.group("n").replace(",", "")) * MULT[m.group("m")]
        except ValueError:
            continue
        if m.group("u") in ("년", "개월", "일", "시간", "개", "대", "명", "인", "층", "호") and val > 100000:
            continue
        before = text[max(0, m.start() - 30):m.start()]
        item, best = None, -1
        for w in ITEM_WORDS:
            i = before.rfind(w)
            if i > best:
                best, item = i, w
        out.append({
            "표기": raw, "값": int(val) if val == int(val) else val, "단위": m.group("u"),
            "비교": (m.group("c") or "").strip() or None, "항목": item,
            "맥락": text[max(0, m.start() - 25):m.end() + 10].strip(),
        })
    return out


def path_stack_paths(segs):
    """마커 레벨 스택으로 각 세그먼트의 경로(['1.','가.',...])를 만든다."""
    stack, res = [], []
    for s in segs:
        if s["level"] is None:
            res.append(None)
            continue
        while stack and LEVEL[stack[-1]["level"]] >= LEVEL[s["level"]]:
            stack.pop()
        stack.append(s)
        res.append([x["marker"] for x in stack])
    return res


def read_lines5(pdf):
    """[(page, x0, y0, text, x1, chars)] chars=[(문자, x0, x1)] — 글자별 좌표로 열이 합쳐진 줄을 나중에 쪼갠다"""
    doc = fitz.open(pdf)
    lines = []
    for pn, page in enumerate(doc):
        for b in page.get_text("rawdict")["blocks"]:
            for l in b.get("lines", []):
                chars = [(c["c"], c["bbox"][0], c["bbox"][2]) for sp in l["spans"] for c in sp["chars"]]
                t = "".join(c[0] for c in chars)
                if t.strip():
                    lines.append((pn, l["bbox"][0], l["bbox"][1], t, l["bbox"][2], chars))
    return lines


def parse_table(cfg, pdf):
    c1, c2 = cfg["cols"]
    lines = split_merged(read_lines5(pdf), c1, c2)
    header_line = lines[0][3].strip()
    m = re.search(r"\[(별표\s*\d+(?:의\d+)?)\]\s*<([^>]*)>", header_line)
    revised = m.group(2) if m else ""
    # 제목: 머리글 다음 줄부터 '관련)'이 있는 줄까지
    ti = next(i for i, r in enumerate(lines) if r[0] == 0 and "관련)" in r[3])
    title = join_raw([r[3] for r in lines[1:ti + 1]])
    ref = re.search(r"\(([^()]*?관련)\)", title)
    skipped = [r[3] for r in lines[:ti + 1]]
    rest = lines[ti + 1:]

    # 머리글 행('구분' 줄과 같은 y의 칸들) 제거 + 구간(part) 시작 찾기
    hdrs = [(r[0], r[2]) for r in rest if r[3].strip() == "구분" and r[1] < 130]
    hdr_cells = []
    body = []
    for r in rest:
        if any(r[0] == pn and abs(r[2] - y) < 6 for pn, y in hdrs):
            hdr_cells.append(r[3])
            continue
        if r[2] > 790 and r[3].strip().isdigit():
            hdr_cells.append(r[3])
            continue
        body.append(r)
    skipped += hdr_cells

    starts = []  # 구간 시작 키 (pn, y)
    for k, (pn, hy) in enumerate(hdrs):
        head = [r for r in body if r[0] == pn and hy - 45 <= r[2] < hy - 3 and r[1] < 100
                and classify(r[3])[0] == "A"]
        if head:
            starts.append((pn, head[-1][2]))
        elif k == 0:
            starts.append((0, 0))
        # 머리글이 반복되는 쪽(앞에 표제 없음)은 새 구간이 아님
    if not starts:
        starts = [(0, 0)]
    parts = []
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else (10 ** 6, 0)
        parts.append([r for r in body if st <= (r[0], r[2]) < end])

    out_parts = []
    ids = Counter()
    for plines in parts:
        ni = next((i for i, r in enumerate(plines) if r[3].strip() == "비고" and r[1] < 80), None)
        tl = plines if ni is None else plines[:ni]
        nl = [] if ni is None else plines[ni + 1:]
        cols = {1: [], 2: [], 3: []}
        for r in tl:
            cols[1 if r[1] < c1 else (2 if r[1] < c2 else 3)].append(r)
        s1 = segments(merge_same_y(cols[1]))
        m2 = merge_same_y(cols[2])
        forced = set()
        for sg in s1:
            if sg["level"] in ("A", "B"):
                cand = [r for r in m2 if abs(r[0] * 1000 + r[2] - sg["y"]) <= 8]
                if cand and classify(cand[0][3])[0] is None:
                    forced.add((cand[0][0], round(cand[0][2])))
        s2 = segments(m2, forced)
        s3 = merge_same_y(cols[3])
        s1_sorted = sorted(s1, key=lambda s: s["y"])
        paths2 = path_stack_paths(s2)
        nodes = []
        row_rank = min((LEVEL[n["level"]] for n in s2 if n["level"]), default=1)
        row_idx = []  # 행 노드(가장 얕은 레벨)의 nodes 인덱스와 y
        for i, n in enumerate(s2):
            if n["level"] is None:
                continue
            a_seg = b_seg = None
            for sg in s1_sorted:
                if sg["y"] > n["y"] + 3:
                    break
                if sg["level"] == "A":
                    a_seg, b_seg = sg, None
                elif sg["level"] == "B":
                    b_seg = sg
            prefix = [sg["marker"] for sg in (a_seg, b_seg) if sg]
            own = [x for x in (paths2[i] or []) if x]
            have = {classify(x + " ")[0] for x in prefix}
            own = [x for x in own if classify(x + " ")[0] not in have]
            path = prefix + own
            nid = f'{cfg["id"]}:' + "/".join(path)
            ids[nid] += 1
            if ids[nid] > 1:
                nid += f"#{ids[nid]}"
            is_row = LEVEL[n["level"]] == row_rank
            if is_row:
                row_idx.append((len(nodes), n["y"]))
            nodes.append({
                "id": nid, "경로": path, "분류": [sg["text"] for sg in (a_seg, b_seg) if sg],
                "표시": n["marker"], "원문": n["text"],
                "규모기준": extract_scales(n["text"]),
                "행": is_row, "_row": None, "협의요청시기_원문": None,
            })
        # 3열(협의 요청시기)은 행 노드에만 붙이고, 하위 노드는 상위 행 id를 가리킨다
        cur = None
        for k, nd in enumerate(nodes):
            if nd["행"]:
                cur = nd
            nd["상위행"] = None if nd["행"] else (cur["id"] if cur else None)
        for r in s3:
            g = r[0] * 1000 + r[2]
            owner = None
            for idx, y in row_idx:
                if y - 3 <= g:
                    owner = nodes[idx]
            if owner is not None:
                owner.setdefault("_c3", []).append(r[3])
        for nd in nodes:
            c3 = nd.pop("_c3", None)
            if c3:
                c3lines = [(0, 0, i, t, 0) for i, t in enumerate(c3)]
                nd["협의요청시기_원문"] = [sg["text"] for sg in segments(c3lines)]
            else:
                nd["협의요청시기_원문"] = None
            nd.pop("_row", None)
        ns = segments(merge_same_y(nl))
        npaths = path_stack_paths(ns)
        notes = []
        for s, pth in zip(ns, npaths):
            if s["level"] is None and not notes:
                continue
            nid = f'{cfg["id"]}:비고:' + ("/".join(pth) if pth else "")
            ids[nid] += 1
            if ids[nid] > 1:
                nid += f"#{ids[nid]}"
            notes.append({"id": nid, "경로": pth, "표시": s["marker"], "원문": s["text"],
                          "규모기준": extract_scales(s["text"])})
        head_seg = next((s for s in s1 if s["level"] == "A"), None)
        out_parts.append({
            "표제": head_seg["text"] if (head_seg and len(starts) > 1) else None,
            "노드": nodes, "비고": notes,
            "_col1": [s["text"] for s in s1], "_col3": [r[3] for r in s3],
        })
    return {"header": header_line, "개정": revised, "제목": title,
            "근거조문": ref.group(1) if ref else None, "parts": out_parts, "skipped": skipped,
            "full": "".join(r[3] for r in lines)}


def completeness(parsed):
    got = ""
    for p in parsed["parts"]:
        got += "".join(n["원문"] for n in p["노드"]) + "".join(p["_col1"]) + "".join(p["_col3"]) \
            + "".join(n["원문"] for n in p["비고"])
    norm = lambda s: re.sub(r"\s+", "", s)
    a, b = Counter(norm(parsed["full"])), Counter(norm(got))
    a.subtract(Counter(norm("".join(parsed["skipped"]))))
    miss, extra = a - b, b - a
    # 비고 마커 '비고' 글자는 노드에 담기지 않으므로 허용
    return (sum(v for v in a.values() if v > 0), sum(b.values()),
            "".join(k * v for k, v in miss.items()), "".join(k * v for k, v in extra.items()))


def verify_numbers(parsed):
    bad = 0
    for p in parsed["parts"]:
        for n in p["노드"] + p["비고"]:
            for s in n["규모기준"]:
                if s["표기"] not in n["원문"]:
                    bad += 1
    return bad


def md_for(doc):
    L = [f"# {doc['법령']} {doc['별표']} — {doc['용도']}", "",
         f"- 제목: {doc['제목']}", f"- 근거조문: {doc['근거조문']} (별표 표제 기준)",
         f"- 별표 최종 개정: {doc['별표_최종개정']}",
         f"- 법령 현행(확인일 {doc['확인일']}): 공포 {doc['법령_현행']['공포일자']} 제{doc['법령_현행']['공포번호']}호, "
         f"시행 {doc['법령_현행']['시행일자']}",
         f"- 출처: {doc['출처']['law.go.kr_PDF']}", "",
         "> 자동 추출본(사람 검수 전). 수치는 원문에서 뽑은 후보이며 \"다음 중 어느 하나\" 같은 조건 결합은 원문으로 확인할 것. "
         "법적 판단은 law.go.kr 원문 기준.", ""]
    for p in doc["구간"]:
        L += [f"# {p['표제'] or '본표'}", "",
              f"노드 {len(p['노드'])} / 비고 {len(p['비고'])} / 수치 후보 "
              f"{sum(len(n['규모기준']) for n in p['노드'] + p['비고'])}", ""]
        last = None
        for n in p["노드"]:
            key = n["분류"][0] if n["분류"] else ""
            if key != last:
                L += [f"## {key}", ""]
                last = key
            scales = "; ".join(s["표기"] + (f"[{s['항목']}]" if s["항목"] else "") for s in n["규모기준"])
            L.append(f"- **{'/'.join(n['경로'])}** {n['원문']}")
            if scales:
                L.append(f"  - 수치: {scales}")
            if n["협의요청시기_원문"]:
                L.append("  - 협의 요청시기(좌표추정): " + " / ".join(n["협의요청시기_원문"]))
        if p["비고"]:
            L += ["", "## 비고", ""]
            for c in p["비고"]:
                depth = max(0, len(c["경로"] or []) - 1)
                L.append("  " * depth + f"- {c['원문']}")
        L.append("")
    return "\n".join(L)


def write_readme(docs):
    L = ["# curated/thresholds — 영향평가 대상·규모 기준 (별표 구조화)", "",
         "`scripts/build_thresholds.py`가 law.go.kr 별표 PDF에서 생성한다. **자동 추출본이며 사람 검수 전**이다. "
         "법적 판단은 각 파일의 `출처`(law.go.kr 원문)로 확인한다.", "",
         f"확인일 {CHECK_DATE}. `법령_현행`은 lifelaw MCP(get_law_status)로 확인한 값이다. `laws/` 본문 버전과 다를 수 있으나 "
         "(자연재해대책법 시행령: laws/는 시행 2026-02-01본), 별표 텍스트는 laws/ 시점본의 PDF와 현행본의 PDF가 같음을 확인했다.", "",
         "| id | 법령 | 별표 | 용도 | 별표 최종개정 | 법령 현행(시행) | 노드 | 비고 | 수치후보 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for d in docs:
        nn = sum(len(p["노드"]) for p in d["구간"])
        nb = sum(len(p["비고"]) for p in d["구간"])
        ns = sum(len(n["규모기준"]) for p in d["구간"] for n in p["노드"] + p["비고"])
        L.append(f"| [{d['id']}]({d['id']}.md) | {d['법령']} | {d['별표']} | {d['용도']} | {d['별표_최종개정']} | "
                 f"{d['법령_현행']['시행일자']} | {nn} | {nb} | {ns} |")
    L += ["", "## JSON 구조 (`{id}.json`)", "",
          "- 최상위: `법령`, `별표`, `제목`, `근거조문`(별표 표제의 '…관련'), `별표_최종개정`, `법령_현행`, `출처`(PDF URL·sha256), `검증`, `구간[]`",
          "- `구간[]`: 한 별표 안의 독립된 표(예: 재해 별표1의 '1. 행정계획'/'2. 개발사업'). `표제`, `노드[]`, `비고[]`",
          "- `노드[]`: `id`, `경로`(마커 경로, 예 `4./나./1)`), `분류`(대분류 원문), `원문`, `규모기준[]`, "
          "`행`(최상위 행 여부), `상위행`(하위 노드일 때 상위 행 id), `협의요청시기_원문[]`(행 노드에만)",
          "- `규모기준[]`: 원문에서 정규식으로 뽑은 수치 후보. `표기`(원문 그대로), `값`·`단위`(정규화: 만·천 등 환산), "
          "`비교`(이상/초과/이하/미만), `항목`(앞 30자 안의 낱말, 없으면 null), `맥락`",
          "- **조건 결합**(\"다음의 어느 하나\", \"또는\", 비고의 단서·제외)은 구조화하지 않았다. 판정 시 `원문`과 `비고`를 함께 읽는다.", "",
          "## 알려진 한계", "",
          "- 협의 요청시기 칸은 y좌표로 행에 대응시킨 추정이다(`협의요청시기_정렬: 좌표추정`).",
          "- 대분류 이름에 PDF 자체의 띄어쓰기 흔적이 있다(예: `산업 단지`, `제2 5 조`). 원문 글자는 보존했다.",
          "- 비고의 계산식 표(분수식)는 글자만 보존되고 구조는 없다 (예: 별표4 비고 9).",
          "- 별표 개정 시 재생성 필요: `python scripts/build_thresholds.py --refresh` (PDF 재다운로드 후 sha256 변화로 감지).", ""]
    (OUT / "README.md").write_text("\n".join(L), encoding="utf-8")


def main():
    refresh = "--refresh" in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    for old in OUT.glob("*.md"):
        if old.name != "README.md":
            old.unlink()
    summary = []
    failed = False
    for cfg in TABLES:
        pdf = fetch(cfg["flSeq"], refresh)
        sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
        parsed = parse_table(cfg, pdf)
        pdfn, got, miss, extra = completeness(parsed)
        bad = verify_numbers(parsed)
        allowed = Counter("비고" * len(parsed["parts"]))  # '비고' 표제 글자는 노드에 담지 않는다
        unexpected_miss = Counter(miss) - allowed
        passed = not unexpected_miss and not extra and bad == 0
        failed = failed or not passed
        rev = re.search(r"(\d{4})\.\s*(\d+)\.\s*(\d+)", parsed["개정"])
        parts = [{k: v for k, v in p.items() if not k.startswith("_")} for p in parsed["parts"]]
        doc = {
            "id": cfg["id"], "법령": cfg["법령"], "별표": cfg["별표"], "용도": cfg["용도"],
            "제목": parsed["제목"], "근거조문": parsed["근거조문"],
            "별표_최종개정": ("%s-%02d-%02d" % tuple(map(int, rev.groups()))) if rev else parsed["개정"],
            "법령_현행": cfg["법령_현행"], "확인일": CHECK_DATE,
            "출처": {"law.go.kr_PDF": DL.format(cfg["flSeq"]),
                   "lifelaw_법령별표서식_id": cfg["lifelaw_id"], "pdf_sha256": sha},
            "검토상태": "자동추출(사람 검수 전)",
            "협의요청시기_정렬": "좌표추정",
            "검증": {"PDF글자수": pdfn, "담은글자수": got, "누락글자": miss, "초과글자": extra,
                   "표기_원문불일치": bad, "통과": passed,
                   "설명": "누락글자는 '비고' 표제 글자만 허용. 초과·표기불일치가 있으면 통과=false"},
            "구간": parts,
        }
        (OUT / f"{cfg['id']}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        (OUT / f"{cfg['id']}.md").write_text(md_for(doc), encoding="utf-8")
        nn = sum(len(p["노드"]) for p in parts)
        nb = sum(len(p["비고"]) for p in parts)
        ns = sum(len(n["규모기준"]) for p in parts for n in p["노드"] + p["비고"])
        print(f"{cfg['id']}: 구간 {len(parts)}, 노드 {nn}, 비고 {nb}, 수치 {ns}, 글자 PDF {pdfn}/담음 {got}, "
              f"누락 {miss!r} 초과 {extra!r}, 표기불일치 {bad}")
        summary.append(doc)
    write_readme(summary)
    if failed:
        print("검증 실패: 위 표의 누락/초과/표기불일치를 확인하세요", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
