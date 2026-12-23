#!/usr/bin/env python3
"""주요 별표 본문 백업 관리.

legalize-kr 원문에는 별표의 제목과 파일 링크만 있고 본문이 없다. data/annex-list.tsv에
적은 별표의 본문을 curated/annexes/에 보관하고, 법령 개정으로 다시 받아야 하는 별표를 알려준다.
환경영향평가ㆍ재해영향평가 대상 별표는 규모 기준까지 정리한 curated/thresholds/에 있으므로 여기 두지 않는다.

사용법
  python scripts/annexes.py status           수집 상태 (최신 / 재확인 필요 / 미수집 / 별표 없음)
  python scripts/annexes.py todo             다시 받아야 할 별표의 링크만 출력 (없으면 출력 없음)
  python scripts/annexes.py import [경로…]   Claude Code 세션 기록에서 별표 조회 결과를 찾아 저장

별표 받는 순서 (Claude Code 세션에서, lifelaw MCP 필요)
  1. `todo`가 출력한 링크마다 MCP get_document(source="법령 별표서식", id="0", file=링크)를 호출한다.
     여러 쪽이면 page를 늘려 끝까지 부른다.
  2. `import`를 실행한다. 응답을 옮겨 적지 않고 세션 기록에서 그대로 꺼내므로 글자가 바뀌지 않는다.

파일 링크는 법령이 개정될 때마다 바뀐다. 따라서 '재확인 필요'는 법령이 개정됐다는 뜻이지
별표 내용이 바뀌었다는 뜻은 아니다. 다시 받아 import하면 내용이 바뀌었는지 알려준다.
"""
from __future__ import annotations

import json
import re
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lawlib as L  # noqa: E402

LIST_FILE = L.DATA_DIR / "annex-list.tsv"
ANNEX_DIR = L.CURATED_DIR / "annexes"
RESULT_HEAD = re.compile(r"^법령 별표서식 파일\((.*)\) — 쪽 (\d+)/(\d+)\n(https?://\S+)\n\n?", re.S)
RESULT_TAIL = re.compile(r"\n+출처: 국가법령정보센터\(법제처\)[^\n]*\n기준일: ([\d-]+)\n[^\n]*\s*$")


def label_of(att: dict) -> str:
    """frontmatter 첨부파일 항목 → '별표', '별표 2', '별표 1의2'"""
    no, sub = int(att["별표번호"]), int(att["별표가지번호"])
    return "별표" + (f" {no}" if no else "") + (f"의{sub}" if sub else "")


@lru_cache(maxsize=1)
def thresholds() -> dict[tuple[str, str], tuple[Path, str]]:
    """(법령, 별표) → (curated/thresholds/의 정리본, 받은 PDF 링크)"""
    return {(d["법령"], d["별표"]): (f.with_suffix(".md"), d["출처"]["law.go.kr_PDF"])
            for f in sorted((L.CURATED_DIR / "thresholds").glob("*.json")) for d in [L.load_json(f)]}


def saved(law_file: Path, label: str) -> tuple[Path, str] | None:
    """본문을 보관한 파일과 그때 받은 링크. 보관하지 않은 별표면 None."""
    path = ANNEX_DIR / law_file.parent.name / f"{law_file.stem}-{label.replace(' ', '')}.md"
    if path.exists():
        return path, L.parse_frontmatter(path.read_text(encoding="utf-8")).get("파일링크", "")
    return thresholds().get((L.read_law(law_file)[0]["제목"], label))


def wanted() -> list[dict]:
    return [{"용도": use, "디렉토리": law, "구분": stem, "별표": label, "메모": memo,
             "경로": ANNEX_DIR / law / f"{stem}-{label.replace(' ', '')}.md"}
            for use, law, stem, label, memo in L.read_tsv(LIST_FILE)]


def attach_source(row: dict) -> dict:
    """현재 laws/ 원문에서 이 별표의 제목·링크를 찾아 붙인다."""
    path = L.LAWS_DIR / row["디렉토리"] / f"{row['구분']}.md"
    row["원문"] = row["법령"] = None
    if path.exists():
        meta, _ = L.read_law(path)
        row["법령"] = meta
        for att in meta.get("첨부파일", []):
            if att["별표구분"] == "별표" and label_of(att) == row["별표"]:
                row["원문"] = att
    return row


def state_of(row: dict) -> str:
    if row["원문"] is None or row["원문"]["제목"].startswith("삭제"):
        return "별표 없음"
    if not row["경로"].exists():
        return "미수집"
    saved = L.parse_frontmatter(row["경로"].read_text(encoding="utf-8"))
    return "최신" if saved.get("파일링크") == row["원문"]["파일링크"] else "재확인 필요"


def body_of(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return (text[text.find("\n---", 3) + 4:] if text.startswith("---") else text).strip()


def iter_results(paths: list[Path]):
    """세션 기록(jsonl)에서 별표 조회 응답 본문을 꺼낸다."""
    for path in paths:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "별표서식 파일(" not in line:
                continue
            try:
                content = (json.loads(line).get("message") or {}).get("content")
            except json.JSONDecodeError:
                continue
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                inner = block.get("content")
                parts = [inner] if isinstance(inner, str) else [
                    x.get("text", "") for x in inner or [] if isinstance(x, dict)]
                yield from (p for p in parts if RESULT_HEAD.match(p))


def default_transcripts() -> list[Path]:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(L.ROOT))
    return sorted((Path.home() / ".claude" / "projects" / slug).rglob("*.jsonl"))


def do_import(paths: list[Path]) -> int:
    pages: dict[str, dict[int, str]] = {}
    info: dict[str, tuple[str, int, str]] = {}
    for text in iter_results(paths):
        m = RESULT_HEAD.match(text)
        tail = RESULT_TAIL.search(text)
        if not tail:
            continue
        how, page, total, link = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
        pages.setdefault(link, {})[page] = text[m.end():tail.start()]
        info[link] = (how, total, tail.group(1))

    count = {"신규": 0, "내용 변경": 0, "내용 동일": 0}
    for row in map(attach_source, wanted()):
        att = row["원문"]
        if att is None or att["파일링크"] not in info or state_of(row) == "최신":
            continue
        link = att["파일링크"]
        how, total, fetched = info[link]
        missing = [n for n in range(1, total + 1) if n not in pages[link]]
        name = f"{row['법령']['제목']} {row['별표']}"
        if missing:
            print(f"건너뜀: {name} — {total}쪽 중 {missing}쪽이 없음", file=sys.stderr)
            continue
        body = "\n".join(pages[link][n].strip("\n") for n in range(1, total + 1)).strip()
        kind = "신규"
        if row["경로"].exists():
            kind = "내용 동일" if body_of(row["경로"]).endswith(body) else "내용 변경"
        count[kind] += 1
        head = {
            "제목": att["제목"], "법령": row["법령"]["제목"], "별표": row["별표"],
            "용도": row["용도"], "메모": row["메모"],
            "공포일자": row["법령"]["공포일자"], "시행일자": row["법령"]["시행일자"],
            "파일링크": link, "PDF링크": att.get("PDF링크", ""), "수집일": fetched,
            "변환": how.split(" — ")[0],
        }
        note = ("> 표를 텍스트로 바꾼 자료다. 병합된 칸은 위치가 밀릴 수 있으므로 "
                "면적ㆍ규모 같은 수치를 인용할 때는 PDF링크의 원문을 확인한다.\n\n") if " | " in body else ""
        row["경로"].parent.mkdir(parents=True, exist_ok=True)
        row["경로"].write_text(
            "---\n" + "".join(f"{k}: '{str(v).replace(chr(39), chr(39) * 2)}'\n" for k, v in head.items())
            + "---\n\n" + note + body + "\n", encoding="utf-8", newline="\n")
        print(f"{kind}: {name} ({len(body):,}자)")
    print("저장 " + ", ".join(f"{k} {v}건" for k, v in count.items()))
    return 0


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = argv[0] if argv else "status"
    if cmd == "import":
        return do_import([Path(p) for p in argv[1:]] or default_transcripts())
    if cmd not in ("status", "todo"):
        print(__doc__)
        return 2
    rows = [attach_source(r) for r in wanted()]
    todo = [r for r in rows if state_of(r) in ("미수집", "재확인 필요")]
    if cmd == "todo":
        for r in todo:
            print(f"{r['원문']['파일링크']}\t{r['법령']['제목']} {r['별표']}")
        return 0
    for r in rows:
        title = r["원문"]["제목"] if r["원문"] else "(원문에 이 번호의 별표가 없음)"
        print(f"[{state_of(r)}] {r['디렉토리']} {r['구분']} {r['별표']} — {title}")
    return 1 if any(state_of(r) != "최신" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
