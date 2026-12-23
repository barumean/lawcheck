# lawcheck — 개발사업 인허가 법령 데이터베이스

개발사업(부지 확보 → 계획 승인 → 착공 → 준공)에 필요한 인허가 관련 대한민국 법령을
[legalize-kr](https://github.com/legalize-kr/legalize-kr)에서 선별해 보관하는 저장소입니다.
Claude Code 스킬(`/permit-law`)의 백엔드 데이터로 사용되며, 오프라인 검색이 가능합니다.

## 구성

- **156개 법령, 454개 파일** (법률 + 시행령 + 시행규칙), 7개 카테고리
- 각 법령은 마크다운 1파일, YAML frontmatter에 법령MST·법령ID·공포/시행일자·소관부처·law.go.kr 출처 포함

```
laws/{법령명}/            [raw] 기준일에 시행 중인 법령 전문 (법률.md, 시행령.md, 시행규칙.md) — sync가 덮어씀
laws-pending/{법령명}/    [raw] 공포됐지만 기준일에 시행 전인 판본과 조별 시행일(articles.json) — sync가 덮어씀
data/law-list.tsv         수록 법령 목록 (카테고리 \t 법령명) — 동기화 기준
data/aliases.tsv          법령 약칭·옛 이름 → 수록 법령 (조회에 사용)
data/annex-list.tsv       본문을 보관할 별표 목록
data/laws.json            법령 메타데이터 카탈로그 (자동 생성)
data/sync-meta.json       마지막 동기화의 원본 커밋, 기준일, 일시 (자동 생성)
data/permits.json         인허가 항목 183개 → 근거 법령·조문 매핑 (조문 번호·제목 대조 검증됨)
data/consolidations.json  의제 조항 위치 (자동 추출)
curated/                  [정리본] raw에서 파생한 자료 — sync 영향 없음 (curated/README.md 참조)
  consolidations/         의제 관계 그래프: 의제 조항 310개, 의제 항목 1,965건, 의제되는 조문 440종
  annexes/                주요 별표 본문 23건 (전용·개발행위 기준, 평가 대상, 의제 목록 등)
  checklists/             사업유형별 절차·인허가 체크리스트 8종 (공통/개발행위/주택/정비/도시개발/산단/물류/관광)
  lawcode/                인용 검사(삭제·부존재 조문 인용 후보)·위임 그래프
  thresholds/             별표 구조화: 환경영향평가법 시행령 별표2·3·4, 자연재해대책법 시행령 별표1 (자동추출, 검수 전)
scripts/lookup.py         통합 조회: 인허가명·조문·별표·법령 이름으로 찾기 (사람용 출력, --json)
scripts/sync.sh           legalize-kr에서 raw 재동기화 + 인덱스 재생성 + 인용 검증
scripts/build_current.py  legalize-kr 이력 → laws/(현행), laws-pending/(시행 예정) 생성
scripts/verify_citations.py  정리본(인허가·체크리스트·별표·약칭)이 인용한 조문이 원문과 맞는지 확인
scripts/annexes.py        별표 본문 보관 상태 확인, 다시 받을 별표 안내, 저장
scripts/build_index.py    laws/ → laws.json, consolidations.json 생성
scripts/build_consolidation_graph.py  의제 조항 각 호 파싱 → curated/consolidations/ 생성
scripts/build_lawcode.py  법령을 코드로 읽기: 인용 해석(링크 검사)·위임 그래프 → curated/lawcode/ 생성
scripts/build_thresholds.py  law.go.kr 별표 PDF → curated/thresholds/ (PyMuPDF 필요, 네트워크 사용 — sync와 별도 실행)
.claude/skills/lawcheck/             사업 검토 진입점: 문답 → 판정 엔진 → 검토서·절차도
.claude/skills/permit-law/           인허가 법령·조문 조회 (lawcheck 하위)
.claude/skills/civil-permit-review/  토목·항만·어항 검토 지식 (lawcheck 하위)
scripts/lawcheck.py                  판정 엔진: 사업 카드 → 인허가·의제·영향평가 판정 (curated/rules/ 규칙)
docs/PLAN.md, docs/CONTRACT.md       작업 계획, 판정 엔진 입출력 계약
tests/scenarios/                     검증용 가상 사업 정답셋
```

### 카테고리

| 카테고리 | 주요 법령 |
|---------|----------|
| 01_국토도시계획 | 국토계획법(개발행위허가), 개발제한구역법, 토지이용규제기본법, 행정기본법(인허가의제 일반규정) |
| 02_건축주택 | 건축법, 주택법, 공공주택특별법, 민간임대주택법, 주차장법 |
| 03_개발사업 | 도시개발법, 도시정비법, 택지개발촉진법, 산업입지법, 물류시설법, 관광진흥법 등 사업시행 근거법 |
| 04_토지농지산지 | 농지법(농지전용), 산지관리법(산지전용), 공유수면법, 토지보상법, 국유재산법 |
| 05_기반시설 | 도로법, 하천법, 수도법, 하수도법, 지하수법, 전기사업법, 도시교통정비촉진법, 항만·어항·마리나·연안·해양공간·해양이용영향평가, 철도·도시철도·공항, 도시공원, 댐·수자원·친수구역, 건설기술진흥법, 민간투자법, 지하안전관리법, 골재채취법 |
| 06_환경재해 | 환경영향평가법, 대기/물환경보전법, 폐기물관리법, 자연재해대책법 |
| 07_문화안전기타 | 문화유산법, 매장유산법, 장사법, 군사기지법, 교육환경법, 소방시설법 |

## 사용

```bash
python -X utf8 scripts/lookup.py 산지전용                # 인허가명·조문 제목·별표 제목에서 찾기 (없으면 본문)
python -X utf8 scripts/lookup.py "산지관리법 제14조"       # 조문 본문 + 하위법령, 별표, 의제 관계, 시행 전 개정
python -X utf8 scripts/lookup.py "국토계획법 시행령 51조"   # 약칭 가능
python -X utf8 scripts/lookup.py "농지법 시행령 별표 1"     # 별표
python -X utf8 scripts/lookup.py 사도법                   # 법령 개요

# Claude Code에서
/permit-law  (또는 인허가 관련 질문 시 자동 활성화)
```

긴 목록은 줄여서 보여주며 `--all`을 붙이면 전부, `--json`을 붙이면 전체 결과가 JSON으로 나옵니다.
MCP 서버 등 다른 프로그램에서는 `scripts/lookup.py`의 `query()`를 부르면 같은 결과를 dict로 받습니다.

## 스크리닝 사용법

사업 내용과 주소를 한 장의 카드에 적으면, 주소로 입지(용도지역·하천·산지·농지 등)를 자동 조회해 **걸릴 수 있는 법령·인허가 목록**을 만들어 줍니다. 판정이 아니라 *빠짐없이 짚는* 스크리닝이므로 모르는 칸은 비워 두면 됩니다(모름 → 관련 법이 '검토 필요'로 남음).

```bash
# 1) 빈 카드를 복사해 채운다 (주소 + 사업 내용·사업방식 + 규모 + 입지 2 + 이력 2, 선택지·설명은 _질문에 있음)
cp curated/screening/card-template.json 내카드.json

# 2) 한 번에 실행: 주소 자동조회(+행위제한) → 스크리닝 → 내카드.결과.md
python -X utf8 scripts/check.py 내카드.json
```

| 옵션 | 뜻 |
|---|---|
| `--out 폴더` | 결과 저장 폴더(기본: 카드가 있는 폴더) |
| `--format md\|json\|both` | 결과 형식(기본 md) |
| `--no-lookup` | 주소 조회 없이 실행(입지는 모름 처리) |
| `--no-restrictions` | 행위제한(지역지구 × 용도 가능여부) 조회 생략 — 호출이 많아 수십 초 걸리므로 빨리 보려면 사용 |

- **결과 읽는 법:** 상단 요약(사업지·입지 조회·추정값) → 구분별 법령 수 표 → 1.해당 → 2.확인 필요 → 3.추가 확인 시 판정(접힘) → 4.공통 의무(접힘) → 5.규모 미달 제외(접힘) → 입지 조회 상세(기타 지역·지구, 행위제한).
- **인증키:** 저장소 루트 `.env`에 둡니다(`.gitignore`에 포함). 변수는 `info_arLandUseInfoService_api`(행위제한), `juso_api` 또는 `JUSO_KEY`(도로명주소), `vworld_api` 또는 `VWORLD_KEY`(토지이용계획)이며 `docs/api/README.md`를 보세요. 키가 없으면 조회가 실패하고 입지는 모름으로 처리됩니다(결과 맨 위에 경고).
- **주의:** 결과에는 주소와 조회 응답이 들어갑니다. **실제 개인 주소의 결과를 저장소 안에 저장하거나 커밋하지 마세요.** 시험은 공공기관 청사 같은 공개 주소로 하세요. 조회 값은 참고용이므로 토지이음 토지이용계획확인서와 대조하세요.
### 간단 입력 (기본) — 어디에·무엇을·예산

사업자는 보통 "얼마로, 어디에, 무엇을 짓고 싶다"만 압니다. 기본 입력은 **주소 · 무엇을 · 예산(억원)** 세 가지이고, "알면 입력"(사업방식·총사업비·연면적·층수·부지면적 등)은 선택입니다. 나머지(공사 구분·시설·용도·행위·연면적 범위)는 `scripts/estimate.py`가 추정하며, 결과 맨 위 "이렇게 추정했습니다" 상자에 어떻게 추정했는지(예산=공사비로 봄, 단가는 임시 가정치 등)를 밝힙니다. 추정한 규모는 범위(최소~최대)로 다뤄, 범위가 법령 기준에 걸치면 제외하지 않고 "꼭 확인"으로 둡니다. 상세 입력은 화면의 **자세히** 모드로 그대로 쓸 수 있습니다.

```bash
curl -s -X POST http://127.0.0.1:8765/api/check -H "Content-Type: application/json" \
  -d '{"주소":"(공개 주소)","무엇":"음식점·카페","예산_억원":5,"더_알면":{"층수":2}}'   # 서버 실행 중일 때
```

### HTML 화면으로 입력하기

JSON을 손으로 채우는 대신 브라우저 양식을 쓸 수 있습니다(내 PC에서만 동작, 외부 접속 불가).

```bash
python -X utf8 scripts/serve.py          # http://127.0.0.1:8765 가 브라우저로 열림 (종료: Ctrl+C)
python -X utf8 scripts/serve.py --port 9000 --no-browser   # 포트 지정·브라우저 자동 열기 끔
```

- 화면에서 칸을 채우고 실행하면 같은 처리(`check.py`와 동일: 주소 자동조회 → 스크리닝)를 한 뒤 결과를 화면에 보여 줍니다. 행위제한까지 조회하면 수십 초 걸릴 수 있습니다.
- 결과는 서버나 저장소에 저장되지 않습니다. 화면의 저장 버튼(마크다운)이나 브라우저 인쇄(PDF)로 원하는 곳에 저장하세요. 명령줄에서 HTML 파일을 만들려면 `python -X utf8 scripts/check.py 내카드.json --format html`.
- 서버는 `127.0.0.1`에만 열리고 인증키는 서버 안에서만 쓰입니다(화면·응답에 나오지 않음). 포트가 이미 쓰이면 `--port`로 바꾸세요.

- 조회 없이 이미 만든 입력으로만 돌리려면 `python -X utf8 scripts/screen.py 입력.json --out 폴더` (예시: `curated/screening/examples/`).

## 갱신

법령은 수시로 개정되므로 주기적으로 동기화하세요.

```bash
scripts/sync.sh                              # legalize-kr 최신본 반영 + 인덱스·그래프 재생성 + 검증
python -X utf8 scripts/verify_citations.py   # 인용 검증만 다시 실행
python -X utf8 scripts/annexes.py todo       # 다시 받아야 할 별표 (받는 방법은 파일 머리말 참고)
```

- 법령 추가/제외: `data/law-list.tsv` 수정 후 `scripts/sync.sh` 실행
- `data/permits.json`, `curated/checklists/`, `curated/annexes/`는 sync가 덮어쓰지 않음.
  법령 개정으로 조문이 옮겨지거나 삭제되면 sync 마지막의 검증이 `[깨짐]`으로, 다시 받을 별표는 `[확인]`으로 알려주므로 그곳을 고침
- 의제 그래프 생성 중 `[경고]`가 나오면 새 의제 조항이거나 손으로 적어 둔 인용이 원문과 달라진 것이므로
  `scripts/build_consolidation_graph.py`의 표를 원문에 맞게 고침
- legalize-kr는 force-push될 수 있어 sync.sh는 원격 최신본을 fetch해 git 이력만 읽음 (클론의 브랜치·작업 파일은 건드리지 않음)

## 주의

`laws/`는 **기준일(마지막 동기화 날짜, `data/sync-meta.json`)에 시행 중인 조문**입니다. 공포됐지만 그때 시행 전인 개정은
`laws-pending/`에 따로 있고, `scripts/lookup.py`가 "개정 예정"으로 함께 보여줍니다. 기준일 뒤에 시행된 개정은 다시 동기화해야
반영됩니다. 조·항·호 단위로 나눈 시행일은 부칙을 읽어 계산한 것이며, 별표·별지만 따로 늦게 시행되는 경우는 구분하지 못합니다.
법령별 시행일은 `curated/screening/law-status.json`을 보세요. 법적 판단에는 [국가법령정보센터](https://www.law.go.kr)
원문(각 파일 frontmatter의 `출처` 링크)으로 최신성을 확인하세요. 이 저장소는 참고용이며 법률 자문이 아닙니다.
