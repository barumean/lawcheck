# lawcheck — 개발사업 인허가 법령 데이터베이스

개발사업(부지 확보 → 계획 승인 → 착공 → 준공)에 필요한 인허가 관련 대한민국 법령을
[legalize-kr](https://github.com/legalize-kr/legalize-kr)에서 선별해 보관하는 저장소입니다.
Claude Code 스킬(`/permit-law`)의 백엔드 데이터로 사용되며, 오프라인 검색이 가능합니다.

## 구성

- **67개 법령, 199개 파일** (법률 + 시행령 + 시행규칙), 7개 카테고리
- 각 법령은 마크다운 1파일, YAML frontmatter에 법령MST·법령ID·공포/시행일자·소관부처·law.go.kr 출처 포함

```
laws/{법령명}/            [raw] 법령 전문 (법률.md, 시행령.md, 시행규칙.md) — sync가 덮어씀
data/law-list.tsv         수록 법령 목록 (카테고리 \t 법령명) — 동기화 기준
data/laws.json            법령 메타데이터 카탈로그 (자동 생성)
data/permits.json         인허가 항목 76개 → 근거 법령·조문 매핑 (조문 대조 검증됨)
data/consolidations.json  인허가 의제 조항 74개 위치 (조문 제목 기준 자동 추출)
curated/                  [정리본] raw에서 파생한 자료 — sync 영향 없음 (curated/README.md 참조)
  consolidations/         의제 관계 그래프: 각 호 파싱 845건, 피의제 조문 역인덱스 285종
  checklists/             사업유형별 절차·인허가 체크리스트 8종 (공통/개발행위/주택/정비/도시개발/산단/물류/관광)
scripts/sync.sh           legalize-kr에서 raw 재동기화 + 인덱스 재생성
scripts/build_index.py    laws/ → laws.json, consolidations.json 생성
scripts/build_consolidation_graph.py  의제 조항 각 호 파싱 → curated/consolidations/ 생성
.claude/skills/permit-law/  인허가 법령 검색 스킬
```

### 카테고리

| 카테고리 | 주요 법령 |
|---------|----------|
| 01_국토도시계획 | 국토계획법(개발행위허가), 개발제한구역법, 토지이용규제기본법, 행정기본법(인허가의제 일반규정) |
| 02_건축주택 | 건축법, 주택법, 공공주택특별법, 민간임대주택법, 주차장법 |
| 03_개발사업 | 도시개발법, 도시정비법, 택지개발촉진법, 산업입지법, 물류시설법, 관광진흥법 등 사업시행 근거법 |
| 04_토지농지산지 | 농지법(농지전용), 산지관리법(산지전용), 공유수면법, 토지보상법, 국유재산법 |
| 05_기반시설 | 도로법, 하천법, 수도법, 하수도법, 지하수법, 전기사업법, 도시교통정비촉진법 |
| 06_환경재해 | 환경영향평가법, 대기/물환경보전법, 폐기물관리법, 자연재해대책법 |
| 07_문화안전기타 | 문화유산법, 매장유산법, 장사법, 군사기지법, 교육환경법, 소방시설법 |

## 사용

```bash
# 인허가 항목의 근거 조문 찾기
python3 -c "import json; [print(p) for p in json.load(open('data/permits.json')) if '산지전용' in p['인허가명']]"

# 법령 본문에서 조문 찾기
grep -n -A 20 "^##### 제14조 " laws/산지관리법/법률.md

# 전체 법령 키워드 검색
grep -rn "인허가 의제" laws/

# Claude Code에서
/permit-law  (또는 인허가 관련 질문 시 자동 활성화)
```

## 갱신

법령은 수시로 개정되므로 주기적으로 동기화하세요.

```bash
scripts/sync.sh                              # legalize-kr 최신본 반영 + 인덱스 재생성
python3 scripts/build_consolidation_graph.py # 의제 관계 그래프 재생성
```

- 법령 추가/제외: `data/law-list.tsv` 수정 후 `scripts/sync.sh` 실행
- `data/permits.json`과 `curated/checklists/`는 수작업 큐레이션이므로 sync가 덮어쓰지 않음.
  법령 개정으로 조문이 이동하면 직접 갱신 필요 (조문 존재 여부는 grep으로 확인 가능)
- legalize-kr는 파이프라인 개선 시 force-push될 수 있으며, sync.sh가 이를 감안해 hard reset 방식으로 받아옴

## 주의

수록 데이터는 동기화 시점의 현행 법령입니다. 법적 판단에는 [국가법령정보센터](https://www.law.go.kr)
원문(각 파일 frontmatter의 `출처` 링크)으로 최신성을 확인하세요. 이 저장소는 참고용이며 법률 자문이 아닙니다.
