# [부산 미분양과 아파트 가격 분석 2편] 청약홈·실거래가·GIS 공간 매칭을 통한 분양가 프리미엄 산출과 미분양 원인 가설 검정 (Feat. Python, DuckDB, Haversine, pytest)

카테고리 : 데이터분석

---

## 들어가며

#### 왜 공개된 미분양 명단만으로는 발생 원인을 추정할 수 없을까?

지난 `[부산 미분양과 아파트 가격 분석 1편]`에서는 부산광역시 주택정책과의 비정형 행정 엑셀 60개월 치(`2021-11`~`2026-10`)를 `lxml` 기반 고속 파서로 정규화하여 DuckDB 단일 진실 공급원(SSOT)을 구축했습니다. 이때 3중 대사(Reconciliation)를 통해 확인한 가장 중요한 통계적 제약은 **사업주체 요청에 의한 비임의 결측(MNAR, Missing Not At Random)**이었습니다. `2026-10` 기준 부산 공식 미분양 `6,625호` 가운데 사업장명과 잔여 세대수가 공개된 물량은 `1,332호(20.1%)`뿐이며, 강서구(`0.54%`)·해운대구(`7.63%`)·수영구(`10.52%`)·남구(`11.94%`) 등 핵심 생활권일수록 공개율이 낮았습니다.

만약 공개된 미분양 사업장만 표본으로 삼아 회귀식이나 분류 모델을 적합하면 심각한 **표본 선택 편향(Sample Selection Bias)**이 발생하고, 반대로 공개 명단에 보이지 않는 분양 단지의 잔여 물량을 일괄 `0호(완판)`로 대체(Zero-Imputation)하면 공개율이 낮은 지역일수록 완판 확률이 높게 왜곡됩니다.

#### Phase 2의 분석 설계 원칙과 결합 아키텍처

이 문제를 통제하기 위해 2편(Phase 2)에서는 비교 모집단(Population)을 부산시 공개 명단이 아닌 **한국부동산원 청약홈의 최초 아파트 분양공고 전수**로 재정의하고, 다중 이종 공공 데이터를 결합해 공급·가격·상품입지·급감월 4대 가설을 검정하는 엔지니어링 파이프라인을 구축했습니다.

- **모집단 정의와 비최초 공급 분리**: 청약홈 공고 `135건(706개 주택형)` 중 무순위·임의공급·보류지·임대 후 분양전환 잔여 공고(`6건`) 및 기준월(`2026-10`) 이후 신규 공고(`8건`)를 분리하여, 기준월까지의 **순수 최초 분양 `121건(657개 주택형)`**만 분석 분모로 고정했습니다.
- **시계열 정합성(Point-in-Time)과 해제·잠정 통제**: 국토부 아파트 매매 실거래 `183,442행`(`2021-01`~`2026-12`)에서 계약 해제(`11,235행`)를 100% 배제하고, 부동산 거래신고법상 30일 신고 기한이 닫히지 않은 최근 구간(`4,015행`)에 잠정(`is_provisional=True`) 플래그를 부여해 현재 시세 비교에서 오염을 차단했습니다.
- **공간 정밀도 등급(Coordinate Precision Tier) 게이팅**: 국토부 GIS 단지 마커(`4,229개`)에 192개 법정동 표준 코드 사전을 결합하고 OSM 폴리곤·도로망 및 도시철도·광역전철 `155개 역` 좌표를 통합하여 유효 실거래의 **`95.8%(165,034건)`**에 필지·건물 단위의 정밀 좌표를 부여했습니다. 좌표가 도로 중심이나 법정동 대표점 수준에 그친 공고는 반경 1km 시세 비교를 강행하지 않고 `위치정밀도부족_유보`로 명시 분리했습니다.

![Phase 2 파이프라인 아키텍처](images/tistory_01_pipeline_schema.png)

---

## 다중 원천 데이터 수집 및 스키마·피처(Feature) 설계

### 1. 5종 외부 원천 데이터 결합과 전처리 규칙

각 원천 데이터는 관측 단위(Granularity)와 시점 속성(유량 vs 저량)이 서로 다르므로, 조인 이전에 행의 단위와 결측 의미를 먼저 일치시켜야 합니다.

| 데이터 원천 | 수집 규모 및 기간 | 기본 행 단위 (Grain) | 핵심 파생 피처 및 전처리 규칙 |
|---|---|---|---|
| **청약홈 분양정보·경쟁률** | 공고 `135건` / 주택형 `706행` (`2022-03`~`2026-12`) | `pblanc_no`, `(pblanc_no, housing_type)` | `is_initial_supply`(비최초 6건 분리), `sale_timing_type`(입주예정월-공고월 $\le 12$개월 후분양 판별), `price_per_excl_sqm_manwon`(최고가 기준 전용㎡당 분양가), `subscription_shortfall_cnt`(일반공급 청약 미달 세대수) |
| **국토부 아파트 매매 실거래** | 원표 `183,442행` (`2021-01`~`2026-12`, CP949 CSV 6종) | 개별 매매 계약 1건 | `is_cancelled`(`해제사유발생일 != '-'` 11,235건 배제 $\rightarrow$ 유효 `172,207건`), `is_provisional`(신고 미완료 4,015건 분리), `price_per_sqm_manwon` |
| **국토부 GIS·OSM·도시철도** | GIS 마커 `4,229단지` / 법정동 코드 `192개` / OSM 건물 `6,842` / 철도역 `155역` | `(sgg, emd, bonbun, bubun, complex_name)` | `coord_precision`(8단계 정밀도 등급), `nearest_station_dist_m`(최근접 도시철도·광역전철 역 Haversine 직선거리) |
| **KOSIS 주택총조사·국토부 준공** | 구·군 주택 재고 `17행`(`DT_1JU1501`), 부산 월별 준공(`hRsId=468`) | `sgg` (16개 구·군 + 시 합계) | `housing_total_2025`(재고 1천 호당 표준화 분모), `net_apt_change_2025`(연간 아파트 재고 순증), 부산 12개월 실제 준공 `14,116호` |
| **부산시 미분양 (Phase 1 DB)** | 총괄 `1,020행` / 사업장 `2,917행` / 주택형 `12,296행` / 마스터 `127행` | `(ym, sgg)`, `(ym, project_uid)` | 월말 확정 저량(Stock), 준공 전$\rightarrow$준공 후 상태 전환 직전 잔여량, 공개율(`disclosure_rate_pct`) |

청약홈 주택형 표기(예: `084.8860A`, `119.2348B`, `074.9500A`)에서 전용면적을 파싱할 때는 부산시 총괄표의 포괄 구간(`60~85㎡`)을 일괄 `84㎡`로 단정하지 않고, 소수점 전용면적을 정규표현식으로 직접 추출해 **`84안팎_79_85`(`79~85㎡`)**, **`중소형_60_79미만`(`60~79㎡ 미만`)**, **`소형_60미만`**, **`대형_85초과`** 4개 구간으로 엄밀히 분리했습니다. 또한 구·군명 추출 시 `'강서구'` 주소가 부분 문자열인 `'서구'`에 먼저 매칭되는 토큰 충돌을 막기 위해 지자체명 길이 역순(`sorted(BUSAN_DISTRICTS, key=len, reverse=True)`) 매칭을 적용했습니다.

### 2. DuckDB 2단계 파생 스키마와 원자적 교체 적재

Phase 1의 6개 원천·대사 테이블은 읽기 전용(`read_only=True`)으로 보호하고, Phase 2에서 생성되는 13개 테이블은 단일 트랜잭션 내부에서 `CREATE OR REPLACE TABLE`로 원자적 교체 적재(`src/phase2_database.py`)하여 동일 입력 재실행 시 완전한 멱등성(Idempotency)을 보장했습니다.

| 테이블명 | 레코드 수 | 역할 및 기본 엔티티 |
|---|---:|---|
| `applyhome_notices` / `applyhome_units` | `135` / `706` | 청약홈 분양공고 마스터(좌표·역 거리·후분양 구분 포함) 및 주택형별 공급·접수·최고가 |
| `rt_apt_trades` / `complex_coordinates` | `183,442` / `4,413` | 부산 아파트 매매 실거래 전수 이력(취소·잠정 플래그) 및 고유 단지별 공간 좌표·정밀도 |
| `district_housing_stock` | `17` | 통계청 KOSIS 2024·2025 구·군별 주택 총재고·아파트 재고 및 연간 순증 |
| `notice_unsold_link` / `unlinked_unsold_projects` | `135` / `67` | 청약홈 공고 $\leftrightarrow$ 부산시 공개 미분양 양방향 개체 연결 결과 및 역방향 미연결 사유 분류 |
| `price_comparisons` | `657` | 기준월까지 최초 공고 주택형별 공고 당시(`launch_*`) 및 2026-10말(`current_*`) 비교군·프리미엄 |
| `supply_hypothesis_district` | `16` | 구·군별 재고 1천 호당 12·36개월 최초 분양, 입주예정, 재고 순증, 준공 전환 분해 |
| `product_mix_unsold` / `location_profile` | `48` / `121` | 동일 사업장·주택형 공급 분모 기준 잔여율 및 공고 단지별 역 접근성·주변 거래량 프로파일 |
| `sudden_drop_audit` / `hypothesis_evidence` | `22` / `5` | 월 `-150호` 이하 급감월 공개·비공개 변동 분해 및 시의회 회의록(27233호) 4대 가설 판정표 |

---

## 핵심 분석 방법론 및 알고리즘 구현

### 1. 다중 제약 기반 개체 해결(Entity Resolution)과 MNAR 결측 보존

청약홈 모집공고(`pblanc_no`)와 부산시 미분양 공개 사업장(`project_uid`) 사이에는 공통 외래키가 없으며, 브랜드 약칭(`디에트르 더 퍼스트` vs `대방디에트르 1차`, 오타 `대방 디에르트`)이나 정비사업 일반분양 세대수 vs 총세대수 차이가 빈번합니다. 단순 문자열 유사도만 쓰면 같은 택지지구 내 다른 블록(`에코델타 18BL` vs `28BL`)이나 다른 차수(`1차` vs `2차`)가 오매칭되는 치명적 오류가 발생합니다.

이를 해결하기 위해 `src/phase2_matcher.py`에서는 **(1) 동일 구·군 필터 $\rightarrow$ (2) 택지 블록(`BL`) 및 사업 차수(`1차/2차`, `1단지/2단지`) 불일치 시 즉시 배제하는 하드 제약(Hard Constraint) $\rightarrow$ (3) 지번·블록·문자 2-gram Jaccard 유사도·공급세대수 비율의 가중 점수 합산**으로 연결기를 설계했습니다.

$$S(i, j) = 0.70 \cdot \mathbb{I}_{\text{block}} + 0.12 \cdot \mathbb{I}_{\text{emd}} + w_{\text{lot}}(i, j) + w_{\text{name}}(i, j) + w_{\text{supply}}(i, j)$$

여기서 동일 법정동 내 본번·부번 완전 일치 시 $w_{\text{lot}} = 0.58$ (본번만 일치 시 $0.35$), 정규화 단지명의 문자 2-gram Jaccard 유사도 $J \ge 0.75$일 때 $w_{\text{name}} = 0.55$ ($J \ge 0.45$ 또는 부분 문자열 포함 시 $0.35$), 공급 세대수 비율 $\min(N_i, N_j)/\max(N_i, N_j) \ge 0.95$일 때 $w_{\text{supply}} = 0.20$ ($\ge 0.75$ 시 $0.10$)을 부여하고 임계값 $S(i, j) \ge 0.62$ 이상인 최우선 후보만 연결했습니다.

```python
# 하드 제약(차수·블록 충돌 배제) 및 다중 근거 스코어링 핵심 로직 (src/phase2_matcher.py)
for pm in masters_by_sgg.get(n["sgg"], []):
    pm_phases = {extract_phase_no(v) for v in pm["name_variants"].split(" | ") if extract_phase_no(v)}
    # 차수(1차 vs 2차) 또는 택지 블록(18BL vs 28BL)이 양쪽에 명시되었는데 서로 다르면 절대 연결 금지
    if n_phase and pm_phases and n_phase not in pm_phases:
        continue
    if n_blk and pm["block_no"] and n_blk != pm["block_no"]:
        continue
```

양방향 대사 결과는 다음과 같습니다.

- **청약홈 최초 분양 기준 (`121건`)**: **`63건(52.1%)`**이 부산시 공개 사업장 이력(`60곳`)과 연결되었습니다(`2026-10` 양의 잔여 확인 `21건`, 공개 원표상 `0호` 확인 `15건`, 과거 `0호` 확인 후 이탈 `13건`, 양의 잔여 상태에서 표 이탈 `14건`). 나머지 미관측 **`58건`**은 `latest_202610_unsold = NULL` 및 `미확인(비공개_또는_완판)`으로 보존했습니다.
- **부산시 공개 사업장 역방향 감사 (`127곳`)**: 연결된 `60곳` 외 미연결 **`67곳`**을 전수 조사한 결과, `2022-02` 이전 사업승인·분양 단지 `63곳`, 비아파트(도시형생활주택·연립 등) 확인 `2곳`, 소규모·임의분양 등 청약홈 APT 미등재 `2곳`으로 누락 원인이 100% 규명되었습니다.

### 2. 국토부 GIS 4,229단지 마커 결합과 벡터화 Haversine 단계적 비교군 알고리즘

국토부 실거래가 공개시스템의 GIS 마커 원본은 행정 표준 코드(`signguCode='26290'`, `emdCode='10600'`)만 담고 있어, 실거래 CSV의 한글 시군구·법정동(`남구`, `대연동`)과 곧바로 조인되지 않는 함정이 있습니다. 이번 검증 과정에서 부산 16개 구·군 산하 **192개 법정동 코드 사전**(`molit_busan_emd_codes.json`)을 수집·결합하여 `4,413개` 실거래 고유 단지 중 **`3,938개(89.2%)`를 필지 단위 공식 마커(`molit_marker_exact`)로 직접 매핑**했고, OSM 건물·도로 주소까지 합쳐 가격 비교 정밀도 등급(`PRICE_COORD_TIERS`: `molit_marker_exact`, `osm_addr_exact`, `osm_building_name`, `same_lot_rt_complex`) 통과 거래를 **`165,034건(유효 거래의 95.8%)`**까지 끌어올렸습니다.

분양가 적정성을 검정하는 비교군 탐색(`select_comparators`)은 다음 공통 통제 조건을 만족하는 기축 거래 부분집합에서 수행합니다.

1. **계약 해제 제외** (`is_cancelled == False`) 및 현재 시세 비교 시 **잠정 구간 제외** (`is_provisional == False`)
2. **전용면적 동질성**: $|A_{\text{trade}} - A_{\text{unit}}| \le 0.05 \cdot A_{\text{unit}}$ ($\pm 5\%$)
3. **연식 동질성**: $Y_{\text{ref}} - 10 \le Y_{\text{build}} \le Y_{\text{ref}}$ (준공 10년 이내)
4. **자가 단지 오염 배제**: 반경 $150\text{m}$ 이내이면서 건축연도가 $Y_{\text{ref}} - 1$ 이후인 신축 거래 제외
5. **단계적 시공간 확장**: `1km·직전 6개월` $\rightarrow$ `2km·직전 6개월` $\rightarrow$ `2km·직전 12개월` 순으로 탐색하되, 유효 표본 수 $n \ge 5$를 처음 만족하는 단계에서 멈추고 끝까지 $n < 5$이면 `표본부족_유보`로 판정 유보

주택형 $u$의 전용㎡당 분양가 프리미엄($\text{Premium}_u$, 최고가 기준)은 평균이 아닌 이상치에 강건한(Robust) **비교군 전용㎡당 실거래가의 중앙값**을 분모로 산출합니다.

$$\text{Premium}_u(\%) = \left( \frac{P_{u,\max} / A_u}{\operatorname{median}_{k \in \mathcal{C}(u)} \left( P_k / A_k \right)} - 1 \right) \times 100$$

```python
def select_comparators(
    trades_df: pd.DataFrame,
    lat: float,
    lon: float,
    ref_date: date,
    area_sqm: float,
    ref_year: int,
    min_n: int = 5,
    exclude_provisional: bool = False,
    dist_cache: np.ndarray | None = None,
) -> tuple[str, pd.DataFrame]:
    """1km·6개월 -> 2km·6개월 -> 2km·12개월 -> 표본부족_유보 순차 확장 비교군 선정."""
    dist = dist_cache if dist_cache is not None else haversine_vec(
        lat, lon, trades_df["lat"].to_numpy(dtype=float), trades_df["lon"].to_numpy(dtype=float)
    )
    by = trades_df["build_year"].fillna(0).to_numpy()
    area = trades_df["exclusive_area_sqm"].to_numpy(dtype=float)
    base_mask = (
        (~trades_df["is_cancelled"].to_numpy(dtype=bool))
        & (np.abs(area - area_sqm) <= area_sqm * 0.05)
        & (by >= ref_year - 10)
        & (by <= ref_year)
        & ~((dist <= 150.0) & (by >= ref_year - 1))
        & ~np.isnan(dist)
    )
    if exclude_provisional:
        base_mask &= ~trades_df["is_provisional"].to_numpy(dtype=bool)

    ref_ts = pd.Timestamp(ref_date)
    cdt = trades_df["contract_dt"]
    for label, radius, months in (("1km_6m", 1000, 6), ("2km_6m", 2000, 6), ("2km_12m", 2000, 12)):
        start_ts = pd.Timestamp(add_months(ref_date, -months))
        mask = base_mask & (dist <= radius) & (cdt >= start_ts).to_numpy() & (cdt < ref_ts).to_numpy()
        sub = trades_df.loc[mask]
        if len(sub) >= min_n:
            return label, sub.assign(distance_m=dist[mask])
    return "표본부족_유보", trades_df.iloc[0:0]
```

![비교군 단계별 포착 분포 및 구·군별 공급 강도 대 미분양 산점도](images/tistory_02_match_and_price.png)

| 비교군 선정 단계 (Tier) | 최초 공고일 직전 비교 (`launch_*`) | 2026년 10월 말 비교 (`current_*`) | 비고 |
|---|---:|---:|---|
| **1차: 반경 1km · 직전 6개월** | `155` | `198` | 동일 생활권 최우선 비교군 ($n \ge 5$) |
| **2차: 반경 2km · 직전 6개월** | `76` | `39` | 반경 확장 ($n \ge 5$) |
| **3차: 반경 2km · 직전 12개월** | `16` | `25` | 반경 + 기간 확장 ($n \ge 5$) |
| **산출 성립 소계** | **`247 / 657` (`37.6%`)** | **`262 / 657` (`39.9%`)** | 공고 당시 프리미엄 중앙값 **`+33.44%`** |
| 표본 부족 유보 ($n < 5$) | `63` | `48` | 에코델타 등 주변 10년 내 기축 희소 택지 등 |
| 위치 정밀도 미달 유보 | `347` | `347` | 블록·인접번지·도로·동 중심점 등급 게이팅 |

GIS 마커 법정동 매핑 보완 전(`122/657`, `18.6%`)과 비교하면 엄격한 정밀도 게이팅 기준을 그대로 유지하면서도 가격 비교 성립 주택형이 **`247개(37.6%)`로 2배 이상 증가**했고, 1차 비교군(`1km·6개월`) 포착 건수도 `76개`에서 **`155개`**로 크게 개선되었습니다.

---

## 가설 검정 결과 및 미시 사례 분석

### 1. 공급·가격·입지·시의회 가설 정량 검정 요약

16개 구·군의 기존 주택 규모 차이를 통제하기 위해 통계청 KOSIS 주택총조사(`DT_1JU1501`, `2025-11-01` 기준 주택 총재고) **1,000호당 표준화 지표**로 공급 가설을 검정하고, 시의회 회의록(`minuteSid=27233`)에서 제기된 4대 가설과 대조했습니다.

| 비교 대상 / 가설 | 핵심 관측 지표 (기준일: `2026-10` 말) | 검정 판정 및 데이터 해석 |
|---|---|---|
| **강서구 집중 공급 가설** | 36개월 최초 분양 **`129.96호/천호`**(16개 구·군 1위, 중앙값 `22.56`의 5.8배), 12개월 최초 분양 `34.88호/천호`, 아파트 재고 순증 `62.56호/천호`, 미분양 `1,109호`(준공 후 `0%`, 공개율 `0.54%`) | **구 단위 공급 집중 지지** (단, 공개율 `0.54%` 및 택지 기축 비교군 부족으로 개별 단지 가격 판정은 유보) |
| **동구 준공 후 고착** | 12개월 최초 분양 `0호`, 36개월 최초 분양 `46.86호/천호`, 미분양 `543호` 중 **준공 후 `543호(100.0%)`**, 공고 당시 분양가 프리미엄 중앙값 **`+26.17%`** | 신규 유입이 아닌 기분양 고분양가 단지의 준공 후 장기 체류 구조 확인 |
| **부산진구 후분양·가격 부담** | 미분양 `692호`(준공 후 `430호`, `62.1%`), 공고 중 후분양(입주까지 $\le 12$개월) 비중 **`11.1%`**(시 중앙값 `24.3%` 하회), 공고 당시 분양가 프리미엄 중앙값 **`+37.29%`** | **후분양 비중 집중 가설은 근거 부족**, 주변 기축 대비 높은 분양가 프리미엄(`+37.29%`)은 관측 지지 (세부 납부조건은 추가 자료 필요) |
| **해운대·수영 대형 총액 부담** | 공식 미분양 중 `85㎡ 초과` 구성비 해운대구 **`55.3%`(`406호`)**, 수영구 **`66.1%`(`358호`)**(시 중앙값 `0.6%`), 대형 최고가 총액 중앙값 `18.63억` / `34.71억`. 반면 공개 사업장 내 공급 대비 잔여율은 부산 전체 소형(`16.02%`) > 중소형(`12.10%`) > 84안팎(`2.11%`) > 대형(`0.42%`) | **미분양 재고의 대형 편중은 지지**되나, 대형 사업장 비공개(해운대 공개율 `7.63%`)로 공급 분모 기준 잔여율 일반화 및 구매력 인과 단정은 유보 |
| **사상구 등 역 접근성 가설** | 정밀 좌표 확인 공고의 최근접 도시철도·광역전철 역 거리 중앙값: 사상구 **`319m`** vs 부산 전체 **`463m`**. `2026-10` 공개 잔여 보유 공고(`324.5m`, 1km 연간 거래 `410건`) vs `0호` 확인 공고(`505.4m`, 1km 연간 거래 `810건`) | **단순 역 거리 열위 가설 반박**. 역세권 나홀로 단지라도 주변 기축 거래 유동성·단지 규모·주거환경이 열위면 장기 미분양 고착 |

### 2. 법정동 미시 사례 비교: 남구 대연동 vs 해운대구 우동 (구 합계 배분 배제)

구 전체 수치를 특정 동에 임의 배분하지 않고, 해당 법정동 내부에서 직접 관측된 공고·공개 사업장·유효 실거래만으로 비교한 결과입니다.

| 법정동 | 단지명 (공고일) | 대표 주택형 및 최고가 | 공고 직전 비교군 (`1km_6m`) | 공고 당시 프리미엄 | `2026-10` 비교 프리미엄 | 공개 미분양 추적 상태 |
|---|---|---|---|---:|---:|---|
| **남구 대연동** | `한화포레나 부산대연` (`2025-12-12`, 104호) | `59.90㎡` (`8.14억`) | `80건` 중앙값 `6.125억` (`대연자이` 43, `더비치푸르지오써밋` 18 등) | **`+32.89%`** | `-16.90%` (`43건`, `9.70억`) | `2026-01~05` 공개 후 **`0호` 완판 확인 이탈** |
| **남구 대연동** | `경성대부경대역 비스타동원` (`2026-03-27`, 103호) | `59.90㎡A` (`6.60억`) / `84.89㎡C` (`9.34억`) | `47건`(`6.30억`) / `33건`(`8.50억`) (`대연SKVIEWHills`, `대연자이` 등) | **`+4.74%` / `+10.03%`** | `-4.41%` / `+5.60%` | 일반공급 청약 미달 발생, 공개 명단 **미관측(잔여 미확인)** |
| **해운대구 우동** | `해운대역 푸르지오 더원` (`2023-03-17`, 351호) | `84.93㎡` (`9.60억`) / `59.94㎡B` (`8.18억`) | `84㎡`: `1km_6m` `12건`(`9.00억`) / `59㎡`: `2km_12m` `6건`(`6.20억`) | **`+6.65%` / `+31.40%`** | `-1.04%` / `+31.99%` | `2024-02` **`0호` 완판 확인 후 이탈** |
| **해운대구 우동** | `해운대 경동리인뷰 2차` (`2023-06-22`, 632호) | `84.98㎡A` (`11.83억`, 223호) | `1km_6m` `30건` 중앙값 `9.00억` (`해운대비스타동원` 8, `롯데캐슬스타` 7 등) | **`+31.40%`** (전체 중앙값 `+30.52%`) | `+21.92%` (`39건`, `9.70억`) | 3년 경과 `2026-10` 현재 **공개 잔여 `3호` 진행 중** |

### 3. 급감월 감사(Sudden-Drop Audit): 미분양 감소분 $\neq$ 일반 분양 계약

월간 공식 미분양이 `150호` 이상 급감한 `22개(구·군×기준월)` 이벤트를 공개 사업장 패널 차분($\Delta \text{Disclosed}_{s,t}$)과 대조했습니다.

$$\Delta \text{Official}_{s,t} = \Delta \text{Disclosed}_{s,t} + \Delta \text{Unexplained}_{s,t}$$

- **비공개 영역 급감형**: `2025-11` 부산진구(`공식 -650호` = `공개 -2호` + `비공개 -648호`), `2026-09` 부산진구(`공식 -529호`, 준공 후 `-486호` = `공개 0호` + `비공개 -529호`), `2025-09` 해운대구(`공식 -404호` = `공개 +2호` + `비공개 -406호`), `2026-06` 사상구(`공식 -333호` = `공개 0호` + `비공개 -333호`)는 공개 사업장 변동으로 설명되지 않습니다.
- **공개 사업장 감소 확인형**: `2026-08` 사하구(`공식 -313호`, `다대리슈빌 -255호` 등 공개 `-253호`)와 `2024-01` 강서구(`공식 -359호`, 공개 `-359호`)는 공개 사업장 내 감소가 확인됩니다.
- **공공 매입 교차 검증**: 부산시의회 회의록(`27233호`) 원문을 확인한 결과, LH 준공 후 미분양 매입임대 심의 통과 부산 물량은 `1,079호`였으나 감정가 90% 상한과 입지 선별로 인해 `2026년 6월` 기준 **실제 매입 계약 체결은 `36호`에 불과**했습니다. 따라서 급감월의 비공개 감소분을 공공 매입이나 일반 소매 완판으로 단정하지 않고 `사유 미확인(일반계약·할인매각·임대전환·통매각·정정 혼재 가능)`으로 엄격히 분류했습니다.

---

## 자동화 데이터 계약(Data Contract) 검증 및 재실행

1단계 회귀 테스트 15개에 더해, 2단계의 모집단 오염 방지·해제/잠정 분리·`0호` 임의 대체 금지·비교군 확장 불변식·동 단위 배분 금지를 검증하는 10개 자동화 테스트(`tests/test_phase2.py`)를 추가하여 총 **25개 테스트 전원 통과**를 확인했습니다.

```powershell
# 2단계 전체 파이프라인 재실행 (로컬 원천 캐시 기반 원자적 재생성)
python -m src.phase2_pipeline

# Phase 1(15개) + Phase 2(10개) 통합 데이터 계약 검증
pytest -v
```

```sql
-- [검증 SQL 1] 미연결 공고 중 잔여 미분양이 0 등 숫자로 잘못 채워진 행이 있는지 검사 (기댓값: 0)
SELECT COUNT(*) AS invalid_zero_imputation
FROM notice_unsold_link
WHERE linked_project_uid IS NULL
  AND latest_202610_unsold IS NOT NULL;

-- [검증 SQL 2] 표본 5건 미만이거나 좌표 정밀도 미달인데 분양가 프리미엄이 산출된 행 검사 (기댓값: 0)
SELECT COUNT(*) AS invalid_price_comparison
FROM price_comparisons
WHERE (launch_premium_pct IS NOT NULL AND (launch_n < 5 OR coord_precision NOT IN ('molit_marker_exact', 'osm_addr_exact', 'osm_building_name', 'same_lot_rt_complex')))
   OR (current_premium_pct IS NOT NULL AND (current_n < 5 OR coord_precision NOT IN ('molit_marker_exact', 'osm_addr_exact', 'osm_building_name', 'same_lot_rt_complex')));
```

```text
$ pytest -v
============================= test session starts =============================
platform win32 -- Python 3.13.5, pytest-9.1.1
collected 25 items

tests/test_phase1.py::test_reference_snapshot_intact PASSED              [  4%]
...
tests/test_phase1.py::test_idempotent_rerun_and_reports_exist PASSED     [ 60%]
tests/test_phase2.py::test_phase2_tables_and_reports_exist PASSED        [ 64%]
tests/test_phase2.py::test_initial_supply_excludes_unranked_and_after_conversion PASSED [ 68%]
tests/test_phase2.py::test_cancelled_and_provisional_trades_handling PASSED [ 72%]
tests/test_phase2.py::test_unlisted_notices_never_imputed_as_zero_unsold PASSED [ 76%]
tests/test_phase2.py::test_special_vs_general_and_shortfall_vs_unsold_separation PASSED [ 80%]
tests/test_phase2.py::test_comparator_fallback_tiers_and_premium_formula PASSED [ 84%]
tests/test_phase2.py::test_db_price_comparisons_invariants PASSED        [ 88%]
tests/test_phase2.py::test_area_classification_and_product_denominator PASSED [ 92%]
tests/test_phase2.py::test_dong_cases_no_district_allocation_and_sudden_drop_caution PASSED [ 96%]
tests/test_phase2.py::test_phase2_store_idempotency PASSED               [100%]

============================= 25 passed in 20.95s =============================
```

---

## 마무리 및 다음 단계 (Phase 3 예고)

이번 2편에서는 부산시 미분양 패널 데이터에 청약홈 최초 분양공고, 국토부 실거래가 18.3만 건, 국토부 GIS 4,229단지 마커 및 OSM 공간 데이터를 결합하여 **표본 선택 편향과 시공간 누수를 통제한 가설 검정 파이프라인**을 구축했습니다. 특히 국토부 GIS 마커의 행정동 표준 코드 매핑을 복원함으로써 정밀 좌표 기반 실거래 매칭률을 `95.8%`까지 높이고, 관측된 사실과 데이터 한계로 인해 판단을 유보해야 할 영역을 코드 레벨에서 분리했습니다.

다음 3편(Phase 3)에서는 이번에 구축한 결합 패널을 바탕으로 **미분양 급증 충격(과거 36개월 중 재고 대비 3개월 미분양 증가폭 상위 10% 이벤트)이 이후 3·6·12개월의 후속 신규 분양(공급 세대·분양가 프리미엄·1순위 경쟁률)과 주변 기축 아파트 반복거래 가격지수 및 거래량에 미친 동태적 변화**를 유사 비교 지역(Control Group) 및 구·군/월 이원 고정효과(Two-Way Fixed Effects) 모형으로 점검해 보겠습니다.

다음 포스팅도 기대해 주세요.

---

## 함께 보면 좋을 글

* [부산 미분양과 아파트 가격 분석 1편] 부산시 비정형 행정 엑셀 60개월 수집·정규화 파이프라인 구축과 데이터 정합성 검증
  https://uincity.tistory.com
* [일반 독자용 요약 포스팅] 부산 아파트 미분양 현황 2차 분석 (열심남의 부산데이터분석 - 네이버 블로그)
  https://blog.naver.com/uuincity
* [부산 아파트 가격 예측 1편] 2020-2024 부산 남구 실거래 데이터 분석 및 시각화
  https://uincity.tistory.com/320
* [부산 아파트 가격 예측 3편] 부산 남구 아파트 실거래가 예측: 머신러닝 모델 비교와 분석
  https://uincity.tistory.com/322
* 한국부동산원 청약홈 분양정보·경쟁률 조회 및 국토교통부 실거래가 공개시스템
  https://www.applyhome.co.kr / https://rt.molit.go.kr

태그: 데이터분석, 파이썬데이터분석, DuckDB, 공간데이터분석, 청약홈, 실거래가분석, 개체해결, 부산미분양, 데이터엔지니어링, pytest
