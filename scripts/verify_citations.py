#!/usr/bin/env python3
"""정리본이 인용한 조문이 laws/ 원문과 맞는지 확인한다. sync.sh가 마지막에 실행한다.

  [깨짐] 없거나 삭제된 조문, 제목이 다른 조문, 의제 조항에 없는 의제 항목, 없는 호, 없는 법령을 가리키는 약칭
  [확인] 법령이 개정돼 본문을 다시 받아야 할 별표

permits.json, 체크리스트 인용, 의제 목록은 tests/check_curated.py의 점검을 그대로 쓰고,
여기서는 그 점검이 보지 않는 의제 목록의 호 번호, 약칭표, 별표 보관본을 더 본다.

사용: python scripts/verify_citations.py   종료 코드: 0 깨진 인용 없음 / 1 있음
표준 라이브러리만 사용한다. 저장소 파일을 수정하지 않는다.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import annexes  # noqa: E402
import check_curated as base  # noqa: E402
import lawlib as L  # noqa: E402
import lookup  # noqa: E402

HO_RE = re.compile(r"(제\d+조(?:의\d+)?)?(?:제\d+항)?(제\d+호(?:의\d+)?)")


def deeming_blocks():
    """체크리스트의 의제 목록 → (위치, 법령 파일, 조문, 글)"""
    dirs = {L.norm(L.read_law(f)[0]["제목"]): f for _, n in L.load_law_list() for f in L.law_files(n) if f.stem == "법률"}
    for name, pattern, law, jo in base.GIJE_BLOCKS:
        lines = (L.CURATED_DIR / "checklists" / name).read_text(encoding="utf-8").splitlines()
        start = next((i for i, line in enumerate(lines) if re.search(pattern, line)), None)
        if start is None:                                  # check_curated가 알린다
            continue
        end = start + 1
        while end < len(lines) and lines[end].startswith("  ") and lines[end].strip():
            end += 1
        yield f"curated/checklists/{name}:{start + 1}", dirs[L.norm(law)], jo, " ".join(lines[start:end])


def check_items(where: str, path: Path, jo: str, text: str) -> list[str]:
    """글에 적은 호가 그 의제 조항에 있는지. 아직 시행 전인 호는 시행일을 함께 적어야 한다."""
    now = {k.split("항")[-1] for k in lookup.units(L.read_law(path)[1].get(jo))}          # '제1항제2호' → '제2호'
    plan = lookup.amendment(path, jo) or {"바뀌는곳": [], "시행일": []}
    later = {c["위치"].split("항")[-1] for c in plan["바뀌는곳"] if c["개정후"]}
    days = ["{}년 {}월 {}일".format(*map(int, d.split("-"))) for d in plan["시행일"]]
    bad, at, end = [], jo, 0
    for m in HO_RE.finditer(text):
        if m.group(1) or not re.fullmatch(r"[\s·ㆍ,]*", text[end:m.start()]):      # '제56조제1항제2호·제4호'는 둘 다 제56조
            at = m.group(1) or jo
        end, ho = m.end(), m.group(2)
        if at == jo and ho not in now and not (ho in later and any(d in text for d in days)):
            bad.append(f"{where} — {jo}에 {ho}가 없음" + (f" ({', '.join(days)} 시행 예정)" if ho in later else ""))
    return bad


def run() -> tuple[list[str], list[str], str]:
    laws = base.load_laws(ROOT)
    parts = base.law_regex(laws)
    permits, n_permits = base.check_permits(ROOT, laws)
    cites, n_cites = base.check_checklists(ROOT, laws, parts)
    deemed, _, n_blocks = base.check_gije(ROOT, laws, parts)
    broken = [f"{where} — {kind}: {now} → {fix}" for where, kind, now, fix in [*permits, *cites, *deemed]]
    broken += [b for block in deeming_blocks() for b in check_items(*block)]

    category = {name: cat for cat, name in L.load_law_list()}
    broken += [f"data/permits.json {p['인허가명']} — 카테고리가 law-list.tsv와 다름: {p['카테고리']}"
               for p in lookup.permits() if category.get(p["파일"].split("/")[1]) != p["카테고리"]]
    aliases = L.read_tsv(L.DATA_DIR / "aliases.tsv")
    broken += [f"data/aliases.tsv {alias} — 수록되지 않은 법령: {name}" for alias, name, _ in aliases if name not in category]

    todo = []
    rows = [annexes.attach_source(r) for r in annexes.wanted()]
    for r in rows:
        state, where = annexes.state_of(r), f"{r['디렉토리']} {r['구분']} {r['별표']}"
        if state == "별표 없음":
            broken.append(f"data/annex-list.tsv {where} — 원문에 없는 별표")
        elif state != "최신":
            todo.append(f"curated/annexes {where} — {state} (scripts/annexes.py todo)")
    return broken, todo, (f"인용 검증: 인허가 {n_permits}건, 체크리스트 인용 {n_cites}건, 의제 목록 {n_blocks}개, "
                          f"약칭 {len(aliases)}개, 별표 보관본 {len(rows)}건")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    broken, todo, summary = run()
    print(summary)
    for b in broken:
        print(f"[깨짐] {b}")
    for t in todo:
        print(f"[확인] {t}")
    print(f"깨진 인용 {len(broken)}건" if broken else "깨진 인용 없음")
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
