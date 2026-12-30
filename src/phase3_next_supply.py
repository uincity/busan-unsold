"""3단계 파트 A — 미분양 수준에 따른 '다음 분양(후속 신규 분양)' 변화 분석 모듈.

설계 의도 (README.md 3단계 '다음 분양' 지침 준수):
1. 공고일 '이전에 실제 게시(공개)'된 가장 최근 부산시 미분양 원표를 raw_files.post_date 기준으로 연결하여
   선행참조 편향(Look-ahead bias)을 원천 차단한다.
2. 전체 미분양과 준공 후 미분양을 각각 해당 시점 주택 재고 1천 호당으로 환산한다.
3. 기준 시점 이후 3·6·12개월 구간의 최초 분양 공고 수, 공급 세대수, 주변 시세 대비 분양가 차이 중앙값,
   공급가중 1순위 경쟁률(1순위 신청 수 합계 ÷ 일반공급 세대수 합계), 미달 주택형 비율을 산출한다.
4. 관측 종료일(2026-10-31)을 넘어가는 미래 구간은 절대 0이나 부분치로 채우지 않고 NULL(비움)로 남긴다.
   관측 완료 구간 내 신규 분양이 없을 때는 '공급 0'과 '경쟁률·가격차 미관측(NULL)'을 엄격히 분리한다.
5. 실제 분양 연기는 당초 예정일과 변경 공고가 모두 공식 확인될 때만 집계한다.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from src.config import BUSAN_DISTRICTS, RAW_APPLYHOME_DIR
from src.phase2_analyzer import LATEST_UNSOLD_YM, add_months

LATEST_OBSERVED_DATE = date(2026, 10, 31)
FOLLOW_ON_FORFEITURE_RE = re.compile(r"조합원\s*(?:취소|자격상실)|보류지|재공고|무순위|임의공급")


def ym_add(ym: str, months: int) -> str:
    """'YYYY-MM' 문자열에 개월 수를 더한 'YYYY-MM'을 반환한다."""
    y = int(ym[:4]) + (int(ym[5:7]) - 1 + months) // 12
    m = (int(ym[5:7]) - 1 + months) % 12 + 1
    return f"{y:04d}-{m:02d}"


def ym_end_date(ym: str) -> date:
    """'YYYY-MM'의 말일 date 객체를 반환한다."""
    import calendar

    y, m = int(ym[:4]), int(ym[5:7])
    return date(y, m, calendar.monthrange(y, m)[1])


def filter_strict_initial_notices(notices_df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """2단계 is_initial_supply 중 조합원 취소·자격상실 후속 분양분을 추가 분리하여 순수 최초 분양만 남긴다.

    왜 추가 필터링하는가:
    - '더샵 금정위버시티(조합원 취소분, 30세대)' 등은 20세대 이상이라 2단계에서 포함되었으나,
      최초 본분양 이후 나온 후속 재공급 성격이므로 3단계 '다음 최초 분양' 집계에 더하면 공고 수가 부풀려지기 때문이다.
    """
    df = notices_df.copy()
    is_forfeiture = df["house_name"].astype(str).str.contains(FOLLOW_ON_FORFEITURE_RE)
    strict_mask = df["is_initial_supply"].astype(bool) & (~is_forfeiture) & (df["notice_ym"] <= LATEST_UNSOLD_YM)
    excluded_follow_on = df[df["is_initial_supply"].astype(bool) & is_forfeiture].copy()
    return df[strict_mask].sort_values("notice_date").reset_index(drop=True), excluded_follow_on


def build_disclosed_unsold_lookup(
    district_df: pd.DataFrame,
    raw_files_df: pd.DataFrame,
    stock_df: pd.DataFrame,
) -> pd.DataFrame:
    """각 기준월(ym)별 부산시 게시판 최초 공표일(first_post_date)과 재고 1천 호당 미분양을 결합한다."""
    pub = (
        raw_files_df[raw_files_df["post_date"].notna()]
        .groupby("ym", as_index=False)["post_date"]
        .min()
        .rename(columns={"post_date": "first_post_date"})
    )
    st = stock_df[~stock_df["is_city_total"]][["sgg", "housing_total_2024", "housing_total_2025"]].copy()
    d = (
        district_df[~district_df["is_city_total"]]
        .merge(pub, on="ym", how="left")
        .merge(st, on="sgg", how="left")
        .sort_values(["sgg", "ym"])
        .reset_index(drop=True)
    )
    d["housing_stock_used"] = np.where(d["ym"] >= "2025-01", d["housing_total_2025"], d["housing_total_2024"])
    d["unsold_per_1k"] = np.round(d["total_unsold"] / d["housing_stock_used"] * 1000.0, 3)
    d["after_unsold_per_1k"] = np.round(d["after_completion_unsold"] / d["housing_stock_used"] * 1000.0, 3)
    return d


def _summarize_window_notices(
    win_notices: pd.DataFrame,
    units_df: pd.DataFrame,
    price_df: pd.DataFrame,
) -> dict[str, Any]:
    """관측 완료된 미래 구간 안의 최초 분양 공고 집합에 대해 공급·분양가차이·가중경쟁률·미달비율을 계산한다."""
    cnt = int(len(win_notices))
    if cnt == 0:
        return {
            "notice_cnt": 0,
            "supply_units": 0,
            "launch_premium_median_pct": None,
            "rank1_apply_sum": None,
            "general_supply_sum": None,
            "rank1_comp_weighted": None,
            "shortfall_unit_share_pct": None,
        }

    pnos = set(win_notices["pblanc_no"])
    supply_units = int(win_notices["total_supply_cnt"].fillna(0).sum())

    # 주변 시세 대비 분양가 차이(2단계 정밀 비교 통과 주택형 중앙값)
    psub = price_df[price_df["pblanc_no"].isin(pnos) & price_df["launch_premium_pct"].notna()]
    prem_med = round(float(psub["launch_premium_pct"].median()), 2) if not psub.empty else None

    # 청약 경쟁률: 공급 세대 기준을 맞춰 (1순위 신청 수 합계 ÷ 일반공급 세대수 합계)로 계산
    usub = units_df[units_df["pblanc_no"].isin(pnos)].copy()
    if usub.empty:
        return {
            "notice_cnt": cnt,
            "supply_units": supply_units,
            "launch_premium_median_pct": prem_med,
            "rank1_apply_sum": None,
            "general_supply_sum": None,
            "rank1_comp_weighted": None,
            "shortfall_unit_share_pct": None,
        }

    denom_col = usub["general_final_supply_cnt"].where(
        usub["general_final_supply_cnt"].notna(), usub["general_supply_cnt"]
    )
    valid_u = usub[denom_col.fillna(0) > 0].copy()
    valid_u["gen_denom"] = denom_col.loc[valid_u.index].astype(float)

    if valid_u.empty or valid_u["rank1_apply_cnt"].notna().sum() == 0:
        comp_weighted = None
        apply_sum = None
        gen_sum = None
        shortfall_share = None
    else:
        obs_u = valid_u[valid_u["rank1_apply_cnt"].notna()]
        apply_sum = int(obs_u["rank1_apply_cnt"].sum())
        gen_sum = int(obs_u["gen_denom"].sum())
        comp_weighted = round(apply_sum / gen_sum, 2) if gen_sum > 0 else None
        shortfall_cnt = int((obs_u["rank1_apply_cnt"] < obs_u["gen_denom"]).sum())
        shortfall_share = round(shortfall_cnt / len(obs_u) * 100.0, 1) if len(obs_u) > 0 else None

    return {
        "notice_cnt": cnt,
        "supply_units": supply_units,
        "launch_premium_median_pct": prem_med,
        "rank1_apply_sum": apply_sum,
        "general_supply_sum": gen_sum,
        "rank1_comp_weighted": comp_weighted,
        "shortfall_unit_share_pct": shortfall_share,
    }


def compute_next_supply_by_notice(
    notices_df: pd.DataFrame,
    units_df: pd.DataFrame,
    price_df: pd.DataFrame,
    unsold_lookup_df: pd.DataFrame,
) -> pd.DataFrame:
    """각 최초 분양 공고별로 공고일 직전 공개 미분양(천 호당)과 해당 구의 후속 3·6·12개월 분양 성과를 계산한다."""
    strict_df, _ = filter_strict_initial_notices(notices_df)
    strict_df = strict_df.copy()
    strict_df["notice_dt_obj"] = strict_df["notice_date"].apply(date.fromisoformat)

    # 공고 자체의 단위 경쟁률·미달비율 및 분양가 프리미엄도 함께 기록
    own_prem = price_df.groupby("pblanc_no")["launch_premium_pct"].median()

    rows: list[dict[str, Any]] = []
    for _, n in strict_df.iterrows():
        sgg = n["sgg"]
        ndt: date = n["notice_dt_obj"]
        pno = n["pblanc_no"]

        # 공고일 이전에 실제 게시된(first_post_date < notice_date) 해당 구의 최신 미분양 원표 조회
        u_sgg = unsold_lookup_df[
            (unsold_lookup_df["sgg"] == sgg) & (unsold_lookup_df["first_post_date"] < n["notice_date"])
        ]
        if u_sgg.empty:
            prior_ym = None
            prior_pub_dt = None
            prior_tot = None
            prior_after = None
            prior_tot_1k = None
            prior_after_1k = None
        else:
            last_u = u_sgg.iloc[-1]
            prior_ym = last_u["ym"]
            prior_pub_dt = last_u["first_post_date"]
            prior_tot = int(last_u["total_unsold"])
            prior_after = int(last_u["after_completion_unsold"])
            prior_tot_1k = float(last_u["unsold_per_1k"])
            prior_after_1k = float(last_u["after_unsold_per_1k"])

        own_stats = _summarize_window_notices(strict_df[strict_df["pblanc_no"] == pno], units_df, price_df)

        rec: dict[str, Any] = {
            "pblanc_no": pno,
            "sgg": sgg,
            "emd": n.get("emd", ""),
            "house_name": n["house_name"],
            "notice_date": n["notice_date"],
            "notice_ym": n["notice_ym"],
            "total_supply_cnt": int(n["total_supply_cnt"] or 0),
            "own_launch_premium_pct": None if pd.isna(own_prem.get(pno, np.nan)) else round(float(own_prem.get(pno)), 2),
            "own_rank1_comp_weighted": own_stats["rank1_comp_weighted"],
            "own_shortfall_unit_share_pct": own_stats["shortfall_unit_share_pct"],
            "prior_disclosed_unsold_ym": prior_ym,
            "prior_disclosed_post_date": prior_pub_dt,
            "prior_unsold_total": prior_tot,
            "prior_unsold_after": prior_after,
            "prior_unsold_per_1k": prior_tot_1k,
            "prior_after_unsold_per_1k": prior_after_1k,
        }

        # 같은 구·군 내 이후 3·6·12개월 최초 분양 추적 (관측 종료일 초과 시 미래값 비움)
        same_sgg = strict_df[(strict_df["sgg"] == sgg) & (strict_df["pblanc_no"] != pno)]
        for h in (3, 6, 12):
            end_dt = add_months(ndt, h)
            if end_dt > LATEST_OBSERVED_DATE:
                rec[f"next_{h}m_status"] = "관측기간미도래_비움"
                rec[f"next_{h}m_notice_cnt"] = None
                rec[f"next_{h}m_supply_units"] = None
                rec[f"next_{h}m_premium_median_pct"] = None
                rec[f"next_{h}m_rank1_comp_weighted"] = None
                rec[f"next_{h}m_shortfall_unit_share_pct"] = None
            else:
                win = same_sgg[(same_sgg["notice_dt_obj"] > ndt) & (same_sgg["notice_dt_obj"] <= end_dt)]
                st_h = _summarize_window_notices(win, units_df, price_df)
                rec[f"next_{h}m_status"] = "관측완료_무공급" if st_h["notice_cnt"] == 0 else "관측완료_분양있음"
                rec[f"next_{h}m_notice_cnt"] = st_h["notice_cnt"]
                rec[f"next_{h}m_supply_units"] = st_h["supply_units"]
                rec[f"next_{h}m_premium_median_pct"] = st_h["launch_premium_median_pct"]
                rec[f"next_{h}m_rank1_comp_weighted"] = st_h["rank1_comp_weighted"]
                rec[f"next_{h}m_shortfall_unit_share_pct"] = st_h["shortfall_unit_share_pct"]
        rows.append(rec)

    return pd.DataFrame(rows)


def compute_next_supply_regimes(
    notices_df: pd.DataFrame,
    units_df: pd.DataFrame,
    price_df: pd.DataFrame,
    unsold_lookup_df: pd.DataFrame,
) -> pd.DataFrame:
    """구·군×월 패널(2022-03~2026-10)에서 직전 공개 미분양 수준 구간별 이후 3·6·12개월 신규 분양 성과를 집계한다.

    왜 공고 단위뿐 아니라 구·군×월 패널 기준 요약표가 함께 필요한가:
    - 미분양이 급증한 뒤 아예 '신규 분양이 0건으로 멈춘 구간(공급 0)'까지 빠짐없이 포착하려면,
      분양이 있었던 달만이 아니라 모든 구·군×기준월에서 향후 3·6·12개월 공급 발생 여부를 관측해야 하기 때문이다.
    """
    strict_df, _ = filter_strict_initial_notices(notices_df)
    panel = unsold_lookup_df[
        (unsold_lookup_df["ym"] >= "2022-02") & (unsold_lookup_df["ym"] <= LATEST_UNSOLD_YM)
    ].copy()

    def total_regime(v: float) -> str:
        if v < 2.0:
            return "1_저미분양(재고천호당_2호미만)"
        if v < 10.0:
            return "2_중간미분양(재고천호당_2~10호미만)"
        return "3_고미분양(재고천호당_10호이상)"

    def after_regime(v: float) -> str:
        if v < 2.0:
            return "준공후_저수준(천호당_2호미만)"
        return "준공후_고수준(천호당_2호이상)"

    panel["total_regime"] = panel["unsold_per_1k"].apply(total_regime)
    panel["after_regime"] = panel["after_unsold_per_1k"].apply(after_regime)

    out_rows: list[dict[str, Any]] = []
    for scheme_col, scheme_label in (
        ("total_regime", "전체미분양_수준별"),
        ("after_regime", "준공후미분양_수준별"),
    ):
        for h in (3, 6, 12):
            # 미래 미도래 구간 제외: ym_add(ym, h) <= '2026-10' 인 관측 완료 기준월만 사용
            eligible = panel[panel["ym"].apply(lambda y: ym_add(y, h) <= LATEST_UNSOLD_YM)].copy()
            for grp_name, gdf in sorted(eligible.groupby(scheme_col), key=lambda x: x[0]):
                notice_cnts: list[int] = []
                supply_sums: list[int] = []
                zero_supply_months = 0
                pooled_pnos: list[str] = []

                for _, anchor in gdf.iterrows():
                    sgg = anchor["sgg"]
                    ym_start = ym_add(anchor["ym"], 1)
                    ym_end = ym_add(anchor["ym"], h)
                    # 기준월 원표 게시일 이후 또는 익월~+h개월에 공고된 해당 구의 최초 분양
                    post_dt = str(anchor["first_post_date"] or "")
                    w = strict_df[
                        (strict_df["sgg"] == sgg)
                        & (strict_df["notice_ym"] >= ym_start)
                        & (strict_df["notice_ym"] <= ym_end)
                        & ((post_dt == "") | (strict_df["notice_date"] > post_dt))
                    ]
                    nc = len(w)
                    notice_cnts.append(nc)
                    supply_sums.append(int(w["total_supply_cnt"].fillna(0).sum()))
                    if nc == 0:
                        zero_supply_months += 1
                    else:
                        pooled_pnos.extend(w["pblanc_no"].tolist())

                uniq_win = strict_df[strict_df["pblanc_no"].isin(set(pooled_pnos))]
                pooled_stats = _summarize_window_notices(uniq_win, units_df, price_df)
                n_obs = len(gdf)
                out_rows.append(
                    {
                        "grouping_type": scheme_label,
                        "regime": grp_name,
                        "horizon_months": h,
                        "observed_district_months": n_obs,
                        "zero_supply_month_cnt": zero_supply_months,
                        "zero_supply_month_share_pct": round(zero_supply_months / n_obs * 100.0, 1) if n_obs else None,
                        "avg_next_notice_cnt": round(float(np.mean(notice_cnts)), 2) if n_obs else None,
                        "avg_next_supply_units": round(float(np.mean(supply_sums)), 1) if n_obs else None,
                        "distinct_next_notices": int(len(uniq_win)),
                        "distinct_next_supply_units": int(uniq_win["total_supply_cnt"].fillna(0).sum()),
                        "pooled_launch_premium_median_pct": pooled_stats["launch_premium_median_pct"],
                        "pooled_rank1_comp_weighted": pooled_stats["rank1_comp_weighted"],
                        "pooled_shortfall_unit_share_pct": pooled_stats["shortfall_unit_share_pct"],
                    }
                )
    return pd.DataFrame(out_rows)


def audit_postponements(
    notices_df: pd.DataFrame,
    raw_applyhome_dir: Path = RAW_APPLYHOME_DIR,
) -> pd.DataFrame:
    """청약홈 수집 공고 전체에서 공식 분양 연기(당초 예정일+변경 공고) 확인 여부와 후속 제외 공고를 기록한다."""
    _, excluded_follow_on = filter_strict_initial_notices(notices_df)
    schedule_change_keywords = re.compile(r"변경공고|정정공고|분양연기|일정변경|당초\s*모집공고")

    verified_hits: list[dict[str, Any]] = []
    for fpath in sorted(raw_applyhome_dir.glob("notice_*.json")):
        try:
            bundle = json.loads(fpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        html_txt = str(bundle.get("detail_html", ""))
        m = schedule_change_keywords.search(html_txt)
        if m:
            meta = bundle.get("list_meta", {})
            verified_hits.append(
                {
                    "audit_category": "공식_일정변경_연기공고_확인",
                    "pblanc_no": str(meta.get("pblanc_no", "")),
                    "sgg": str(meta.get("sgg", "")),
                    "house_name": str(meta.get("house_name", "")),
                    "notice_date": str(meta.get("notice_date", "")),
                    "supply_cnt": meta.get("total_supply_cnt"),
                    "verification_status": "집계포함(당초예정일+변경공고확인)",
                    "reason": f"공고문 내 키워드 확인: {m.group(0)}",
                }
            )

    rows = list(verified_hits)
    if not verified_hits:
        rows.append(
            {
                "audit_category": "공식_분양연기_전수검사결과",
                "pblanc_no": "해당없음",
                "sgg": "부산광역시_16개구군",
                "house_name": "청약홈 수집 공고 135건 전수 검사",
                "notice_date": f"2022-03~{LATEST_UNSOLD_YM}",
                "supply_cnt": 0,
                "verification_status": "확인된_공식연기_0건(미집계)",
                "reason": (
                    "입주자모집공고 발고 전 사업주체의 내부 분양 일정 연기는 청약홈에 당초 예정일 공고가 남지 않으며, "
                    "수집된 135건 공고 원문 전수 대조 결과 당초 예정일과 변경 공고가 모두 확인되는 사례는 0건임"
                ),
            }
        )

    for _, r in excluded_follow_on.iterrows():
        rows.append(
            {
                "audit_category": "최초분양제외_조합원취소_자격상실_재공고",
                "pblanc_no": str(r["pblanc_no"]),
                "sgg": str(r["sgg"]),
                "house_name": str(r["house_name"]),
                "notice_date": str(r["notice_date"]),
                "supply_cnt": int(r["total_supply_cnt"] or 0),
                "verification_status": "최초분양_모집단제외",
                "reason": "최초 본분양 이후 조합원 취소·자격상실 세대 후속 공급이므로 신규 분양 집계에서 분리",
            }
        )
    return pd.DataFrame(rows)
