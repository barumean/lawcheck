# 외부 API 정리 (master 관리)

인증키는 저장소 루트의 `.env`에만 둔다. `.env`는 `.gitignore`에 들어 있어 커밋되지 않는다. 키 값을 코드·보고서·채팅에 쓰지 않는다.

| `.env` 변수 | 서비스 | 상태 |
|---|---|---|
| `info_arLandUseInfoService_api` | 공공데이터포털 국토교통부_토지이용규제정보서비스 | **발급·호출 확인(2026-12-16)** |
| `VWORLD_KEY` (예정) | 브이월드 오픈API (지오코더·연속지적·토지이용계획 속성) | **미발급** — 주소 → 필지 → 지역·지구 조회에 필요 |

## 1. 토지이용규제정보서비스 (`arLandUseInfoService`) — 명세 `info_arLandUseInfoService.pdf`

**무엇을 주는가:** 시군구 + 지역지구 코드 + 토지이용행위(예: 주택, 공장)를 넣으면 그 지역·지구에서 그 행위가 **가능한지와 조건**을 준다. 필지(주소)를 넣어 그 땅의 지역·지구를 알려 주는 API가 **아니다.**

| 기능 | URL | 입력 | 출력 |
|---|---|---|---|
| 행위제한정보 | `http://apis.data.go.kr/1613000/arLandUseInfoService/DTarLandUseInfo` | `serviceKey`, `areaCd`(시군구코드), `ucodeList`(지역지구코드, 예 UQA430), `landUseNm`(행위명) | `UNAME`(지역지구명), `UCODE`, `actRegList{ACT_NM 행위, REG_NM 가능여부, QNODE_CONDS 조건·예외, luInfoList{NODE_DESC, LU_REF_LAW_NM1~3 참조 법령조항, DEF_REF}}` |
| 토지이용행위 조회 | `…/arLandUseInfoService/DTsearchLunCd` | `serviceKey`, `pageNum`, `numOfRows`, `landUseNm` | `LUN_NM`, `LUN_CD` |

- 지역지구 코드표: https://www.code.go.kr/stdcode/normalCodeL.do?codeseId=00316
- 오류: 3 NODATA, 10 잘못된 파라미터, 11 필수 파라미터 없음.
- **키 사용법(확인됨):** `.env`의 값은 인코딩된 키다. `urllib.parse.unquote()`로 푼 뒤 `quote(…, safe='')`로 다시 인코딩해 `serviceKey=`에 넣으면 200 OK. 그대로 넣으면 403.
- 응답은 XML이며 한글이 EUC-KR로 올 수 있다(UTF-8로 디코딩하면 깨짐) — 응답 헤더/선언 확인 후 디코딩.

**쓰임새:** 주소 자동조회로 지역·지구를 알아낸 **다음 단계**. "이 용도지역에서 근린생활시설 건축이 가능한가, 조건은?"을 법령·조례 근거와 함께 보여 준다. 스크리닝의 "확인사항"을 구체화하거나 유료 버전 심층 분석에 쓴다.

## 2. 주소 → 필지 → 지역·지구 (아직 키 없음)

- 공공데이터포털의 `1611000/nsdi/LandUseService/attr/getLandUseAttr`(토지이용계획 속성)는 호출 결과 **"해당 오픈API 서비스가 없거나 폐기됨"**(2026-12-16 확인). 브이월드로 옮겨진 것으로 보인다.
- 따라서 필지별 지역·지구 조회는 **브이월드 인증키**가 필요하다(`scripts/landuse_lookup.py`가 이미 이 방식으로 작성됨, 실제 응답으로 보정 필요). 절차는 `docs/reports/idea-s3.md` §5.

## 3. 구현 상태와 확인 결과 (idea, S5 추가)

`scripts/landuse_lookup.py`가 저장소 루트 `.env`를 직접 읽는다(환경변수가 이미 있으면 그쪽이 우선, 값은 출력하지 않음). 변수: `info_arLandUseInfoService_api`, `JUSO_KEY`, `VWORLD_KEY`(+`VWORLD_DOMAIN`). 공급자 선택은 `ADDR_PROVIDER`(auto|juso|vworld)·`LANDUSE_PROVIDER`(auto|eum|vworld).

**행위제한 API 실제 응답에서 확인한 것(2026-12-16, 시군구 11110 · UQA430):**
- 명세 예시값 `landUseNm=주택`은 `검색결과 없음`(`NODE_DESC`)이 온다. **행위명은 `DTsearchLunCd`가 주는 `LUN_NM`과 정확히 같아야 한다**(예: `단독주택`, `공장`, `창고`, `제1종 근린생활시설`). 같은 `총건수 1`이어도 규정이 없으면 비어 있는 `actRegList`만 온다.
- 조건 설명(`QNODE_DESC`)은 `<item>` 안이 아니라 `<items>` 아래 형제 `<QnodeCond>`에 오고, `actRegList/QNODE_CONDS/RNUM`과 같은 `RNUM`으로 이어진다.
- 응답 본문은 UTF-8이었다(EUC-KR 대비 디코딩은 구현해 둠). 본문에 서비스키는 들어 있지 않다.
- 지역지구코드표 전체(1,215개)는 `curated/screening/ucode-table.json`에 저장했다(출처: 행정표준코드관리시스템). 토지이용계획에서 나온 지역지구 이름이 코드표 이름과 **정확히 같을 때만** 코드로 바꾼다.

**도로명주소(JUSO_KEY)·토지이용계획정보:** 키·명세가 아직 없어 호출 못 함. 도로명주소 검색 API는 알려진 응답 필드(`admCd`, `mtYn`, `lnbrMnnm`, `lnbrSlno`)로 PNU를 조립하도록 작성했으며 가정이다.

### 3-1. 토지이용계획 '저촉여부' 해석과 지목 해석 방침 (idea, S6b)
- **접함**: `cnflcAtNm`이 `접함`(필지가 지역지구에 닿아 있음)이어도 `포함`·`저촉`과 같이 **해당(예)**으로 본다. 이 도구는 빠짐 방지가 우선이고, 접함은 경계·인접 규제가 실제로 적용될 수 있어 '아니오'로 두면 법을 놓칠 수 있다. 대가로 이웃 땅의 지역지구(예: 산지 접함, 일반상업 접함)가 근거에 함께 올라 과다 해당이 생길 수 있다 — 근거 문자열에 `(접함)`을 붙여 구분한다. 바꾸려면 `zone-map.json`의 `해당_저촉여부`에서 `접함`을 뺀다.
- **농지**: 농지법 제2조제1호가목은 지목을 불문하고 실제 경작지로 이용되는 토지를 농지로 본다. 그래서 지목 전·답·과=예, 대·공장용지·학교용지 등 시설 부지=아니오, 잡종지·임야·목장용지·구거·유지·양어장·제방·하천=모름. 지목을 못 얻으면(JUSO만 쓰고 VWorld 키가 없을 때) 농업진흥지역이 아닌 한 모름. 산지도 같은 틀.
- **공원·녹지·하천**: 도시공원법 제15조·제35조 세분 이름(근린공원, 완충녹지 등)은 `입지.도시공원_녹지`와 `입지.도시계획시설부지`를 예로, 코드 UQW1xx의 `하천`은 도시·군계획시설로 보고 `입지.하천구역`은 모름(하천법 제10조 결정 구역과 같다고 단정 못 함).
