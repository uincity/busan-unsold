"""3단계 전체 실행 파이프라인: R-ONE·KOSIS 수집 → 다음 분양 분석 → 기존 아파트 사건·비교군·FE 분석 → DuckDB 적재 → reports/ 산출.

실행 명령: python -m src.phase3_pipeline  (원천 재수집 강제: --force)
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

import duckdb
import pandas as pd

from src.config import DUCKDB_PATH, REPORTS_DIR, ensure_directories
from src.phase2_analyzer import LATEST_UNSOLD_YM
from src.phase3_collector import collect_kosis_net_migration, collect_rone_indices
from src.phase3_database import store_phase3_tables
from src.phase3_existing_market import (
    build_dong_existing_trajectories,
    build_phase3_district_panel,
    clean_and_deduplicate_trades,
    compute_repeat_and_simple_trade_metrics,
    detect_surge_events_and_compare,
    estimate_phase3_fe_models,
    extract_counterexamples,
    run_event_sensitivity_suite,
)
from src.phase3_next_supply import (
    audit_postponements,
    build_disclosed_unsold_lookup,
    compute_next_supply_by_notice,
    compute_next_supply_regimes,
)
from src.phase3_report import write_phase3_report


def load_phase1_and_phase2() -> dict[str, pd.DataFrame]:
    """1·2단계 검증 완료 DuckDB 테이블을 읽기 전용으로 불러온다."""
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        return {
            "district": con.execute("SELECT * FROM district_monthly").fetchdf(),
            "raw_files": con.execute("SELECT * FROM raw_files").fetchdf(),
            "master": con.execute("SELECT * FROM project_master").fetchdf(),
            "notices": con.execute("SELECT * FROM applyhome_notices").fetchdf(),
            "units": con.execute("SELECT * FROM applyhome_units").fetchdf(),
            "trades": con.execute("SELECT * FROM rt_apt_trades").fetchdf(),
            "stock": con.execute("SELECT * FROM district_housing_stock").fetchdf(),
            "links": con.execute("SELECT * FROM notice_unsold_link").fetchdf(),
            "price": con.execute("SELECT * FROM price_comparisons").fetchdf(),
        }
    finally:
        con.close()


def run(force: bool = False) -> dict[str, object]:
    ensure_directories()
    prev = load_phase1_and_phase2()

    print("[1/5] R-ONE 가격지수·제공범위 및 KOSIS 월간 인구순이동 수집")
    rone_bundle = collect_rone_indices(force=force, min_ym="2021-01", max_ym=LATEST_UNSOLD_YM)
    rone_panel = rone_bundle["rone_panel"]
    coverage_df = rone_bundle["coverage_review"]
    mig_df = collect_kosis_net_migration(force=force, min_ym="2021-01", max_ym=LATEST_UNSOLD_YM)

    print("[2/5] 다음 분양(직전 공개 미분양 기준 3·6·12개월 후속 공급·분양가·경쟁률·연기) 분석")
    unsold_lookup = build_disclosed_unsold_lookup(prev["district"], prev["raw_files"], prev["stock"])
    next_notices_df = compute_next_supply_by_notice(prev["notices"], prev["units"], prev["price"], unsold_lookup)
    next_regimes_df = compute_next_supply_regimes(prev["notices"], prev["units"], prev["price"], unsold_lookup)
    postponement_df = audit_postponements(prev["notices"])

    print("[3/5] 기존 아파트(취소·중복 제거 거래량, 반복관측 셀 지수, 급증 사건·비교군·민감도·이원 FE·반례) 분석")
    valid_trades, trade_stats = clean_and_deduplicate_trades(prev["trades"], min_ym="2021-01", max_ym=LATEST_UNSOLD_YM)
    all_yms = sorted(rone_panel["ym"].unique().tolist())
    trade_metrics_df = compute_repeat_and_simple_trade_metrics(valid_trades, all_yms=all_yms, base_ym="2023-11")
    panel_df = build_phase3_district_panel(
        rone_panel,
        trade_metrics_df,
        prev["district"],
        prev["stock"],
        prev["notices"],
        mig_df,
    )
    events_df = detect_surge_events_and_compare(panel_df, quantile_q=0.90, scope_mode="district", min_d3_per_1k=2.0)
    sensitivity_df = run_event_sensitivity_suite(panel_df)
    fe_df = estimate_phase3_fe_models(panel_df)
    counterexamples_df = extract_counterexamples(events_df)
    dong_traj_df = build_dong_existing_trajectories(
        (("남구", "대연동"), ("해운대구", "우동")),
        valid_trades,
        prev["notices"],
        prev["links"],
        prev["master"],
    )

    print("[4/5] DuckDB 3단계 테이블 적재")
    frames = {
        "rone_coverage_review": coverage_df,
        "phase3_district_monthly_panel": panel_df,
        "phase3_next_supply_notices": next_notices_df,
        "phase3_next_supply_regimes": next_regimes_df,
        "phase3_postponement_audit": postponement_df,
        "phase3_surge_events": events_df,
        "phase3_event_sensitivity": sensitivity_df,
        "phase3_fe_models": fe_df,
        "phase3_counterexamples": counterexamples_df,
        "phase3_dong_trajectories": dong_traj_df,
    }
    counts = store_phase3_tables(frames)

    print("[5/5] reports/ CSV 및 phase3_analysis.md 산출")
    csv_outputs = {
        "phase3_rone_coverage.csv": coverage_df,
        "phase3_district_monthly_panel.csv": panel_df,
        "phase3_next_supply_notices.csv": next_notices_df,
        "phase3_next_supply_regimes.csv": next_regimes_df,
        "phase3_postponement_audit.csv": postponement_df,
        "phase3_surge_events.csv": events_df,
        "phase3_event_sensitivity.csv": sensitivity_df,
        "phase3_fe_models.csv": fe_df,
        "phase3_counterexamples.csv": counterexamples_df,
        "phase3_dong_trajectories.csv": dong_traj_df,
    }
    for fname, df in csv_outputs.items():
        df.to_csv(REPORTS_DIR / fname, index=False, encoding="utf-8-sig")

    write_phase3_report(
        REPORTS_DIR / "phase3_analysis.md",
        coverage_df=coverage_df,
        trade_stats=trade_stats,
        panel_df=panel_df,
        next_notices_df=next_notices_df,
        next_regimes_df=next_regimes_df,
        postponement_df=postponement_df,
        events_df=events_df,
        sensitivity_df=sensitivity_df,
        fe_df=fe_df,
        counterexamples_df=counterexamples_df,
        dong_traj_df=dong_traj_df,
    )
    print("DuckDB Phase 3:", json.dumps(counts, ensure_ascii=False))
    return {"counts": counts, "trade_stats": trade_stats, "generated_at": datetime.now().isoformat()}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="부산 미분양 3단계(다음 분양과 기존 아파트 거래 변화) 파이프라인")
    ap.add_argument("--force", action="store_true", help="원천 캐시를 무시하고 R-ONE·KOSIS 재수집")
    run(force=ap.parse_args().force)
