# [부산 미분양과 아파트 가격 분석 1편] 부산시 비정형 행정 엑셀 60개월 수집·정규화 파이프라인 구축과 데이터 정합성 검증 (Feat. Python, DuckDB, lxml, pytest)

카테고리 : 데이터분석

---

## 들어가며

#### 왜 미분양 원표 데이터를 직접 수집·정규화해야 할까?

이전 시리즈였던 `[부산 아파트 가격 예측 1~3편]`에서는 공공데이터포털 Open API를 통해 정형화된 아파트 매매 실거래가 데이터를 수집하고, EDA와 머신러닝 회귀 모델(LightGBM, XGBoost, Random Forest 등)의 예측 성능을 비교해 보았습니다. 실거래가 예측 모델을 만들면서 자연스럽게 다음 질문으로 이어진 주제가 바로 **공급 충격과 미분양 재고가 신규 분양가 및 주변 기축 아파트 실거래가에 미치는 영향**이었습니다.

문제는 미분양 데이터의 형태와 공개 구조입니다. KOSIS(국가통계포털)나 2차 부동산 통계 사이트를 이용하면 시·군·구 단위의 월별 합계 숫자는 쉽게 얻을 수 있지만, 어느 생활권의 어떤 사업장·면적대에서 미분양이 발생했고 준공 전후로 어떻게 고착되는지 미시적인 패널 데이터를 얻을 수 없습니다. 반대로 지자체 홈페이지에 매월 올라오는 원본 엑셀 파일(`미분양주택 현황`)에는 업체별·주택형별 세부내역이 담겨 있지만, 보고서 출력용으로 작성된 **다중 병합 헤더, 서식 비대화, 작성자별 표기 불일치, 그리고 사업주체 요청에 의한 비공개 마스킹**이 뒤섞여 있어 단순 `pandas.read_excel()` 한 줄로는 시계열 분석용 데이터베이스를 구축할 수 없습니다.

#### 전체 연구 질문과 4단계(Phase 1~4) 분석 로드맵

이번 프로젝트의 핵심 연구 질문은 **"부산 전체 미분양이 줄어든 시기에도 어느 생활권에서 어떤 가격대의 아파트가 남았고, 이후 신규 분양과 주변 매매가격은 어떻게 움직였는가"**입니다. 전체 분석 파이프라인은 데이터 정합성 확보를 최우선으로 하여 4단계로 설계했습니다.

- **Phase 1 (본 포스팅)**: 부산시 미분양 원표 60개월(`2021-11`~`2026-10`) 자동 수집·고속 파싱, DuckDB 정규화 스키마 구축, 공식 총괄표 대비 공개 세부내역 3중 대사(Reconciliation) 및 `pytest` 기반 데이터 계약(Data Contract) 검증
- **Phase 2**: 청약홈 분양정보·경쟁률 API 및 국토부 아파트 매매 실거래가 API 결합, 반경 1~2km·준공 10년 이내 비교군 대비 분양가 프리미엄 산출 및 공급·가격·입지 가설 검정
- **Phase 3**: 미분양 급증 이벤트(상위 10% 충격월) 전후 3·6·12개월의 후속 분양 경쟁률 및 기축 반복거래 가격지수 변화율 비교(구·군 및 월 고정효과 모형 점검)
- **Phase 4**: 매월 신규 공표 및 정정 공지를 자동 감지하여 수집·검증·리포트를 단일 명령으로 갱신하는 재현 가능 로컬 대시보드 구축

이번 1편에서는 Phase 1에서 수행한 **비정형 공공 엑셀 수집·파싱 엔지니어링, 피처(Feature) 설계, 선택 편향 및 중도절단 통제 방법론, 그리고 자동화 정합성 테스트 구조**를 중심으로 정리해 보겠습니다.

![파이프라인 아키텍처](images/tistory_01_pipeline_schema.png)

---

## 데이터 수집 및 비정형 엑셀 파싱 엔지니어링

### 1. 공공 웹서버 수집 이슈 해결: 레거시 TLS 1.2 핸드셰이크와 정정본 우선 선택

데이터 원천은 부산광역시 주택정책과의 미분양주택 현황 게시판(`https://www.busan.go.kr/depart/absalesinfo`)입니다. 파이썬 `requests`로 자동 수집기를 구현할 때 세 가지 실무적인 기술 이슈를 먼저 해결해야 했습니다.

1. **OpenSSL 3.x 환경의 TLS 핸드셰이크 리셋 (`WinError 10054`)**: Python 3.12 이상에 탑재된 OpenSSL 3.x는 기본 보안 레벨(`SECLEVEL=2`)이 강화되어, 구형 암호수트나 로드밸런서 설정을 사용하는 일부 공공기관 서버 접속 시 핸드셰이크 단계에서 연결이 강제 종료됩니다. 세션 단위로 `DEFAULT:@SECLEVEL=1` 및 `TLSv1_2` 상한을 지정한 커스텀 `HTTPAdapter`와 지수 백오프 재시도(`Retry`)를 적용하여 해결했습니다.
2. **기본 검색 기간 필터 우회**: 게시판 접속 시 기본 검색 조건(`srchBeginDt`~`srchEndDt`)이 최근 1년으로 고정되어 있어 단순 페이지 순회만으로는 과거 자료가 조회되지 않습니다. 쿼리 파라미터의 날짜 범위를 `2020-01-01`~`2026-12-31`로 명시적으로 확장하여 최근 60개월(`2021-11`~`2026-10`) 게시물 60건을 누락 없이 탐색했습니다.
3. **결정론적 정정본 우선 채택과 멱등(Idempotent) 매니페스트**: 행정 통계는 사후에 `(정정)` 또는 `(수정)` 게시물이 올라오는 경우가 있습니다(실제 `2024-12`, `2025-06`, `2026-04`, `2026-05` 4건 확인). 동일 기준월에 복수 게시물이 존재할 때 `(정정 키워드 포함 여부, 게시일, 게시물 번호)` 순으로 우선순위를 부여하고, 수집된 모든 원본 바이너리의 `SHA-256` 해시를 `manifest.json`에 기록해 재실행 시 중복 트래픽과 데이터 변조를 방지했습니다.

```python
import ssl
from typing import Any
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

REVISION_KEYWORDS = ("정정", "수정", "재공표")


class LegacyTLSAdapter(HTTPAdapter):
    """공공기관 레거시 TLS 핸드셰이크(TLS 1.2 고정 및 SECLEVEL=1) 호환을 위한 어댑터."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0)
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


def select_best_post_for_month(candidates: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """동일 기준월 후보 게시물 중 정정본을 최우선 선택하고 대체된 이전 게시물 ID 이력을 반환한다."""
    def sort_key(post: dict[str, Any]) -> tuple[int, str, int]:
        rev_flag = 1 if any(k in post.get("title", "") for k in REVISION_KEYWORDS) else 0
        post_date = str(post.get("post_date", ""))
        post_id_int = int(post["post_id"]) if str(post.get("post_id", "")).isdigit() else 0
        return (rev_flag, post_date, post_id_int)

    ordered = sorted(candidates, key=sort_key, reverse=True)
    return ordered[0], [str(p["post_id"]) for p in ordered[1:]]
```

### 2. 한셀/엑셀 스타일 비대 병목 해결: `lxml` 기반 OOXML 직접 파싱 (360배 가속)

수집된 60개 `.xlsx` 파일(파일당 약 670KB, 830행 규모)을 표준 `openpyxl.load_workbook(data_only=True)`로 열었을 때 **파일 1개당 10.88초**(60개 기준 약 11분)가 소요되는 심각한 병목이 발생했습니다.

원인을 분석해 보니, 행정기관에서 한셀·엑셀 문서를 수년간 복사·편집하면서 내부 `xl/styles.xml`에 수만 개의 중복 셀 스타일(`cellXfs`)과 빈 행 서식이 누적되어 있었기 때문입니다. 원본 파일의 `SHA-256` 해시 무결성을 보존하기 위해 원본을 수정하지 않고, `.xlsx`(ZIP 아카이브) 내부의 `sharedStrings.xml`, 날짜 판별에 필요한 최소 `numFmtId` 인덱스, 그리고 `sheet*.xml`의 값 노드(`<v>`)와 병합 범위(`<mergeCells>`)만 `lxml.etree`로 직접 파싱하는 전용 리더(`src/xlsx_fast.py`)를 구현했습니다.

이 과정에서 반드시 처리해야 할 결정적인 디테일이 두 가지 있습니다.

- **후리가나 발음 노드(`<rPh>`) 배제**: 한글·한자 변환 이력이 남은 셀은 `sharedStrings.xml`의 `<si>` 내부에 본문 `<t>` 외에 발음 정보 `<rPh><t>...</t></rPh>`가 함께 들어 있어, 단순 `.iter("t")`로 텍스트를 합치면 문자열이 오염됩니다.
- **병합 영역 비좌상단 잔존 값 마스킹**: 작성자가 여러 행에 값을 복사해 둔 상태로 셀 병합(`E701:G711` 등)을 수행하면, 엑셀 화면에는 좌상단(`E701`) 값만 보이지만 내부 XML의 `E702`~`E711` 노드에는 이전 문자열이 그대로 남아 있습니다. `<mergeCell>` 범위를 순회하며 좌상단 외 좌표를 `None`으로 마스킹해야 `openpyxl` 및 실제 엑셀 가시 영역과 셀 단위로 100% 일치합니다.

```python
# 병합셀(<mergeCells>) 파싱 및 좌상단 외 잔존 XML 노드 마스킹 핵심 로직 (src/xlsx_fast.py)
merges: list[tuple[int, int, int, int]] = []
merge_cells_el = root.find(f"{{{NS_MAIN}}}mergeCells")
if merge_cells_el is not None:
    for mc in merge_cells_el:
        ref = mc.get("ref")
        if ref:
            min_col, min_row, max_col, max_row = range_boundaries(ref)
            merges.append((min_row, min_col, max_row, max_col))
            # 엑셀 표준과 동일하게 병합 영역 내 좌상단(min_row, min_col) 외 잔존 값은 None 처리
            for mr in range(min_row, min(max_row, len(rows)) + 1):
                row_list = rows[mr - 1]
                if not row_list:
                    continue
                for mc_col in range(min_col, min(max_col, len(row_list)) + 1):
                    if mr == min_row and mc_col == min_col:
                        continue
                    row_list[mc_col - 1] = None
```

적용 결과 단일 파일 로딩 시간이 **10.88초에서 0.03초로 약 360배 단축**되었고, 60개월 전체 파싱·대사·DB 적재·리포트 생성 파이프라인이 수 초 내에 완료됩니다. 또한 `pytest`에서 `openpyxl` 결과와 모든 셀을 1:1 대조하는 동치성 테스트를 통과시켜 정확성을 검증했습니다.

---

## 원본 데이터 구조 해부와 피처 엔지니어링 (Schema & Feature Engineering)

### 1. 원표 전수 조사에서 발견한 5가지 비정형 데이터 함정과 정제 규칙

60개월 원표를 전수 스캔하면서 단순 규칙 기반 파서가 실패하거나 통계를 왜곡시킬 수 있는 5가지 구조적 함정을 식별하고 정제 로직에 반영했습니다.

| 구분 | 원표에서 발견된 비정형 함정 | 발생 범위 | 파이프라인 정제 및 엔지니어링 처리 규칙 |
|---|---|---|---|
| **비교시점 혼재** | `총괄표` 우측 비교열(`H2:L2`)이 전월 말일이 아니라 **당월 15일 중간집계**로 작성되어 원표 `전월대비 증감` 열이 실제 월간 증감과 불일치 | 60개월 중 **25개월** (`2023-11`, `2024-06` 등) | 원표 증감 열은 감사 추적용(`raw_reported_diff`)으로만 보존하고, 실제 분석 피처(`diff_1m/3m/6m/12m`)는 월말 확정치 시계열 간 정확한 기준월 매칭 차분으로 재산출 |
| **행정구역 이원화** | `강서구` 행 아래에 `강서구(경자청)`(부산진해경제자유구역청) 행이 별도 분리 기재 | 60개월 전체 (`2021-11` 50호 등 실물량 존재) | 16개 기초지자체 표준 코드 체계 유지를 위해 `강서구`로 합산하되, 경자청 물량을 `fez_total_unsold`, `fez_after_unsold` 피처로 별도 보존 |
| **무표기 소계행** | `업체별현황`에서 8열 `'소계'` 라벨과 12열 `'규모별'`이 모두 비어 있는 상태에서 13~15열에 합계 수치만 기입된 행 존재 | `2023-11`~`2025-01` 및 `2026-10` 수영구 R641 등 | 주택형 행이 1개 이상 열린 상태에서 `Col 12 is None`이고 `Col 13~15` 수치만 존재하면 무표기 소계행으로 판별하여 2배 이중합산 원천 차단 |
| **시군구명 누락** | 앞 구·군의 `합계` 행 직후 다음 구·군 첫 사업장 행에서 3열 `시군구명` 기입을 누락하여 이전 구·군으로 오귀속 | `2026-02` 해운대구(R357), `2026-03` 수영구 등 | `after_district_total` 상태 플래그를 두어 구·군 `합계` 종료 직후 시군구 셀이 비어 있으면 표준 16개 구·군 순서로 자동 전이 및 경고 로깅 |
| **스캔 PDF 구간** | `총괄표`만 엑셀로 첨부되고 `업체별현황`은 텍스트 레이어가 없는 래스터 이미지 PDF(`words=0`)로만 게시 | `2024-03`~`2024-10` (**8개월**) | 노이즈가 큰 무리한 OCR 수치 추정을 배제하고, `PyMuPDF`로 텍스트 레이어 부재를 자동 판별해 `이미지PDF만_존재(정형결측)` 상태로 투명하게 분리 |

### 2. 개체 식별(Entity Resolution): `project_uid` 복합 해시 키 설계

시계열 패널에서 개별 사업장을 추적할 때 단지 표기명(`project_name`)만을 기본키로 쓰면 두 방향의 오류가 동시에 발생합니다.

1. **동명 이종 사업장 충돌(False Merge)**: 예를 들어 `삼한골든뷰`는 `부산진구 범전동 450`과 `금정구 부곡동 267-6` 두 곳에 별개 사업장으로 존재하고, `문현경동리인` 역시 `남구 문현동 1244`와 `산89-1` 별개 필지로 존재합니다.
2. **동일 사업장 표기 변이 분리(False Split)**: 같은 사업장이 월별로 `연수로 340/ 광안동 1027-8번지`와 `1027-8번지`처럼 도로명이 병기되거나, `가칭: 중흥S클래스`에서 `중흥S클래스`로 이름이 확정되거나, 담당자 오기로 분양승인일 일자(`2018-10-08` vs `2018-10-15`)가 흔들리는 사례가 확인되었습니다.

이를 해결하기 위해 도로명 접두어와 중복 법정동 토큰을 제거한 **핵심 지번/블록 토큰(`lot_token`) + 사업 차수(`phase_token`) + 분양승인 연도(`year_token`)** 조합의 정규화 해시 키(`project_uid`)를 설계했습니다.

```python
def build_project_uid(
    sgg: str, emd: str, address_detail: str, project_name: str, approval_date: str
) -> str:
    """동명 이종 단지는 분리하고 표기 변이·승인일자 오기는 동일 개체로 연결하는 복합 식별키 생성."""
    raw_part = address_detail.split("/")[-1] if "/" in address_detail else address_detail
    addr_norm = compact_str(raw_part)
    addr_norm = re.sub(r"(도시형생활주택|아파트|연립주택|다세대주택)", "", addr_norm)
    addr_norm = re.sub(r"[가-힣0-9]+(?:읍|면|동|가|리)(?=\d|산\d)", "", addr_norm)
    addr_norm = re.sub(r"(번지일원|번지외\d+필지|외\d+필지|번지|일원)$", "", addr_norm)

    block_match = re.search(r"([A-Za-z가-힣]*\d+\s*블록|[A-Za-z0-9\-]+BL)", addr_norm, re.IGNORECASE)
    if block_match:
        lot_token = block_match.group(1).upper()
    else:
        lot_match = re.search(r"(산?\d+(?:-\d+)?)", addr_norm)
        lot_token = lot_match.group(1) if lot_match else addr_norm[:20]

    phase_match = re.search(r"(\d+차)", project_name)
    phase_token = phase_match.group(1) if phase_match else ""
    year_token = approval_date[:4] if (approval_date and len(approval_date) >= 4) else "NOYEAR"

    raw_key = f"{sgg}|{lot_token}|{phase_token}|{year_token}"
    short_hash = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:10]
    return f"{sgg}_{lot_token}_{short_hash}"
```

### 3. DuckDB 정규화 데이터베이스 스키마 및 핵심 피처(Feature) 명세

단일 파일 기반의 인프로세스(In-process) OLAP 엔진인 **DuckDB**(`data/processed/busan_unsold.duckdb`)를 단일 진실 공급원(SSOT)으로 채택하고, 기준월(`ym`) 단위 트랜잭션(`DELETE WHERE ym IN (...)` 후 `INSERT`)으로 멱등 적재를 구현했습니다. 적재 완료된 6개 테이블의 볼륨은 다음과 같습니다.

```text
=== DUCKDB TABLE SUMMARY ===
raw_files              : rows=    83, cols=17  | PK=(ym, file_role)
district_monthly       : rows= 1,020, cols=24  | PK=(ym, sgg)             # 60개월 x 17(시합계+16구군)
project_monthly        : rows= 2,917, cols=30  | PK=(ym, record_seq)      # 최근 36개월 중 정형확보 28개월
project_unit_monthly   : rows=12,296, cols=13  | PK=(ym, project_uid, unit_seq)
project_master         : rows=   127, cols=19  | PK=(project_uid)
reconciliation_monthly : rows= 1,020, cols=23  | PK=(ym, sgg)
```

분석 및 후속 Phase 2~3 모델링에 사용되는 주요 피처(Feature) 정의는 아래 표와 같습니다.

| 소속 테이블 | 피처명 (Column) | 타입 | 정의 및 엔지니어링 의도 |
|---|---|---|---|
| `district_monthly` | `total_unsold` | `INTEGER` | 각 기준월 말일 공식 민간분양 미분양 주택 수 (단위: 호) |
| `district_monthly` | `before_completion_unsold` | `INTEGER` | 준공 전(미준공) 미분양 = `total_unsold - after_completion_unsold` |
| `district_monthly` | `after_completion_unsold` | `INTEGER` | 준공 후 미분양 (입주 개시 후 미소진 재고, 이른바 악성 미분양) |
| `district_monthly` | `area_le40` ~ `area_gt85` | `INTEGER` | 전용면적 4구간(`≤40㎡`, `40~60㎡`, `60~85㎡`, `>85㎡`)별 전체 및 준공 후 물량 |
| `district_monthly` | `comparison_basis_type` | `VARCHAR` | 원표 비교열 유형 (`prev_month_end` vs `mid_month_15th`) 식별 플래그 |
| `district_month.csv` | `diff_1m / 3m / 6m / 12m` | `INTEGER` | 월말 확정치 시계열 매칭으로 계산한 1·3·6·12개월 순증감 파생 피처 |
| `project_monthly` | `is_disclosed` | `BOOLEAN` | 세부내역 공개 여부 (`FALSE`인 비공개 행은 단지명·물량을 `NULL`로 유지) |
| `project_monthly` | `housing_type_check` | `VARCHAR` | 원문 주석 기반 주택유형 확인 등급 (`아파트_표기확인`, `비아파트_확인`, `주택유형_미명시`) |
| `project_monthly` | `completion_status` | `VARCHAR` | 사업장 준공 상태 표준화 (`준공` / `미준공`) |
| `project_unit_monthly` | `area_sqm`, `area_bucket` | `DOUBLE`, `VARCHAR` | 주택형 표기(`84.9357`, `49A(49.20㎡)` 등)에서 정규식으로 추출한 전용면적 수치 및 구간 |
| `project_master` | `tracking_status` | `VARCHAR` | 시계열 추적 상태 (`현재미분양_진행중`, `현재표기재_잔여0호`, `완판확인_0호관측후이탈`, `표이탈_완판미확인`) |
| `reconciliation_monthly` | `disclosure_rate_pct` | `DOUBLE` | 구·군별 사업장 공개율(%). 공식 합계가 0호일 때 `NULL` 처리 |

---

## 데이터 분석 및 정합성 검증 방법론 (Analytical Methodology)

### 1. 3중 대사(Tri-way Reconciliation)와 핵심 파생 지표 수식 정의

본 분석에서는 구·군 $i$, 기준월 $t$에 대해 `총괄표` 공식 합계($O_{i,t}$), `업체별현황` 시트 하단 구·군 합계행($S_{i,t}$), 그리고 개별 공개 사업장($j \in \mathcal{D}_{i,t}$)의 합계($D_{i,t}$)를 3중으로 대사합니다.

1. **공개 사업장 합계($D_{i,t}$) 및 미확인·비공개 물량($U_{i,t}$)**:
   $$D_{i,t} = \sum_{j \in \mathcal{D}_{i,t}} y_{j,t}, \qquad U_{i,t} = O_{i,t} - D_{i,t}$$
   여기서 $y_{j,t}$는 공개 사업장 $j$의 당해월 말 미분양 세대수입니다. 원표 두 시트의 공식 수치가 일치($O_{i,t} = S_{i,t}$)하고 파서에 이중 합산이 없다면 모든 $(i, t)$에서 $U_{i,t} \ge 0$ 불변식이 성립해야 합니다.

2. **사업장 세부내역 공개율($R_{i,t}$)**:
   $$R_{i,t} = \begin{cases} \dfrac{D_{i,t}}{O_{i,t}} \times 100 & \text{if } O_{i,t} > 0 \\[8pt] \text{NULL} & \text{if } O_{i,t} = 0 \end{cases}$$
   공식 미분양이 `0호`인 구·군(예: 중구)에서 분모가 0이 되어 `0%`(전량 비공개와 혼동)나 `100%`로 왜곡되는 것을 막기 위해 명시적으로 `NULL`(결측)을 반환합니다.

3. **준공 후 미분양 비중($P_{i,t}$) 및 $k$-개월 확정치 순증감($\Delta_k O_{i,t}$)**:
   $$P_{i,t} = \frac{O_{i,t}^{\text{after}}}{O_{i,t}} \times 100 \quad (O_{i,t} > 0), \qquad \Delta_k O_{i,t} = O_{i,t} - O_{i, t-k} \quad (k \in \{1, 3, 6, 12\})$$
   앞서 확인한 당월 15일 중간집계 오류를 배제하기 위해 단순 행 시프트(`shift(k)`)가 아닌 정확한 연월 인덱스($t - k$) 매칭으로만 $\Delta_k O_{i,t}$를 계산합니다.

### 2. 비임의 결측(MNAR)에 따른 선택 편향과 우측 중도절단(표 이탈) 통제

아래 진단 차트는 최근 36개월(`2023-11`~`2026-10`) 동안의 공식 미분양 총량과 공개 세부내역 합계의 괴리(좌측), 그리고 `2026-10` 기준 구·군별 준공 후 비중과 공개율의 결합 분포(우측)를 보여줍니다.

![공식 총량 vs 공개 합계 괴리 및 구군별 공개율 분포](images/tistory_02_eda_diagnostics.png)

데이터 분석 방법론 관점에서 이 그래프는 세 가지 중요한 통계적 시사점을 줍니다.

- **비임의 결측(MNAR, Missing Not At Random)과 선택 편향**: `2024-02`까지는 공식 총량과 공개 합계가 일치(공개율 100%)했으나, 미분양이 급증하기 시작한 `2024-03` 이후 사업주체 비공개 요청이 확산되면서 `2026-10` 현재 공개율은 **20.1%(공개 1,332호 / 공식 6,625호)**까지 하락했습니다. 특히 대규모 신규 분양 단지일수록 브랜드 이미지 관리를 위해 비공개를 요청할 확률이 높으므로 결측 메커니즘이 MNAR에 해당합니다. 따라서 공개된 소규모 단지 표본만으로 구·군 전체 분양가 수준이나 평균 소진 속도를 추정하면 심각한 선택 편향(Selection Bias)이 발생합니다.
- **우측 중도절단(Right-Censoring)과 표 이탈 분류**: 시계열 추적 중 공개 명단에서 사라진 단지를 일괄 '완판'으로 처리하는 것은 흔한 분석 오류입니다. 본 파이프라인은 생존 분석의 중도절단 개념을 적용해, 직전 관측 잔여량이 `0호`에 도달한 뒤 이탈한 단지만 `완판확인_0호관측후이탈`(35곳)로 확정하고, 잔여량이 양수($y_{j, t_{\text{last}}} > 0$)인 상태에서 사라진 22개 단지(예: `테넌바움 294`, `e편한세상 송도 더퍼스트비치`, `중앙하이츠 더힐`)는 비공개 전환 가능성이 있으므로 `표이탈_완판미확인`으로 분리했습니다.
- **재고 감소분의 식별 한계(Identification Problem)**: 미분양은 월말 재고(Stock) 변수이므로 특정 월의 급감($\Delta_1 O_{i,t} \ll 0$, 예: `2026-09` 부산진구 `-529호`)이 관측되더라도 이를 전량 일반 수분양자 계약 유량(Flow)으로 동일시하지 않습니다. 임대 전환, 일괄 매각, 공공 매입, 통계 정정 가능성을 열어두고 Phase 2 외부 거래·등기 데이터와 교차 검증하기 전까지 판단 유보 영역으로 관리합니다.

### 3. 데이터 계약(Data Contract) 기반 자동화 검증 (`pytest` 15개 항목)

데이터 파이프라인이 매월 갱신될 때 파서 회귀나 원표 이상치를 즉시 포착하도록 `tests/test_phase1.py`에 15개의 데이터 계약(Data Contract) 테스트를 작성했습니다.

- **공간 합계 불변식**: 60개월 전 기간 $\sum_{i=1}^{16} O_{i,t} = O_{\text{부산}, t}$ 및 4개 면적 구간 합계 일치 검증 (이 테스트를 통해 `2024-12(수정)` 원표에서 부산시가 해운대구 준공 후 `'계'`만 `105→99호`로 줄이고 면적 셀은 `105호`로 남긴 원표 아티팩트를 정확히 분리해 냈습니다).
- **범위 및 이중 합산 불변식**: $0 \le O_{i,t}^{\text{after}} \le O_{i,t}$, 주택형 합계와 사업장 소계의 1:1 정합성, $D_{i,t} \le \max(O_{i,t}, S_{i,t})$ 검증.
- **원칙 준수 테스트**: 비공개 행(`is_disclosed = FALSE`)의 단지명·물량 `NULL` 유지 검증, 0분모 공개율 `NULL` 검증, 잔여량 양수 이탈 단지의 완판 미분류 검증, 재실행 멱등성 검증.

```text
$ pytest -v
============================= test session starts =============================
platform win32 -- Python 3.13.5, pytest-9.1.1
collected 15 items

tests/test_phase1.py::test_reference_snapshot_intact PASSED              [  6%]
tests/test_phase1.py::test_60m_district_completeness_and_no_missing_months PASSED [ 13%]
tests/test_phase1.py::test_16_districts_sum_equals_city_total PASSED     [ 20%]
tests/test_phase1.py::test_after_completion_bounds_and_area_sum PASSED   [ 26%]
tests/test_phase1.py::test_no_duplicate_keys PASSED                      [ 33%]
tests/test_phase1.py::test_no_double_counting_units_vs_subtotals PASSED  [ 40%]
tests/test_phase1.py::test_zero_denominator_disclosure_rate PASSED       [ 46%]
tests/test_phase1.py::test_redacted_projects_never_estimated PASSED      [ 53%]
tests/test_phase1.py::test_revision_post_priority PASSED                 [ 60%]
tests/test_phase1.py::test_project_disappearance_not_assumed_sold_out PASSED [ 66%]
tests/test_phase1.py::test_same_name_different_sites_separated PASSED    [ 73%]
tests/test_phase1.py::test_36m_missing_detail_months_documented PASSED   [ 80%]
tests/test_phase1.py::test_reference_examples_and_202610_match PASSED    [ 86%]
tests/test_phase1.py::test_fast_xlsx_matches_openpyxl PASSED             [ 93%]
tests/test_phase1.py::test_idempotent_rerun_and_reports_exist PASSED     [100%]

============================= 15 passed in 26.29s =============================
```

---

## 탐색적 데이터 분석(EDA) 핵심 쿼리 결과 요약

정규화된 DuckDB 테이블을 대상으로 SQL 집계를 수행하면 부산 미분양의 구조적 이질성을 즉시 추출할 수 있습니다.

```sql
SELECT
    d.sgg,
    d.total_unsold,
    d.after_completion_unsold AS after_unsold,
    ROUND(d.after_completion_unsold * 100.0 / NULLIF(d.total_unsold, 0), 1) AS after_pct,
    d.total_unsold - d_prev12.total_unsold AS yoy_diff,
    d.area_gt85,
    r.disclosed_total,
    r.unverified_total,
    r.disclosure_rate_pct
FROM district_monthly d
JOIN reconciliation_monthly r ON d.ym = r.ym AND d.sgg = r.sgg
LEFT JOIN district_monthly d_prev12 ON d.sgg = d_prev12.sgg AND d_prev12.ym = '2025-10'
WHERE d.ym = '2026-10'
ORDER BY d.is_city_total DESC, d.total_unsold DESC;
```

위 쿼리와 시계열 테이블에서 도출된 `2026-10` 기준 핵심 정량 지표는 다음과 같이 요약됩니다.

1. **전체 재고 감소와 준공 후 재고의 디커플링**: 부산 전체 미분양은 `2021-11` 976호 → `2026-04` 고점 8,654호 → `2026-10` **6,625호**로 최근 6개월간 `-2,029호` 감소했으나, 준공 후 미분양은 **2,552호(38.5%)**로 전월 대비 `+97호` 역행 증가했습니다.
2. **기저 효과와 지역 집중도 분해**: 전년 동월 대비 부산 전체 감소분(`-1,415호`)은 `부산진구(-2,011호)` 단일 지역의 감소가 만든 착시이며, 부산진구를 제외한 나머지 15개 구·군 합계는 전년 대비 **`+596호` 순증**(`강서구 +675호`, `사상구 +623호`, `남구 +123호` 등)했습니다.
3. **지역별 3대 군집 유형**:
   - **신규 공공택지 미준공형(`강서구`)**: `1,109호` 전량이 준공 전 물량(준공 후 `0%`)이나 공개율이 `0.5%`로 극히 낮아 청약홈 전체 공고 기반의 외부 결합이 필수적임.
   - **준공 후 장기 고착형(`동구·금정구·사하구·서구`)**: 동구(`543호`, 준공 후 `100%`), 금정구(`375호`, 준공 후 `82.4%`), 사하구(`285호`, 준공 후 `80.3%`) 등 중소형(`40~85㎡`) 준공 후 재고가 수년째 체류 중임.
   - **상급지 대형 평형 총액 저항형(`해운대구·수영구`)**: 부산 전체 `85㎡ 초과` 대형 미분양(`961호`) 중 해운대구(`406호`), 수영구(`358호`), 강서구(`154호`) 3곳이 **95.5%**를 점유함.

---

## 마무리 및 다음 단계 (Phase 2 예고)

이번 1편에서는 비정형 행정 엑셀로 배포되는 부산광역시 미분양주택 현황 60개월 원표를 수집·고속 파싱하여 DuckDB 정규화 데이터베이스로 구축하고, 3중 대사와 15개 데이터 계약 테스트를 통해 분석 가능한 품질 수준으로 정제하는 데이터 엔지니어링·방법론 과정을 정리했습니다.

공공 데이터를 다루다 보면 모델링 알고리즘을 고르기 이전에 **원표의 비교 시점 정의 불일치(당월 15일 vs 전월 말일), 병합 셀 내부의 잔존 데이터, 비공개 요청에 따른 비임의 결측(MNAR), 표 이탈 개체의 중도절단 처리**에서 분석의 신뢰도가 결정된다는 점을 다시 한번 확인할 수 있었습니다.

다음 2편(Phase 2)에서는 이번에 구축한 `busan_unsold.duckdb`에 **청약홈 분양정보·경쟁률 Open API**와 **국토교통부 아파트 매매 실거래가 상세 API**를 결합할 예정입니다. 공개율이 낮은 구·군의 선택 편향을 통제하기 위해 청약홈 최초 분양 전체를 비교 모집단으로 두고, 공고일 직전 6개월·반경 1~2km·전용면적 ±5%·준공 10년 이내 기축 비교군 대비 전용㎡당 분양가 프리미엄이 실제 미분양 발생과 어떤 정량적 관계를 보이는지 검정해 보겠습니다.

다음 포스팅을 기대해 주세요.

---

## 함께 보면 좋을 글

* [부산 아파트 가격 예측 1편] 2020-2024 부산 남구 실거래 데이터 분석 및 시각화
  https://uincity.tistory.com/320
* [부산 아파트 가격 예측 3편] 부산 남구 아파트 실거래가 예측: 머신러닝 모델 비교와 분석
  https://uincity.tistory.com/322
* [일반 독자용 요약 포스팅] 부산 아파트 미분양 현황 1차 분석 (열심남의 부산데이터분석 - 네이버 블로그)
  https://blog.naver.com/uuincity
* 부산광역시 주택건축국 미분양주택 현황 공표 게시판
  https://www.busan.go.kr/depart/absalesinfo
* 국토교통부 통계누리 미분양주택현황보고 메타데이터
  https://stat.molit.go.kr/portal/cate/statMetaView.do?hRsId=32

태그: 데이터분석, 파이썬데이터분석, DuckDB, 데이터엔지니어링, 부산미분양, 부동산데이터분석, 전처리, pytest, 시계열패널데이터
