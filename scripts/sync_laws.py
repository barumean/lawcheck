#!/usr/bin/env python3
"""legalize-kr 클론에서 data/law-list.tsv의 법령을 laws/로 가져온다.

보통은 직접 부르지 않고 scripts/sync.sh를 실행한다. 클론의 작업 폴더는 쓰지 않고 git 이력만 읽는다.
이력은 최근 3년이면 충분하다. 그보다 오래된 개정은 부칙에 적힌 시행일만 확인한다.

쓰는 파일
  laws/                 원본 HEAD의 본문 그대로
  data/sync-meta.json   원본 커밋, 동기화 일시, 직전 동기화와 비교한 추가ㆍ개정ㆍ삭제 파일
  data/pending.json     아직 시행되지 않은 개정이 섞인 조문과 개정 직전 본문 (형식은 pending.py)
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import lawlib as L
import pending

META_FILE = L.DATA_DIR / "sync-meta.json"
SOURCE_URL = "https://github.com/legalize-kr/legalize-kr"
HISTORY = "3 years ago"


def git(src: Path, *args: str, stdin: str | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(src), "-c", "core.quotepath=off", *args], check=True,
                          input=stdin.encode() if stdin is not None else None, stdout=subprocess.PIPE).stdout


def list_versions(src: Path, names: set[str]) -> dict[str, list[str]]:
    """{'법령/파일.md': [blob, …]} 공포 순(오래된 것부터). 마지막이 HEAD의 본문이다."""
    def key(path: str) -> str | None:
        parts = path.split("/")
        return "/".join(parts[1:]) if len(parts) == 3 and parts[0] == "kr" and parts[1] in names else None

    head = {}
    for line in git(src, "ls-tree", "-r", "HEAD", "--", "kr").decode().splitlines():
        meta, path = line.split("\t")
        if key(path) and path.endswith(".md"):
            head[key(path)] = meta.split()[2]

    versions: dict[str, list[str]] = {k: [blob] for k, blob in head.items()}   # 여기서는 최신부터 쌓는다
    log = git(src, "log", f"--since={HISTORY}", "--raw", "--no-abbrev", "--no-renames", "--format=", "HEAD")
    for line in log.decode().splitlines():
        meta, _, path = line.partition("\t")
        found = versions.get(key(path) or "")
        if found is not None:
            _, _, old, new, _ = meta.split()
            for blob in (new, old):
                if set(blob) != {"0"} and blob != found[-1]:
                    found.append(blob)
    return {k: v[::-1] for k, v in versions.items()}


def read_blobs(src: Path, blobs: list[str]) -> dict[str, bytes]:
    listing = "\n".join(blobs) + "\n"
    if subprocess.run(["git", "-C", str(src), "config", "remote.origin.promisor"], capture_output=True).returncode == 0:
        # 본문 없이 받은 클론: 필요한 본문만 한 번에 받는다 (하나씩 받으면 매우 느리다)
        git(src, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "--quiet", "origin", "--no-tags",
            "--no-write-fetch-head", "--filter=blob:none", "--stdin", stdin=listing)
    raw = git(src, "cat-file", "--batch", stdin=listing)
    out, i = {}, 0
    while i < len(raw):
        eol = raw.index(b"\n", i)
        sha, _, size = raw[i:eol].decode().split()
        out[sha] = raw[eol + 1:eol + 1 + int(size)]
        i = eol + int(size) + 2
    return out


def snapshot() -> dict[str, dict]:
    """laws/의 {상대경로: frontmatter}"""
    return {str(p.relative_to(L.LAWS_DIR)): L.parse_frontmatter(p.read_text(encoding="utf-8"))
            for p in sorted(L.LAWS_DIR.glob("*/*.md"))}


def main() -> int:
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_dir():
        print("사용법: sync_laws.py <legalize-kr 클론 경로>", file=sys.stderr)
        return 2
    src = Path(sys.argv[1])
    names = [name for _, name in L.load_law_list()]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        print(f"law-list.tsv에 중복된 법령: {', '.join(sorted(dup))}", file=sys.stderr)
        return 2

    versions = list_versions(src, set(names))
    if not versions:
        print(f"legalize-kr 클론이 아니거나 kr/ 아래에 목록의 법령이 없음: {src}", file=sys.stderr)
        return 2
    blobs = read_blobs(src, sorted({b for v in versions.values() for b in v}))

    before = snapshot()
    present = {k.split("/")[0] for k in versions}
    missing = [n for n in names if n not in present]      # 기존 사본은 지우지 않고 남겨 둔다
    for old in before:
        if old not in versions and old.split("/")[0] in present:
            (L.LAWS_DIR / old).unlink()
    for path, found in versions.items():
        dest = L.LAWS_DIR / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blobs[found[-1]])
    for d in sorted(L.LAWS_DIR.iterdir()):
        if d.is_dir() and d.name not in names:
            print(f"목록에서 빠져 삭제: laws/{d.name}", file=sys.stderr)
            shutil.rmtree(d)
    after = snapshot()

    now = datetime.now(L.KST)
    today = now.date().isoformat()
    result = {}
    for path in sorted(versions):
        texts = [blobs[b].decode("utf-8") for b in versions[path]]
        found = pending.compute([(L.parse_frontmatter(t), t) for t in texts], today)
        if found:
            result[path] = found
    L.dump_json(pending.PENDING_FILE, {"기준일": today, "파일": result})

    def brief(meta: dict) -> dict:
        return {"공포일자": meta.get("공포일자", ""), "시행일자": meta.get("시행일자", "")}

    changed = [k for k in after if k in before and after[k].get("법령MST") != before[k].get("법령MST")]
    diff = {
        "추가": [k for k in after if k not in before],
        "개정": [{"파일": k, "이전": brief(before[k]), "이후": brief(after[k])} for k in changed],
        "삭제": [k for k in before if k not in after],
    }
    commit, latest = git(src, "log", "-1", "--format=%H %cd", "--date=short").decode().split()
    meta = {
        "원본저장소": SOURCE_URL,
        "원본커밋": commit,
        "원본최신공포일": latest,
        "동기화일시": now.isoformat(timespec="seconds"),
        "법령수": len({k.split("/")[0] for k in after}),
        "파일수": len(after),
        "원본에없는법령": missing,
        "변경": diff,
    }
    L.dump_json(META_FILE, meta)

    print(f"법령 {meta['법령수']}개, 파일 {meta['파일수']}개 — "
          f"추가 {len(diff['추가'])}, 개정 {len(diff['개정'])}, 삭제 {len(diff['삭제'])} (원본 최신 공포일 {latest})")
    print(f"시행 전 개정이 섞인 조문 {sum(len(r.get('조문', {})) for r in result.values())}개 "
          f"(파일 {len(result)}개) → data/pending.json")
    for name in missing:
        print(f"원본에 없음: {name} — 법령명이 바뀌었거나 폐지됐는지 확인하고 law-list.tsv를 고칠 것", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
