"""3단계 분석 결과 마크다운 보고서(reports/phase3_analysis.md) 생성 모듈.

설계 의도 (README.md 공통 원칙 및 3단계 완료 기준 준수):
- 모든 표에 모집단, 기준일, 단위, 누락(미도래) 범위, 출처를 명시한다.
- 실제 0과 미관측·미도래·산출 유보('—')를 엄격히 구분한다.
- 관측 사실, 검증 결과, 반례, 판단 유보를 분리하고 관측된 차이에 인과적 표현을 붙이지 않는다.
- 대연동·우동 사례는 단지별 유효 거래 수와 공개 미분양 매칭 여부를 첫 열에 먼저 제시한다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from src.phase2_analyzer import LATEST_UNSOLD_YM


def _cell(value: object) -> str:
    if value is None or pd.isna(value) or value == "":
        return "—"
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("|", r"\|").replace("\n", " ")


def _table(frame: pd.DataFrame, columns: dict[str, str]) -> str:
    if frame.empty:
        return "해당 범위에 관측 자료가 없습니다."
    headings = "| " + " | ".join(columns.values()) + " |"
    rule = "| " + " | ".join(["---"] * len(columns)) + " |"
    rows = [
        "| " + " | ".join(map(_cell, row)) + " |"
        for row in frame.reindex(columns=list(columns)).itertuples(index=False, name=None)
    ]
    return "\n".join([headings, rule, *rows])


def write_phase3_report(
    path: Path,
    *,
    coverage_df: pd.DataFrame,
    trade_stats: dict[str, int],
    panel_df: pd.DataFrame,
    next_notices_df: pd.DataFrame,
    next_regimes_df: pd.DataFrame,
    postponement_df: pd.DataFrame,
    events_df: pd.DataFrame,
    sensitivity_df: pd.DataFrame,
    fe_df: pd.DataFrame,
    counterexamples_df: pd.DataFrame,
    dong_traj_df: pd.DataFrame,
) -> None:
    """3단계 종합 보고서(reports/phase3_analysis.md)를 작성한다."""
    city_p = panel_df[panel_df["is_city_total"]].sort_values("ym")
    latest_city = city_p[city_p["ym"] == LATEST_UNSOLD_YM].iloc[0]

    matched_ev = events_df[events_df["comparator_status"].str.startswith("매칭완료")]
    held_ev = events_df[~events_df["comparator_status"].str.startswith("매칭완료")]

    fut_3m_blank = int((next_notices_df["next_3m_status"] == "관측기간미도래_비움").sum())
    fut_6m_blank = int((next_notices_df["next_6m_status"] == "관측기간미도래_비움").sum())
    fut_12m_blank = int((next_notices_df["next_12m_status"] == "관측기간미도래_비움").sum())

    reg_tot_6m = next_regimes_df[
        (next_regimes_df["grouping_type"] == "전체미분양_수준별") & (next_regimes_df["horizon_months"] == 6)
    ]
    reg_tot_12m = next_regimes_df[
        (next_regimes_df["grouping_type"] == "전체미분양_수준별") & (next_regimes_df["horizon_months"] == 12)
    ]
    reg_aft_6m = next_regimes_df[
        (next_regimes_df["grouping_type"] == "준공후미분양_수준별") & (next_regimes_df["horizon_months"] == 6)
    ]

    fe_key = fe_df[
        fe_df["regressor"].isin(
            ["d3_unsold_per_1k", "unsold_per_1k", "before_unsold_per_1k", "after_unsold_per_1k", "pre6_rone_chg_pct"]
        )
    ]

    lines: list[str] = [
        "# 부산 미분양 3단계 | 다음 분양과 기존 아파트 거래는 어떻게 달라졌나",
        (
            f"**분석 기준월 {LATEST_UNSOLD_YM} 말 (관측 종료일 2026-10-31).** "
            "부산시 미분양은 민간분양 주택 전체(호), 청약홈 신규 분양·한국부동산원 R-ONE 지수·국토부 실거래는 아파트 기준입니다. "
            "표에서 `0`은 실제 관측된 0(무공급 등)이며, `—`는 관측 종료일 이후 미래 미도래 구간 또는 표본 부족·비교군 부적합으로 비워 둔 값입니다. "
            "본 보고서의 모든 전후·비교군 차이는 관측된 동반 움직임(연관성)을 요약한 것이며 단방향 인과관계를 뜻하지 않습니다."
        ),
        "## 1. 한국부동산원 R-ONE 제공 범위 검토 및 거래 기반 보조지표 정제",
        (
            "모집단: 부산광역시 전체 및 16개 구·군 월간 시계열(2021-01~2026-10, 70개월; 미분양은 2021-11~2026-10, 60개월). "
            "출처: 한국부동산원 R-ONE 통계자료실 공식 통계표 ZIP 2종 및 국토교통부 아파트 매매 실거래 CSV(2021~2026)."
        ),
        _table(
            coverage_df,
            {
                "series_name": "검토 통계표",
                "regional_granularity": "부산 지역 제공 해상도",
                "busan_district_available": "16개 구·군 제공",
                "observed_period_used": "적용 기간",
                "unit": "단위",
                "usage_in_phase3": "3단계 활용 방식",
            },
        ),
        (
            f"- **실거래 정제 결과(2021-01~{LATEST_UNSOLD_YM})**: 원천 거래 {trade_stats['raw_trades_in_period']:,}건 중 "
            f"계약 취소 {trade_stats['cancelled_removed']:,}건과 동일 단지·면적·계약일·층·금액·동 완전 중복 {trade_stats['exact_duplicates_removed']:,}건을 제거한 "
            f"유효 계약 **{trade_stats['valid_dedup_trades']:,}건**으로 월별 거래량과 반복관측 지수를 산출했습니다."
        ),
        (
            "- **반복관측 보조지표와 단순 평균의 분리**: 구·군별 신축 입주나 소형 구축 거래 비중에 흔들리는 단순 거래 평균·중앙값과 구별하기 위해, "
            "`동일 단지 × 유사 전용면적(2㎡ 버킷) × 유사 층군(저층 1~5층·중층 6~15층·고층 16층+)`이 2개 이상 월에 반복 관측된 셀만 모아 "
            "셀 고정효과 로그가격 지수(2023-11=100, 월 반복거래 5건 미만 희박월 산출 유보)를 별도 구축했습니다. "
            f"2026-10 부산 전체 기준 R-ONE 매매가격지수는 {_cell(latest_city['rone_apt_sale_index'])}, "
            f"R-ONE 시·도 실거래가격지수는 {_cell(latest_city['rone_city_rt_sale_index'])}, "
            f"자체 반복관측 실거래지수는 {_cell(latest_city['repeat_cell_index'])}(2023-11=100)입니다."
        ),
        "## 2. 다음 분양 | 미분양 수준 이후 3·6·12개월 신규 분양·분양가·경쟁률 변화",
        (
            "모집단: 2022-03~2026-10 부산 최초 분양 아파트 공고 119건(2단계 121건 중 본분양 이후 나온 조합원 취소분 재공고 2건 분리) 및 "
            "16개 구·군×월 패널(2022-02~2026-10). 단위: 호, %, 배(:1). "
            "선행참조 방지를 위해 각 공고일 이전에 부산시 게시판에 **실제 게시된(`post_date < notice_date`)** 최신 미분양 원표만 연결했으며, "
            "청약 경쟁률은 주택형 단순 평균이 아니라 `일반공급 1순위 신청 수 합계 ÷ 일반공급 공급 세대수 합계`로 산출했습니다. "
            f"개별 공고 기준 관측 종료일(2026-10-31)을 넘어 비워 둔 미래 미도래 공고는 +3개월 {fut_3m_blank}건, +6개월 {fut_6m_blank}건, +12개월 {fut_12m_blank}건입니다."
        ),
        "### 2-1. 직전 공개 전체 미분양 수준별 향후 6개월·12개월 신규 분양 비교 (관측 완료 구간)",
        _table(
            pd.concat([reg_tot_6m, reg_tot_12m], ignore_index=True),
            {
                "regime": "직전 공개 미분양 구간",
                "horizon_months": "추적 기간(개월)",
                "observed_district_months": "관측 구·군-월(수)",
                "zero_supply_month_share_pct": "무공급 구간 비율(%)",
                "avg_next_notice_cnt": "평균 후속 공고(건)",
                "avg_next_supply_units": "평균 후속 공급(호)",
                "pooled_launch_premium_median_pct": "분양가 시세차 중앙값(%)",
                "pooled_rank1_comp_weighted": "공급가중 1순위 경쟁률(배)",
                "pooled_shortfall_unit_share_pct": "1순위 미달 주택형 비율(%)",
            },
        ),
        "### 2-2. 직전 공개 준공 후 미분양 수준별 향후 6개월 신규 분양 비교",
        _table(
            reg_aft_6m,
            {
                "regime": "직전 공개 준공 후 미분양 구간",
                "horizon_months": "추적 기간(개월)",
                "observed_district_months": "관측 구·군-월(수)",
                "zero_supply_month_share_pct": "무공급 구간 비율(%)",
                "avg_next_supply_units": "평균 후속 공급(호)",
                "pooled_launch_premium_median_pct": "분양가 시세차 중앙값(%)",
                "pooled_rank1_comp_weighted": "공급가중 1순위 경쟁률(배)",
                "pooled_shortfall_unit_share_pct": "1순위 미달 주택형 비율(%)",
            },
        ),
        "### 2-3. 공식 분양 연기 및 후속 재공고 전수 점검",
        _table(
            postponement_df,
            {
                "audit_category": "점검 구분",
                "pblanc_no": "공고번호",
                "sgg": "구·군",
                "house_name": "단지·대상",
                "notice_date": "공고일(기간)",
                "supply_cnt": "세대수(호)",
                "verification_status": "처리 상태",
                "reason": "확인 근거 및 미검증 사유",
            },
        ),
        (
            "개별 공고별 직전 공개 미분양과 후속 3·6·12개월 수치는 [공고별 다음 분양 추적표](phase3_next_supply_notices.csv)와 "
            "[구간별 요약표](phase3_next_supply_regimes.csv)에 전체 수록했습니다."
        ),
        "## 3. 기존 아파트 | 미분양 급증 사건 전후 가격·거래량 비교군 대조",
        (
            "모집단: 16개 구·군 전수(60개월 미분양 이력 확보로 36개월 이력 부족 구·군 없음). "
            "주기준 사건 정의: 2023-11~2026-10(36개월) 중 해당 구·군의 주택 재고 1천 호당 미분양 3개월 증가폭이 구·군 내 상위 10% 이상이면서 "
            "실질 증가폭이 +2.0호/천 호 이상인 달(3개월 이내 인접 트리거는 최초 달로 병합). "
            "비교군 선정 근거: 사건 시점 전후 6개월 내 급증이 없었고 월평균 유효 거래가 15건 이상인 구·군 가운데, "
            "사건 직전 6·12개월 R-ONE 매매지수 추세(6개월 격차 ±2.0%p 이내), 거래량 추세, 중위 단위매매가격(천원/㎡), 직전 12개월 신규 분양 여건의 "
            f"표준화 거리가 가장 가까운 최대 2개 구·군을 매칭했습니다. 총 **{len(events_df)}건**의 급증 사건 중 **{len(matched_ev)}건** 매칭 완료, "
            f"**{len(held_ev)}건**은 적합 비교군 부재·표본 희박으로 분석 보류했습니다."
        ),
        _table(
            events_df,
            {
                "sgg": "급증 구·군",
                "event_ym": "사건 최초월",
                "d3_unsold_per_1k_at_start": "3개월 증가(천호당)",
                "unsold_at_start": "당월 미분양(호)",
                "comparators": "매칭 비교군",
                "pre6_rone_chg_pct": "사건전 6개월 지수(%)",
                "comp_pre6_rone_chg_pct": "비교군 사전6개월(%)",
                "rone_chg_3m_pct": "사후 3개월 지수(%)",
                "rone_diff_3m_pp": "3개월 비교군차(%p)",
                "rone_chg_6m_pct": "사후 6개월 지수(%)",
                "rone_diff_6m_pp": "6개월 비교군차(%p)",
                "rone_chg_12m_pct": "사후 12개월 지수(%)",
                "rone_diff_12m_pp": "12개월 비교군차(%p)",
                "repeat_diff_6m_pp": "6개월 반복거래차(%p)",
                "vol_yoy_diff_6m_pp": "6개월 거래량YoY차(%p)",
            },
        ),
        (
            "상세 클러스터 병합 월, 매칭 거리, 3·6·12개월 거래량 전년동기비 원수치는 "
            "[급증 사건 전후 비교 원표](phase3_surge_events.csv)에서 확인할 수 있습니다."
        ),
        "## 4. 기준 민감도 점검 (상위 10% vs 상위 20% 및 풀링 분포)",
        (
            "예비 기준(구·군 내 36개월 상위 10%)을 상위 20%로 완화하거나 16개 구·군×36개월 풀링 상위 10%·20%로 바꾸어 "
            "사후 비교군 대비 격차(%p)의 방향과 크기가 유지되는지 점검한 결과입니다."
        ),
        _table(
            sensitivity_df,
            {
                "spec_label": "민감도 기준",
                "total_events": "사건 수",
                "matched_events": "매칭 수",
                "held_events": "보류 수",
                "obs_6m_n": "6개월 관측 수",
                "rone_diff_3m_median_pp": "3개월 R-ONE차 중앙값(%p)",
                "rone_diff_6m_median_pp": "6개월 R-ONE차 중앙값(%p)",
                "rone_diff_12m_median_pp": "12개월 R-ONE차 중앙값(%p)",
                "repeat_diff_6m_median_pp": "6개월 반복거래차 중앙값(%p)",
                "vol_yoy_diff_6m_median_pp": "6개월 거래량YoY차 중앙값(%p)",
            },
        ),
        "## 5. 구·군 및 월 이원 고정효과(Two-way FE) 점검 모형",
        (
            "모집단: 16개 구·군 × 2022-02~2026-10 패널(미래 미도래 종속변수 행 자동 제외). "
            "모든 모형에 구·군 고정효과와 월 고정효과를 포함하고 구·군 군집 강건 표준오차(CR1)를 적용했습니다. "
            "동일 월 전국 공통 금리는 월 고정효과와 완전 중복되므로 투입하지 않았으며, 선행 6개월 가격 변화율·직전 12개월 신규 분양(천 호당)·"
            "직전 6개월 인구 순이동(천 호당, KOSIS DT_1B26001_A01)을 함께 통제했습니다."
        ),
        _table(
            fe_key,
            {
                "model_id": "모형",
                "regressor": "설명변수",
                "coef": "계수",
                "cluster_se": "군집 표준오차",
                "t_stat": "t-통계량",
                "n_obs": "관측치(N)",
                "r2_within": "Within R²",
            },
        ),
        (
            "모든 통제변수를 포함한 전체 추정 계수는 [이원 고정효과 추정표](phase3_fe_models.csv)에 기록했습니다. "
            "**해석상 한계**: 기초지자체 수가 16개로 군집 수가 적고, 인접 생활권 간 수요·공급 파급(Spillover), "
            "분양 시점 선택 편향(시황이 좋은 지역에 분양이 몰리는 현상), 가격 하락 기대가 청약 포기와 미분양을 먼저 유발하는 역인과 가능성이 공존하므로 "
            "추정 계수를 인과 효과로 해석해서는 안 됩니다."
        ),
        "## 6. 가격 하락 선행 및 급증 후 가격 반등 반례",
        (
            "미분양 증가가 언제나 후속 가격 하락으로 이어진다는 단선적 해석을 경계하기 위해, "
            "(A) 미분양 급증 이전에 이미 기존 아파트 가격 하락이 먼저 진행 중이었던 사례와 "
            "(B) 대규모 미분양 급증 이후에도 기존 아파트 매매지수가 오히려 반등한 반례를 별도로 추출했습니다."
        ),
        _table(
            counterexamples_df,
            {
                "counterexample_type": "반례 유형",
                "sgg": "구·군",
                "event_ym": "사건월",
                "unsold_at_start": "당월 미분양(호)",
                "d3_unsold_per_1k": "3개월 증가(천호당)",
                "pre6_rone_chg_pct": "사건전 6개월(%)",
                "rone_chg_6m_pct": "사후 6개월(%)",
                "rone_chg_12m_pct": "사후 12개월(%)",
                "rone_diff_6m_pp": "6개월 비교군차(%p)",
            },
        ),
        "## 7. 동별 심층 사례 | 남구 대연동·해운대구 우동 (유효 거래 수·미분양 매칭 우선 제시)",
        (
            "구 전체 미분양이나 구 지수를 특정 동·단지에 배분하지 않고, 해당 법정동 안에서 실제 관측된 단지별 유효 계약 건수(취소·중복 제거), "
            "반복관측 셀 거래 건수, 부산시 공개 미분양 명단 매칭 상태를 첫 열에 먼저 제시한 뒤 대표 면적대의 전용㎡당 중위 실거래가(만원/㎡) 추이를 병기했습니다."
        ),
    ]

    for case_name in ("남구 대연동", "해운대구 우동"):
        sub = dong_traj_df[dong_traj_df["case"] == case_name]
        lines.extend(
            [
                f"### {case_name}",
                _table(
                    sub,
                    {
                        "complex_role": "단지 구분",
                        "complex_name": "단지명",
                        "valid_dedup_trades_2021_202610": "유효 거래(건)",
                        "repeat_cell_trades": "반복셀 거래(건)",
                        "public_unsold_match_status": "공개 미분양 매칭 상태",
                        "unsold_202610_units": "26.10 잔여(호)",
                        "build_or_notice_info": "공고·건축 및 대표면적",
                        "median_per_sqm_2023H2": "23하(만원/㎡)",
                        "median_per_sqm_2024H2": "24하(만원/㎡)",
                        "median_per_sqm_2025H2": "25하(만원/㎡)",
                        "median_per_sqm_2026_05_10": "26.05~10(만원/㎡)",
                        "chg_2024H2_to_2026_pct": "24하→26 변화(%)",
                    },
                ),
            ]
        )

    lines.extend(
        [
            "## 8. 현재 자료로 검증할 수 없는 질문과 추가 필요 자료",
            (
                "1. **모집공고 발고 전 사업주체의 내부 분양 연기 규모**: 청약홈은 실제 입주자모집공고가 게시된 단지부터 수록되므로, "
                "착공·분양보증 단계에서 일정을 미룬 비공식 분양 연기는 당초 예정일 공고와 변경 공고가 함께 존재하지 않아 공식 집계할 수 없습니다."
            ),
            (
                "2. **비공개 미분양 사업장(전체의 79.9%)의 실제 할인 분양률 및 계약 조건 변경 효과**: "
                "특정 달 미분양 급감(예: 부산진구 2025-11 -650호, 2026-09 -529호) 시 주변 기축 실거래에 미친 영향을 단지 단위로 식별하려면 "
                "비공개 사업장의 위치·실제 분양가 할인율·임대전환 여부 자료가 추가로 필요합니다(LH 부산 매입 약정은 2026-06 기준 36호에 불과함을 2단계 회의록에서 확인)."
            ),
            (
                "3. **2025년 11월 이후 최근 공고·급증 사건의 12개월 뒤 결과**: 관측 기준월이 2026-10이므로 "
                "2025-11 이후 사건의 +12개월, 2026-05 이후 사건의 +6개월, 2026-08 이후 사건의 +3개월 결과는 아직 도래하지 않아 모두 공란(`—`)으로 비워 두었으며 향후 월간 갱신(4단계)에서 순차 채워집니다."
            ),
            "- 재실행 명령: `python -m src.phase3_pipeline`",
        ]
    )

    path.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
