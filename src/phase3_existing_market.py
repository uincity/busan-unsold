"""3단계 파트 B — 기존 아파트 가격지수·반복관측 보조지표·급증 사건 비교군 분석·고정효과 모형 모듈.

설계 의도 (README.md 3단계 '기존 아파트' 지침 준수):
1. R-ONE 구·군별 월간 아파트 매매가격지수를 주 지표로 쓰되, 실거래 기반 보조 지표는 단순 평균과 구분하여
   '같은 단지 × 유사 전용면적(2㎡ 버킷) × 유사 층군(저·중·고층)'의 반복 관측 셀 고정효과 지수로 산출한다.
   거래량은 계약 취소와 완전 중복 행을 제거한 유효 계약 건수로 계산하며 전년 동기간과 비교한다.
2. 미분양 급증 사건은 과거 36개월(2023-11~2026-10) 중 주택 재고 대비 미분양 3개월 증가폭 상위 10%를 예비 기준으로 삼고,
   인접 트리거(3개월 이내)는 최초 달로 묶는다. 상위 20% 및 부산 전체 풀링 분위수로 바꿔도 결과가 유지되는지 민감도를 점검한다.
3. 비교군은 사건 전 6·12개월 가격 추세, 거래량 추세, 단위가격 수준, 신규 공급 여건이 유사하면서
   같은 시기(±6개월) 급증이 없었던 구·군에서 매칭하되, 적합 비교군이 없거나 표본이 희박하면 분석을 보류한다.
4. 구·군 및 월 이원 고정효과(Two-way FE, 구·군 군집 표준오차) 모형으로 선행 하락·신규 공급·인구 순이동을 함께 통제하며,
   전국 공통 금리는 월 고정효과와 중복되므로 중복 투입하지 않는다. 관측된 차이에 인과적 표현을 붙이지 않는다.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME
from src.phase2_analyzer import LATEST_UNSOLD_YM, ym_diff
from src.phase2_matcher import normalize_project_name
from src.phase3_next_supply import filter_strict_initial_notices, ym_add

DEDUP_KEY_COLS: list[str] = [
    "sgg",
    "emd",
    "bonbun",
    "bubun",
    "complex_name",
    "exclusive_area_sqm",
    "contract_date",
    "floor",
    "price_manwon",
    "dong_label",
]


# ---------------------------------------------------------------------------
# 1. 실거래 취소·중복 제거 및 반복관측(Repeat-Cell) 보조 가격지수
# ---------------------------------------------------------------------------
def classify_floor_tier(floor_val: Any) -> str | None:
    """층수를 저층(1~5층)·중층(6~15층)·고층(16층 이상)으로 구분한다(0 이하·결측은 반복관측 셀에서 제외)."""
    if floor_val is None or pd.isna(floor_val):
        return None
    try:
        f = int(float(floor_val))
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    if f <= 5:
        return "저층_1_5"
    if f <= 15:
        return "중층_6_15"
    return "고층_16이상"


def clean_and_deduplicate_trades(
    trades_df: pd.DataFrame,
    min_ym: str = "2021-01",
    max_ym: str = LATEST_UNSOLD_YM,
) -> tuple[pd.DataFrame, dict[str, int]]:
    """관측 기간 내 실거래에서 계약 취소와 완전 중복 계약을 순서대로 제거하고 정제 통계를 반환한다."""
    sub = trades_df[(trades_df["contract_ym"] >= min_ym) & (trades_df["contract_ym"] <= max_ym)].copy()
    raw_cnt = len(sub)
    not_cancelled = sub[~sub["is_cancelled"].astype(bool)].copy()
    cancelled_cnt = raw_cnt - len(not_cancelled)

    avail_keys = [c for c in DEDUP_KEY_COLS if c in not_cancelled.columns]
    dedup = not_cancelled.drop_duplicates(subset=avail_keys, keep="first").copy()
    dup_removed_cnt = len(not_cancelled) - len(dedup)

    stats = {
        "raw_trades_in_period": int(raw_cnt),
        "cancelled_removed": int(cancelled_cnt),
        "exact_duplicates_removed": int(dup_removed_cnt),
        "valid_dedup_trades": int(len(dedup)),
    }
    return dedup.reset_index(drop=True), stats


def _solve_cell_month_fe_index(
    cell_month_df: pd.DataFrame,
    all_yms: list[str],
    base_ym: str = "2023-11",
    min_monthly_repeat_trades: int = 5,
) -> pd.DataFrame:
    """단일 구·군(또는 시 전체) 내부에서 ln(P_{c,t}) = alpha_c + delta_t 모형을 가중 교대투영으로 풀어 월별 지수를 만든다.

    왜 교대투영(Alternating Projections)인가:
    - 단지×면적×층군 셀 수가 수천 개에 달할 때도 희소 더미 행렬 생성 없이 O(N) 벡터 연산만으로
      가중 최소제곱(WLS) 고정효과 해에 정확히 수렴하므로 빠르고 수치적으로 안정적이다.
    """
    if cell_month_df.empty:
        return pd.DataFrame(
            {
                "ym": all_yms,
                "repeat_cell_index": np.full(len(all_yms), np.nan, dtype=float),
                "repeat_trade_cnt": np.zeros(len(all_yms), dtype=int),
                "repeat_cell_cnt": np.zeros(len(all_yms), dtype=int),
                "is_thin_repeat_sample": np.ones(len(all_yms), dtype=bool),
            }
        )

    cm = cell_month_df.copy()
    y = cm["mean_log_price"].to_numpy(dtype=float)
    w = cm["trade_cnt"].to_numpy(dtype=float)
    cell_codes, _ = pd.factorize(cm["cell_id"], sort=False)
    ym_codes, uniq_yms = pd.factorize(cm["contract_ym"], sort=True)
    n_cells = int(cell_codes.max()) + 1
    n_yms = len(uniq_yms)

    alpha = np.zeros(n_cells, dtype=float)
    delta = np.zeros(n_yms, dtype=float)
    cell_w_sum = np.bincount(cell_codes, weights=w, minlength=n_cells)
    ym_w_sum = np.bincount(ym_codes, weights=w, minlength=n_yms)

    for _ in range(100):
        prev_delta = delta.copy()
        res_c = y - delta[ym_codes]
        alpha = np.bincount(cell_codes, weights=w * res_c, minlength=n_cells) / np.maximum(cell_w_sum, 1e-12)
        res_t = y - alpha[cell_codes]
        delta = np.bincount(ym_codes, weights=w * res_t, minlength=n_yms) / np.maximum(ym_w_sum, 1e-12)
        delta -= delta[0]
        if np.max(np.abs(delta - prev_delta)) < 1e-10:
            break

    ym_to_delta = dict(zip(uniq_yms, delta))
    anchor_ym = base_ym if base_ym in ym_to_delta else uniq_yms[0]
    anchor_delta = ym_to_delta[anchor_ym]

    agg = (
        cm.groupby("contract_ym", as_index=False)
        .agg(repeat_trade_cnt=("trade_cnt", "sum"), repeat_cell_cnt=("cell_id", "nunique"))
        .set_index("contract_ym")
    )

    out_rows = []
    for ym in all_yms:
        t_cnt = int(agg.loc[ym, "repeat_trade_cnt"]) if ym in agg.index else 0
        c_cnt = int(agg.loc[ym, "repeat_cell_cnt"]) if ym in agg.index else 0
        thin = t_cnt < min_monthly_repeat_trades
        if ym in ym_to_delta and not thin:
            idx_val = round(float(np.exp(ym_to_delta[ym] - anchor_delta) * 100.0), 3)
        else:
            idx_val = None
        out_rows.append(
            {
                "ym": ym,
                "repeat_cell_index": idx_val if idx_val is not None else np.nan,
                "repeat_trade_cnt": t_cnt,
                "repeat_cell_cnt": c_cnt,
                "is_thin_repeat_sample": thin,
            }
        )
    return pd.DataFrame(out_rows)


def compute_repeat_and_simple_trade_metrics(
    valid_trades_df: pd.DataFrame,
    all_yms: list[str],
    base_ym: str = "2023-11",
) -> pd.DataFrame:
    """구·군 및 부산 전체의 월별 유효 거래량, 단순 평균·중앙값, 반복관측 셀 고정효과 지수를 함께 산출한다."""
    df = valid_trades_df.copy()
    df["floor_tier"] = df["floor"].apply(classify_floor_tier)
    df["area_2sqm"] = (np.round(df["exclusive_area_sqm"].astype(float) / 2.0) * 2.0).round(1)
    df["log_p_sqm"] = np.log(np.maximum(df["price_per_sqm_manwon"].astype(float), 1.0))

    # 반복 관측 셀: 층군 확인 + 2개 이상 서로 다른 계약년월에 등장한 (단지 × 2㎡버킷 × 층군)
    cel = df[df["floor_tier"].notna() & df["complex_key"].notna()].copy()
    cel["cell_id"] = cel["complex_key"].astype(str) + "|" + cel["area_2sqm"].astype(str) + "|" + cel["floor_tier"].astype(str)
    months_per_cell = cel.groupby("cell_id")["contract_ym"].nunique()
    repeat_cell_ids = set(months_per_cell[months_per_cell >= 2].index)
    rep_df = cel[cel["cell_id"].isin(repeat_cell_ids)].copy()

    frames: list[pd.DataFrame] = []
    scopes = [(CITY_TOTAL_NAME, True, df, rep_df)] + [
        (sgg, False, df[df["sgg"] == sgg], rep_df[rep_df["sgg"] == sgg]) for sgg in BUSAN_DISTRICTS
    ]

    for sgg_name, is_city, sub_all, sub_rep in scopes:
        simp = (
            sub_all.groupby("contract_ym", as_index=False)
            .agg(
                valid_trade_cnt=("price_per_sqm_manwon", "size"),
                simple_mean_per_sqm=("price_per_sqm_manwon", "mean"),
                simple_median_per_sqm=("price_per_sqm_manwon", "median"),
            )
            .rename(columns={"contract_ym": "ym"})
        )
        cm = (
            sub_rep.groupby(["cell_id", "contract_ym"], as_index=False)
            .agg(trade_cnt=("log_p_sqm", "size"), mean_log_price=("log_p_sqm", "mean"))
        )
        rep_idx = _solve_cell_month_fe_index(cm, all_yms=all_yms, base_ym=base_ym)
        merged = pd.DataFrame({"ym": all_yms}).merge(simp, on="ym", how="left").merge(rep_idx, on="ym", how="left")
        merged["valid_trade_cnt"] = merged["valid_trade_cnt"].fillna(0).astype(int)
        merged["simple_mean_per_sqm"] = merged["simple_mean_per_sqm"].round(2)
        merged["simple_median_per_sqm"] = merged["simple_median_per_sqm"].round(2)
        merged.insert(0, "is_city_total", is_city)
        merged.insert(0, "sgg", sgg_name)
        frames.append(merged)

    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------------------
# 2. 구·군×월 통합 패널 구축 (2021-01 ~ 2026-10)
# ---------------------------------------------------------------------------
def build_phase3_district_panel(
    rone_panel_df: pd.DataFrame,
    trade_metrics_df: pd.DataFrame,
    district_unsold_df: pd.DataFrame,
    stock_df: pd.DataFrame,
    notices_df: pd.DataFrame,
    net_migration_df: pd.DataFrame,
) -> pd.DataFrame:
    """R-ONE 지수, 반복관측 실거래 지수, 거래량, 미분양(2021-11~), 신규분양, 인구순이동을 월별 패널로 결합한다."""
    all_yms = sorted(rone_panel_df["ym"].unique().tolist())
    strict_notices, _ = filter_strict_initial_notices(notices_df)

    # 월별 최초 분양 세대수 합계
    sup_m = (
        strict_notices.groupby(["sgg", "notice_ym"], as_index=False)["total_supply_cnt"]
        .sum()
        .rename(columns={"notice_ym": "ym", "total_supply_cnt": "initial_supply_units"})
    )
    sup_city = (
        sup_m.groupby("ym", as_index=False)["initial_supply_units"]
        .sum()
        .assign(sgg=CITY_TOTAL_NAME)
    )
    sup_all = pd.concat([sup_m, sup_city], ignore_index=True)

    unsold_cols = [
        "ym",
        "sgg",
        "total_unsold",
        "before_completion_unsold",
        "after_completion_unsold",
    ]
    st_cols = ["sgg", "housing_total_2024", "housing_total_2025", "apt_2024", "apt_2025"]

    panel = (
        rone_panel_df.merge(trade_metrics_df, on=["sgg", "is_city_total", "ym"], how="left")
        .merge(district_unsold_df[unsold_cols], on=["sgg", "ym"], how="left")
        .merge(stock_df[st_cols], on="sgg", how="left")
        .merge(sup_all, on=["sgg", "ym"], how="left")
        .merge(net_migration_df[["sgg", "ym", "net_migration_persons"]], on=["sgg", "ym"], how="left")
        .sort_values(["is_city_total", "sgg", "ym"])
        .reset_index(drop=True)
    )
    panel["initial_supply_units"] = panel["initial_supply_units"].fillna(0).astype(int)
    panel["housing_stock_used"] = np.where(panel["ym"] >= "2025-01", panel["housing_total_2025"], panel["housing_total_2024"])

    panel["unsold_per_1k"] = np.where(
        panel["total_unsold"].notna(),
        np.round(panel["total_unsold"] / panel["housing_stock_used"] * 1000.0, 3),
        np.nan,
    )
    panel["before_unsold_per_1k"] = np.where(
        panel["before_completion_unsold"].notna(),
        np.round(panel["before_completion_unsold"] / panel["housing_stock_used"] * 1000.0, 3),
        np.nan,
    )
    panel["after_unsold_per_1k"] = np.where(
        panel["after_completion_unsold"].notna(),
        np.round(panel["after_completion_unsold"] / panel["housing_stock_used"] * 1000.0, 3),
        np.nan,
    )

    g = panel.groupby("sgg", group_keys=False)
    panel["d3_unsold_units"] = g["total_unsold"].diff(3)
    panel["d3_unsold_per_1k"] = g["unsold_per_1k"].diff(3).round(3)
    panel["d3_after_unsold_per_1k"] = g["after_unsold_per_1k"].diff(3).round(3)

    # 사전 추세 및 사후 변화율 (종료월 2026-10 이후는 shift(-h)에서 자연히 NaN으로 비워짐)
    panel["pre6_rone_chg_pct"] = ((panel["rone_apt_sale_index"] / g["rone_apt_sale_index"].shift(6) - 1.0) * 100.0).round(3)
    panel["pre12_rone_chg_pct"] = ((panel["rone_apt_sale_index"] / g["rone_apt_sale_index"].shift(12) - 1.0) * 100.0).round(3)
    for h in (3, 6, 12):
        panel[f"fwd{h}_rone_chg_pct"] = ((g["rone_apt_sale_index"].shift(-h) / panel["rone_apt_sale_index"] - 1.0) * 100.0).round(3)
        panel[f"fwd{h}_repeat_chg_pct"] = ((g["repeat_cell_index"].shift(-h) / panel["repeat_cell_index"] - 1.0) * 100.0).round(3)

    # 직전 6개월 거래량의 전년 동기간 대비 변화율 및 향후 3·6·12개월 거래량의 전년 동기간 대비 변화율
    vol = panel["valid_trade_cnt"].astype(float)
    panel["pre6_vol_sum"] = g["valid_trade_cnt"].transform(lambda s: s.rolling(6, min_periods=6).sum())
    panel["pre6_vol_prev_yr_sum"] = g["pre6_vol_sum"].shift(12)
    panel["pre6_vol_yoy_pct"] = np.where(
        panel["pre6_vol_prev_yr_sum"] > 0,
        np.round((panel["pre6_vol_sum"] / panel["pre6_vol_prev_yr_sum"] - 1.0) * 100.0, 2),
        np.nan,
    )

    for h in (3, 6, 12):
        # 향후 h개월([t+1..t+h]) 누적 거래량과 정확히 1년 전 동기간([t+1-12..t+h-12]) 누적 거래량 비교
        fwd_sum = g["valid_trade_cnt"].transform(
            lambda s, k=h: s[::-1].rolling(k, min_periods=k).sum()[::-1].shift(-1)
        )
        prev_yr_same_window = g["valid_trade_cnt"].transform(
            lambda s, k=h: s[::-1].rolling(k, min_periods=k).sum()[::-1].shift(11)
        )
        panel[f"fwd{h}_vol_sum"] = fwd_sum
        panel[f"fwd{h}_vol_yoy_pct"] = np.where(
            fwd_sum.notna() & (prev_yr_same_window > 0),
            np.round((fwd_sum / prev_yr_same_window - 1.0) * 100.0, 2),
            np.nan,
        )

    # 통제변수: 직전 12개월 신규 최초분양(천 호당) 및 직전 6개월 인구 순이동(천 호당)
    sup_12m = g["initial_supply_units"].transform(lambda s: s.rolling(12, min_periods=1).sum())
    panel["rolling12_supply_per_1k"] = np.round(sup_12m / panel["housing_stock_used"] * 1000.0, 3)
    mig_6m = g["net_migration_persons"].transform(lambda s: s.rolling(6, min_periods=6).sum())
    panel["rolling6_net_mig_per_1k"] = np.round(mig_6m / panel["housing_stock_used"] * 1000.0, 3)

    return panel


# ---------------------------------------------------------------------------
# 3. 미분양 급증 사건 탐지, 인접 이벤트 묶기, 유사 비교군 매칭 및 민감도 점검
# ---------------------------------------------------------------------------
def detect_surge_events_and_compare(
    panel_df: pd.DataFrame,
    quantile_q: float = 0.90,
    scope_mode: str = "district",
    min_d3_per_1k: float = 2.0,
    merge_gap_months: int = 3,
    window_36m: tuple[str, str] = ("2023-11", "2026-10"),
    max_pre6_trend_gap_pp: float = 2.0,
) -> pd.DataFrame:
    """36개월 구간에서 미분양 급증 사건을 식별·병합하고, 사건 전 추세·가격대·공급 여건이 유사한 비교군과 전후 비교한다."""
    d_only = panel_df[~panel_df["is_city_total"]].copy()

    # 36개월 이력 점검 (README: 36개월 이력이 부족할 때는 추이표만 제시)
    hist_counts = d_only[d_only["unsold_per_1k"].notna()].groupby("sgg")["ym"].nunique()
    w36 = d_only[(d_only["ym"] >= window_36m[0]) & (d_only["ym"] <= window_36m[1])].copy()

    if scope_mode == "district":
        thresh_series = w36.groupby("sgg")["d3_unsold_per_1k"].transform(lambda s: s.quantile(quantile_q))
    elif scope_mode == "pooled":
        pooled_cut = float(w36["d3_unsold_per_1k"].quantile(quantile_q))
        thresh_series = pd.Series(pooled_cut, index=w36.index)
    else:
        raise ValueError(f"지원하지 않는 scope_mode: {scope_mode}")

    w36["threshold_per_1k"] = np.maximum(thresh_series, min_d3_per_1k)
    w36["is_raw_trigger"] = w36["d3_unsold_per_1k"] >= w36["threshold_per_1k"]

    # 비교군 제외용: 각 구·군의 완화된 급증 월(구군 상위 20% 이상이면서 +2.0/천호 이상) 목록
    q80_by_sgg = w36.groupby("sgg")["d3_unsold_per_1k"].transform(lambda s: s.quantile(0.80))
    busy_mask = w36["d3_unsold_per_1k"] >= np.maximum(q80_by_sgg, 2.0)
    busy_months_by_sgg: dict[str, list[str]] = {
        sgg: sub["ym"].tolist() for sgg, sub in w36[busy_mask].groupby("sgg")
    }

    # 인접 이벤트(3개월 이내 연속·재점화)를 최초 달(anchor_ym)로 묶기
    events_raw: list[dict[str, Any]] = []
    for sgg in BUSAN_DISTRICTS:
        if int(hist_counts.get(sgg, 0)) < 36:
            continue
        trig = w36[(w36["sgg"] == sgg) & w36["is_raw_trigger"]].sort_values("ym")
        if trig.empty:
            continue
        clusters: list[list[pd.Series]] = []
        for _, row in trig.iterrows():
            if not clusters or ym_diff(row["ym"], clusters[-1][-1]["ym"]) > merge_gap_months:
                clusters.append([row])
            else:
                clusters[-1].append(row)
        for cl in clusters:
            first_r = cl[0]
            peak_d3 = max(float(r["d3_unsold_per_1k"]) for r in cl)
            peak_unsold = max(int(r["total_unsold"]) for r in cl)
            events_raw.append(
                {
                    "sgg": sgg,
                    "event_ym": first_r["ym"],
                    "clustered_yms": ",".join(r["ym"] for r in cl),
                    "cluster_len_months": len(cl),
                    "threshold_used_per_1k": round(float(first_r["threshold_per_1k"]), 3),
                    "d3_unsold_units_at_start": int(first_r["d3_unsold_units"]),
                    "d3_unsold_per_1k_at_start": round(float(first_r["d3_unsold_per_1k"]), 3),
                    "wave_peak_d3_per_1k": round(peak_d3, 3),
                    "unsold_at_start": int(first_r["total_unsold"]),
                    "after_unsold_at_start": int(first_r["after_completion_unsold"]),
                    "wave_peak_unsold": peak_unsold,
                }
            )

    p_lookup = d_only.set_index(["sgg", "ym"])
    # 표준화 거리 계산용 시점별 표준편차
    sd_pre6 = float(w36["pre6_rone_chg_pct"].std() or 1.0)
    sd_pre12 = float(w36["pre12_rone_chg_pct"].std() or 1.0)
    sd_vol = float(w36["pre6_vol_yoy_pct"].std() or 25.0)
    sd_price = float(np.log(w36["rone_median_unit_price_k_sqm"].clip(lower=100)).std() or 0.35)
    sd_sup = float(w36["rolling12_supply_per_1k"].std() or 10.0)

    enriched_rows: list[dict[str, Any]] = []
    for ev in sorted(events_raw, key=lambda x: (x["event_ym"], x["sgg"])):
        sgg_i = ev["sgg"]
        t0 = ev["event_ym"]
        tr = p_lookup.loc[(sgg_i, t0)]

        # 후보 비교군 탐색: (1) [t0-6, t0+6] 내 급증 없음, (2) 월평균 거래량 15건 이상, (3) 사전 6개월 가격추세 격차 이내
        candidates: list[tuple[float, str]] = []
        for sgg_j in BUSAN_DISTRICTS:
            if sgg_j == sgg_i or (sgg_j, t0) not in p_lookup.index:
                continue
            has_nearby_surge = any(abs(ym_diff(bym, t0)) <= 6 for bym in busy_months_by_sgg.get(sgg_j, []))
            if has_nearby_surge:
                continue
            cr = p_lookup.loc[(sgg_j, t0)]
            if pd.isna(cr["pre6_vol_sum"]) or float(cr["pre6_vol_sum"]) < 90:  # 6개월 90건(월평균 15건) 미만 희박 구 제외
                continue
            if pd.isna(cr["pre6_rone_chg_pct"]) or pd.isna(tr["pre6_rone_chg_pct"]):
                continue
            pre6_gap = abs(float(cr["pre6_rone_chg_pct"]) - float(tr["pre6_rone_chg_pct"]))
            if pre6_gap > max_pre6_trend_gap_pp:
                continue

            d_pre6 = (float(cr["pre6_rone_chg_pct"]) - float(tr["pre6_rone_chg_pct"])) / sd_pre6
            d_pre12 = ((float(cr["pre12_rone_chg_pct"]) - float(tr["pre12_rone_chg_pct"])) / sd_pre12) if (pd.notna(cr["pre12_rone_chg_pct"]) and pd.notna(tr["pre12_rone_chg_pct"])) else 0.0
            d_vol = ((float(cr["pre6_vol_yoy_pct"]) - float(tr["pre6_vol_yoy_pct"])) / sd_vol) if (pd.notna(cr["pre6_vol_yoy_pct"]) and pd.notna(tr["pre6_vol_yoy_pct"])) else 0.0
            d_pr = (
                (np.log(max(float(cr["rone_median_unit_price_k_sqm"]), 100.0)) - np.log(max(float(tr["rone_median_unit_price_k_sqm"]), 100.0)))
                / sd_price
                if (pd.notna(cr["rone_median_unit_price_k_sqm"]) and pd.notna(tr["rone_median_unit_price_k_sqm"]))
                else 0.0
            )
            d_sup = (float(cr["rolling12_supply_per_1k"]) - float(tr["rolling12_supply_per_1k"])) / sd_sup
            dist_score = float(np.sqrt(2.0 * d_pre6**2 + 1.5 * d_pre12**2 + 1.0 * d_vol**2 + 1.5 * d_pr**2 + 1.0 * d_sup**2))
            candidates.append((dist_score, sgg_j))

        candidates.sort(key=lambda x: x[0])
        chosen = [c[1] for c in candidates[:2]]
        thin_treated = bool(pd.isna(tr["pre6_vol_sum"]) or float(tr["pre6_vol_sum"]) < 90)

        out = dict(ev)
        out["pre6_rone_chg_pct"] = _num_or_none(tr["pre6_rone_chg_pct"])
        out["pre12_rone_chg_pct"] = _num_or_none(tr["pre12_rone_chg_pct"])
        out["pre6_vol_yoy_pct"] = _num_or_none(tr["pre6_vol_yoy_pct"])
        out["unit_price_k_sqm_at_start"] = _num_or_none(tr["rone_median_unit_price_k_sqm"], 1)
        out["pre12_supply_per_1k"] = _num_or_none(tr["rolling12_supply_per_1k"], 2)

        if thin_treated:
            out["comparator_status"] = "표본희박_분석보류"
            out["comparators"] = ""
            out["match_distance"] = None
            out["comp_pre6_rone_chg_pct"] = None
        elif not chosen:
            out["comparator_status"] = "비교군부적합_분석보류"
            out["comparators"] = ""
            out["match_distance"] = None
            out["comp_pre6_rone_chg_pct"] = None
        else:
            out["comparator_status"] = f"매칭완료({len(chosen)}개구)"
            out["comparators"] = "+".join(chosen)
            out["match_distance"] = round(float(np.mean([c[0] for c in candidates[: len(chosen)]])), 3)
            out["comp_pre6_rone_chg_pct"] = round(
                float(np.mean([p_lookup.loc[(cj, t0)]["pre6_rone_chg_pct"] for cj in chosen])), 3
            )

        # 사후 3·6·12개월 변화율 및 비교군 대비 차이(%p) — 미래 미도래 구간은 반드시 None 유지
        for h in (3, 6, 12):
            if ym_add(t0, h) > LATEST_UNSOLD_YM:
                out[f"horizon_{h}m_status"] = "관측기간미도래_비움"
                for col in (
                    f"rone_chg_{h}m_pct",
                    f"comp_rone_chg_{h}m_pct",
                    f"rone_diff_{h}m_pp",
                    f"repeat_chg_{h}m_pct",
                    f"comp_repeat_chg_{h}m_pct",
                    f"repeat_diff_{h}m_pp",
                    f"vol_yoy_{h}m_pct",
                    f"comp_vol_yoy_{h}m_pct",
                    f"vol_yoy_diff_{h}m_pp",
                ):
                    out[col] = None
                continue

            out[f"horizon_{h}m_status"] = "관측완료"
            t_rone = _num_or_none(tr[f"fwd{h}_rone_chg_pct"])
            t_rep = _num_or_none(tr[f"fwd{h}_repeat_chg_pct"])
            t_vol = _num_or_none(tr[f"fwd{h}_vol_yoy_pct"], 2)
            out[f"rone_chg_{h}m_pct"] = t_rone
            out[f"repeat_chg_{h}m_pct"] = t_rep
            out[f"vol_yoy_{h}m_pct"] = t_vol

            if not chosen or thin_treated:
                out[f"comp_rone_chg_{h}m_pct"] = None
                out[f"rone_diff_{h}m_pp"] = None
                out[f"comp_repeat_chg_{h}m_pct"] = None
                out[f"repeat_diff_{h}m_pp"] = None
                out[f"comp_vol_yoy_{h}m_pct"] = None
                out[f"vol_yoy_diff_{h}m_pp"] = None
            else:
                c_rones = [float(p_lookup.loc[(cj, t0)][f"fwd{h}_rone_chg_pct"]) for cj in chosen if pd.notna(p_lookup.loc[(cj, t0)][f"fwd{h}_rone_chg_pct"])]
                c_reps = [float(p_lookup.loc[(cj, t0)][f"fwd{h}_repeat_chg_pct"]) for cj in chosen if pd.notna(p_lookup.loc[(cj, t0)][f"fwd{h}_repeat_chg_pct"])]
                c_vols = [float(p_lookup.loc[(cj, t0)][f"fwd{h}_vol_yoy_pct"]) for cj in chosen if pd.notna(p_lookup.loc[(cj, t0)][f"fwd{h}_vol_yoy_pct"])]

                c_rone_m = round(float(np.mean(c_rones)), 3) if c_rones else None
                c_rep_m = round(float(np.mean(c_reps)), 3) if c_reps else None
                c_vol_m = round(float(np.mean(c_vols)), 2) if c_vols else None

                out[f"comp_rone_chg_{h}m_pct"] = c_rone_m
                out[f"rone_diff_{h}m_pp"] = round(t_rone - c_rone_m, 3) if (t_rone is not None and c_rone_m is not None) else None
                out[f"comp_repeat_chg_{h}m_pct"] = c_rep_m
                out[f"repeat_diff_{h}m_pp"] = round(t_rep - c_rep_m, 3) if (t_rep is not None and c_rep_m is not None) else None
                out[f"comp_vol_yoy_{h}m_pct"] = c_vol_m
                out[f"vol_yoy_diff_{h}m_pp"] = round(t_vol - c_vol_m, 2) if (t_vol is not None and c_vol_m is not None) else None

        enriched_rows.append(out)

    return pd.DataFrame(enriched_rows)


def run_event_sensitivity_suite(panel_df: pd.DataFrame) -> pd.DataFrame:
    """상위 10% 예비 기준을 상위 20% 및 부산 전체 풀링 기준으로 바꾸었을 때 전후 격차(%p)가 유지되는지 점검한다."""
    specs = [
        ("1_주기준_구군내36개월_상위10%(최소+2/천호)", 0.90, "district", 2.0),
        ("2_민감도_구군내36개월_상위20%(최소+2/천호)", 0.80, "district", 2.0),
        ("3_민감도_부산전체36개월풀링_상위10%(+3.49/천호)", 0.90, "pooled", 0.5),
        ("4_민감도_부산전체36개월풀링_상위20%(+0.85/천호)", 0.80, "pooled", 0.5),
    ]
    rows: list[dict[str, Any]] = []
    for label, q, mode, floor_v in specs:
        ev_df = detect_surge_events_and_compare(panel_df, quantile_q=q, scope_mode=mode, min_d3_per_1k=floor_v)
        matched = ev_df[ev_df["comparator_status"].str.startswith("매칭완료")]
        rec: dict[str, Any] = {
            "spec_label": label,
            "quantile_pct": f"상위 {int(round((1 - q) * 100))}%",
            "scope_mode": "구·군별 자체 분포" if mode == "district" else "16개 구·군 풀링 분포",
            "min_floor_per_1k": floor_v,
            "total_events": int(len(ev_df)),
            "matched_events": int(len(matched)),
            "held_events": int(len(ev_df) - len(matched)),
        }
        for h in (3, 6, 12):
            r_col = f"rone_diff_{h}m_pp"
            rep_col = f"repeat_diff_{h}m_pp"
            v_col = f"vol_yoy_diff_{h}m_pp"
            r_obs = matched[r_col].dropna() if r_col in matched else pd.Series(dtype=float)
            rep_obs = matched[rep_col].dropna() if rep_col in matched else pd.Series(dtype=float)
            v_obs = matched[v_col].dropna() if v_col in matched else pd.Series(dtype=float)
            rec[f"obs_{h}m_n"] = int(len(r_obs))
            rec[f"rone_diff_{h}m_median_pp"] = round(float(r_obs.median()), 3) if not r_obs.empty else None
            rec[f"rone_diff_{h}m_mean_pp"] = round(float(r_obs.mean()), 3) if not r_obs.empty else None
            rec[f"repeat_diff_{h}m_median_pp"] = round(float(rep_obs.median()), 3) if not rep_obs.empty else None
            rec[f"vol_yoy_diff_{h}m_median_pp"] = round(float(v_obs.median()), 2) if not v_obs.empty else None
        rows.append(rec)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 4. 구·군 및 월 이원 고정효과(Two-way FE) 모형 (구·군 군집 표준오차)
# ---------------------------------------------------------------------------
def _fit_twoway_fe_clustered(
    df: pd.DataFrame,
    y_col: str,
    x_cols: list[str],
    entity_col: str = "sgg",
    time_col: str = "ym",
) -> list[dict[str, Any]]:
    """구·군 고정효과 + 월 고정효과 OLS와 구·군 군집 강건 표준오차(CR1)를 외부 패키지 없이 정확히 추정한다.

    왜 기준금리를 설명변수에 넣지 않는가:
    - 같은 달 전국 공통 금리는 월 고정효과(time_col 더미)와 선형 종속(완전 공선)이므로 README 지침대로 제외한다.
    """
    needed = [y_col, entity_col, time_col] + x_cols
    sub = df.dropna(subset=needed).copy().reset_index(drop=True)
    if len(sub) < 40:
        return []

    ent_dummies = pd.get_dummies(sub[entity_col], prefix="ent", drop_first=True, dtype=float)
    time_dummies = pd.get_dummies(sub[time_col], prefix="ym", drop_first=True, dtype=float)
    X_df = pd.concat(
        [pd.Series(1.0, index=sub.index, name="const"), sub[x_cols].astype(float), ent_dummies, time_dummies],
        axis=1,
    )
    X = X_df.to_numpy(dtype=float)
    y = sub[y_col].to_numpy(dtype=float)
    n, k = X.shape

    beta, _, _, _ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    rss = float(resid @ resid)
    tss = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - rss / tss if tss > 0 else 0.0

    # Within R^2 (구·군 및 월 고정효과만 넣은 귀무모형 대비 설명력)
    X0 = pd.concat([pd.Series(1.0, index=sub.index, name="const"), ent_dummies, time_dummies], axis=1).to_numpy(dtype=float)
    b0, _, _, _ = np.linalg.lstsq(X0, y, rcond=None)
    rss0 = float(((y - X0 @ b0) ** 2).sum())
    within_r2 = 1.0 - rss / rss0 if rss0 > 0 else 0.0

    xtx_inv = np.linalg.pinv(X.T @ X)
    clusters = sub[entity_col].unique()
    g_cnt = len(clusters)
    meat = np.zeros((k, k), dtype=float)
    for cl in clusters:
        idx = (sub[entity_col] == cl).to_numpy()
        Xg = X[idx]
        ug = resid[idx]
        score_g = Xg.T @ ug
        meat += np.outer(score_g, score_g)

    dof_scale = (g_cnt / max(g_cnt - 1, 1)) * ((n - 1) / max(n - k, 1))
    vcov = dof_scale * (xtx_inv @ meat @ xtx_inv)
    se = np.sqrt(np.maximum(np.diag(vcov), 1e-18))

    out = []
    for idx_x, col_name in enumerate(x_cols, start=1):
        coef = float(beta[idx_x])
        stderr = float(se[idx_x])
        t_stat = coef / stderr if stderr > 0 else 0.0
        out.append(
            {
                "dependent_var": y_col,
                "regressor": col_name,
                "coef": round(coef, 4),
                "cluster_se": round(stderr, 4),
                "t_stat": round(t_stat, 2),
                "n_obs": int(n),
                "n_districts": int(g_cnt),
                "n_months": int(sub[time_col].nunique()),
                "r2_total": round(r2, 4),
                "r2_within": round(within_r2, 4),
                "fixed_effects": "구·군 FE + 월 FE (전국 공통 금리는 월 FE에 흡수되어 중복 미투입)",
            }
        )
    return out


def estimate_phase3_fe_models(panel_df: pd.DataFrame) -> pd.DataFrame:
    """선행 하락·신규 공급·인구 순이동을 통제한 이원 고정효과 점검 모형 5종을 추정한다."""
    d_only = panel_df[~panel_df["is_city_total"] & (panel_df["ym"] >= "2022-02")].copy()
    specs = [
        ("M1_RONE매매지수_향후3개월변화율(%)", "fwd3_rone_chg_pct", ["d3_unsold_per_1k", "unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
        ("M2_RONE매매지수_향후6개월변화율(%)", "fwd6_rone_chg_pct", ["d3_unsold_per_1k", "unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
        ("M3_RONE매매지수_향후12개월변화율(%)", "fwd12_rone_chg_pct", ["d3_unsold_per_1k", "unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
        ("M4_RONE매매지수_향후6개월_준공전후분리(%)", "fwd6_rone_chg_pct", ["before_unsold_per_1k", "after_unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
        ("M5_실거래반복관측지수_향후6개월변화율(%)", "fwd6_repeat_chg_pct", ["d3_unsold_per_1k", "unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
        ("M6_유효실거래량_향후6개월전년동기비(%)", "fwd6_vol_yoy_pct", ["d3_unsold_per_1k", "unsold_per_1k", "pre6_rone_chg_pct", "rolling12_supply_per_1k", "rolling6_net_mig_per_1k"]),
    ]
    rows: list[dict[str, Any]] = []
    for model_id, y_col, x_cols in specs:
        res = _fit_twoway_fe_clustered(d_only, y_col=y_col, x_cols=x_cols)
        for r in res:
            rows.append({"model_id": model_id, **r})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 5. 가격 선행 하락·급증 후 반등 반례 추출 및 대연동·우동 기존 단지 궤적
# ---------------------------------------------------------------------------
def extract_counterexamples(events_df: pd.DataFrame) -> pd.DataFrame:
    """미분양 급증보다 가격 하락이 먼저 시작되었거나(역인과 가능성), 급증 후에도 가격이 상승한 반례를 정리한다."""
    rows: list[dict[str, Any]] = []
    for _, r in events_df.iterrows():
        pre6 = r.get("pre6_rone_chg_pct")
        fwd6 = r.get("rone_chg_6m_pct")
        fwd12 = r.get("rone_chg_12m_pct")
        diff6 = r.get("rone_diff_6m_pp")

        reasons: list[str] = []
        ctype = ""
        if pd.notna(pre6) and float(pre6) <= -1.0:
            ctype = "반례유형A_가격하락_선행(역인과·공통침체_가능성)"
            reasons.append(f"미분양 급증 전 6개월 동안 이미 R-ONE 매매지수가 {float(pre6):+.2f}% 하락한 뒤 미분양이 급증함")
        if (pd.notna(fwd6) and float(fwd6) >= 0.4) or (pd.notna(fwd12) and float(fwd12) >= 0.7):
            ctype = (ctype + " / " if ctype else "") + "반례유형B_급증후_기존아파트_가격반등"
            reasons.append(
                f"미분양 급증(+{r['d3_unsold_per_1k_at_start']}/천호) 이후에도 기존 아파트 매매지수가 "
                f"6개월 {f'{float(fwd6):+.2f}%' if pd.notna(fwd6) else '미도래'}, "
                f"12개월 {f'{float(fwd12):+.2f}%' if pd.notna(fwd12) else '미도래'} 상승"
            )
        if not reasons:
            continue
        rows.append(
            {
                "counterexample_type": ctype,
                "sgg": r["sgg"],
                "event_ym": r["event_ym"],
                "unsold_at_start": r["unsold_at_start"],
                "d3_unsold_per_1k": r["d3_unsold_per_1k_at_start"],
                "pre6_rone_chg_pct": pre6,
                "rone_chg_6m_pct": fwd6,
                "rone_chg_12m_pct": fwd12,
                "comparators": r["comparators"],
                "rone_diff_6m_pp": diff6,
                "interpretation_note": " · ".join(reasons) + " (미분양→가격하락 단방향 인과로 해석 불가)",
            }
        )
    return pd.DataFrame(rows)


def _norm_brand_key(name: Any) -> str:
    """한·영 브랜드 표기 차이('아이파크' vs 'I PARK' 등)를 통일한 비교 키를 반환한다."""
    s = str(name or "").upper().replace("I PARK", "아이파크").replace("IPARK", "아이파크").replace("SK VIEW", "에스케이뷰").replace("SKVIEW", "에스케이뷰")
    return normalize_project_name(s)


def build_dong_existing_trajectories(
    dong_specs: tuple[tuple[str, str], ...],
    valid_trades_df: pd.DataFrame,
    notices_df: pd.DataFrame,
    links_df: pd.DataFrame,
    masters_df: pd.DataFrame,
) -> pd.DataFrame:
    """남구 대연동·해운대구 우동 사례: 단지별 유효 거래 수와 공개 미분양 매칭 여부를 먼저 제시하고 시세 흐름을 병기한다."""
    df = valid_trades_df.copy()
    df["floor_tier"] = df["floor"].apply(classify_floor_tier)
    df["area_2sqm"] = (np.round(df["exclusive_area_sqm"].astype(float) / 2.0) * 2.0).round(1)
    df["cell_id"] = df["complex_key"].astype(str) + "|" + df["area_2sqm"].astype(str) + "|" + df["floor_tier"].fillna("미상")
    df["norm_cname"] = df["complex_name"].apply(_norm_brand_key)

    masters_norm = masters_df.copy()
    masters_norm["norm_cname"] = masters_norm["canonical_name"].apply(_norm_brand_key)

    rows: list[dict[str, Any]] = []
    for sgg, emd in dong_specs:
        case_name = f"{sgg} {emd}"
        sub_t = df[(df["sgg"] == sgg) & (df["emd"] == emd)].copy()
        cell_months = sub_t[sub_t["floor_tier"].notna()].groupby("cell_id")["contract_ym"].nunique()
        rep_cells = set(cell_months[cell_months >= 2].index)

        # 1) 청약홈 최초 분양 단지 (유효 실거래 매칭 수 + 공개 미분양 매칭 여부 우선 제시)
        n_sub = notices_df[
            (notices_df["sgg"] == sgg)
            & (notices_df["emd"] == emd)
            & notices_df["is_initial_supply"].astype(bool)
            & (notices_df["notice_ym"] <= LATEST_UNSOLD_YM)
        ].sort_values("notice_date")
        l_map = links_df.set_index("pblanc_no") if not links_df.empty else pd.DataFrame()

        for _, n in n_sub.iterrows():
            pno = n["pblanc_no"]
            l_row = l_map.loc[pno] if pno in l_map.index else None
            u_status = str(l_row["unsold_disclosure_status"]) if l_row is not None else "미확인(비공개_또는_완판)"
            u_2610 = l_row["latest_202610_unsold"] if (l_row is not None and pd.notna(l_row["latest_202610_unsold"])) else None

            # 동일 본번 매칭 또는 정규화 단지명 일치 실거래 확인
            n_key = _norm_brand_key(n["house_name"])
            lot_mask = (sub_t["bonbun"] == str(n.get("bonbun", ""))) & (str(n.get("bonbun", "")) != "")
            name_mask = (sub_t["norm_cname"] == n_key) & (n_key != "")
            matched_rt = sub_t[lot_mask | name_mask]
            rows.append(
                {
                    "case": case_name,
                    "complex_role": "1_청약홈_최초분양단지",
                    "complex_name": n["house_name"],
                    "valid_dedup_trades_2021_202610": int(len(matched_rt)),
                    "repeat_cell_trades": int(matched_rt["cell_id"].isin(rep_cells).sum()),
                    "public_unsold_match_status": u_status,
                    "unsold_202610_units": int(u_2610) if u_2610 is not None else None,
                    "build_or_notice_info": f"공고 {n['notice_date']} ({int(n['total_supply_cnt'] or 0)}세대)",
                    "median_per_sqm_2023H2": _period_med(matched_rt, "2023-07", "2023-12"),
                    "median_per_sqm_2024H2": _period_med(matched_rt, "2024-07", "2024-12"),
                    "median_per_sqm_2025H2": _period_med(matched_rt, "2025-07", "2025-12"),
                    "median_per_sqm_2026_05_10": _period_med(matched_rt, "2026-05", "2026-10"),
                    "chg_2024H2_to_2026_pct": _pct_chg(
                        _period_med(matched_rt, "2024-07", "2024-12"),
                        _period_med(matched_rt, "2026-05", "2026-10"),
                    ),
                }
            )

        # 2) 청약홈 외 부산시 공개 미분양 사업장 중 미등재분 보강
        linked_uids = set(links_df["linked_project_uid"].dropna().tolist()) if not links_df.empty else set()
        m_sub = masters_norm[(masters_norm["sgg"] == sgg) & (masters_norm["emd"] == emd) & (~masters_norm["project_uid"].isin(linked_uids))]
        for _, m in m_sub.iterrows():
            m_key = m["norm_cname"]
            matched_rt = sub_t[(sub_t["norm_cname"] == m_key) & (m_key != "")]
            u_2610 = int(m["latest_observed_unsold"]) if m["last_observed_ym"] == LATEST_UNSOLD_YM and pd.notna(m["latest_observed_unsold"]) else None
            rows.append(
                {
                    "case": case_name,
                    "complex_role": "2_부산시_공개미분양단지(2022이전분양등)",
                    "complex_name": m["canonical_name"],
                    "valid_dedup_trades_2021_202610": int(len(matched_rt)),
                    "repeat_cell_trades": int(matched_rt["cell_id"].isin(rep_cells).sum()),
                    "public_unsold_match_status": f"부산시공개명단직접관측({m['tracking_status']})",
                    "unsold_202610_units": u_2610,
                    "build_or_notice_info": f"관측 {m['first_observed_ym']}~{m['last_observed_ym']} ({int(m['total_supply'] or 0)}세대)",
                    "median_per_sqm_2023H2": _period_med(matched_rt, "2023-07", "2023-12"),
                    "median_per_sqm_2024H2": _period_med(matched_rt, "2024-07", "2024-12"),
                    "median_per_sqm_2025H2": _period_med(matched_rt, "2025-07", "2025-12"),
                    "median_per_sqm_2026_05_10": _period_med(matched_rt, "2026-05", "2026-10"),
                    "chg_2024H2_to_2026_pct": _pct_chg(
                        _period_med(matched_rt, "2024-07", "2024-12"),
                        _period_med(matched_rt, "2026-05", "2026-10"),
                    ),
                }
            )

        # 3) 주변 주요 기존 아파트 상위 10개 단지 (유효 거래 수 기준, 반복관측 셀 거래 수 및 미분양 명단 해당여부 명시)
        for ck, g in sorted(sub_t.groupby("complex_key"), key=lambda x: -len(x[1]))[:10]:
            cname = ck.split("|")[-1]
            c_key = _norm_brand_key(cname)
            by = int(g["build_year"].median()) if g["build_year"].notna().any() else None
            m_hit = masters_norm[
                (masters_norm["sgg"] == sgg)
                & (masters_norm["emd"] == emd)
                & (masters_norm["norm_cname"] == c_key)
                & (c_key != "")
            ]
            if not m_hit.empty:
                mr = m_hit.iloc[0]
                u_stat = f"공개미분양매칭({mr['tracking_status']})"
                u_now = int(mr["latest_observed_unsold"]) if mr["last_observed_ym"] == LATEST_UNSOLD_YM and pd.notna(mr["latest_observed_unsold"]) else None
            else:
                u_stat = "공개미분양비대상_기축단지(또는_미관측)"
                u_now = None

            # 대표 전용면적대(최빈 2㎡ 버킷) 내부에서의 중위 단가 궤적 -> 평형 구성 왜곡 최소화
            dom_area = float(g["area_2sqm"].mode().iloc[0])
            g_dom = g[g["area_2sqm"] == dom_area]
            p23 = _period_med(g_dom, "2023-07", "2023-12")
            p24 = _period_med(g_dom, "2024-07", "2024-12")
            p25 = _period_med(g_dom, "2025-07", "2025-12")
            p26 = _period_med(g_dom, "2026-05", "2026-10")

            rows.append(
                {
                    "case": case_name,
                    "complex_role": "3_기존아파트_유효거래상위단지",
                    "complex_name": cname,
                    "valid_dedup_trades_2021_202610": int(len(g)),
                    "repeat_cell_trades": int(g["cell_id"].isin(rep_cells).sum()),
                    "public_unsold_match_status": u_stat,
                    "unsold_202610_units": u_now,
                    "build_or_notice_info": f"건축{by or '미상'} · 대표면적 {dom_area:.0f}㎡대({len(g_dom)}건)",
                    "median_per_sqm_2023H2": p23,
                    "median_per_sqm_2024H2": p24,
                    "median_per_sqm_2025H2": p25,
                    "median_per_sqm_2026_05_10": p26,
                    "chg_2024H2_to_2026_pct": _pct_chg(p24, p26),
                }
            )

    return pd.DataFrame(rows)


def _num_or_none(val: Any, ndigits: int = 3) -> float | None:
    if val is None or pd.isna(val):
        return None
    return round(float(val), ndigits)


def _period_med(sub_df: pd.DataFrame, ym_start: str, ym_end: str, min_n: int = 2) -> float | None:
    w = sub_df[(sub_df["contract_ym"] >= ym_start) & (sub_df["contract_ym"] <= ym_end)]
    if len(w) < min_n:
        return None
    return round(float(w["price_per_sqm_manwon"].median()), 1)


def _pct_chg(v0: float | None, v1: float | None) -> float | None:
    if v0 is None or v1 is None or v0 <= 0:
        return None
    return round((v1 / v0 - 1.0) * 100.0, 2)
