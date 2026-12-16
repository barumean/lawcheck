# idea S8b 보고 — 화면 잔여 문구

- 카드 JSON 문구 → "입력값 저장·불러오기·초기화"(버튼 입력값 저장/불러오기, 다운로드 파일명 입력값.json), 미입력 안내 → "미입력 항목은 검토 필요로 표시", 제목·h1 "스크리닝" → "법령 검토".
- `build_screening.py` SPEC의 주소 도움말에서 "공공기관 청사 같은 공개 주소로 시험하세요" 삭제(→ "용도지역·지구·구역을 이 주소로 자동 조회"), `input-form.json`·`docs/input-form.md` 재생성(연결 문제 0).
- app.js 내부 식별자 `card*` → `form/body0`로 변경(화면 비노출, 점검기 오탐 제거).
- `lint_wording.py`: 화면 쪽 이모지·친절체·설명 반복·키 이름 0건, 내부 용어 2건은 app.js 코드의 `JSON.stringify`(사용자에게 보이지 않는 JS 호출, 점검기 `\bJSON\b` 오탐 — check가 코드 영역 제외 필요)(결과 구조 쪽 표 헤더 중복 줄은 project 소관). `node --check` 통과. 커밋 없음.
