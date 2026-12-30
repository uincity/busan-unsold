"""3단계 DuckDB 적재 모듈.

왜 1·2단계 테이블과 완전히 분리된 테이블 화이트리스트를 사용하는가:
- 1·2단계 검증 완료 테이블을 실수로 덮어쓰지 않도록 보호하고,
  3단계 재실행 시 동일 트랜잭션 안에서 원자적으로 교체(CREATE OR REPLACE)하여 중복 적재를 막기 위함이다.
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from src.config import DUCKDB_PATH

PHASE3_TABLES: tuple[str, ...] = (
    "rone_coverage_review",
    "phase3_district_monthly_panel",
    "phase3_next_supply_notices",
    "phase3_next_supply_regimes",
    "phase3_postponement_audit",
    "phase3_surge_events",
    "phase3_event_sensitivity",
    "phase3_fe_models",
    "phase3_counterexamples",
    "phase3_dong_trajectories",
)


def store_phase3_tables(frames: dict[str, pd.DataFrame], db_path: Path = DUCKDB_PATH) -> dict[str, int]:
    """3단계 결과 데이터프레임들을 단일 트랜잭션으로 교체 적재하고 테이블별 행 수를 반환한다."""
    unknown = set(frames) - set(PHASE3_TABLES)
    if unknown:
        raise ValueError(f"허용되지 않은 3단계 테이블명: {unknown}")
    con = duckdb.connect(str(db_path))
    try:
        con.execute("BEGIN TRANSACTION")
        for name, df in frames.items():
            con.register("_p3_tmp", df)
            con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT * FROM _p3_tmp")
            con.unregister("_p3_tmp")
        con.execute("COMMIT")
        return {name: int(con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]) for name in frames}
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()
