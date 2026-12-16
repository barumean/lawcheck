# lawcheck 작업 계획 (master 관리)

> 이 문서는 master 세션이 관리한다. 작업자는 읽기만 하고, 결과는 `docs/reports/`에 쓴다.

## 목표

**사업 조건을 넣으면 적용 법령·인허가·영향평가·의제·절차를 근거 조문과 함께 검토해 주는 시스템.**

```
입력: 사업 카드 (시설 / 입지 / 행위 / 규모 / 시행자 / 단계 / 기준일)
  → ① 주된 인허가(근거법) 결정
  → ② 의제되는 인허가 (curated/consolidations)
  → ③ 별도로 받아야 하는 인허가 (data/permits.json, checklists)
  → ④ 영향평가 대상 판정 (규모 기준 = 별표)
  → ⑤ 절차도
출력: 검토서 — 모든 결론에 `법령명 제N조` 근거, "해당 없음"도 사유, 모르면 "확인 필요"
```

## 현재 자산과 빈칸 (2026-12-16)

| 있음 | 빈칸 |
|---|---|
| 법령 67개 원문 (`laws/`) | **별표 없음** → 규모·평가 대상 기준을 판정할 수 없음 |
| 인허가 76개 → 조문 매핑 (`data/permits.json`) | 토목·항만·어항 법령 다수 미수록 (civil-permit-review 기준 72개 법 누락) |
| 의제 그래프 845건 (`curated/consolidations/`) | 사업 카드 → 검토서로 이어 주는 판정 단계 없음 |
| 사업유형 체크리스트 8종 (`curated/checklists/`) | 스킬 2개(permit-law, civil-permit-review)가 따로 놂 |
| 인용 검사·위임 그래프 (`curated/lawcode/`) | 검증용 시나리오(정답셋) 없음 |
| civil-permit-review 스킬 초안 (루트, 미등록) | |

## 진행 방식

계획(master) → 작업(작업자) → 검증(check) 순서로 단계별로 진행한다.

- 작업자는 **자기 소유 경로만 수정**한다. 같은 작업 트리를 공유하므로 겹치면 안 된다.
- **커밋하지 않는다.** 커밋은 검증 후 master가 사용자 승인을 받아 한다.
- 끝나면 `docs/reports/<이름>-<단계>.md`에 결과·한계·다음 제안을 적고, 마지막 답변에 그 경로를 쓴다.
- 조문은 기억으로 쓰지 않는다. `laws/` 원문이나 법령 MCP(lifelaw/korean-law)로 확인한 것만 쓴다.
- 소유 경로 밖을 고쳐야 하면 고치지 말고 보고서에 "요청"으로 남긴다.

## 1단계 — 기반 정리 (병렬)

| 작업자 | 업무 | 소유 경로 |
|---|---|---|
| **project** | 법령 범위 확장 + 스킬 통합. ① civil-permit-review를 `.claude/skills/civil-permit-review/`로 옮기고 루트 사본 제거 ② 누락 법령 중 토목·항만·어항·공원·교통 핵심 법을 `data/law-list.tsv`에 추가하고 `scripts/sync.sh` 실행 ③ permit-law ↔ civil-permit-review 역할 분담을 두 SKILL.md에 명시 (진입점은 하나로) | `.claude/skills/**`, `civil-permit-review/`, `data/law-list.tsv`, `laws/`, `data/laws.json`, `data/consolidations.json`, sync가 재생성하는 `curated/consolidations/`·`curated/lawcode/` |
| **idea** | 별표(규모 기준) 데이터 구축. ① 별표 확보 방법 조사 (legalize-kr 포함 여부, law.go.kr, lifelaw MCP) ② 영향평가 대상 별표부터 구조화: 환경영향평가법 시행령 별표2·3·4(전략/환경/소규모), 자연재해대책법 시행령 별표1 ③ `curated/thresholds/`에 기계가 읽을 수 있는 형태(JSON) + 사람이 읽을 요약(md), 각 항목에 출처·시행일 기재 | `curated/thresholds/`, `scripts/build_thresholds.py`(필요시) |
| **check** | 검증 기반 구축 (구현과 독립). ① 가상 사업 시나리오 10건 작성: 사업 카드 + 정답(주된 인허가, 의제, 별도 인허가, 영향평가 대상 여부와 근거). 기존 체크리스트 유형 + 토목·항만·어항 섞어서. 정답의 근거 조문은 원문으로 확인 ② (project의 sync 완료 후 master가 지시) 기존 큐레이션 데이터 점검: `data/permits.json` 76건과 `curated/checklists/`의 인용 조문이 `laws/`에 실재하고 제목이 맞는지 | `tests/` |

## 2단계 — 판정 엔진 (배정 2026-12-16)

입출력 형식과 판정 원칙은 `docs/CONTRACT.md`. **엔진·스킬 담당은 `tests/scenarios/*.json`의 `expected`를 읽지 않는다.**
이번 단계에서는 아무도 `scripts/sync.sh`를 실행하지 않는다(check가 `laws/` 기준으로 점검 중).

| 작업자 | 업무 | 소유 경로 |
|---|---|---|
| **idea** | 판정 엔진. 카드(JSON) → CONTRACT 2절 출력(JSON+md). ① 규칙 데이터 `curated/rules/`: 사업유형 → 주된 인허가·의제 모조항, 행위·구역 → 별도 인허가 후보, 사업유형·시설 → 별표 노드 ② `scripts/lawcheck.py` (표준 라이브러리만) ③ 자기 예시 카드 5건 이상으로 시험 | `scripts/lawcheck.py`, `curated/rules/`, `curated/thresholds/` |
| **project** | 통합 스킬 `/lawcheck`. ① `.claude/skills/lawcheck/SKILL.md`: 문답으로 카드 작성 → 엔진 실행 → `확인_필요` 항목을 원문·별표·MCP로 확인 → 검토서 + 절차도(mermaid) ② 검토서 템플릿 ③ permit-law·civil-permit-review가 `curated/thresholds/`를 쓰도록 갱신하고 하위 스킬로 위치 정리. 엔진이 늦으면 CONTRACT 2절 형식의 가짜 출력으로 먼저 작성 | `.claude/skills/**` |
| **check** | ① 기존 데이터 점검(1단계 ②): `data/permits.json` 76건, `curated/checklists/` 인용 조문의 실재·제목·의제 분류. 1단계에서 찾은 4건 포함. **고치지 말고** 수정안을 보고 ② 시나리오 10건의 카드를 CONTRACT 1절 형식으로 바꿔 `tests/scenarios/cards/`에 둠(정답은 기존 파일에 유지) ③ 채점 스크립트 `tests/score.py`: 엔진 출력 vs expected, README 채점 규칙대로 | `tests/` |
| master | sync.sh 방어 코드(CRLF·python), README 갱신, CONTRACT 작성 — 완료 | `README.md`, `scripts/sync.sh`, `docs/` |

## 3단계 — 검증·보정 (배정 2026-12-16)

기준 채점(엔진 v1 × 시나리오 10건): **PASS 77 / FAIL 22**. FAIL 대부분은 엔진이 정답이 정해진 항목을 `확인 필요`로 둔 것(카드 이력 판독 방식 탓), 위험한 것은 S10 단정 오답 2건(구역 걸침). CONTRACT를 v2로 올렸다(구역별 면적, 관리청 정의, 이력 구조화, 원칙 6·7, CLI).

| 작업자 | 업무 | 소유 경로 |
|---|---|---|
| **idea** | 엔진 v2: CONTRACT v2 카드 읽기(v1 호환), 원칙 6(걸침)·7(평가 의제) 구현, 부분 의제 호(예: 개발행위허가 중 일부 호)의 범위를 `비고`에, 시나리오와 무관한 예시 카드를 v2로 갱신. 정답 격리 유지 | `scripts/lawcheck.py`, `curated/rules/`, `curated/thresholds/` |
| **project** | ① check-2 보고서 C절·B절대로 `curated/checklists/` 수정(의제 오분류 6건, 누락 4건, 삭제 조문). `data/permits.json` #68은 국가유산영향진단법 수록 전이므로 "삭제 조문·이관" 표시만 ② lawcheck SKILL.md를 실제 엔진 CLI(CONTRACT 4절)에 맞추고 예시 카드 1건으로 문답→엔진→검토서 전 과정 시험 | `.claude/skills/**`, `curated/checklists/`, `data/permits.json` |
| **check** | ① FAIL 22건 원인 분류: 엔진 결함 / 카드 정보 부족 / 정답 오류 / 데이터 문제. 특히 S05 주된 인허가 조문(제17조 대 제18조)과 S10 판정은 원문으로 재확인 ② 카드 10건을 CONTRACT v2로 갱신(구역별 면적, 이력 구조화) ③ idea·project 완료 후 재채점, `check_curated.py` 재실행 | `tests/` |

### 3단계 2차 (배정 2026-12-16)

엔진 v2 재채점: **PASS 85 / FAIL 14, 단정 오답 0**. 남은 FAIL 원인: 카드 정의 부족(해상 부지면적·세부유형) → CONTRACT v2.1로 해결, 엔진 정책(종속 판정·열거형 "해당 호 없음") → 원칙 8·9, 데이터(graph.json에 건축법 제11조제5항 누락, 매장유산 이관 법령 미수록).

| 작업자 | 업무 |
|---|---|
| **project** | ① `data/law-list.tsv`에 국가유산영향진단법 추가 → `scripts/sync.sh`(방어 코드 반영됨) → permits.json #68·체크리스트 00 근거 교체 ② `scripts/build_consolidation_graph.py`가 건축법 제11조제5항 같은 문형("받거나 신고를 한 것으로 보며")을 놓치는 원인 수정, 같은 이유로 빠진 다른 의제 조항 조사 → graph 재생성, 전후 조항 수 보고 (이 스크립트와 sync 산출물 소유) |
| **idea** | 엔진 v2.1: 세부유형, 구역 관할, 부지면적 정의(해상은 사유 표기), 원칙 8·9. 원칙 9의 "해당 호 없음" 선언은 원문 대조 근거를 규칙에 기록. project의 graph 재생성 후 selfcheck 재실행 |
| **check** | 두 작업 완료 후 카드 v2.1 갱신, 재채점, `check_curated.py` 재실행. 공장설립 승인(평가 협의 의제) 시나리오 S11 추가 |

완료 기준: 단정 오답 0, `check_curated.py` 문제 0, 남은 FAIL은 모두 원인과 사유가 기록됨. 통과하면 master가 커밋 범위를 사용자와 정한다.

## 진행 기록

- 2026-12-16 계획 수립, 1단계 배정
- 2026-12-16 1단계 완료: 법령 89개(+22, sync로 기존 98개 파일도 개정 반영), civil-permit-review 등록, 별표 4종 구조화(자동추출·검수 전), 시나리오 10건. 보고서 `docs/reports/*-1.md`
- 2026-12-16 2단계 완료: 엔진(규칙 19·트리거 25·평가 그룹 16), /lawcheck 스킬, 채점기·점검기. 데이터 점검에서 의제 오분류 6건·삭제 조문 인용 2건 발견
- 2026-12-16 3단계 배정 (CONTRACT v2)
- 2026-12-16 3단계 완료: 시나리오 11건 PASS 100 / FAIL 10, 단정 오답 0, check_curated 0건. 남은 FAIL 10건은 모두 보수적 `확인 필요`(엔진 정책 과잉·규칙 누락 9, 시행령 규모표 미구조화 1). 의제 조항 141개, 법령 90개
- 4단계 후보: 원칙 9 선언 보강(구역 지정형·교량·터널 누락 = 단정 오답 위험, check-3b 3.2), 보류 사유 원문 대조, 사업유형 `공장설립`, 국토계획법 시행령 제55조 규모표 구조화, 별표 1차 확장 8종, 별표 사람 검수, 2순위 법령
- 2026-12-16 사용자 결정: sync로 들어온 기존 법령 개정분(98개 파일)은 되돌리지 않고 반영한다. 모든 큐레이션·점검은 개정 후 laws/ 기준
- 2026-12-16 2단계 배정. 남은 과제: 자연재해대책법 시행령 laws/가 현행보다 한 버전 이전(idea 보고), 별표 1차 확장 후보 8종, 2순위 법령(수계 4법 등)
