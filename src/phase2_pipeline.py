"""2단계 전체 실행기: 수집 → 지오코딩·연결 → 가설 분석 → DuckDB 적재 → reports/ 산출.

실행: python -m src.phase2_pipeline  (재수집 강제: --force)
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

import duckdb
import pandas as pd

from src.config import DUCKDB_PATH, REPORTS_DIR, ensure_directories
from src.phase2_analyzer import (
    audit_sudden_drops,
    build_district_case_table,
    build_dong_cases,
    build_trades_frame,
    compute_location_profile,
    compute_price_comparisons,
    compute_product_mix,
    compute_supply_hypothesis,
    judge_council_hypotheses,
)
from src.phase2_collector import (
    collect_applyhome_busan,
    collect_council_minute_27233,
    collect_geo_reference_data,
    collect_housing_stock_and_completions,
    collect_molit_rt_busan,
)
from src.phase2_database import store_phase2_tables
from src.phase2_matcher import build_spatial_catalog_and_geocode, link_notices_and_unsold_projects
from src.phase2_report import write_phase2_report


def load_phase1() -> dict[str, pd.DataFrame]:
    """1단계 검증 완료 테이블을 읽기 전용으로 불러온다."""
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        return {
            "district": con.execute("SELECT * FROM district_monthly").fetchdf(),
            "project": con.execute("SELECT * FROM project_monthly").fetchdf(),
            "unit": con.execute("SELECT * FROM project_unit_monthly").fetchdf(),
            "master": con.execute("SELECT * FROM project_master").fetchdf(),
            "recon": con.execute("SELECT * FROM reconciliation_monthly").fetchdf(),
        }
    finally:
        con.close()


def run(force: bool = False) -> dict[str, object]:
    ensure_directories()
    p1 = load_phase1()

    print("[1/5] 원천 수집(캐시 우선)")
    notices, units = collect_applyhome_busan(force=force)
    trades, rt_files = collect_molit_rt_busan(force=force)
    geo = collect_geo_reference_data(force=force)
    stock_comp = collect_housing_stock_and_completions(force=force)
    council = collect_council_minute_27233(force=force)

    print("[2/5] 지오코딩·사업장 연결")
    # 신규 추가되거나 캐시에 아직 없는 지번 주소만 증분 조회하여 parcel_jibun_cache.json에 저장한다.
    rt_cat, e_notices, e_masters = build_spatial_catalog_and_geocode(
        trades, notices, p1["master"].to_dict("records"), geo, lookup_missing=True
    )
    links, unlinked = link_notices_and_unsold_projects(e_notices, e_masters)

    print("[3/5] 가설 분석")
    tdf = build_trades_frame(trades, rt_cat)
    price_df = compute_price_comparisons(e_notices, units, tdf)
    supply_df = compute_supply_hypothesis(e_notices, stock_comp["stock_rows"], p1["district"], p1["project"])
    product_df = compute_product_mix(p1["unit"], p1["project"])
    location_df = compute_location_profile(e_notices, links, tdf, price_df, e_masters, p1["project"])
    drops_df = audit_sudden_drops(p1["district"], p1["project"])
    case_df = build_district_case_table(supply_df, p1["recon"], price_df, e_notices)
    dong_df = build_dong_cases((("남구", "대연동"), ("해운대구", "우동")), e_notices, links, e_masters, price_df, tdf)
    hyp_df = judge_council_hypotheses(supply_df, product_df, location_df, price_df, p1["recon"])

    print("[4/5] DuckDB 적재")
    notices_df = pd.DataFrame(e_notices)
    trades_store = tdf.drop(columns=["contract_dt"])
    counts = store_phase2_tables({
        "applyhome_notices": notices_df,
        "applyhome_units": pd.DataFrame(units),
        "rt_apt_trades": trades_store,
        "complex_coordinates": pd.DataFrame(list(rt_cat.values())),
        "district_housing_stock": pd.DataFrame(stock_comp["stock_rows"]),
        "notice_unsold_link": pd.DataFrame(links),
        "unlinked_unsold_projects": pd.DataFrame(unlinked),
        "price_comparisons": price_df,
        "supply_hypothesis_district": supply_df,
        "product_mix_unsold": product_df,
        "location_profile": location_df,
        "sudden_drop_audit": drops_df,
        "hypothesis_evidence": hyp_df,
    })

    print("[5/5] 보고서 산출")
    out = {
        "phase2_supply_district.csv": supply_df,
        "phase2_notice_linkage.csv": pd.DataFrame(links),
        "phase2_unlinked_unsold_projects.csv": pd.DataFrame(unlinked),
        "phase2_price_comparisons.csv": price_df,
        "phase2_product_mix.csv": product_df,
        "phase2_location_profile.csv": location_df,
        "phase2_case_studies.csv": case_df,
        "phase2_dong_cases.csv": dong_df,
        "phase2_sudden_drop_audit.csv": drops_df,
        "phase2_hypothesis_evidence.csv": hyp_df,
    }
    for fname, df in out.items():
        df.to_csv(REPORTS_DIR / fname, index=False, encoding="utf-8-sig")

    write_phase2_report(
        REPORTS_DIR / "phase2_analysis.md",
        notices=e_notices, trades_df=tdf, rt_files=rt_files,
        links=links, unlinked=unlinked, price_df=price_df, supply_df=supply_df, product_df=product_df,
        location_df=location_df, drops_df=drops_df, case_df=case_df, dong_df=dong_df, hyp_df=hyp_df,
        stock_comp=stock_comp, council=council,
    )
    print("DuckDB:", json.dumps(counts, ensure_ascii=False))
    return {"counts": counts, "generated_at": datetime.now().isoformat()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="부산 미분양 2단계(왜 남았나) 파이프라인")
    ap.add_argument("--force", action="store_true", help="원천 캐시를 무시하고 재수집")
    run(force=ap.parse_args().force)
