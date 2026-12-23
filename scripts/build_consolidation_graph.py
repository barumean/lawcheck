#!/usr/bin/env python3
"""laws/ 원문에서 인허가 의제 조항을 찾아 의제 관계 그래프를 만든다.

출력
  data/consolidations.json                   의제 조항 위치 목록 (가벼운 색인)
  curated/consolidations/graph.json          의제 조항(항 단위) → 의제되는 인허가
  curated/consolidations/reverse-index.json  인허가 근거 조문 → 이를 의제해 주는 조항
  curated/consolidations/graph.md            사람이 읽는 요약

조항을 찾는 방법
  조문 제목에 '의제'가 없는 의제 조항이 많다(건축법 제11조, 택지개발촉진법 제11조 등).
  그래서 제목이 아니라 본문의 "… 받은 것으로 본다" 문장을 항 단위로 읽는다.
  문장 형태만으로 가릴 수 없는 조항은 data/deeming-overrides.tsv에 이유와 함께 적는다.

유형
  인허가    주된 승인ㆍ허가를 받으면 다른 인허가를 받은 것으로 봄
  지역지정  지구지정ㆍ계획승인 고시로 용도지역ㆍ지구단위계획구역 등이 결정된 것으로 봄
  사업인정  지구지정ㆍ계획승인 고시로 토지보상법상 사업인정(수용권)이 있은 것으로 봄
  통합심의  통합심의를 거치면 개별 위원회 심의를 거친 것으로 봄
  준공      준공ㆍ사용승인ㆍ등록 단계에서 다른 검사ㆍ신고 등을 받은 것으로 봄
  역방향    다른 법률의 승인 등을 받으면 이 법의 인허가를 받은 것으로 봄
  준용      다른 의제 조항을 준용함 (항목은 준용대상 조항을 볼 것)
  절차      제목에 '의제'가 있으나 목록이 없는 조항 (일괄협의회, 의제 기준ㆍ효과 등)
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import lawlib as L

OUT_DIR = L.CURATED_DIR / "consolidations"
OVERRIDE_FILE = L.DATA_DIR / "deeming-overrides.tsv"
COMP_LAW = "공익사업을 위한 토지 등의 취득 및 보상에 관한 법률"
PLAN_LAW = "국토의 계획 및 이용에 관한 법률"
KINDS = ("인허가", "지역지정", "사업인정", "통합심의", "준공", "역방향", "준용", "절차")

SEEN = r"(?:본다|보며|보고|보아)"
DEEM = rf"(?:것으로|고시로|인정으로|승인\"?으로) {SEEN}"
DEEM_RE = re.compile(DEEM)
DONE = r"(?:받은|한|있은|있는|있었던|얻은|된)"          # '것으로 본다' 바로 앞의 서술어
PERMIT = r"(?:인ㆍ허가|인가|허가|승인|신고|면허|협의|지정|결정|등록|해제|자격증명|검인)"
COMPLETION = r"(?:준공검사|준공인가|준공에 관한 검사|사용검사|사용승인)"
ZONE = (r"(?:도시지역|주거지역|용도지역|지구단위계획|도시ㆍ군관리계획|도시ㆍ군기본계획|기본계획|"
        r"보전산지|구역|지구|단지|지역)")
OWN_LIST_RE = re.compile(r"(?<!조)(?<!조의\d)제(\d+)항 각 호")       # 같은 조 다른 항의 목록
TITLE_RE = re.compile(r"(?<!심)(?<!협)의제(?!외)")
AMEND_RE = re.compile(r"\s*<(?:개정|신설|전문개정|종전)[^>]*>")
ANNEX_ITEM_RE = re.compile(r"^(\d+(?:의\d+)?)\.\s+(.*)$")
# 문장에서 요건 부분("… 승인을 받은 경우에는 ")을 걷어내고 결과 부분만 남길 때 쓴다
TRIGGER_RE = re.compile(r"^.*(?:경우에는|경우|때에는|때에|때|하면|받으면|되면|날부터|날에|대하여는|대해서는)\s", re.S)

LINK = r"(?:\s|ㆍ|,|및|또는|와|과|같은 조|단서|본문|전단|후단)*"      # 조문 나열을 잇는 말
RESET_RE = re.compile(r"다만,|이 경우|경우에는|때에는|(?:경우|때|하면)\s|관하여는|불구하고")
REF_RE = re.compile(
    r"「(?P<law>[^」]+)」(?P<lsuf>\s*시행령|\s*시행규칙)?"
    r"|(?P<same>같은 법)(?P<ssuf>\s*시행령|\s*시행규칙)?"
    r"|(?P<own>이 법)(?!\s*시행)"
    r"|(?P<jo>제\d+조(?:의\d+)?)|제(?P<hang>\d+)항|(?P<ho>제\d+호)"
    r"|(?P<rs>부터)|(?P<re>까지)|(?P<po>\()|(?P<pc>\))")


# ── 문장 다루기 ────────────────────────────────────────────────

def clean(text: str) -> str:
    return AMEND_RE.sub("", text).strip()


def sentences(text: str) -> list[str]:
    """문장 분리. 괄호 안의 마침표('…한다. 이하 같다')에서는 자르지 않는다."""
    text = clean(text)
    out, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "\n" or (ch == " " and depth == 0 and text[i - 2:i] == "다."):
            out.append(text[start:i])
            start, depth = i + 1, 0
    out.append(text[start:])
    return [s.strip() for s in out if s.strip()]


def strip_parens(text: str) -> str:
    """괄호 안 설명을 지운다. '포함한다'는 의제 범위를 넓히므로 남긴다."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                out.append(text[start:i])
                start = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0:
                inner = text[start:i + 1]
                if "포함" in inner and "제외" not in inner:
                    out.append(inner)
                start = i + 1
    out.append(text[start:])
    return "".join(out)


# ── 조문 인용 해석 ──────────────────────────────────────────────

@dataclass
class Ref:
    law: str
    jo: str = ""                                    # 빈 문자열이면 법령 이름만 언급
    hangs: list[int] = field(default_factory=list)  # 비어 있으면 조 전체
    pos: int = 0
    has_ho: bool = False


class Corpus:
    """수록 법령 전체. 법령명 정규화와 '제3조부터 제7조까지' 펼치기에 쓴다."""

    def __init__(self) -> None:
        self.files = []                          # (디렉토리, 경로, 법령명, 조문들)
        self.titles: dict[str, str] = {}         # 정규화 이름 → 정식 법령명
        self.order: dict[str, list[str]] = {}
        for _, name in L.load_law_list():
            for path in L.law_files(name):
                meta, arts = L.read_law(path)
                self.files.append((name, path, meta["제목"], arts))
                self.titles.setdefault(L.norm(meta["제목"]), meta["제목"])
                self.order.setdefault(meta["제목"], [a.jo for a in arts.values() if not a.deleted])

    def official(self, name: str) -> str:
        """본문에 적힌 법령명 → 현재 수록본의 정식 이름 (옛 이름도 연결). 미수록 법령은 그대로 둔다."""
        name = re.sub(r"\s+", " ", name).replace("·", "ㆍ").strip()
        key = L.norm(name)
        return self.titles.get(key) or self.titles.get(L.law_names().get(key, ""), name)

    def between(self, law: str, a: str, b: str) -> list[str]:
        """a와 b 사이(양끝 제외)의 조문."""
        lo, hi = L.jo_key(a), L.jo_key(b)
        if law in self.order:
            return [j for j in self.order[law] if lo < L.jo_key(j) < hi]
        return [f"제{n}조" for n in range(lo[0] + 1, hi[0])] if hi[0] - lo[0] < 30 else []


def find_refs(text: str, own: str, corpus: Corpus, listed: bool = False) -> list[Ref]:
    """본문의 조문 인용. '같은 법', '이 법', 범위(부터~까지), 괄호를 해석한다.

    법령명 없는 '제N조'는 원칙적으로 이 법(own)의 조문이다. 다만 의제 목록의 호(listed)에는
    「X법」 제A조에 따른 …, 제B조에 따른 …처럼 앞 법령을 이어 쓰는 예가 있어, 괄호나 '다만' 뒤가
    아니면 앞 법령의 조문으로 읽는다.
    """
    refs: list[Ref] = []
    law = outer = own
    stack: list[tuple[str, str]] = []
    prev_end, open_range, paren = 0, None, False
    for m in REF_RE.finditer(text):
        kind = {"lsuf": "law", "ssuf": "same"}.get(m.lastgroup, m.lastgroup)
        gap = text[prev_end:m.start()]
        if kind == "po":
            stack.append((law, outer))
            paren = True
            continue
        if kind == "pc":
            if stack:
                law, outer = stack.pop()
            paren = False
            continue
        if kind == "law":
            outer = corpus.official(m.group("law"))
            law = outer + (f" {m.group('lsuf').strip()}" if m.group("lsuf") else "")
            refs.append(Ref(law, pos=m.start()))
        elif kind == "same":
            law = outer + (f" {m.group('ssuf').strip()}" if m.group("ssuf") else "")
        elif kind == "own":
            law = own
        elif kind == "jo":
            if not re.fullmatch(LINK, gap) and (not listed or paren or RESET_RE.search(gap)):
                law = own
            if open_range and open_range[0].law == law:
                refs += [Ref(law, j, pos=m.start()) for j in corpus.between(law, open_range[0].jo, m.group("jo"))]
            refs.append(Ref(law, m.group("jo"), pos=m.start()))
        elif kind == "hang" and refs and refs[-1].jo and re.fullmatch(LINK, gap):
            no = int(m.group("hang"))
            if open_range and open_range[1]:
                refs[-1].hangs += range(open_range[1] + 1, no)
            refs[-1].hangs.append(no)
        elif kind == "ho" and refs and not gap:
            refs[-1].has_ho = True
        elif kind == "rs" and refs and refs[-1].jo and not gap:
            open_range = (refs[-1], refs[-1].hangs[-1] if refs[-1].hangs else 0)
            prev_end = m.end()
            continue
        prev_end, paren = m.end(), False
        if kind not in ("law", "same", "own"):
            open_range = None
    return refs


def cited(refs: list[Ref], own: str) -> list[dict]:
    """인용 목록을 {법령, 조문[]} 형태로 묶는다."""
    out: list[dict] = []
    for r in refs:
        # '제2조제N호에 따른 …'은 정의 규정 인용이지 인허가 근거가 아니다
        if r.jo == "제2조" and r.has_ho:
            continue
        row = next((x for x in out if x["법령"] == r.law), None)
        if row is None:
            row = {"법령": r.law, "조문": []}
            out.append(row)
        if r.jo and r.jo not in row["조문"]:
            row["조문"].append(r.jo)
    # 다른 법령의 조문 인용이 있으면, 이름만 언급된 법령은 배경 설명으로 보고 버린다
    if any(x["조문"] and x["법령"] != own for x in out):
        out = [x for x in out if x["조문"]]
    return out


# ── 의제 문장 분류 ──────────────────────────────────────────────

def deemed_list(sentence: str) -> str | None:
    """'다음 각 호의 (인허가)를 받은 것으로 본다' 문장의 유형. 아니면 None."""
    s = strip_parens(sentence)
    m = re.search(rf"^(.*?)(다음 각 호|해당 각 호|별표에 따른)(?!.*해당 각 호)(.*?)것으로 {SEEN}", s)
    if not m:
        return None
    trigger, _, tail = m.groups()
    if re.search(r"심의를 거친 $", tail):
        return "통합심의"
    # 각 호가 의제 '대상'이 아니라 '요건'인 문장은 제외
    if re.match(rf"\s*의 어느 하나(?:에 해당하는|의)\s+(?!{PERMIT})", tail):
        return None
    if re.match(r"\s*의 어느 하나에 (?:해당하는 \S+ 받은 경우|규정된)", tail) or "위원회" in tail[:30]:
        return None
    if not re.match(rf"(?:의|에| )[^.]{{0,40}}?(?:{PERMIT}|{COMPLETION}|검사|처분|동의)|의 사항에 관하여|에 관하여", tail):
        return None
    if re.search(rf"{COMPLETION}|검사등|검사ㆍ", tail[:60]) or re.search(
            r"사용승인을 할 때|공사를 완료하고|완료한 자에 대하여|변경등록을 할 때|준공인가를 할 때", trigger):
        return "준공"
    return "인허가"


def deemed_inline(sentence: str, own: str, corpus: Corpus) -> dict[str, list[Ref]]:
    """호 목록 없이 문장 안에서 직접 의제하는 경우. {유형: 의제 대상 인용}"""
    s = strip_parens(sentence)
    if own != COMP_LAW and re.search(rf"사업(?=인정)(?!인정고시일)[^.]*{DEEM}", s):
        return {"사업인정": [Ref(COMP_LAW, "제20조"), Ref(COMP_LAW, "제22조")]}
    refs = find_refs(s, own, corpus)
    out: dict[str, list[Ref]] = {}
    seg_start = 0
    for m in DEEM_RE.finditer(s):
        trig = TRIGGER_RE.match(s[seg_start:m.start()])
        begin = seg_start + (trig.end() if trig else 0)
        clause = s[begin:m.start()].rstrip()
        foreign = [r for r in refs if begin <= r.pos < m.start() and r.law != own]
        kind = None
        if re.search(rf"{COMPLETION}[^.]*{DONE}$", clause) and re.search(r"의제되는|각 호|인ㆍ허가등에 따른", s):
            kind, foreign = "준공", []
        elif re.search(rf"(?:심의|검토|평가)[^.]*(?:거친|{DONE})$", clause) and ("통합심의" in s or foreign):
            kind = "통합심의"
        elif re.search(r"환원|폐지|관리기관", clause):
            kind = None
        elif re.search(rf"{ZONE}[^.]*(?:결정|지정|수립|승인|변경|해제|고시)[^.]*(?:{DONE}|수립의)$", clause) \
                and not re.search(rf"(?:허가|인가|면허|신고|등록)[을를] {DONE}$", clause):
            foreign = foreign or [r for r in refs if seg_start <= r.pos < m.start() and r.law != own]
            kind = "지역지정" if foreign else None
        elif re.search(rf"{PERMIT}[^.]*{DONE}$", clause) and (
                foreign or ("해당 인ㆍ허가" in clause and OWN_LIST_RE.search(s))):
            kind = "인허가"
        if kind:
            out.setdefault(kind, []).extend(foreign)
        seg_start = m.end()
    return out


def inline_items(kind, sentence, refs, own, art, make_items) -> tuple[list[dict], str]:
    """문장형 의제의 (항목, 비고)."""
    s = strip_parens(sentence)
    own_list = OWN_LIST_RE.search(s)
    if kind == "준공":
        base = re.findall(rf"({L.JO}(?:제\d+항)?)(?= 각 호|[^.,]{{0,30}}의제되는)", s)
        here = own_list or re.search(r"(?<!조)(?<!조의\d)제(\d+)항에 따라 의제되는", s)
        where = ", ".join(base) or (f"{art.jo}제{here.group(1)}항" if here else "")
        return [], (f"{where}에 따라 " if where else "") + "의제된 인허가의 준공검사ㆍ준공인가 등을 받은 것으로 봄"
    if own_list and not any(r.jo for r in refs):
        para = next((p for p in art.paras if p.no == int(own_list.group(1))), None)
        if para and para.items:
            return make_items((i.no, i.text) for i in para.items), f"목록은 {art.jo}{para.label} 각 호"
    return [{"호": "", "원문": sentence, "인용": cited(refs, own)}], ""


# ── 법령 파일 하나 읽기 ──────────────────────────────────────────

def load_overrides() -> dict[tuple[str, str], tuple[str, str, str]]:
    return {(file, where): (kind, refs, why) for file, where, kind, refs, why in L.read_tsv(OVERRIDE_FILE)}


def annex_items(law_dir: str, stem: str) -> list[tuple[str, str]]:
    path = L.CURATED_DIR / "annexes" / law_dir / f"{stem}-별표.md"
    if not path.exists():
        return []
    return [m.groups() for m in map(ANNEX_ITEM_RE.match, path.read_text(encoding="utf-8").splitlines()) if m]


def scan_file(law_dir, path, own, articles, corpus, overrides, used) -> list[dict]:
    found: list[dict] = []

    def add(art, para, kind, basis, items, note=""):
        found.append({
            "법령": own, "파일": f"laws/{law_dir}/{path.name}", "조문": art.jo,
            "항": para.label if para else "", "조문제목": art.title, "유형": kind,
            "줄": para.line if para else art.line, "요건": basis,
            "항목수": len(items), "항목": items, **({"비고": note} if note else {})})

    def make_items(pairs) -> list[dict]:
        out = []
        for no, text in pairs:
            text = clean(text)
            if not text.startswith("삭제"):
                out.append({"호": no, "원문": text, "인용": cited(find_refs(strip_parens(text), own, corpus, listed=True), own)})
        return out

    for art in articles.values():
        if art.deleted or "공무원" in art.title:
            continue
        hit = False
        for para in art.paras:
            deemed = [s for s in sentences(para.text) if DEEM_RE.search(s)]
            if not deemed:
                continue
            key = (f"{law_dir}/{path.name}", art.jo + para.label)
            if key in overrides:
                kind, where, why = overrides[key]
                used.add(key)
                hit = True
                if kind != "제외":
                    items = [{"호": "", "원문": deemed[0], "인용": cited(find_refs(where, own, corpus), own)}]
                    add(art, para, kind, deemed[0], items, why)
                continue
            if path.stem != "법률":        # 의제는 법률에 근거가 있어야 한다
                continue
            seen: set[str] = set()
            for s in deemed:
                kind = deemed_list(s)
                if kind and "별표에 따른" in s:
                    items = make_items(annex_items(law_dir, path.stem))
                    results = {kind: (items, "의제 목록은 별표에 있음" + (
                        "" if items else " (curated/annexes/에 별표 본문이 없음)"))}
                elif kind and para.items:
                    results = {kind: (make_items((i.no, i.text) for i in para.items), "")}
                else:
                    results = {k: inline_items(k, s, refs, own, art, make_items)
                               for k, refs in deemed_inline(s, own, corpus).items()}
                for k, (items, note) in results.items():
                    if k not in seen:
                        seen.add(k)
                        add(art, para, k, s, items, note)
                        hit = True
        if not hit and TITLE_RE.search(art.title):
            add(art, None, "절차", "", [], "의제 목록이 없는 조항 (절차ㆍ기준ㆍ효과 규정)")
    return found


def scan_mutatis(corpus: Corpus, graph: list[dict]) -> list[dict]:
    """의제 조항을 준용하는 항을 찾는다 ('… 관하여는 제21조부터 제26조까지를 준용한다').

    지구 안 행위허가에 국토계획법 제57조~제60조ㆍ제62조를 준용하는 정형 문구는 뺀다.
    """
    base = defaultdict(list)
    for g in graph:
        if g["유형"] not in ("절차", "역방향"):
            base[(g["법령"], g["조문"])].append(g)
    known = {(g["파일"], g["조문"], g["항"]) for g in graph}
    out = []
    for law_dir, path, own, articles in corpus.files:
        if path.stem != "법률":
            continue
        for art in articles.values():
            for para in [] if art.deleted else art.paras:
                file = f"laws/{law_dir}/{path.name}"
                if (file, art.jo, para.label) in known:
                    continue
                for s in sentences(para.text):
                    flat = strip_parens(s)
                    refs, targets, begin = find_refs(flat, own, corpus), [], 0
                    for m in re.finditer(r"준용(?:한다|하며|하고)", flat):
                        # '~에 관하여는 (준용할 조문)을 준용한다'에서 준용할 조문 쪽만 본다
                        cut = max((x.end() for x in re.finditer(
                            r"(?:관하여는|관하여|대하여는|대해서는|관해서는|경우에는|때에는)\s", flat[begin:m.start()])),
                            default=0) + begin
                        for r in refs:
                            if not cut <= r.pos < m.start() or (r.law == own and r.jo == art.jo):
                                continue
                            for g in base.get((r.law, r.jo), []):
                                no = int(g["항"][1:-1]) if g["항"] else 0
                                row = {"법령": g["법령"], "조항": g["조문"] + g["항"], "유형": g["유형"]}
                                if (not r.hangs or no in r.hangs) and row not in targets and not (
                                        own != PLAN_LAW and (g["법령"], g["조문"]) == (PLAN_LAW, "제62조")):
                                    targets.append(row)
                        begin = m.end()
                    if targets:
                        out.append({"법령": own, "파일": file, "조문": art.jo, "항": para.label,
                                    "조문제목": art.title, "유형": "준용", "줄": para.line, "요건": s,
                                    "항목수": 0, "항목": [], "준용대상": targets})
                        break
    return out


# ── 출력 ──────────────────────────────────────────────────────

def count_hosts(rows: list[dict]) -> int:
    """인허가를 의제해 주는 조항 수. 같은 항의 여러 호는 하나로 센다."""
    return len({(r["모법령"], r["모조문"]) for r in rows if r["유형"] == "인허가"})


def build_reverse(graph: list[dict]) -> dict:
    reverse = defaultdict(list)
    for g in graph:
        for item in g["항목"]:
            foreign = [r for r in item["인용"] if r["법령"] != g["법령"]]
            # 다른 법령 인용이 섞인 항목에서 이 법 조문은 설명일 뿐이므로 뺀다
            for ref in foreign or item["인용"]:
                for key in [f"{ref['법령']} {jo}" for jo in ref["조문"]] or [ref["법령"]]:
                    row = {"모법령": g["법령"], "모조문": g["조문"] + g["항"],
                           "조문제목": g["조문제목"], "호": item["호"], "유형": g["유형"]}
                    if row not in reverse[key]:
                        reverse[key].append(row)
    return dict(sorted(reverse.items(), key=lambda kv: (-count_hosts(kv[1]), kv[0])))


def render_md(graph: list[dict], reverse: dict) -> str:
    kinds = {k: [g for g in graph if g["유형"] == k] for k in KINDS}

    def outer(g):
        return ", ".join(sorted({r["법령"] for it in g["항목"] for r in it["인용"] if r["법령"] != g["법령"]}))

    def table(head, rows):
        return ["", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + [
            "| " + " | ".join(str(c).replace("|", "／").replace("\n", " ") for c in r) + " |" for r in rows]

    md = ["# 인허가 의제 관계 요약", "",
          "`scripts/build_consolidation_graph.py`가 laws/ 원문에서 자동 생성한다. 직접 고치지 말 것.",
          "호별 원문과 요건은 `graph.json`, 반대 방향 조회는 `reverse-index.json`에 있다.", "",
          "## 자주 의제되는 인허가 (상위 40)", "",
          "이 인허가를 받은 것으로 봐 주는 '인허가' 유형 조항의 수다."]
    md += table(("근거 조문", "의제해 주는 조항 수"), [(k, count_hosts(v)) for k, v in list(reverse.items())[:40]])
    for kind, title in (("인허가", "인허가 의제"), ("준공", "준공ㆍ사용승인ㆍ등록 단계의 의제")):
        md += ["", f"## {title}"] + table(
            ("법령", "조항", "조문제목", "항목 수", "인용 법령 / 비고"),
            [(g["법령"], g["조문"] + g["항"], g["조문제목"], g["항목수"] or "-",
              " — ".join(x for x in (outer(g), g.get("비고", "")) if x)) for g in kinds[kind]])
    for kind, title in (("지역지정", "지구지정ㆍ계획승인 고시로 결정된 것으로 보는 용도지역ㆍ계획"),
                        ("사업인정", "사업인정 의제 (수용권 발생 시점)"),
                        ("통합심의", "통합심의로 거친 것으로 보는 심의"),
                        ("역방향", "다른 법률의 승인으로 이 법의 인허가를 받은 것으로 보는 조항")):
        md += ["", f"## {title}"] + table(
            ("법령", "조항", "본문"), [(g["법령"], g["조문"] + g["항"], g["요건"]) for g in kinds[kind]])
    md += ["", "## 의제 조항을 준용하는 조항"] + table(
        ("법령", "조항", "조문제목", "준용 대상"),
        [(g["법령"], g["조문"] + g["항"], g["조문제목"], ", ".join(
            ("" if t["법령"] == g["법령"] else f"「{t['법령']}」 ") + f"{t['조항']}({t['유형']})" for t in g["준용대상"]))
         for g in kinds["준용"]])
    md += ["", "## 의제 절차ㆍ기준 조항 (목록 없음)"] + table(
        ("법령", "조문", "조문제목"), [(g["법령"], g["조문"], g["조문제목"]) for g in kinds["절차"]])
    return "\n".join(md) + "\n"


def report_changes(old: list[dict], new: list[dict]) -> None:
    """직전 그래프와 비교해 생기거나 사라진 의제 조항을 알린다 (법령 개정 확인용)."""
    def index(graph):
        return {(g["법령"], g["조문"] + g["항"], g["유형"]): [i["원문"] for i in g["항목"]] for g in graph}
    a, b = index(old), index(new)
    for tag, keys in (("추가", b.keys() - a.keys()), ("삭제", a.keys() - b.keys()),
                      ("내용 변경", {k for k in a.keys() & b.keys() if a[k] != b[k]})):
        for law, where, kind in sorted(keys):
            print(f"  의제 조항 {tag}: {law} {where} ({kind})")


def main() -> int:
    corpus, overrides, used = Corpus(), load_overrides(), set()
    graph = []
    for law_dir, path, own, articles in corpus.files:
        graph += scan_file(law_dir, path, own, articles, corpus, overrides, used)
    graph += scan_mutatis(corpus, graph)
    order = {f"laws/{d}/{p.name}": i for i, (d, p, _, _) in enumerate(corpus.files)}
    graph.sort(key=lambda g: (order[g["파일"]], g["줄"], KINDS.index(g["유형"])))
    reverse = build_reverse(graph)

    old = L.load_json(OUT_DIR / "graph.json") if (OUT_DIR / "graph.json").exists() else []
    L.dump_json(OUT_DIR / "graph.json", graph)
    L.dump_json(OUT_DIR / "reverse-index.json", reverse)
    L.dump_json(L.DATA_DIR / "consolidations.json", [
        {k: g[k] for k in ("법령", "파일", "조문", "항", "조문제목", "유형", "항목수")} for g in graph])
    (OUT_DIR / "graph.md").write_text(render_md(graph, reverse), encoding="utf-8")

    by_kind = Counter(g["유형"] for g in graph)
    print(f"의제 조항 {len(graph)}개 ({', '.join(f'{k} {by_kind[k]}' for k in KINDS if by_kind[k])}), "
          f"의제 항목 {sum(g['항목수'] for g in graph)}개, 근거 조문 {len(reverse)}종")
    if any("준용대상" in g for g in old):
        report_changes(old, graph)
    for key in sorted(overrides.keys() - used):
        print(f"경고: deeming-overrides.tsv의 {' '.join(key)}을(를) 원문에서 찾지 못함", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
