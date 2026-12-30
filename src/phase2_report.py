"""Render the Phase 2 results and document their limits."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.phase2_analyzer import LATEST_UNSOLD_YM, PRICE_COORD_TIERS, WINDOW_12M


def _cell(value: object) -> str:
    if pd.isna(value) or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value).replace("|", r"\|").replace("\n", " ")


def _table(frame: pd.DataFrame, columns: dict[str, str]) -> str:
    if frame.empty:
        return "해당 범위에 관측 자료가 없습니다."
    headings = "| " + " | ".join(columns.values()) + " |"
    rule = "| " + " | ".join(["---"] * len(columns)) + " |"
    rows = ["| " + " | ".join(map(_cell, row)) + " |"
            for row in frame.reindex(columns=list(columns)).itertuples(index=False, name=None)]
    return "\n".join([headings, rule, *rows])


def write_phase2_report(
    path: Path, *, notices, trades_df, rt_files, links, unlinked, price_df,
    supply_df, product_df, location_df, drops_df, case_df, dong_df, hyp_df,
    stock_comp, council,
) -> None:
    eligible = [row for row in links if row["is_initial_supply"] and row["notice_ym"] <= LATEST_UNSOLD_YM]
    matched = [row for row in eligible if row["linked_project_uid"]]
    matched_projects = len({row["linked_project_uid"] for row in matched})
    project_count = matched_projects + len(unlinked)
    notice_rate = len(matched) / len(eligible) if eligible else 0
    project_rate = matched_projects / project_count if project_count else 0
    valid = trades_df[~trades_df["is_cancelled"]]
    located = valid[valid["coord_precision"].isin(PRICE_COORD_TIERS)]
    city_stock = next((row.get("housing_total_2025") for row in stock_comp["stock_rows"]
                       if row["is_city_total"]), None)
    city_comp = stock_comp["completion_meta"].get("busan_12m_housing_completions_202511_202610")
    city_comp_per_1k = city_comp / city_stock * 1000 if city_comp is not None and city_stock else None
    location_summary = location_df[location_df["coord_precision"].isin(PRICE_COORD_TIERS)].groupby("unsold_group").agg(
        projects=("pblanc_no", "size"), station_dist=("nearest_station_dist_m", "median"),
        supply=("total_supply_cnt", "median"), trade_volume=("trades_1km_12m", "median"),
        months_completed=("months_after_completion_202610", "median"),
    ).reset_index()
    focus = case_df.set_index("sgg")
    busanjin_drop = drops_df[drops_df["sgg"].eq("부산진구") & drops_df["ym"].eq("2026-09")]

    lines = [
        "# 부산 미분양 2단계 | 왜 남았나",
        f"**분석 기준월 {LATEST_UNSOLD_YM} 말.** 부산시 공식 미분양은 민간분양 주택 전체(호), "
        "청약홈 분양과 국토부 실거래는 아파트 범위입니다. 표의 ‘—’는 미관측 또는 산출 유보이며 0은 관측된 수치입니다.",
        "## 강서구·동구·부산진구 비교",
        _table(case_df, {
            "sgg": "구·군", "unsold_202610": "미분양(호)", "unsold_per_1k": "미분양(재고 천 호당)",
            "after_share_pct": "준공 후(%)", "disclosure_rate_pct": "공개율(%)",
            "initial_supply_12m_per_1k": "12개월 최초분양(천 호당)",
            "initial_supply_36m_per_1k": "36개월 최초분양(천 호당)",
            "launch_premium_median_pct": "공고 당시 가격차 중앙값(%)",
        }),
        f"- **강서구**는 36개월 최초 분양이 재고 천 호당 {_cell(focus.at['강서구', 'initial_supply_36m_per_1k'])}호로 "
        f"공급 집중 가설과 부합합니다. 10월 미분양 {_cell(focus.at['강서구', 'unsold_202610'])}호는 모두 준공 전이며, "
        f"공개율은 {_cell(focus.at['강서구', 'disclosure_rate_pct'])}%입니다.",
        f"- **동구**는 10월 미분양 {_cell(focus.at['동구', 'unsold_202610'])}호 전체가 준공 후 물량입니다. "
        "최근 공급 규모와 별도로 이미 준공된 사업장의 잔여 이력을 확인해야 합니다.",
        f"- **부산진구**는 10월 미분양 {_cell(focus.at['부산진구', 'unsold_202610'])}호 중 "
        f"준공 후 비중이 {_cell(focus.at['부산진구', 'after_share_pct'])}%입니다. 후분양 대용지표의 관측값은 아래 가설 검증표에 제시했습니다.",
        "공개율이 낮은 지역의 단지 분석과 가격 표본은 공개·연결 가능한 범위에 한정됩니다. "
        "부산 비교 행의 가격 지표는 비교 가능한 주택형 전체의 중앙값입니다.",
        "## 미분양 공개 사업장 연결",
        f"- 기준월까지 최초 분양 공고 {len(eligible):,}건 중 {len(matched):,}건 연결({notice_rate:.1%}). "
        f"부산시 공개 사업장 이력 {project_count:,}곳 중 {matched_projects:,}곳 연결({project_rate:.1%}). "
        f"수집 공고 {len(notices):,}건에는 비최초 공급과 기준월 이후 공고가 포함됩니다.",
        "- [공고별 연결·미관측 목록](phase2_notice_linkage.csv)과 [역방향 미연결 목록](phase2_unlinked_unsold_projects.csv)에 "
        "주소·택지 블록·단지명·공급 세대 근거와 미연결 분류를 기록했습니다. 미관측 공고의 잔여는 미확인입니다.",
        "## 공급 가설",
        f"최근 12개월은 {WINDOW_12M[0]}~{WINDOW_12M[1]}입니다. 구·군별 최초 분양과 입주예정은 청약홈 공고, "
        "미분양은 10월 말 부산시 원표 기준입니다. 천 호당 수치는 KOSIS 2025년 11월 1일 주택 재고를 전년 말 대용으로 사용했습니다.",
        f"국토부 준공 원표의 부산 전체 12개월 실적은 {_cell(city_comp)}호(재고 천 호당 {_cell(city_comp_per_1k)})입니다. "
        "확보한 원표의 지역 해상도는 부산시 전체입니다. 16개 구·군의 실제 월별 준공은 유보하고 공고상 입주예정과 연간 아파트 재고 순증을 각각 표시했습니다.",
        _table(supply_df, {
            "sgg": "구·군", "initial_supply_12m": "최초분양(호)", "initial_supply_12m_per_1k": "최초분양(천 호당)",
            "scheduled_movein_12m_lower_bound": "입주예정(호)", "apt_net_change_2024_2025": "아파트 재고 순증(호)",
            "disclosed_pre_to_post_conversion_12m": "공개 준공 전환 직전잔여(호)",
            "disclosed_new_inflow_12m": "공개 첫 관측 잔여(호)",
        }),
        "공개 준공 전환은 연속 관측 두 달 중 준공 상태가 바뀐 사업장의 직전 잔여입니다. 공개 첫 관측에는 최초 분양 이전 이력과 비공개 전환 여부를 알 수 없는 사업장이 포함됩니다.",
        "## 가격 가설",
        f"국토부 CSV {len(rt_files)}개에서 취소를 제외한 계약 {len(valid):,}건을 확보했습니다. "
        f"잠정 {int(valid['is_provisional'].sum()):,}건과 정밀 좌표가 연결된 {len(located):,}건이 포함됩니다. "
        "2026년 10월 말 시세 비교에는 잠정 거래를 제외했습니다.",
        "공고일 전 6개월·1km·전용면적 ±5%·건축연도 10년 이내를 기준으로, 5건 미만일 때 2km, 이어 12개월까지 넓혔습니다. "
        "[주택형별 가격 비교표](phase2_price_comparisons.csv)에 최초 공고 당시와 2026년 10월 말 비교를 각각 기록했습니다. "
        "청약홈 공고의 최고 총액 및 전용㎡당 최고가를 비교 거래 중앙값과 대조했습니다. 비교표에 사용한 반경·기간, 거래 수, 비교 단지 수와 상위 단지, 건축연도 및 층 중앙값을 담았습니다. "
        "좌표가 도로·인접 번지·행정동 중심점으로만 확인된 경우 반경 가격 비교는 유보했습니다. "
        "하천·산지에 따른 생활권 단절, 학군, 조망, 확장비, 금융지원은 추가 확인이 필요합니다.",
        _table(price_df.groupby(["launch_tier", "current_tier"], dropna=False).size().reset_index(name="types")
               if not price_df.empty else price_df,
               {"launch_tier": "공고 당시 비교 조건", "current_tier": "2026년 10월 말 비교 조건", "types": "주택형 수"}),
        "## 상품·입지 가설",
        "부산시 2026년 10월 공개 사업장의 동일 사업장·주택형 공급 대비 잔여를 비교했습니다. 84㎡ 안팎은 79~85㎡, 대형은 85㎡ 초과입니다.",
        _table(product_df[product_df["scope"].eq("부산전체_공개사업장")] if not product_df.empty else product_df,
               {"bucket": "전용 면적 구간", "projects": "사업장 수", "supply_denominator": "공급(호)",
                "remaining_unsold": "잔여(호)", "remaining_ratio_pct": "잔여율(%)"}),
        "[상품 비교표](phase2_product_mix.csv)와 [공고 단지별 입지표](phase2_location_profile.csv)에 관측 범위를 제시했습니다. "
        "입지표의 역 거리는 직선거리입니다. 주변 거래량은 좌표가 있는 실거래에서 집계했습니다. 청약 미달은 일반공급 접수 기준 지표이며, 계약 후 잔여는 공개 원표의 관측치입니다.",
        _table(location_summary, {"unsold_group": "잔여 관측 상태", "projects": "좌표 확인 공고(건)",
                                  "station_dist": "역 거리 중앙값(m)", "supply": "공급 중앙값(호)",
                                  "trade_volume": "주변 거래 중앙값(건)", "months_completed": "준공 경과 중앙값(개월)"}),
        "## 동별 사례",
    ]

    for case in ("남구 대연동", "해운대구 우동"):
        subset = dong_df[dong_df["case"].eq(case)] if not dong_df.empty else dong_df
        lines.extend([f"### {case}",
                      _table(subset, {"record_type": "관측 유형", "name": "단지", "date": "시점",
                                      "supply_or_volume": "공급(호) 또는 실거래(건)",
                                      "unsold_link_status": "공개 미분양 연결 상태", "latest_202610_unsold": "10월 말 잔여(호)",
                                      "launch_cmp_trades_total": "주택형별 비교 건수 합계", "launch_premium_median_pct": "공고 당시 가격차(%)",
                                      "current_premium_median_pct": "10월 말 가격차(%)"})])
    lines.extend([
        "동 사례는 해당 법정동에서 관측한 공고·공개 사업장·실거래를 사용했습니다. 주택형별 비교 건수 합계에는 같은 거래가 여러 주택형에 쓰인 경우가 포함됩니다. "
        "[동별 사례 원표](phase2_dong_cases.csv)에서 잠정 거래 건수와 실거래 단지별 거래량을 확인할 수 있습니다.",
        "## 시의회 가설 검증",
        _table(hyp_df, {"sgg": "구·군", "hypothesis": "가설", "evidence": "관측 근거", "district_verdict": "지표 판정",
                        "complex_level": "단지 해석", "caveat": "한계"}),
        f"회의록에서 제시한 설명은 검증 가설로 사용했습니다. 표의 판정은 해당 지표의 방향을 요약하며 인과관계 판단은 유보합니다. [부산시의회 회의록]({council['source_url']})",
        "## 급감월 감사",
        _table(busanjin_drop, {"ym": "기준월", "sgg": "구·군", "official_chg_total": "공식 증감(호)",
                               "official_chg_after": "준공 후 증감(호)", "disclosed_chg": "공개 합계 증감(호)",
                               "unexplained_by_disclosed": "공개로 설명되지 않는 증감(호)"}),
        _table(drops_df.head(10), {"ym": "기준월", "sgg": "구·군", "official_chg_total": "공식 증감(호)",
                                   "disclosed_chg": "공개 합계 증감(호)", "unexplained_by_disclosed": "공개로 설명되지 않는 증감(호)",
                                   "classification": "확인 범위"}),
        "[급감월 전체 목록](phase2_sudden_drop_audit.csv)에 공개 명단 이탈과 잔여 변화 근거가 있습니다. "
        "부산진구 2026년 9월 변화에 대해 부산시 월말 원표와 시의회 회의록을 확인했습니다. "
        "구·월·물량이 함께 일치하는 일반계약, 공공매입, 임대전환, 일괄매각 또는 정정 근거는 확인되지 않았습니다. "
        "[부산시 2026년 9월 원표](https://www.busan.go.kr/depart/absalesinfo/1760879)",
        "## 자료 출처와 재실행",
        "- 부산시 월말 미분양 통계와 공개 범위는 [1단계 품질 보고서](quality.md)에 정리했습니다. "
        "청약정보는 [청약홈](https://www.applyhome.co.kr/), 매매 실적은 [국토부 실거래가 공개시스템](https://rt.molit.go.kr/)에서 수집한 공식 공개 자료를 사용했습니다.",
        "- 이 실행은 인증키 없이 저장된 청약홈 공식 공고·접수 자료와 국토부 공식 CSV를 사용했습니다. 인증 API의 실제 응답 및 페이지 처리는 미검증입니다. "
        "[분양정보 API](https://www.data.go.kr/data/15098547/openapi.do), [청약접수 API](https://www.data.go.kr/data/15098905/openapi.do), "
        "[실거래가 API](https://www.data.go.kr/data/15126468/openapi.do)",
        "- 주택 재고와 부산 전체 준공 실적은 [KOSIS 주택총조사](https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1JU1501)와 "
        "[국토교통 통계누리 준공실적](https://stat.molit.go.kr/portal/cate/statMetaView.do?hRsId=468)을 사용했습니다. 좌표는 국토부 GIS 및 OpenStreetMap 자료에 근거합니다.",
        "- 추가 자료는 구·군별 사용승인 월보, 개별 사업장의 공개 동의를 받은 월별 잔여·계약 이력, 분양 계약 조건, 동·단지별 매입·임대 전환 기록입니다. 현재 공개 표본으로 부산 전체의 미분양 발생 확률을 추정하기 어렵습니다.",
        "- 재실행 명령 `python -m src.phase2_pipeline`",
    ])
    path.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
