#!/usr/bin/env python3
"""의제 조항 본문에서 피의제 인허가 목록(각 호)을 파싱해 의제 관계 그래프를 생성한다.

입력: data/consolidations.json (의제 조항 위치), laws/ (원문)
출력: curated/consolidations/graph.json          호별 인용 법령·조문 구조화
      curated/consolidations/reverse-index.json  피의제 법령 → 이를 의제해 주는 모(母)조항 역인덱스
      curated/consolidations/graph.md            사람이 읽는 요약표

'벌칙 적용 공무원 의제'류는 data 단계에서 이미 제외되어 있다. 각 호가 없는
조항(일괄협의회, 의제 효과 규정 등)은 항목 0건으로 수록된다.
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "curated" / "consolidations"

# '  1\. ...' / '  9의2\. ...' 형식의 호 라인 (본문 들여쓰기 2칸)
HO_RE = re.compile(r"^\s{2,}(\d+(?:의\d+)?)\\\.\s*(.+)$")
# 법령명 인용과 조문 번호 토큰을 등장 순서대로 스캔한다
TOKEN_RE = re.compile(r"「([^」]+)」|(제\d+조(?:의\d+)?(?:제\d+항)*)")
ARTICLE_HEAD_RE = re.compile(r"^(#{2,6})\s*(제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\))?\s*$")


def extract_article(text: str, jo: str) -> str:
    """법령 마크다운에서 특정 조문의 본문(다음 조문 헤딩 전까지)을 잘라낸다."""
    lines = text.splitlines()
    start = end = None
    for i, line in enumerate(lines):
        m = ARTICLE_HEAD_RE.match(line)
        if not m:
            continue
        if start is None:
            if m.group(2) == jo:
                start = i
        else:
            end = i
            break
    if start is None:
        return ""
    return "\n".join(lines[start:end])


def parse_refs(ho_text: str) -> list:
    """호 본문에서 「법령명」·조문 인용을 순서대로 추출한다.

    '같은 법 제N조'는 직전에 등장한 법령명에 귀속된다.
    """
    refs = []
    current = None
    for m in TOKEN_RE.finditer(ho_text):
        if m.group(1):
            current = {"법령": m.group(1), "조문": []}
            refs.append(current)
        elif current is not None:
            jo = re.match(r"제\d+조(?:의\d+)?", m.group(2)).group(0)
            if jo not in current["조문"]:
                current["조문"].append(jo)
    return [r for r in refs if r["조문"]]


def main() -> int:
    consolidations = json.load(open(ROOT / "data" / "consolidations.json", encoding="utf-8"))
    graph = []
    for c in consolidations:
        text = (ROOT / c["파일"]).read_text(encoding="utf-8")
        body = extract_article(text, c["조문"])
        items = []
        for line in body.splitlines():
            hm = HO_RE.match(line)
            if not hm:
                continue
            ho, content = hm.group(1), hm.group(2).strip()
            if content.startswith("삭제"):
                continue
            refs = parse_refs(content)
            if refs:
                items.append({"호": ho, "원문": content, "인용": refs})
        entry = {**c, "항목수": len(items), "항목": items}
        if not items:
            if "별표" in body:
                entry["비고"] = "의제 목록이 별표에 있음 — 원문 파일의 해당 조문과 별표 참조"
            else:
                entry["비고"] = "각 호 목록 없음 (일괄협의회·준공 의제·일반규정 등 절차 조항)"
        graph.append(entry)

    reverse = defaultdict(list)
    for g in graph:
        for item in g["항목"]:
            for ref in item["인용"]:
                for jo in ref["조문"]:
                    reverse[f"{ref['법령']} {jo}"].append(
                        {"모법령": g["법령"], "모조문": g["조문"], "호": item["호"]})
    reverse_sorted = dict(sorted(reverse.items(), key=lambda kv: -len(kv[1])))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "graph.json").write_text(
        json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / "reverse-index.json").write_text(
        json.dumps(reverse_sorted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = ["# 인허가 의제 관계 요약", "",
          "`scripts/build_consolidation_graph.py`가 laws/ 원문에서 자동 생성. 수정하지 말 것.", "",
          "## 의제 조항별 피의제 인허가", "",
          "| 모법령 | 조문 | 조문제목 | 호 수 | 인용 법령 |", "|---|---|---|---|---|"]
    for g in graph:
        if not g["항목"]:
            continue
        cited = sorted({r["법령"] for it in g["항목"] for r in it["인용"]})
        md.append(f"| {g['법령']} | {g['조문']} | {g['조문제목']} | {g['항목수']} | "
                  f"{', '.join(cited)} |")
    md += ["", "## 자주 의제되는 인허가 (상위 30)", "",
           "| 피의제 조문 | 의제해 주는 모조항 수 |", "|---|---|"]
    for key, hosts in list(reverse_sorted.items())[:30]:
        md.append(f"| {key} | {len(hosts)} |")
    (OUT_DIR / "graph.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    n_items = sum(g["항목수"] for g in graph)
    n_empty = sum(1 for g in graph if not g["항목"])
    print(f"의제 조항 {len(graph)}개 → 호 {n_items}개 파싱, 피의제 조문 {len(reverse_sorted)}종"
          f" (호 없음 {n_empty}개 조항)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
