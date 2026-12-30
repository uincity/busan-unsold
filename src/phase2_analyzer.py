"""2단계(왜 남았나) 가설 검증 분석 모듈.

설계 의도:
- 공급·가격·상품입지 3대 가설과 시의회 제기 가설 4종을 '관측 사실 → 검증 지표 → 판정(지지/반박/혼재/유보)'
  구조로 계산한다. 판정 기준은 코드에 명시하여 재현 가능하게 한다.
- 미분양은 월말 잔량이므로 여러 달을 합산하지 않는다. 감소분은 계약(판매)으로 간주하지 않는다.
- 구·군 수치를 동·단지에 배분하지 않는다. 동 사례는 해당 동에서 실제 관측된 공고·공개사업장·실거래만 사용한다.
"""
from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from src.config import BUSAN_DISTRICTS
from src.phase2_matcher import HIGH_PRECISION_TIERS, normalize_project_name

LATEST_UNSOLD_YM = "2026-10"
WINDOW_12M = ("2025-11", "2026-10")
WINDOW_36M = ("2023-11", "2026-10")
MIN_COMPARATOR_N = 5
# (조건 라벨, 반경 m, 기간 개월) — README 시작값. 표본 5건 미만이면 다음 단계로 확장한다.
COMPARATOR_TIERS: tuple[tuple[str, int, int], ...] = (
    ("1km_6m", 1000, 6),
    ("2km_6m", 2000, 6),
    ("2km_12m", 2000, 12),
)
AREA_TOLERANCE = 0.05
MAX_BUILDING_AGE_YEARS = 10
SELF_EXCLUSION_RADIUS_M = 150.0
PRICE_COORD_TIERS = frozenset(
    {
        "molit_marker_exact",
        "parcel_jibun_exact",
        "osm_addr_exact",
        "osm_building_name",
        "same_lot_rt_complex",
    }
)


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------
def haversine_vec(lat: float, lon: float, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """한 점과 다수 좌표 간 거리(m)를 벡터 연산으로 계산한다."""
    r_earth = 6371000.0
    p1 = np.radians(lat)
    p2 = np.radians(lats)
    dp = p2 - p1
    dl = np.radians(lons - lon)
    a = np.sin(dp / 2.0) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2.0) ** 2
    return 2.0 * r_earth * np.arcsin(np.minimum(1.0, np.sqrt(a)))


def add_months(d: date, months: int) -> date:
    """날짜에 개월 수를 더한다(일자는 1일로 정규화하지 않고 말일 보정만 수행)."""
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    import calendar

    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def ym_diff(ym_a: str, ym_b: str) -> int:
    """ym_a - ym_b 개월 수."""
    return (int(ym_a[:4]) - int(ym_b[:4])) * 12 + (int(ym_a[5:7]) - int(ym_b[5:7]))


def classify_area_bucket(area_sqm: float | None) -> str:
    """전용면적을 84㎡ 안팎(79~85㎡)·대형(85㎡ 초과)·중소형·소형으로 구분한다.

    원본이 '60~85㎡' 같은 포괄 구간만 있는 경우에는 이 함수를 쓰지 않고 '구간표기_84단정불가'로 남긴다.
    """
    if area_sqm is None or (isinstance(area_sqm, float) and np.isnan(area_sqm)):
        return "면적미상"
    if area_sqm > 85.0:
        return "대형_85초과"
    if area_sqm >= 79.0:
        return "84안팎_79_85"
    if area_sqm >= 60.0:
        return "중소형_60_79미만"
    return "소형_60미만"


def build_trades_frame(
    trades: list[dict[str, Any]],
    rt_catalog: dict[tuple[str, str, str, str, str], dict[str, Any]],
) -> pd.DataFrame:
    """실거래 리스트에 단지 좌표·정밀도를 결합한 분석용 데이터프레임을 만든다."""
    df = pd.DataFrame(trades)
    keys = list(zip(df["sgg"], df["emd"], df["bonbun"], df["bubun"], df["complex_name"]))
    df["lat"] = [rt_catalog.get(k, {}).get("lat") for k in keys]
    df["lon"] = [rt_catalog.get(k, {}).get("lon") for k in keys]
    df["coord_precision"] = [rt_catalog.get(k, {}).get("coord_precision", "unmatched") for k in keys]
    df["contract_dt"] = pd.to_datetime(df["contract_date"], errors="coerce")
    df["complex_key"] = [f"{k[0]}|{k[1]}|{k[2]}-{k[3]}|{k[4]}" for k in keys]
    return df


# ---------------------------------------------------------------------------
# 가격 가설: 비교군 선정과 분양가 프리미엄
# ---------------------------------------------------------------------------
def select_comparators(
    trades_df: pd.DataFrame,
    lat: float,
    lon: float,
    ref_date: date,
    area_sqm: float,
    ref_year: int,
    min_n: int = MIN_COMPARATOR_N,
    exclude_provisional: bool = False,
    dist_cache: np.ndarray | None = None,
) -> tuple[str, pd.DataFrame]:
    """README 규칙(1km·6개월 → 2km·6개월 → 2km·12개월 → 유보)에 따라 비교 거래를 선정한다.

    공통 필터: 계약취소 제외, 전용면적 ±5%, 준공(건축년도) 기준일로부터 10년 이내,
    대상 단지 자신(반경 150m 이내이면서 건축년도가 기준연도-1 이후인 신축)은 제외.
    """
    if trades_df.empty:
        return "표본부족_유보", trades_df.iloc[0:0]
    dist = dist_cache if dist_cache is not None else haversine_vec(
        lat, lon, trades_df["lat"].to_numpy(dtype=float), trades_df["lon"].to_numpy(dtype=float)
    )
    by = trades_df["build_year"].fillna(0).to_numpy()
    area = trades_df["exclusive_area_sqm"].to_numpy(dtype=float)
    base_mask = (
        (~trades_df["is_cancelled"].to_numpy(dtype=bool))
        & (np.abs(area - area_sqm) <= area_sqm * AREA_TOLERANCE)
        & (by >= ref_year - MAX_BUILDING_AGE_YEARS)
        & (by <= ref_year)
        & ~((dist <= SELF_EXCLUSION_RADIUS_M) & (by >= ref_year - 1))
        & ~np.isnan(dist)
    )
    if exclude_provisional:
        base_mask &= ~trades_df["is_provisional"].to_numpy(dtype=bool)
    ref_ts = pd.Timestamp(ref_date)
    cdt = trades_df["contract_dt"]
    for label, radius, months in COMPARATOR_TIERS:
        start_ts = pd.Timestamp(add_months(ref_date, -months))
        mask = base_mask & (dist <= radius) & (cdt >= start_ts).to_numpy() & (cdt < ref_ts).to_numpy()
        sub = trades_df.loc[mask]
        if len(sub) >= min_n:
            return label, sub.assign(distance_m=dist[mask])
    return "표본부족_유보", sub


def compute_premium_pct(sale_price_per_sqm: float | None, comparator_prices: pd.Series) -> float | None:
    """(분양가 전용㎡당 ÷ 비교 거래 전용㎡당 중앙값 − 1) × 100."""
    if sale_price_per_sqm is None or comparator_prices is None or len(comparator_prices) == 0:
        return None
    med = float(np.median(comparator_prices.to_numpy(dtype=float)))
    if med <= 0:
        return None
    return round((sale_price_per_sqm / med - 1.0) * 100.0, 2)


def compute_price_comparisons(
    notices: list[dict[str, Any]],
    units: list[dict[str, Any]],
    trades_df: pd.DataFrame,
    current_ref_date: date = date(2026, 11, 1),
) -> pd.DataFrame:
    """주택형별 최초 분양 당시 시세 비교와 현재(2026-05~10) 시세 비교를 분리 산출한다."""
    tdf = trades_df[trades_df["coord_precision"].isin(PRICE_COORD_TIERS)].reset_index(drop=True)
    lats = tdf["lat"].to_numpy(dtype=float)
    lons = tdf["lon"].to_numpy(dtype=float)
    rows: list[dict[str, Any]] = []

    for n in notices:
        if not n["is_initial_supply"] or n["notice_ym"] > LATEST_UNSOLD_YM:
            continue
        n_units = [u for u in units if u["pblanc_no"] == n["pblanc_no"]]
        loc_ok = n.get("lat") is not None and n.get("coord_precision") in PRICE_COORD_TIERS
        dist_all = haversine_vec(n["lat"], n["lon"], lats, lons) if loc_ok else None
        try:
            ref_d = date.fromisoformat(n["notice_date"])
        except ValueError:
            continue
        for u in n_units:
            area = u.get("exclusive_area_sqm")
            base = {
                "pblanc_no": n["pblanc_no"],
                "sgg": n["sgg"],
                "emd": n.get("emd", ""),
                "house_name": n["house_name"],
                "notice_date": n["notice_date"],
                "sale_timing_type": n.get("sale_timing_type"),
                "housing_type": u["housing_type"],
                "exclusive_area_sqm": area,
                "area_bucket": classify_area_bucket(area),
                "total_supply_cnt": u.get("total_supply_cnt"),
                "sale_price_total_manwon": u.get("max_sale_price_manwon"),
                "sale_price_per_sqm_manwon": u.get("price_per_excl_sqm_manwon"),
                "price_basis": "최고가 기준(청약홈 공급금액)",
                "coord_precision": n.get("coord_precision"),
                "nearest_station_name": n.get("nearest_station_name"),
                "nearest_station_dist_m": n.get("nearest_station_dist_m"),
            }
            if not loc_ok or not area:
                rows.append({**base, "launch_tier": "위치정밀도부족_유보", "launch_n": 0, "current_tier": "위치정밀도부족_유보", "current_n": 0})
                continue
            out = dict(base)
            for prefix, rdate, ryear, excl_prov in (
                ("launch", ref_d, ref_d.year, False),
                ("current", current_ref_date, current_ref_date.year, True),
            ):
                tier, sub = select_comparators(
                    tdf, n["lat"], n["lon"], rdate, float(area), ryear,
                    exclude_provisional=excl_prov, dist_cache=dist_all,
                )
                out[f"{prefix}_tier"] = tier
                out[f"{prefix}_n"] = int(len(sub))
                if len(sub):
                    out[f"{prefix}_cmp_complex_n"] = int(sub["complex_key"].nunique())
                    out[f"{prefix}_cmp_complexes"] = " / ".join(
                        f"{key}({count})" for key, count in sub["complex_key"].value_counts().items()
                    )
                if tier != "표본부족_유보":
                    out[f"{prefix}_cmp_median_per_sqm_manwon"] = round(float(sub["price_per_sqm_manwon"].median()), 2)
                    out[f"{prefix}_cmp_median_total_manwon"] = int(sub["price_manwon"].median())
                    out[f"{prefix}_cmp_median_build_year"] = int(sub["build_year"].median())
                    out[f"{prefix}_cmp_median_floor"] = float(sub["floor"].median()) if sub["floor"].notna().any() else None
                    out[f"{prefix}_cmp_top_complexes"] = " / ".join(
                        f"{k.split('|')[-1]}({c})" for k, c in sub["complex_key"].value_counts().head(3).items()
                    )
                    out[f"{prefix}_premium_pct"] = compute_premium_pct(u.get("price_per_excl_sqm_manwon"), sub["price_per_sqm_manwon"])
            rows.append(out)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 공급 가설
# ---------------------------------------------------------------------------
def compute_supply_hypothesis(
    notices: list[dict[str, Any]],
    stock_rows: list[dict[str, Any]],
    district_df: pd.DataFrame,
    project_df: pd.DataFrame,
) -> pd.DataFrame:
    """구·군별 최초 분양·입주예정·재고순증·미분양을 전년 주택 재고 1천 호당으로 비교한다."""
    stock = {r["sgg"]: r for r in stock_rows}
    d_latest = district_df[district_df["ym"] == LATEST_UNSOLD_YM].set_index("sgg")
    d_start = district_df[district_df["ym"] == "2025-10"].set_index("sgg")

    # 공개 사업장 준공 전→후 전환(사업장 단위, 공개 범위 한정): 연속 관측월에서 미준공→준공으로 바뀐 경우 직전월 잔여
    pdf = project_df[project_df["is_disclosed"]].sort_values(["project_uid", "ym"])
    pdf = pdf.assign(prev_status=pdf.groupby("project_uid")["completion_status"].shift(1),
                     prev_ym=pdf.groupby("project_uid")["ym"].shift(1),
                     prev_unsold_obs=pdf.groupby("project_uid")["curr_unsold"].shift(1))
    trans = pdf[(pdf["prev_status"] == "미준공") & (pdf["completion_status"] == "준공")]
    consecutive = [ym_diff(ym, previous) == 1 for ym, previous in zip(trans["ym"], trans["prev_ym"])]
    trans = trans.loc[consecutive]
    trans_12 = trans[(trans["ym"] >= WINDOW_12M[0]) & (trans["ym"] <= WINDOW_12M[1])]
    first_obs = pdf.groupby("project_uid").first().reset_index()
    first_12 = first_obs[(first_obs["ym"] >= WINDOW_12M[0]) & (first_obs["ym"] <= WINDOW_12M[1]) & (first_obs["ym"] > pdf["ym"].min())]

    rows = []
    for sgg in BUSAN_DISTRICTS:
        st = stock.get(sgg, {})
        base_stock = st.get("housing_total_2025")
        per_k = (lambda v: round(v / base_stock * 1000, 2) if base_stock and pd.notna(v) else None)
        ini = [n for n in notices if n["is_initial_supply"] and n["sgg"] == sgg and n["notice_ym"] <= LATEST_UNSOLD_YM]
        sup_12 = sum(n["total_supply_cnt"] or 0 for n in ini if WINDOW_12M[0] <= n["notice_ym"] <= WINDOW_12M[1])
        sup_36 = sum(n["total_supply_cnt"] or 0 for n in ini if WINDOW_36M[0] <= n["notice_ym"] <= WINDOW_36M[1])
        movein_12 = sum(n["total_supply_cnt"] or 0 for n in ini if n.get("move_in_ym") and WINDOW_12M[0] <= n["move_in_ym"] <= WINDOW_12M[1])
        movein_next12 = sum(n["total_supply_cnt"] or 0 for n in ini if n.get("move_in_ym") and "2026-11" <= n["move_in_ym"] <= "2027-10")
        hu_cnt = sum(1 for n in ini if str(n.get("sale_timing_type", "")).startswith(("후분양", "준공후")))
        lt = d_latest.loc[sgg] if sgg in d_latest.index else None
        s0 = d_start.loc[sgg] if sgg in d_start.index else None
        tr_sgg = trans_12[trans_12["sgg"] == sgg]
        fo_sgg = first_12[first_12["sgg"] == sgg]
        rows.append({
            "sgg": sgg,
            "stock_basis": "KOSIS 주택총조사 2025-11-01(전년 말 대용)",
            "housing_stock_2024": st.get("housing_total_2024"),
            "housing_stock_2025": base_stock,
            "apt_stock_2024": st.get("apt_2024"),
            "apt_net_change_2024_2025": st.get("net_apt_change_2025"),
            "apt_net_change_per_1k": per_k(st.get("net_apt_change_2025")),
            "initial_supply_12m": sup_12,
            "initial_supply_12m_per_1k": per_k(sup_12),
            "initial_supply_36m": sup_36,
            "initial_supply_36m_per_1k": per_k(sup_36),
            "scheduled_movein_12m_lower_bound": movein_12,
            "scheduled_movein_12m_per_1k": per_k(movein_12),
            "scheduled_movein_next12m_lower_bound": movein_next12,
            "initial_notice_cnt_2022_2026": len(ini),
            "post_sale_notice_cnt": hu_cnt,
            "post_sale_share_pct": round(hu_cnt / len(ini) * 100, 1) if ini else None,
            "unsold_202610": int(lt["total_unsold"]) if lt is not None else None,
            "after_unsold_202610": int(lt["after_completion_unsold"]) if lt is not None else None,
            "unsold_202610_per_1k": per_k(int(lt["total_unsold"])) if lt is not None else None,
            "after_share_pct": round(lt["after_completion_unsold"] / lt["total_unsold"] * 100, 1) if (lt is not None and lt["total_unsold"]) else None,
            "large_gt85_share_of_unsold_pct": round(lt["area_gt85"] / lt["total_unsold"] * 100, 1) if (lt is not None and lt["total_unsold"]) else None,
            "chg_before_12m": int(lt["before_completion_unsold"] - s0["before_completion_unsold"]) if (lt is not None and s0 is not None) else None,
            "chg_after_12m": int(lt["after_completion_unsold"] - s0["after_completion_unsold"]) if (lt is not None and s0 is not None) else None,
            "disclosed_pre_to_post_conversion_12m": int(tr_sgg["prev_unsold_obs"].fillna(0).sum()),
            "disclosed_conversion_projects_12m": int(tr_sgg["project_uid"].nunique()),
            "disclosed_new_inflow_12m": int(fo_sgg["curr_unsold"].fillna(0).sum()),
        })
    df = pd.DataFrame(rows)
    df["supply_36m_rank"] = df["initial_supply_36m_per_1k"].rank(ascending=False, method="min").astype("Int64")
    df["unsold_per_1k_rank"] = df["unsold_202610_per_1k"].rank(ascending=False, method="min").astype("Int64")
    return df


def spearman(x: pd.Series, y: pd.Series) -> float | None:
    """16개 구·군 순위상관(서술용). 표본이 작아 유의성 판단에 쓰지 않는다."""
    m = x.notna() & y.notna()
    if m.sum() < 5:
        return None
    return round(float(x[m].rank().corr(y[m].rank())), 3)


# ---------------------------------------------------------------------------
# 상품·입지 가설
# ---------------------------------------------------------------------------
def compute_product_mix(unit_df: pd.DataFrame, project_df: pd.DataFrame) -> pd.DataFrame:
    """공개 사업장 2026-10 주택형별 잔여/공급 비율을 84㎡ 안팎과 대형으로 나눠 비교한다(분모=같은 사업장·주택형 공급)."""
    u = unit_df[unit_df["ym"] == LATEST_UNSOLD_YM].copy()
    u["bucket"] = u["area_sqm"].apply(classify_area_bucket)
    u["area_label_source"] = np.where(u["scale_raw"].astype(str).str.contains(r"^\d+\.\d+$"), "전용면적_소수점", "주택형표기(예:84A)")
    comp = project_df[project_df["ym"] == LATEST_UNSOLD_YM][["project_uid", "completion_status", "completion_ym"]].drop_duplicates("project_uid")
    u = u.merge(comp, on="project_uid", how="left", suffixes=("", "_p"))
    rows = []
    for scope, sub in [("부산전체_공개사업장", u)] + [(s, u[u["sgg"] == s]) for s in BUSAN_DISTRICTS]:
        for b in ("84안팎_79_85", "대형_85초과", "중소형_60_79미만", "소형_60미만"):
            sb = sub[sub["bucket"] == b]
            if sb.empty:
                continue
            sup = int(sb["total_supply"].sum())
            rem = int(sb["curr_unsold"].sum())
            rows.append({
                "scope": scope, "bucket": b,
                "projects": int(sb["project_uid"].nunique()), "unit_types": len(sb),
                "supply_denominator": sup, "remaining_unsold": rem,
                "remaining_ratio_pct": round(rem / sup * 100, 2) if sup else None,
            })
    return pd.DataFrame(rows)


def compute_location_profile(
    notices_enriched: list[dict[str, Any]],
    links: list[dict[str, Any]],
    trades_df: pd.DataFrame,
    price_df: pd.DataFrame,
    masters_enriched: list[dict[str, Any]],
    project_df: pd.DataFrame,
) -> pd.DataFrame:
    """공고 단지별 역 거리·세대수·주변 12개월 거래량·분양가 프리미엄·준공 후 경과기간을 잔여 상태별로 정리한다."""
    link_by = {l["pblanc_no"]: l for l in links}
    t12 = trades_df[(~trades_df["is_cancelled"]) & (trades_df["contract_dt"] >= "2025-11-01") & (trades_df["contract_dt"] < "2026-11-01") & trades_df["lat"].notna()]
    lats = t12["lat"].to_numpy(dtype=float)
    lons = t12["lon"].to_numpy(dtype=float)
    prem = price_df.groupby("pblanc_no")["launch_premium_pct"].median() if "launch_premium_pct" in price_df else pd.Series(dtype=float)
    p10 = project_df[(project_df["ym"] == LATEST_UNSOLD_YM) & project_df["is_disclosed"]].drop_duplicates("project_uid").set_index("project_uid")
    rows = []
    for n in notices_enriched:
        if not n["is_initial_supply"] or n["notice_ym"] > LATEST_UNSOLD_YM:
            continue
        l = link_by.get(n["pblanc_no"], {})
        vol = None
        if n.get("lat") is not None and n.get("coord_precision") in HIGH_PRECISION_TIERS:
            vol = int((haversine_vec(n["lat"], n["lon"], lats, lons) <= 1000).sum())
        status = l.get("unsold_disclosure_status", "")
        if "잔여확인" in status and "0호" not in status:
            grp = "A_202610공개잔여있음"
        elif "0호" in status or "완판확인" in status:
            grp = "B_공개명단상_0호관측"
        elif "표이탈" in status:
            grp = "C_공개후이탈_소진미상"
        else:
            grp = "D_공개명단미관측_미확인"
        months_after = None
        uid = l.get("linked_project_uid")
        if uid and uid in p10.index and p10.loc[uid, "completion_status"] == "준공" and p10.loc[uid, "completion_ym"]:
            months_after = ym_diff(LATEST_UNSOLD_YM, str(p10.loc[uid, "completion_ym"]))
        rows.append({
            "pblanc_no": n["pblanc_no"], "sgg": n["sgg"], "emd": n.get("emd"), "house_name": n["house_name"],
            "notice_date": n["notice_date"], "total_supply_cnt": n["total_supply_cnt"],
            "sale_timing_type": n.get("sale_timing_type"),
            "rank1_comp_rate": n.get("rank1_comp_rate"), "subscription_shortfall_cnt": n.get("subscription_shortfall_cnt"),
            "nearest_station_name": n.get("nearest_station_name"), "nearest_station_dist_m": n.get("nearest_station_dist_m"),
            "coord_precision": n.get("coord_precision"), "trades_1km_12m": vol,
            "launch_premium_median_pct": None if pd.isna(prem.get(n["pblanc_no"], np.nan)) else round(float(prem.get(n["pblanc_no"])), 2),
            "unsold_group": grp, "latest_202610_unsold": l.get("latest_202610_unsold"),
            "months_after_completion_202610": months_after,
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 급감월 감사
# ---------------------------------------------------------------------------
def audit_sudden_drops(district_df: pd.DataFrame, project_df: pd.DataFrame, threshold: int = -150) -> pd.DataFrame:
    """구·군 공식 감소폭이 큰 달을 공개 사업장 변화로 분해한다. 사유가 확인되지 않은 감소는 판매로 분류하지 않는다."""
    d = district_df[~district_df["is_city_total"]].sort_values(["sgg", "ym"]).copy()
    d["prev_ym"] = d.groupby("sgg")["ym"].shift(1)
    d["chg_total"] = d["total_unsold"] - d.groupby("sgg")["total_unsold"].shift(1)
    d["chg_after"] = d["after_completion_unsold"] - d.groupby("sgg")["after_completion_unsold"].shift(1)
    drops = d[(d["chg_total"] <= threshold) & (d["ym"] >= "2023-12")]
    pdf = project_df[project_df["is_disclosed"]]
    detail_months = set(pdf["ym"].unique())
    rows = []
    for _, r in drops.sort_values("chg_total").iterrows():
        sgg, ym, pym = r["sgg"], r["ym"], r["prev_ym"]
        base = {"ym": ym, "sgg": sgg, "official_chg_total": int(r["chg_total"]), "official_chg_after": int(r["chg_after"])}
        if ym not in detail_months or pym not in detail_months:
            rows.append({**base, "detail_available": False, "disclosed_chg": None, "unexplained_by_disclosed": None,
                         "dropped_out_projects": "", "top_decrease_projects": "",
                         "classification": "업체별 상세 미보유월_사유미확인(판매로 분류하지 않음)"})
            continue
        cur = pdf[(pdf["ym"] == ym) & (pdf["sgg"] == sgg)].set_index("project_uid")["curr_unsold"]
        prv = pdf[(pdf["ym"] == pym) & (pdf["sgg"] == sgg)].set_index("project_uid")["curr_unsold"]
        names = pdf[pdf["sgg"] == sgg].drop_duplicates("project_uid").set_index("project_uid")["project_name"]
        allu = sorted(set(cur.index) | set(prv.index))
        delta = {u: int(cur.get(u, 0)) - int(prv.get(u, 0)) for u in allu}
        dropped = [u for u in prv.index if u not in cur.index and prv[u] > 0]
        disc_chg = sum(delta.values())
        top = sorted(((v, u) for u, v in delta.items() if v < 0))[:4]
        unexplained = int(r["chg_total"]) - disc_chg
        if dropped and abs(sum(int(prv[u]) for u in dropped)) >= abs(int(r["chg_total"])) * 0.5:
            cls = "공개명단 이탈 중심(비공개 전환·일괄매각·공공매입·정정 여부 미확인, 판매로 분류하지 않음)"
        elif abs(disc_chg) >= abs(int(r["chg_total"])) * 0.5:
            cls = "공개 사업장 잔여 감소 중심(계약·매입·임대전환 구분 불가, 판매로 단정하지 않음)"
        else:
            cls = "비공개 물량 감소 중심(사업장 특정 불가)"
        rows.append({**base, "detail_available": True, "disclosed_chg": disc_chg, "unexplained_by_disclosed": unexplained,
                     "dropped_out_projects": " / ".join(f"{names.get(u, u)}({int(prv[u])}호)" for u in dropped),
                     "top_decrease_projects": " / ".join(f"{names.get(u, u)}({v})" for v, u in top),
                     "classification": cls})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 사례 비교 및 시의회 가설 판정
# ---------------------------------------------------------------------------
def build_district_case_table(supply_df: pd.DataFrame, recon_df: pd.DataFrame, price_df: pd.DataFrame,
                              notices: list[dict[str, Any]], focus: tuple[str, ...] = ("강서구", "동구", "부산진구")) -> pd.DataFrame:
    """강서구·동구·부산진구 비교표(부산 중앙값 병기)."""
    r10 = recon_df[recon_df["ym"] == LATEST_UNSOLD_YM].set_index("sgg")
    rows = []
    for sgg in list(focus) + ["부산16개구군_중앙값"]:
        if sgg == "부산16개구군_중앙값":
            s = supply_df.median(numeric_only=True)
            disc = float(r10.loc[[x for x in BUSAN_DISTRICTS if x in r10.index], "disclosure_rate_pct"].median())
            pr = price_df["launch_premium_pct"].median() if "launch_premium_pct" in price_df else None
            ini = [n for n in notices if n["is_initial_supply"] and n["notice_ym"] <= LATEST_UNSOLD_YM and n.get("rank1_comp_rate") is not None]
        else:
            s = supply_df.set_index("sgg").loc[sgg]
            disc = float(r10.loc[sgg, "disclosure_rate_pct"]) if sgg in r10.index and pd.notna(r10.loc[sgg, "disclosure_rate_pct"]) else None
            psub = price_df[price_df["sgg"] == sgg]
            pr = psub["launch_premium_pct"].median() if "launch_premium_pct" in psub and psub["launch_premium_pct"].notna().any() else None
            ini = [n for n in notices if n["is_initial_supply"] and n["sgg"] == sgg and n["notice_ym"] <= LATEST_UNSOLD_YM and n.get("rank1_comp_rate") is not None]
        short_share = round(sum(1 for n in ini if (n.get("subscription_shortfall_cnt") or 0) > 0) / len(ini) * 100, 1) if ini else None
        rows.append({
            "sgg": sgg,
            "unsold_202610": s.get("unsold_202610"), "unsold_per_1k": s.get("unsold_202610_per_1k"),
            "after_share_pct": s.get("after_share_pct"), "large_gt85_share_pct": s.get("large_gt85_share_of_unsold_pct"),
            "disclosure_rate_pct": disc,
            "initial_supply_36m_per_1k": s.get("initial_supply_36m_per_1k"), "initial_supply_12m_per_1k": s.get("initial_supply_12m_per_1k"),
            "apt_net_change_per_1k": s.get("apt_net_change_per_1k"), "post_sale_share_pct": s.get("post_sale_share_pct"),
            "launch_premium_median_pct": None if pr is None or pd.isna(pr) else round(float(pr), 2),
            "notices_with_comp_obs": len(ini), "notices_with_shortfall_share_pct": short_share,
        })
    return pd.DataFrame(rows)


def build_dong_cases(dong_specs: tuple[tuple[str, str], ...], notices_enriched, links, masters_enriched,
                     price_df: pd.DataFrame, trades_df: pd.DataFrame) -> pd.DataFrame:
    """남구 대연동·해운대구 우동 사례: 동 내부에서 관측된 공고·공개사업장·실거래만 사용한다(구 합계 배분 금지)."""
    link_by = {l["pblanc_no"]: l for l in links}
    rows = []
    for sgg, emd in dong_specs:
        for n in notices_enriched:
            if n["sgg"] != sgg or n.get("emd") != emd or not n["is_initial_supply"] or n["notice_ym"] > LATEST_UNSOLD_YM:
                continue
            l = link_by.get(n["pblanc_no"], {})
            ps = price_df[price_df["pblanc_no"] == n["pblanc_no"]]
            rows.append({
                "case": f"{sgg} {emd}", "record_type": "청약홈_최초분양공고", "name": n["house_name"], "date": n["notice_date"],
                "supply_or_volume": n["total_supply_cnt"], "rank1_comp_rate": n.get("rank1_comp_rate"),
                "subscription_shortfall_cnt": n.get("subscription_shortfall_cnt"),
                "unsold_link_status": l.get("unsold_disclosure_status"), "latest_202610_unsold": l.get("latest_202610_unsold"),
                "launch_tiers": " / ".join(sorted(ps["launch_tier"].dropna().astype(str).unique())) if not ps.empty else "",
                "launch_cmp_trades_total": int(ps["launch_n"].fillna(0).sum()) if not ps.empty else 0,
                "launch_premium_median_pct": round(float(ps["launch_premium_pct"].median()), 2) if ("launch_premium_pct" in ps and ps["launch_premium_pct"].notna().any()) else None,
                "current_premium_median_pct": round(float(ps["current_premium_pct"].median()), 2) if ("current_premium_pct" in ps and ps["current_premium_pct"].notna().any()) else None,
                "nearest_station": f"{n.get('nearest_station_name')}({n.get('nearest_station_dist_m')}m)",
            })
        for m in masters_enriched:
            if m["sgg"] == sgg and (m.get("emd") or "") == emd:
                rows.append({
                    "case": f"{sgg} {emd}", "record_type": "부산시_공개미분양사업장", "name": m["canonical_name"],
                    "date": f"{m['first_observed_ym']}~{m['last_observed_ym']}", "supply_or_volume": m.get("total_supply"),
                    "unsold_link_status": m.get("tracking_status"), "latest_202610_unsold": m.get("latest_observed_unsold") if m["last_observed_ym"] == LATEST_UNSOLD_YM else None,
                    "nearest_station": f"{m.get('nearest_station_name')}({m.get('nearest_station_dist_m')}m)",
                })
        t = trades_df[(trades_df["sgg"] == sgg) & (trades_df["emd"] == emd) & (~trades_df["is_cancelled"])
                      & (trades_df["contract_dt"] >= "2025-11-01") & (trades_df["contract_dt"] < "2026-11-01")]
        for ck, g in sorted(t.groupby("complex_key"), key=lambda x: -len(x[1]))[:12]:
            rows.append({
                "case": f"{sgg} {emd}", "record_type": "실거래_유효거래상위단지(2025-11~2026-10)", "name": ck.split("|")[-1],
                "date": f"건축{int(g['build_year'].median()) if g['build_year'].notna().any() else ''}",
                "supply_or_volume": len(g), "provisional_trades": int(g["is_provisional"].sum()),
                "median_per_sqm_manwon": round(float(g["price_per_sqm_manwon"].median()), 1),
            })
    return pd.DataFrame(rows)


def judge_council_hypotheses(supply_df: pd.DataFrame, product_df: pd.DataFrame, location_df: pd.DataFrame,
                             price_df: pd.DataFrame, recon_df: pd.DataFrame) -> pd.DataFrame:
    """시의회 회의록 가설 4종을 지표로 점검하고 지지/반박/혼재/판단유보를 기록한다.

    판정 규칙(명시): 해당 구 지표가 16개 구·군 중앙값보다 뚜렷이(1.5배 이상 또는 상위 3위 이내) 높으면 '지지',
    중앙값 이하이면 '반박', 그 사이 또는 지표 간 방향이 엇갈리면 '혼재', 공개율 20% 미만이라 단지 단위 근거가 없으면
    단지 차원 판정은 '판단유보'로 별도 표기한다.
    """
    s = supply_df.set_index("sgg")
    med = supply_df.median(numeric_only=True)
    r10 = recon_df[recon_df["ym"] == LATEST_UNSOLD_YM].set_index("sgg")
    rows = []

    def disc(sgg):
        v = r10.loc[sgg, "disclosure_rate_pct"] if sgg in r10.index else None
        return None if v is None or pd.isna(v) else float(v)

    # H1 강서구 집중 공급
    g = s.loc["강서구"]
    sup_ok = g["initial_supply_36m_per_1k"] >= 1.5 * med["initial_supply_36m_per_1k"] or g["supply_36m_rank"] <= 3
    net_ok = g["apt_net_change_per_1k"] >= 1.5 * med["apt_net_change_per_1k"]
    rows.append({"hypothesis": "강서구 집중 공급(시의회 27233)", "sgg": "강서구",
                 "evidence": f"최초분양 36개월 {g['initial_supply_36m_per_1k']}/천호(중앙값 {med['initial_supply_36m_per_1k']:.1f}, {int(g['supply_36m_rank'])}위), 아파트 재고 순증 {g['apt_net_change_per_1k']}/천호(중앙값 {med['apt_net_change_per_1k']:.1f}), 미분양 {g['unsold_202610_per_1k']}/천호({int(g['unsold_per_1k_rank'])}위), 준공후 비중 {g['after_share_pct']}%",
                 "district_verdict": "지지" if (sup_ok and net_ok) else ("혼재" if (sup_ok or net_ok) else "반박"),
                 "complex_level": f"판단유보(공개율 {disc('강서구')}%)" if (disc("강서구") or 0) < 20 else "단지 근거 일부 가능",
                 "caveat": "청약홈 공급세대는 2022-03 이후 공고분만 포함. 준공 후 미분양 0호로 현재 잔여는 전량 준공 전 물량."})
    # H2 해운대·수영 대형 총액
    for sgg in ("해운대구", "수영구"):
        x = s.loc[sgg]
        city_large = supply_df["large_gt85_share_of_unsold_pct"].median()
        pdist = price_df[(price_df["sgg"] == sgg) & (price_df["area_bucket"] == "대형_85초과")]
        tot_med = pdist["sale_price_total_manwon"].median() if not pdist.empty else None
        pm = product_df[(product_df["scope"] == sgg)].set_index("bucket")["remaining_ratio_pct"] if not product_df.empty else pd.Series(dtype=float)
        large_rem = f"{pm.get('대형_85초과')}%" if pd.notna(pm.get("대형_85초과")) else "공개표본없음"
        mid_rem = f"{pm.get('84안팎_79_85')}%" if pd.notna(pm.get("84안팎_79_85")) else "공개표본없음"
        large_share = x["large_gt85_share_of_unsold_pct"]
        verdict = "판단유보"
        if pd.notna(large_share):
            verdict = "대형 집중 지지·총액 영향 유보" if large_share > city_large and large_share >= 1.5 * city_large else "총액 영향 유보"
        rows.append({"hypothesis": "해운대·수영 대형 평형 총액 부담", "sgg": sgg,
                     "evidence": f"공식 미분양 중 85㎡초과 비중 {large_share}%(16개 구군 중앙값 {city_large:.1f}%), 대형 공고 최고가 총액 중앙값 {f'{int(tot_med):,}만원' if tot_med is not None and pd.notna(tot_med) else '미관측'}, 공개사업장 잔여율 대형 {large_rem} vs 84안팎 {mid_rem}",
                     "district_verdict": verdict,
                     "complex_level": f"판단유보(공개율 {disc(sgg)}%)" if (disc(sgg) or 0) < 20 else "공개 사업장 범위 내 확인",
                     "caveat": "면적 구간은 부산시 원표의 85㎡초과 구간 기준. 총액 부담은 소득·대출 자료 없이 직접 검증 불가."})
    # H3 사상구 입지
    loc = location_df[location_df["coord_precision"].isin(PRICE_COORD_TIERS)]
    sa = loc[loc["sgg"] == "사상구"]["nearest_station_dist_m"].median()
    allm = loc["nearest_station_dist_m"].median()
    x = s.loc["사상구"]
    rows.append({"hypothesis": "사상구 입지 여건", "sgg": "사상구",
                 "evidence": f"위치 확인 공고 단지의 최근접역 거리 중앙값 {round(sa) if pd.notna(sa) else '미확인'}m(부산 {round(allm) if pd.notna(allm) else '미확인'}m), 미분양 {x['unsold_202610_per_1k']}/천호({int(x['unsold_per_1k_rank'])}위), 최초분양 36개월 {x['initial_supply_36m_per_1k']}/천호",
                 "district_verdict": "반박(역 접근성 기준)" if (not pd.isna(sa) and sa <= allm) else ("지지(역 접근성 기준)" if not pd.isna(sa) else "판단유보"),
                 "complex_level": f"판단유보(공개율 {disc('사상구')}%)" if (disc("사상구") or 0) < 20 else "공개 사업장 범위 내 확인",
                 "caveat": "역 거리만 측정. 교육·환경·공업지역 인접성은 미측정(추가 자료 필요)."})
    # H4 부산진구 후분양
    x = s.loc["부산진구"]
    city_post = supply_df["post_sale_share_pct"].median()
    rows.append({"hypothesis": "부산진구 후분양 일시불 부담", "sgg": "부산진구",
                 "evidence": f"최초분양 공고 중 후분양(입주까지 12개월 이하) 비중 {x['post_sale_share_pct']}%(16개 구군 중앙값 {city_post:.1f}%), 준공후 비중 {x['after_share_pct']}%, 12개월 준공후 변화 {x['chg_after_12m']}호",
                 "district_verdict": "후분양 집중 근거 부족·자금 부담 유보" if x["post_sale_share_pct"] <= city_post else "자금 부담 유보",
                 "complex_level": f"공개율 {disc('부산진구')}%로 일부 사업장만 확인 가능",
                 "caveat": "입주예정월-공고월 12개월 이하를 후분양으로 정의(대용지표). 잔금 일시불·기존주택 매각 지연은 자료 없음."})
    return pd.DataFrame(rows)
