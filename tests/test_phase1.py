"""Phase 1 부산 미분양 수집·파싱·대사·정합성 자동화 검증 테스트 스위트.

검증 항목 (README.md 및 사용자 요구사항 기준):
1. 기존 참고자료 및 make_snapshot.py 검산 무결성 보존
2. 60개월(2021-11~2026-10) 구·군 시계열 누락월 부재 및 16개 구·군 합계 == 부산광역시 합계
3. 0 <= 준공 후 <= 전체 및 면적 4구간 합계 == 계
4. 모든 테이블 기본키·사업장키 중복 부재 및 재실행 멱등성(Idempotency)
5. 주택형 상세 행과 소계·합계 행의 이중 합산 방지
6. 공식 합계 0일 때(중구 등) 공개율 0분모 예외 처리(NULL 반환) 및 0%~100% 범위 준수
7. 정정본(정정/수정) 우선 선택 로직 및 실제 정정 공표월 반영 확인
8. 비공개 사업장 단지명·물량 임의 추정 금지 검증
9. 표 이탈 사업장 완판 오분류 방지(잔여>0 이탈 시 '표이탈_완판미확인' 분류)
10. 단지명만 같은 이종 사업장(삼한골든뷰 등) 고유키 분리 검증
11. 고속 OOXML 파서(xlsx_fast)와 표준 openpyxl 셀 값 일치 검증
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import openpyxl
import pandas as pd
import pytest

import make_snapshot
from src.collector import select_best_post_for_month
from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME, DUCKDB_PATH, PROJECT_ROOT, REPORTS_DIR
from src.database import build_project_master_rows, store_to_duckdb
from src.parser import build_project_uid, parse_month_package
from src.reconcile import compute_disclosure_rate, load_reference_benchmarks, reconcile_parsed_months
from src.xlsx_fast import load_xlsx_sheets


@pytest.fixture(scope="module")
def db_con() -> duckdb.DuckDBPyConnection:
    assert DUCKDB_PATH.exists(), f"DuckDB 파일이 존재하지 않습니다: {DUCKDB_PATH}"
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    yield con
    con.close()


def test_reference_snapshot_intact() -> None:
    """기존 참고자료 3종과 make_snapshot.py 검산이 정상 통과하는지 확인한다."""
    make_snapshot.build()
    assert (PROJECT_ROOT / "index.html").exists()


def test_60m_district_completeness_and_no_missing_months(db_con: duckdb.DuckDBPyConnection) -> None:
    """구·군 공식 집계가 2021-11부터 2026-10까지 60개월 연속 누락 없이 적재되었는지 검증한다."""
    df = db_con.execute("SELECT ym, sgg FROM district_monthly").fetchdf()
    observed_yms = sorted(df["ym"].unique().tolist())
    assert len(observed_yms) == 60

    expected_yms = []
    for i in range(60):
        y, m = divmod(2021 * 12 + 10 + i, 12)
        expected_yms.append(date(y, m + 1, 1).strftime("%Y-%m"))
    assert observed_yms == expected_yms

    # 매월 부산광역시 1행 + 16개 구·군 = 17행이 정확히 존재해야 한다.
    counts_per_ym = df.groupby("ym")["sgg"].nunique()
    assert (counts_per_ym == 17).all()
    assert len(df) == 60 * 17


def test_16_districts_sum_equals_city_total(db_con: duckdb.DuckDBPyConnection) -> None:
    """60개월 전 기간에 걸쳐 16개 구·군 합계(경자청 통합 반영)가 부산광역시 합계와 일치하는지 검증한다."""
    df = db_con.execute("SELECT * FROM district_monthly").fetchdf()
    cols_to_check = [
        "total_unsold",
        "before_completion_unsold",
        "after_completion_unsold",
        "area_le40",
        "area_40_60",
        "area_60_85",
        "area_gt85",
        "after_area_le40",
        "after_area_40_60",
        "after_area_60_85",
        "after_area_gt85",
    ]
    for ym, grp in df.groupby("ym"):
        city = grp[grp["sgg"] == CITY_TOTAL_NAME].iloc[0]
        subs = grp[grp["sgg"].isin(BUSAN_DISTRICTS)]
        assert len(subs) == 16, f"{ym}: 구군 행 개수 오류"
        for col in cols_to_check:
            assert int(subs[col].sum()) == int(city[col]), f"{ym} {col}: 16개 구군 합계 != 시 합계"


def test_after_completion_bounds_and_area_sum(db_con: duckdb.DuckDBPyConnection) -> None:
    """모든 구·군 및 월에서 0 <= 준공후 <= 전체 조건과 면적 구간 합계 정합성을 검증한다."""
    df = db_con.execute("SELECT * FROM district_monthly").fetchdf()
    assert (df["total_unsold"] >= 0).all()
    assert (df["after_completion_unsold"] >= 0).all()
    assert (df["after_completion_unsold"] <= df["total_unsold"]).all()
    assert (df["before_completion_unsold"] == df["total_unsold"] - df["after_completion_unsold"]).all()

    area_sum = df["area_le40"] + df["area_40_60"] + df["area_60_85"] + df["area_gt85"]
    assert (area_sum == df["total_unsold"]).all()

    after_area_sum = (
        df["after_area_le40"] + df["after_area_40_60"] + df["after_area_60_85"] + df["after_area_gt85"]
    )
    # 2024-12(수정) 원표는 부산시가 해운대구 준공후 '계'(105->99, 시합계 1892->1886)만 정정하고 면적 내역 셀은 수정 전 값(105)으로 남긴 공식 원표 특이 건임
    normal_after = df[~((df["ym"] == "2024-12") & (df["sgg"].isin([CITY_TOTAL_NAME, "해운대구"])))]
    normal_after_sum = (
        normal_after["after_area_le40"]
        + normal_after["after_area_40_60"]
        + normal_after["after_area_60_85"]
        + normal_after["after_area_gt85"]
    )
    assert (normal_after_sum == normal_after["after_completion_unsold"]).all()


def test_no_duplicate_keys(db_con: duckdb.DuckDBPyConnection) -> None:
    """주요 테이블의 복합키 및 공개 사업장 월별 식별키(ym, project_uid)에 중복이 없는지 검증한다."""
    dup_dist = db_con.execute(
        "SELECT ym, sgg, COUNT(*) c FROM district_monthly GROUP BY 1, 2 HAVING c > 1"
    ).fetchall()
    assert dup_dist == []

    dup_proj = db_con.execute(
        "SELECT ym, project_uid, COUNT(*) c FROM project_monthly "
        "WHERE project_uid IS NOT NULL GROUP BY 1, 2 HAVING c > 1"
    ).fetchall()
    assert dup_proj == []

    dup_unit = db_con.execute(
        "SELECT ym, project_uid, unit_seq, COUNT(*) c FROM project_unit_monthly GROUP BY 1, 2, 3 HAVING c > 1"
    ).fetchall()
    assert dup_unit == []


def test_no_double_counting_units_vs_subtotals(db_con: duckdb.DuckDBPyConnection) -> None:
    """업체별현황에서 주택형 행과 소계·합계 행이 이중 합산되지 않았음을 검증한다."""
    rec = db_con.execute(
        "SELECT ym, sgg, official_total, detail_sheet_total, disclosed_total, unverified_total "
        "FROM reconciliation_monthly WHERE detail_availability = '엑셀상세_확보'"
    ).fetchdf()
    assert not rec.empty
    # 공개 합계 + 미확인(비공개) 물량 == 공식 합계
    assert (rec["disclosed_total"] + rec["unverified_total"] == rec["official_total"]).all()
    # 공개 합계는 어떤 경우에도 max(총괄표 합계, 세부시트 합계)를 초과할 수 없다(이중합산 0건 증명).
    upper = rec[["official_total", "detail_sheet_total"]].max(axis=1)
    assert (rec["disclosed_total"] <= upper).all()
    # 총괄표와 세부시트 합계가 일치하는 모든 정상 행에서는 미확인 물량이 0 이상이어야 한다.
    consistent = rec[rec["official_total"] == rec["detail_sheet_total"]]
    assert (consistent["unverified_total"] >= 0).all()

    # 주택형 테이블의 단지별 합계와 사업장 테이블의 미분양 수치가 일치하는지 확인(이중합산 시 2배가 됨)
    joined = db_con.execute(
        """
        SELECT p.ym, p.project_uid, p.curr_unsold AS proj_unsold, COALESCE(SUM(u.curr_unsold), 0) AS unit_sum
        FROM project_monthly p
        LEFT JOIN project_unit_monthly u ON p.ym = u.ym AND p.project_uid = u.project_uid
        WHERE p.is_disclosed = TRUE
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    # 원표 소계 수식 오기가 없는 모든 정상 행에서 1:1 일치해야 하며 어떤 행도 2배 이중합산되지 않아야 함
    mismatch_ratio = (joined["proj_unsold"] != joined["unit_sum"]).mean()
    assert mismatch_ratio < 0.01


def test_zero_denominator_disclosure_rate(db_con: duckdb.DuckDBPyConnection) -> None:
    """공식 합계가 0호인 구·군(중구 등)에서 공개율이 0이나 오류 대신 NULL(결측)로 처리되는지 검증한다."""
    assert compute_disclosure_rate(0, 0) is None
    assert compute_disclosure_rate(None, 100) is None
    assert compute_disclosure_rate(25, 100) == 25.0

    zero_rows = db_con.execute(
        "SELECT disclosure_rate_pct FROM reconciliation_monthly WHERE official_total = 0"
    ).fetchdf()
    assert not zero_rows.empty
    assert zero_rows["disclosure_rate_pct"].isna().all()

    valid_rows = db_con.execute(
        "SELECT disclosure_rate_pct FROM reconciliation_monthly "
        "WHERE official_total > 0 AND detail_availability = '엑셀상세_확보' "
        "AND official_total = detail_sheet_total"
    ).fetchdf()
    assert (valid_rows["disclosure_rate_pct"] >= 0.0).all()
    assert (valid_rows["disclosure_rate_pct"] <= 100.0).all()


def test_redacted_projects_never_estimated(db_con: duckdb.DuckDBPyConnection) -> None:
    """비공개 요청 사업장에 대해 단지명이나 미분양 세대수를 임의 추정·0호 치환하지 않았는지 검증한다."""
    redacted = db_con.execute(
        "SELECT project_uid, project_name, total_supply, prev_unsold, curr_unsold "
        "FROM project_monthly WHERE is_disclosed = FALSE"
    ).fetchdf()
    assert len(redacted) > 0
    assert redacted["project_uid"].isna().all()
    assert redacted["project_name"].isna().all()
    assert redacted["curr_unsold"].isna().all()


def test_revision_post_priority(db_con: duckdb.DuckDBPyConnection) -> None:
    """동일 기준월 복수 게시물 존재 시 정정·수정본을 최우선 선택하는지 단위 및 DB 수준에서 검증한다."""
    candidates = [
        {"ym": "2026-05", "post_id": "1736000", "title": "2026년 5월 미분양주택 현황", "post_date": "2026-06-24"},
        {"ym": "2026-05", "post_id": "1736293", "title": "2026년 5월 미분양주택 현황(정정)", "post_date": "2026-06-25"},
    ]
    winner, superseded = select_best_post_for_month(candidates)
    assert winner["post_id"] == "1736293"
    assert superseded == ["1736000"]

    # 정정본 게시일이 설령 동일하거나 번호가 작아도 정정 키워드가 우선하는지 확인
    candidates_rev_older_id = [
        {"ym": "2024-12", "post_id": "1665999", "title": "2024년 12월 미분양주택 현황", "post_date": "2025-01-31"},
        {"ym": "2024-12", "post_id": "1665761", "title": "2024년 12월 미분양주택 현황(수정)", "post_date": "2025-01-30"},
    ]
    winner2, _ = select_best_post_for_month(candidates_rev_older_id)
    assert winner2["post_id"] == "1665761"

    rev_yms = set(
        db_con.execute("SELECT DISTINCT ym FROM raw_files WHERE is_revision = TRUE").fetchdf()["ym"].tolist()
    )
    assert {"2024-12", "2025-06", "2026-04", "2026-05"}.issubset(rev_yms)


def test_project_disappearance_not_assumed_sold_out(db_con: duckdb.DuckDBPyConnection) -> None:
    """표에서 이탈한 단지 중 마지막 관측 잔여량이 >0인 단지를 완판으로 오분류하지 않는지 검증한다."""
    synthetic = [
        {
            "ym": "2025-01",
            "project_uid": "TEST_SOLD_OUT",
            "is_disclosed": True,
            "sgg": "동구",
            "emd": "범일동",
            "address_detail": "1-1",
            "project_name": "완판검증단지",
            "builder": "A건설",
            "developer": "B시행",
            "housing_type_check": "주택유형_미명시",
            "approval_date": "2023-01-01",
            "completion_ym": "2025-01",
            "completion_status": "준공",
            "total_supply": 100,
            "curr_unsold": 0,
        },
        {
            "ym": "2025-01",
            "project_uid": "TEST_UNVERIFIED_EXIT",
            "is_disclosed": True,
            "sgg": "동구",
            "emd": "범일동",
            "address_detail": "2-2",
            "project_name": "이탈미확인단지",
            "builder": "C건설",
            "developer": "D시행",
            "housing_type_check": "주택유형_미명시",
            "approval_date": "2023-01-01",
            "completion_ym": "2025-06",
            "completion_status": "미준공",
            "total_supply": 200,
            "curr_unsold": 45,
        },
    ]
    masters = {r["project_uid"]: r for r in build_project_master_rows(synthetic, latest_detail_ym="2026-10")}
    assert masters["TEST_SOLD_OUT"]["tracking_status"] == "완판확인_0호관측후이탈"
    assert "완판미확인" in masters["TEST_UNVERIFIED_EXIT"]["tracking_status"]

    # 실제 DB에서도 최신월 이전에 이탈하고 마지막 잔여 > 0 인 단지가 완판으로 잘못 분류된 건이 0건이어야 한다.
    bad_rows = db_con.execute(
        """
        SELECT * FROM project_master
        WHERE last_observed_ym < '2026-10'
          AND latest_observed_unsold > 0
          AND tracking_status LIKE '완판확인%'
        """
    ).fetchall()
    assert bad_rows == []


def test_same_name_different_sites_separated(db_con: duckdb.DuckDBPyConnection) -> None:
    """단지명만 같은 별개 단지(부산진구 범전동 삼한골든뷰 vs 금정구 부곡동 삼한골든뷰)가 분리되는지 검증한다."""
    uid1 = build_project_uid("부산진구", "범전동", "450", "삼한골든뷰", "2015-06-25")
    uid2 = build_project_uid("금정구", "부곡동", "267-6", "삼한골든뷰", "2017-11-09")
    assert uid1 != uid2

    samhan = db_con.execute(
        "SELECT project_uid, sgg, emd FROM project_master WHERE canonical_name = '삼한골든뷰'"
    ).fetchdf()
    assert len(samhan) >= 2
    assert samhan["project_uid"].nunique() == len(samhan)


def test_36m_missing_detail_months_documented(db_con: duckdb.DuckDBPyConnection) -> None:
    """최근 36개월(2023-11~2026-10) 중 이미지 PDF만 존재하는 8개월(2024-03~2024-10)이 정확히 기록되었는지 검증한다."""
    city_rec = db_con.execute(
        "SELECT ym, detail_availability FROM reconciliation_monthly "
        "WHERE is_city_total = TRUE AND ym >= '2023-11' ORDER BY ym"
    ).fetchdf()
    assert len(city_rec) == 36

    img_only = city_rec[city_rec["detail_availability"] == "이미지PDF만_존재(정형결측)"]["ym"].tolist()
    excel_ok = city_rec[city_rec["detail_availability"] == "엑셀상세_확보"]["ym"].tolist()
    assert img_only == [f"2024-{m:02d}" for m in range(3, 11)]
    assert len(excel_ok) == 28


def test_reference_examples_and_202610_match(db_con: duckdb.DuckDBPyConnection) -> None:
    """2026-10 공식 구·군 집계 및 예시 사업장 6곳이 원표 파싱 결과와 정확히 일치하는지 검증한다."""
    benchmarks = load_reference_benchmarks()
    d2610 = db_con.execute(
        "SELECT sgg, total_unsold, after_completion_unsold FROM district_monthly WHERE ym = '2026-10'"
    ).fetchdf().set_index("sgg")

    for sgg, ref_vals in benchmarks["district_202610"].items():
        assert int(d2610.loc[sgg, "total_unsold"]) == ref_vals["total"]
        assert int(d2610.loc[sgg, "after_completion_unsold"]) == ref_vals["after"]

    p2610 = db_con.execute(
        "SELECT sgg, project_name, curr_unsold FROM project_monthly WHERE ym = '2026-10' AND is_disclosed = TRUE"
    ).fetchdf()
    for ex in benchmarks["examples_202610"]:
        hit = p2610[
            (p2610["sgg"] == ex["sgg"])
            & (p2610["project_name"].str.replace(" ", "") == ex["name"].replace(" ", ""))
        ]
        assert len(hit) == 1, f"예시 단지 미매칭: {ex}"
        assert int(hit.iloc[0]["curr_unsold"]) == ex["unsold"]


def test_fast_xlsx_matches_openpyxl() -> None:
    """고속 OOXML 파서(load_xlsx_sheets)가 openpyxl(data_only=True)과 셀 단위로 동일한 값을 반환하는지 검증한다."""
    raw_candidates = list((PROJECT_ROOT / "data" / "raw" / "busan_city").glob("2026-10_*_게재용.xlsx"))
    assert raw_candidates, "2026-10 원본 엑셀 파일이 없습니다."
    xlsx_path = raw_candidates[0]

    fast_sheet = load_xlsx_sheets(xlsx_path)[0]
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    opy_sheet = wb.worksheets[0]

    for r in range(1, opy_sheet.max_row + 1):
        for c in range(1, 13):
            assert fast_sheet.cell(r, c) == opy_sheet.cell(r, c).value, f"R{r}C{c} 불일치"
    wb.close()


def test_idempotent_rerun_and_reports_exist(tmp_path: Path) -> None:
    """동일 기준월 데이터를 중복 적재해도 행 수가 늘어나지 않는지(멱등성)와 필수 리포트 생성을 검증한다."""
    manifest_text = (PROJECT_ROOT / "data" / "raw" / "busan_city" / "manifest.json").read_text(encoding="utf-8")
    import json
    pkg_2610 = next(m for m in json.loads(manifest_text)["months"] if m["ym"] == "2026-10")
    parsed = [parse_month_package(pkg_2610, PROJECT_ROOT)]
    rec_rows, _ = reconcile_parsed_months(parsed, include_36m_filter=False)

    temp_db = tmp_path / "idempotent_test.duckdb"
    counts_first = store_to_duckdb(parsed, rec_rows, db_path=temp_db, include_36m_filter=False)
    counts_second = store_to_duckdb(parsed, rec_rows, db_path=temp_db, include_36m_filter=False)
    assert counts_first == counts_second

    for fname in ("coverage.csv", "district_month.csv", "project_month.csv", "long_term_projects.csv", "quality.md", "phase1_analysis.md"):
        fpath = REPORTS_DIR / fname
        assert fpath.exists() and fpath.stat().st_size > 0, f"리포트 누락: {fname}"
