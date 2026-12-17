#!/usr/bin/env python3
"""엔진 출력(CONTRACT 2절)을 tests/scenarios/*.json 의 expected 와 비교해 채점한다.

채점 규칙은 tests/scenarios/README.md 와 같다.
  - 영향평가 판정 '대상'/'비대상': 판정이 같아야 하고(근거 별표 호·목이 해석되면 그것도 같아야 함)
  - 영향평가 판정 '확인 필요': 엔진도 '확인 필요' (단정은 오답)
  - 의제 '포함': 모조항 아래 해당 호가 나와야 함. '의제_아님'은 의제로 나오면 오답.
  - 별도_인허가: 키워드가 별도_인허가/영향평가/확인_필요 어디에든 있어야 함. '확인 필요' 등급 항목을
    엔진이 '필요'로 단정하면 경고(WARN).
  - 주된_인허가: 근거키 중 하나가 엔진 주된_인허가 근거에 있어야 함.

사용
  python tests/score.py --outputs <엔진 출력 디렉토리>        # <디렉토리>/S01.json ...
  python tests/score.py --engine "python scripts/lawcheck.py {card}"   # {card}를 카드 경로로 치환, stdout이 JSON
  python tests/score.py --selftest                           # 정답으로 만든 출력이 만점인지, 훼손하면 틀리는지
옵션: --only S03,S05  --json  -v
표준 라이브러리만 사용한다. 종료 코드: 실패(FAIL)가 있으면 1.
"""
import argparse
import copy
import glob
import json
import re
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[0]))
from common import norm  # noqa: E402

HERE = Path(__file__).resolve().parent
SC = HERE / "scenarios"


def load_expected():
    out = {}
    for f in sorted(glob.glob(str(SC / "S*.json"))):
        d = json.loads(Path(f).read_text(encoding="utf8"))
        out[d["id"]] = d["expected"]
    return out


# ---- 별표 노드 해석 -------------------------------------------------
def parse_expected_node(text):
    """'환경영향평가법 시행령 별표3 제4호나목3)' -> ('3', '4', '나', '3') (없는 단계는 None)"""
    m = re.search(r"별표\s*(\d+)\s*제(\d+)호(?:([가-힣])목)?(?:(\d+)\))?", text or "")
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3), m.group(4)


def parse_actual_node(text):
    """'env-eia-b3:4./나./1)' 또는 '별표3 제4호나목1)' 계열을 같은 형식으로."""
    t = text or ""
    n = parse_expected_node(t)
    if n:
        return n
    m = re.search(r"b(\d+)\s*[:：]\s*(.+)", t)
    if not m:
        return None
    parts = [p.strip() for p in re.split(r"[/／]", m.group(2)) if p.strip()]
    ho = mok = num = None
    for p in parts:
        mm = re.match(r"^(\d+)\.?$", p)
        if mm and ho is None:
            ho = mm.group(1)
            continue
        mm = re.match(r"^([가-힣])\.?$", p)
        if mm and mok is None:
            mok = mm.group(1)
            continue
        mm = re.match(r"^(\d+)\)$", p)
        if mm and num is None:
            num = mm.group(1)
    return m.group(1), ho, mok, num


def node_match(exp, act):
    """호·목(·번호)가 둘 다 있는 단계까지 비교. 반환: True/False/None(비교 불가)"""
    if not exp or not act:
        return None
    if exp[0] != act[0]:
        return False
    for e, a in zip(exp[1:], act[1:]):
        if e is None or a is None:
            continue
        if e != a:
            return False
    return True


# ---- 채점 ----------------------------------------------------------
class R:
    def __init__(self):
        self.rows = []

    def add(self, item, status, msg=""):
        self.rows.append({"항목": item, "결과": status, "설명": msg})


def get(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def parse_law_art(text):
    """'법령명 제N조제M항 ...' -> (법령명, {제N조,...}) 괄호 이전 부분만"""
    head = re.split(r"\s*\(", text, maxsplit=1)[0]
    m = re.search(r"제\d+조", head)
    if not m:
        return None, set()
    law = head[:m.start()].strip()
    return law, set(re.findall(r"제\d+조(?:의\d+)?", head)) | set(
        re.findall(r"제\d+조(?:의\d+)?", re.sub(r"^.*?\(", "", text)[:0]))


def parse_gije_parent(text):
    """expected 의제.근거조문 -> (법령, {조})  예: '어촌ㆍ어항법 제34조(제8조 준용...) 및 제8조'"""
    m = re.search(r"제\d+조", text)
    if not m:
        return None, set()
    law = text[:m.start()].strip()
    return law, set(re.findall(r"제\d+조(?:의\d+)?", text))


def parse_ho(text):
    head = re.split(r"\s*\(", text, maxsplit=1)[0]
    return [int(x) for x in re.findall(r"제(\d+)호", head)]


def score_scenario(sid, exp, out, verbose=False):
    r = R()
    # 주된 인허가
    keys = exp["주된_인허가"].get("근거키", [])
    acts = out.get("주된_인허가") or []
    blob = " ".join(norm(a.get("근거", "")) for a in acts)
    if keys:
        ok = any(norm(k) in blob for k in keys)
        r.add("주된_인허가", "PASS" if ok else "FAIL",
              f"기대 {keys} / 엔진 {[a.get('근거') for a in acts]}")

    # 의제
    g = exp["의제"]
    plaw, parts = parse_gije_parent(g["근거조문"])
    eng_gije = [e for e in (out.get("의제") or [])
                if norm(plaw) in norm(e.get("모조항", "")) and any(p in e.get("모조항", "") for p in parts)]
    eng_ho = {}
    for e in eng_gije:
        for h in e.get("호", []):
            eng_ho[str(h.get("호"))] = (h, e)
    for it in g.get("포함", []):
        hos = parse_ho(it["근거"])
        label = f"의제 {it['근거'].split(' (')[0]} {it['인허가'][:20]}"
        if not hos:
            r.add(label, "SKIP", "호 번호 없음(문서화용 항목)")
            continue
        miss = [h for h in hos if str(h) not in eng_ho]
        if not eng_gije:
            r.add(label, "FAIL", f"모조항 {plaw} {sorted(parts)} 의제 없음")
        elif miss:
            r.add(label, "FAIL", f"호 누락 {miss}")
        else:
            need = it.get("비고_필수키워드")
            if need:
                note = " ".join(str(e.get("비고", "")) for _, e in (eng_ho[str(h)] for h in hos))
                if not all(k in note for k in need):
                    r.add(label, "FAIL", f"일부 호만 의제인데 비고에 {need} 범위가 없음")
                    continue
            r.add(label, "PASS")
    for it in g.get("의제_아님", []):
        parent = it.get("피의제", "")
        bad = []
        for e in eng_gije:
            for h in e.get("호", []):
                if norm(parent) in norm(h.get("피의제", "")):
                    bad.append(h.get("호"))
        r.add(f"의제_아님 {it['인허가'][:24]}", "FAIL" if bad else "PASS",
              f"의제 호 {bad}로 잘못 분류" if bad else "")

    # 별도 인허가
    sep = out.get("별도_인허가") or []
    etc = get(out, "영향평가", "기타") or []
    need = out.get("확인_필요") or []
    ev = get(out, "영향평가") or {}
    pool = [json.dumps(x, ensure_ascii=False) for x in sep + etc + need]
    for key in ("환경영향평가", "소규모환경영향평가", "재해영향평가"):
        if isinstance(ev.get(key), dict):
            pool.append(key + " " + json.dumps(ev[key], ensure_ascii=False))
    for it in exp.get("별도_인허가", []):
        kws = it.get("키워드_any", [])
        label = f"별도 {it['인허가'][:24]}"
        hit = [p for p in pool if any(k in p for k in kws)]
        if not hit:
            r.add(label, "FAIL", f"{kws} 가 별도/기타/확인_필요/영향평가 어디에도 없음")
            continue
        unsure = "확인 필요" in str(it.get("확인등급", ""))
        if unsure:
            # 엔진이 '필요'로 단정한 별도 항목이 있는지
            asserted = [x for x in sep if any(k in json.dumps(x, ensure_ascii=False) for k in kws)
                        and x.get("판정") == "필요"]
            soft = [x for x in sep + etc if any(k in json.dumps(x, ensure_ascii=False) for k in kws)
                    and x.get("판정") == "확인 필요"]
            if asserted and not soft:
                r.add(label, "WARN", "정답은 '확인 필요'인데 엔진이 '필요'로 단정")
                continue
        r.add(label, "PASS")

    # 영향평가
    for key in ("환경영향평가", "소규모환경영향평가", "재해영향평가"):
        e = get(exp, "영향평가", key)
        if not e:
            continue
        a = ev.get(key)
        label = f"영향평가 {key}"
        if not isinstance(a, dict):
            r.add(label, "FAIL", "엔진 출력에 없음")
            continue
        want, got = e["판정"], a.get("판정")
        if want == "확인 필요":
            if got == "확인 필요":
                r.add(label, "PASS")
            elif got in ("대상", "비대상"):
                r.add(label, "FAIL", f"단정 오답: 정답 '확인 필요', 엔진 '{got}'")
            else:
                r.add(label, "FAIL", f"엔진 판정 해석 불가 '{got}'")
            continue
        if got != want:
            r.add(label, "FAIL", f"정답 '{want}', 엔진 '{got}'")
            continue
        nm = node_match(parse_expected_node(e.get("근거", "")), parse_actual_node(a.get("근거", "")))
        if nm is False:
            r.add(label, "FAIL", f"판정은 맞으나 근거 별표 호·목 불일치: 정답 '{e.get('근거')}' / 엔진 '{a.get('근거')}'")
        elif nm is None:
            r.add(label, "PASS", "판정 일치(근거 별표 노드 비교 불가: 법 조문 근거 등)")
        else:
            r.add(label, "PASS")
        if not a.get("근거"):
            r.rows[-1]["결과"] = "FAIL"
            r.rows[-1]["설명"] = "근거 없음(CONTRACT 3.3 위반)"
    return r.rows


def selftest():
    exp = load_expected()
    fails = 0
    for sid, e in exp.items():
        out = build_ideal(e)
        rows = score_scenario(sid, e, out)
        bad = [x for x in rows if x["결과"] in ("FAIL", "WARN")]
        if bad:
            fails += 1
            print(f"[selftest] {sid} 이상적 출력인데 감점: {bad}")
        # 훼손: 확정 판정 뒤집기
        out2 = copy.deepcopy(out)
        flipped = False
        for k, v in out2["영향평가"].items():
            if isinstance(v, dict) and v.get("판정") in ("대상", "비대상"):
                v["판정"] = "비대상" if v["판정"] == "대상" else "대상"
                flipped = True
                break
        if flipped:
            rows2 = score_scenario(sid, e, out2)
            if not any(x["결과"] == "FAIL" for x in rows2):
                fails += 1
                print(f"[selftest] {sid} 판정을 뒤집었는데 FAIL이 없음")
        # 훼손: 확인 필요를 단정으로
        out3 = copy.deepcopy(out)
        for k, v in out3["영향평가"].items():
            if isinstance(v, dict) and v.get("판정") == "확인 필요":
                v["판정"] = "비대상"
                rows3 = score_scenario(sid, e, out3)
                if not any(x["결과"] == "FAIL" and "단정" in x["설명"] for x in rows3):
                    fails += 1
                    print(f"[selftest] {sid} '확인 필요'를 단정했는데 FAIL이 없음")
                break
        # 훼손: 의제 호 제거
        out4 = copy.deepcopy(out)
        if out4["의제"] and out4["의제"][0]["호"]:
            out4["의제"][0]["호"].pop(0)
            rows4 = score_scenario(sid, e, out4)
            if e["의제"].get("포함") and not any(x["결과"] == "FAIL" for x in rows4):
                fails += 1
                print(f"[selftest] {sid} 의제 호를 지웠는데 FAIL이 없음")
    print("selftest", "통과" if not fails else f"실패 {fails}건")
    return 1 if fails else 0


def build_ideal(e):
    """정답에서 거꾸로 만든 이상적 엔진 출력(채점기 자체 시험용)."""
    plaw, parts = parse_gije_parent(e["의제"]["근거조문"])
    art = sorted(parts)[0]
    호 = []
    for it in e["의제"].get("포함", []):
        for h in parse_ho(it["근거"]):
            note = " ".join(it.get("비고_필수키워드", []))
            호.append({"호": h, "피의제": it["근거"], "인허가": it["인허가"], "_note": note})
    notes = " ".join(h.pop("_note") for h in 호)
    out = {
        "card_id": "x",
        "주된_인허가": [{"명칭": e["주된_인허가"]["명칭"], "근거": e["주된_인허가"]["근거키"][0]}],
        "의제": [{"모조항": f"{plaw} {art}", "호": 호, "시점": "", "비고": notes}],
        "별도_인허가": [], "영향평가": {}, "확인_필요": [],
    }
    for it in e.get("별도_인허가", []):
        out["별도_인허가"].append({"인허가": it["인허가"] + " " + " ".join(it.get("키워드_any", [])),
                              "근거": it.get("근거", ""), "사유": "", "판정": "확인 필요" if "확인 필요" in str(it.get("확인등급", "")) else "필요"})
    for k, v in e["영향평가"].items():
        node = parse_expected_node(v.get("근거", ""))
        if node:
            근거 = f"env-b{node[0]}:{node[1]}./{node[2] or ''}/{(node[3] + ')') if node[3] else ''}"
        else:
            근거 = v.get("근거", "법 조문")
        out["영향평가"][k] = {"판정": v["판정"], "근거": 근거, "비교": v.get("비교", ""), "원문": "", "비고확인": [], "사유": v.get("사유", "")}
    out["영향평가"]["기타"] = []
    return out


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--outputs")
    ap.add_argument("--engine")
    ap.add_argument("--only")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(selftest())
    exp = load_expected()
    only = set(a.only.split(",")) if a.only else None
    results = {}
    for sid, e in exp.items():
        if only and sid not in only:
            continue
        if a.outputs:
            f = Path(a.outputs) / f"{sid}.json"
            if not f.is_file():
                results[sid] = [{"항목": "엔진 출력", "결과": "FAIL", "설명": f"{f} 없음"}]
                continue
            out = json.loads(f.read_text(encoding="utf8"))
        elif a.engine:
            cmd = a.engine.replace("{card}", str(SC / "cards" / f"{sid}.json"))
            p = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf8")
            try:
                out = json.loads(p.stdout)
            except Exception:
                results[sid] = [{"항목": "엔진 실행", "결과": "FAIL", "설명": (p.stderr or p.stdout)[:200]}]
                continue
        else:
            ap.error("--outputs, --engine, --selftest 중 하나가 필요하다")
        results[sid] = score_scenario(sid, e, out)
    tot = {"PASS": 0, "FAIL": 0, "WARN": 0, "SKIP": 0}
    for rows in results.values():
        for x in rows:
            tot[x["결과"]] += 1
    if a.json:
        print(json.dumps({"합계": tot, "시나리오": results}, ensure_ascii=False, indent=1))
    else:
        for sid, rows in results.items():
            c = {k: sum(1 for x in rows if x["결과"] == k) for k in tot}
            print(f"\n## {sid}  PASS {c['PASS']} / FAIL {c['FAIL']} / WARN {c['WARN']} / SKIP {c['SKIP']}")
            for x in rows:
                if x["결과"] != "PASS" or a.v:
                    print(f"- [{x['결과']}] {x['항목']}: {x['설명']}")
        print(f"\n합계 PASS {tot['PASS']} / FAIL {tot['FAIL']} / WARN {tot['WARN']} / SKIP {tot['SKIP']}")
    sys.exit(1 if tot["FAIL"] else 0)


if __name__ == "__main__":
    main()
