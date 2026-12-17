#!/usr/bin/env python3
"""의제 조항 본문에서 피의제 인허가 목록(각 호)을 파싱해 의제 관계 그래프를 생성한다.

입력: data/consolidations.json (조문 제목에 '의제'가 든 조항; build_index.py가 생성), laws/ (원문)
      + 본문 탐지: 제목에 '의제'가 없어도 항 본문이 "다음 각 호의 허가 등을 받거나 신고를 한 것으로 본다"
        형태이면 의제 조항으로 추가한다(예: 건축법 제11조제5항, 제목 '건축허가'). 탐지된 후보는
        REVIEWED 표로 분류하고 표에 없는 후보는 그래프에 넣지 않고 경고만 낸다.
        탐지분은 data/consolidations.json에도 합쳐 기록한다(sync마다 build_index.py가 덮어쓴 뒤 다시 합친다).
출력: curated/consolidations/graph.json          호별 인용 법령·조문 구조화
      curated/consolidations/reverse-index.json  피의제 법령 → 이를 의제해 주는 모(母)조항 역인덱스
      curated/consolidations/graph.md            사람이 읽는 요약표

'벌칙 적용 공무원 의제'류는 data 단계에서 이미 제외되어 있다. 각 호가 없는
조항(일괄협의회, 의제 효과 규정 등)은 항목 0건으로 수록된다.
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "curated" / "consolidations"

# '  1\. ...' / '  9의2\. ...' 형식의 호 라인 (본문 들여쓰기 2칸)
HO_RE = re.compile(r"^\s{2,}(\d+(?:의\d+)?)\\\.\s*(.+)$")
# 법령명 인용과 조문 번호 토큰을 등장 순서대로 스캔한다
TOKEN_RE = re.compile(r"「([^」]+)」|(제\d+조(?:의\d+)?(?:제\d+항)*)")
ARTICLE_HEAD_RE = re.compile(r"^(#{2,6})\s*(제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\))?\s*$")


def extract_article(text: str, jo: str) -> str:
    """법령 마크다운에서 특정 조문의 본문(다음 조문 헤딩 전까지)을 잘라낸다."""
    lines = text.splitlines()
    start = end = None
    for i, line in enumerate(lines):
        m = ARTICLE_HEAD_RE.match(line)
        if not m:
            continue
        if start is None:
            if m.group(2) == jo:
                start = i
        else:
            end = i
            break
    if start is None:
        return ""
    return "\n".join(lines[start:end])


PARA_RE = re.compile(r"^\*\*([①-⑳㉑-㉟])\*\*")
DEEM_RE = re.compile(r"것으로\s*(본다|보며|보고|봄)")
LAW_TITLE_RE = re.compile(r"^제목:\s*(.+?)\s*$", re.MULTILINE)

# 본문 탐지 후보의 검토 결과. 키 = (laws/ 파일 경로, 조문, 항). 항이 없는 조문은 "".
#   인허가의제: 항 본문 → 각 호(또는 문장)의 인허가가 의제됨 (reverse-index에 넣는다)
#   심의의제 : 통합심의 등 위원회 심의를 거친 것으로 봄 (graph에는 넣고 reverse-index에서는 뺀다)
#   역방향   : 각 호가 의제를 "해 주는" 쪽이고 의제되는 것은 그 법의 허가·등록 (호의 방향이 반대)
#   제외     : 요건 간주·신고 수리 간주·경과조치 등 인허가 의제가 아님
# 값의 둘째 요소는 판단 근거. 새 법령이 들어오면 검토 후 이 표에 추가한다.
_L = "laws/"
REVIEWED = {
    # --- 인허가 의제 (각 호 열거형) ---
    (_L + "전원개발촉진법/법률.md", "제6조", "①"): ("인허가의제", "전원개발 실시계획 승인 시 인·허가 의제"),
    (_L + "경제자유구역의지정및운영에관한특별법/법률.md", "제7조의2", ""): ("인허가의제", "경제자유구역 지정 시 지정·결정·수립 의제"),
    (_L + "경제자유구역의지정및운영에관한특별법/법률.md", "제7조의6", "①"): ("제외", "각 호는 개발계획 변경을 일으키는 계획이고, 의제되는 것은 경제자유구역개발계획 변경"),
    (_L + "건축법/법률.md", "제10조", "⑥"): ("인허가의제", "사전결정 통지 시 허가·신고·협의 의제"),
    (_L + "건축법/법률.md", "제11조", "⑤"): ("인허가의제", "건축허가 시 허가·신고 등 의제"),
    (_L + "건축법/법률.md", "제22조", "④"): ("인허가의제", "사용승인 시 사용승인·준공검사 등 의제"),
    (_L + "골재채취법/법률.md", "제23조", "①"): ("인허가의제", "골재채취 허가 시 허가·승인 의제"),
    (_L + "공공주택특별법/법률.md", "제35조", "④"): ("인허가의제", "주택건설사업계획 승인 시 의제"),
    (_L + "공공주택특별법/법률.md", "제40조의8", "④"): ("인허가의제", "복합사업계획 승인 시 의제"),
    (_L + "공유수면관리및매립에관한법률/법률.md", "제44조", "③"): ("인허가의제", "준공검사 전 매립지 사용허가 시 의제"),
    (_L + "국가통합교통체계효율화법/법률.md", "제65조", "①"): ("인허가의제", "복합환승센터 건축허가 시 의제"),
    (_L + "국토의계획및이용에관한법률/법률.md", "제81조", "⑤"): ("인허가의제", "시가화조정구역 행위허가 시 허가·신고 의제"),
    (_L + "기업도시개발특별법/법률.md", "제11조", "⑦"): ("인허가의제", "개발계획 고시 시 승인·결정 의제"),
    (_L + "도시재생활성화및지원에관한특별법/법률.md", "제21조", "③"): ("인허가의제", "활성화계획 고시 시 인가등 의제"),
    (_L + "도시재생활성화및지원에관한특별법/법률.md", "제42조", "①"): ("인허가의제", "혁신지구계획 고시 시 지정·결정 의제"),
    (_L + "문화유산의보존및활용에관한법률/법률.md", "제87조", "③"): ("인허가의제", "현상변경 허가 시 다른 허가 의제"),
    (_L + "물류시설의개발및운영에관한법률/법률.md", "제52조", "①"): ("인허가의제", "물류단지시설 건축허가 시 의제"),
    (_L + "물환경보전법/법률.md", "제9조의2", "⑥"): ("인허가의제", "측정망 설치계획 결정·고시 시 허가 의제"),
    (_L + "사회기반시설에대한민간투자법/법률.md", "제21조", "⑧"): ("인허가의제", "부대사업 고시 시 인가·허가 의제"),
    (_L + "산업집적활성화및공장설립에관한법률/법률.md", "제14조", "①"): ("인허가의제", "공장 건축허가 시 의제(배수설비·배출시설 설치허가 등이 여기에 있다)"),
    (_L + "산업집적활성화및공장설립에관한법률/법률.md", "제14조의2", "①"): ("인허가의제", "공장건축물 사용승인 시 의제"),
    (_L + "산업집적활성화및공장설립에관한법률/법률.md", "제16조", "⑥"): ("인허가의제", "공장등록 시 의제"),
    (_L + "산업집적활성화및공장설립에관한법률/법률.md", "제45조의7", "⑦"): ("인허가의제", "준공인가 시 사용승인·검사 등 의제"),
    (_L + "어촌ㆍ어항법/법률.md", "제10조", "⑦"): ("인허가의제", "준공확인증명서 발급 시 의제"),
    (_L + "자연재해대책법/법률.md", "제14조의2", "②"): ("인허가의제", "정비사업 실시계획 공고 시 의제"),
    (_L + "지역개발및지원에관한법률/법률.md", "제16조", "③"): ("인허가의제", "구역 지정·고시 시 승인·결정 의제"),
    (_L + "친수구역활용에관한특별법/법률.md", "제10조", "①"): ("인허가의제", "친수구역 지정고시 시 지정·수립·승인 의제"),
    (_L + "택지개발촉진법/법률.md", "제11조", "①"): ("인허가의제", "실시계획 작성·승인 시 의제"),
    (_L + "국가통합교통체계효율화법/법률.md", "제65조", "③"): ("인허가의제", "건축물 사용승인 시 각종 완성·완공검사·가동개시 신고 의제"),
    (_L + "산업집적활성화및공장설립에관한법률/법률.md", "제16조", "⑦"): ("인허가의제", "공장 변경등록 시 변경허가·변경신고 의제"),
    (_L + "가축분뇨의관리및이용에관한법률/법률.md", "제28조", "⑨"): ("인허가의제", "관계 행정기관 협의 시 제8항 각 호의 허가·승인·신고 의제(호는 제8항에 있음)"),
    (_L + "농어촌정비법/법률.md", "제63조", ""): ("인허가의제", "사업시행자 지정 시 사업주체·등록·신고 의제"),
    # --- 심의 의제 ---
    (_L + "공공주택특별법/법률.md", "제34조", "③"): ("심의의제", "통합심의 시 위원회 심의 의제"),
    (_L + "기업도시개발특별법/법률.md", "제12조의3", "③"): ("심의의제", "통합심의 시 위원회 심의 의제"),
    (_L + "도시재생활성화및지원에관한특별법/법률.md", "제48조", "④"): ("심의의제", "통합심의 시 위원회 심의 의제"),
    (_L + "민간임대주택에관한특별법/법률.md", "제32조", "⑧"): ("심의의제", "통합심의 시 위원회 심의 의제"),
    (_L + "친수구역활용에관한특별법/법률.md", "제37조", "④"): ("심의의제", "조성위원회 심의 시 위원회 심의 의제"),
    (_L + "국토의계획및이용에관한법률/법률.md", "제8조", "⑦"): ("심의의제", "도시계획위원회 심의 시 해당 각 호 심의 의제"),
    # --- 역방향 (각 호가 의제를 해 주는 쪽) ---
    (_L + "자연공원법/법률.md", "제71조", "②"): ("역방향", "각 호 법령의 허가·협의를 받으면 공원관리청 허가를 받은 것으로 봄"),
    (_L + "물의재이용촉진및지원에관한법률/법률.md", "제18조", "②"): ("역방향", "각 호 해당자는 재이용시설 설계·시공업 등록을 한 것으로 봄"),
    (_L + "물류시설의개발및운영에관한법률/법률.md", "제21조의2", "④"): ("역방향", "각 호 영업 허가·등록을 하면 물류창고업 등록을 한 것으로 봄"),
    # --- 제외 ---
    (_L + "개발제한구역의지정및관리에관한특별조치법/법률.md", "제5조", "③"): ("제외", "구역 환원 간주"),
    (_L + "건축법/법률.md", "제14조", "①"): ("제외", "건축신고 대상 규정(신고하면 허가를 받은 것으로 보는 사유가 아님)"),
    (_L + "공공주택특별법/법률.md", "제40조의10", "⑤"): ("제외", "소유 기간 간주"),
    (_L + "공공주택특별법/시행령.md", "제37조", "④"): ("제외", "공급 요건 간주"),
    (_L + "도시및주거환경정비법/법률.md", "제69조", "①"): ("제외", "용도지역 결정 간주"),
    (_L + "물류시설의개발및운영에관한법률/법률.md", "제34조", "②"): ("제외", "환지 준용"),
    (_L + "주택법/법률.md", "제57조의2", "①"): ("제외", "거주의무 간주"),
    (_L + "해상교통안전법/법률.md", "제46조", "②"): ("제외", "안전관리체제 이행 간주"),
    (_L + "빈집및소규모주택정비에관한특례법/법률.md", "제27조", "①"): ("제외", "통합심의 요건 규정, 호는 심의 종류 열거(의제 대상 열거 아님)"),
    (_L + "에너지이용합리화법/시행규칙.md", "제31조의20", "③"): ("제외", "검사 연기 간주"),
    (_L + "대기환경보전법/시행규칙.md", "제86조의2", "①"): ("제외", "검사 신청 서류"),
    (_L + "공익사업을위한토지등의취득및보상에관한법률/시행규칙.md", "제48조", "⑦"): ("제외", "보상 자료 규정"),
    (_L + "건설폐기물의재활용촉진에관한법률/법률.md", "제30조", "①"): ("인허가의제", "건설폐기물 처리시설 허가·신고 시 배출시설 설치허가 등 의제"),
    (_L + "건설폐기물의재활용촉진에관한법률/법률.md", "제30조", "②"): ("인허가의제", "건설폐기물 처리시설 신고 시 배출시설 가동개시 신고 의제"),
    (_L + "건축물관리법/법률.md", "제30조", "①"): ("제외", "해체 신고를 하면 허가를 받은 것으로 봄(같은 법 안의 신고→허가 간주, 타법 인허가 의제 아님)"),
    (_L + "고압가스안전관리법/법률.md", "제20조", "①"): ("제외", "제조허가자 등은 사용신고를 한 것으로 봄(같은 법 안의 간주)"),
    (_L + "초고층및지하연계복합건축물재난관리에관한특별법/법률.md", "제9조", "③"): ("제외", "재난예방계획 수립 시 소방계획서 등 작성으로 봄(계획 간주, 인허가 아님)"),
    (_L + "산업안전보건법/법률.md", "제130조", "①"): ("제외", "건강진단 간주"),
    (_L + "산업안전보건법/시행규칙.md", "제170조", "①"): ("제외", "경고표시 기재 간주"),
    (_L + "산업안전보건법/시행규칙.md", "제175조", "①"): ("제외", "석면조사 생략 확인 절차"),
    (_L + "액화석유가스의안전관리및사업법/시행규칙.md", "제71조", "⑨"): ("제외", "검사 시행규칙 간주"),
    (_L + "부동산거래신고등에관한법률/시행규칙.md", "제6조의2", "③"): ("제외", "임대차 신고 서류"),
    (_L + "토양환경보전법/법률.md", "제23조의2", "③"): ("제외", "전문기관 지정 요건"),
    (_L + "지역개발및지원에관한법률/법률.md", "제45조", "⑨"): ("제외", "호는 대상 사업 종류 열거이고 의제되는 것은 이 법 제19조·제23조뿐(타법 인허가 의제 아님)"),
}

# 호 목록이 없는 단문형 의제 조항(문장 하나가 의제를 정함). 키는 REVIEWED와 같고 값은
# (판단 근거, 의제되는 인허가 인용 목록). '의제되는 쪽'을 사람이 읽고 적었다.
SENTENCE_FORMS = {
    (_L + "개발제한구역의지정및관리에관한특별조치법/법률.md", "제12조", "⑩"): (
        "실시계획 고시 시 제1항 단서 허가 의제(모: 국토계획법 제91조)",
        [{"법령": "개발제한구역의 지정 및 관리에 관한 특별조치법", "조문": ["제12조"]}]),
    (_L + "도시및주거환경정비법/법률.md", "제19조", "⑥"): (
        "정비구역 행위허가 시 개발행위허가 의제",
        None),
    (_L + "산업입지및개발에관한법률/법률.md", "제23조", "①"): (
        "산업단지 지정·고시 시 매립기본계획·지구단위계획구역 지정 의제",
        None),
    (_L + "댐건설ㆍ관리및주변지역지원등에관한법률/법률.md", "제16조", "③"): (
        "댐건설 완료 고시 시 하천법 동의·하천구역 결정 의제",
        None),
    (_L + "가축분뇨의관리및이용에관한법률/법률.md", "제24조", "⑤"): (
        "하수도 사업계획 결정·인가 시 공공처리시설 승인 의제(모: 하수도법 제11조)",
        [{"법령": "가축분뇨의 관리 및 이용에 관한 법률", "조문": ["제24조"]}]),
}
# 각 호가 다른 항에 있는 경우: (파일, 조문, 항) → 호가 있는 항
HOS_FROM = {
    (_L + "가축분뇨의관리및이용에관한법률/법률.md", "제28조", "⑨"): "⑧",
}
HO_LINE_RE = re.compile(r"^\s{2,}(\d+(?:의\d+)?)\\\.\s*(.+)$")
ARTICLE_ANY_RE = re.compile(r"^(#{2,6})\s*(제\d+조(?:의\d+)?)\s*(?:\(([^)]*)\))?\s*$", re.MULTILINE)


def split_paragraphs(body: str) -> list:
    """조문 본문을 항 단위로 자른다. 반환: [(항 기호 또는 "", [줄...])]. 항 표기가 없으면 전체가 한 항."""
    paras = []
    cur_mark, cur = "", []
    for line in body.splitlines():
        m = PARA_RE.match(line)
        if m:
            if cur or cur_mark:
                paras.append((cur_mark, cur))
            cur_mark, cur = m.group(1), [line]
        else:
            cur.append(line)
    paras.append((cur_mark, cur))
    return paras


def para_hos(lines: list) -> list:
    """항의 각 호(삭제 제외)를 [(호, 원문)]으로. 하위 목(가. 나.)은 호 원문에 포함하지 않는다."""
    out = []
    for line in lines:
        m = HO_LINE_RE.match(line)
        if m and not m.group(2).strip().startswith("삭제"):
            out.append((m.group(1), m.group(2).strip()))
    return out


def detect_candidates(laws_dir: Path, known: set) -> list:
    """제목에 '의제'가 없는 의제 후보를 본문에서 찾는다.
    항 첫 줄에 '다음 각 호'와 '것으로 본다'가 함께 있고, 뒤따르는 호 중 「법령」 인용이 하나 이상이면 후보.
    REVIEWED·SENTENCE_FORMS에 올린 단문형도 후보로 취급한다. 반환: 후보 dict 목록."""
    cands = []
    for f in sorted(laws_dir.glob("*/*.md")):
        rel = f"laws/{f.parent.name}/{f.name}"
        text = f.read_text(encoding="utf-8")
        title_m = LAW_TITLE_RE.search(text[: text.find("\n---", 3) + 1] if text.startswith("---") else "")
        law_title = title_m.group(1).strip("'\"") if title_m else f.parent.name
        heads = list(ARTICLE_ANY_RE.finditer(text))
        for i, h in enumerate(heads):
            jo, title = h.group(2), (h.group(3) or "")
            if (rel, jo) in known:
                continue
            body = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            for mark, lines in split_paragraphs(body):
                head_line = next((ln for ln in lines if ln.strip()), "")
                key = (rel, jo, mark)
                hos = para_hos(lines)
                cit = [x for _, x in hos if re.search(r"「[^」]+」", x)]
                listed = ("다음 각 호" in head_line and DEEM_RE.search(head_line) and cit)
                if listed or key in SENTENCE_FORMS or key in HOS_FROM:
                    cands.append({"법령": law_title, "파일": rel, "조문": jo, "조문제목": title,
                                  "항": mark, "머리": head_line, "lines": lines, "hos": hos})
    return cands


def parse_refs(ho_text: str, own_law: str = "") -> list:
    """호 본문에서 「법령명」·조문 인용을 순서대로 추출한다.

    '같은 법 제N조'는 직전에 등장한 법령명에 귀속된다. 법령명 없이 처음 나오는 '제N조'는
    own_law(그 조항이 속한 법)의 조문이다(예: 건축법 제11조제5항제1호 '제20조제3항에 따른 …').
    """
    refs = []
    current = None
    self_end = -1   # '이 법 제N조(·제M조)' 구간의 끝. 괄호 안에 와도 앞의 다른 법률에 붙이지 않는다
    for m in TOKEN_RE.finditer(ho_text):
        if m.group(2):
            before = ho_text[:m.start()].rstrip()
            joined = self_end >= 0 and re.fullmatch(r"\s*(?:및|또는|ㆍ|,|부터|까지)?\s*", ho_text[self_end:m.start()])
            if re.search(r"(?<![가-힣])이 (?:법|영|규칙)$", before) or joined:
                self_end = m.end()
                if own_law:
                    jo = re.match(r"제\d+조(?:의\d+)?", m.group(2)).group(0)
                    mine = next((r for r in refs if r["법령"] == own_law), None)
                    if mine is None:
                        mine = {"법령": own_law, "조문": []}
                        refs.append(mine)
                    if jo not in mine["조문"]:
                        mine["조문"].append(jo)
                continue
        self_end = -1
        if m.group(1):
            current = {"법령": m.group(1), "조문": []}
            refs.append(current)
        elif current is None and own_law:
            current = {"법령": own_law, "조문": []}
            refs.append(current)
            jo = re.match(r"제\d+조(?:의\d+)?", m.group(2)).group(0)
            current["조문"].append(jo)
        elif current is not None:
            jo = re.match(r"제\d+조(?:의\d+)?", m.group(2)).group(0)
            if jo not in current["조문"]:
                current["조문"].append(jo)
    return [r for r in refs if r["조문"]]


def build_detected(consolidations: list) -> tuple:
    """본문 탐지로 추가할 항목 목록(graph 항목 형식)과 미검토 후보를 낸다."""
    known = {(c["파일"], c["조문"]) for c in consolidations if "항" not in c}
    added, unreviewed = [], []
    for c in detect_candidates(ROOT / "laws", known):
        key = (c["파일"], c["조문"], c["항"])
        verdict = REVIEWED.get(key)
        if key in SENTENCE_FORMS:
            verdict = ("인허가의제", SENTENCE_FORMS[key][0])
        if verdict is None:
            unreviewed.append(c)
            continue
        kind, why = verdict
        if kind == "제외":
            continue
        if key in SENTENCE_FORMS:
            sent = " ".join(ln.strip() for ln in c["lines"] if ln.strip())
            sent = re.sub(r"<[^>]*(개정|신설)[^>]*>", "", sent).strip()
            override = SENTENCE_FORMS[key][1]
            refs = override if override is not None else parse_refs(sent, c["법령"])
            items = [{"호": "본문", "원문": sent, "인용": refs}] if refs else []
        else:
            hos = c["hos"]
            if key in HOS_FROM:
                src = next(l for m, l in split_paragraphs(extract_article(
                    (ROOT / c["파일"]).read_text(encoding="utf-8"), c["조문"])) if m == HOS_FROM[key])
                hos = para_hos(src)
            items = []
            for ho, content in hos:
                refs = parse_refs(content, c["법령"])
                if refs:
                    items.append({"호": ho, "원문": content, "인용": refs})
        added.append({"법령": c["법령"], "파일": c["파일"], "조문": c["조문"], "조문제목": c["조문제목"],
                      "항": c["항"], "유형": kind, "탐지": "본문", "판단": why,
                      "항목수": len(items), "항목": items})
    return added, unreviewed


def main() -> int:
    consolidations = json.load(open(ROOT / "data" / "consolidations.json", encoding="utf-8"))
    # 이전 실행이 합쳐 둔 탐지분은 빼고(build_index.py가 덮어쓴 직후에는 원래 없다) 다시 탐지한다
    title_based = [c for c in consolidations if c.get("탐지") != "본문"]
    added, unreviewed = build_detected(title_based)
    all_cons = title_based + [{k: v for k, v in a.items() if k not in ("항목수", "항목")} for a in added]
    (ROOT / "data" / "consolidations.json").write_text(
        json.dumps(all_cons, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    graph = []
    for c in title_based:
        text = (ROOT / c["파일"]).read_text(encoding="utf-8")
        body = extract_article(text, c["조문"])
        items = []
        for line in body.splitlines():
            hm = HO_RE.match(line)
            if not hm:
                continue
            ho, content = hm.group(1), hm.group(2).strip()
            if content.startswith("삭제"):
                continue
            # 제목 기준 조항은 기존 결과를 유지한다(법령명 없는 같은 법 인용은 따로 세지 않음).
            # 같은 법 인용을 세면 조문 전체를 훑는 이 경로에서는 다른 항·시행규칙 서류 목록까지 섞인다.
            refs = parse_refs(content)
            if refs:
                items.append({"호": ho, "원문": content, "인용": refs})
        entry = {**c, "유형": "인허가의제", "탐지": "제목", "항목수": len(items), "항목": items}
        if not items:
            if "별표" in body:
                entry["비고"] = "의제 목록이 별표에 있음 — 원문 파일의 해당 조문과 별표 참조"
            else:
                entry["비고"] = "각 호 목록 없음 (일괄협의회·준공 의제·일반규정 등 절차 조항)"
        graph.append(entry)

    graph.extend(added)
    reverse = defaultdict(list)
    for g in graph:
        if g.get("유형", "인허가의제") != "인허가의제":
            continue   # 심의의제·역방향은 '무엇이 의제되는가' 역인덱스에 넣지 않는다
        for item in g["항목"]:
            for ref in item["인용"]:
                for jo in ref["조문"]:
                    reverse[f"{ref['법령']} {jo}"].append(
                        {"모법령": g["법령"], "모조문": g["조문"] + g.get("항", ""), "호": item["호"]})
    reverse_sorted = dict(sorted(reverse.items(), key=lambda kv: -len(kv[1])))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "graph.json").write_text(
        json.dumps(graph, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT_DIR / "reverse-index.json").write_text(
        json.dumps(reverse_sorted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = ["# 인허가 의제 관계 요약", "",
          "`scripts/build_consolidation_graph.py`가 laws/ 원문에서 자동 생성. 수정하지 말 것.", "",
          "유형: 인허가의제(기본) / 심의의제(통합심의 등) / 역방향(각 호가 의제를 해 주는 쪽). "
          "조문 칸의 ①②…는 항이며, 제목에 '의제'가 없어 본문에서 찾은 조항에 붙는다.", "",
          "## 의제 조항별 피의제 인허가", "",
          "| 모법령 | 조문 | 조문제목 | 유형 | 호 수 | 인용 법령 |", "|---|---|---|---|---|---|"]
    for g in graph:
        if not g["항목"]:
            continue
        cited = sorted({r["법령"] for it in g["항목"] for r in it["인용"]})
        md.append(f"| {g['법령']} | {g['조문']}{g.get('항', '')} | {g['조문제목']} | "
                  f"{g.get('유형', '인허가의제')} | {g['항목수']} | {', '.join(cited)} |")
    md += ["", "## 자주 의제되는 인허가 (상위 30)", "",
           "| 피의제 조문 | 의제해 주는 모조항 수 |", "|---|---|"]
    for key, hosts in list(reverse_sorted.items())[:30]:
        md.append(f"| {key} | {len(hosts)} |")
    (OUT_DIR / "graph.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    if unreviewed:
        print(f"[경고] 검토표(REVIEWED)에 없는 의제 후보 {len(unreviewed)}건 — 그래프에 넣지 않았다:", file=sys.stderr)
        for c in unreviewed:
            print(f"  {c['법령']} {c['조문']}{c['항']} ({c['조문제목']}): {c['머리'][:60]}", file=sys.stderr)
    n_items = sum(g["항목수"] for g in graph)
    n_empty = sum(1 for g in graph if not g["항목"])
    print(f"의제 조항 {len(graph)}개(제목 {len(title_based)} + 본문 탐지 {len(added)}) → 호 {n_items}개 파싱,"
          f" 피의제 조문 {len(reverse_sorted)}종 (호 없음 {n_empty}개 조항)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
