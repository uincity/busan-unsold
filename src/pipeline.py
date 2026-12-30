"""Phase 1 부산 미분양 수집·검증·분석 통합 실행 파이프라인 CLI.

재실행 명령:
- 1차 검증(최근 3개월): python -m src.pipeline --stage recent3
- 전체 확장(60개월/36개월): python -m src.pipeline --stage full
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from src.analyzer import generate_all_reports
from src.collector import collect_unsold_files
from src.config import DUCKDB_PATH, PROJECT_ROOT, REPORTS_DIR
from src.database import store_to_duckdb
from src.parser import parse_month_package
from src.reconcile import reconcile_parsed_months


def run_pipeline(stage: str = "full", force_download: bool = False) -> dict[str, Any]:
    """수집 → 파싱 → 대사 검증 → DuckDB 적재 → 보고서 생성을 일괄 실행한다."""
    t0 = time.perf_counter()
    months_limit = 3 if stage == "recent3" else 60

    print(f"[1/4] 부산시 미분양 원본 수집 시작 (stage={stage}, target_months={months_limit})...")
    packages = collect_unsold_files(months_limit=months_limit, force=force_download)
    print(f"      수집 완료: {len(packages)}개 기준월 ({packages[0]['ym']} ~ {packages[-1]['ym']})")

    print("[2/4] 원본 엑셀·PDF 고속 파싱 중...")
    # PyMuPDF C 확장의 스레드 경합을 방지하고 xlsx_fast(파일당 0.03초)로 안정적 순차 파싱 수행
    parsed_months = [parse_month_package(pkg, PROJECT_ROOT) for pkg in packages]
    parsed_months.sort(key=lambda x: x["ym"])

    all_warnings: list[str] = []
    for m in parsed_months:
        all_warnings.extend(m["warnings"])

    print("[3/4] 구·군별 공식 합계 vs 공개 사업장 합계 대사 및 DuckDB 적재 중...")
    rec_rows, alerts = reconcile_parsed_months(parsed_months, include_36m_filter=True)

    # 치명적 파싱 이중합산 이상치 점검:
    # 단, 2024-02 부산진구(총괄표 392 vs 업체별현황 합계 394·국토부 394)처럼 원표 두 시트 자체의 공식 수치 차이인 경우는
    # 공개 합계가 업체별현황 합계 이하이므로 파싱 오류가 아니라 원표 시트 간 불일치 경보로 기록한다.
    fatal_over = []
    for r in rec_rows:
        if r["disclosed_total"] is not None:
            upper_bound = max(r["official_total"], r["detail_sheet_total"] or 0)
            if r["disclosed_total"] > upper_bound:
                fatal_over.append((r["ym"], r["sgg"], r["disclosed_total"], upper_bound))
    if fatal_over:
        raise ValueError(f"공개 합계가 총괄표 및 세부시트 합계를 모두 초과하는 파싱 오류 발생: {fatal_over[:3]}")

    table_counts = store_to_duckdb(
        parsed_months=parsed_months,
        reconciliation_rows=rec_rows,
        db_path=DUCKDB_PATH,
        include_36m_filter=True,
    )
    print(f"      DuckDB 적재 완료: {json.dumps(table_counts, ensure_ascii=False)}")

    print("[4/4] 분석 지표 계산 및 리포트(CSV·Markdown) 생성 중...")
    report_summary = generate_all_reports(
        db_path=DUCKDB_PATH,
        reports_dir=REPORTS_DIR,
        alerts=alerts,
        parse_warnings=all_warnings,
    )

    elapsed = round(time.perf_counter() - t0, 2)
    result = {
        "stage": stage,
        "elapsed_sec": elapsed,
        "table_counts": table_counts,
        "alerts": alerts,
        "parse_warnings": all_warnings,
        "report_summary": report_summary,
    }
    print(f"[완료] 총 소요시간 {elapsed}초 | 최신 기준월 {report_summary['latest_ym']}")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="부산 미분양 Phase 1 수집·검증·분석 파이프라인")
    parser.add_argument(
        "--stage",
        choices=("recent3", "full"),
        default="full",
        help="recent3: 최신 3개월 우선 검증 / full: 구군 60개월 + 사업장 36개월 전체 실행",
    )
    parser.add_argument(
        "--force-download",
        action="store_true",
        help="기존 캐시된 원본 파일이 있어도 강제로 다시 다운로드",
    )
    args = parser.parse_args()
    run_pipeline(stage=args.stage, force_download=args.force_download)


if __name__ == "__main__":
    main()
