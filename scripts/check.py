#!/usr/bin/env python3
"""한 번에 실행: 사업 입력 카드(주소 포함) → 입지 자동조회(+행위제한) → 스크리닝 결과.

사용:
  python -X utf8 scripts/check.py 내카드.json                 # 결과를 내카드.결과.md 로 저장
  python -X utf8 scripts/check.py 내카드.json --out 폴더      # 저장 폴더 지정
  python -X utf8 scripts/check.py 내카드.json --no-lookup     # 주소 조회 없이(입지는 모름 → 검토 필요)
  python -X utf8 scripts/check.py 내카드.json --no-restrictions   # 행위제한(호출 많음) 생략
  python -X utf8 scripts/check.py 내카드.json --format both   # md + json (html 도 가능: --format html)
빈 카드: curated/screening/card-template.json 을 복사해 채운다.

동작: ① 카드 점검(빠진 필수 칸 안내) ② scripts/landuse_lookup.py 를 별도 프로세스로 호출(임시 폴더에만 조회 결과를 쓰고 끝나면 지움)
      ③ scripts/screen.py 로 스크리닝 ④ 결과 저장.
인증키는 저장소 루트 .env 를 landuse_lookup.py 가 읽는다. 이 스크립트는 .env 를 열지 않고 키 값을 출력·기록하지 않는다.
주의: 결과 파일에는 주소·조회 응답(지역지구·행위제한)이 들어간다. 실제 개인 주소의 결과는 저장소 안에 두거나 커밋하지 말 것.
표준 라이브러리만 사용.
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import screen  # noqa: E402  (같은 폴더)

LOOKUP = HERE / "landuse_lookup.py"
REQUIRED = [("공사.구분", "공사 구분(토목/건축/둘 다)"), ("공사.시설", "시설"), ("시행자.구분", "시행자")]


def has(v):
    return bool(screen.as_list(v))


def check_card(card):
    """빠진 칸 안내(중단하지 않음: 비우면 모름으로 처리됨)"""
    ans = card.get("답") if isinstance(card.get("답"), dict) else card
    warn = []
    if not str(card.get("기본.사업지주소", "")).strip():
        warn.append("주소 없음 — 입지 조회 생략, 입지 관련 법령은 추가 확인 항목으로 분류")
    for k, label in REQUIRED:
        if not has(ans.get(k)) and not has(card.get(k)):
            warn.append(f"{label} 미입력 — 모름 처리")
    return warn


def run_lookup(card, restrictions, script):
    """landuse_lookup.py 를 subprocess 로 호출. 조회 결과 카드는 임시 폴더에만 두고 읽은 뒤 지운다."""
    with tempfile.TemporaryDirectory(prefix="lawcheck-") as td:
        cin, cout = Path(td) / "card.json", Path(td) / "card.out.json"
        cin.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
        cmd = [sys.executable, "-X", "utf8", str(script), "--card", str(cin), "--out", str(cout)]
        if restrictions:
            cmd.append("--with-restrictions")
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        except (OSError, subprocess.TimeoutExpired) as e:
            return None, f"landuse_lookup 실행 실패({type(e).__name__})"
        if p.returncode != 0 or not cout.exists():
            return None, f"landuse_lookup 종료코드 {p.returncode}"
        try:
            return json.loads(cout.read_text(encoding="utf-8")), ""
        except ValueError:
            return None, "landuse_lookup 출력을 읽지 못함"


def is_simple(card):
    """간단 입력(주소·무엇·예산 [+더 아는 것])인가. 18칸 카드(`답`)와 구분한다."""
    return isinstance(card, dict) and ("무엇" in card or "무엇을" in card) and not isinstance(card.get("답"), dict)


class SimpleUnavailable(Exception):
    pass


def estimate_lines3(card, info):
    """추정 상자: 3줄 이내(용도 / 규모 / 가정)"""
    ans = card.get("답") or {}
    l1 = f"{info.get('무엇', '')}" + (f" → {', '.join(info['용도'])}" if info.get("용도") else "") + f" ({info.get('구분', '')})"
    sc = info.get("규모") or {}
    known = [f"{k} {v}".replace("(입력값)", "") for k, v in sc.items() if not any(w in str(v) for w in ("모름", "해당 없음", "추정하지"))]
    miss = [k for k, v in sc.items() if any(w in str(v) for w in ("모름", "추정하지"))]
    l2 = "규모: " + (" · ".join(known) if known else "미입력") + (f" / 미입력: {', '.join(miss)}" if miss and known else "")
    if info.get("구분") == "토목" and not known:
        l2 = "규모 미입력"
    ass = []
    if ans.get("규모.공사비_억원") is not None:
        ass.append("예산=공사비")
    if info.get("구분") == "건축":
        ass.append("신축")
    if info.get("기본행위"):
        ass.append(", ".join(str(a).split("(")[0] for a in info["기본행위"]))
    ass.append("시행자 " + ("공공" if str(ans.get("시행자.구분", "")).startswith("공공") else "민간"))
    if info.get("단가_상태"):
        ass.append("㎡당 단가는 임시 가정치")
    return [l1, l2, "가정: " + ", ".join(x for x in ass if x)]


def from_simple(simple):
    """간단 입력 → 전체 카드 + `추정` 블록. 변환은 scripts/estimate.py(idea)의 estimate(simple) → (card, info).
    simple: {"주소","무엇"(또는 "무엇을"),"예산_억원","연면적_m2","층수","부지면적_m2","시행자","사업명"} ('더_알면' 묶음도 풀어서 받는다).
    estimate.py 가 없거나 실패하면 SimpleUnavailable."""
    try:
        import estimate
    except ImportError:
        raise SimpleUnavailable("간단 입력 변환기(scripts/estimate.py) 없음. 자세히 입력 사용")
    s = dict(simple)
    if "무엇을" in s and "무엇" not in s:
        s["무엇"] = s.pop("무엇을")
    more = s.pop("더_알면", None)
    if isinstance(more, dict):
        for k, v in more.items():
            s.setdefault(k, v)
    try:
        card, info = estimate.estimate(s)
    except Exception as e:      # 내용은 노출하지 않고 형식만
        raise SimpleUnavailable(f"간단 입력 변환 실패({type(e).__name__}). '무엇' 선택 확인")
    if not isinstance(card, dict) or not isinstance(info, dict):
        raise SimpleUnavailable("간단 입력 변환 결과 오류")
    card = dict(card)
    if s.get("세부유형"):
        card["답"] = {**card.get("답", {}), "공사.세부유형": list(s["세부유형"])}
    card["추정"] = {"항목": [], "가정": estimate_lines3(card, info)}
    return card


def process(card, lookup=True, restrictions=True, script=None, log=None):
    """카드 → 스크리닝 결과 dict. (CLI·serve.py 공용) 조회 실패는 예외 없이 상태로 남긴다.
    반환: (결과, 안내문 목록)"""
    log = log or (lambda m: None)
    if is_simple(card):
        card = from_simple(card)
    notes = list(check_card(card))
    for w in notes:
        log("안내: " + w)
    if lookup and str(card.get("기본.사업지주소", "")).strip():
        log("입지 조회 중…")
        res, err = run_lookup(card, restrictions, script or LOOKUP)
        if res is not None:
            card = res
        else:
            msg = f"입지 조회 실패({err}) — 입지 미확인 처리"
            notes.append(msg)
            log("안내: " + msg)
            card = dict(card)
            card["입지자동조회"] = {"상태": "조회 실패", "주의": [msg]}
    elif not lookup:
        card = dict(card)
        card["입지자동조회"] = {"상태": "조회 안 함", "주의": []}
    return screen.screen(card), notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("card", help="사업 입력 카드(JSON). 빈 양식: curated/screening/card-template.json")
    ap.add_argument("--out", help="결과 저장 폴더(기본: 카드가 있는 폴더)")
    ap.add_argument("--format", choices=["md", "json", "html", "both"], default="md")
    ap.add_argument("--driver", help="추진법령 후보 id(결과 md의 후보 줄 끝 `id`). 고르면 ＊의제 표시가 그 기준으로 바뀐다")
    ap.add_argument("--no-lookup", action="store_true", help="주소 자동조회를 하지 않는다")
    ap.add_argument("--no-restrictions", action="store_true", help="행위제한 조회를 생략한다(호출 수가 크게 줄어든다)")
    ap.add_argument("--lookup-script", default=str(LOOKUP), help=argparse.SUPPRESS)
    a = ap.parse_args()

    cp = Path(a.card)
    card = json.loads(cp.read_text(encoding="utf-8"))
    if a.driver:
        card["선택추진법령"] = a.driver
    r, _ = process(card, lookup=not a.no_lookup, restrictions=not a.no_restrictions, script=a.lookup_script, log=print)
    out = Path(a.out) if a.out else cp.resolve().parent
    out.mkdir(parents=True, exist_ok=True)
    stem = cp.stem
    written = []
    if a.format in ("md", "both"):
        f = out / f"{stem}.결과.md"
        f.write_text(screen.render_md(r), encoding="utf-8")
        written.append(f)
    if a.format == "html":
        f = out / f"{stem}.결과.html"
        f.write_text(screen.render_html(r, standalone=True), encoding="utf-8")
        written.append(f)
    if a.format in ("json", "both"):
        f = out / f"{stem}.결과.json"
        f.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(f)
    S = r["요약"]
    print(f"입지 조회: {r['자동조회']['상태']}")
    print(f"결과: 해당·확인 필요 {S['첫화면_법령']}개 법령 (해당 {S['해당_법령']}, 확인 필요 {S['꼭확인_법령']}) / 전체 {S['법령수']}개")
    for f in written:
        print("저장:", f)
        try:
            f.resolve().relative_to(ROOT)
            print("  저장소 안에 저장됨. 개인 주소 결과는 커밋 금지.")
        except ValueError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
