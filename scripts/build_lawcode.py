#!/usr/bin/env python3
"""법령을 코드베이스처럼 읽는다 (KrLaw 방식 벤치마킹, Lean 증명 없이 파이썬만 사용).

  법률/시행령/시행규칙 = 모듈, 조·항 = 심볼, 인용 = 함수 호출, 위임 = 다른 파일에 맡긴 선언,
  삭제 조문 = 이름만 남은 함수.  인용을 모두 풀어(링크) 깨진 호출을 찾고 위임 연결을 만든다.

생성 (curated/lawcode/):
  symbols.json      모듈별 조 목록. 조번호는 n*100+m (제16조의2 -> 1602)
  issues.json       깨진 인용 (삭제된 조문/항, 없는 조문/항)
  delegations.json  법률 조문의 위임 문구 -> 이를 구체화하는 시행령/시행규칙 조문
  callers.json      피인용 역인덱스 (이 조문을 부르는 곳)
  stats.json        법령별 인용 통계
  REPORT.md         사람이 읽는 요약

한계(의도적): 호·목 단위는 검사하지 않음, 부칙은 제외, 수록되지 않은 법령 인용은 '외부'로 분류.
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAWS = ROOT / "laws"
OUT = ROOT / "curated" / "lawcode"
KINDS = ["법률", "시행령", "시행규칙"]

HEAD_RE = re.compile(r"^#{5,6}\s*제(\d+)조(?:의(\d+))?\s*(?:\(([^)]*)\))?\s*$")
PARA_RE = re.compile(r"^\*\*([①-⑳㉑-㉟㊱-㊿])\*\*\s*(.*)$")
ANNOT_RE = re.compile(r"<[^<>\n]{0,300}>")
DELEG_RE = re.compile(
    r"(대통령령|총리령|[가-힣]{2,12}부령|[가-힣]{2,10}(?:위원회|청|처)규칙|조례)(?:으로|로)\s*(?:각각\s*)?정(?:하|한)"
)

LAW_TOK = r"「(?P<law>[^」]+)」"
REL_TOK = (r"(?<![가-힣」])(?P<rel>같은 법 시행령|같은 법 시행규칙|같은 법|같은 영|같은 규칙|이 법|이 영|이 규칙|법|영|규칙)"
           r"(?=\s*제\d+조)")
ART_TOK = r"제(?P<n>\d+)조(?:의(?P<m>\d+))?(?:제(?P<k>\d+)항)?"
TOKEN_RE = re.compile(f"{LAW_TOK}|{REL_TOK}|{ART_TOK}")
CONNECT_RE = re.compile(r"^\s*(?:,|ㆍ|·|및|또는|부터|까지|내지|과|와)\s*(?:,|및|또는)?\s*$")


def circled(ch):
    o = ord(ch)
    if 0x2460 <= o <= 0x2473:
        return o - 0x2460 + 1
    if 0x3251 <= o <= 0x325F:
        return o - 0x3251 + 21
    if 0x32B1 <= o <= 0x32BF:
        return o - 0x32B1 + 36
    return None


def art_no(n, m):
    return int(n) * 100 + int(m or 0)


def label(no):
    n, m = divmod(no, 100)
    return f"제{n}조" + (f"의{m}" if m else "")


def norm(name):
    return re.sub(r"[\s·ㆍ・･]", "", name)


def frontmatter_title(text):
    m = re.search(r"^제목:\s*(.+)$", text, re.MULTILINE)
    return m.group(1).strip().strip("'\"") if m else ""


def parse_doc(path):
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    # 본문 끝(부칙) 이전만 분석
    end = len(lines)
    for i, ln in enumerate(lines):
        if re.match(r"^##\s*부칙", ln):
            end = i
            break
    arts, cur = {}, None
    for ln in lines[:end]:
        m = HEAD_RE.match(ln)
        if m:
            no = art_no(m.group(1), m.group(2))
            cur = arts.setdefault(no, {"t": (m.group(3) or "").strip(), "d": False, "p": {}, "body": []})
            continue
        if ln.startswith("#"):
            cur = None
            continue
        if cur is not None:
            cur["body"].append(ln)
    for no, a in arts.items():
        body = "\n".join(a["body"]).strip()
        plain = ANNOT_RE.sub("", body).strip()
        a["text"] = body
        if re.fullmatch(r"삭제", plain) or (not plain and not a["t"]):
            a["d"] = True
        if a["t"] == "삭제":
            a["d"] = True
        for ln in a["body"]:
            pm = PARA_RE.match(ln)
            if pm:
                k = circled(pm.group(1))
                rest = ANNOT_RE.sub("", pm.group(2)).strip()
                a["p"][k] = "삭제" if rest == "삭제" else "ok"
    return text, arts


def load():
    docs = {}      # (dir, kind) -> {"title", "arts"}
    by_name = {}   # normalized 법률 title -> dir
    for d in sorted(p for p in LAWS.iterdir() if p.is_dir()):
        for kind in KINDS:
            # '시행규칙(기후에너지환경부령).md'처럼 부령명이 붙은 파일도 시행규칙으로 본다
            f = next(iter(sorted(d.glob(f"{kind}*.md"))), None)
            if f is None:
                continue
            text, arts = parse_doc(f)
            title = frontmatter_title(text) or d.name
            docs[(d.name, kind)] = {"title": title, "arts": arts}
            if kind == "법률":
                by_name[norm(title)] = d.name
    return docs, by_name


def resolve_law(raw, by_name):
    """「법명 [시행령|시행규칙]」 -> (dir, kind) 또는 None"""
    name = norm(raw)
    kind = "법률"
    for suf, k in (("시행규칙", "시행규칙"), ("시행령", "시행령")):
        if name.endswith(suf) and name[: -len(suf)] in by_name:
            return by_name[name[: -len(suf)]], k
    if name in by_name:
        return by_name[name], kind
    return None


def extract_citations(dirname, kind, text, by_name):
    """한 조문 본문에서 인용 추출 -> [(target, art_no, para, raw)]; target = (dir, kind) | ('외부', 법명)"""
    text = ANNOT_RE.sub("", text)
    # 괄호 깊이: dep[i] = i번째 글자 직전의 깊이
    dep, d = [], 0
    for ch in text:
        dep.append(d)
        if ch == "(":
            d += 1
        elif ch == ")":
            d = max(0, d - 1)
    dep.append(d)

    def gap_ok(start, end, d0):
        """carry 깊이(d0)보다 깊은 괄호 내용을 걷어낸 간격이 연결어뿐이면 True"""
        kept = "".join(text[i] for i in range(start, end) if max(dep[i], dep[i + 1]) <= d0)
        kept = re.sub(r"제\d+[항호](?:의\d+)?", "", kept)  # 'ㆍ제2항,' 같은 항·호 나열은 연결어로 취급
        return bool(CONNECT_RE.match(kept))

    cites = []
    pending = None   # LAW/REL 토큰 직후 ART를 기다리는 대상
    carry = None     # 연결어로 이어지는 대상
    carry_d = 0
    last_end = None
    last_ext = None  # 가장 최근 명시된 외부 법 (dir)
    for m in TOKEN_RE.finditer(text):
        if m.group("law"):
            raw = m.group("law")
            r = resolve_law(raw, by_name)
            if r:
                pending = r
                last_ext = r[0]
            else:
                pending = ("외부", raw.strip())
                last_ext = pending   # '같은 법'이 수록 외 법령을 가리키는 경우
            carry = None
            last_end = m.end()
            continue
        if m.group("rel"):
            rel = m.group("rel")
            base = last_ext or dirname
            pending = {
                "이 법": (dirname, "법률"), "이 영": (dirname, "시행령"), "이 규칙": (dirname, "시행규칙"),
                "법": (dirname, "법률"), "영": (dirname, "시행령"), "규칙": (dirname, "시행규칙"),
                "같은 법": (base, "법률"), "같은 법 시행령": (base, "시행령"),
                "같은 법 시행규칙": (base, "시행규칙"), "같은 영": (base, "시행령"),
                "같은 규칙": (base, "시행규칙"),
            }[rel]
            if isinstance(base, tuple) and rel.startswith("같은"):
                pending = base
            carry = None
            last_end = m.end()
            continue
        # ART
        gap = text[last_end:m.start()] if last_end is not None else None
        if pending is not None and gap is not None and re.fullmatch(r'\s*(?:\(이하[^()]*\))?\s*', gap):
            target = pending
        elif carry is not None and gap is not None and (dep[m.start()] > carry_d or gap_ok(last_end, m.start(), carry_d)):
            target = carry
        else:
            target = (dirname, kind)
        if pending is not None and target is pending:
            carry_d = dep[m.start()]
        pending = None
        carry = target if target != (dirname, kind) else None
        last_end = m.end()
        n, mm, k = m.group("n"), m.group("m"), m.group("k")
        ctx = text[max(0, m.start() - 40):m.end() + 15].replace("\n", " ")
        cites.append((target, art_no(n, mm), int(k) if k else None, ctx))
    return cites


def main():
    docs, by_name = load()
    issues, callers = [], defaultdict(list)
    stats = defaultdict(lambda: defaultdict(int))
    deleg_cites = defaultdict(list)  # (dir, art) -> [{src}]  시행령/시행규칙이 법 조문을 부르는 곳

    for (dname, kind), doc in docs.items():
        for no, a in doc["arts"].items():
            if a["d"]:
                continue
            src = f"{dname}/{kind}/{label(no)}"
            for target, tno, para, raw in extract_citations(dname, kind, a["text"], by_name):
                s = stats[dname]
                s["인용"] += 1
                if target[0] == "외부":
                    s["외부"] += 1
                    continue
                tdoc = docs.get(target)
                if tdoc is None:
                    s["미수록"] += 1   # 법은 있으나 해당 종류(시행령 등) 파일이 없음
                    continue
                tkey = f"{target[0]}/{target[1]}/{label(tno)}"
                tart = tdoc["arts"].get(tno)
                status = "ok"
                if tart is None:
                    status = "없는 조문"
                elif tart["d"]:
                    status = "삭제된 조문"
                elif para is not None and tart["p"]:
                    if para not in tart["p"]:
                        status = "없는 항"
                    elif tart["p"][para] == "삭제":
                        status = "삭제된 항"
                if status == "ok":
                    s["정상"] += 1
                    callers[tkey].append(src)
                    if kind != "법률" and target[1] == "법률" and target[0] == dname:
                        deleg_cites[(dname, tno)].append({"from": f"{kind}/{label(no)}", "항": para})
                else:
                    s["오류"] += 1
                    issues.append({"상태": status, "위치": src, "대상": tkey + (f"제{para}항" if para else ""),
                                   "문맥": raw})

    # 위임 그래프: 법률 조문의 위임 문구 -> 시행령/시행규칙 연결
    delegations = []
    for (dname, kind), doc in docs.items():
        if kind != "법률":
            continue
        for no, a in sorted(doc["arts"].items()):
            if a["d"]:
                continue
            kinds = sorted({m.group(1) for m in DELEG_RE.finditer(ANNOT_RE.sub("", a["text"]))})
            if not kinds:
                continue
            linked = deleg_cites.get((dname, no), [])
            delegations.append({
                "법": dname, "조": label(no), "제목": a["t"], "위임": kinds,
                "연결": sorted({f"{x['from']}" + (f"(법 제{x['항']}항)" if x["항"] else "") for x in linked}),
                "시행령_있음": (dname, "시행령") in docs or (dname, "시행규칙") in docs,
            })

    OUT.mkdir(parents=True, exist_ok=True)
    symbols = {f"{d}/{k}": {"title": v["title"], "articles": {
        str(no): [a["t"], 1 if a["d"] else 0] for no, a in sorted(v["arts"].items())}}
        for (d, k), v in docs.items()}
    dump = lambda name, obj: (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
                                                      encoding="utf-8")
    dump("symbols.json", symbols)
    dump("issues.json", issues)
    dump("delegations.json", delegations)
    dump("callers.json", {k: sorted(set(v)) for k, v in sorted(callers.items())})
    dump("stats.json", {k: dict(v) for k, v in sorted(stats.items())})
    write_report(docs, stats, issues, delegations, callers)
    tot = lambda key: sum(v[key] for v in stats.values())
    print(f"모듈 {len(docs)}개, 조문 {sum(len(d['arts']) for d in docs.values())}개")
    print(f"인용 {tot('인용')}건: 정상 {tot('정상')}, 오류 {tot('오류')}, 외부 {tot('외부')}, 미수록 {tot('미수록')}")
    linked = sum(1 for d in delegations if d["연결"])
    print(f"위임 조문 {len(delegations)}건 중 하위법령 연결 {linked}건")
    return 0


def write_report(docs, stats, issues, delegations, callers):
    by_status = defaultdict(list)
    for i in issues:
        by_status[i["상태"]].append(i)
    tot = lambda key: sum(v[key] for v in stats.values())
    L = ["# lawcode 보고서", "",
         "`scripts/build_lawcode.py`가 자동 생성합니다. **참고용 후보 목록**이며 오류 확정이 아닙니다 "
         "(법령 개정으로 인용이 어긋난 곳, 또는 이 스크립트의 인용 해석이 틀린 곳일 수 있음. 원문 확인 필요).", "",
         "## 요약", "",
         f"- 모듈(법률/시행령/시행규칙) {len(docs)}개, 조문 {sum(len(d['arts']) for d in docs.values())}개",
         f"- 인용 {tot('인용')}건 → 정상 {tot('정상')} / 의심 {tot('오류')} / 수록 외 법령 {tot('외부')} / 파일 없음 {tot('미수록')}",
         f"- 위임 문구가 있는 법률 조문 {len(delegations)}건, 그중 시행령·시행규칙 연결 확인 "
         f"{sum(1 for d in delegations if d['연결'])}건",
         ""]
    for st in ("삭제된 조문", "삭제된 항", "없는 조문", "없는 항"):
        L.append(f"- {st}: {len(by_status[st])}건")
    for st in ("삭제된 조문", "삭제된 항", "없는 조문", "없는 항"):
        items = by_status[st]
        if not items:
            continue
        L += ["", f"## {st} 인용 ({len(items)}건)", "", "| 위치 | 대상 | 문맥 |", "|---|---|---|"]
        for i in items[:80]:
            L.append(f"| {i['위치']} | {i['대상']} | {i['문맥'].replace('|', '/')} |")
        if len(items) > 80:
            L.append(f"| … | 외 {len(items) - 80}건은 issues.json | |")
    unlinked = [d for d in delegations if not d["연결"] and d["시행령_있음"]]
    L += ["", f"## 하위법령 연결을 찾지 못한 위임 ({len(unlinked)}건, 상위 40건)", "",
          "| 법 | 조 | 위임 |", "|---|---|---|"]
    for d in unlinked[:40]:
        L.append(f"| {d['법']} | {d['조']} {d['제목']} | {', '.join(d['위임'])} |")
    L += ["", "## 가장 많이 불리는 조문 (피인용 상위 20)", "", "| 조문 | 피인용 |", "|---|---|"]
    for k, v in sorted(callers.items(), key=lambda kv: -len(set(kv[1])))[:20]:
        L.append(f"| {k} | {len(set(v))} |")
    (OUT / "REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
