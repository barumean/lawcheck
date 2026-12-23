#!/usr/bin/env python3
"""인허가 법령 통합 조회.

사용법
  scripts/lookup.py 산지전용                 인허가명ㆍ조문 제목ㆍ별표 제목에서 찾기 (없으면 본문에서 찾기)
  scripts/lookup.py "산지관리법 제14조"       조문 본문, 하위법령, 별표, 의제 관계
  scripts/lookup.py "국토계획법 시행령 51조"   약칭과 '제' 생략 가능
  scripts/lookup.py "농지법 시행령 별표 1"     별표 (번호를 빼면 그 법령의 별표 목록)
  scripts/lookup.py 사도법                   법령 개요

옵션
  --json         줄이지 않은 전체 결과를 JSON으로 출력
  --all          긴 목록과 본문을 줄이지 않고 출력
  --on 날짜       그 날짜 기준으로 시행 전 개정을 판단 (기본: 오늘. 예: --on 2027-03-09)
                  원본을 받은 날보다 앞선 날짜는 조회할 수 없다

종료 코드: 0 찾음 / 1 찾지 못함

MCP 등 다른 프로그램에서는 query(), search(), article(), law()를 부르면 된다. 모두 dict를 돌려준다.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from functools import lru_cache
from pathlib import Path

import annexes
import lawlib as L
import pending

GRAPH_FILE = L.CURATED_DIR / "consolidations" / "graph.json"
REVERSE_FILE = L.CURATED_DIR / "consolidations" / "reverse-index.json"
PERMIT_FILE = L.DATA_DIR / "permits.json"
DIRECT = 40      # 본문 첫 40자 안에서 상위 조문을 인용하면 그 조문의 위임을 받은 것으로 본다
ARTICLE_RE = re.compile(r"^(?P<law>.+?)\s*제?\s*(?P<no>\d+조(?:의\s*\d+)?)(?:\s*제?\s*\d+(?:의\d+)?[항호].*)?$")
ANNEX_RE = re.compile(r"^(?P<law>.+?)\s*별표\s*(?P<no>\d+(?:의\s*\d+)?)?$")


# ── 자료 ──────────────────────────────────────────────────────────

graph = lru_cache(maxsize=1)(lambda: L.load_json(GRAPH_FILE))
reverse = lru_cache(maxsize=1)(lambda: L.load_json(REVERSE_FILE))
permits = lru_cache(maxsize=1)(lambda: L.load_json(PERMIT_FILE))


@lru_cache(maxsize=1)
def mutatis() -> dict[tuple[str, str], list[dict]]:
    """(법령, 의제 조항) → 그 조항을 준용하는 조항들"""
    out: dict[tuple[str, str], list[dict]] = {}
    for e in graph():
        for target in e.get("준용대상", []):
            out.setdefault((target["법령"], target["조항"]), []).append(e)
    return out


@lru_cache(maxsize=None)
def rel(path: Path) -> str:
    return str(path.relative_to(L.ROOT))


@lru_cache(maxsize=None)
def key_of(path: Path) -> str:
    """pending.json의 파일 키 (법령/파일.md)"""
    return str(path.relative_to(L.LAWS_DIR))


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
    meta, _ = L.read_law(path)
    out = []
    for att in meta.get("첨부파일", []):
        if att["별표구분"] != "별표" or att["제목"].startswith("삭제"):
            continue
        name = annexes.label_of(att)
        saved = L.CURATED_DIR / "annexes" / path.parent.name / f"{path.stem}-{name.replace(' ', '')}.md"
        out.append({"법령": meta["제목"], "별표": name, "제목": att["제목"],
                    "본문": rel(saved) if saved.exists() else None,
                    "PDF링크": att.get("PDF링크") or att["파일링크"], "_키": key_of(path), "_링크": att["파일링크"]})
    return out


def finish_annexes(items: list[dict], on: str | None) -> list[dict]:
    """시행 전 개정과 저장본이 낡았는지를 표시하고 내부용 키를 뺀다."""
    for a in items:
        body = (L.ROOT / a["본문"]).read_text(encoding="utf-8") if a["본문"] else ""
        left = pending.annex_state(a.pop("_키"), a["별표"], body, on)
        if left:
            a["시행예정"] = left
        if L.parse_frontmatter(body).get("파일링크", a["_링크"]) != a["_링크"]:
            a["저장본"] = "법령이 개정되기 전 파일"
        a.pop("_링크")
    return items


def points_to(text: str, jo: str, prefix: str = "") -> int:
    """text가 '법 제14조'처럼 이 조문을 처음 가리키는 위치. 없으면 -1. prefix가 없으면 '법/영' 없이 적힌 자기 조문."""
    head = rf"(?<![가-힣])(?<!같은 ){prefix} ?" if prefix else r"(?<![가-힣] )(?<![가-힣])"
    m = re.search(head + jo + r"(?!의\d)", text)
    return m.start() if m else -1


def subordinate(path: Path, jo: str) -> list[tuple[Path, L.Article]]:
    """'법 제14조'(또는 '영 제20조')를 인용한 하위법령 조문. 첫머리에서 인용한 조문이 앞에 온다."""
    word = {"법률": "법", "시행령": "영"}.get(path.stem)
    if not word:
        return []
    out = []
    for f in L.law_files(path.parent.name):
        if L.kind_order(f) <= L.kind_order(path):
            continue
        for a in L.read_law(f)[1].values():
            at = points_to(a.text, jo, word)
            if at >= 0:
                out.append((at > DIRECT, f, a))
    return [(f, a) for _, f, a in sorted(out, key=lambda x: x[0])]


def articles_of(path: Path, on: str | None = None) -> dict[str, L.Article]:
    """laws/의 조문에, 시행 전 전부개정 등으로 laws/에서는 빠졌지만 아직 시행 중인 조문을 더한다."""
    out = dict(L.read_law(path)[1])
    for jo in pending.load().get(key_of(path), {}).get("조문", {}):
        state = pending.state(key_of(path), jo, on) if jo not in out else None
        if state and state["현행본문"]:
            out[jo] = L.Article(jo, state["현행제목"], 0, 0, "")
    return out


def current(path: Path, a: L.Article, on: str | None = None) -> tuple[str, str]:
    """on에 시행 중인 제목과 본문. 신설 예정이거나 현행본문을 특정할 수 없으면 laws/의 것."""
    state = pending.state(key_of(path), a.jo, on)
    if state and state["현행본문"]:
        return state["현행제목"] or a.title, state["현행본문"]
    return a.title, "" if a.deleted else a.text


def brief(path: Path, a: L.Article, on: str | None = None) -> dict:
    return {"법령": L.read_law(path)[0]["제목"], "조문": a.jo, "제목": current(path, a, on)[0], "파일": rel(path), "줄": a.line,
            **pending.upcoming(key_of(path), a.jo, on=on)}


def deemed_by(law: str, jo: str, on: str | None = None) -> list[dict]:
    """이 허가를 받은 것으로 보게 해 주는 조항들. 아직 시행 전인 것은 따로 나눠 뒤에 둔다."""
    where = {(e["법령"], e["조문"] + e["항"]): e for e in graph()}
    groups: dict[tuple, dict] = {}
    for r in reverse().get(f"{law} {jo}", []):
        host = (r["모법령"], r["모조문"])
        e = where[host]
        wait = pending.upcoming(e["파일"].removeprefix("laws/"), e["조문"], e["항"], r["호"], on)
        g = groups.setdefault((*host, r["유형"], str(wait)), {
            "모법령": r["모법령"], "모조문": r["모조문"], "조문제목": r["조문제목"], "유형": r["유형"], "호": [],
            "파일": e["파일"], "줄": e["줄"], **wait})
        if r["호"]:
            g["호"].append(r["호"])
        used = [f"{x['법령']} {x['조문']}{x['항']}({x['조문제목']})" for x in mutatis().get(host, [])]
        if used:
            g["준용"] = used
    return sorted(groups.values(), key=lambda g: g.get("신설", False))


def article(path: Path, jo: str, on: str | None = None) -> dict | None:
    """조문 하나의 본문과 관련 정보"""
    meta, _ = L.read_law(path)
    a = articles_of(path, on).get(jo)
    if a is None:
        return None
    out = brief(path, a, on)
    out.update({"끝줄": a.end, "본문": a.text})
    state = pending.state(key_of(path), jo, on)
    if state:
        out["시행전개정"] = state
    subs = subordinate(path, jo)
    out["하위법령"] = [brief(f, s, on) for f, s in subs]

    word = {"법률": "법", "시행령": "영"}.get(path.stem, "")
    related = [(path, jo), *((f, s.jo) for f, s in subs if 0 <= points_to(s.text, jo, word) <= DIRECT)]
    found: dict[tuple, dict] = {}
    for f in dict.fromkeys(p for p, _ in related):
        for ann in annexes_of(f):
            tail = ann["제목"][ann["제목"].rfind("("):]
            if any(points_to(tail, j) >= 0 for p, j in related if p == f) or (
                    path.stem == "법률" and f != path and points_to(tail, jo, "법") >= 0):
                found[(f, ann["별표"])] = ann
    out["별표"] = finish_annexes(list(found.values()), on)

    out["의제받는경로"] = deemed_by(meta["제목"], jo, on)
    out["의제하는것"] = []
    for e in graph():
        if e["법령"] == meta["제목"] and e["조문"] == jo:
            row = {k: e[k] for k in ("항", "유형", "요건", "줄", "항목", "준용대상", "비고") if e.get(k)}
            row["항목"] = [{**i, **pending.upcoming(key_of(path), jo, e["항"], i["호"], on)} for i in e.get("항목", [])]
            out["의제하는것"].append(row)
    out["인허가명"] = [p["인허가명"] for p in permits() if p["파일"] == rel(path) and p["조문"] == jo]
    return out


# ── 법령 ──────────────────────────────────────────────────────────

def law(name: str, on: str | None = None) -> dict:
    """법령 개요. name은 디렉토리명."""
    paths = L.law_files(name)
    title = L.read_law(paths[0])[0]["제목"]
    out = {"법령": title, "카테고리": next(c for c, n in L.load_law_list() if n == name), "파일": []}
    for p in paths:
        meta, articles = L.read_law(p)[0], articles_of(p, on)
        waiting = [jo for jo in articles if pending.state(key_of(p), jo, on)]
        out["파일"].append({"제목": meta["제목"], "파일": rel(p), "공포일자": meta["공포일자"], "시행일자": meta["시행일자"],
                          "조문수": sum(bool(current(p, a, on)[1]) for a in articles.values()), "시행전개정조문": waiting})
    out["인허가"] = [{k: p[k] for k in ("인허가명", "조문", "조문제목")} for p in permits() if p["파일"].split("/")[1] == name]
    out["의제조항"] = [{"조항": e["조문"] + e["항"], "제목": e["조문제목"], "유형": e["유형"], "항목수": e["항목수"],
                    **pending.upcoming(e["파일"].removeprefix("laws/"), e["조문"], e["항"], on=on)}
                   for e in graph() if e["법령"] == title and e["유형"] != "절차"]
    out["별표"] = finish_annexes([a for p in paths for a in annexes_of(p)], on)
    return out


# ── 검색 ──────────────────────────────────────────────────────────

def search(text: str, on: str | None = None) -> dict:
    """낱말이 모두 들어간 인허가명ㆍ조문 제목ㆍ별표 제목을 찾는다. 하나도 없으면 본문에서 찾는다."""
    def flat(s: str) -> str:            # '점용사용허가'로도 '점용ㆍ사용허가'를 찾는다
        return L.norm(s).replace("ㆍ", "")

    words = [w for w in map(flat, text.split()) if w]
    topic = [w for w in words if w != "별표"]             # '감면 별표'는 제목에 '감면'이 든 별표
    hit = lambda s: all(w in flat(s) for w in words)
    out: dict = {"인허가": [], "조문": [], "별표": [], "본문": []}
    if not words:
        return out
    for p in permits():
        if hit(p["인허가명"]) or hit(p["조문제목"]):
            found = article(L.ROOT / p["파일"], p["조문"], on)
            if found:
                out["인허가"].append({"이름": p["인허가명"], **found})
    shown = {(p["파일"], p["조문"]) for p in out["인허가"]}
    paths = [p for _, name in L.load_law_list() for p in L.law_files(name)]
    rows = [(p, a, *current(p, a, on)) for p in paths for a in articles_of(p, on).values()]
    found = [(flat(title) != "".join(words), L.kind_order(p), len(title), p, a) for p, a, title, body in rows
             if body and (rel(p), a.jo) not in shown and (hit(title) or hit(a.title))]
    out["조문"] = [brief(p, a, on) for *_, p, a in sorted(found, key=lambda x: x[:3])]
    out["별표"] = finish_annexes([x for p in paths for x in annexes_of(p)
                                if topic and all(w in flat(x["제목"]) for w in topic)], on)
    if not (out["인허가"] or out["조문"] or out["별표"]):
        found = [(L.kind_order(p), -sum(flat(body).count(w) for w in words), p, a) for p, a, _, body in rows
                 if body and (hit(body) or hit(a.text))]
        out["본문"] = [brief(p, a, on) for *_, p, a in sorted(found, key=lambda x: x[:2])]
    return out


def query(text: str, on: str | None = None) -> dict:
    """질의를 해석해 결과를 준다. {"종류": 조문|별표|법령|검색|없음, "질의", "기준일", "결과", "안내"?}"""
    text = " ".join(text.split())
    base = pending.data()["기준일"]

    def answer(kind: str, found=None, note: str = "") -> dict:
        out = {"종류": kind, "질의": text, "기준일": base}
        if kind != "없음":
            out["결과"] = found
        return {**out, "안내": note} if note else out

    if on and on < base:
        return answer("없음", note=f"{base}보다 앞선 날짜는 조회할 수 없습니다. laws/에는 그날까지 시행된 개정이 모두 반영돼 있습니다.")

    bare = re.sub(r"(시행령|시행규칙)$", "", L.norm(text))
    if bare in L.law_names():
        return answer("법령", law(L.law_names()[bare], on))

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
            found = [r for p in files for r in [article(p, wanted, on)] if r]
        else:
            wanted = L.annex_label("별표" + no)
            found = finish_annexes([a for p in files for a in annexes_of(p) if not no or a["별표"] == wanted], on)
            for a in found if no else []:
                if a["본문"]:
                    a["내용"] = annexes.body_of(L.ROOT / a["본문"])
        if not found:
            title = L.read_law(L.law_files(names[0])[0])[0]["제목"]
            return answer("없음", note=f"{title}{'' if kind == '법률' else ' ' + kind}에 {wanted}{'가' if jo else ' 항목이'} 없습니다.")
        exact = re.sub(r"(시행령|시행규칙)$", "", L.norm(m.group("law"))) in L.law_names()
        return answer("조문" if jo else "별표", found, "" if exact else
                      f"'{m.group('law')}'(이)라는 법령은 없습니다. 이름에 이 말이 들어간 법령을 보여줍니다.")

    found = search(text, on)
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
        if not d.get("시행예정"):
            return ""
        return f"  ⚠ {', '.join(d['시행예정'])} " + ("신설 예정, 아직 시행 전" if d.get("신설") else "시행 예정 개정 포함")

    def ref(self, d: dict) -> str:
        return f"{d['법령']} {d['조문']} ({d['제목']})  {d['파일']}:{d['줄']}{self.mark(d)}"

    def annex(self, a: dict) -> str:
        old = f"  ⚠ 저장본은 {a['저장본']}. 원문 확인: {a['PDF링크']}" if a.get("저장본") else ""
        return f"{a['법령']} {a['별표']} {a['제목']}  {a['본문'] or a['PDF링크']}{self.mark(a)}{old}"

    def text(self, body: str, limit: int) -> bool:
        """본문을 출력한다. 줄이지 않고 다 보여줬으면 True."""
        lines = [x for x in body.splitlines() if x.strip()]
        cut = lines if self.full else lines[:limit]
        for x in cut:
            print("  " + (x if self.full or len(x) <= 300 else x[:300] + " …"))
        if len(lines) > len(cut):
            print(f"  … 외 {len(lines) - len(cut)}줄 (--all)")
        return len(lines) == len(cut)

    def article(self, d: dict, limit: int, name: str = "") -> None:
        print(f"\n■ {name + ' — ' if name else ''}{d['법령']} {d['조문']} ({d['제목'] or '제목 없음'})")
        print(f"  {d['파일']}:{d['줄']}-{d['끝줄']}")
        state = d.get("시행전개정")
        if state:
            for s in state["시행예정"]:
                print(f"  ⚠ {s['시행일자']} 시행 예정: {', '.join(s['범위']) or '조문 전체'} "
                      f"({s['공포일자']} 공포 제{int(s['공포번호'])}호)")
            if state["현행본문"] is None:
                print("  위 범위는 아직 시행 전이고 나머지는 시행 중입니다. 현재 조문은 법제처 원문으로 확인하세요.")
            elif state["현행본문"] == "":
                print("  아직 시행되지 않은 신설 조문입니다.")
            else:
                print("  [현재 시행 중인 본문 — laws/ 파일에는 위 개정이 이미 반영돼 있음]")
        whole = self.text(state and state["현행본문"] or d["본문"], limit)
        self.many("하위법령", [self.ref(x) for x in d["하위법령"]], 8)
        self.many("별표", [self.annex(x) for x in d["별표"]], 6)
        for e in d["의제하는것"]:
            def row(i: dict) -> str:
                text = (f"{i['호']}호 " if i["호"] else "") + i["원문"].replace("\n", " / ")
                return (text if self.full or len(text) <= 160 else text[:160] + " …") + self.mark(i)

            items = e["항목"]
            head = f"이 조항의 효과 [{e['유형']}] {d['조문']}{e.get('항', '')}"
            if items and whole and items[0]["호"] and not e.get("비고"):      # 위 본문에 이미 다 나와 있다
                later = [row(i) for i in items if i.get("시행예정")]
                new = sum(i.get("신설", False) for i in items)
                print(f"\n{head}: 위 각 호 {len(items) - new}개")
                self.many("  바뀔 항목", later, 12)
            elif items:
                self.many(head, [row(i) for i in items], 12)
            else:
                targets = ", ".join(f"{t['법령']} {t['조항']}" for t in e.get("준용대상", []))
                print(f"\n{head}: {targets + ' 준용' if targets else e.get('비고', '')}")
        rows = []
        for g in d["의제받는경로"]:
            ho = f" {'ㆍ'.join(g['호'])}호" if g["호"] else ""
            kind = "" if g["유형"] == "인허가" else f" [{g['유형']}]"
            also = f" (준용: {'; '.join(g['준용'])})" if g.get("준용") else ""
            rows.append(f"{g['모법령']} {g['모조문']}{ho} ({g['조문제목']}){kind}{also}  {g['파일']}:{g['줄']}{self.mark(g)}")
        self.many("이 허가를 의제하는 조항", rows, 12)

    def law(self, d: dict) -> None:
        print(f"■ {d['법령']}  [{d['카테고리']}]")
        for f in d["파일"]:
            wait = f"  ⚠ 시행 전 개정이 섞인 조문 {len(f['시행전개정조문'])}개" if f["시행전개정조문"] else ""
            print(f"  {f['제목']}: 공포 {f['공포일자']}, 시행 {f['시행일자']}, 조문 {f['조문수']}개  {f['파일']}{wait}")
        self.many("인허가", [f"{p['인허가명']}  {p['조문']} ({p['조문제목']})" for p in d["인허가"]], 20)
        self.many("의제 조항", [f"{e['조항']} ({e['제목']}) [{e['유형']}] {e['항목수']}개 항목{self.mark(e)}" for e in d["의제조항"]], 20)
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
            print(f"\n데이터 기준일 {r['기준일']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="인허가 법령 통합 조회", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("옵션")[0])
    ap.add_argument("질의", nargs="+")
    ap.add_argument("--json", action="store_true", help="줄이지 않은 전체 결과를 JSON으로 출력")
    ap.add_argument("--all", action="store_true", help="긴 목록과 본문을 줄이지 않고 출력")
    ap.add_argument("--on", metavar="날짜", help="이 날짜 기준으로 시행 전 개정을 판단 (YYYY-MM-DD)")
    args = ap.parse_args()
    if args.on:
        try:
            args.on = date.fromisoformat(args.on).isoformat()
        except ValueError:
            ap.error("--on은 YYYY-MM-DD 형식의 날짜여야 합니다")
    found = query(" ".join(args.질의), args.on)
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
