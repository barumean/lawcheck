#!/usr/bin/env python3
"""정리본(data/, curated/, 문서)이 인용한 조문이 laws/ 원문과 맞는지 확인한다.

사용법
  scripts/verify_citations.py            깨진 인용과 다시 볼 것을 출력
  scripts/verify_citations.py --detail   참고 사항까지 모두 출력

종료 코드: 0 깨진 인용 없음 / 1 있음

확인하는 것
  [깨짐] 없는 법령ㆍ조문, 삭제된 조문, 제목이 다른 조문, 의제 조항에 없는 의제 항목,
         원문과 맞지 않는 목록 파일(aliases, annex-list, deeming-overrides)
  [확인] 아직 시행 전인 신설 조문이나 의제 항목을 인용한 곳, 법령이 개정돼 다시 받아야 할 별표
  [참고] 시행 전 개정이 섞인 근거 조문, 법령 원문 스스로가 없어진 조문을 인용한 곳

문서에서 인용을 읽는 규칙
  - '산지관리법 제14조 (산지전용허가)'처럼 법령명(약칭 가능)과 조문을 적고, 괄호에 조문 제목이나 그 일부를 적는다.
  - 같은 항목(글머리표) 안에서는 앞에 적은 법령이 이어진다. '시행령 제N조', '법 제N조'는 그 법령의 시행령ㆍ법률이다.
  - 항목이 조문으로 시작하면 상위 항목의 법령을, 그것도 없으면 그 절의 제목이나 '근거법:' 줄의 법령을 따른다.
  - 코드 블록과 `백틱` 안의 글은 읽지 않는다.
  - 굵은 글씨로 '**…의제…**'라고 시작하는 항목은 첫 인용이 의제 조항이고, 나머지 인용은 그 조항이 의제하는 조문이다.
  - 아직 시행 전인 의제 항목은 시행일('2027년 3월 9일')을 같은 항목에 적어 두면 알리지 않는다.
"""
from __future__ import annotations

import re
import sys
from functools import lru_cache
from pathlib import Path

import annexes
import lawlib as L
import pending

CHECKLISTS = sorted((L.CURATED_DIR / "checklists").glob("*.md"))
DOCS = [L.ROOT / "README.md", L.CURATED_DIR / "README.md", *sorted((L.ROOT / ".claude" / "skills").rglob("*.md"))]
BULLET_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(?:\[[ x]\]\s*)?")
WORD_RE = re.compile(r"[가-힣]{2,}")


@lru_cache(maxsize=1)
def token_re() -> re.Pattern:
    """법령명(정식 이름ㆍ약칭) 또는 조문 번호"""
    def loose(name: str) -> str:
        return r"\s*".join("[ㆍ·]" if c == "ㆍ" else re.escape(c) for c in name)
    names = sorted(L.law_names(), key=len, reverse=True)
    return re.compile(
        rf"(?<![가-힣])(?P<law>{'|'.join(map(loose, names))})(?P<kind>\s*시행령|\s*시행규칙)?(?![가-힣]*법)"
        r"|(?P<same>(?<![가-힣])(?:법|시행령|시행규칙))(?=\s*제\d+조)"
        r"|(?P<other>(?<![가-힣])[가-힣ㆍ]+법)(?=\s*(?:시행령|시행규칙)?\s*제\d+조)"
        r"|제(?P<from>\d+)[~∼-](?P<till>\d+)조"
        rf"|(?P<jo>{L.JO})(?P<rest>(?:제\d+항)?(?:제\d+호(?:의\d+)?)?)(?:\s*\((?P<title>[^()]*(?:\([^()]*\)[^()]*)*)\))?")


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []
        self.count: dict[str, int] = {}

    def add(self, level: str, where: str, message: str) -> None:
        self.rows.append((level, where, message))

    def tally(self, name: str, n: int = 1) -> None:
        self.count[name] = self.count.get(name, 0) + n


def find_article(law_dir: str, kind: str, jo: str) -> tuple[str, L.Article] | None:
    """(파일 키, 조문). 시행규칙이 부처별로 나뉜 법은 그중 조문이 있는 파일."""
    for path in L.law_files(law_dir):
        a = L.read_law(path)[1].get(jo) if path.stem.startswith(kind) else None
        if a:
            return str(path.relative_to(L.LAWS_DIR)), a
    return None


def check_article(rep: Report, where: str, file: str, a: L.Article | None, ref: str, hang: str = "") -> set[str] | None:
    """조문이 지금 있는지 확인하고, 있으면 쓸 수 있는 제목(현행, laws/)을 준다. ref는 '산지관리법 제14조' 같은 표시."""
    state = pending.state(file, a.jo) if a else None
    now = state["현행본문"] if state else None
    if a is None or a.deleted and not now:
        rep.add("깨짐", where, f"{ref}{'는 삭제된 조문' if a else ' 없음'}")
        return None
    dates = pending.upcoming(file, a.jo, hang).get("시행예정", [])
    if now == "":
        rep.add("확인", where, f"{ref}는 아직 시행 전인 신설 조문 ({', '.join(dates)} 시행)")
    elif dates:
        rep.add("참고", where, f"{ref}{hang}에 {', '.join(dates)} 시행 예정 {'삭제가' if a.deleted else '개정이'} 있음")
    return {a.title, state["현행제목"] or a.title} if state else {a.title}


def title_of(law_dir: str) -> str:
    path = next(iter(sorted((L.LAWS_DIR / law_dir).glob("법률.md"))), None)
    return L.read_law(path)[0]["제목"] if path else law_dir


# ── 데이터 파일 ───────────────────────────────────────────────────

def check_permits(rep: Report) -> None:
    category = {name: cat for cat, name in L.load_law_list()}
    for p in L.load_json(L.DATA_DIR / "permits.json"):
        rep.tally("인허가 항목")
        where = f"data/permits.json '{p['인허가명']}'"
        path = L.ROOT / p["파일"]
        if not path.exists():
            rep.add("깨짐", where, f"파일 없음: {p['파일']}")
            continue
        meta, articles = L.read_law(path)
        titles = check_article(rep, where, str(path.relative_to(L.LAWS_DIR)), articles.get(p["조문"]),
                               f"{meta['제목']} {p['조문']}")
        if titles is None:
            continue
        if p["조문제목"] not in titles:
            rep.add("깨짐", where, f"{p['조문']} 제목이 다름: '{p['조문제목']}' → 원문 {' / '.join(sorted(titles))}")
        if meta["제목"] != p["법령"]:
            rep.add("깨짐", where, f"법령명이 다름: '{p['법령']}' → 원문 '{meta['제목']}'")
        if category.get(path.parent.name) != p["카테고리"]:
            rep.add("깨짐", where, f"카테고리가 law-list.tsv와 다름: {p['카테고리']}")


def check_lists(rep: Report) -> None:
    dirs = {name for _, name in L.load_law_list()}
    for alias, name, _ in L.read_tsv(L.DATA_DIR / "aliases.tsv"):
        rep.tally("약칭")
        if name not in dirs:
            rep.add("깨짐", "data/aliases.tsv", f"'{alias}'가 가리키는 법령이 law-list.tsv에 없음: {name}")

    graph = {(e["파일"].removeprefix("laws/"), e["조문"] + e["항"]) for e in
             L.load_json(L.CURATED_DIR / "consolidations" / "graph.json")}
    for file, where, kind, _, _ in L.read_tsv(L.DATA_DIR / "deeming-overrides.tsv"):
        rep.tally("의제 분류 보정")
        path = L.LAWS_DIR / file
        m = re.match(rf"({L.JO})(제\d+항)?$", where)
        a = L.read_law(path)[1].get(m.group(1)) if m and path.exists() else None
        if a is None or a.deleted or (m.group(2) and m.group(2) not in {p.label for p in a.paras}):
            rep.add("깨짐", "data/deeming-overrides.tsv", f"원문에 없는 조항: {file} {where}")
        elif kind != "제외" and (file, where) not in graph:
            rep.add("깨짐", "data/deeming-overrides.tsv", f"의제 그래프에 반영되지 않음: {file} {where}")

    for row in map(annexes.attach_source, annexes.wanted()):
        rep.tally("별표")
        state = annexes.state_of(row)
        where = f"{row['디렉토리']}/{row['구분']} {row['별표']}"
        if state == "별표 없음":
            rep.add("깨짐", "data/annex-list.tsv", f"원문에 없는 별표: {where}")
        elif state != "최신":
            rep.add("확인", "curated/annexes", f"{where}: {state} (scripts/annexes.py todo)")


# ── 문서 ──────────────────────────────────────────────────────────

def law_of(m: re.Match) -> tuple[str, str]:
    """법령명 일치 → (디렉토리, '법률'|'시행령'|'시행규칙')"""
    return L.law_names()[L.norm(m.group("law"))], (m.group("kind") or "법률").strip()


def first_law(text: str) -> tuple[str, str] | None:
    return next((law_of(m) for m in token_re().finditer(text) if m.group("law")), None)


def leading_law(text: str, inherited: tuple[str, str] | None) -> tuple[str, str] | None:
    """항목의 첫 인용이 따르는 법령. 하위 항목이 이어받는다."""
    for m in token_re().finditer(text):
        if m.group("law"):
            return law_of(m)
        if m.group("jo") or m.group("from"):
            break
    return inherited


def items(text: str):
    """(줄 번호, 이어받는 법령, 내용) 목록. 글머리표 하나와 이어지는 줄을 한 항목으로 묶는다."""
    # 코드(명령 예시, 절차 흐름도)는 인용으로 보지 않는다. 줄 번호가 바뀌지 않게 빈칸으로 바꾼다.
    text = re.sub(r"```.*?```", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", lambda m: " " * len(m.group()), text)
    blocks: list[list] = []         # [줄 번호, 종류, 들여쓰기, 내용]
    for no, line in enumerate(text.splitlines(), 1):
        kind = ("제목" if re.match(r"#+\s", line) else "표" if line.startswith("|") else
                "항목" if BULLET_RE.match(line) else "글")
        if not line.strip():
            blocks.append([no, "빈 줄", 0, ""])
        elif kind != "글" or not blocks or blocks[-1][1] in ("빈 줄", "제목", "표"):
            blocks.append([no, kind, len(line) - len(line.lstrip()), line])
        else:
            blocks[-1][3] += "\n" + line

    base = section = None                                   # 문서 전체, 현재 절의 근거법
    parents: list[tuple[int, tuple[str, str] | None]] = []  # 상위 항목의 (들여쓰기, 법령)
    for no, kind, indent, body in blocks:
        if kind == "빈 줄":
            continue
        if kind == "제목":
            if re.match(r"#{1,2}\s", body):
                section = first_law(body) or base
            parents = []
        elif "근거법:" in body:
            section = first_law(body) or section
            base = base or section
        while parents and (kind != "항목" or parents[-1][0] >= indent):
            parents.pop()
        inherited = parents[-1][1] if parents else section
        yield no, inherited, body
        if kind == "항목":
            parents.append((indent, leading_law(body, inherited)))


def fits(title: str, wanted: str) -> bool:
    """괄호 안 낱말이 모두 조문 제목에 들어 있는가"""
    name = L.norm(title)
    return L.norm(wanted) == name or all(w in name for w in WORD_RE.findall(re.sub(r"[ㆍ·]", " ", wanted)))


def read_citations(text: str, inherited: tuple[str, str] | None) -> list[dict]:
    """본문에서 (법령, 조문, 괄호 제목) 인용을 차례로 읽는다."""
    out = []
    law, kind = inherited or (None, None)
    unknown = False                         # 수록되지 않은 법령의 조문은 따로 세지 않는다
    for m in token_re().finditer(text):
        if m.group("law"):
            (law, kind), unknown = law_of(m), False
        elif m.group("same"):
            kind = "법률" if m.group("same") == "법" else m.group("same")
        elif m.group("other"):
            law, kind, unknown = None, None, True
            out.append({"미수록": m.group("other")})
        elif unknown:
            continue
        elif m.group("from"):
            out += [{"법령": law, "구분": kind, "조문": f"제{n}조", "항": "", "제목": None}
                    for n in range(int(m.group("from")), int(m.group("till")) + 1)]
        else:
            hang = re.match(r"제\d+항", m.group("rest") or "")
            out.append({"법령": law, "구분": kind, "조문": m.group("jo"), "항": hang.group() if hang else "",
                        "제목": m.group("title")})
    return out


@lru_cache(maxsize=1)
def deemed_index() -> dict[tuple[str, str], list[tuple]]:
    """(법령 제목, 조문) → [(항, 파일 키, {(의제되는 법령 제목, 조문): [호…]})]"""
    out: dict[tuple[str, str], list[tuple]] = {}
    for e in L.load_json(L.CURATED_DIR / "consolidations" / "graph.json"):
        refs: dict[tuple[str, str], list[str]] = {}
        for i in e["항목"]:
            for c in i["인용"]:
                for jo in c["조문"]:
                    refs.setdefault((c["법령"], jo), []).append(i["호"])
        out.setdefault((e["법령"], e["조문"]), []).append((e["항"], e["파일"].removeprefix("laws/"), refs))
    return out


def not_yet(rows: list[tuple], ref: tuple[str, str], jo: str) -> list[str]:
    """이 조문을 의제하는 항목이 모두 시행 전 신설이면 그 시행일자. 지금 의제되고 있으면 []."""
    found = [pending.upcoming(file, jo, hang, ho) for hang, file, refs in rows for ho in refs.get(ref, [])]
    return sorted({d for x in found for d in x["시행예정"]}) if all(x.get("신설") for x in found) else []


def check_document(path: Path, rep: Report) -> None:
    name = str(path.relative_to(L.ROOT))
    for no, inherited, text in items(path.read_text(encoding="utf-8")):
        good = []
        for c in read_citations(text, inherited):
            rep.tally("문서 인용")
            where = f"{name}:{no}"
            if "미수록" in c:
                rep.add("깨짐", where, f"수록되지 않은 법령을 인용함: {c['미수록']}")
                continue
            if c["법령"] is None:
                rep.add("깨짐", where, f"어느 법령인지 알 수 없는 인용: {c['조문']}")
                continue
            title = title_of(c["법령"]) + ("" if c["구분"] == "법률" else " " + c["구분"])
            file, a = find_article(c["법령"], c["구분"], c["조문"]) or ("", None)
            titles = check_article(rep, where, file, a, f"{title} {c['조문']}", c["항"])
            if titles is None:
                continue
            if c["제목"] and not any(fits(t, c["제목"]) for t in titles):
                rep.add("깨짐", where, f"{title} {c['조문']}의 제목은 '{' / '.join(sorted(titles))}'인데 '{c['제목']}'(으)로 적음")
            good.append((title, c))
        lead = re.match(r"\*\*([^*]*의제[^*]*)\*\*", BULLET_RE.sub("", text, count=1).lstrip())
        if lead and good and good[0][1]["구분"] == "법률":
            rep.tally("의제 목록")
            host, first = good[0]
            entries = deemed_index().get((host, first["조문"]), [])
            rows = [r for r in entries if not first["항"] or r[0] == first["항"]]
            where = f"{first['조문']}{first['항']}"
            if not entries:
                rep.add("깨짐", f"{name}:{no}", f"의제 조항이 아님: {host} {first['조문']}")
            for title, c in good[1:] if entries else []:
                ref = (title, c["조문"])
                if not any(ref in refs for _, _, refs in rows):
                    rep.add("깨짐", f"{name}:{no}", f"{host} {where}의 의제 항목이 아님: {title} {c['조문']}")
                    continue
                for day in not_yet(rows, ref, first["조문"]):
                    y, m, d = map(int, day.split("-"))
                    if f"{y}년 {m}월 {d}일" not in text:
                        rep.add("확인", f"{name}:{no}", f"{host} {where}의 {title} {c['조문']} 의제는 {day}에야 시행됨")


# ── 원문 자체 ─────────────────────────────────────────────────────

def check_sources(rep: Report) -> None:
    """의제 목록이 인용한 조문이 없어졌거나 삭제된 경우. 원문의 문제라 고칠 수 없지만 알아 둘 필요가 있다."""
    titles = {title_of(name): name for _, name in L.load_law_list()}
    for e in L.load_json(L.CURATED_DIR / "consolidations" / "graph.json"):
        for i in e["항목"]:
            for c in i["인용"]:
                for jo in c["조문"] if c["법령"] in titles else []:
                    rep.tally("의제 항목의 인용")
                    found = find_article(titles[c["법령"]], "법률", jo)
                    if found is None or found[1].deleted:
                        ho = f" {i['호']}호" if i["호"] else ""
                        rep.add("참고", f"{e['법령']} {e['조문']}{e['항']}{ho}",
                                f"원문이 인용한 {c['법령']} {jo}{'는 삭제됨' if found else '가 없음'}")


def run() -> Report:
    rep = Report()
    check_permits(rep)
    check_lists(rep)
    for path in [*CHECKLISTS, *DOCS]:
        check_document(path, rep)
    check_sources(rep)
    return rep


def main() -> int:
    detail = "--detail" in sys.argv[1:]
    rep = run()
    print("인용 검증: " + ", ".join(f"{k} {v}" for k, v in rep.count.items()))
    for level in ("깨짐", "확인", "참고"):
        rows = [r for r in rep.rows if r[0] == level]
        if level == "참고" and not detail:
            if rows:
                print(f"[참고] {len(rows)}건 (--detail로 보기)")
            continue
        for _, where, message in rows:
            print(f"[{level}] {where} — {message}")
    broken = sum(r[0] == "깨짐" for r in rep.rows)
    print("깨진 인용 없음" if not broken else f"깨진 인용 {broken}건")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
