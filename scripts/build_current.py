#!/usr/bin/env python3
"""legalize-kr 이력에서 기준일 현행본(laws/)과 시행 예정본(laws-pending/)을 나눠 만든다.

legalize-kr 최신 파일은 '공포된' 최신 판본이라 시행 전 개정이 섞여 있다. 그래서
  1. 미시행 부분이 처음 생기는 개정의 직전 판본에서 출발해
  2. 뒤의 개정을 순서대로, 시행일이 기준일 이전인 조·항·호·목만 반영한다.
시행일은 판본의 시행일자(본 시행일)이고, 부칙 단서가 따로 정한 조·항·호·목은 그 날짜를 쓴다.
"공포 후 N개월이 경과한 날"은 기간 만료 다음 날이다.
laws-pending/ 는 최신 판본(머리말 시행일자 = 첫 미시행일). dates.json 은 파일별, articles.json 은 조별 미시행일.
어느 원본으로 만들었는지는 data/sync-meta.json 에 남긴다.

사용: python -X utf8 scripts/build_current.py [--src .cache/legalize-kr] [--ref origin/main] [--date YYYY-MM-DD] [--check]
      --check: 쓰지 않고 지금 파일과 다른 것만 알린다.
한계: 별표·별지의 분리 시행, "전단·후단·단서" 단위 분리는 반영하지 않는다(해당 항·호 전체를 그 날짜로 봄).
표준 라이브러리와 git 만.
"""
import argparse
import calendar
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAWS, PENDING = ROOT / "laws", ROOT / "laws-pending"


# ---------- git ----------
def git(src, *args, inp=None):
    r = subprocess.run(["git", "-C", str(src), "-c", "core.quotepath=false", *args], input=inp, capture_output=True)
    if r.returncode:
        sys.exit("git 실패: %s\n%s" % (" ".join(args), r.stderr.decode("utf-8", "replace")))
    return r.stdout


def blobs(src, oids):
    """{oid: 본문}. 부분 복제면 없는 것을 한꺼번에 받는다."""
    oids = sorted(set(oids))
    if not oids:
        return {}
    promisor = subprocess.run(["git", "-C", str(src), "config", "--get", "remote.origin.promisor"], capture_output=True)
    if promisor.stdout.strip() == b"true":
        missing = []
        info = git(src, "cat-file", "--batch-check", "--batch-all-objects").decode()
        have = {line.split()[0] for line in info.splitlines()}
        missing = [o for o in oids if o not in have]
        for i in range(0, len(missing), 2000):
            git(src, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "origin", "--no-tags", "--no-write-fetch-head",
                "--recurse-submodules=no", "--filter=blob:none", "--stdin",
                inp=("\n".join(missing[i:i + 2000]) + "\n").encode())
    raw = git(src, "cat-file", "--batch", inp=("\n".join(oids) + "\n").encode())
    out, pos = {}, 0
    for o in oids:
        end = raw.index(b"\n", pos)
        size = int(raw[pos:end].split()[2])
        out[o] = raw[end + 1:end + 1 + size].decode("utf-8").replace("\r\n", "\n")
        pos = end + 2 + size
    return out


def history(src, ref, paths):
    """{경로: [oid, …]} 오래된 것부터"""
    hist = {p: [] for p in paths}
    for line in git(src, "log", "--raw", "--no-abbrev", "--no-renames", "--format=%H", ref, "--", "kr").decode("utf-8").split("\n"):
        if line.startswith(":"):
            meta_, path = line.split("\t", 1)
            oid = meta_.split()[3]
            if path in hist and set(oid) != {"0"}:
                hist[path].append(oid)
    return {p: v[::-1] for p, v in hist.items()}


# ---------- 머리말·부칙 ----------
def meta(text, key):
    m = re.search(r"^%s:\s*'?([^'\n]*)'?" % key, text.split("\n---\n")[0], re.M)
    return m.group(1).strip() if m else ""


def number(s):
    return re.sub(r"\D", "", s).lstrip("0")


def after(pub, years=0, months=0, days=0):
    """'공포 후 …이 경과한 날' = 기간 만료 다음 날"""
    if days and not (years or months):
        return pub + timedelta(days + 1)
    total = pub.year * 12 + pub.month - 1 + years * 12 + months
    y, m = divmod(total, 12)
    last = calendar.monthrange(y, m + 1)[1]
    end = date(y, m + 1, min(pub.day, last)) + timedelta(days)
    return end + timedelta(1)


WHEN = re.compile(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일|공포\s?후\s*(?:(\d+)년)?\s*(?:(\d+)개월)?\s*(?:(\d+)일)?이?\s*경과한\s*날|(공포한 날)")


def when(m, pub):
    y, mo, d, ay, am, ad, now = m.groups()
    if y:
        return date(int(y), int(mo), int(d))
    if now:
        return pub
    return after(pub, int(ay or 0), int(am or 0), int(ad or 0)) if (ay or am or ad) else None


def addenda(text):
    """[(머리줄에 괄호(타법) 여부, 공포번호, 공포일, 시행일 조문 전체)]"""
    cut = re.search(r"^## 부칙", text, re.M)
    out = []
    if not cut:
        return out
    for block in re.split(r"^(?=부칙)", text[cut.start():], flags=re.M):
        m = re.match(r"부칙\s*(\(.*?\))?\s*<[^>\n]*?(\d+)호\s*,\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?>(.*)", block, re.S)
        if not m:
            continue
        other, no, y, mo, d, body = m.groups()
        first = re.split(r"\n\s*제2조\s*(?:\(|부터|생략)", body)[0]
        out.append((bool(other), number(no), date(int(y), int(mo), int(d)), first))
    return out


def clauses(first):
    """시행일 조문 → (본 문장, [(대상 문구, 날짜 match)])  — 단서와 '각 호' 목록"""
    main, _, proviso = first.partition("다만")
    rows, lists = [], []
    if "각 호" in first:                    # "다음 각 호의 구분에 따른 날" 목록
        item = re.compile(r"^\s*\d+\\?\.\s")
        lines = first.split("\n")
        lists = [(line, m) for line in lines if item.match(line) for m in [WHEN.search(line)] if m]
        if lists:
            intro = "\n".join(x for x in lines if not item.match(x))
            if not any(TOKEN.search(line) for line, _ in lists):      # 대상은 앞 문장, 날짜는 목록(가장 이른 날)
                lists = [(intro.rpartition("다음 각 호")[0].rpartition("시행하고, ")[2], lists[0][1])]
            proviso = intro.partition("다만")[2]
    last = 0
    for m in WHEN.finditer(proviso):
        rows.append((proviso[last:m.start()], m))
        last = m.end()
    rows += lists
    # 'A의 개정규정(… 경우에 한정한다)은 …부터': 일부 경우만 늦추는 것이라 조문은 본 시행일대로 둔다
    rows = [(seg, m) for seg, m in rows if "경우에 한정" not in seg]
    return main, rows


# ---------- 대상 문구 → 조·항·호·목 ----------
TOKEN = re.compile(r"제(\d+)조(?:의(\d+))?|제(\d+)항|제(\d+)호(?:의(\d+))?|(?:(?<=호)|(?<![가-힣]))([가나다라마바사아자차카타파하])목|"
                   r"(각 목 외의 부분)|(각 호 외의 부분)|(부터)|(까지)")
MOK = "가나다라마바사아자차카타파하"


def targets(seg):
    """대상 문구 → [[조,항,호,목]]. 각 칸은 None(전부) · (처음, 끝) · "-"(그 아래 단위 제외)"""
    seg = re.sub(r"「[^」]*」|\([^()]*\)|<[^<>]*>", "", seg)
    seg = re.sub(r"(?:및 )?부칙 ?제\d+조(?:의\d+)?(?:제\d+[항호](?:의\d+)?)*", "", seg)
    # 별표·별지·서식 안의 호·목은 본문이 아니다
    seg = re.sub(r"별(?:표|지)\s*(?:제)?\d+(?:호)?(?:의\d+)?(?:서식)?(?:\s*제\d+호)?(?:\([^)]*\))?(?:[가-하]목)?"
                 r"(?:\s*(?:및|,|ㆍ)\s*(?:별지\s*)?제\d+호(?:의\d+)?서식)*", "", seg)
    out, cur, start = [], None, None
    for m in TOKEN.finditer(seg):
        jo, jo2, hang, ho, ho2, mok, not_mok, not_ho, frm, to = m.groups()
        if frm:
            start = cur and (list(cur), max((i for i, v in enumerate(cur) if v is not None), default=None))
            continue
        if to:
            start = None
            continue
        if not_mok or not_ho:
            if cur:
                cur[3 if not_mok else 2] = "-"
            continue
        if jo:
            lv, val = 0, (int(jo), int(jo2 or 0))
        elif hang:
            lv, val = 1, (int(hang), 0)
        elif ho:
            lv, val = 2, (int(ho), int(ho2 or 0))
        else:
            lv, val = 3, (MOK.index(mok), 0)
        if start and start[1] == lv:                      # 범위: 'A부터 B까지'
            lo = start[0][lv]
            cur[lv] = (lo[0], val)
            start = None
            continue
        if cur is None:
            if lv:
                continue
            cur = [(val, val), None, None, None]
            out.append(cur)
            continue
        if cur[lv] is not None or any(v is not None for v in cur[lv + 1:]):
            cur = cur[:lv] + [None] * (4 - lv)
            out.append(cur)
        cur[lv] = (val, val)
    return out


def hit(key, spec):
    """key = (조, 항, 호, 목) 단위가 spec 에 드는가"""
    for i, want in enumerate(spec):
        have = key[i]
        if want is None:
            continue
        if want == "-":
            if have is not None:
                return False
        elif have is None:
            if not (i == 1 and want[0] == (1, 0)):        # 항 번호 없는 조의 '제1항'
                return False
        elif not want[0] <= have <= want[1]:
            return False
    return True


def schedule(text_head, versions):
    """개정(공포번호, 공포일) → [(spec, 날짜)] — 부칙 단서. '법률 제N호 …의 개정규정'은 N 개정에 붙인다."""
    out = {}
    own = {(number(meta(t, "공포번호")), meta(t, "공포일자")) for t in versions}
    for other, no, pub, first in addenda(text_head):
        _, rows = clauses(first)
        for seg, m in rows:
            day = when(m, pub)
            if not day:
                continue
            ref = re.search(r"(?:법률|대통령령|[가-힣]+부령|총리령)\s*제(\d+)호", seg)
            if ref and not other:
                key_no, part = ref.group(1), seg[ref.end():]
                keys = [k for k in own if k[0] == key_no] + [(no, pub.isoformat())]   # 적은 개정의 판본에 실리기도 함
            elif other:
                continue                                   # 타법 부칙의 단서는 그 법의 조를 가리킨다
            else:
                part, keys = seg, [(no, pub.isoformat())]
            spec = targets(part)
            for k in keys:
                out.setdefault(k, []).extend((s, day) for s in spec)
    return out


def main_date(text):
    try:
        return date.fromisoformat(meta(text, "시행일자"))
    except ValueError:
        return date.min


def may_be_pending(text, base):
    """최신 판본에 기준일 뒤 날짜가 있는가(있으면 이력을 본다)"""
    if main_date(text) > base:
        return True
    for _, _, pub, first in addenda(text):
        if any((d := when(m, pub)) and d > base for m in WHEN.finditer(first)):
            return True
    return False


# ---------- 본문을 단위로 ----------
ART = re.compile(r"^#+\s*제(\d+)조(?:의(\d+))?(?![의\d])")
CIRC = "".join(map(chr, [*range(0x2460, 0x2474), *range(0x3251, 0x3260), *range(0x32B1, 0x32C0)]))


def split(text):
    """(머리말, {단위키: 글}, 순서, 부칙). 단위키 = (조|("H",…), 항, 호, 목, 세목)"""
    head, _, rest = text.partition("\n---\n")
    cut = re.search(r"^## 부칙", rest, re.M)
    body, tail = (rest[:cut.start()], rest[cut.start():]) if cut else (rest, "")
    units, order, seen = {}, [], {}
    heads, art, key = {}, None, (("H", "top"), None, None, None, None)

    def put(k, line):
        if k not in units:
            units[k] = ""
            order.append(k)
        units[k] += line

    for line in body.splitlines(True):
        s = line.strip().lstrip("*").replace("\\", "")
        m = ART.match(line)
        if m:
            art = (int(m.group(1)), int(m.group(2) or 0))
            key = (art, None, None, None, None)
        elif line.startswith("#"):
            level = len(line) - len(line.lstrip("#"))
            name = re.sub(r"<.*", "", line.lstrip("# ")).split()
            heads = {k: v for k, v in heads.items() if k < level}
            heads[level] = name[0] if name else ""
            art = None
            key = (("H", *heads.values()), None, None, None, None)
        elif art and s:
            _, hang, ho, mok, _ = key
            if s[0] in CIRC:
                key = (art, (CIRC.index(s[0]) + 1, 0), None, None, None)
            elif n := re.match(r"(\d+)(?:의(\d+))?\.\s", s):
                key = (art, hang, (int(n.group(1)), int(n.group(2) or 0)), None, None)
            elif n := re.match(r"([가나다라마바사아자차카타파하])\.\s", s):
                key = (art, hang, ho, (MOK.index(n.group(1)), 0), None)
            elif n := re.match(r"(\d+)\)\s", s):
                key = (art, hang, ho, mok, int(n.group(1)))
        put(key, line)
    return head, units, order, tail


def norm(s):
    return re.sub(r"\s+", "", s or "")


TAG = re.compile(r" ?<[^<>\n]*>")


def untag(s):
    return TAG.sub("", s)


def merge_words(cur, base, new):
    """같은 단위에 미시행 개정과 시행된 개정이 겹칠 때: 시행된 차이만 낱말 단위로 옮긴다. 겹치면 None."""
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for i, s in enumerate((cur, base, new)):
            p = Path(d) / str(i)
            p.write_text("".join(w + "\n" for w in re.split(r"( |\n)", s)), encoding="utf-8", newline="\n")
            paths.append(str(p))
        r = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True)
    if r.returncode:
        return None
    words = r.stdout.decode("utf-8").split("\n")[:-1]
    out, i = "", 0
    while i < len(words):
        if words[i] == "" and i + 1 < len(words) and words[i + 1] == "":
            out, i = out + "\n", i + 2
        else:
            out, i = out + words[i], i + 1
    return out


def current(versions, base):
    """판본 목록(오래된 것부터) → (현행본 글 | None, 미시행일 목록, 겹침 목록, {조: 미시행일 목록})"""
    top = versions[-1]
    plan = schedule(top, versions)
    parsed = [split(t) for t in versions]

    def key_of(t):
        return number(meta(t, "공포번호")), meta(t, "공포일자")

    def unit_day(j, k):
        t = versions[j]
        days = [d for spec, d in plan.get(key_of(t), []) if not isinstance(k[0][0], str) and hit((k[0], *k[1:4]), spec)]
        return days[-1] if days else main_date(t)

    def changed(j):
        a, b = parsed[j - 1][1], parsed[j][1]
        return [k for k in dict.fromkeys([*parsed[j - 1][2], *parsed[j][2]]) if norm(a.get(k)) != norm(b.get(k))]

    future, first = set(), None
    for j in range(1, len(versions)):
        days = [main_date(versions[j]), *(d for _, d in plan.get(key_of(versions[j]), []))]
        late = {d for d in days if d > base}
        if not late:
            continue
        hits = {unit_day(j, k) for k in changed(j)}
        if any(d > base for d in hits) or main_date(versions[j]) > base:
            future |= late
            first = j if first is None else first
    if first is None:
        return None, [], [], {}

    head, units, order, _ = parsed[first - 1]
    units, order, clash = dict(units), list(order), []
    applied, eff = first - 1, main_date(versions[first - 1])
    for j in range(first, len(versions)):
        a, b, border = parsed[j - 1][1], parsed[j][1], parsed[j][2]
        done = []
        for k in changed(j):
            day = unit_day(j, k)
            if day > base:
                continue
            old, new, now = a.get(k), b.get(k), units.get(k)
            if norm(now) != norm(old) and old is not None and new is not None and now is not None:
                merged = merge_words(now, old, new)
                if merged is None:                     # 개정 표기 <…> 때문에 겹치면 표기를 빼고 다시
                    merged = merge_words(*map(untag, (now, old, new)))
                    if merged is not None:
                        merged = merged.rstrip("\n") + "".join(TAG.findall(now)) + "\n" * (len(now) - len(now.rstrip("\n")))
                if merged is None:
                    clash.append((key_of(versions[j])[0], k))
                    continue
                new = merged
            if now is None and old is not None and new is not None:
                continue                               # 아직 없는(신설 전) 단위를 뒤의 개정이 고친 경우
            done.append(day)
            if new is None:
                if k in units:
                    del units[k]
                    order.remove(k)
                continue
            if k not in units:
                i = border.index(k)
                prev = next((p for p in reversed(border[:i]) if p in units), None)
                order.insert(order.index(prev) + 1 if prev else 0, k)
            units[k] = new
        if main_date(versions[j]) <= base:             # 본문 단위가 안 바뀐 개정(별표 등)도 판본 정보는 옮긴다
            done.append(main_date(versions[j]))
        if done:
            applied, eff = j, max(eff, *done)
    # 아직 없는 조만 거느린 새 장·절 제목은 뺀다
    base_keys = set(parsed[first - 1][1])
    for i in range(len(order) - 1, -1, -1):
        k = order[i]
        if isinstance(k[0][0], str) and k not in base_keys and (i + 1 == len(order) or isinstance(order[i + 1][0][0], str)):
            del units[k]
            order.remove(k)
    head = parsed[applied][0]
    head = re.sub(r"(?m)^(시행일자:\s*'?)[0-9-]+", lambda m: m.group(1) + eff.isoformat(), head)
    head = re.sub(r"(?m)^상태:.*$", "상태: 시행", head)
    body = "".join(units[k] if units[k].endswith("\n") else units[k] + "\n" for k in order)
    text = head + "\n---\n" + body.rstrip("\n") + "\n\n" + parsed[-1][3]
    if norm("".join(split(text)[1].values())) == norm("".join(parsed[-1][1].values())):
        # 본문이 같으면 예정본을 두지 않는다. 별표만 바꾸는 미시행 개정이면 머리말은 시행 중인 판본 것을 쓴다.
        return text if main_date(top) > base else None, [], clash, {}
    arts = {}
    for j in range(first, len(versions)):
        for k in changed(j):
            if not isinstance(k[0][0], str) and (day := unit_day(j, k)) > base:
                jo = "제%d조" % k[0][0] + ("의%d" % k[0][1] if k[0][1] else "")
                arts.setdefault(jo, set()).add(day.isoformat())
    return text, sorted(d.isoformat() for d in future), clash, {j: sorted(v) for j, v in arts.items()}


def pending_text(top, days):
    head, sep, body = top.partition("\n---\n")
    head = re.sub(r"(?m)^(시행일자:\s*'?)[0-9-]+", lambda m: m.group(1) + days[0], head)
    head, n = re.subn(r"(?m)^상태:.*$", "상태: 시행예정", head)
    return (head if n else head + "\n상태: 시행예정") + sep + body


def write(path, text, check, changed):
    old = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
    if old == text:
        return
    changed.append(path.relative_to(ROOT).as_posix())
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=str(ROOT / ".cache" / "legalize-kr"))
    ap.add_argument("--ref", default="origin/main", help="읽을 커밋(기본: 마지막으로 받은 원격 최신본)")
    ap.add_argument("--date", type=date.fromisoformat, default=date.today())
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    names = [line.split("\t")[1].strip() for line in
             (ROOT / "data" / "law-list.tsv").read_text(encoding="utf-8").splitlines() if "\t" in line]
    if git(a.src, "rev-parse", "--is-shallow-repository").strip() == b"true":
        sys.exit("이력이 필요하다: git -C %s fetch --unshallow --filter=blob:none origin" % a.src)
    tree = {}
    for line in git(a.src, "ls-tree", "-r", a.ref, "--", "kr").decode("utf-8").splitlines():
        info, path = line.split("\t", 1)
        parts = path.split("/")
        if len(parts) == 3 and parts[1] in set(names) and path.endswith(".md"):
            tree[path] = info.split()[2]
    missing = sorted(set(names) - {p.split("/")[1] for p in tree})
    tops = blobs(a.src, tree.values())
    # 옛 법령을 폐지하려고 낸 규칙(조가 없거나 제0조뿐)은 뺀다. 현행 파일과 제목이 같아 조문 조회를 가린다.
    tree = {p: o for p, o in tree.items() if re.search(r"(?m)^#+ 제[1-9]\d*조", tops[o].split("\n## 부칙")[0])}
    maybe = [p for p, o in tree.items() if may_be_pending(tops[o], a.date)]
    hist = history(a.src, a.ref, maybe)
    for p in maybe:       # 최근 판본만 본다
        hist[p] = hist[p][-30:]
    allb = blobs(a.src, [o for v in hist.values() for o in v])

    changed, dates, clashes, by_art = [], {}, [], {}
    for path, oid in sorted(tree.items()):
        rel = path[3:]
        top, cur, days = tops[oid], None, []
        if path in hist:
            cur, days, clash, arts = current([allb[o] for o in hist[path]], a.date)
            clashes += [(rel, *c) for c in clash]
        write(LAWS / rel, cur or top, a.check, changed)
        if days:
            dates[rel] = days
            by_art[rel] = arts
            write(PENDING / rel, pending_text(top, days), a.check, changed)
    for folder in (LAWS, PENDING):         # 목록·원본에서 사라진 파일 정리
        for f in folder.glob("*/*.md"):
            rel = f.relative_to(folder).as_posix()
            gone = "kr/" + rel not in tree and rel.split("/")[0] not in missing if folder == LAWS else rel not in dates
            if gone or (folder == LAWS and rel.split("/")[0] not in names):
                changed.append(f.relative_to(ROOT).as_posix())
                if not a.check:
                    f.unlink()
                    if not any(f.parent.iterdir()):
                        shutil.rmtree(f.parent)
    write(PENDING / "dates.json", json.dumps(dates, ensure_ascii=False, indent=1) + "\n", a.check, changed)

    write(PENDING / "articles.json", json.dumps(by_art, ensure_ascii=False, indent=1) + "\n", a.check, changed)
    if not a.check:
        commit, committed = git(a.src, "log", "-1", "--format=%H %cI", a.ref).decode().split()
        info = {"원본": "https://github.com/legalize-kr/legalize-kr", "원본커밋": commit, "원본커밋일시": committed,
                "기준일": a.date.isoformat(), "동기화일시": datetime.now().astimezone().isoformat(timespec="seconds"),
                "법령": len(names) - len(missing), "파일": len(tree), "예정본": len(dates)}
        (ROOT / "data" / "sync-meta.json").write_text(json.dumps(info, ensure_ascii=False, indent=1) + "\n",
                                                      encoding="utf-8", newline="\n")

    print("기준일 %s: 파일 %d, 예정본 %d, %s %d" % (a.date, len(tree), len(dates), "다름" if a.check else "씀", len(changed)))
    for c in changed:
        print("  " + c)
    for rel, no, k in clashes:
        print("  [겹침: 현행 문안 유지, 원문 확인] %s 제%d호 개정 %s" % (rel, int(no), k))
    for n in missing:
        print("  [누락] legalize-kr 에 없음: " + n)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
