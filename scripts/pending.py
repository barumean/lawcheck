"""시행 전 개정 계산과 조회.

legalize-kr는 공포된 개정을 공포 순서대로 모두 반영한 본문을 담는다. 그래서 아직 시행일이 오지 않은
개정도 laws/ 본문에 섞여 있고, 법률 단위 시행일자만으로는 어느 조문이 그런지 알 수 없다.
(예: 공공주택 특별법은 공포한 날 시행됐지만 제18조 등은 부칙 단서로 6개월 뒤에 시행된다.)

compute()는 이력에 있는 앞뒤 버전을 비교해 바뀐 항ㆍ호를 찾고, 부칙의 시행일 조항으로 시행일을 정한다.
결과는 data/pending.json에 저장하고, state()가 특정 날짜 기준으로 조문의 상태를 알려 준다.

pending.json
  파일 → 조문 → 단계 목록 (공포 순서. 첫 시행 전 개정부터 그 뒤의 모든 개정)
    공포일자, 공포번호
    시행      {시행일자: [바뀐 항ㆍ호]}  조문 전체면 빈 목록. '제목'은 조문 제목, '본문'은 항이 없는 조문의 머리글
    직전본문  이 개정이 반영되기 전의 본문. ""이면 신설 조문, null이면 이력이 없어 알 수 없음
    직전제목  이 개정 전의 조문 제목. laws/의 제목과 다를 때만 (개명ㆍ삭제되거나 laws/에서 빠진 조문)
  파일 → 별표 → 부칙 단서에 적힌 [{공포일자, 공포번호, 시행일자}]
  파일 → 개정 → 시행이 남은 개정 [{공포일자, 공포번호, 시행일자: [남은 날짜]}]
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta
from functools import lru_cache

import lawlib as L

PENDING_FILE = L.DATA_DIR / "pending.json"

BLOCK_RE = re.compile(r"(?m)^\s*부칙\s*(\([^\n]*\))?\s*<\s*제(\d+)호[^>\n]*?(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?\s*>\s*$")
WHEN_RE = re.compile(
    r"공포\s*후\s*(?=\d)(?:(\d+)\s*년)?\s*(?:(\d+)\s*(?:개월|월))?\s*(?:(\d+)\s*일)?\s*(?:이|을|가)?\s*(?:경과한|지난)\s*날"
    r"|공포한\s*날"
    r"|(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일")
CLAUSE_START_RE = re.compile(r"(?m)^\s*(?:제1조\s*|(?:\*\*)?①(?:\*\*)?\s*)\(시행일[^)]*\)")
CLAUSE_END_RE = re.compile(r"\n\s*(?:\*\*)?(?:제\d+조(?:의\d+)?\s*(?:\(|부터|및|생략)|②)")
TOKEN_RE = re.compile(
    r"(?P<jo>제\d+조(?:의\d+)?)"
    r"|제(?P<hang>\d+)항"
    r"|제(?P<ho>\d+호(?:의\d+)?)"
    r"|(?P<annex>별표(?:\s*\d+(?:의\d+)?)?|별지\s*제\d+호(?:의\d+)?\s*서식)"
    r"|(?P<buchik>부칙)"
    r"|(?P<part>제\d+[장절](?:의\d+)?)"
    r"|(?P<to>까지)")
MARK_RE = re.compile(r"\s*[<\[][^<>\[\]]*\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.?[^<>\[\]]*[>\]]")


# ── 부칙의 시행일 조항 ────────────────────────────────────────────

def resolve_when(m: re.Match, promulgated: date) -> date:
    """'공포 후 6개월이 경과한 날', '공포한 날', '2027년 1월 1일' → 날짜"""
    years, months, days, y, mo, d = m.groups()
    if y:
        return date(int(y), int(mo), int(d))
    if not (years or months or days):
        return promulgated
    # 공포일 다음 날부터 센다(초일 불산입). 끝나는 달에 같은 날짜가 없으면 그 달 말일에 기간이 끝난다.
    start = promulgated + timedelta(days=1)
    year, month = divmod(start.year * 12 + start.month - 1 + int(years or 0) * 12 + int(months or 0), 12)
    last = calendar.monthrange(year, month + 1)[1]
    passed = date(year, month + 1, start.day) if start.day <= last else date(year, month + 1, last) + timedelta(days=1)
    return passed + timedelta(days=int(days or 0))


def parse_scope(text: str, order: list[str]) -> list[tuple]:
    """'제52조제5항 및 제6항, 별표 4의 개정규정' → [("제52조", 5, None), ("제52조", 6, None), ("별표 4",)]

    order는 '제32조의5부터 제32조의7까지'를 펼칠 때 쓰는 조문 순서.
    """
    text = re.sub(r"\([^()]*\)", "", text)
    refs: list[tuple] = []
    jo = hang = None
    ctx = ""            # 조 | 별표 | 부칙 | ""(문맥 없음)
    prev = None         # 직전 토큰의 (종류, 끝 위치, 참조)
    start = None        # '…부터' 앞의 참조
    for m in TOKEN_RE.finditer(text):
        kind = m.lastgroup
        if kind == "to":
            if start and prev and start[0] == prev[0]:
                refs += expand(start[1], prev[2], order)
            start = None
            continue
        between = text[prev[1]:m.start()] if prev else ""
        joined = not between.strip()          # 제52조제5항처럼 바로 붙은 경우
        start = (prev[0], prev[2]) if prev and re.match(r"\s*부터", between) else None
        ref = None
        if kind == "buchik":
            ctx = "부칙"
        elif kind == "part":
            ctx = ""
        elif kind == "annex":
            ctx, ref = "별표", (L.annex_label(m.group()),)
        elif kind == "jo":
            if ctx == "부칙" and (joined or start):
                pass                          # 부칙 제8조, 부칙 제2조부터 제5조까지
            else:
                ctx, jo, hang = "조", m.group("jo"), None
                ref = (jo, None, None)
        elif ctx == "조" and jo:
            if kind == "hang":
                hang = int(m.group("hang"))
                ref = (jo, hang, None)
            else:
                ref = (jo, hang, m.group("ho").replace("호", ""))
            if joined and refs and prev and prev[2] == refs[-1]:
                refs.pop()                    # 더 좁은 범위로 바꾼다
        if ref:
            refs.append(ref)
        prev = (kind, m.end(), ref)
    return list(dict.fromkeys(refs))


def expand(first: tuple | None, last: tuple | None, order: list[str]) -> list[tuple]:
    """범위의 사이 값. 양 끝은 이미 들어 있다."""
    if not first or not last or len(first) != len(last):
        return []
    if len(first) == 1:
        ends = [re.fullmatch(r"별표 (\d+)", x[0]) for x in (first, last)]
        return [(f"별표 {n}",) for n in range(int(ends[0][1]) + 1, int(ends[1][1]))] if all(ends) else []
    if last[2] and first[2] and first[2].isdigit() and last[2].isdigit():
        return [(last[0], last[1], str(n)) for n in range(int(first[2]) + 1, int(last[2]))]
    if last[1] and first[1] and not last[2]:
        return [(last[0], n, None) for n in range(first[1] + 1, last[1])]
    if not last[1] and first[0] in order and last[0] in order:
        return [(jo, None, None) for jo in order[order.index(first[0]) + 1:order.index(last[0])]]
    return []


def effective_blocks(text: str, order: list[str]) -> dict[tuple[str, int], dict]:
    """본문에 실린 부칙들 → {(공포일자, 공포번호): {타법, 시행일자, 단서: [(참조 목록, 시행일자)]}}"""
    heads = list(BLOCK_RE.finditer(text))
    out = {}
    for k, h in enumerate(heads):
        try:
            promulgated = date(*(int(x) for x in h.group(3, 4, 5)))
        except ValueError:
            continue
        body = text[h.end():heads[k + 1].start() if k + 1 < len(heads) else len(text)].strip()
        m = CLAUSE_START_RE.search(body)
        body = body[m.end():] if m else body
        end = CLAUSE_END_RE.search(body)
        clause = body[:end.start()] if end else body
        main, provisos, pos, refs = None, [], 0, []
        for w in WHEN_RE.finditer(clause):
            try:
                when = resolve_when(w, promulgated).isoformat()
            except ValueError:
                continue
            if main is None:
                main = when
            else:
                # 범위가 없으면(예: '2. 제1호 외의 지역: 2030년…') 바로 앞 범위를 이어받는다
                refs = parse_scope(clause[pos:w.start()], order) or refs
                provisos.append((refs, when))
            pos = w.end()
        out[(promulgated.isoformat(), int(h.group(2)))] = {
            "타법": bool(h.group(1)), "시행일자": main, "단서": provisos}
    return out


# ── 버전 비교 ─────────────────────────────────────────────────────

def units(article: L.Article | None) -> dict[tuple, str]:
    """조문을 (항, 호) 단위로 나눈다. 개정표시(<개정 …>)는 비교에서 뺀다."""
    if article is None:
        return {}
    out = {(None, None): article.title}
    for p in article.paras:
        out[(p.no or None, "")] = MARK_RE.sub("", p.text).strip()
        for it in p.items:
            out[(p.no or None, it.no)] = MARK_RE.sub("", it.text).strip()
    return out


def changed_units(before: L.Article | None, after: L.Article | None) -> list[tuple]:
    a, b = units(before), units(after)
    return [u for u in dict.fromkeys([*a, *b]) if a.get(u) != b.get(u)]


def unit_date(jo: str, unit: tuple, provisos: list, main: str) -> str:
    """가장 좁게 지정한 단서의 시행일을 따른다. 단서가 없으면 원칙 시행일."""
    hang, ho = unit
    best = (0, main)
    for refs, when in provisos:
        for ref in refs:
            if len(ref) != 3 or ref[0] != jo:
                continue
            if ref[1] is None and ref[2] is None:
                rank = 1
            elif ref[1] == hang and ref[2] is None:
                rank = 2
            elif ref[2] and ref[2] == ho and ref[1] == hang:
                rank = 3
            else:
                continue
            if rank > best[0]:
                best = (rank, when)
    return best[1]


def label(unit: tuple) -> str:
    hang, ho = unit
    if hang is None and not ho:
        return "제목" if ho is None else "본문"
    if ho:
        num, _, sub = ho.partition("의")
        ho = f"제{num}호" + (f"의{sub}" if sub else "")
    return (f"제{hang}항" if hang else "") + (ho or "")


def compute(versions: list[tuple[dict, str]], today: str) -> dict:
    """versions: 공포 순(오래된 것부터) [(frontmatter, 본문)]. 마지막이 laws/에 들어간 본문이다."""
    def read(text: str) -> dict[str, L.Article]:
        return {a.jo: a for a in L.parse_articles(text)}

    head_text = versions[-1][1]
    head = read(head_text)
    blocks = effective_blocks(head_text, list(head))
    known = [(m["공포일자"], int(m["공포번호"] or 0)) for m, _ in versions]
    # 시행이 남은 첫 개정의 바로 앞 버전부터만 비교하면 된다. 그 개정이 이력보다 오래됐으면 처음부터.
    late = {key for key, b in blocks.items() if any(when > today for _, when in b["단서"])}
    late |= {key for (m, _), key in zip(versions, known) if m["시행일자"] > today}
    if late - set(known):
        start = 0
    else:
        start = max(min((known.index(key) for key in late), default=len(versions)) - 1, 0)
    parsed = [(m, read(text)) for m, text in versions[start:-1]] + [(versions[-1][0], head)]
    steps: dict[str, list[dict]] = {}
    annexes: dict[str, list[dict]] = {}

    def add(jo: str, key: tuple, dates: dict[str, list[str]], before: str | None, title: str = "") -> None:
        step = {"공포일자": key[0], "공포번호": str(key[1]), "시행": dates, "직전본문": before}
        if before and (jo not in head or title != head[jo].title):
            step["직전제목"] = title
        steps.setdefault(jo, []).append(step)

    # 이력 범위보다 오래된 법령: 부칙 단서에 적힌 조문만 알 수 있다
    for key, block in blocks.items():
        if block["타법"] or key in known[1:]:
            continue
        found: dict[str, dict[str, list[str]]] = {}
        for refs, when in block["단서"]:
            for ref in refs:
                if len(ref) == 3 and when > today and ref[0] in head:
                    found.setdefault(ref[0], {}).setdefault(when, []).append(ref[1:])
        for jo, dates in found.items():
            whole = {d for d, v in dates.items() if (None, None) in v}
            add(jo, key, {d: [] if d in whole else sorted(map(label, set(v)), key=unit_key) for d, v in dates.items()}, None)

    for i, ((meta, articles), key) in enumerate(zip(parsed, known[start:])):
        main = meta["시행일자"]
        if i == 0 and main <= today:
            continue
        before = parsed[i - 1][1] if i else {}
        block = blocks.get(key)
        # 타법개정 부칙에 적힌 조문 번호는 그 다른 법의 번호이므로 쓰지 않는다
        provisos = block["단서"] if block and not block["타법"] else []
        for jo in dict.fromkeys([*before, *articles]):
            diff = changed_units(before.get(jo), articles.get(jo))
            if not diff:
                continue
            dates: dict[str, list[str]] = {}
            for u in diff:
                dates.setdefault(unit_date(jo, u, provisos, main), []).append(label(u))
            whole = jo not in before or jo not in articles or articles[jo].deleted
            dates = {d: [] if whole else sorted(set(v), key=unit_key) for d, v in sorted(dates.items())}
            old = before.get(jo)
            add(jo, key, dates, old.text if old else "", old.title if old else "")

    for key, block in blocks.items():
        for refs, when in ([] if block["타법"] else block["단서"]):
            for ref in refs:
                if len(ref) == 1 and when > today:
                    annexes.setdefault(ref[0], []).append(
                        {"공포일자": key[0], "공포번호": str(key[1]), "시행일자": when})

    left: dict[tuple, set[str]] = {}
    for key, block in blocks.items():
        if not block["타법"]:
            left.setdefault(key, set()).update(d for refs, d in block["단서"] if refs and d > today)
    for (meta, _), key in zip(versions, known):
        if meta["시행일자"] > today:
            left.setdefault(key, set()).add(meta["시행일자"])
    acts = [{"공포일자": key[0], "공포번호": str(key[1]), "시행일자": sorted(ds)}
            for key, ds in sorted(left.items()) if ds]

    out = {}
    for jo in sorted(steps, key=L.jo_key):
        chain = sorted(steps[jo], key=lambda s: known.index((s["공포일자"], int(s["공포번호"])))
                       if (s["공포일자"], int(s["공포번호"])) in known else -1)
        first = next((k for k, s in enumerate(chain) if max(s["시행"]) > today), None)
        if first is not None:
            out[jo] = chain[first:]
    return {k: v for k, v in (("개정", acts), ("조문", out), ("별표", annexes)) if v}


def unit_key(name: str) -> tuple[list[int], str]:
    return [int(x) for x in re.findall(r"\d+", name)], name


# ── 조회 ──────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def data() -> dict:
    """기준일은 원본을 받은 날이다. 그보다 앞선 날의 상태는 알 수 없다."""
    return L.load_json(PENDING_FILE) if PENDING_FILE.exists() else {"기준일": "", "파일": {}}


def load() -> dict:
    return data()["파일"]


def today() -> str:
    return datetime.now(L.KST).date().isoformat()


def state(file: str, jo: str, on: str | None = None) -> dict | None:
    """on(기본: 오늘)에 아직 시행되지 않은 개정이 섞인 조문이면 그 내용을, 아니면 None을 준다.

    현행본문: laws/ 본문 대신 읽어야 할 현재 시행 중인 글. ""이면 아직 없는 조문.
              시행 중인 개정과 시행 전 개정이 겹쳐 특정할 수 없으면 None.
    현행제목: 지금의 조문 제목이 laws/와 다르면 그 제목, 같으면 None.
    """
    on = on or today()
    chain = load().get(file, {}).get("조문", {}).get(jo, [])
    first = next((k for k, s in enumerate(chain) if max(s["시행"]) > on), None)
    if first is None:
        return None
    rest = chain[first:]
    clean = all(min(s["시행"]) > on for s in rest)
    return {
        "시행예정": [{"시행일자": d, "범위": scope, "공포일자": s["공포일자"], "공포번호": s["공포번호"]}
                 for s in rest for d, scope in s["시행"].items() if d > on],
        "현행본문": rest[0]["직전본문"] if clean else None,
        "현행제목": rest[0].get("직전제목") if clean else None,
    }


def in_force(text: str, jo: str, hang: str, ho: str) -> bool:
    """시행 중인 본문(text)에 이 항ㆍ호가 있는가"""
    paras = [p for a in L.parse_articles(f"##### {jo}\n\n{text}") for p in a.paras
             if not hang or p.label == hang or (hang == "제1항" and not p.no)]
    return any(not ho or any(i.no == ho for i in p.items) for p in paras)


def upcoming(file: str, jo: str, hang: str = "", ho: str = "", on: str | None = None) -> dict:
    """이 조문이나 그 항('제1항')ㆍ호('3', '9의2')에 남은 개정. 없으면 {}.

    시행예정: 남은 시행일자 목록
    신설: 시행 중인 본문에 아직 없으면 True
    """
    st = state(file, jo, on)
    unit = hang + (label((None, ho)) if ho else "")

    def touches(scope: list[str]) -> bool:
        if not scope or not unit:
            return True
        if ho:                          # 항의 머리글이 바뀌면 그 아래 호도 영향을 받는다
            return unit in scope or (hang or "본문") in scope
        return any(re.match(re.escape(unit) + r"(?!\d)", x) for x in scope)

    dates = sorted({s["시행일자"] for s in st["시행예정"] if touches(s["범위"])}) if st else []
    if not dates:
        return {}
    now = st["현행본문"]
    absent = now == "" or bool(now and unit) and not in_force(now, jo, hang, ho)
    return {"시행예정": dates, **({"신설": True} if absent else {})}


def annex_state(file: str, name: str, body: str = "", on: str | None = None) -> list[str]:
    """on에 아직 시행되지 않은 개정이 들어 있을 수 있는 별표면 남은 시행일자 목록.

    부칙이 별표를 직접 가리키는 경우와, 별표 본문(body) 첫머리의 개정일이 시행 전 개정의 공포일인 경우를 본다.
    """
    on = on or today()
    entry = load().get(file, {})
    dates = {s["시행일자"] for s in entry.get("별표", {}).get(name, [])}
    head = re.search(r"<개정\s*([\d.,\s]+)>", body[:3000])
    amended = {f"{y}-{int(m):02d}-{int(d):02d}"
               for y, m, d in re.findall(r"(\d{4})\.\s*(\d+)\.\s*(\d+)", head.group(1) if head else "")}
    for act in entry.get("개정", []):
        if act["공포일자"] in amended:
            dates.update(act["시행일자"])
    return sorted(d for d in dates if d > on)
