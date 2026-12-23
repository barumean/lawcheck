#!/usr/bin/env python3
"""인허가 법령 통합 조회.

사용법
  python scripts/lookup.py 산지전용                 인허가명ㆍ조문 제목ㆍ별표 제목에서 찾기 (없으면 본문에서 찾기)
  python scripts/lookup.py "산지관리법 제14조"       조문 본문, 하위법령, 별표, 의제 관계
  python scripts/lookup.py "국토계획법 시행령 51조"   약칭과 '제' 생략 가능 (약칭: data/aliases.tsv)
  python scripts/lookup.py "농지법 시행령 별표 1"     별표 (번호를 빼면 그 법령의 별표 목록)
  python scripts/lookup.py 사도법                   법령 개요

옵션
  --json   줄이지 않은 전체 결과를 JSON으로 출력
  --all    긴 목록과 본문을 줄이지 않고 출력

본문은 기준일에 시행 중인 조문(laws/)이다. 공포됐지만 그때 시행 전인 개정은 laws-pending/에서 찾아
'개정예정'으로 따로 보여준다. 종료 코드: 0 찾음 / 1 찾지 못함

MCP 등 다른 프로그램에서는 query(), search(), article(), law()를 부르면 된다. 모두 dict를 돌려준다.
표준 라이브러리만 사용한다. 저장소 파일을 수정하지 않는다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import annexes  # noqa: E402
import lawlib as L  # noqa: E402

PENDING_DIR = L.ROOT / "laws-pending"
GRAPH_DIR = L.CURATED_DIR / "consolidations"
DIRECT = 40      # 본문 첫 40자 안에서 상위 조문을 인용하면 그 조문의 위임을 받은 것으로 본다
ARTICLE_RE = re.compile(r"^(?P<law>.+?)\s*제?\s*(?P<no>\d+조(?:의\s*\d+)?)(?:\s*제?\s*\d+(?:의\d+)?[항호].*)?$")
ANNEX_RE = re.compile(r"^(?P<law>.+?)\s*별표\s*(?P<no>\d+(?:의\s*\d+)?)?$")
MARK_RE = re.compile(r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]")      # 개정 표시


# ── 자료 ──────────────────────────────────────────────────────────

graph = lru_cache(maxsize=1)(lambda: L.load_json(GRAPH_DIR / "graph.json"))
permits = lru_cache(maxsize=1)(lambda: L.load_json(L.DATA_DIR / "permits.json"))
pending = lru_cache(maxsize=1)(lambda: L.load_json(PENDING_DIR / "articles.json"))
base_date = lru_cache(maxsize=1)(lambda: L.load_json(L.CURATED_DIR / "screening" / "law-status.json")["기준일"])


def current(name: str) -> str:
    """법령명을 지금 쓰는 이름(디렉토리명)으로 바꾼다. 수록되지 않은 법령은 띄어쓰기만 없앤다."""
    key = L.norm(name)
    return L.law_names().get(key, key)


@lru_cache(maxsize=1)
def reverse() -> dict[tuple[str, str], list[dict]]:
    """(법령, 인허가 근거 조문) → 의제해 주는 조항들. 법령이 옛 이름으로 인용한 것도 지금 이름으로 모은다."""
    out: dict = {}
    for key, hosts in L.load_json(GRAPH_DIR / "reverse-index.json").items():
        name, jo = key.rsplit(" ", 1)
        out.setdefault((current(name), jo), []).extend(hosts)
    return out


@lru_cache(maxsize=1)
def delegations() -> dict[tuple[str, str], list[list[str]]]:
    """(법령 디렉토리, 법률 조문) → [[시행령|시행규칙, 조문]]"""
    return {(d["법"], d["조"]): [x.split("(")[0].split("/") for x in d["연결"]]
            for d in L.load_json(L.CURATED_DIR / "lawcode" / "delegations.json")}


def today() -> str:
    return datetime.now(L.KST).date().isoformat()


def rel(path: Path) -> str:
    return path.relative_to(L.ROOT).as_posix()


def key_of(path: Path) -> str:
    """laws-pending/articles.json의 키 (법령/파일.md)"""
    return f"{path.parent.name}/{path.name}"


# ── 시행 전 개정 ──────────────────────────────────────────────────

def units(a: L.Article | None) -> dict[str, str]:
    """조문을 항ㆍ호로 나눈다. {"제1항제2호": 글}. 개정 표시는 뺀다."""
    if a is None or a.deleted:
        return {}
    out = {"제목": a.title}
    for p in a.paras:
        out[p.label or "본문"] = p.text
        for i in p.items:
            no, _, sub = i.no.partition("의")
            out[f"{p.label}제{no}호" + (f"의{sub}" if sub else "")] = i.text
    return {k: MARK_RE.sub("", v).strip() for k, v in out.items()}


@lru_cache(maxsize=None)
def amendment(path: Path, jo: str) -> dict | None:
    """기준일에 시행 전인 이 조의 개정 {"시행일", "구분": 신설|개정|삭제, "바뀌는곳": [{"위치", "개정후"}], "파일", "본문"}"""
    days = pending().get(key_of(path), {}).get(jo)
    if not days:
        return None
    later = PENDING_DIR / key_of(path)
    new = L.read_law(later)[1].get(jo)
    a, b = units(L.read_law(path)[1].get(jo)), units(new)
    diff = [{"위치": k, "개정후": b.get(k, "")} for k in dict.fromkeys([*a, *b])
            if re.sub(r"\s", "", a.get(k, "")) != re.sub(r"\s", "", b.get(k, ""))]
    if not diff:                                          # 개정 표시만 다르다
        return None
    kind = "신설" if not a else "개정" if b else "삭제"
    out = {"시행일": days, "구분": kind, "바뀌는곳": diff if kind == "개정" else [], "파일": rel(later),
           "본문": new.text if b else ""}
    if days[0] <= today():
        out["동기화필요"] = True                          # 기준일 뒤에 시행일이 지났다
    return out


def upcoming(path: Path, jo: str) -> dict:
    """목록에 붙이는 짧은 표시"""
    plan = amendment(path, jo)
    return {"개정예정": {k: plan[k] for k in ("시행일", "구분", "동기화필요") if k in plan}} if plan else {}


@lru_cache(maxsize=None)
def articles_of(path: Path) -> dict[str, tuple[Path, L.Article]]:
    """{조문: (실린 파일, 조문)}. 시행 전인 신설 조문은 laws-pending/의 것을 뒤에 더한다."""
    out = {jo: (path, a) for jo, a in L.read_law(path)[1].items() if not a.deleted}
    for jo in pending().get(key_of(path), {}):
        a = L.read_law(PENDING_DIR / key_of(path))[1].get(jo)
        if jo not in out and a and not a.deleted:
            out[jo] = (PENDING_DIR / key_of(path), a)
    return out


# ── 이름 해석 ─────────────────────────────────────────────────────

def resolve(text: str) -> tuple[list[str], str]:
    """'국토계획법 시행령' → (['국토의계획및이용에관한법률'], '시행령'). 여럿이면 후보 전부."""
    key = L.norm(text)
    kind = "법률"
    m = re.search(r"(시행령|시행규칙)$", key)
    if m:
        kind, key = m.group(1), key[:m.start()]
    names = L.law_names()
    if key in names:
        return [names[key]], kind
    return (sorted({d for n, d in names.items() if key in n}) if len(key) >= 2 else []), kind


# ── 조문 ──────────────────────────────────────────────────────────

def annexes_of(path: Path) -> list[dict]:
    """법령 파일의 별표 목록. 본문을 보관한 별표는 "본문"에 그 파일을 적는다."""
    meta, _ = L.read_law(path)
    out = []
    for att in meta.get("첨부파일", []):
        if att["별표구분"] != "별표" or att["제목"].startswith("삭제"):
            continue
        name = annexes.label_of(att)
        a = {"법령": meta["제목"], "별표": name, "제목": att["제목"], "본문": None,
             "PDF링크": att.get("PDF링크") or att["파일링크"]}
        saved = annexes.saved(path, name)
        if saved:
            a["본문"] = rel(saved[0])
            if saved[1] not in (att["파일링크"], att.get("PDF링크")):
                a["저장본"] = "법령이 개정되기 전 파일"
        out.append(a)
    return out


def points_to(text: str, jo: str, prefix: str = "") -> int:
    """text가 '법 제14조'처럼 이 조문을 처음 가리키는 위치. 없으면 -1. prefix가 없으면 '법/영' 없이 적힌 자기 조문."""
    head = rf"(?<![가-힣])(?<!같은 ){prefix} ?" if prefix else r"(?<![가-힣] )(?<![가-힣])"
    m = re.search(head + jo + r"(?!의\d)", text)
    return m.start() if m else -1


def subordinate(path: Path, jo: str) -> list[tuple[Path, L.Article]]:
    """이 조문을 인용하거나 위임받은 하위법령 조문. 첫머리에서 인용한 조문이 앞에 온다."""
    word = {"법률": "법", "시행령": "영"}.get(path.stem)
    if not word:
        return []
    linked = delegations().get((path.parent.name, jo), []) if word == "법" else []
    out = []
    for f in L.law_files(path.parent.name):
        if L.kind_order(f) <= L.kind_order(path):
            continue
        kind = L.KINDS[L.kind_order(f)]
        for a in L.read_law(f)[1].values():
            at = points_to(a.text, jo, word)
            if at >= 0 or [kind, a.jo] in linked:
                out.append((not 0 <= at <= DIRECT, f, a))
    return [(f, a) for _, f, a in sorted(out, key=lambda x: x[0])]


def brief(path: Path, jo: str) -> dict:
    src, a = articles_of(path)[jo]
    return {"법령": L.read_law(path)[0]["제목"], "조문": jo, "제목": a.title, "파일": rel(src), "줄": a.line, **upcoming(path, jo)}


def deemed_by(law: str, jo: str) -> list[dict]:
    """이 허가를 받은 것으로 보게 해 주는 조항들"""
    where = {(e["법령"], e["조문"] + e.get("항", "")): e for e in graph()}
    groups: dict[tuple, dict] = {}
    for r in reverse().get((current(law), jo), []):
        host = (r["모법령"], r["모조문"])
        e = where[host]
        path = L.ROOT / e["파일"]
        # 항 번호는 본문에서 찾은 의제에만 있다. 없으면 그 조의 어느 항이든 같은 호가 바뀌면 표시한다.
        hang = f"제{L.CIRCLED[e['항']]}항" if e.get("항") else ""
        listed = r["호"] != "본문"                         # 본문: 호 목록이 아니라 한 문장으로 된 의제
        no, _, sub = r["호"].partition("의")
        ho = f"제{no}호" + (f"의{sub}" if sub else "") if listed else ""
        spot = hang + ho or "본문"
        plan = amendment(path, e["조문"])
        changed = [d["위치"] for d in plan["바뀌는곳"]] if plan else []
        hit = plan and (plan["구분"] == "삭제" or any(s == spot or listed and not hang and s.endswith(ho) for s in changed))
        g = groups.setdefault(host, {
            "모법령": r["모법령"], "모조문": r["모조문"], "조문제목": e["조문제목"], "유형": e["유형"], "호": [],
            "파일": e["파일"], "줄": L.read_law(path)[1][e["조문"]].line})
        if listed:
            g["호"].append(r["호"])
        if hit:
            g.update(upcoming(path, e["조문"]))
    return list(groups.values())


def article(path: Path, jo: str) -> dict | None:
    """조문 하나의 본문과 관련 정보. path는 laws/의 파일."""
    if jo not in articles_of(path):
        return None
    meta = L.read_law(path)[0]
    a = articles_of(path)[jo][1]
    out = {**brief(path, jo), "끝줄": a.end, "본문": a.text}
    plan = amendment(path, jo)
    if plan:
        out["개정예정"] = plan
    subs = subordinate(path, jo)
    out["하위법령"] = [brief(f, s.jo) for f, s in subs if s.jo in articles_of(f)]

    word = {"법률": "법", "시행령": "영"}.get(path.stem, "")
    related = [(path, jo), *((f, s.jo) for f, s in subs if 0 <= points_to(s.text, jo, word) <= DIRECT)]
    out["별표"] = []
    for f in dict.fromkeys(p for p, _ in related):
        for ann in annexes_of(f):
            tail = ann["제목"][ann["제목"].rfind("("):]
            if any(points_to(tail, j) >= 0 for p, j in related if p == f) or (
                    path.stem == "법률" and f != path and points_to(tail, jo, "법") >= 0):
                out["별표"].append(ann)

    out["의제받는경로"] = deemed_by(meta["제목"], jo)
    out["의제하는것"] = [{k: e[k] for k in ("항", "유형", "항목", "비고") if e.get(k)}
                    for e in graph() if e["법령"] == meta["제목"] and e["조문"] == jo]
    out["인허가명"] = [p["인허가명"] for p in permits() if p["파일"] == rel(path) and p["조문"] == jo]
    return out


# ── 법령 ──────────────────────────────────────────────────────────

def law(name: str) -> dict:
    """법령 개요. name은 디렉토리명."""
    paths = L.law_files(name)
    title = L.read_law(paths[0])[0]["제목"]
    out = {"법령": title, "카테고리": next(c for c, n in L.load_law_list() if n == name), "파일": []}
    for p in paths:
        meta = L.read_law(p)[0]
        out["파일"].append({"제목": meta["제목"], "파일": rel(p), "공포일자": meta["공포일자"], "시행일자": meta["시행일자"],
                          "조문수": sum(src == p for src, _ in articles_of(p).values()),
                          "개정예정": [{"조문": jo, **upcoming(p, jo)["개정예정"]}
                                   for jo in sorted(pending().get(key_of(p), {}), key=L.jo_key) if amendment(p, jo)]})
    out["인허가"] = [{k: p[k] for k in ("인허가명", "조문", "조문제목")} for p in permits() if p["파일"].split("/")[1] == name]
    out["의제조항"] = [{"조항": e["조문"] + e.get("항", ""), "제목": e["조문제목"], "유형": e["유형"], "항목수": e["항목수"]}
                   for e in graph() if e["파일"].split("/")[1] == name and e["항목수"]]
    out["별표"] = [a for p in paths for a in annexes_of(p)]
    return out


# ── 검색 ──────────────────────────────────────────────────────────

def search(text: str) -> dict:
    """낱말이 모두 들어간 인허가명ㆍ조문 제목ㆍ별표 제목을 찾는다. 하나도 없으면 본문에서 찾는다."""
    def hit(s: str) -> bool:
        return all(w in L.norm(s) for w in words)

    words = [w for w in map(L.norm, text.split()) if w]
    topic = [w for w in words if w != "별표"]             # '감면 별표'는 제목에 '감면'이 든 별표
    out: dict = {"인허가": [], "조문": [], "별표": [], "본문": []}
    if not words:
        return out
    for p in permits():
        if hit(p["인허가명"]) or hit(p["조문제목"]):
            out["인허가"].append({"이름": p["인허가명"], **article(L.ROOT / p["파일"], p["조문"])})
    shown = {(p["파일"], p["조문"]) for p in out["인허가"]}
    rows = [(p, jo, a) for _, name in L.load_law_list() for p in L.law_files(name) for jo, (_, a) in articles_of(p).items()]
    found = [(L.norm(a.title) != "".join(words), L.kind_order(p), len(a.title), p, jo)
             for p, jo, a in rows if hit(a.title) and (rel(p), jo) not in shown]
    out["조문"] = [brief(p, jo) for *_, p, jo in sorted(found, key=lambda x: x[:3])]
    out["별표"] = [x for p in dict.fromkeys(p for p, _, _ in rows) for x in annexes_of(p)
                 if topic and all(w in L.norm(x["제목"]) for w in topic)]
    if not (out["인허가"] or out["조문"] or out["별표"]):
        found = [(L.kind_order(p), -sum(L.norm(a.text).count(w) for w in words), p, jo) for p, jo, a in rows if hit(a.text)]
        out["본문"] = [brief(p, jo) for *_, p, jo in sorted(found, key=lambda x: x[:2])]
    return out


def query(text: str) -> dict:
    """질의를 해석해 결과를 준다. {"종류": 조문|별표|법령|검색|없음, "질의", "기준일", "결과", "안내"?}"""
    text = " ".join(text.split())

    def answer(kind: str, found=None, note: str = "") -> dict:
        out = {"종류": kind, "질의": text, "기준일": base_date()}
        if kind != "없음":
            out["결과"] = found
        return {**out, "안내": note} if note else out

    bare = re.sub(r"(시행령|시행규칙)$", "", L.norm(text))
    if bare in L.law_names():
        return answer("법령", law(L.law_names()[bare]))

    jo = ARTICLE_RE.match(text)
    m = jo or ANNEX_RE.match(text)
    names, kind = resolve(m.group("law")) if m else ([], "")
    if len(names) > 1:
        return answer("없음", note="법령을 하나로 정할 수 없습니다. 후보: " + ", ".join(names))
    if jo and not names:
        return answer("없음", note=f"수록되지 않은 법령입니다: {m.group('law')} (수록 목록: data/law-list.tsv)")
    if names:
        no = re.sub(r"\s", "", m.group("no") or "")
        files = L.law_files(names[0])
        if jo or kind != "법률":
            files = [p for p in files if p.stem.startswith(kind)]
        if jo:
            wanted = f"제{no}"
            found = [r for p in files for r in [article(p, wanted)] if r]
        else:
            wanted = L.annex_label("별표" + no)
            found = [a for p in files for a in annexes_of(p) if not no or a["별표"] == wanted]
            for a in found if no else []:
                if a["본문"]:
                    a["내용"] = annexes.body_of(L.ROOT / a["본문"])
        if not found:
            title = L.read_law(L.law_files(names[0])[0])[0]["제목"]
            return answer("없음", note=f"{title}{'' if kind == '법률' else ' ' + kind}에 {wanted}{'가' if jo else ' 항목이'} 없습니다.")
        exact = re.sub(r"(시행령|시행규칙)$", "", L.norm(m.group("law"))) in L.law_names()
        return answer("조문" if jo else "별표", found, "" if exact else
                      f"'{m.group('law')}'(이)라는 법령은 없습니다. 이름에 이 말이 들어간 법령을 보여줍니다.")

    found = search(text)
    if any(found.values()):
        return answer("검색", found)
    return answer("없음", note="인허가명ㆍ조문ㆍ별표ㆍ본문 어디에도 없습니다. 낱말을 줄이거나 띄어 써 보세요.")


# ── 화면 출력 ─────────────────────────────────────────────────────

class Printer:
    def __init__(self, full: bool):
        self.full = full

    def many(self, title: str, rows: list[str], limit: int) -> None:
        if not rows:
            return
        print(f"\n{title} ({len(rows)})")
        cut = rows if self.full else rows[:limit]
        for r in cut:
            print(f"  - {r}")
        if len(rows) > len(cut):
            print(f"  … 외 {len(rows) - len(cut)}개 (--all)")

    @staticmethod
    def mark(d: dict) -> str:
        plan = d.get("개정예정")
        if not plan:
            return ""
        if plan.get("동기화필요"):
            return f"  ⚠ {plan['시행일'][0]} 시행된 {plan['구분']}이 반영되지 않음 (scripts/sync.sh 필요)"
        return f"  ⚠ {', '.join(plan['시행일'])} {plan['구분']} 예정"

    def ref(self, d: dict) -> str:
        return f"{d['법령']} {d['조문']} ({d['제목']})  {d['파일']}:{d['줄']}{self.mark(d)}"

    @staticmethod
    def annex(a: dict) -> str:
        old = f"  ⚠ 저장본은 {a['저장본']}. 원문 확인: {a['PDF링크']}" if a.get("저장본") else ""
        return f"{a['법령']} {a['별표']} {a['제목']}  {a['본문'] or a['PDF링크']}{old}"

    def short(self, text: str, limit: int) -> str:
        text = text.replace("\n", " / ")
        return text if self.full or len(text) <= limit else text[:limit] + " …"

    def text(self, body: str, limit: int) -> bool:
        """본문을 출력한다. 줄이지 않고 다 보여줬으면 True."""
        lines = [x for x in body.splitlines() if x.strip()]
        cut = lines if self.full else lines[:limit]
        for x in cut:
            print("  " + self.short(x, 300))
        if len(lines) > len(cut):
            print(f"  … 외 {len(lines) - len(cut)}줄 (--all)")
        return len(lines) == len(cut)

    def article(self, d: dict, limit: int, name: str = "") -> None:
        print(f"\n■ {name + ' — ' if name else ''}{d['법령']} {d['조문']} ({d['제목'] or '제목 없음'})")
        print(f"  {d['파일']}:{d['줄']}-{d['끝줄']}")
        plan = d.get("개정예정")
        if plan:
            print(self.mark(d) + (". 아래 본문은 아직 시행 전이다" if plan["구분"] == "신설" and not plan.get("동기화필요") else ""))
        whole = self.text(d["본문"], limit)
        if plan:
            self.many(f"바뀌는 곳 — {', '.join(plan['시행일'])} 시행 ({plan['파일']})",
                      [f"{c['위치']}: {self.short(c['개정후'], 200) or '삭제'}" for c in plan["바뀌는곳"]], 12)
        self.many("하위법령", [self.ref(x) for x in d["하위법령"]], 8)
        self.many("별표", [self.annex(x) for x in d["별표"]], 6)
        for e in d["의제하는것"]:
            head = f"이 조항의 효과 [{e['유형']}] {d['조문']}{e.get('항', '')}"
            items = e.get("항목", [])
            if items and items[0]["호"] == "본문":
                print(f"\n{head}: " + ", ".join(f"{c['법령']} {'ㆍ'.join(c['조문'])}" for c in items[0]["인용"]))
            elif items and whole:                         # 위 본문에 이미 다 나와 있다
                print(f"\n{head}: 위 각 호 {len(items)}개")
            elif items:
                self.many(head, [f"{i['호']}호 {self.short(i['원문'], 160)}" for i in items], 12)
            else:
                print(f"\n{head}: {e.get('비고', '')}")
        rows = []
        for g in d["의제받는경로"]:
            ho = f" {'ㆍ'.join(g['호'])}호" if g["호"] else ""
            kind = "" if g["유형"] == "인허가의제" else f" [{g['유형']}]"
            rows.append(f"{g['모법령']} {g['모조문']}{ho} ({g['조문제목']}){kind}  {g['파일']}:{g['줄']}{self.mark(g)}")
        self.many("이 허가를 의제하는 조항", rows, 12)

    def law(self, d: dict) -> None:
        print(f"■ {d['법령']}  [{d['카테고리']}]")
        for f in d["파일"]:
            print(f"  {f['제목']}: 공포 {f['공포일자']}, 시행 {f['시행일자']}, 조문 {f['조문수']}개  {f['파일']}")
        self.many("인허가", [f"{p['인허가명']}  {p['조문']} ({p['조문제목']})" for p in d["인허가"]], 20)
        self.many("의제 조항", [f"{e['조항']} ({e['제목']}) [{e['유형']}] {e['항목수']}개 항목" for e in d["의제조항"]], 20)
        self.many("시행 전 개정", [f"{f['제목']} {x['조문']}{self.mark({'개정예정': x})}" for f in d["파일"] for x in f["개정예정"]], 10)
        self.many("별표", [self.annex(x) for x in d["별표"]], 10)

    def result(self, r: dict) -> None:
        if r.get("안내"):
            print(r["안내"])
        found = r.get("결과")
        if r["종류"] == "조문":
            for d in found:
                self.article(d, 60)
        elif r["종류"] == "별표":
            if len(found) > 1:
                self.many("별표", [self.annex(a) for a in found], 40)
            else:
                print(f"\n■ {self.annex(found[0])}")
                if found[0].get("내용"):
                    print(f"  PDF: {found[0]['PDF링크']}\n")
                    self.text(found[0]["내용"], 60)
        elif r["종류"] == "법령":
            self.law(found)
        elif r["종류"] == "검색":
            for d in found["인허가"]:
                self.article(d, 6, d["이름"])
            self.many("조문 제목에서 찾음", [self.ref(x) for x in found["조문"]], 15)
            self.many("별표 제목에서 찾음", [self.annex(x) for x in found["별표"]], 10)
            self.many("본문에서 찾음", [self.ref(x) for x in found["본문"]], 15)
        if found:
            print(f"\n기준일 {r['기준일']}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="인허가 법령 통합 조회", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("옵션")[0])
    ap.add_argument("질의", nargs="+")
    ap.add_argument("--json", action="store_true", help="줄이지 않은 전체 결과를 JSON으로 출력")
    ap.add_argument("--all", action="store_true", help="긴 목록과 본문을 줄이지 않고 출력")
    args = ap.parse_args()
    found = query(" ".join(args.질의))
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    else:
        Printer(args.all).result(found)
    return 1 if found["종류"] == "없음" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
