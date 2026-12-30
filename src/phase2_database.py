"""2단계 DuckDB 적재 모듈.

왜 CREATE OR REPLACE(전체 재작성)인가:
- 2단계 테이블은 원천(청약홈·실거래·KOSIS) 캐시에서 매번 전량 재계산되는 파생 테이블이므로,
  부분 갱신보다 원자적 전체 교체가 중복 적재를 원천 차단한다. 1단계 테이블은 절대 건드리지 않는다.
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from src.config import DUCKDB_PATH

PHASE2_TABLES: tuple[str, ...] = (
    "applyhome_notices",
    "applyhome_units",
    "rt_apt_trades",
    "complex_coordinates",
    "district_housing_stock",
    "notice_unsold_link",
    "unlinked_unsold_projects",
    "price_comparisons",
    "supply_hypothesis_district",
    "product_mix_unsold",
    "location_profile",
    "sudden_drop_audit",
    "hypothesis_evidence",
)


def store_phase2_tables(frames: dict[str, pd.DataFrame], db_path: Path = DUCKDB_PATH) -> dict[str, int]:
    """2단계 결과 데이터프레임을 한 트랜잭션으로 교체 적재하고 행 수를 반환한다."""
    unknown = set(frames) - set(PHASE2_TABLES)
    if unknown:
        raise ValueError(f"허용되지 않은 2단계 테이블명: {unknown}")
    con = duckdb.connect(str(db_path))
    try:
        con.execute("BEGIN TRANSACTION")
        for name, df in frames.items():
            con.register("_p2_tmp", df)
            con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM _p2_tmp")
            con.unregister("_p2_tmp")
        con.execute("COMMIT")
        return {name: int(con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in frames}
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
