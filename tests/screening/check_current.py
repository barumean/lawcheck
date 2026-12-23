#!/usr/bin/env python3
"""S13 (check 소유): 시행 예정 판본이 laws/·결과·팝업 기본 본문에 쓰이지 않는지 전수 검사.
  1. laws/ 모든 파일: 시행일자 <= 기준일, 상태가 시행예정이 아님
  2. laws/ 모든 조: 개정일 태그의 부칙 시행일 > 기준일이면 미시행 개정이 본문에 반영된 것(부칙 '다만' 뒤의 날짜는 '수동 확인')
  3. laws-pending/: laws/ 에 현행본이 있고, 시행일자 > 기준일, 내용이 다름
  4. articles.json 의 조별 시행일이 부칙에서 계산되고, 팝업의 개정 예정 시행일이 그 날짜와 같음
  5. 요인·추진법령·의제가 인용한 조: laws/ 에 있고 2에 걸리지 않으며, /api/article 기본 본문이 laws/ 것이고 예정본이 아님
실행: python -X utf8 -I tests/screening/check_current.py [--date YYYY-MM-DD] [--sample]   (--sample: lifelaw 대조용 표본 목록)
"""
import calendar, json, random, re, sys
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import screen  # noqa: E402
from common import norm  # noqa: E402
sys.stdout.reconfigure(encoding="utf-8")
BASE = date.fromisoformat(sys.argv[sys.argv.index("--date") + 1]) if "--date" in sys.argv else \
    date.fromisoformat(json.loads((ROOT / "curated/screening/law-status.json").read_text(encoding="utf-8"))["기준일"])
LAWS, PENDING = ROOT / "laws", ROOT / "laws-pending"
D = r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})"
HEAD = re.compile(r"^#+\s*(제\d+조(?:의\d+)?)(?![의\d])")

# 사람이 원문으로 확인: 항·호 첫 줄은 그대로이고 바뀌는 것은 그 아래 '목'뿐
CHECKED = {("관광진흥법/법률.md", "제3조", "3"), ("국가를당사자로하는계약에관한법률/시행령.md", "제26조", "5")}

def meta(text, key):
    m = re.search(rf"^{key}:\s*'?([^'\n]*)'?\s*$", text[:1500], re.M)
    return m.group(1).strip() if m else ""

@lru_cache(maxsize=None)
def parse(path):
    """파일 → (본문 전체, {조: 본문}, 부칙 구간)"""
    text = path.read_text(encoding="utf-8")
    cut = re.search(r"^## 부칙", text, re.M)
    main, tail = (text[:cut.start()], text[cut.start():]) if cut else (text, "")
    arts, key = {}, None
    for line in main.splitlines():
        if line.startswith("#"):
            m = HEAD.match(line)
            key = m.group(1) if m else None
            if key:
                arts[key] = [line]
        elif key:
            arts[key].append(line)
    return text, {k: "\n".join(v).replace("**", "").replace("\\.", ".") for k, v in arts.items()}, tail

def clause_days(clause, promulgated):
    out = [date(*map(int, m)) for m in re.findall(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일(?:부터)?\s*(?:각각 )?(?:시행|부터)", clause)]
    for y_, m_, d_ in re.findall(r"공포 ?후 (?:(\d+)년)? ?(?:(\d+)개월)? ?(?:(\d+)일)?이 경과한 날", clause):
        if not (y_ or m_ or d_):
            continue
        start = promulgated + timedelta(days=1)   # 첫날 불산입
        y, m = divmod(start.year * 12 + start.month - 1 + int(y_ or 0) * 12 + int(m_ or 0), 12)
        last = calendar.monthrange(y, m + 1)[1]
        day = date(y, m + 1, start.day) if start.day <= last else date(y, m + 1, last) + timedelta(days=1)
        out.append(day + timedelta(days=int(d_ or 0)))
    return out

@lru_cache(maxsize=None)
def addenda(path):
    """{공포일: (본 시행일 목록, 단서 시행일 목록)}"""
    out = {}
    for block in re.split(r"^(?=부칙)", parse(path)[2], flags=re.M):
        m = re.match(rf"부칙[^\n]*<[^>\n]*,\s*{D}", block)
        if not m:
            continue
        day = date(*map(int, m.groups()))
        first = re.split(r"제2조\s*\(", block.split("\n", 1)[-1])[0]
        main, _, proviso = first.partition("다만")
        a, b = out.get(day, ([], []))
        out[day] = (a + clause_days(main, day), b + clause_days(proviso, day))
    return out

@lru_cache(maxsize=None)
def early(path, key, jo):
    """부칙 단서가 이 조(또는 그 항·호)를 기준일 이전에 먼저 시행한다고 적었는가"""
    for f in (path, PENDING / path.relative_to(LAWS)):
        if not f.exists():
            continue
        for block in re.split(r"^(?=부칙)", parse(f)[2], flags=re.M):
            m = re.match(rf"부칙[^\n]*<[^>\n]*,\s*{D}", block)
            if not m or date(*map(int, m.groups())) != key:
                continue
            proviso = re.split(r"제2조\s*\(", block.split("\n", 1)[-1])[0].partition("다만")[2]
            for part in re.split(r"시행하고|시행하며|시행한다|\n\s*\d+\\?\.\s", proviso):
                days = clause_days(part, key) + ([key] if "공포한 날" in part else [])
                if days and max(days) <= BASE and re.search(rf"{jo}(?!의\d|\d)", part):
                    return True
    return False

def future(path, body, jo=""):
    """(확실: 본 시행일이 모두 미래, 수동: 단서에만 미래) 날짜"""
    sure, maybe = set(), set()
    for tag in re.findall(r"(?:개정|신설|삭제|본조신설|전문개정)\s*<?([^<>\[\]\n]*\d{4}\.[^<>\[\]\n]*)", body):
        for y, m, d in re.findall(D, tag):
            key = date(int(y), int(m), int(d))
            main, proviso = addenda(path).get(key, ([], []))
            twin = PENDING / path.relative_to(LAWS)   # 현행본에 미래 부칙이 없어도 예정본 부칙으로 판정
            if not main and not proviso and twin.exists():
                main, proviso = addenda(twin).get(key, ([], []))
            if main and min(main) > BASE and not early(path, key, jo):
                sure.add(min(main))
            elif any(x > BASE for x in proviso):
                maybe.add(min(x for x in proviso if x > BASE))
    for y, m, d in re.findall(rf"\[시행일\s*:\s*{D}", body):
        if date(int(y), int(m), int(d)) > BASE:
            sure.add(date(int(y), int(m), int(d)))
    return sure, maybe

CIRC = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

def unit_line(body, hang, ho):
    """조 본문에서 제N항(ho 없음) 또는 제N호 줄"""
    cur, got = None, []
    for line in body.split("\n"):
        t = line.strip().replace("\\.", ".")
        if got:
            if t and not re.match(r"[가-하]\.\s|\d+\)\s", t):
                break
            if t:
                got.append(t)
            continue
        if t and t[0] in CIRC:
            cur = CIRC.index(t[0]) + 1
            if not ho and cur == hang:
                return t
        m = re.match(r"(\d+(?:의\d+)?)\.\s", t)
        if ho and m and m.group(1) == ho and (hang is None or cur == hang):
            got.append(t)
    return "\n".join(got) or None

def later_units(part):
    """단서 한 마디 → [(조, 항, 호)] 나중 시행 항·호('부터 …까지'와 'ㆍ' 나열을 펼침, 목 단위는 제외)"""
    out, jo, hang = [], None, None
    for m in re.finditer(r"(제\d+조(?:의\d+)?)|제(\d+)항(?:부터 제(\d+)항까지)?|제(\d+)호(?:부터 제(\d+)호까지)?((?:의\d+)?)([가-하]목)?", part):
        a, h1, h2, o1, o2, ui, mok = m.groups()
        if a:
            jo, hang = a, None
        elif h1:
            hang = int(h1)
            if not re.match(r"(부터 제\d+항까지)?\s*(제\d+호|각 호)", part[m.start() + len(f"제{h1}항"):]):
                out += [(jo, h, None) for h in range(int(h1), int(h2 or h1) + 1)]
        elif o1 and not mok:
            out += [(jo, hang, f"{o}{ui}") for o in range(int(o1), int(o2 or o1) + 1)]
    return [u for u in out if u[0]]

def preapplied_units(files):
    """부칙 단서가 나중 시행이라 한 항·호가 laws/ 본문에 예정본과 같은 글로 들어 있는 곳(글이 실제로 새 것인 경우를 사람이 확인)"""
    out = []
    for rel, p in files.items():
        twin = PENDING / rel
        if not twin.exists():
            continue
        cur, nxt, seen = parse(p)[1], parse(twin)[1], set()
        for f in (twin, p):
            for block in re.split(r"^(?=부칙)", parse(f)[2], flags=re.M):
                m = re.match(rf"부칙[^\n]*<[^>\n]*,\s*{D}", block)
                if not m or date(*map(int, m.groups())) in seen:
                    continue
                key = date(*map(int, m.groups()))
                seen.add(key)
                proviso = re.split(r"제2조\s*\(", block.split("\n", 1)[-1])[0].partition("다만")[2]
                for part in re.split(r"시행하고|시행하며|시행한다|\n\s*\d+\\?\.\s", proviso):
                    days = clause_days(part, key)
                    if not days or min(days) <= BASE:
                        continue
                    whole = [(j, None, None) for j in re.findall(r"(?<!부칙 )(제\d+조(?:의\d+)?)(?!\d|의\d|제\d|부터)", part)]
                    for jo, hang, ho in whole:   # 조 전체가 나중 시행인데 본문이 예정본과 같음
                        body = cur.get(jo, "")
                        norm_ = lambda t: re.sub(r"\s+|\\", "", t.split("\n", 1)[-1])
                        if f"{key.year}.{key.month}.{key.day}" in body and norm_(body) == norm_(nxt.get(jo, "")):
                            out.append((rel.as_posix(), jo, hang, ho))
                    for jo, hang, ho in later_units(part):
                        body = cur.get(jo, "")
                        if f"{key.year}.{key.month}.{key.day}" not in body:
                            continue
                        a, b = unit_line(body, hang, ho), unit_line(nxt.get(jo, ""), hang, ho)
                        if a and a == b:
                            out.append((rel.as_posix(), jo, hang, ho))
    return out

def cited():
    """요인 전체 + driver-map 후보 전체(의제 대상 포함)가 인용한 (법령, 조)"""
    out = set()
    m = json.loads((ROOT / "curated/screening/factors.merged.json").read_text(encoding="utf-8"))
    for it in m if isinstance(m, list) else m.get("항목") or m.get("items"):
        out |= {(law, jo) for _, law, jo, url in screen.jo_refs(it["법령"], it["조문"]) if url}
    dm = json.loads((ROOT / "curated/screening/driver-map.json").read_text(encoding="utf-8"))["후보"]
    class Every:
        def get(self, k): return sorted({s for c in dm for s in c["시설"]}) if k == "공사.시설" else []
        def is_unknown(self, k): return k != "공사.시설"
    for d in screen.driver_candidates(Every()):
        out |= {(x["법령"], x["조"]) for x in [d["조문"], *d["의제조항"], *(y for t in d["의제대상"] for y in t["조문"])] if x["url"]}
    return out

def main():
    bad = defaultdict(list)
    files = {p.relative_to(LAWS): p for p in LAWS.glob("*/*.md")}
    flagged, manual = {}, {}
    for rel, p in files.items():
        text, arts, _ = parse(p)
        eff = meta(text, "시행일자")
        if not eff:
            bad["시행일자 없음"].append(str(rel))
        elif date.fromisoformat(eff) > BASE or meta(text, "상태") == "시행예정":
            bad["laws/ 에 시행 예정 판본"].append(f"{rel} ({eff})")
        for jo, body in arts.items():
            sure, maybe = future(p, body, jo)
            if sure:
                flagged[(rel, jo)] = min(sure)
            elif maybe:
                manual[(rel, jo)] = min(maybe)
    pend = {p.relative_to(PENDING): p for p in PENDING.glob("*/*.md")} if PENDING.exists() else {}
    if not pend:
        bad["laws-pending/ 없음"].append(str(PENDING.name))
    differ = []
    for rel, p in pend.items():
        eff = meta(parse(p)[0], "시행일자")
        if rel not in files:
            continue   # 아직 시행 전인 새 법령
        if eff and date.fromisoformat(eff) <= BASE and meta(parse(p)[0], "상태") != "시행예정":
            bad["laws-pending/ 에 이미 시행된 판본"].append(f"{rel} ({eff})")
        cur, nxt = parse(files[rel])[1], parse(p)[1]
        changed = [j for j in set(cur) | set(nxt) if cur.get(j) != nxt.get(j)]
        if parse(files[rel])[0] == parse(p)[0]:
            bad["현행본과 예정본이 같음"].append(str(rel))
        differ += [(rel, j) for j in changed]

    dates = json.loads((PENDING / "dates.json").read_text(encoding="utf-8")) if pend else {}
    by_article = json.loads((PENDING / "articles.json").read_text(encoding="utf-8")) if (PENDING / "articles.json").exists() else {}
    if pend and not by_article:
        bad["laws-pending/articles.json 없음"].append("조별 시행일")
    for rel, arts_ in by_article.items():   # 조별 날짜는 부칙에서 계산되는 날짜 중 하나여야 함
        calc = {x.isoformat() for a, b in addenda(PENDING / rel).values() for x in a + b}
        tail = parse(PENDING / rel)[2]   # 단서의 '각 호' 목록·적용례에 적힌 날짜까지
        # date()로 만들지 않는다: 원문에 '2007년 6월 31일' 같은 없는 날짜가 있다
        calc |= {f"{y}-{int(m):02d}-{int(d):02d}" for y, m, d in re.findall(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", tail)}
        for block in re.split(r"^(?=부칙)", tail, flags=re.M):
            m = re.match(rf"부칙[^\n]*<[^>\n]*,\s*{D}", block)
            if m:
                calc |= {x.isoformat() for x in clause_days(block, date(*map(int, m.groups())))}
        bad_days = sorted({d for v in arts_.values() for d in v if d not in calc})
        if bad_days:
            bad["조별 날짜가 부칙 계산에 없음"].append(f"{rel} {bad_days}")
    by_title = {norm(title): path for title, path in ((meta(parse(p)[0], "제목"), p) for p in files.values()) if title}
    refs, pref = cited(), []
    for law, jo in sorted(refs):
        a = screen.article(law, jo)
        p = by_title.get(norm(law))
        if not a or not p or jo not in parse(p)[1]:
            bad["인용 조가 laws/ 에 없음"].append(f"{law} {jo}")
            continue
        rel = p.relative_to(LAWS)
        if (rel, jo) in flagged:
            bad["인용 조 본문에 미시행 개정"].append(f"{law} {jo} ({flagged[(rel, jo)]})")
        local = parse(p)[1][jo].split("\n", 1)[1] if "\n" in parse(p)[1][jo] else ""
        squash = lambda t: re.sub(r"\s+", "", t)
        if squash(local) != squash(a["본문"]) and not squash(local).startswith(squash(a["본문"])):
            bad["팝업 기본 본문이 laws/ 와 다름"].append(f"{law} {jo}")
        if "시행 예정 판본" in a.get("경고", ""):
            bad["팝업에 '시행 예정 판본' 경고"].append(f"{law} {jo}")
        # 개정예정 필드: 예정본의 같은 조가 (개정 표시 빼고) 다를 때만, 본문은 예정본, 시행일은 기준일 뒤
        strip = lambda t: squash(re.sub(r"<[^<>]*\d{4}\.[^<>]*>|\[[^\[\]]*\d{4}\.[^\[\]]*\]", "", t.split("\n", 1)[-1] if "\n" in t else ""))
        nxt = parse(pend[rel])[1].get(jo) if rel in pend else None
        want = nxt is not None and strip(nxt) != strip(parse(p)[1][jo])
        got = a.get("개정예정")
        if want:
            pref.append((law, jo))
        if want and not got:
            bad["개정 예정인데 안내 없음"].append(f"{law} {jo}")
        elif got and not want:
            bad["바뀌지 않는데 개정 예정 표시"].append(f"{law} {jo}")
        elif got:
            if squash(got["본문"]) != squash(nxt.split("\n", 1)[1]):
                bad["개정 예정 본문이 예정본과 다름"].append(f"{law} {jo}")
            # 조별 날짜(articles.json)의 기준일 뒤 첫 날짜, 없으면 파일 날짜(dates.json)
            days = by_article.get(rel.as_posix(), {}).get(jo) or dates.get(rel.as_posix(), [])
            expect = min((d for d in days if date.fromisoformat(d) > BASE), default=None)
            if got.get("시행일") != expect:
                bad["개정 예정 시행일이 조별 날짜와 다름"].append(f"{law} {jo} 팝업 {got.get('시행일')} 기대 {expect}")

    for rel, jo, hang, ho in preapplied_units(files):
        if (rel, jo, ho) not in CHECKED:
            bad["나중 시행 항·호가 laws/ 에 있음(원문 확인)"].append(f"{rel} {jo}" + (f" 제{hang}항" if hang else "") + (f" 제{ho}호" if ho else ""))
    early_by_one = []   # 개정 예정 시행일이 부칙 계산('공포 후 N이 경과한 날')보다 하루 이름
    for rel, days in dates.items():
        calc = {x for a, b in addenda(PENDING / rel).values() for x in a + b}
        early_by_one += [f"{rel} {d} → {date.fromisoformat(d) + timedelta(1)}" for d in days
                         if date.fromisoformat(d) not in calc and date.fromisoformat(d) + timedelta(1) in calc]
    if early_by_one:
        bad["개정 예정 시행일이 하루 이름"] += early_by_one
    for (rel, jo), day in sorted(flagged.items()):
        bad["laws/ 조 본문에 미시행 개정(전체)"].append(f"{rel} {jo} ({day})")
    n = sum(map(len, bad.values()))
    print(f"기준일 {BASE}: laws/ {len(files)}파일, laws-pending/ {len(pend)}파일, 인용 조 {len(refs)}, 인용 중 개정 예정 {len(pref)}, 수동 확인 {len(manual)}, 문제 {n}")
    for k, v in bad.items():
        print(f"- {k}: {len(v)}" + "".join(f"\n    {x}" for x in v[:12]) + ("\n    …" if len(v) > 12 else ""))
    for (rel, jo), day in sorted(manual.items())[:40]:
        print(f"  수동 확인(부칙 단서) {rel} {jo} {day}")
    if "--sample" in sys.argv:
        rnd = random.Random(13)
        both = sorted(set(pref))
        rest = sorted(refs - set(both))
        print("\n표본(lifelaw 현행 대조):")
        for law, jo in rnd.sample(both, min(12, len(both))) + rnd.sample(rest, min(12, len(rest))):
            print(f"  {law} {jo}")
    sys.exit(1 if n else 0)

main()
