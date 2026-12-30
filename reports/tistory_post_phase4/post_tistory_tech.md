# [부산 미분양과 아파트 가격 분석 4편 · 완결] DuckDB 32개 테이블 통합 대시보드·지번 공간 검증 및 월간 증분 자동화 파이프라인

카테고리: 데이터분석

---

## 들어가며

1~3편을 통해 부산시 비정형 미분양 엑셀 60개월 수집·정규화(Phase 1), 청약홈·국토부 실거래가·GIS 결합 기반 원인 가설 검정(Phase 2), 한국부동산원 R-ONE·반복관측 셀 지수·사건연구(DiD)·이원 고정효과 모형 기반 파급효과 분석(Phase 3)까지 분석 파이프라인을 완성했습니다.

하지만 실전 데이터 분석 시스템에서 **일회성 노트북 분석과 운영 가능한 분석 파이프라인을 가르는 결정적 차이**는 매월 신규 공표 자료와 정정 공지가 올라올 때도 동일한 데이터 계약(Data Contract)과 재현성을 유지할 수 있는가에 있습니다.

이번 완결편(Phase 4)에서는 누적 **DuckDB 32개 테이블**을 단일 진실 공급원(Single Source of Truth)으로 통합해, ① **원본 해시 기반 월간 증분 갱신(Delta Refresh) 및 장애 폴백(Fail-Safe)**, ② **전 단지 법정동·지번(본번-부번·산) 공간 정합성 검증 엔진**, ③ **외부 CDN 의존성 0건의 자체 완결형 오프라인 HTML 대시보드와 로컬 Streamlit 1.59 앱 듀얼 뷰**, 그리고 ④ **42개 자동화 데이터 계약 테스트(`pytest` + Streamlit `AppTest`)**까지 구현한 기술 아키텍처를 정리합니다.

---

## 전체 아키텍처 및 DuckDB 32개 테이블 계층

![Phase 4 통합 아키텍처: DuckDB 32개 테이블, 공간 검증 엔진, 증분 갱신 및 듀얼 뷰 구조](images/tistory_01_phase4_architecture.png)

### 1. 공통 데이터 조립 계층 (`src/phase4_data.py`)

오프라인 HTML 보고서([busan_unsold_dashboard.html](file:///d:/90.invest/80.데이터수집/미분양물량수집/busan_unsold/reports/busan_unsold_dashboard.html))와 로컬 대화형 앱([streamlit_app.py](file:///d:/90.invest/80.데이터수집/미분양물량수집/busan_unsold/streamlit_app.py))이 각자 집계 로직을 중복 작성하면 화면 간 수치 불일치가 발생하기 쉽습니다. 이를 원천 차단하기 위해 `src/phase4_data.py`의 `assemble_dashboard_bundle()`에서 모든 KPI·기여도 분해·공개 범위 변동·단지 카탈로그·내보내기 표를 단 한 번 산출하고 두 프런트엔드가 동일한 번들을 소비하도록 설계했습니다.

### 2. Phase 4 신규 DuckDB 테이블 명세 (3개 추가 $\rightarrow$ 누적 32개)

| 테이블명 | 레코드 수 | 기본 키 / 행 단위 | 주요 수록 내용 및 역할 |
|---|---:|---|---|
| `phase4_complex_catalog` | `127` | `project_uid` | 부산시 공개 미분양 사업장 전수 카탈로그(정규화 법정동, 좌표 정밀도, `map_eligible` 게이팅, 잔여 추이 스파크라인, 분양가 프리미엄 비교군, 원문 출처 URL) |
| `phase4_scope_changes` | `75` | `(ym, sgg)` | 2023-11 이후 상세 시트 형태 전환, 비공개 사업장 수 증감, 직전월 `curr_unsold > 0` 사업장 표 이탈, 공개율 급변 달에 `★` 표시 |
| `phase4_refresh_status` | `1` | 단일 상태 행 | 최신 갱신 상태(`ok` / `refresh_failed_using_last_good`), 마지막 정상 갱신 시각, 실패 시각·사유, 변경 감지 월 목록, `pytest_passed` 여부 |

### 3. 부산 전체 증감의 최대 기여 구·군 분해 항등식

부산 전체 미분양의 전월(`MoM`) 및 전년 동월(`YoY`) 증감은 특정 1개 구의 대규모 변동이 나머지 15개 구·군의 흐름을 가리는 착시가 자주 발생합니다. `compute_top_contributor_decomposition()`에서는 모든 기준월 $t$와 비교 기준월 $t_{\text{ref}}$에 대해 다음 항등식을 강제 검증합니다.

$$\Delta Y_{\text{Busan}}(t) = \Delta Y_{g^*}(t) + \sum_{g \neq g^*} \Delta Y_g(t), \quad g^* = \arg\max_{g \in \mathcal{G}_{16}} \left|\Delta Y_g(t)\right|$$

`2026-10` 말 기준 전년 동월 대비 부산 전체 증감 **`-1,415호`**는 최대 기여 지역인 **부산진구 `-2,011호`**와 **외 15개 구·군 합계 `+596호`**의 합(`-2,011 + 596 = -1,415`)으로 정확히 분해되며, 이는 단위 테스트(`test_top_contributor_decomposition_identity`)로 영구 검증됩니다.

---

## 전 단지 법정동·지번 공간 검증 및 오매칭 0건 아키텍처

대시보드 3번 탭(공개 단지·위치 지도)을 실데이터로 검수하는 과정에서, **`동구 e편한세상 범일 국제금융시티(동구 범일동 830-90번지)`**가 약 900m 떨어진 **`남구 문현동 41-0 한양아파트`** 위치에 찍히는 심각한 공간 오염 사례를 발견했습니다. 이를 계기로 공개 단지 `127곳`, 청약홈 공고 `135건`, 국토부 실거래 고유 단지 `4,413곳` 전체를 전수 감사한 결과 **5가지 구조적 원인**을 규명하고 지오코딩 엔진(`src/phase2_collector.py`, `src/phase2_matcher.py`)을 전면 개편했습니다.

### 1. 전수 감사로 적발한 5대 공간 오류 원인과 해결 기법

| 오류 유형 | 대표 사례 및 원인 | 적용한 기술적 해결책 |
|---|---|---|
| **① 부산 전역 단지명 매칭 오염** | 미준공 `동구 범일동 830-90`의 구 실거래 `'한양아파트'`가 단지명(`한양`)만으로 `남구 문현동 41-0 한양` 마커를 끌어와 `e편한세상 범일 국제금융시티`에 전염 | `marker_by_name` 인덱스를 부산 전역에서 **`(sgg, emd, norm_nm)` 단위**로 엄격 격리; 지번이 존재하는 실거래 단지의 타 지번 이름 매칭 전면 차단 (`176건 → 0건`) |
| **② 기장군(`26710`) 법정리 코드 누락** | 국토부 마커는 하위 리 코드(`25624 방곡리`)를 쓰는데 법정동 코드표는 읍·면(`25600 정관읍`)만 있어 기장군 **191개 마커 전체**의 `sgg`/`emd`가 공란 처리 | `_resolve_sgg_emd()`에 `emd_cd[:3] + "00"` 상위 읍·면 폴백을 추가해 기장군 191개 마커 전수 복원 (`정관가화만사성 1·2차` 정확 필지 매칭) |
| **③ 행정동·복합동·산(山) 지번 미정규화** | 청약홈 `'동구 범일2동 830-90'`, 원표 `'민락동 망미동 777-3'` 및 `'산89-1'`이 법정동·일반 지번과 어긋나 매칭 실패 | `molit_busan_emd_codes.json` 대조 기반 `normalize_to_legal_emd()`(강서구 `대저1·2동`·`*동1가` 보존, `범일2동→범일동` 치환) 및 `is_san` 플래그 분리 |
| **④ 동일 본번 타 부번 덮어쓰기** | `rt_by_sgg_emd_lot`이 `(sgg, emd, bonbun)`만 키로 써서 `구서동 203-14(구서 다움포레)`가 옆 건물 `203-24(태성캐슬)` 핀에 겹침 | `rt_by_exact_lot`을 `(sgg, emd, is_san, bon, bub)` 완전 일치 + 검증 필지 등급(`VERIFIED_PARCEL_TIERS`)으로만 제한, 타 부번은 지도 제외 등급(`nearby_lot_rt_complex`)으로 강등 |
| **⑤ 외부 지오코더 유사 번지 착시** | 미등재 부번 `'금정구 부곡동 267-6'` 조회 시 외부 API가 유사 번지 `'부곡동 26-7'`을 `score=97.32`로 반환 | `score >= 99.0`, `PointAddress/Parcel` 등급, `산` 여부 일치, **독립 번지 토큰 정규식** 100% 일치 시에만 `parcel_jibun_exact` 승인 |

### 2. 핵심 구현 코드: 지번 토큰 정규식 검증 및 최종 공간 범위 게이트

특히 Windows 듀얼스택 네트워크 환경에서 `requests.get()`을 매 요청마다 새로 호출하면 `geocode.arcgis.com`의 IPv6(`AAAA`) 타임아웃으로 건당 40초 이상 지연되는 문제가 확인되어, IPv4(`socket.AF_INET`) + Keep-Alive 세션 재사용과 로컬 영구 캐시(`data/raw/geo/parcel_jibun_cache.json`)를 결합해 응답 속도를 대폭 단축했습니다.

```python
# src/phase2_matcher.py — 유사 번지 착시('267-6' -> '26-7') 차단 및 최종 (구·군, 법정동) 공간 검증 게이트
if q_kind == "jibun":
    if emd not in m_addr and (not ri or ri not in m_addr):
        continue
    has_san = bool(re.search(rf"(?:동|리|가|읍|면|\s)산\s*{re.escape(bon)}(?=-|\b|\s|$)", m_addr))
    if has_san != (is_san == "1"):
        continue
    # 부번이 있는 경우 '{bon}-{bub}', 없는 경우 단독 '{bon}' 토큰이 독립 일치할 때만 채택
    if bub and bub != "0":
        lot_pat = rf"(?<![0-9-]){re.escape(bon)}-{re.escape(bub)}(?![0-9-])"
    else:
        lot_pat = rf"(?<![0-9-]){re.escape(bon)}(?![0-9-])"
    if not re.search(lot_pat, m_addr):
        continue
```

이렇게 확보한 모든 고정밀 후보 좌표는 최종적으로 `verify_coord_in_sgg_emd()` 게이트를 통과해야 합니다. 공식 국토부 단지 마커 `4,229개` 분포와 대조해 ① 타 구·군/타 법정동 기존 마커 위(5m 이내)에 중복 착지한 경우를 즉시 기각하고, ② 타 구·군 밀집지 내부(450m 이내)에 떨어지면서 선언된 구·군 마커와 멀리 떨어진 경우를 차단합니다. 실제로 부산시 원표 엑셀 자체의 오기(`연제구 지사동 1185-1`, 실제 지사동은 강서구)까지 이 게이트가 자동으로 감지해 지도 핀에서 제외하고 표에만 안전하게 보존했습니다.

![공개 사업장 127곳 좌표 정밀도 게이팅 결과 및 구·군별 공개 범위 변동 자동 감지 현황](images/tistory_02_spatial_and_gate_diagnostics.png)

교정 결과 **`동구 e편한세상 범일 국제금융시티`**는 대시보드·청약홈 모두 실제 필지 좌표인 **`(35.140062, 129.064237)`**(`parcel_jibun_exact`)로 정확히 일치되었으며, 지도 표출 가능 단지는 기존 67곳에서 **`105곳 / 127곳(82.7%)`**으로 확대되면서도 타 구·군/타 법정동 오매칭은 **`0건`**을 달성했습니다.

---

## 월간 증분 갱신(Delta Refresh) · 장애 폴백 · 지도 UX 구현

### 1. 해시 기반 변경 월 감지 및 무중단 폴백 (`src/phase4_pipeline.py`)

매월 실행되는 `python -m src.phase4_pipeline`은 다음 상태 전이를 따릅니다.

1. **원본 해시 스냅샷**: 실행 전 DuckDB `raw_files` 테이블에서 `(ym -> {filename: sha256})` 스냅샷을 떠 둡니다.
2. **최근 3개월 + 정정 공지 재확인**: 부산시 분양정보 게시판 최근 8페이지를 스캔해 신규 공표월과 직전 3개월 첨부파일의 SHA-256 해시를 4-워커 병렬로 재검증합니다.
3. **변경 월 분기**: `detect_changed_months(before, after)`가 비어 있으면 1~3단계 무거운 재계산을 생략하고 기존 검증 DB를 재사용하며, 변경 월이 감지되면 최초 변경 월 이후 파생 지표를 순차 재계산합니다.
4. **장애 폴백(Fail-Safe)**: 수집 타임아웃이나 `pytest` 실패가 발생하면 기존 정상 `busan_unsold.duckdb`를 절대 덮어쓰지 않고, `data/processed/refresh_state.json`에 `status = "refresh_failed_using_last_good"`, `last_failure_at`, `last_failure_reason`을 기록한 뒤 대시보드 상단에 실패 경보 배너와 마지막 정상 갱신 시각을 함께 렌더링합니다.

### 2. 잔여량 비례 마커 · 표-지도 양방향 포커스 (`src/phase4_map.py`)

지도 시각화에서는 미확인(`None`)과 실제 `0호`를 시각적으로 혼동하지 않도록 `compute_map_marker_style(curr_unsold)`를 명시적으로 분리했습니다.

- **`curr_unsold is None` (최신 기준월 공개 목록 미등재)**: 회색(`#94A3B8`) 및 전체 마커 중 엄격히 가장 작은 반지름(`radius = 4.2`)으로 표시.
- **`curr_unsold >= 0`**: 잔여 물량의 제곱근에 비례해 반지름을 확장하고, 클릭 시 단지 표기명 팝업을 즉시 띄웁니다.
- **표 체크 ↔ 지도 이동 연동**: Streamlit(`st.dataframe(on_select="rerun")` + Folium `zoom=16` 자동 이동 및 `.openPopup()`)과 오프라인 HTML(`toggleTableCheck()` + `onMapMarkerClick()`) 양쪽 모두에서 우측 상세 표의 단지를 체크하면 해당 아파트 좌표로 지도가 즉시 포커스됩니다.

---

## 자동화 데이터 계약 검증 (`pytest` 42건) 및 재실행 명령

Phase 1(`15개`) + Phase 2(`10개`) + Phase 3(`8개`)에 더해, Phase 4에서 **9개 테스트(`tests/test_phase4.py`)**를 추가해 **총 42개 자동화 데이터 계약 테스트**를 구축했습니다. 특히 Streamlit 1.59의 공식 헤드리스 테스트 프레임워크인 `streamlit.testing.v1.AppTest`로 대시보드 4개 화면 전환을 자동 검증하고, `test_spatial_legal_dong_and_jibun_coordinate_integrity`에서 전 마커(`4,229개`)·지도 표출 단지(`105곳`)·청약홈(`108건`)·실거래(`3,940곳`)의 공간 정합성을 매 실행마다 전수 검증합니다.

```powershell
# 1. 월간 원클릭 점검·증분 갱신·테스트·HTML/PNG/CSV 생성
python -m src.phase4_pipeline

# 2. 오프라인 로컬 검증 모드 (네트워크 호출 없이 HTML·PNG·CSV 재생성)
python -m src.phase4_pipeline --offline

# 3. 로컬 Streamlit 대시보드 실행
streamlit run streamlit_app.py

# 4. 전체 42개 데이터 계약 테스트 및 초기 스냅샷 검산
pytest -v
python make_snapshot.py
```

```text
$ pytest -v
============================= test session starts =============================
platform win32 -- Python 3.13.5, pytest-9.1.1
collected 42 items

tests/test_phase1.py (15 passed)                                         [ 35%]
tests/test_phase2.py (10 passed)                                         [ 59%]
tests/test_phase3.py (8 passed)                                          [ 78%]
tests/test_phase4.py::test_phase4_tables_html_and_highres_exports_exist PASSED [ 80%]
tests/test_phase4.py::test_top_contributor_decomposition_identity PASSED   [ 83%]
tests/test_phase4.py::test_disclosure_scope_changes_flagged PASSED       [ 85%]
tests/test_phase4.py::test_complex_map_gating_excludes_ambiguous_locations PASSED [ 88%]
tests/test_phase4.py::test_standalone_html_offline_and_required_sections PASSED [ 90%]
tests/test_phase4.py::test_delta_hash_detection_and_failure_fallback PASSED [ 92%]
tests/test_phase4.py::test_map_marker_sizing_popup_and_table_check_focus PASSED [ 95%]
tests/test_phase4.py::test_streamlit_app_renders_all_views_headless PASSED [ 97%]
tests/test_phase4.py::test_spatial_legal_dong_and_jibun_coordinate_integrity PASSED [100%]

======================== 42 passed in 61.17s (0:01:01) ========================
검산 통과 | 구군 16개 · 시계열 36개월 | 전체 6625 준공 후 2552 전월 -303 전년 -1415
```

---

## 4부작 프로젝트를 마치며 (한계와 운영 유의사항)

이번 4부작 프로젝트는 "수집 → 정규화 → 공간·가격 결합 → 계량 검증 → 운영 대시보드·자동 테스트"까지 공공 부동산 데이터의 전 생애주기를 단일 로컬 파이프라인으로 완결하는 데 초점을 맞췄습니다.

그럼에도 운영 시 반드시 인지해야 할 세 가지 경계가 남아 있습니다. 첫째, `2026-10` 말 기준 부산시 미분양의 `79.9%`(`5,293호`)는 비공개 사업장 물량이므로, 공개 사업장 카탈로그(`127곳`)는 항상 상단 공개율 배지와 함께 해석해야 합니다. 둘째, 택지지구 블록 번호만 존재하거나 원표 주소 오기가 있는 `22곳`은 정확 위치가 확인되기 전까지 지도에서 제외하고 표에만 유지하는 보수적 게이팅을 유지해야 합니다. 셋째, 현재 파이프라인은 로컬 수동 검증 단계로 두었으며, 향후 실제 월간 스케줄러(Windows 작업 스케줄러 또는 GitHub Actions)에 올릴 때에는 게시판 HTML 구조 변경 감지 알림과 API 키 만료 알림을 함께 연동하는 것을 권장합니다.

4편의 기술 시리즈를 읽어 주셔서 감사합니다.

---

## 함께 보면 좋을 글

* [부산 미분양과 아파트 가격 분석 1편] 부산시 비정형 행정 엑셀 60개월 수집·정규화 파이프라인 구축과 데이터 정합성 검증
  https://uincity.tistory.com
* [부산 미분양과 아파트 가격 분석 2편] 청약홈·실거래가·GIS 공간 매칭을 통한 분양가 프리미엄 산출과 미분양 원인 가설 검정
  https://uincity.tistory.com
* [부산 미분양과 아파트 가격 분석 3편] R-ONE·반복관측 셀 지수·사건연구(DiD)·이원 고정효과 모형으로 검증한 미분양 파급효과
  https://uincity.tistory.com
* [일반 독자용 요약 포스팅] 부산 아파트 미분양 현황 4차 분석 완결편 (열심남의 부산데이터분석 - 네이버 블로그)
  https://blog.naver.com/uuincity

태그: 데이터분석, 파이썬데이터분석, DuckDB, Streamlit, 지오코딩, 공간데이터검증, 데이터파이프라인, pytest, 부산미분양, 대시보드
