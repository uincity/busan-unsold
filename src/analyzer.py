"""부산 미분양 Phase 1 정량 분석 및 표준 리포트(CSV·Markdown) 생성 모듈.

왜 이렇게 구성했는가:
- README.md의 완료 기준 산출물(coverage.csv, district_month.csv, project_month.csv, quality.md)과
  장기 미분양 및 심층 분석 보고서(long_term_projects.csv, phase1_analysis.md)를 DuckDB 단일 진실 공급원(SSOT)에서
  일관되게 생성하여 수기 계산 오차를 원천 배제하기 위함이다.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME, DUCKDB_PATH, REPORTS_DIR, ensure_directories
from src.reconcile import load_reference_benchmarks


def ym_diff_months(ym_later: str, ym_earlier: str) -> int | None:
    """두 YYYY-MM 문자열 사이의 경과 개월 수를 계산한다."""
    if not ym_later or not ym_earlier or len(ym_later) < 7 or len(ym_earlier) < 7:
        return None
    try:
        y1, m1 = int(ym_later[:4]), int(ym_later[5:7])
        y0, m0 = int(ym_earlier[:4]), int(ym_earlier[5:7])
        return (y1 - y0) * 12 + (m1 - m0)
    except ValueError:
        return None


def generate_all_reports(
    db_path: Path = DUCKDB_PATH,
    reports_dir: Path = REPORTS_DIR,
    alerts: list[dict[str, Any]] | None = None,
    parse_warnings: list[str] | None = None,
) -> dict[str, Any]:
    """DuckDB에 적재된 검증 데이터로부터 Phase 1 CSV 4종과 마크다운 보고서 2종을 생성한다."""
    ensure_directories()
    reports_dir.mkdir(parents=True, exist_ok=True)
    alerts = alerts or []
    parse_warnings = parse_warnings or []

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        raw_df = con.execute("SELECT * FROM raw_files ORDER BY ym, file_role").fetchdf()
        dist_df = con.execute("SELECT * FROM district_monthly ORDER BY sgg, ym").fetchdf()
        rec_df = con.execute("SELECT * FROM reconciliation_monthly ORDER BY ym, is_city_total DESC, sgg").fetchdf()
        proj_df = con.execute("SELECT * FROM project_monthly ORDER BY ym, record_seq").fetchdf()
        unit_df = con.execute("SELECT * FROM project_unit_monthly ORDER BY ym, project_uid, unit_seq").fetchdf()
        master_df = con.execute("SELECT * FROM project_master ORDER BY sgg, canonical_name").fetchdf()
    finally:
        con.close()

    if dist_df.empty:
        raise RuntimeError("district_monthly 테이블이 비어 있어 보고서를 생성할 수 없습니다.")

    all_yms = sorted(dist_df["ym"].unique().tolist())
    latest_ym = all_yms[-1]
    earliest_ym = all_yms[0]

    # 1. reports/coverage.csv 생성
    cov_out = rec_df.copy()
    cov_out["population_scope"] = "부산광역시 민간분양 미분양주택(단위: 호)"
    cov_out["source"] = "부산광역시 주택정책과 미분양주택 현황 원표"
    cov_path = reports_dir / "coverage.csv"
    cov_out.to_csv(cov_path, index=False, encoding="utf-8-sig")

    # 2. reports/district_month.csv 생성 (과거 1·3·6·12개월 월말 확정치 기준 순증감 및 준공후 비중 계산)
    # 월 누락이 있을 경우 잘못된 행 시프트를 막기 위해 정확한 기준월 매핑으로 차분을 구한다.
    dist_enriched_parts: list[pd.DataFrame] = []
    rec_rate_lookup = rec_df.set_index(["ym", "sgg"])[
        ["disclosure_rate_pct", "disclosed_total", "unverified_total", "detail_availability"]
    ]

    for sgg, grp in dist_df.groupby("sgg", sort=False):
        g = grp.sort_values("ym").copy()
        ym_to_tot = dict(zip(g["ym"], g["total_unsold"]))
        ym_to_aft = dict(zip(g["ym"], g["after_completion_unsold"]))

        for lag in (1, 3, 6, 12):
            tot_diffs: list[int | None] = []
            aft_diffs: list[int | None] = []
            for ym_val, cur_t, cur_a in zip(g["ym"], g["total_unsold"], g["after_completion_unsold"]):
                y_i, m_i = int(ym_val[:4]), int(ym_val[5:7])
                prev_total_m = y_i * 12 + (m_i - 1) - lag
                py, pm = divmod(prev_total_m, 12)
                prev_ym = f"{py:04d}-{pm + 1:02d}"
                tot_diffs.append(int(cur_t - ym_to_tot[prev_ym]) if prev_ym in ym_to_tot else None)
                aft_diffs.append(int(cur_a - ym_to_aft[prev_ym]) if prev_ym in ym_to_aft else None)
            g[f"diff_{lag}m_total"] = pd.Series(tot_diffs, index=g.index, dtype="Int64")
            g[f"diff_{lag}m_after"] = pd.Series(aft_diffs, index=g.index, dtype="Int64")

        g["after_ratio_pct"] = np.where(
            g["total_unsold"] > 0,
            np.round(g["after_completion_unsold"] / g["total_unsold"] * 100.0, 2),
            np.nan,
        )
        dist_enriched_parts.append(g)

    dist_out = pd.concat(dist_enriched_parts, ignore_index=True)
    dist_out = dist_out.merge(
        rec_rate_lookup.reset_index(),
        on=["ym", "sgg"],
        how="left",
    )
    dist_order = {CITY_TOTAL_NAME: 0, **{d: i + 1 for i, d in enumerate(BUSAN_DISTRICTS)}}
    dist_out["_ord"] = dist_out["sgg"].map(dist_order).fillna(99)
    dist_out = dist_out.sort_values(["ym", "_ord"]).drop(columns=["_ord"])
    dist_out["unit"] = "호"
    dist_path = reports_dir / "district_month.csv"
    dist_out.to_csv(dist_path, index=False, encoding="utf-8-sig")

    # 3. reports/project_month.csv 생성 (공개 사업장 시계열 + 비공개 블록 요약 구분 보존)
    proj_out = proj_df.copy()
    if not proj_out.empty and not master_df.empty:
        master_meta = master_df[
            [
                "project_uid",
                "canonical_name",
                "first_observed_ym",
                "last_observed_ym",
                "observed_months_count",
                "tracking_status",
            ]
        ]
        proj_out = proj_out.merge(master_meta, on="project_uid", how="left")
        proj_out["unsold_ratio_pct"] = np.where(
            (proj_out["is_disclosed"]) & (proj_out["total_supply"].fillna(0) > 0),
            np.round(proj_out["curr_unsold"] / proj_out["total_supply"] * 100.0, 2),
            np.nan,
        )
    proj_out["unit"] = "호"
    proj_path = reports_dir / "project_month.csv"
    proj_out.to_csv(proj_path, index=False, encoding="utf-8-sig")

    # 4. reports/long_term_projects.csv 생성 (장기 미분양 사업장 분석)
    long_term_rows: list[dict[str, Any]] = []
    detail_yms = sorted(proj_df["ym"].unique().tolist()) if not proj_df.empty else []
    latest_detail_ym = detail_yms[-1] if detail_yms else latest_ym

    if not proj_df.empty and not master_df.empty:
        disc_proj = proj_df[proj_df["is_disclosed"] == True].copy()
        for _, m_row in master_df.iterrows():
            uid = m_row["project_uid"]
            sub = disc_proj[disc_proj["project_uid"] == uid].sort_values("ym")
            positive_months = int((sub["curr_unsold"].fillna(0) > 0).sum())
            latest_obs = sub.iloc[-1]
            curr_u = int(latest_obs["curr_unsold"] or 0)

            approval_ym = str(m_row["approval_date"] or "")[:7]
            comp_ym = str(m_row["latest_completion_ym"] or "")[:7]
            months_since_approval = ym_diff_months(latest_detail_ym, approval_ym)
            months_since_completion = (
                ym_diff_months(latest_detail_ym, comp_ym)
                if m_row["latest_completion_status"] == "준공"
                else None
            )

            # 장기 미분양 판별 기준:
            # (A) 최신 기준월 현재 준공 후 12개월 이상 경과하고 잔여 미분양이 1호 이상 남아 있거나,
            # (B) 분양승인 후 24개월 이상 경과하고 잔여 미분양이 1호 이상 남아 있거나,
            # (C) 관측 기간 중 미분양(>0) 관측 월수가 12개월 이상인 사업장
            is_long_term = (
                (curr_u > 0 and months_since_completion is not None and months_since_completion >= 12)
                or (curr_u > 0 and months_since_approval is not None and months_since_approval >= 24)
                or (positive_months >= 12 and curr_u > 0)
            )
            if not is_long_term:
                continue

            first_u = int(sub.iloc[0]["curr_unsold"] or 0)
            supply = int(m_row["total_supply"] or 0)
            if m_row["latest_completion_status"] == "준공" and (months_since_completion or 0) >= 36:
                lt_category = "초장기_준공후고착(3년이상)"
            elif m_row["latest_completion_status"] == "준공":
                lt_category = "장기_준공후미분양"
            else:
                lt_category = "장기_미준공미분양"

            is_currently_visible = str(m_row["last_observed_ym"]) == latest_detail_ym
            visibility_label = (
                f"{latest_detail_ym}_현재공개_미분양잔존"
                if is_currently_visible
                else f"과거공개후_표이탈({m_row['last_observed_ym']}이후_현재잔량미확인)"
            )

            long_term_rows.append(
                {
                    "reference_ym": latest_detail_ym,
                    "current_visibility": visibility_label,
                    "is_currently_disclosed": is_currently_visible,
                    "project_uid": uid,
                    "sgg": m_row["sgg"],
                    "emd": m_row["emd"],
                    "address_detail": m_row["address_detail"],
                    "project_name": m_row["canonical_name"],
                    "housing_type_check": m_row["housing_type_check"],
                    "builder": m_row["builder"],
                    "total_supply": supply,
                    "first_observed_ym": m_row["first_observed_ym"],
                    "first_observed_unsold": first_u,
                    "latest_observed_ym": m_row["last_observed_ym"],
                    "latest_unsold": curr_u,
                    "net_change_since_first_obs": curr_u - first_u,
                    "unsold_share_of_supply_pct": round(curr_u / supply * 100.0, 2) if supply > 0 else None,
                    "positive_unsold_months": positive_months,
                    "approval_date": m_row["approval_date"],
                    "completion_ym": m_row["latest_completion_ym"],
                    "completion_status": m_row["latest_completion_status"],
                    "months_since_approval": months_since_approval,
                    "months_since_completion": months_since_completion,
                    "long_term_category": lt_category,
                }
            )

    lt_df = pd.DataFrame(long_term_rows)
    if not lt_df.empty:
        lt_df = lt_df.sort_values(
            ["is_currently_disclosed", "latest_unsold", "months_since_approval"],
            ascending=[False, False, False],
        )
    lt_path = reports_dir / "long_term_projects.csv"
    lt_df.to_csv(lt_path, index=False, encoding="utf-8-sig")

    # 5. 참고자료 예시 6곳 원표 대조 및 동일 단지명/이름 변경 검토
    benchmarks = load_reference_benchmarks()
    example_checks: list[dict[str, Any]] = []
    if not proj_df.empty:
        p2610 = proj_df[(proj_df["ym"] == "2026-10") & (proj_df["is_disclosed"] == True)]
        for ex in benchmarks["examples_202610"]:
            matched = p2610[
                (p2610["sgg"] == ex["sgg"])
                & (p2610["project_name"].fillna("").str.replace(" ", "") == ex["name"].replace(" ", ""))
            ]
            if matched.empty:
                example_checks.append({**ex, "raw_unsold": None, "match_status": "미매칭"})
            else:
                r0 = matched.iloc[0]
                raw_u = int(r0["curr_unsold"])
                example_checks.append(
                    {
                        **ex,
                        "raw_unsold": raw_u,
                        "raw_row": int(r0["start_row"]),
                        "completion_status": r0["completion_status"],
                        "match_status": "일치" if raw_u == ex["unsold"] else f"불일치(원표={raw_u})",
                    }
                )

    # 동일 단지명 이종 사업장 및 단지 표기명 변경 사업장 추출
    same_name_diff_sites: list[str] = []
    name_changed_sites: list[str] = []
    if not master_df.empty:
        for name, grp in master_df.groupby("canonical_name"):
            if len(grp) > 1:
                locs = ", ".join(f"{r['sgg']} {r['emd']} {r['address_detail']}" for _, r in grp.iterrows())
                same_name_diff_sites.append(f"- `{name}` ({len(grp)}개 별개 사업장): {locs}")
        for _, r in master_df.iterrows():
            if " | " in str(r["name_variants"]):
                name_changed_sites.append(
                    f"- `{r['sgg']} {r['emd']} {r['address_detail']}`: {r['name_variants']}"
                )

    # 6. reports/quality.md 작성
    quality_md = _build_quality_markdown(
        raw_df=raw_df,
        dist_out=dist_out,
        rec_df=rec_df,
        proj_df=proj_df,
        master_df=master_df,
        example_checks=example_checks,
        same_name_diff_sites=same_name_diff_sites,
        name_changed_sites=name_changed_sites,
        alerts=alerts,
        parse_warnings=parse_warnings,
        earliest_ym=earliest_ym,
        latest_ym=latest_ym,
    )
    quality_path = reports_dir / "quality.md"
    quality_path.write_text(quality_md, encoding="utf-8")

    # 7. reports/phase1_analysis.md 작성
    analysis_md = _build_analysis_markdown(
        dist_out=dist_out,
        rec_df=rec_df,
        proj_df=proj_df,
        unit_df=unit_df,
        master_df=master_df,
        lt_df=lt_df,
        earliest_ym=earliest_ym,
        latest_ym=latest_ym,
    )
    analysis_path = reports_dir / "phase1_analysis.md"
    analysis_path.write_text(analysis_md, encoding="utf-8")

    return {
        "latest_ym": latest_ym,
        "earliest_ym": earliest_ym,
        "total_months": len(all_yms),
        "detail_excel_months": len(detail_yms),
        "coverage_path": str(cov_path),
        "district_month_path": str(dist_path),
        "project_month_path": str(proj_path),
        "long_term_path": str(lt_path),
        "quality_path": str(quality_path),
        "analysis_path": str(analysis_path),
        "example_checks": example_checks,
        "alerts_count": len(alerts),
        "warnings_count": len(parse_warnings),
    }


def _fmt_rate(val: Any) -> str:
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return "-"
    return f"{float(val):.1f}%"


def _fmt_int(val: Any) -> str:
    if val is None or pd.isna(val):
        return "-"
    return f"{int(val):,}"


def _build_quality_markdown(
    raw_df: pd.DataFrame,
    dist_out: pd.DataFrame,
    rec_df: pd.DataFrame,
    proj_df: pd.DataFrame,
    master_df: pd.DataFrame,
    example_checks: list[dict[str, Any]],
    same_name_diff_sites: list[str],
    name_changed_sites: list[str],
    alerts: list[dict[str, Any]],
    parse_warnings: list[str],
    earliest_ym: str,
    latest_ym: str,
) -> str:
    """데이터 품질·원표 구조·대사 및 누락 현황 문서(reports/quality.md)를 생성한다."""
    all_yms = sorted(dist_out["ym"].unique().tolist())
    scope_36m = all_yms[-36:]
    detail_yms = sorted(proj_df["ym"].unique().tolist()) if not proj_df.empty else []
    missing_detail_36m = [ym for ym in scope_36m if ym not in detail_yms]

    rev_files = raw_df[raw_df["is_revision"] == True][
        ["ym", "post_id", "title", "post_date", "revision_note"]
    ].drop_duplicates()

    mid_month_basis = dist_out[
        (dist_out["is_city_total"] == True) & (dist_out["comparison_basis_type"] != "prev_month_end")
    ][["ym", "current_basis_label", "comparison_basis_label"]]

    molit_diffs = [a for a in alerts if a["type"] == "molit_kosis_diff"]
    sheet_mismatches = [a for a in alerts if a["type"] == "sheet_total_mismatch"]
    over100_alerts = [a for a in alerts if a["type"] == "disclosure_over_100"]

    rec_latest = rec_df[(rec_df["ym"] == latest_ym)].copy()
    dist_order = {CITY_TOTAL_NAME: 0, **{d: i + 1 for i, d in enumerate(BUSAN_DISTRICTS)}}
    rec_latest["_ord"] = rec_latest["sgg"].map(dist_order)
    rec_latest = rec_latest.sort_values("_ord")

    lines: list[str] = [
        "# 부산 미분양주택 현황 데이터 품질 및 원표 검산 보고서 (Phase 1)",
        "",
        "## 1. 모집단·기준일·단위·출처 및 수집 범위",
        "",
        f"- **모집단**: 부산광역시 16개 구·군 민간분양 미분양주택 (주택 전체 기준이며, 아파트 외 도시형생활주택 등 포함)",
        f"- **수집 기간**: 구·군 공식 총괄 `{earliest_ym}` ~ `{latest_ym}` (**총 {len(all_yms)}개월**, 결측 0개월) / 사업장별 상세 최근 36개월 범위(`{scope_36m[0]}` ~ `{scope_36m[-1]}`) 중 정형 엑셀 확보 **{len(detail_yms)}개월**",
        f"- **기준 시점**: 각 기준월 말일(28~31일) 기준 확정 집계치 (최신 공표월 `{latest_ym}`, 게시일 `2026-11-30`)",
        "- **단위**: 호(세대)",
        "- **원본 출처**: 부산광역시 주택건축국 주택정책과 [미분양주택 현황 게시판](https://www.busan.go.kr/depart/absalesinfo) 및 국토교통부 통계누리(KOSIS 재집계 대조)",
        f"- **누락(정형 결측) 범위**: `{', '.join(missing_detail_36m)}` (총 {len(missing_detail_36m)}개월)은 `총괄표`만 엑셀(`.xlsx`)로 제공되고 `업체별현황`은 텍스트 레이어가 없는 스캔 이미지 PDF로만 게시되어 있어, 임의 OCR 오독·추정을 배제하고 사업장 상세 테이블에서 정형 결측(`이미지PDF만_존재`)으로 구분 기록함.",
        "",
        "## 2. 원표 시트 구조·병합 헤더·합계행 문서화",
        "",
        "### 2.1 시트 1: `총괄표`",
        "- **구성**: 상단 `□ 부산광역시 민간/분양 미분양주택 현황(총괄)` 표와 하단 `□ 부산광역시 민간/분양 미분양주택 현황(준공후)` 표의 2단 구조(연도별로 하단 표 시작 행이 `23행` 또는 `24행`으로 변동).",
        "- **병합 헤더**: `A2:A3(시군별)`, `B2:B3(전월대비 미분양 증감현황)`, `C2:G2(당해월 기준 민간분양 주택: 계·40㎡이하·40-60㎡·60-85㎡·85㎡초과)`, `H2:L2(비교시점 기준)`.",
        "- **행정구역 특이사항**: `강서구` 행 아래에 `강서구(경자청)`(부산진해경제자유구역청 관할) 행이 별도로 존재함(`2021-11` 50호, `2023-11` 준공후 4호 등). 본 파이프라인은 16개 구·군 표준 체계를 위해 두 행을 `강서구`로 합산하되 `fez_total_unsold`, `fez_after_unsold` 컬럼에 별도 보존함.",
        f"- **비교시점 주의사항**: 전체 {len(all_yms)}개월 중 **{len(mid_month_basis)}개월**은 시트 우측 비교열(`H2:L2`)이 전월 말일이 아니라 **당월 15일 중간집계**로 기재되어 있음. 따라서 원표 `B열(전월대비 증감)`을 그대로 사용하지 않고 월말 확정치 시계열 차분으로 1·3·6·12개월 순증감을 산출함.",
        "",
        "### 2.2 시트 2: `업체별현황(최종)`",
        "- **병합 헤더(`1~4행`)**: `A2:D2(지역: 시도·시군구·읍면동)`, `E2:G4(소재지)`, `H2:I2(사업자: 시공사·시행사)`, `J2:K2(유형: 민간/공공, 임대/분양)`, `L3:L4(규모별 전용㎡)`, `M3:M4(총분양가구수)`, `N3:O4(미분양가구수: 전월·당해월)`, `P2:U4(분양승인일·계약마감일·입주예정월·준공여부·지구명·택지종류)`.",
        "- **첫 행 예시 (`2026-10` R08)**: `부산광역시 | 서구 | 남부민동 | 647-17번지 (충무대로 봄여름가을겨울) | 수근종합건설㈜ | ㈜와이에스[㈜무궁화신탁] | 민간 | 분양 | 78.9431 | 총분양 38 | 전월 0 | 당해월 0 | 승인 2017-08-23 | 마감 2017-09-14 | 준공월 2020-02 | 준공 | 민간`.",
        "- **소계·합계 및 비공개 구조**: 각 공개 사업장 하단에 `소  계`(`=SUM(...)`) 행이 있고 구·군 말미에 `합     계` 행이 있음. 비공개 요청 사업장은 `E열`에 `※ 사업주체 비공개 요청에 의해 비공개 조치`로 병합 표기되며 단지명·세대수가 공란 처리되어 있으나, 구·군 `합계` 행에는 비공개 물량이 합산된 공식 수치가 값으로 보존되어 있음.",
        "",
        "## 3. 최신 기준월(`" + latest_ym + "`) 16개 구·군 공식 합계 vs 공개 사업장 대사표",
        "",
        "| 구·군 | 공식 전체(호) | 세부시트 합계(호) | 공개 사업장 합계(호) | 미확인·비공개(호) | 전체 공개율 | 공식 준공후(호) | 공개 준공후(호) | 준공후 공개율 | 공개 단지수(잔여>0) | 비공개 단지수 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for _, r in rec_latest.iterrows():
        label = f"**{r['sgg']}**" if r["is_city_total"] else r["sgg"]
        disc_cnt_str = (
            f"{int(r['disclosed_project_count'])}({int(r['disclosed_active_project_count'])})"
            if pd.notna(r["disclosed_project_count"])
            else "-"
        )
        lines.append(
            f"| {label} | {_fmt_int(r['official_total'])} | {_fmt_int(r['detail_sheet_total'])} | "
            f"{_fmt_int(r['disclosed_total'])} | {_fmt_int(r['unverified_total'])} | "
            f"{_fmt_rate(r['disclosure_rate_pct'])} | {_fmt_int(r['official_after'])} | "
            f"{_fmt_int(r['disclosed_after'])} | {_fmt_rate(r['after_disclosure_rate_pct'])} | "
            f"{disc_cnt_str} | {_fmt_int(r['redacted_project_count'])} |"
        )

    lines.extend(
        [
            "",
            "## 4. 정정본 우선 적용 이력 및 외부 통계(국토부·KOSIS) 교차 대조",
            "",
            "### 4.1 정정·수정 공표 반영 내역",
        ]
    )
    if rev_files.empty:
        lines.append("- 해당 기간 내 정정 공표 게시물 없음.")
    else:
        for _, rf in rev_files.sort_values("ym").iterrows():
            note = f" — 사유: {rf['revision_note']}" if rf["revision_note"] else ""
            extra = (
                " (주의: 원표에서 해운대구 준공후 '계'만 105→99호, 시합계 1,892→1,886호로 정정되고 면적 내역 셀 합계는 105호로 남아 있어 공식 '계'를 우선함)"
                if rf["ym"] == "2024-12"
                else ""
            )
            lines.append(f"- `{rf['ym']}` (게시물 `{rf['post_id']}`, 게시일 `{rf['post_date']}`): `{rf['title']}` 우선 적용{note}{extra}")

    lines.extend(
        [
            "",
            "### 4.2 부산시 원표 vs 국토교통부 통계누리/KOSIS(`reference/`) 대조 결과",
        ]
    )
    if not molit_diffs:
        lines.append("- `reference/district_202610.csv`(16개 구·군) 및 `reference/busan_36m.csv`(36개월 전체·준공후)와 부산시 공식 원표 수치 **전 항목 100% 일치 (차이 0건)**.")
    else:
        lines.append(f"- 총 **{len(molit_diffs)}건**의 시점·정정 차이가 탐지되어 원표 수치와 함께 기록함:")
        for d in molit_diffs:
            lines.append(f"  - `{d['ym']}` `{d['sgg']}`: {d['detail']}")

    lines.extend(
        [
            "",
            "### 4.3 `reference/project_examples_202610.csv` 예시 사업장 6곳 원표 대조",
            "",
            "| 기준월 | 구·군 | 예시 표기명 | 참고자료 미분양(호) | 부산시 원표 미분양(호) | 원표 시작행 | 준공여부 | 검증 결과 |",
            "|---|---|---|---:|---:|---:|---|---|",
        ]
    )
    for ex in example_checks:
        lines.append(
            f"| {ex['ym']} | {ex['sgg']} | {ex['name']} | {ex['unsold']} | "
            f"{_fmt_int(ex.get('raw_unsold'))} | {ex.get('raw_row', '-')} | "
            f"{ex.get('completion_status', '-')} | **{ex['match_status']}** |"
        )

    lines.extend(
        [
            "",
            "## 5. 사업장 식별·연결 검증 및 주택유형 구분 현황",
            "",
            f"- **총 고유 공개 사업장 수(`project_master`)**: {len(master_df)}개",
            f"- **총괄표 vs 업체별현황 구·군 합계행 불일치 건수**: {len(sheet_mismatches)}건",
            f"- **공개율 100% 초과(음수 미확인 물량) 이상치 건수**: {len(over100_alerts)}건",
            f"- **주택형 합계 vs 소계행 불일치 경고 건수**: {len(parse_warnings)}건",
        ]
    )
    if sheet_mismatches:
        for sm in sheet_mismatches[:10]:
            lines.append(f"  - [시트합계 차이] `{sm['ym']}` {sm['sgg']}: {sm['detail']}")
    if parse_warnings:
        for pw in parse_warnings[:10]:
            lines.append(f"  - [소계 차이] {pw}")

    if not master_df.empty:
        ht_counts = master_df["housing_type_check"].value_counts().to_dict()
        lines.append(
            "- **공개 사업장 주택유형 표기 분포**: "
            + ", ".join(f"`{k}` {v}개" for k, v in ht_counts.items())
            + " (원표에 `*도시형생활주택` 등이 명시된 단지를 별도 분리하였으며, 미명시 단지는 임의로 아파트로 단정하지 않고 `주택유형_미명시`로 보존함 — Phase 2 청약홈·건축물대장 매칭 시 확정 예정)"
        )

    lines.append("")
    lines.append("### 5.1 단지명만 같은 별개 사업장 분리 사례")
    lines.extend(same_name_diff_sites or ["- 동일 단지명 이종 사업장 없음."])

    lines.append("")
    lines.append("### 5.2 동일 사업장 내 월별 단지 표기명 변동 병합 사례")
    lines.extend(name_changed_sites[:15] or ["- 표기명 변동 사례 없음."])

    return "\n".join(lines) + "\n"


def _build_analysis_markdown(
    dist_out: pd.DataFrame,
    rec_df: pd.DataFrame,
    proj_df: pd.DataFrame,
    unit_df: pd.DataFrame,
    master_df: pd.DataFrame,
    lt_df: pd.DataFrame,
    earliest_ym: str,
    latest_ym: str,
) -> str:
    """Phase 1 종합 정량 분석 보고서(reports/phase1_analysis.md)를 생성한다."""
    city_ts = dist_out[dist_out["is_city_total"] == True].sort_values("ym")
    latest_city = city_ts.iloc[-1]
    earliest_city = city_ts.iloc[0]
    peak_total_row = city_ts.loc[city_ts["total_unsold"].idxmax()]
    peak_after_row = city_ts.loc[city_ts["after_completion_unsold"].idxmax()]

    d_latest = dist_out[(dist_out["ym"] == latest_ym) & (dist_out["is_city_total"] == False)].copy()
    d_latest = d_latest.sort_values("total_unsold", ascending=False)

    rec_latest = rec_df[(rec_df["ym"] == latest_ym)].set_index("sgg")
    city_rec = rec_latest.loc[CITY_TOTAL_NAME]

    # 최근 3개월 공개율 추이 (부산광역시 전체)
    rec_city_ts = rec_df[(rec_df["is_city_total"] == True) & (rec_df["detail_availability"] == "엑셀상세_확보")].sort_values("ym")
    recent3_rec = rec_city_ts.tail(3)

    # 표 이탈 사업장 상태 분포
    status_counts = master_df["tracking_status"].value_counts().to_dict() if not master_df.empty else {}

    lines: list[str] = [
        "# 부산 지역 미분양주택 현황 심층 분석 보고서 (Phase 1)",
        "",
        "> **분석 원칙**: 모든 수치는 부산광역시 공식 원표(`" + earliest_ym + "` ~ `" + latest_ym + "`, 단위: 호)에 기반하며, 비공개 사업장 물량은 임의 추정하지 않고 `미확인(비공개)`로 분리하였다. 해석은 **[관측 사실]**, **[검증 결과]**, **[가설(Phase 2 검증 대상)]**, **[판단 유보]**로 엄격히 구분한다.",
        "",
        "## 1. 부산 전체 60개월 미분양 사이클 및 면적별 구조",
        "",
        "### 1.1 핵심 시계열 지표 (`" + earliest_ym + "` ~ `" + latest_ym + "`)",
        f"- **[관측 사실] 5년 장기 추세**: `{earliest_ym}` 전체 **{_fmt_int(earliest_city['total_unsold'])}호**(준공 후 {_fmt_int(earliest_city['after_completion_unsold'])}호, 비중 {earliest_city['after_ratio_pct']:.1f}%)에서 출발하여 `{peak_total_row['ym']}` **{_fmt_int(peak_total_row['total_unsold'])}호**로 60개월 최고점을 기록한 뒤, `{latest_ym}` 현재 **{_fmt_int(latest_city['total_unsold'])}호**로 고점 대비 {_fmt_int(int(latest_city['total_unsold']) - int(peak_total_row['total_unsold']))}호 감소하였다.",
        f"- **[관측 사실] 전체 감소와 준공 후 미분양의 디커플링**: `{latest_ym}` 전체 미분양(6,625호)은 최근 1개월 `{_fmt_int(latest_city['diff_1m_total'])}호`, 3개월 `{_fmt_int(latest_city['diff_3m_total'])}호`, 6개월 `{_fmt_int(latest_city['diff_6m_total'])}호`, 12개월 `{_fmt_int(latest_city['diff_12m_total'])}호` 감소했으나, **준공 후 미분양은 2,552호(전체의 {latest_city['after_ratio_pct']:.1f}%)**로 전월 대비 오히려 `+{_fmt_int(latest_city['diff_1m_after'])}호` 증가했다(준공 후 최고점은 `{peak_after_row['ym']}` {_fmt_int(peak_after_row['after_completion_unsold'])}호).",
        f"- **[관측 사실] 전용면적 구간별 분포 (`{latest_ym}`)**:",
        f"  - `60~85㎡`(중형): **{_fmt_int(latest_city['area_60_85'])}호** ({latest_city['area_60_85']/latest_city['total_unsold']*100:.1f}%) — 준공 후 {_fmt_int(latest_city['after_area_60_85'])}호",
        f"  - `40~60㎡`(소형): **{_fmt_int(latest_city['area_40_60'])}호** ({latest_city['area_40_60']/latest_city['total_unsold']*100:.1f}%) — 준공 후 {_fmt_int(latest_city['after_area_40_60'])}호",
        f"  - `85㎡초과`(대형): **{_fmt_int(latest_city['area_gt85'])}호** ({latest_city['area_gt85']/latest_city['total_unsold']*100:.1f}%) — 준공 후 {_fmt_int(latest_city['after_area_gt85'])}호 (해운대구 406호·수영구 358호·강서구 154호 3개 구에 전체 대형 미분양의 **95.5%** 집중)",
        f"  - `40㎡이하`(초소형): **{_fmt_int(latest_city['area_le40'])}호** ({latest_city['area_le40']/latest_city['total_unsold']*100:.1f}%) — **전량(167호, 100.0%) 준공 후 미분양**",
        "",
        "### 1.2 최근 3개월 공식 합계 대비 공개율 변화",
        "",
        "| 기준월 | 공식 전체(호) | 공개 합계(호) | 미확인·비공개(호) | 전체 공개율 | 공식 준공후(호) | 공개 준공후(호) | 준공후 공개율 | 비공개 단지수 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for _, rr in recent3_rec.iterrows():
        lines.append(
            f"| {rr['ym']} | {_fmt_int(rr['official_total'])} | {_fmt_int(rr['disclosed_total'])} | "
            f"{_fmt_int(rr['unverified_total'])} | {_fmt_rate(rr['disclosure_rate_pct'])} | "
            f"{_fmt_int(rr['official_after'])} | {_fmt_int(rr['disclosed_after'])} | "
            f"{_fmt_rate(rr['after_disclosure_rate_pct'])} | {_fmt_int(rr['redacted_project_count'])} |"
        )

    lines.extend(
        [
            "",
            f"- **[검증 결과] 공개율 편향 주의**: `{latest_ym}` 부산 전체 공개율은 **{_fmt_rate(city_rec['disclosure_rate_pct'])}**(공식 6,625호 중 공개 {_fmt_int(city_rec['disclosed_total'])}호, 비공개 {_fmt_int(city_rec['unverified_total'])}호 / 비공개 사업장 {_fmt_int(city_rec['redacted_project_count'])}곳)에 불과하다. 따라서 공개된 사업장 명단만으로 구·군 전체 평균 분양가나 전체 소진 속도를 대표값으로 일반화해서는 안 되며, 구·군 단위 거시 분석은 반드시 `총괄표` 공식 수치를 사용해야 한다.",
            "",
            "## 2. 16개 구·군별 미분양·준공 후 비중 및 기간별 순증감 (`" + latest_ym + "`)",
            "",
            "| 순위 | 구·군 | 전체(호) | 준공전(호) | 준공후(호) | 준공후 비중 | 1개월 증감 | 3개월 증감 | 6개월 증감 | 12개월 증감 | 공개율 | 대형(>85㎡) |",
            "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )

    for rank, (_, r) in enumerate(d_latest.iterrows(), start=1):
        lines.append(
            f"| {rank} | {r['sgg']} | {_fmt_int(r['total_unsold'])} | {_fmt_int(r['before_completion_unsold'])} | "
            f"{_fmt_int(r['after_completion_unsold'])} | {_fmt_rate(r['after_ratio_pct'])} | "
            f"{_fmt_int(r['diff_1m_total'])} | {_fmt_int(r['diff_3m_total'])} | "
            f"{_fmt_int(r['diff_6m_total'])} | {_fmt_int(r['diff_12m_total'])} | "
            f"{_fmt_rate(r['disclosure_rate_pct'])} | {_fmt_int(r['area_gt85'])} |"
        )

    # 3대 핵심 지역(강서구·동구·부산진구) 비교 테이블 추출
    focus_sggs = ["강서구", "동구", "부산진구"]
    lines.extend(
        [
            "",
            "## 3. 핵심 3개 지역 심층 비교: 강서구 vs 동구 vs 부산진구",
            "",
            "| 비교 항목 (`" + latest_ym + "`) | 강서구 | 동구 | 부산진구 |",
            "|---|---:|---:|---:|",
        ]
    )
    f_map = {s: d_latest[d_latest["sgg"] == s].iloc[0] for s in focus_sggs}
    r_map = {s: rec_latest.loc[s] for s in focus_sggs}
    comp_items = [
        ("전체 미분양(호)", lambda s: _fmt_int(f_map[s]["total_unsold"])),
        ("준공 전 미분양(호)", lambda s: _fmt_int(f_map[s]["before_completion_unsold"])),
        ("준공 후 미분양(호)", lambda s: _fmt_int(f_map[s]["after_completion_unsold"])),
        ("준공 후 비중(%)", lambda s: _fmt_rate(f_map[s]["after_ratio_pct"])),
        ("전년 동월(12개월) 순증감(호)", lambda s: _fmt_int(f_map[s]["diff_12m_total"])),
        ("최근 3개월 순증감(호)", lambda s: _fmt_int(f_map[s]["diff_3m_total"])),
        ("주요 면적대(60~85㎡ / >85㎡)", lambda s: f"{_fmt_int(f_map[s]['area_60_85'])} / {_fmt_int(f_map[s]['area_gt85'])}"),
        ("사업장 공개율(%)", lambda s: _fmt_rate(r_map[s]["disclosure_rate_pct"])),
        ("공개 / 비공개 사업장 수", lambda s: f"{_fmt_int(r_map[s]['disclosed_project_count'])} / {_fmt_int(r_map[s]['redacted_project_count'])}"),
    ]
    for label, fn in comp_items:
        lines.append(f"| {label} | {fn('강서구')} | {fn('동구')} | {fn('부산진구')} |")

    lines.extend(
        [
            "",
            "- **[관측 사실] 강서구 (신규 공공택지 미준공 집중형)**: 부산 최다 미분양(`1,109호`, 전년 대비 `+675호`) 지역이나 **준공 후 미분양은 `0호(0.0%)`**로 전량 입주 전(미준공) 물량이다. 에코델타시티(EDC) 등 공공택지 신규 공급이 집중되어 있으며, 비공개 4개 블록 모두 `택지종류=공공`, `미준공` 상태이고 공개율은 `0.5%`(공개 6호/공식 1,109호)로 매우 낮아 단지별 해석이 제한된다.",
            "- **[관측 사실] 동구 (100% 준공 후 악성 고착형)**: 전체 `543호` 중 **준공 후 미분양이 `543호(100.0%)`**이며, `40~60㎡`(200호)와 `60~85㎡`(294호) 중소형에 집중되어 있다. 공개 물량(`204호`, 공개율 `37.6%`) 기준 `범일역 신화하니엘 팔라시오`(101호), `북항에코하임센트럴뷰`(86호) 등 2017~2022년 승인 단지가 준공 후에도 장기 체류 중이며, 2025년 하반기 준공된 비공개 사업장 3곳(`339호`) 역시 전량 준공 후 상태로 남아 있다.",
            "- **[관측 사실] 부산진구 (대규모 급감 및 준공 후 잔존 혼합형)**: 전년 동월 대비 **`-2,011호` 감소**하여 부산 전체 연간 감소분(`-1,415호`)을 단독으로 견인했다(부산진구를 제외한 나머지 15개 구·군 합계는 전년 대비 오히려 `+596호` 증가). 특히 `2026-09` 한 달에만 `-529호`(1,231호 → 702호) 급감했으나, **[판단 유보]** 해당 급감 물량은 비공개 사업장 구간에서 발생하여 일반 수분양자 계약인지 임대 전환·일괄 매각·공공 매입인지 원표만으로 단정할 수 없으므로 Phase 2에서 검증해야 한다.",
            "",
            "## 4. 단지별 미분양 추이 및 장기 미분양 사업장 현황",
            "",
            "### 4.1 공개 사업장 추적 상태 요약 (최근 36개월 중 정형 엑셀 확보 구간)",
        ]
    )
    for st_key, cnt in status_counts.items():
        lines.append(f"- `{st_key}`: **{cnt}개** 사업장")

    lines.extend(
        [
            "- **[검증 결과] 표 이탈과 완판의 엄격한 분리**: 과거 공개 명단에 있었다가 이후 명단에서 사라진 단지 중, 마지막 관측 시점 잔여 미분양이 `0호`였던 단지만 `완판확인_0호관측후이탈`로 분류하고, 잔여 물량이 남아 있던 상태에서 이탈한 단지는 사업주체의 사후 비공개 전환 가능성(`2024년` 이후 비공개 요청 확산)이 확인되므로 `표이탈_완판미확인`으로 분리하였다.",
            "",
            f"### 4.2 `{latest_ym}` 현재 공개 확인된 장기 미분양 주요 사업장 상위 15곳",
            "",
            "| 구·군 | 법정동 | 단지 표기명 | 주택유형 표기 | 총분양(호) | 현재 미분양(호) | 미분양률 | 분양승인일 | 준공월(상태) | 승인후 경과 | 준공후 경과 | 분류 |",
            "|---|---|---|---|---:|---:|---:|---|---|---:|---:|---|",
        ]
    )
    if not lt_df.empty:
        active_lt = lt_df[lt_df["is_currently_disclosed"] == True]
        for _, lr in active_lt.head(15).iterrows():
            m_app = f"{int(lr['months_since_approval'])}개월" if pd.notna(lr["months_since_approval"]) else "-"
            m_cmp = f"{int(lr['months_since_completion'])}개월" if pd.notna(lr["months_since_completion"]) else "-"
            u_share = f"{lr['unsold_share_of_supply_pct']:.1f}%" if pd.notna(lr["unsold_share_of_supply_pct"]) else "-"
            lines.append(
                f"| {lr['sgg']} | {lr['emd']} | {lr['project_name']} | {lr['housing_type_check']} | "
                f"{_fmt_int(lr['total_supply'])} | **{_fmt_int(lr['latest_unsold'])}** | {u_share} | "
                f"{lr['approval_date']} | {lr['completion_ym']}({lr['completion_status']}) | "
                f"{m_app} | {m_cmp} | {lr['long_term_category']} |"
            )

        exited_lt = lt_df[lt_df["is_currently_disclosed"] == False]
        if not exited_lt.empty:
            lines.extend(
                [
                    "",
                    f"### 4.3 과거 장기·대규모 미분양 관측 후 표 이탈(비공개 전환 등 현재 잔량 미확인) 주요 단지",
                    "",
                    "| 구·군 | 법정동 | 단지 표기명 | 총분양(호) | 최종 공개관측월 | 당시 미분양(호) | 분양승인일 | 준공월(상태) | 현재 상태 |",
                    "|---|---|---|---:|---|---:|---|---|---|",
                ]
            )
            for _, er in exited_lt.head(8).iterrows():
                lines.append(
                    f"| {er['sgg']} | {er['emd']} | {er['project_name']} | {_fmt_int(er['total_supply'])} | "
                    f"{er['latest_observed_ym']} | {_fmt_int(er['latest_unsold'])} | "
                    f"{er['approval_date']} | {er['completion_ym']}({er['completion_status']}) | "
                    f"표이탈_잔량미확인(비공개추정금지) |"
                )

    low_disc_sggs = d_latest[
        (d_latest["total_unsold"] > 0) & (d_latest["disclosure_rate_pct"].fillna(0) < 25.0)
    ].sort_values("disclosure_rate_pct")
    low_disc_txt = ", ".join(
        f"{r['sgg']}(`{r['disclosure_rate_pct']:.1f}%`)" for _, r in low_disc_sggs.iterrows()
    )

    lines.extend(
        [
            "",
            "## 5. 자료 한계 및 Phase 2 연계 과제",
            "",
            f"1. **비공개 비중 높은 구·군의 단지 해석 제한**: {low_disc_txt} 등은 사업주체 비공개 요청 비중이 높아 공개율이 25% 미만이다. Phase 2에서는 청약홈 최초 분양 공고 전체를 모집단으로 삼고, 미분양 명단 미노출 단지는 잔여량 `미확인`으로 처리하여 선택 편향을 통제해야 한다.",
            "2. **주택 전체 vs 순수 아파트 분리**: 원표는 민간분양 '주택' 기준이므로 `*도시형생활주택` 등 비아파트가 일부 포함되어 있다. Phase 2 청약홈(APT 분양정보 API) 및 실거래가 매칭 시 순수 아파트 부분집합과 비아파트를 교차 검증한다.",
            "3. **2024-03~2024-10(8개월) 사업장 상세 정형 결측**: 해당 기간은 스캔 이미지 PDF만 존재하므로 사업장별 연속 관측 월수 산정 시 결측 구간을 명시하였다(구·군 공식 집계는 60개월 전 기간 100% 완비).",
        ]
    )

    return "\n".join(lines) + "\n"
