"""구·군별 공식 합계와 공개 사업장 합계 대사(Reconciliation) 및 참고자료 교차검증 모듈.

왜 별도 모듈로 분리했는가:
- 공개율(공개 합계 ÷ 공식 합계) 계산 시 공식 합계가 0인 구·군(예: 중구)에서 0분모 오류를 막고 NULL(공란)로 처리하며,
- 음수 미확인 물량이나 공개율 100% 초과 같은 파서·원본 이상치를 즉시 탐지하고,
- reference/ 폴더의 외부 KOSIS·통계누리 재집계 수치와 부산시 원표 수치가 다를 때 원인을 명확히 기록하기 위함이다.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME, REFERENCE_DIR


def load_reference_benchmarks() -> dict[str, Any]:
    """reference/ 폴더의 고정 검산 자료 3종을 읽어 대조 기준 사전으로 반환한다."""
    district_2610: dict[str, dict[str, int]] = {}
    d_path = REFERENCE_DIR / "district_202610.csv"
    if d_path.exists():
        with d_path.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                district_2610[r["구군"]] = {
                    "total": int(r["전체"]),
                    "after": int(r["준공후"]),
                    "mom": int(r["전월증감"]),
                    "yoy": int(r["전년동월증감"]),
                }

    busan_36m: dict[str, dict[str, int]] = {}
    b_path = REFERENCE_DIR / "busan_36m.csv"
    if b_path.exists():
        with b_path.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                busan_36m[r["기준월"]] = {
                    "total": int(r["전체"]),
                    "after": int(r["준공후"]),
                }

    examples_2610: list[dict[str, Any]] = []
    e_path = REFERENCE_DIR / "project_examples_202610.csv"
    if e_path.exists():
        with e_path.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                examples_2610.append(
                    {
                        "ym": r["기준월"],
                        "sgg": r["구군"],
                        "name": r["표기명"],
                        "address": r["소재지"],
                        "unsold": int(r["미분양"]),
                    }
                )

    return {
        "district_202610": district_2610,
        "busan_36m": busan_36m,
        "examples_202610": examples_2610,
    }


def compute_disclosure_rate(disclosed_sum: int | None, official_sum: int) -> float | None:
    """공개율(%)을 계산한다. 공식 합계가 0이거나 상세 시트가 결측인 달은 None을 반환한다."""
    if disclosed_sum is None or official_sum == 0:
        return None
    return round((disclosed_sum / official_sum) * 100.0, 2)


def reconcile_parsed_months(
    parsed_months: list[dict[str, Any]],
    include_36m_filter: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """파싱된 월별 데이터에서 구·군별 공식 합계와 공개 사업장 합계를 대사하고 이상치를 점검한다.

    Args:
        parsed_months: parse_month_package 결과 목록.
        include_36m_filter: 사업장 상세 분석 범위를 최신 36개월로 한정할지 여부.
    Returns:
        (reconciliation_rows, discrepancy_alerts)
    """
    benchmarks = load_reference_benchmarks()
    ref_36m = benchmarks["busan_36m"]
    ref_d2610 = benchmarks["district_202610"]

    all_yms = sorted(m["ym"] for m in parsed_months)
    project_scope_yms = set(all_yms[-36:]) if include_36m_filter else set(all_yms)

    reconciliation_rows: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []

    for month_data in sorted(parsed_months, key=lambda x: x["ym"]):
        ym = month_data["ym"]
        detail_status = month_data["detail_status"]
        in_project_scope = ym in project_scope_yms
        has_detail = in_project_scope and (detail_status == "excel_parsed")

        dist_map = {r["sgg"]: r for r in month_data["district_rows"]}
        sheet_totals = month_data["sheet_district_totals"]
        projects = month_data["project_rows"] if has_detail else []

        # 구·군별 공개/비공개 사업장 집계
        by_sgg_disclosed_unsold: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_disclosed_after: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_disclosed_cnt: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_disclosed_active_cnt: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_redacted_cnt: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_apt_confirmed_unsold: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}
        by_sgg_non_apt_unsold: dict[str, int] = {d: 0 for d in BUSAN_DISTRICTS}

        for p in projects:
            sgg = p["sgg"]
            if sgg not in by_sgg_disclosed_unsold:
                continue
            if p["is_disclosed"]:
                curr = int(p["curr_unsold"] or 0)
                by_sgg_disclosed_unsold[sgg] += curr
                by_sgg_disclosed_cnt[sgg] += 1
                if curr > 0:
                    by_sgg_disclosed_active_cnt[sgg] += 1
                if p["completion_status"] == "준공":
                    by_sgg_disclosed_after[sgg] += curr
                if p["housing_type_check"] == "비아파트_확인":
                    by_sgg_non_apt_unsold[sgg] += curr
                elif p["housing_type_check"] == "아파트_표기확인":
                    by_sgg_apt_confirmed_unsold[sgg] += curr
            else:
                by_sgg_redacted_cnt[sgg] += 1

        # 16개 구·군 대사 행 생성
        city_disclosed_total = sum(by_sgg_disclosed_unsold.values()) if has_detail else None
        city_disclosed_after = sum(by_sgg_disclosed_after.values()) if has_detail else None
        city_sheet_total = (
            sum(v["curr_unsold"] for v in sheet_totals.values())
            if (has_detail and sheet_totals)
            else None
        )

        entities = (CITY_TOTAL_NAME,) + BUSAN_DISTRICTS
        for entity in entities:
            off_row = dist_map[entity]
            off_total = off_row["total_unsold"]
            off_after = off_row["after_completion_unsold"]

            if entity == CITY_TOTAL_NAME:
                disc_total = city_disclosed_total
                disc_after = city_disclosed_after
                sh_total = city_sheet_total
                disc_cnt = sum(by_sgg_disclosed_cnt.values()) if has_detail else None
                disc_active_cnt = sum(by_sgg_disclosed_active_cnt.values()) if has_detail else None
                red_cnt = sum(by_sgg_redacted_cnt.values()) if has_detail else None
                non_apt_u = sum(by_sgg_non_apt_unsold.values()) if has_detail else None
            else:
                disc_total = by_sgg_disclosed_unsold[entity] if has_detail else None
                disc_after = by_sgg_disclosed_after[entity] if has_detail else None
                sh_total = sheet_totals.get(entity, {}).get("curr_unsold") if has_detail else None
                disc_cnt = by_sgg_disclosed_cnt[entity] if has_detail else None
                disc_active_cnt = by_sgg_disclosed_active_cnt[entity] if has_detail else None
                red_cnt = by_sgg_redacted_cnt[entity] if has_detail else None
                non_apt_u = by_sgg_non_apt_unsold[entity] if has_detail else None

            unverified_total = (off_total - disc_total) if disc_total is not None else None
            unverified_after = (off_after - disc_after) if disc_after is not None else None
            rate_total = compute_disclosure_rate(disc_total, off_total)
            rate_after = compute_disclosure_rate(disc_after, off_after)

            # 외부 참고자료(국토부/KOSIS 기반 reference CSV)와의 차이 계산
            ref_total: int | None = None
            ref_after: int | None = None
            if entity == CITY_TOTAL_NAME and ym in ref_36m:
                ref_total = ref_36m[ym]["total"]
                ref_after = ref_36m[ym]["after"]
            elif ym == "2026-10" and entity in ref_d2610:
                ref_total = ref_d2610[entity]["total"]
                ref_after = ref_d2610[entity]["after"]

            ref_diff_total = (off_total - ref_total) if ref_total is not None else None
            ref_diff_after = (off_after - ref_after) if ref_after is not None else None

            anomaly_note = ""
            if unverified_total is not None and unverified_total < 0:
                anomaly_note = f"공개합계({disc_total})가 공식합계({off_total})를 초과함"
                alerts.append({"ym": ym, "sgg": entity, "type": "disclosure_over_100", "detail": anomaly_note})
            if sh_total is not None and sh_total != off_total:
                msg = f"총괄표({off_total}) != 업체별시트합계({sh_total})"
                anomaly_note = f"{anomaly_note}; {msg}".strip("; ")
                alerts.append({"ym": ym, "sgg": entity, "type": "sheet_total_mismatch", "detail": msg})
            if (ref_diff_total not in (None, 0)) or (ref_diff_after not in (None, 0)):
                msg = f"부산시원표({off_total}/{off_after}) != 참고자료_KOSIS({ref_total}/{ref_after})"
                anomaly_note = f"{anomaly_note}; {msg}".strip("; ")
                alerts.append({"ym": ym, "sgg": entity, "type": "molit_kosis_diff", "detail": msg})

            reconciliation_rows.append(
                {
                    "ym": ym,
                    "sgg": entity,
                    "is_city_total": entity == CITY_TOTAL_NAME,
                    "detail_availability": (
                        "엑셀상세_확보"
                        if has_detail
                        else ("이미지PDF만_존재(정형결측)" if (in_project_scope and detail_status == "image_pdf_only") else "수집범위외_60m총괄전용")
                    ),
                    "official_total": off_total,
                    "official_before": off_row["before_completion_unsold"],
                    "official_after": off_after,
                    "detail_sheet_total": sh_total,
                    "disclosed_total": disc_total,
                    "disclosed_after": disc_after,
                    "unverified_total": unverified_total,
                    "unverified_after": unverified_after,
                    "disclosure_rate_pct": rate_total,
                    "after_disclosure_rate_pct": rate_after,
                    "disclosed_project_count": disc_cnt,
                    "disclosed_active_project_count": disc_active_cnt,
                    "redacted_project_count": red_cnt,
                    "confirmed_non_apt_unsold": non_apt_u,
                    "ref_kosis_total": ref_total,
                    "ref_kosis_after": ref_after,
                    "ref_diff_total": ref_diff_total,
                    "ref_diff_after": ref_diff_after,
                    "anomaly_note": anomaly_note,
                }
            )

    return reconciliation_rows, alerts
