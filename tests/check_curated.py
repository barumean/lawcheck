#!/usr/bin/env python3
"""기존 큐레이션 데이터 점검 (check 담당, 읽기 전용).

점검 항목
  A. data/permits.json  : 파일 실재, 법령명, 조문 실재, 조문 제목 일치, 삭제 조문 여부
  B. curated/checklists : 인용한 '법령 제N조' 실재, 괄호 제목 일치
  C. 의제 분류          : 체크리스트가 '의제'로 적은 항목이 curated/consolidations/graph.json
                          해당 조문의 호 원문에 있는지, 일부 호만 의제인지, 빠진 주요 의제는 없는지

사용: python tests/check_curated.py [--json] [--root <저장소 루트>]
표준 라이브러리만 사용한다. 저장소 파일을 수정하지 않는다.
종료 코드: 확인할 항목이 있으면 1, 없으면 0.
"""
import argparse
import json
import re
import sys
from pathlib import Path

DOT = "[ㆍ·・]"


def norm(s):
    s = re.sub(r"[ㆍ·・]", "", s)
    s = re.sub(r"[\s　]", "", s)
    return re.sub(r"[「」『』()（）\[\]<>,.]", "", s)


def load_laws(root):
    """law title -> {dir, articles{제N조: title}}"""
    laws = {}
    for d in sorted((root / "laws").iterdir()):
        f = d / "법률.md"
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf8")
        m = re.search(r"^제목:\s*(.+)$", text, re.M)
        title = m.group(1).strip() if m else d.name
        arts = {}
        for h in re.finditer(r"^#{4,6}\s*(제\d+조(?:의\d+)?)(?:\s*\(([^)\n]*)\))?\s*(.*)$", text, re.M):
            key, t, rest = h.group(1), (h.group(2) or "").strip(), h.group(3).strip()
            if not t and rest.startswith("삭제"):
                t = "삭제"
            arts[key] = t
        laws[title] = {"dir": d.name, "articles": arts, "file": f"laws/{d.name}/법률.md"}
    return laws


def law_regex(laws):
    names = sorted(laws, key=len, reverse=True)
    parts = []
    for n in names:
        p = re.escape(n).replace("\\ ", r"\s*")
        p = re.sub(r"[ㆍ·・]", DOT, p)
        parts.append((n, re.compile(p)))
    return parts


def find_law_mentions(line, parts):
    spans = []
    for n, rx in parts:
        for m in rx.finditer(line):
            s, e = m.span()
            if any(not (e <= a or s >= b) for a, b, _ in spans):
                continue
            spans.append((s, e, n))
    return sorted(spans)


CITE = re.compile(r"(제\d+조(?:의\d+)?)(?:\s*\(([^)\n]+)\))?")


def title_ok(want, have):
    a, b = norm(want), norm(have)
    return a == b or (a and a in b) or (b and b in a)


def check_permits(root, laws):
    rows = []
    data = json.loads((root / "data" / "permits.json").read_text(encoding="utf8"))
    nlaw = {norm(k): k for k in laws}
    for i, p in enumerate(data, 1):
        loc = f"data/permits.json #{i} {p.get('인허가명')}"
        f = root / p["파일"]
        if not f.is_file():
            rows.append((loc, "파일 없음", p["파일"], "파일 경로 정정"))
            continue
        lk = nlaw.get(norm(p["법령"]))
        if not lk:
            rows.append((loc, "법령명 불일치", p["법령"], "laws/ 법령 제목과 일치시킴"))
            continue
        if laws[lk]["file"] != p["파일"]:
            rows.append((loc, "파일-법령 불일치", f"{p['법령']} ↔ {p['파일']}", laws[lk]["file"]))
        arts = laws[lk]["articles"]
        if p["조문"] not in arts:
            rows.append((loc, "조문 없음", f"{p['법령']} {p['조문']}", "조문 번호 정정 또는 항목 삭제"))
            continue
        have = arts[p["조문"]]
        if have == "삭제":
            rows.append((loc, "삭제된 조문", f"{p['법령']} {p['조문']}", "항목 삭제"))
        elif norm(p["조문제목"]) != norm(have):
            rows.append((loc, "제목 불일치", f"data: {p['조문제목']} / 원문: {have}", f"조문제목을 '{have}'로"))
    return rows, len(data)


def section_context(lines):
    """줄별 문맥 법령(직전에 언급된 법령). 파일 머리의 '근거법' 포함."""
    return lines


def check_checklists(root, laws, parts):
    rows = []
    n_cites = 0
    for f in sorted((root / "curated" / "checklists").glob("*.md")):
        lines = f.read_text(encoding="utf8").splitlines()
        rel = f"curated/checklists/{f.name}"
        file_laws = []
        for ln in lines:
            for _, _, n in find_law_mentions(ln, parts):
                if n not in file_laws:
                    file_laws.append(n)
        ctx = None
        in_code = False
        for no, ln in enumerate(lines, 1):
            if ln.strip().startswith("```"):
                in_code = not in_code
                continue
            if in_code or "graph.json" in ln and "→" in ln and "제" not in ln:
                continue
            mentions = find_law_mentions(ln, parts)
            for m in CITE.finditer(ln):
                pre = ln[max(0, m.start() - 6):m.start()]
                if re.search(r"(시행령|시행규칙|같은 법 시행령)\s*$", pre):
                    continue
                before = [x for x in mentions if x[1] <= m.start()]
                if before:
                    law = before[-1][2]
                    src = "명시"
                else:
                    law = ctx or (file_laws[0] if file_laws else None)
                    src = "문맥"
                art, title = m.group(1), (m.group(2) or "").strip()
                if title and re.match(r"^(?:\d|제\d|\w*항)", title) and "조" not in title and len(title) < 3:
                    title = ""
                n_cites += 1
                loc = f"{rel}:{no}"
                cite = f"{law} {art}" if law else art
                if law is None:
                    rows.append((loc, "법령 특정 불가", art, "법령명 명시"))
                    continue
                have = laws[law]["articles"].get(art)
                if have is None:
                    # 문맥 추정이 틀렸을 수 있음: 파일에 나온 다른 법령에서 찾아 본다
                    alt = [l for l in file_laws if art in laws[l]["articles"] and
                           (not title or title_ok(title, laws[l]["articles"][art]))]
                    if src == "문맥" and alt:
                        continue
                    rows.append((loc, "조문 없음", f"{cite}" + (f" ({title})" if title else ""), "조문 번호 정정"))
                elif have == "삭제":
                    rows.append((loc, "삭제된 조문", cite, "인용 삭제 또는 대체 조문"))
                elif title and not title_ok(title, have):
                    alt = [l for l in file_laws if art in laws[l]["articles"] and
                           title_ok(title, laws[l]["articles"][art])]
                    if src == "문맥" and alt:
                        continue
                    rows.append((loc, "제목 불일치", f"{cite} ({title}) / 원문: {have}", f"괄호 제목을 '{have}'로"))
            if mentions:
                ctx = mentions[-1][2]
    return rows, n_cites


# 체크리스트 의제 목록의 단어 -> graph 호 원문에 있어야 할 (법령명, 조문 정규식)
KEYWORDS = [
    ("개발행위허가", "국토의 계획 및 이용에 관한 법률", r"제56조"),
    ("개발행위", "국토의 계획 및 이용에 관한 법률", r"제56조"),
    ("농지전용", "농지법", r"제34조"),
    ("산지전용", "산지관리법", r"제14조"),
    ("입목벌채", "산림자원의 조성 및 관리에 관한 법률", r"제36조"),
    ("공유수면", "공유수면 관리 및 매립에 관한 법률", r"제(?:8|17|28|38)조"),
    ("도로점용", "도로법", r"제61조"),
    ("도로공사", "도로법", r"제36조"),
    ("하천점용", "하천법", r"제33조"),
    ("하천공사", "하천법", r"제30조"),
    ("소하천", "소하천정비법", r"제(?:10|14)조"),
    ("건축허가", "건축법", r"제11조"),
    ("사도개설", "사도법", r"제4조"),
    ("사방지", "사방사업법", r"제(?:14|20)조"),
    ("공공하수도", "하수도법", r"제(?:16|24)조"),
    ("배수설비", "하수도법", r"제27조"),
    ("전용상수도", "수도법", r"제(?:52|54)조"),
    ("공장설립", "산업집적활성화 및 공장설립에 관한 법률", r"제13조"),
    ("초지전용", "초지법", r"제23조"),
    ("에너지사용계획", "에너지이용 합리화법", r"제10조"),
    ("국유지", "국유재산법", r"제30조"),
    ("무연분묘", "장사 등에 관한 법률", r"제27조"),
    ("도시·군계획시설", "국토의 계획 및 이용에 관한 법률", r"제88조"),
    ("사업인정", "공익사업을 위한 토지 등의 취득 및 보상에 관한 법률", r"제20조"),
    ("항만", "항만법", r"제9조"),
    ("하수도 공사", "하수도법", r"제16조"),
    ("대지조성사업", "주택법", r"제15조"),
]
# 체크리스트에 적혀 있지 않은데 의제에 있으면 알려 줄 주요 항목(정보)
NOTABLE = [("소방", "소방시설 설치 및 관리에 관한 법률", r"제6조"),
           (r"도로[^,;]{0,6}점용", "도로법", r"제61조"), (r"하천[^,;]{0,8}점용", "하천법", r"제33조"),
           ("농지전용", "농지법", r"제34조"), ("산지전용", "산지관리법", r"제14조")]


def item_has(item_text, law, art_rx):
    return norm(law) in norm(item_text) and re.search(art_rx, item_text) is not None


# 의제 목록을 직접 적은 체크리스트 블록: (파일, 시작 줄 패턴, 모법령, 조문)
GIJE_BLOCKS = [
    ("01_개발행위허가.md", r"인허가 의제 서류 동시 제출", "국토의 계획 및 이용에 관한 법률", "제61조"),
    ("02_주택건설사업.md", r"인허가 의제 서류 동시 제출", "주택법", "제19조"),
    ("03_정비사업.md", r"인허가 의제 서류 동시 제출", "도시 및 주거환경정비법", "제57조"),
    ("04_도시개발사업.md", r"인허가 의제 서류 동시 제출", "도시개발법", "제19조"),
    ("05_산업단지-공장설립.md", r"인허가 의제 서류 동시 제출", "산업입지 및 개발에 관한 법률", "제21조"),
    ("05_산업단지-공장설립.md", r"\*\*의제\*\*", "산업집적활성화 및 공장설립에 관한 법률", "제13조의2"),
    ("06_물류단지.md", r"인허가 의제 서류 동시 제출", "물류시설의 개발 및 운영에 관한 법률", "제30조"),
    ("07_관광단지-레저.md", r"\*\*인허가 의제\*\*", "관광진흥법", "제58조"),
]


def check_gije(root, laws, parts):
    graph = json.loads((root / "curated" / "consolidations" / "graph.json").read_text(encoding="utf8"))
    gidx = {}
    for g in graph:
        gidx.setdefault((norm(g["법령"]), g["조문"]), g)
    rows, info = [], []
    for fname, pat, law, art in GIJE_BLOCKS:
        f = root / "curated" / "checklists" / fname
        rel = f"curated/checklists/{fname}"
        lines = f.read_text(encoding="utf8").splitlines()
        idx = next((k for k, ln in enumerate(lines) if re.search(pat, ln)), None)
        if idx is None:
            rows.append((rel, "의제 블록을 찾지 못함(파일이 바뀜)", pat, "GIJE_BLOCKS 갱신"))
            continue
        block = [lines[idx]]
        j = idx + 1
        while j < len(lines) and lines[j].startswith("  ") and lines[j].strip():
            block.append(lines[j])
            j += 1
        text = " ".join(x.strip() for x in block)
        loc = f"{rel}:{idx+1}"
        g = gidx.get((norm(law), art))
        if not g:
            rows.append((loc, "의제 조항이 graph.json에 없음", f"{law} {art}", "모조항 확인"))
            continue
        if law not in laws or art not in laws[law]["articles"]:
            rows.append((loc, "모조항이 laws/에 없음", f"{law} {art}", "조문 번호 정정"))
        body = re.sub(r"\(전체 목록:.*?\)", "", text)
        seen = set()
        for kw, klaw, krx in KEYWORDS:
            if kw not in body or (klaw, krx) in seen:
                continue
            seen.add((klaw, krx))
            hit = [it for it in g["항목"] if item_has(it["원문"], klaw, krx)]
            if not hit:
                rows.append((loc, "의제 아님(원문에 없음)", f"{law} {art}: '{kw}' ({klaw} {krx.replace(chr(92), '')})",
                             f"'{kw}'를 의제 목록에서 빼고 별도 인허가로 옮김"))
            elif kw.startswith("개발행위"):
                part_only = all(re.search(r"제56조제\d항제\d", it["원문"]) and "제56조에 따른" not in it["원문"] for it in hit)
                if part_only:
                    rows.append((loc, "일부 호만 의제", f"{law} {art} 제{hit[0]['호']}호: 제56조제1항 일부 호만",
                                 "'개발행위허가 중 토지형질변경·분할(제56조제1항제2호·제4호)'처럼 범위 명시"))
        for kw, klaw, krx in NOTABLE:
            if re.search(kw, body):
                continue
            hit = [it for it in g["항목"] if item_has(it["원문"], klaw, krx)]
            if hit:
                kwn = re.sub(r"\[.*?\]\{.*?\}", "", kw)
                info.append((loc, "목록에 없는 의제(정보)", f"{law} {art} 제{hit[0]['호']}호: {kwn}", f"'{kwn}' 추가 검토"))
    return rows, info, len(GIJE_BLOCKS)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    root = Path(a.root)
    laws = load_laws(root)
    parts = law_regex(laws)
    ra, na = check_permits(root, laws)
    rb, nb = check_checklists(root, laws, parts)
    rc, info, nc = check_gije(root, laws, parts)
    out = {"laws": len(laws), "permits": na, "checklist_cites": nb, "gije_blocks": nc,
           "A_permits": ra, "B_checklist": rb, "C_gije": rc, "C_info": info}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        print(f"laws {len(laws)}개 / permits {na}건 / 체크리스트 인용 {nb}건 / 의제 블록 {nc}개")
        for k, title in (("A_permits", "A. permits.json"), ("B_checklist", "B. 체크리스트 인용"),
                         ("C_gije", "C. 의제 분류"), ("C_info", "C'. 정보(의제 목록에 없는 주요 의제)")):
            print(f"\n## {title}: {len(out[k])}건")
            for loc, kind, cur, fix in out[k]:
                print(f"| {loc} | {kind} | {cur} | {fix} |")
    sys.exit(1 if (ra or rb or rc) else 0)


if __name__ == "__main__":
    main()
