# project 2단계 보고서 — 통합 스킬 /lawcheck

작성: project / 2026-12-16 / 커밋 없음, `sync.sh` 실행 없음, `tests/scenarios/*.json` 읽지 않음

## 요약

| 업무 | 결과 |
|---|---|
| `.claude/skills/lawcheck/SKILL.md` | 작성. 문답 → 엔진 → 확인 → 검토서·절차도 4단계 |
| 검토서 템플릿 | `.claude/skills/lawcheck/templates/review-report.md` |
| permit-law, civil-permit-review 갱신 | `curated/thresholds/`를 먼저 보도록 수정, 세 스킬 관계 명시 |
| 엔진 실행 검증 | **못 함.** `scripts/lawcheck.py`와 `curated/rules/`가 아직 없었다 |

## lawcheck 스킬 구조

- **문답(①)**: CONTRACT 1절 카드를 일상어 질문으로 채운다. 1차 질문은 시설·사업유형 / 입지 / 행위 / 시행자(결론을 가르는 값)이고 한 번에 최대 4개만 묻는다. 규모·단계·이력은 2차로 사업유형에 맞는 것만 묻는다. 모르는 값은 `null`로 두고, 1차가 채워지면 엔진을 돌려 `확인_필요`에서 필요한 값이 나오게 한다(질문에서 멈추지 않음). "길이 또는 면적" 기준이 불명이면 둘 다 묻고, 증설은 기존 규모·이력(합산용)을 묻는다.
- **엔진(②)**: `python scripts/lawcheck.py <카드.json>`. 엔진이 없거나 실패하면 수동 검토 경로(civil-permit-review/permit-law → `graph.json` → `thresholds/`)로 진행하고 검토서에 "엔진 미실행"을 밝히며 등급을 낮춘다.
- **확인(③)**: 카드 값 부족 → 사용자에게 모아서 질문 후 재실행 / 별표 항목 → `curated/thresholds/{id}.md·json`의 노드 `원문`과 같은 구간 `비고` / 조문 → `laws/` 원문과 `curated/lawcode/delegations.json` / 로컬에 없는 것 → lifelaw MCP. 토목·항만·어항 사업이면 civil-permit-review 3단계 A~G 점검표로 엔진 외 협의를 훑는다. 원문과 엔진이 어긋나면 원문을 따르고 검토서 10절에 쓴다.
- **출력(④)**: 템플릿 구조(결론·조건과 가정·주된 인허가·의제·별도 인허가·영향평가 판정표·비해당·절차도+단계표·확인 필요·엔진과 다른 점·인용 부록). 절차도는 mermaid `flowchart TD`, 분기·병행·점선(확인 필요)·범례 규칙과 예시 골격을 SKILL.md에 넣었다. 환경·재해 평가는 요청시기가 달라 한 상자로 묶지 않는다.
- CONTRACT 3절 판정 원칙 5개(단정은 근거 있을 때만, null이면 확인 필요, 근거 없는 줄 금지, 의제는 graph.json 호만, 자동추출 표시)를 SKILL.md에 그대로 옮겼다.

## 세 스킬의 관계 (각 SKILL.md 앞머리에 동일하게 명시)

```
lawcheck (사업 검토 진입점)
   ├─ permit-law          하위: 조문·데이터 조회, 사업 조건 없는 조문·의제 질문
   └─ civil-permit-review 하위: 토목·항만·어항 검토 지식(점검표 A~G, 자주 틀리는 지점), 단독 호출도 가능
```
이전 단계의 "진입점은 permit-law" 문구를 모두 바꿨다. description에도 반영했다.

## thresholds 우선 조회

- permit-law: 데이터 구조 표에 `curated/thresholds/` 행 추가, 조회 절차에 "영향평가 대상·규모 질문이면 먼저 thresholds, 자동추출 표시, 4종 외 별표는 MCP"(2-1) 추가. 의제 조항 수 표기도 74개에서 97개로 정정(1단계 sync 결과).
- civil-permit-review: 핵심 원칙 3과 4단계 조회 도구에 4종 id와 읽는 법, 로컬에 없는 별표(해양이용·해상교통·교통 등)의 구분을 추가.

## 한계와 주의

1. **엔진 실행 단계는 시험하지 못했다.** CLI 인자와 출력 경로는 CONTRACT에 없어서 `<카드.json>`과 `--help` 확인으로 적었다. `lawcheck.py`가 나오면 인자·출력 위치를 맞춰야 한다. 엔진 출력이 CONTRACT 2절과 다르면 SKILL.md ②③이 어긋난다.
2. 문답·검토서는 실제 사업 사례로 돌려 보지 않았다(정답셋 격리 때문에 시나리오를 읽지 않았고, 엔진도 없음). 3단계 채점 때 검토서 품질을 별도로 봐야 한다.
3. `thresholds/`는 자동추출본이고 조건 결합이 구조화돼 있지 않다. 스킬은 원문·비고 직접 읽기를 요구하지만, 이는 LLM 판단에 의존한다.
4. 한 `thresholds/` 노드가 다루지 못하는 평가(해양이용, 해상교통, 교통영향평가 등)는 MCP 조회에 의존한다. 엔진 `영향평가.기타`는 "별표 미구조화"로 나올 것으로 예상하고 스킬은 이를 ③ 4번으로 처리한다.
5. 카드 JSON 저장 위치는 저장소 밖(임시 폴더)으로 정했다. `tests/`·`curated/rules/examples/`를 건드리지 않기 위해서다.
6. permit-law가 `lawcheck`를 "호출"하는 규칙도 문서상 규칙일 뿐이라 자동 라우팅은 보장되지 않는다.

## 요청 (소유 경로 밖)

- `README.md` 구성 목록에 `.claude/skills/lawcheck/`(진입점)와 두 하위 스킬 관계 한 줄.
- 엔진 담당(idea): CLI 사용법(인자, 출력 경로, 형식 선택)과 출력 파일 위치를 확정하면 알려 주세요. SKILL.md ②를 맞추겠습니다.

## 다음 제안

- 엔진 완성 후 가짜 출력이 아닌 실제 출력으로 문답→검토서 전 과정을 예시 카드 1~2건에 시험하고 SKILL.md ②③ 보정.
- `thresholds/` 확장 시(별표 8종 후보) ③ 2번과 civil-permit-review 4단계의 "4종" 목록 갱신.
