#!/usr/bin/env python3
"""laws/의 frontmatter를 모아 법령 목록 data/laws.json을 만든다. scripts/sync.sh가 실행한다.

항목: 법령, 약칭, 디렉토리, 카테고리, 파일 {법률ㆍ시행령ㆍ시행규칙: 제목, 법령ID, 소관부처, 공포일자, 시행일자, 출처 …}
"""
from __future__ import annotations

import sys

import lawlib as L

FIELDS = ("제목", "법령MST", "법령ID", "법령구분", "소관부처", "공포일자", "시행일자", "상태", "출처")


def build() -> list[dict]:
    aliases: dict[str, list[str]] = {}
    for alias, name, _ in L.read_tsv(L.DATA_DIR / "aliases.tsv"):
        aliases.setdefault(name, []).append(alias)
    out = []
    for category, name in L.load_law_list():
        files = {p.stem: L.read_law(p)[0] for p in L.law_files(name)}
        if files:
            out.append({
                "법령": files["법률"]["제목"], "약칭": aliases.get(name, []), "디렉토리": name, "카테고리": category,
                "파일": {stem: {k: meta.get(k, "") for k in FIELDS} for stem, meta in files.items()}})
    return out


def main() -> int:
    laws = build()
    L.dump_json(L.DATA_DIR / "laws.json", laws)
    print(f"법령 목록 {len(laws)}개 → data/laws.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
