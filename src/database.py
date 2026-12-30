"""DuckDB 데이터베이스 스키마 관리 및 멱등(Idempotent) 적재 모듈.

왜 DuckDB와 트랜잭션 기반 DELETE+INSERT를 사용하는가:
- 같은 입력을 여러 번 재실행하거나 정정본으로 특정 기준월이 교체되어도 중복 행이 절대 쌓이지 않도록
  기준월(ym) 단위 원자적 갱신을 보장하기 위함이다.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from src.config import DUCKDB_PATH, ensure_directories

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_files (
    ym VARCHAR NOT NULL,
    file_role VARCHAR NOT NULL,
    post_id VARCHAR,
    title VARCHAR,
    post_date VARCHAR,
    published_date VARCHAR,
    is_revision BOOLEAN,
    revision_note VARCHAR,
    has_redaction_notice BOOLEAN,
    post_url VARCHAR,
    filename VARCHAR,
    source_url VARCHAR,
    local_path VARCHAR,
    sha256 VARCHAR,
    size_bytes BIGINT,
    source_type VARCHAR,
    collected_at VARCHAR,
    PRIMARY KEY (ym, file_role)
);

CREATE TABLE IF NOT EXISTS district_monthly (
    ym VARCHAR NOT NULL,
    sgg VARCHAR NOT NULL,
    is_city_total BOOLEAN NOT NULL,
    total_unsold INTEGER NOT NULL,
    before_completion_unsold INTEGER NOT NULL,
    after_completion_unsold INTEGER NOT NULL,
    area_le40 INTEGER NOT NULL,
    area_40_60 INTEGER NOT NULL,
    area_60_85 INTEGER NOT NULL,
    area_gt85 INTEGER NOT NULL,
    after_area_le40 INTEGER NOT NULL,
    after_area_40_60 INTEGER NOT NULL,
    after_area_60_85 INTEGER NOT NULL,
    after_area_gt85 INTEGER NOT NULL,
    fez_total_unsold INTEGER NOT NULL,
    fez_after_unsold INTEGER NOT NULL,
    raw_reported_diff_total INTEGER,
    raw_reported_diff_after INTEGER,
    current_basis_label VARCHAR,
    comparison_basis_label VARCHAR,
    comparison_basis_type VARCHAR,
    source_sheet VARCHAR,
    total_row_no INTEGER,
    after_row_no INTEGER,
    PRIMARY KEY (ym, sgg)
);

CREATE TABLE IF NOT EXISTS project_monthly (
    ym VARCHAR NOT NULL,
    record_seq INTEGER NOT NULL,
    project_uid VARCHAR,
    is_disclosed BOOLEAN NOT NULL,
    disclosure_status VARCHAR NOT NULL,
    sgg VARCHAR NOT NULL,
    is_fez BOOLEAN NOT NULL,
    emd VARCHAR,
    location_raw VARCHAR,
    address_detail VARCHAR,
    project_name VARCHAR,
    housing_note VARCHAR,
    housing_type_check VARCHAR,
    builder VARCHAR,
    developer VARCHAR,
    sector_type VARCHAR,
    sale_type VARCHAR,
    total_supply INTEGER,
    prev_unsold INTEGER,
    curr_unsold INTEGER,
    unit_type_count INTEGER,
    approval_date VARCHAR,
    contract_deadline VARCHAR,
    completion_ym VARCHAR,
    completion_status VARCHAR,
    zone_name VARCHAR,
    land_type VARCHAR,
    source_sheet VARCHAR,
    start_row INTEGER,
    end_row INTEGER,
    PRIMARY KEY (ym, record_seq)
);

CREATE TABLE IF NOT EXISTS project_unit_monthly (
    ym VARCHAR NOT NULL,
    project_uid VARCHAR NOT NULL,
    unit_seq INTEGER NOT NULL,
    sgg VARCHAR NOT NULL,
    project_name VARCHAR,
    scale_raw VARCHAR,
    area_sqm DOUBLE,
    area_bucket VARCHAR,
    total_supply INTEGER NOT NULL,
    prev_unsold INTEGER NOT NULL,
    curr_unsold INTEGER NOT NULL,
    completion_status VARCHAR,
    row_no INTEGER,
    PRIMARY KEY (ym, project_uid, unit_seq)
);

CREATE TABLE IF NOT EXISTS project_master (
    project_uid VARCHAR PRIMARY KEY,
    sgg VARCHAR NOT NULL,
    emd VARCHAR,
    address_detail VARCHAR,
    canonical_name VARCHAR,
    name_variants VARCHAR,
    builder VARCHAR,
    developer VARCHAR,
    housing_type_check VARCHAR,
    approval_date VARCHAR,
    latest_completion_ym VARCHAR,
    latest_completion_status VARCHAR,
    total_supply INTEGER,
    first_observed_ym VARCHAR,
    last_observed_ym VARCHAR,
    observed_months_count INTEGER,
    max_unsold INTEGER,
    latest_observed_unsold INTEGER,
    tracking_status VARCHAR
);

CREATE TABLE IF NOT EXISTS reconciliation_monthly (
    ym VARCHAR NOT NULL,
    sgg VARCHAR NOT NULL,
    is_city_total BOOLEAN NOT NULL,
    detail_availability VARCHAR NOT NULL,
    official_total INTEGER NOT NULL,
    official_before INTEGER NOT NULL,
    official_after INTEGER NOT NULL,
    detail_sheet_total INTEGER,
    disclosed_total INTEGER,
    disclosed_after INTEGER,
    unverified_total INTEGER,
    unverified_after INTEGER,
    disclosure_rate_pct DOUBLE,
    after_disclosure_rate_pct DOUBLE,
    disclosed_project_count INTEGER,
    disclosed_active_project_count INTEGER,
    redacted_project_count INTEGER,
    confirmed_non_apt_unsold INTEGER,
    ref_kosis_total INTEGER,
    ref_kosis_after INTEGER,
    ref_diff_total INTEGER,
    ref_diff_after INTEGER,
    anomaly_note VARCHAR,
    PRIMARY KEY (ym, sgg)
);
"""


def build_project_master_rows(
    project_rows: list[dict[str, Any]],
    latest_detail_ym: str,
) -> list[dict[str, Any]]:
    """공개 사업장의 관측 이력을 집계하여 project_master 테이블 행을 생성한다.

    중요 원칙:
    - 표에서 사라진 사업장은 마지막 관측 미분양이 0호인 경우에만 '완판확인_0호관측'으로 분류하고,
      잔여 물량이 1호 이상이었는데 이후 월에 보이지 않는 경우에는 비공개 전환 가능성을 고려하여
      '표이탈_완판미확인'으로 엄격히 분리한다.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in project_rows:
        if r["is_disclosed"] and r["project_uid"]:
            grouped.setdefault(r["project_uid"], []).append(r)

    master_rows: list[dict[str, Any]] = []
    for uid, obs_list in sorted(grouped.items()):
        obs_sorted = sorted(obs_list, key=lambda x: x["ym"])
        first_obs = obs_sorted[0]
        last_obs = obs_sorted[-1]
        names = sorted({r["project_name"] for r in obs_sorted if r.get("project_name")})
        unsold_series = [int(r["curr_unsold"] or 0) for r in obs_sorted]
        last_unsold = unsold_series[-1]

        if last_obs["ym"] == latest_detail_ym:
            if last_unsold == 0:
                status = "현재표기재_잔여0호"
            else:
                status = "현재미분양_진행중"
        else:
            if last_unsold == 0:
                status = "완판확인_0호관측후이탈"
            else:
                status = "표이탈_완판미확인(비공개전환_또는_소진미상)"

        master_rows.append(
            {
                "project_uid": uid,
                "sgg": last_obs["sgg"],
                "emd": last_obs["emd"] or first_obs["emd"],
                "address_detail": last_obs["address_detail"] or first_obs["address_detail"],
                "canonical_name": last_obs["project_name"],
                "name_variants": " | ".join(names),
                "builder": last_obs["builder"] or first_obs["builder"],
                "developer": last_obs["developer"] or first_obs["developer"],
                "housing_type_check": last_obs["housing_type_check"],
                "approval_date": last_obs["approval_date"] or first_obs["approval_date"],
                "latest_completion_ym": last_obs["completion_ym"],
                "latest_completion_status": last_obs["completion_status"],
                "total_supply": last_obs["total_supply"],
                "first_observed_ym": first_obs["ym"],
                "last_observed_ym": last_obs["ym"],
                "observed_months_count": len({r["ym"] for r in obs_sorted}),
                "max_unsold": max(unsold_series),
                "latest_observed_unsold": last_unsold,
                "tracking_status": status,
            }
        )

    return master_rows


def _replace_table_by_yms(
    con: duckdb.DuckDBPyConnection,
    table_name: str,
    rows: list[dict[str, Any]],
    yms: list[str],
) -> None:
    """대상 기준월(yms)의 기존 데이터를 삭제한 뒤 새 데이터프레임을 컬럼명 매칭으로 적재한다."""
    if yms:
        placeholders = ",".join("?" for _ in yms)
        con.execute(f"DELETE FROM {table_name} WHERE ym IN ({placeholders})", yms)
    if not rows:
        return
    df = pd.DataFrame(rows)
    cols = ", ".join(df.columns)
    con.register("_tmp_df", df)
    con.execute(f"INSERT INTO {table_name} ({cols}) SELECT {cols} FROM _tmp_df")
    con.unregister("_tmp_df")


def store_to_duckdb(
    parsed_months: list[dict[str, Any]],
    reconciliation_rows: list[dict[str, Any]],
    db_path: Path = DUCKDB_PATH,
    include_36m_filter: bool = True,
) -> dict[str, int]:
    """파싱 및 대사 결과를 DuckDB에 원자적·멱등적으로 저장한다."""
    ensure_directories()
    all_yms = sorted({m["ym"] for m in parsed_months})
    project_scope_yms = set(all_yms[-36:]) if include_36m_filter else set(all_yms)

    raw_file_rows: list[dict[str, Any]] = []
    district_rows: list[dict[str, Any]] = []
    project_rows: list[dict[str, Any]] = []
    unit_rows: list[dict[str, Any]] = []

    for m in parsed_months:
        pkg = m["package_meta"]
        for att in pkg["attachments"]:
            raw_file_rows.append(
                {
                    "ym": pkg["ym"],
                    "file_role": att["file_role"],
                    "post_id": str(pkg.get("post_id", "")),
                    "title": pkg.get("title", ""),
                    "post_date": pkg.get("post_date", ""),
                    "published_date": pkg.get("published_date", ""),
                    "is_revision": bool(pkg.get("is_revision", False)),
                    "revision_note": pkg.get("revision_note", ""),
                    "has_redaction_notice": bool(pkg.get("has_redaction_notice", False)),
                    "post_url": pkg.get("post_url", ""),
                    "filename": att["filename"],
                    "source_url": att["source_url"],
                    "local_path": att["local_path"],
                    "sha256": att["sha256"],
                    "size_bytes": int(att["size_bytes"]),
                    "source_type": att["source_type"],
                    "collected_at": att["collected_at"],
                }
            )
        district_rows.extend(m["district_rows"])
        if m["ym"] in project_scope_yms and m["detail_status"] == "excel_parsed":
            project_rows.extend(m["project_rows"])
            unit_rows.extend(m["unit_rows"])

    con = duckdb.connect(str(db_path))
    try:
        con.execute(SCHEMA_SQL)
        con.execute("BEGIN TRANSACTION")
        _replace_table_by_yms(con, "raw_files", raw_file_rows, all_yms)
        _replace_table_by_yms(con, "district_monthly", district_rows, all_yms)
        _replace_table_by_yms(con, "project_monthly", project_rows, all_yms)
        _replace_table_by_yms(con, "project_unit_monthly", unit_rows, all_yms)
        _replace_table_by_yms(con, "reconciliation_monthly", reconciliation_rows, all_yms)

        # project_master는 DB 내 전체 project_monthly 기준으로 항상 최신 상태로 재구축
        all_proj_df = con.execute("SELECT * FROM project_monthly WHERE is_disclosed = TRUE").fetchdf()
        con.execute("DELETE FROM project_master")
        if not all_proj_df.empty:
            latest_ym = str(all_proj_df["ym"].max())
            master_rows = build_project_master_rows(all_proj_df.to_dict("records"), latest_detail_ym=latest_ym)
            if master_rows:
                mdf = pd.DataFrame(master_rows)
                mcols = ", ".join(mdf.columns)
                con.register("_tmp_master", mdf)
                con.execute(f"INSERT INTO project_master ({mcols}) SELECT {mcols} FROM _tmp_master")
                con.unregister("_tmp_master")

        con.execute("COMMIT")

        counts = {
            tbl: int(con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in (
                "raw_files",
                "district_monthly",
                "project_monthly",
                "project_unit_monthly",
                "project_master",
                "reconciliation_monthly",
            )
        }
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()

    return counts
