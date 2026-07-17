#!/usr/bin/env python3
"""laws/ 아래 법령 마크다운의 YAML frontmatter를 파싱해 인덱스를 생성한다.

생성 파일:
  data/laws.json           법령별 메타데이터 카탈로그 (카테고리, MST, 법령ID, 시행일자 등)
  data/consolidations.json 인허가 의제 조항 목록 (조문 제목에 '의제'가 들어간 조문 자동 추출)
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAWS_DIR = ROOT / "laws"
DATA_DIR = ROOT / "data"

ARTICLE_RE = re.compile(r"^#{2,6}\s*(제\d+조(?:의\d+)?)\s*\(([^)]*)\)", re.MULTILINE)


def parse_frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    meta = {}
    key = None
    for line in text[3:end].splitlines():
        if not line.strip():
            continue
        if line.startswith("- ") and key:
            meta.setdefault(key, [])
            if isinstance(meta[key], list):
                meta[key].append(line[2:].strip().strip("'\""))
            continue
        m = re.match(r"^([^:\s][^:]*):\s*(.*)$", line)
        if m:
            key, val = m.group(1), m.group(2).strip().strip("'\"")
            meta[key] = val if val else []
    return meta


def main() -> int:
    categories = {}
    for line in (DATA_DIR / "law-list.tsv").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        cat, name = line.split("\t")
        categories[name] = cat

    laws = []
    consolidations = []
    for law_dir in sorted(LAWS_DIR.iterdir()):
        if not law_dir.is_dir():
            continue
        entry = {"디렉토리": law_dir.name, "카테고리": categories.get(law_dir.name, ""), "파일": {}}
        for md in sorted(law_dir.glob("*.md")):
            text = md.read_text(encoding="utf-8")
            meta = parse_frontmatter(text)
            entry["파일"][md.stem] = {
                "제목": meta.get("제목", ""),
                "법령MST": meta.get("법령MST", ""),
                "법령ID": meta.get("법령ID", ""),
                "법령구분": meta.get("법령구분", ""),
                "소관부처": meta.get("소관부처", []),
                "공포일자": meta.get("공포일자", ""),
                "시행일자": meta.get("시행일자", ""),
                "상태": meta.get("상태", ""),
                "출처": meta.get("출처", ""),
            }
            for m in ARTICLE_RE.finditer(text[text.find("\n---") + 4:]):
                jo, title = m.group(1), m.group(2).strip()
                if "의제" in title and "공무원" not in title:
                    consolidations.append({
                        "법령": meta.get("제목", law_dir.name),
                        "파일": f"laws/{law_dir.name}/{md.name}",
                        "조문": jo,
                        "조문제목": title,
                    })
        laws.append(entry)

    (DATA_DIR / "laws.json").write_text(
        json.dumps(laws, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (DATA_DIR / "consolidations.json").write_text(
        json.dumps(consolidations, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"laws.json: {len(laws)}개 법령, consolidations.json: {len(consolidations)}개 의제 조항")
    return 0


if __name__ == "__main__":
    sys.exit(main())
