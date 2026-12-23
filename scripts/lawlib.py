"""법령 마크다운(laws/) 공통 파서.

다른 스크립트가 함께 쓰는 모듈이다. 외부 패키지에 의존하지 않는다.

원문 구조 (legalize-kr 형식)
  ##### 제14조 (산지전용허가)      조
  **①** ...                        항
    1\\. ...   /   9의2\\. ...      호 (들여쓰기 2칸)
      가\\. ...                     목 (들여쓰기 4칸)
  ## 부칙                          이후는 부칙 (조문으로 취급하지 않음)
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAWS_DIR = ROOT / "laws"
DATA_DIR = ROOT / "data"
CURATED_DIR = ROOT / "curated"
KST = timezone(timedelta(hours=9))      # 시행일은 한국 날짜로 따진다

JO = r"제\d+조(?:의\d+)?"

HEADING_RE = re.compile(r"^#{1,6}\s")
ARTICLE_RE = re.compile(rf"^#{{2,6}}\s*({JO})\s*(?:\((.*)\))?\s*$")
PARA_RE = re.compile(r"^\*\*([①-⑳㉑-㉟㊱-㊿])\*\*\s*(.*)$")
ITEM_RE = re.compile(r"^ {2}(\d+(?:의\d+)?)\\?\.\s*(.*)$")
SUB_RE = re.compile(r"^ {4}([가-힣]{1,2}(?:의\d+)?)\\?\.\s*(.*)$")
DELETED_RE = re.compile(r"^삭제\s*(?:<|$)")

CIRCLED = {c: i for i, c in enumerate(
    "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
    "㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟"
    "㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿", 1)}


@dataclass
class Item:
    """호. text에는 딸린 목까지 줄바꿈으로 이어 붙인다."""
    no: str
    text: str
    line: int


@dataclass
class Para:
    """항. 항 번호가 없는 조문은 no=0 하나로 표현한다."""
    no: int
    text: str
    line: int
    items: list[Item] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"제{self.no}항" if self.no else ""


@dataclass
class Article:
    jo: str
    title: str
    line: int
    end: int = 0          # 본문 마지막 줄 번호 (포함)
    body: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.body).strip()

    @property
    def deleted(self) -> bool:
        return not self.title and bool(DELETED_RE.match(self.text))

    @property
    def paras(self) -> list[Para]:
        out: list[Para] = []
        item = None
        for offset, line in enumerate(self.body):
            no = self.line + 1 + offset
            m = PARA_RE.match(line)
            if m:
                out.append(Para(CIRCLED[m.group(1)], m.group(2).strip(), no))
                item = None
                continue
            if not line.strip():
                continue
            if not out:
                out.append(Para(0, "", no))
            m = ITEM_RE.match(line)
            if m:
                item = Item(m.group(1), m.group(2).strip(), no)
                out[-1].items.append(item)
                continue
            if item is not None and SUB_RE.match(line):
                item.text += "\n" + line.strip().replace("\\.", ".")
                continue
            # 항 본문이 여러 줄이거나 호 목록 뒤에 이어지는 단서
            target = out[-1]
            target.text = f"{target.text}\n{line.strip()}".strip()
        return out


def kind_order(path: Path) -> int:
    """법률 0, 시행령 1, 시행규칙 2(부처별 파일 포함), 그 밖 9"""
    return next((i for i, k in enumerate(("법률", "시행령", "시행규칙")) if path.stem.startswith(k)), 9)


def law_files(name: str) -> list[Path]:
    """법률, 시행령, 시행규칙 순. 원본에 섞인 옛 법령은 뺀다.

    조선총독부법령, 그리고 옛 시행규칙을 폐지한 규칙("…은 이를 폐지한다" 한 조만 있고 조 번호가 '제0조')이다.
    """
    files = [p for p in (LAWS_DIR / name).glob("*.md") if kind_order(p) < 9 and set(read_law(p)[1]) != {"제0조"}]
    return sorted(files, key=lambda p: (kind_order(p), p.stem))


def norm(name: str) -> str:
    """법령명·검색어 비교용 정규화: 공백 제거, 가운뎃점 통일."""
    return re.sub(r"[·・‧∙•]", "ㆍ", re.sub(r"\s+", "", name))


def annex_label(text: str) -> str:
    """'별표4', '별표 4' → '별표 4' / '별지 제1호 서식' → '별지 제1호서식'"""
    return re.sub(r"^(별표|별지)", r"\1 ", re.sub(r"\s+", "", text)).strip()


def parse_frontmatter(text: str) -> dict:
    """YAML frontmatter 파싱. 첨부파일은 dict 리스트, 소관부처는 문자열 리스트가 된다."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}

    def unquote(v: str) -> str:
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] == "'":
            return v[1:-1].replace("''", "'")
        if len(v) >= 2 and v[0] == v[-1] == '"':
            return v[1:-1].replace('\\"', '"')
        return v

    meta: dict = {}
    key = None
    for line in text[3:end].splitlines():
        if not line.strip():
            continue
        if line.startswith("- "):
            m = re.match(r"^- ([^:\s][^:]*):(?:\s(.*))?$", line)
            entry = {m.group(1): unquote(m.group(2) or "")} if m else unquote(line[2:])
            meta[key].append(entry)
        elif line.startswith("  ") and key and meta[key] and isinstance(meta[key][-1], dict):
            k, _, v = line.strip().partition(":")
            meta[key][-1][k] = unquote(v)
        else:
            k, _, v = line.partition(":")
            key, v = k.strip(), v.strip()
            meta[key] = [] if v in ("", "[]") else unquote(v)
    return meta


def parse_articles(text: str) -> list[Article]:
    """본문 조문 목록. 부칙은 제외한다."""
    lines = text.splitlines()
    out: list[Article] = []
    cur = None
    for i, line in enumerate(lines, 1):
        if not HEADING_RE.match(line):
            if cur is not None:
                cur.body.append(line)
            continue
        if cur is not None:
            cur.end = i - 1
            cur = None
        if re.match(r"^#{1,6}\s*부칙", line):
            break
        m = ARTICLE_RE.match(line)
        if m:
            cur = Article(m.group(1), (m.group(2) or "").strip(), i)
            out.append(cur)
    if cur is not None:
        cur.end = len(lines)
    for a in out:
        while a.body and not a.body[-1].strip():
            a.body.pop()
        a.end = a.line + len(a.body)
    return out


def jo_key(jo: str) -> tuple[int, int]:
    """제12조의3 → (12, 3). 정렬용."""
    m = re.match(r"제(\d+)조(?:의(\d+))?", jo)
    return int(m.group(1)), int(m.group(2) or 0)


def read_tsv(path: Path) -> list[list[str]]:
    """탭 구분 표. 빈 줄과 '#'으로 시작하는 설명 줄은 건너뛴다."""
    return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def load_law_list() -> list[tuple[str, str]]:
    """data/law-list.tsv → [(카테고리, 디렉토리명)]"""
    return [(cat, name.strip()) for cat, name in read_tsv(DATA_DIR / "law-list.tsv")]


@lru_cache(maxsize=None)
def law_names() -> dict[str, str]:
    """정규화한 법령명(정식 이름, 약칭, 옛 이름) → 디렉토리명."""
    names = {norm(name): name for _, name in load_law_list()}
    for alias, name, _ in read_tsv(DATA_DIR / "aliases.tsv"):
        names.setdefault(norm(alias), name)
    return names


@lru_cache(maxsize=None)
def read_law(path: Path) -> tuple[dict, dict[str, Article]]:
    """법령 파일 → (frontmatter, {조문번호: Article}). 같은 실행 안에서는 캐시한다."""
    text = path.read_text(encoding="utf-8")
    return parse_frontmatter(text), {a.jo: a for a in parse_articles(text)}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
