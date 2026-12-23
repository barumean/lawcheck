# lawcheck — 개발사업 인허가 법령 데이터베이스

개발사업(부지 확보 → 계획 승인 → 착공 → 준공)에 필요한 인허가 법령을
[legalize-kr](https://github.com/legalize-kr/legalize-kr)에서 골라 보관하고, 인허가명이나 조문으로 바로 찾아보게 한 저장소입니다.
Claude Code 스킬(`/permit-law`)이 이 데이터를 씁니다. 네트워크 없이 조회되고, Python 3.11 이상이면 따로 설치할 것이 없습니다.

## 찾아보기

```bash
python3 scripts/lookup.py 산지전용                  # 인허가명·조문 제목·별표 제목에서 찾기
python3 scripts/lookup.py "산지관리법 14조"          # 조문 본문, 하위법령, 별표, 의제 관계
python3 scripts/lookup.py "국토계획법 시행령 55조"    # 약칭 가능
python3 scripts/lookup.py "농지법 시행령 별표 1"      # 별표
python3 scripts/lookup.py 사도법                    # 법령 개요
```

조문을 조회하면 다음을 한 번에 보여줍니다.

- 지금 시행 중인 본문과, 공포됐지만 아직 시행 전인 개정
- 그 조문을 인용한 시행령·시행규칙 조문과 별표
- 이 허가를 의제해 주는 다른 법의 조항, 이 조항이 의제하는 인허가

`--all`은 줄이지 않은 전체, `--json`은 프로그램용 출력, `--on 2027-03-09`는 그 날짜 기준 조회입니다(원본을 받은 날 이후만).
MCP 서버로 만들 때는 `scripts/lookup.py`의 `query()`를 감싸면 됩니다. 결과가 `--json`과 같은 dict입니다.

사업을 시작할 때는 유형별 체크리스트(`curated/checklists/`)를 먼저 보세요.

## 구성

```
laws/{법령명}/             [원문] 법률.md, 시행령.md, 시행규칙.md — 동기화가 덮어씀, 직접 고치지 않음
curated/                   [정리본] 원문에서 정리한 자료 — curated/README.md 참고
  checklists/              사업유형별 절차·인허가 체크리스트
  consolidations/          인허가 의제 관계 (자동 생성)
  annexes/                 자주 쓰는 별표 본문
data/
  law-list.tsv             수록 법령 목록 (카테고리, 법령명) — 동기화 기준
  aliases.tsv              약칭·옛 법령명
  permits.json             인허가명 → 근거 조문
  annex-list.tsv           본문을 저장할 별표 목록
  deeming-overrides.tsv    의제 조항 자동 분류를 바로잡는 목록
  laws.json                법령별 메타데이터 (자동 생성)
  consolidations.json      의제 조항 위치 (자동 생성)
  pending.json             시행 전 개정이 섞인 조문과 개정 직전 본문 (자동 생성)
  sync-meta.json           원본 커밋, 동기화 일시, 직전 동기화 이후 바뀐 법령 (자동 생성)
scripts/                   lookup.py(조회), sync.sh(갱신), verify_citations.py(인용 검증), annexes.py(별표)
tests/                     python3 -m unittest discover tests
.claude/skills/permit-law/ 인허가 법령 검색 스킬
```

| 카테고리 | 주요 법령 |
|---------|----------|
| 01_국토도시계획 | 국토계획법, 토지이용규제 기본법, 수도권정비계획법, 개발제한구역법, 도시공원법, 행정기본법 |
| 02_건축주택 | 건축법, 주택법, 공공주택 특별법, 민간임대주택법, 주차장법 |
| 03_개발사업 | 도시개발법, 도시정비법, 산업입지법, 산업집적법, 물류시설법, 관광진흥법, 농어촌정비법 등 |
| 04_토지농지산지 | 농지법, 산지관리법, 공유수면법, 토지보상법, 국유재산법, 공간정보관리법, 부동산거래신고법 등 |
| 05_기반시설 | 도로법, 사도법, 하천법, 수도법, 하수도법, 항만법, 전기사업법, 도시교통정비 촉진법 등 |
| 06_환경재해 | 환경영향평가법, 자연재해대책법, 자연공원법, 대기환경보전법, 물환경보전법, 폐기물관리법 등 |
| 07_문화안전기타 | 국가유산영향진단법, 문화유산법, 매장유산법, 군사기지법, 교육환경법, 소방시설법 등 |

## 원문과 현행 본문의 차이

legalize-kr 본문에는 공포된 개정이 모두 반영돼 있습니다. 그래서 `laws/`에는 **아직 시행되지 않은 내용도 섞여 있습니다.**
원문은 그대로 두고, 어느 조문의 무엇이 언제 시행되는지와 개정 직전 본문을 `data/pending.json`에 따로 기록합니다.
`lookup.py`는 이 기록으로 지금 시행 중인 본문을 보여주지만, `laws/` 파일에는 표시가 없으니 직접 읽을 때는 주의하세요.

시행 중인 개정과 시행 전 개정이 한 조문에 겹쳐 현행 본문을 만들 수 없으면, `lookup.py`가 바뀌는 항·호만 알려줍니다.

## 갱신

```bash
scripts/sync.sh
```

최신 원문을 받아 `laws/`와 자동 생성 파일을 다시 만들고, 마지막에 정리본의 인용을 검증합니다.
종료 코드 1은 갱신은 끝났지만 손볼 것이 있다는 뜻입니다(원본에서 사라진 법령, 깨진 인용).
무엇이 바뀌었는지는 `data/sync-meta.json`의 `변경`에 남습니다.

검증만 할 때는 `python3 scripts/verify_citations.py`를 실행합니다. 체크리스트와 `permits.json`이 인용한 조문이
원문에 있는지, 조문 제목이 맞는지, 의제 항목이 실제 의제 조항에 있는지 확인합니다. 내용 해석까지 확인하지는 않습니다.

### 자료 추가

- **법령**: `data/law-list.tsv`에 추가하고 `scripts/sync.sh` 실행. 약칭은 `data/aliases.tsv`에 추가
- **인허가 항목**: `data/permits.json`에 추가하고 인용 검증 실행
- **별표 본문**: `data/annex-list.tsv`에 추가하고 `python3 scripts/annexes.py todo`가 알려주는 대로 저장

## 주의

법적 판단 전에는 [국가법령정보센터](https://www.law.go.kr) 원문(각 파일 frontmatter의 `출처`)을 확인하세요.
조례, 행정규칙(고시·훈령), 저장하지 않은 별표는 들어 있지 않습니다. 이 저장소는 참고용이며 법률 자문이 아닙니다.
