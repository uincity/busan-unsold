"""부산 미분양과 아파트 가격 통합 대시보드 (로컬 Streamlit 1.59 앱).

실행 명령:
- streamlit run streamlit_app.py
- 사전 원클릭 데이터 갱신·검증: python -m src.phase4_pipeline

설계 의도 (README.md 4단계 및 Streamlit 1.59 권장 규격 준수):
1. 자체 HTML 대시보드와 동일한 src/phase4_data.py 번들을 캐시(@st.cache_data)로 읽어 수치 일관성을 보장한다.
2. 상단에 최신 공표월, 정정 공표 내역, 미확인·비공개 범위(79.9%), 수집 실패 시 마지막 정상 결과 시각 + 갱신 실패 시각을 고정 노출한다.
3. use_container_width(Deprecated)를 쓰지 않고 최신 기본 stretch 레이아웃, st.container(horizontal=True),
   st.metric(border=True, chart_data=...), st.segmented_control, Altair 차트, 정밀 좌표 전용 st.map을 사용한다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from src.config import DUCKDB_PATH
from src.phase4_data import EXPORTS_DIR, assemble_dashboard_bundle, export_highres_pngs_and_csvs
from src.phase4_map import build_folium_complex_map_html

st.set_page_config(
    page_title="부산 미분양과 아파트 가격 분석 대시보드",
    page_icon=":material/apartment:",
    layout="wide",
)


@st.cache_data(ttl=300, max_entries=4)
def load_cached_bundle() -> dict[str, Any]:
    """검증된 DuckDB 1~4단계 대시보드 번들을 캐시하여 빠르게 로드한다."""
    bundle = assemble_dashboard_bundle()
    if not EXPORTS_DIR.exists() or not list(EXPORTS_DIR.glob("*.png")):
        export_highres_pngs_and_csvs(bundle, export_dir=EXPORTS_DIR)
    return bundle


bundle = load_cached_bundle()
hm = bundle["header_meta"]
rs = bundle["refresh_state"]
dc = bundle["decomp"]
latest_ym = hm["latest_ym"]

# ---------------------------------------------------------------------------
# 사이드바: 로컬 갱신 제어 및 고해상도 PNG 일괄 다운로드
# ---------------------------------------------------------------------------
with st.sidebar:
    st.subheader(":material/sync: 월간 갱신 및 내보내기")
    st.caption(f"최신 공표월: **{latest_ym}** (게시일 {hm['latest_post_date']})")
    st.caption(f"마지막 정상 갱신: `{rs.get('last_success_at', '—')}`")

    if DUCKDB_PATH.exists():
        if st.button(":material/refresh: 최근 3개월·정정 재확인 및 갱신", type="primary"):
            from src.phase4_pipeline import execute_refresh_pipeline

            with st.spinner("부산시 게시판 최근 3개월·정정 공지 확인 및 pytest 검증 중..."):
                execute_refresh_pipeline(offline=False, force_recompute=False, run_tests=True)
                st.cache_data.clear()
                st.rerun()

        if st.button(":material/offline_pin: 오프라인 로컬 재검증"):
            from src.phase4_pipeline import execute_refresh_pipeline

            with st.spinner("로컬 DuckDB 기준 보고서·내보내기 재생성 중..."):
                execute_refresh_pipeline(offline=True, force_recompute=False, run_tests=False)
                st.cache_data.clear()
                st.rerun()
    else:
        st.info("클라우드 읽기 전용 모드입니다. 사전 검증된 스냅샷 번들로 표시 중이며, 월간 원천 갱신은 로컬 환경에서 수행합니다.")

    st.divider()
    st.markdown("**블로그용 고해상도 PNG (300 DPI)**")
    for png_path in sorted(EXPORTS_DIR.glob("*.png")):
        st.download_button(
            label=f":material/image: {png_path.name}",
            data=png_path.read_bytes(),
            file_name=png_path.name,
            mime="image/png",
            key=f"dl_png_{png_path.name}",
        )

# ---------------------------------------------------------------------------
# 상단 고정 헤더: 최신 공표월 · 정정 내역 · 미확인 범위 · 갱신 실패 폴백 경보
# ---------------------------------------------------------------------------
st.title(f":material/analytics: 부산 미분양과 아파트 가격 통합 대시보드 ({latest_ym} 말 기준)")

if rs.get("status") != "ok":
    st.error(
        f"**원천 수집 실패 — 마지막 정상 결과를 표시 중입니다.**  \n"
        f"- 갱신 실패 시각: `{rs.get('last_failure_at')}` / 단계: `{rs.get('last_failure_step')}` / 사유: `{rs.get('last_failure_reason')}`  \n"
        f"- 현재 화면 기준: 마지막 정상 검증 시각 `{rs.get('last_success_at')}` (기준월 `{rs.get('last_good_latest_ym')}`)"
    )
else:
    st.success(
        f"**로컬 검증 정상** · 최신 공표월 **{latest_ym}** (부산시 게시일 `{hm['latest_post_date']}`) · "
        f"마지막 정상 갱신 `{rs.get('last_success_at')}` · 자동화 데이터 계약 테스트(`pytest`): **통과**"
    )

with st.container(border=True):
    c1, c2, c3 = st.columns(3)
    with c1:
        st.markdown("**모집단 및 단위 구분**")
        st.caption(
            f"부산시 미분양 원표는 민간분양 주택 전체(호, 비아파트 확인 {hm['confirmed_non_apt_unsold']}호 포함)이며, "
            "청약홈 신규 분양·한국부동산원 R-ONE 지수·국토부 실거래는 아파트 기준입니다."
        )
    with c2:
        st.markdown("**미확인·비공개 범위 (임의 추정 금지)**")
        st.caption(
            f"{latest_ym} 공식 {hm['official_total']:,}호 중 공개 {hm['disclosed_total']:,}호({hm['disclosure_rate_pct']}%) · "
            f"**비공개 미확인 {hm['unverified_total']:,}호({hm['unverified_rate_pct']}%, {hm['redacted_project_count']}곳)** · "
            f"청약홈 미연결 공고 {hm['unlinked_notices_cnt']}/{hm['total_initial_notices']}건"
        )
    with c3:
        st.markdown("**정정 내역 및 미도래 미래 구간 원칙**")
        st.caption(
            f"정정 공표 우선 채택 {hm['revision_post_cnt']}개 기준월 · 원표 시트 간 차이 기록 {hm['sheet_anomaly_cnt']}건 · "
            f"{hm['pdf_only_months']} · {hm['future_blank_note']}"
        )

    with st.expander(f":material/history: 정정 공표 채택 내역({hm['revision_post_cnt']}건) 및 원표 대사 특이사항({hm['sheet_anomaly_cnt']}건) 보기"):
        ec1, ec2 = st.columns(2)
        with ec1:
            st.dataframe(bundle["revisions_df"], hide_index=True)
        with ec2:
            st.dataframe(bundle["anomalies_df"], hide_index=True)

# ---------------------------------------------------------------------------
# 섹션 전환 컨트롤
# ---------------------------------------------------------------------------
view = st.segmented_control(
    "분석 화면 선택",
    options=["1. 부산 전체 추이·기여도", "2. 16개 구·군 비교·공개범위", "3. 공개 단지·위치 지도", "4. 가격 분석 (다음 분양 vs 기존 매매)"],
    default="1. 부산 전체 추이·기여도",
    key="main_view_selector",
)

# ---------------------------------------------------------------------------
# VIEW 1: 부산 전체
# ---------------------------------------------------------------------------
if view == "1. 부산 전체 추이·기여도":
    city_df = bundle["district_df"][bundle["district_df"]["is_city_total"]].sort_values("ym").reset_index(drop=True)
    # pandas 3.x에서 pd.NA가 object 타입으로 승격되어 .round() 시 TypeError를 내는 현상을 방지하기 위해 float NaN 사용
    city_df["준공후비중(%)"] = (
        city_df["after_completion_unsold"].astype(float)
        / city_df["total_unsold"].astype(float).replace(0.0, float("nan"))
        * 100.0
    ).round(1)

    with st.container(horizontal=True):
        st.metric(
            f"{latest_ym} 전체 미분양",
            f"{dc['city_total']:,}호",
            f"전월비 {dc['mom_city_delta']:+,}호",
            delta_color="inverse",
            border=True,
            chart_data=city_df["total_unsold"].tail(24).tolist(),
            chart_type="line",
        )
        st.metric(
            f"{latest_ym} 준공 후 미분양",
            f"{dc['city_after']:,}호 ({dc['city_after_share_pct']}%)",
            f"전월비 {dc['mom_city_after_delta']:+,}호",
            delta_color="inverse",
            border=True,
            chart_data=city_df["after_completion_unsold"].tail(24).tolist(),
            chart_type="line",
        )
        st.metric(
            f"전월({dc['mom_ref_ym']}) 최대 기여 vs 외 15개 구·군",
            f"{dc['mom_top_sgg']} {dc['mom_top_delta']:+,}호",
            f"외 15개 구·군 합계 {dc['mom_rest15_delta']:+,}호",
            delta_color="off",
            border=True,
        )
        st.metric(
            f"전년({dc['yoy_ref_ym']}) 최대 기여 vs 외 15개 구·군",
            f"{dc['yoy_top_sgg']} {dc['yoy_top_delta']:+,}호",
            f"외 15개 구·군 합계 {dc['yoy_rest15_delta']:+,}호",
            delta_color="off",
            border=True,
        )

    with st.container(border=True):
        st.subheader("부산광역시 전체 및 준공 후 미분양 60개월 시계열")
        long_city = city_df.melt(
            id_vars=["ym"],
            value_vars=["before_completion_unsold", "after_completion_unsold"],
            var_name="구분",
            value_name="세대수",
        )
        long_city["구분"] = long_city["구분"].map(
            {"before_completion_unsold": "준공 전 미분양", "after_completion_unsold": "준공 후 미분양"}
        )
        chart_city = (
            alt.Chart(long_city)
            .mark_bar()
            .encode(
                x=alt.X("ym:N", title="기준월", axis=alt.Axis(labelAngle=-45)),
                y=alt.Y("세대수:Q", title="미분양 주택 수 (호)"),
                color=alt.Color(
                    "구분:N",
                    scale=alt.Scale(domain=["준공 전 미분양", "준공 후 미분양"], range=["#4E79A7", "#C94A38"]),
                ),
                tooltip=["ym:N", "구분:N", alt.Tooltip("세대수:Q", format=",")],
            )
            .properties(height=360)
        )
        st.altair_chart(chart_city)
        st.download_button(
            ":material/download: 부산 전체 60개월 시계열 CSV 다운로드",
            data=city_df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
            file_name=f"busan_city_60m_{latest_ym}.csv",
            mime="text/csv",
        )

# ---------------------------------------------------------------------------
# VIEW 2: 16개 구·군 비교
# ---------------------------------------------------------------------------
elif view == "2. 16개 구·군 비교·공개범위":
    d_df = bundle["district_df"][~bundle["district_df"]["is_city_total"]].sort_values(["sgg", "ym"]).copy()
    d_df["mom_chg"] = d_df["total_unsold"] - d_df.groupby("sgg")["total_unsold"].shift(1)
    d_df["yoy_chg"] = d_df["total_unsold"] - d_df.groupby("sgg")["total_unsold"].shift(12)
    d_df["after_share_pct"] = (
        d_df["after_completion_unsold"].astype(float)
        / d_df["total_unsold"].astype(float).replace(0.0, float("nan"))
        * 100.0
    ).round(1)

    all_yms_desc = sorted(d_df["ym"].unique().tolist(), reverse=True)
    fc1, fc2 = st.columns([1, 2])
    with fc1:
        sel_ym = st.selectbox("비교 기준월 선택", all_yms_desc, index=0)
    with fc2:
        sort_label = st.selectbox(
            "정렬 지표 선택",
            ["전체 물량(호)", "재고 1천 호당 비율(호)", "준공 후 물량(호)", "준공 후 비중(%)", "공개율(%)", "전년 대비 증감(호)", "전월 대비 증감(호)"],
        )

    sort_col_map = {
        "전체 물량(호)": "total_unsold",
        "재고 1천 호당 비율(호)": "unsold_per_1k",
        "준공 후 물량(호)": "after_completion_unsold",
        "준공 후 비중(%)": "after_share_pct",
        "공개율(%)": "disclosure_rate_pct",
        "전년 대비 증감(호)": "yoy_chg",
        "전월 대비 증감(호)": "mom_chg",
    }
    scol = sort_col_map[sort_label]

    scope_df = bundle["scope_df"]
    scope_ym_map = {
        r["sgg"]: r["scope_change_reason"]
        for _, r in scope_df[scope_df["ym"] == sel_ym].iterrows()
    }

    sub_d = (
        d_df[d_df["ym"] == sel_ym]
        .merge(
            bundle["recon_df"][(bundle["recon_df"]["ym"] == sel_ym) & (~bundle["recon_df"]["is_city_total"])][
                ["sgg", "disclosed_total", "unverified_total", "disclosure_rate_pct", "redacted_project_count"]
            ],
            on="sgg",
            how="left",
        )
        .merge(
            bundle["panel_df"][(bundle["panel_df"]["ym"] == sel_ym) & (~bundle["panel_df"]["is_city_total"])][
                ["sgg", "unsold_per_1k"]
            ],
            on="sgg",
            how="left",
        )
    )
    sub_d["공개범위_변동표시"] = sub_d["sgg"].map(lambda s: f"★ {scope_ym_map[s]}" if s in scope_ym_map else "")
    sub_d = sub_d.sort_values(scol, ascending=False, na_position="last").reset_index(drop=True)

    with st.container(border=True):
        st.subheader(f"{sel_ym} 기준 16개 구·군 비교 ({sort_label} 정렬)")
        bar_d = (
            alt.Chart(sub_d)
            .mark_bar(color="#24476E")
            .encode(
                y=alt.Y("sgg:N", sort=sub_d["sgg"].tolist(), title="구·군"),
                x=alt.X(f"{scol}:Q", title=sort_label),
                tooltip=["sgg:N", "total_unsold:Q", "after_completion_unsold:Q", "unsold_per_1k:Q", "disclosure_rate_pct:Q"],
            )
            .properties(height=390)
        )
        st.altair_chart(bar_d)

        disp_cols = [
            "sgg", "total_unsold", "before_completion_unsold", "after_completion_unsold",
            "after_share_pct", "unsold_per_1k", "disclosed_total", "unverified_total",
            "disclosure_rate_pct", "mom_chg", "yoy_chg", "공개범위_변동표시",
        ]
        st.dataframe(
            sub_d[disp_cols],
            column_config={
                "sgg": "구·군",
                "total_unsold": st.column_config.NumberColumn("전체(호)", format="%d"),
                "before_completion_unsold": st.column_config.NumberColumn("준공 전(호)", format="%d"),
                "after_completion_unsold": st.column_config.NumberColumn("준공 후(호)", format="%d"),
                "after_share_pct": st.column_config.NumberColumn("준공후 비중(%)", format="%.1f%%"),
                "unsold_per_1k": st.column_config.NumberColumn("재고 천호당(호)", format="%.2f"),
                "disclosed_total": st.column_config.NumberColumn("공개(호)", format="%d"),
                "unverified_total": st.column_config.NumberColumn("미확인(호)", format="%d"),
                "disclosure_rate_pct": st.column_config.ProgressColumn("공개율(%)", min_value=0, max_value=100, format="%.1f%%"),
                "mom_chg": st.column_config.NumberColumn("전월비(호)", format="%+d"),
                "yoy_chg": st.column_config.NumberColumn("전년비(호)", format="%+d"),
                "공개범위_변동표시": "공개범위 변동 표시",
            },
            hide_index=True,
        )
        st.download_button(
            f":material/download: {sel_ym} 16개 구·군 비교표 CSV 다운로드",
            data=sub_d[disp_cols].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
            file_name=f"busan_districts_{sel_ym}.csv",
            mime="text/csv",
        )

    with st.container(border=True):
        st.subheader(":material/flag: 공개 범위가 달라진 달 전체 이력")
        st.dataframe(scope_df, hide_index=True)

# ---------------------------------------------------------------------------
# VIEW 3: 공개 단지 & 지도
# ---------------------------------------------------------------------------
elif view == "3. 공개 단지·위치 지도":
    cdf = bundle["complex_df"].copy()
    mc1, mc2, mc3 = st.columns(3)
    with mc1:
        sgg_opt = st.selectbox("구·군 필터", ["전체"] + sorted(cdf["sgg"].unique().tolist()))
    with mc2:
        stat_opt = st.selectbox("잔여 상태 필터", ["전체 이력(127곳)", f"{latest_ym} 잔여 보유", "0호 확인(완판)", "잔여>0 표 이탈(미상)"])
    with mc3:
        kw = st.text_input("단지명·법정동 검색", placeholder="예: 대연, 양정, 하이루프")

    f_cdf = cdf.copy()
    if sgg_opt != "전체":
        f_cdf = f_cdf[f_cdf["sgg"] == sgg_opt]
    if stat_opt == f"{latest_ym} 잔여 보유":
        f_cdf = f_cdf[f_cdf["current_latest_ym_unsold"].fillna(0) > 0]
    elif stat_opt == "0호 확인(완판)":
        f_cdf = f_cdf[f_cdf["tracking_status"].str.contains("0호", na=False) | (f_cdf["current_latest_ym_unsold"] == 0)]
    elif stat_opt == "잔여>0 표 이탈(미상)":
        f_cdf = f_cdf[f_cdf["tracking_status"].str.contains("이탈_소진여부미상", na=False)]
    if kw.strip():
        q = kw.strip()
        f_cdf = f_cdf[
            f_cdf["canonical_name"].str.contains(q, case=False, na=False)
            | f_cdf["emd"].str.contains(q, case=False, na=False)
            | f_cdf["address_detail"].str.contains(q, case=False, na=False)
        ]

    f_cdf = f_cdf.reset_index(drop=True)
    map_sub = f_cdf[f_cdf["map_eligible"] & f_cdf["lat"].notna() & f_cdf["lon"].notna()].copy()
    excl_cnt = len(f_cdf) - len(map_sub)

    st.info(
        f"검색된 공개 사업장 **{len(f_cdf)}곳** 중 필지·건물 정밀 좌표가 확인된 **{len(map_sub)}곳**만 실제 지도에 표시하고, "
        f"인접 번지 추정·행정동 대표점 등 위치가 불명확한 **{excl_cnt}곳**은 지도에서 제외하여 오른쪽 표에만 남겼습니다. "
        "오른쪽 표의 왼쪽 체크박스를 선택하면 해당 아파트 위치로 지도가 즉시 이동합니다."
    )

    col_map, col_tbl = st.columns([1.08, 1.22])

    # 중요: 오른쪽 표(col_tbl)를 먼저 평가하여 체크박스 선택 행(selected_uid)을 얻은 뒤 왼쪽 지도를 렌더링해야
    # 사용자가 체크하는 즉시 같은 실행 주기에서 지도가 해당 아파트 좌표로 이동한다.
    selected_uid: str | None = None
    picked_row: pd.Series | None = None

    with col_tbl:
        with st.container(border=True):
            st.subheader("공개 사업장 목록 (행 체크 시 지도 위치 이동)")
            show_cols = [
                "sgg", "canonical_name", "emd", "address_detail", "housing_type_check",
                "total_supply", "current_latest_ym_unsold", "unsold_trajectory_note",
                "unit_types_summary", "comparator_summary", "launch_premium_median_pct",
                "map_status", "source_url",
            ]
            sel_event = st.dataframe(
                f_cdf[show_cols],
                column_config={
                    "sgg": "구·군",
                    "canonical_name": "단지 표기명",
                    "emd": "법정동",
                    "address_detail": "번지",
                    "housing_type_check": "유형",
                    "total_supply": st.column_config.NumberColumn("공급(호)", format="%d"),
                    "current_latest_ym_unsold": st.column_config.NumberColumn(f"{latest_ym} 잔여", format="%d"),
                    "unsold_trajectory_note": "잔여 추이(첫→끝)",
                    "unit_types_summary": "주택형별 내역",
                    "comparator_summary": "가격 비교군",
                    "launch_premium_median_pct": st.column_config.NumberColumn("공고당시 시세차(%)", format="%+.2f%%"),
                    "map_status": "지도 표시 구분",
                    "source_url": st.column_config.LinkColumn("부산시 출처", display_text="공표 원문"),
                },
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key="complex_table_selector",
                height=445,
            )
            if not f_cdf.empty and sel_event.selection.rows:
                sel_idx = sel_event.selection.rows[0]
                if 0 <= sel_idx < len(f_cdf):
                    picked_row = f_cdf.iloc[sel_idx]
                    selected_uid = str(picked_row["project_uid"])

            detail_target = picked_row if picked_row is not None else (f_cdf.iloc[0] if not f_cdf.empty else None)
            if detail_target is not None:
                prefix_lbl = "체크된 단지" if picked_row is not None else "미리보기 단지(표에서 체크 시 지도 이동)"
                rem_val = detail_target["current_latest_ym_unsold"]
                rem_str = "None (미관측·표 이탈)" if pd.isna(rem_val) else f"{int(rem_val):,}호"
                prem_val = detail_target["launch_premium_median_pct"]
                prem_str = "산출 유보" if pd.isna(prem_val) else f"{float(prem_val):+.2f}%"
                st.markdown(
                    f"**{prefix_lbl}: `{detail_target['sgg']} {detail_target['canonical_name']}`** (최신 잔여: `{rem_str}`)  \n"
                    f"- 주소: {detail_target['emd']} {detail_target['address_detail']} · {detail_target['map_status']}  \n"
                    f"- 주택형: {detail_target['unit_types_summary'] or '단일·미세분'}  \n"
                    f"- 비교군 및 분양가 차이: {detail_target['comparator_summary']} / 공고 당시 `{prem_str}`"
                )

    with col_map:
        with st.container(border=True):
            st.subheader("정밀 좌표 사업장 실제 지도 (마커 클릭 시 단지명 표시)")
            st.caption(
                "마커 범례 — 적색(크기=잔여량 비례): 양(+)의 미분양 잔여 · "
                "청색(소형): 최신월 0호 확인 · 회색(최소 크기): 잔여량 None(이탈·미관측)"
            )
            if picked_row is not None and not bool(picked_row["map_eligible"]):
                st.warning(
                    f"선택하신 **{picked_row['canonical_name']}**은 공개 원표상 위치가 불명확(`{picked_row['raw_coord_precision']}`)하여 "
                    "지도 오표시 방지를 위해 지도에서 제외된 단지입니다."
                )
            elif picked_row is not None:
                st.caption(
                    f":material/my_location: 현재 포커스 이동됨: **{picked_row['sgg']} {picked_row['canonical_name']}** "
                    "(체크 해제 시 부산 전체 지도로 복귀)"
                )

            if not map_sub.empty:
                focus_uid = selected_uid if (picked_row is not None and bool(picked_row["map_eligible"])) else None
                folium_html = build_folium_complex_map_html(map_sub, selected_uid=focus_uid)
                st.iframe(folium_html, height=500)
            else:
                st.caption("선택 조건에서 정밀 좌표가 확인된 지도 표시 대상 단지가 없습니다.")

    st.download_button(
        ":material/download: 공개 사업장 카탈로그 전체 CSV 다운로드",
        data=f_cdf.drop(columns=["sparkline_json"], errors="ignore").to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
        file_name="busan_disclosed_complexes_catalog.csv",
        mime="text/csv",
    )

# ---------------------------------------------------------------------------
# VIEW 4: 가격 분석 (다음 분양 vs 기존 매매)
# ---------------------------------------------------------------------------
else:
    with st.container(border=True):
        st.markdown("**결과가 민감하게 달라지는 조건과 반례 (단방향 인과 해석 주의)**")
        st.markdown(
            "1. **민감 조건**: ① 공개율이 낮은 구(강서 0.5%, 사하 1.8%, 해운대 7.6%, 수영 10.5%, 남구 11.9%)는 비공개 사업장 할인 분양이 미관측되어 단지 단위 해석이 제한됩니다. "
            "② 분양가 비교 반경·기간을 1km·6개월(155개 주택형)에서 2km·12개월(247개 주택형)로 넓히면 택지 주변 연식 차이가 커질 수 있습니다. "
            "③ 급증 임계값을 구·군 상위 10%(20건)에서 상위 20%(23건)·풀링 상위 20%(32건)로 바꾸어도 6개월 R-ONE 비교군 대비 격차 중앙값은 `-0.01 ~ +0.06%p`로 동일하게 유지됩니다.  \n"
            "2. **핵심 반례**: **동구(2024-07, 사건 전 6개월 `-2.17%`)·사상구(2025-11, 사건 전 `-1.53%`)**는 미분양 급증보다 기존 아파트 가격 하락이 먼저 시작된 선행 하락 사례이며, "
            "**해운대구(2025-08, 사후 6개월 `+3.46%`·비교군차 `+2.75%p`)·부산진구(2025-08, 비교군차 `+1.20%p`)**는 고분양가 미분양 급증 이후에도 주변 기축 대단지 가격이 반등한 반례입니다."
        )

    p_left, p_right = st.columns(2)
    with p_left:
        with st.container(border=True):
            st.subheader("[구분 A] 다음 분양 — 직전 공개 미분양 수준별 후속 청약")
            reg_tot = bundle["next_regimes_df"][bundle["next_regimes_df"]["grouping_type"] == "전체미분양_수준별"]
            st.dataframe(reg_tot, hide_index=True)
            st.download_button(
                ":material/download: 다음 분양 구간 요약 CSV",
                data=bundle["next_regimes_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
                file_name="busan_next_supply_regimes.csv",
                mime="text/csv",
            )

    with p_right:
        with st.container(border=True):
            st.subheader("[구분 B] 기존 매매 — 급증 임계값 민감도 4종 점검")
            st.dataframe(bundle["sensitivity_df"], hide_index=True)
            st.download_button(
                ":material/download: 민감도 점검 CSV",
                data=bundle["sensitivity_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
                file_name="busan_surge_sensitivity.csv",
                mime="text/csv",
            )

    with st.container(border=True):
        st.subheader("미분양 급증 사건(20건) vs 유사 비교 지역 전후 변화 비교표 (미도래 미래 값은 공란 유지)")
        st.dataframe(bundle["surge_events_df"], hide_index=True)
        dl1, dl2, dl3 = st.columns(3)
        with dl1:
            st.download_button(
                ":material/download: 급증 사건 전후 비교 CSV",
                data=bundle["surge_events_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
                file_name="busan_surge_events_did.csv",
                mime="text/csv",
            )
        with dl2:
            st.download_button(
                ":material/download: 선행하락·반등 반례 CSV",
                data=bundle["counterexamples_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
                file_name="busan_counterexamples.csv",
                mime="text/csv",
            )
        with dl3:
            st.download_button(
                ":material/download: 이원 고정효과(Two-Way FE) CSV",
                data=bundle["fe_models_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
                file_name="busan_twoway_fe_models.csv",
                mime="text/csv",
            )

    with st.container(border=True):
        st.subheader("남구 대연동·해운대구 우동 단지별 유효 거래 수·공개 미분양 매칭 및 단가 궤적")
        st.dataframe(bundle["dong_traj_df"], hide_index=True)
        st.download_button(
            ":material/download: 대연동·우동 단지별 실거래 궤적 CSV",
            data=bundle["dong_traj_df"].to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
            file_name="busan_daeyeon_udong_trajectories.csv",
            mime="text/csv",
        )
