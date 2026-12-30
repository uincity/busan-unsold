"""Phase 3(다음 분양과 기존 아파트 거래 변화) 정합성 및 방법론 자동화 테스트 스위트.

왜 이 테스트들이 필요한가 (README.md 3단계 지침 및 공통 원칙 대조):
1. 공고일 직전 공개 미분양 연결 시 실제 게시일(post_date < notice_date) 규칙을 지켜 선행참조 편향이 없음을 보장한다.
2. 관측 종료일(2026-10-31) 이후 도래하는 미래 구간(+3·+6·+12개월)이 절대 0이나 부분치로 채워지지 않고 NULL로 비워짐을 검증한다.
3. 신규 분양이 없는 관측 완료 구간에서 '공급 0'과 '경쟁률·미달비율 미관측(NULL)'이 분리되고,
   청약 경쟁률이 단순 평균이 아닌 '신청 수 합계 ÷ 공급 수 합계'로 계산됨을 검증한다.
4. 한국부동산원 R-ONE 구·군별 월간 매매가격지수(16개 구·군 완비)와 시·도 단위 실거래가격지수(구·군 미제공)의 제공 범위가 정확히 기록됨을 확인한다.
5. 실거래량에서 취소 및 완전 중복 계약이 모두 제거되고, 반복관측(단지×유사면적×층군) 보조지수가 단순 평균의 구성 왜곡을 제거함을 단위 테스트로 증명한다.
6. 미분양 급증 사건의 인접 월 최초 달 병합, 유사 비교군 매칭(±6개월 급증 배제·사전 추세 근접), 상위 10%→20% 민감도 점검을 확인한다.
7. 이원 고정효과(구·군+월 FE) 모형의 공통 금리 중복 미투입, 가격 하락 선행 반례 수록, 대연동·우동 사례의 유효 거래 수·미분양 매칭 우선 제시 및 멱등성을 검증한다.
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from src.config import BUSAN_DISTRICTS, DUCKDB_PATH, RAW_RONE_DIR, REPORTS_DIR
from src.phase2_analyzer import LATEST_UNSOLD_YM
from src.phase3_database import PHASE3_TABLES, store_phase3_tables
from src.phase3_existing_market import (
    clean_and_deduplicate_trades,
    compute_repeat_and_simple_trade_metrics,
)
from src.phase3_next_supply import (
    LATEST_OBSERVED_DATE,
    _summarize_window_notices,
    ym_add,
)
from datetime import date
from src.phase2_analyzer import add_months


@pytest.fixture(scope="module")
def db_con() -> duckdb.DuckDBPyConnection:
    assert DUCKDB_PATH.exists(), f"DuckDB 파일이 존재하지 않습니다: {DUCKDB_PATH}"
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    yield con
    con.close()


def test_phase3_tables_and_reports_exist(db_con: duckdb.DuckDBPyConnection) -> None:
    """1·2단계 테이블 보존과 함께 3단계 DuckDB 10개 테이블 및 reports/ 산출물 11종이 정상 생성되었는지 확인한다."""
    existing = {r[0] for r in db_con.execute("SHOW TABLES").fetchall()}
    for tbl in PHASE3_TABLES:
        assert tbl in existing, f"3단계 DuckDB 테이블 누락: {tbl}"
        cnt = int(db_con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        assert cnt > 0, f"3단계 DuckDB 테이블이 비어 있습니다: {tbl}"

    # 1·2단계 핵심 테이블 보존 확인
    assert {"district_monthly", "project_monthly", "applyhome_notices", "rt_apt_trades", "price_comparisons"}.issubset(existing)

    expected_files = [
        "phase3_analysis.md",
        "phase3_rone_coverage.csv",
        "phase3_district_monthly_panel.csv",
        "phase3_next_supply_notices.csv",
        "phase3_next_supply_regimes.csv",
        "phase3_postponement_audit.csv",
        "phase3_surge_events.csv",
        "phase3_event_sensitivity.csv",
        "phase3_fe_models.csv",
        "phase3_counterexamples.csv",
        "phase3_dong_trajectories.csv",
    ]
    for fname in expected_files:
        p = REPORTS_DIR / fname
        assert p.exists() and p.stat().st_size > 100, f"3단계 산출물 누락 또는 빈 파일: {p}"


def test_rone_granularity_and_manifest_safety(db_con: duckdb.DuckDBPyConnection) -> None:
    """R-ONE 제공 범위 검토표와 패널 수록 범위(16개 구·군×70개월), 매니페스트 보안성을 검증한다."""
    cov = db_con.execute("SELECT * FROM rone_coverage_review").fetchdf()
    sale_row = cov[cov["series_name"].str.contains("매매가격지수")].iloc[0]
    rt_row = cov[cov["series_name"].str.contains("실거래 가격지수")].iloc[0]
    assert bool(sale_row["busan_district_available"]) is True
    assert bool(rt_row["busan_district_available"]) is False

    panel = db_con.execute("SELECT sgg, is_city_total, ym, rone_apt_sale_index FROM phase3_district_monthly_panel").fetchdf()
    d_panel = panel[~panel["is_city_total"]]
    assert set(d_panel["sgg"].unique()) == set(BUSAN_DISTRICTS)
    assert len(d_panel) == 16 * 70  # 2021-01 ~ 2026-10 (70개월)
    assert d_panel["rone_apt_sale_index"].notna().all(), "구·군별 R-ONE 매매가격지수에 결측이 있습니다."

    manifest_path = RAW_RONE_DIR / "manifest_rone.json"
    assert manifest_path.exists()
    m_txt = manifest_path.read_text(encoding="utf-8")
    m_json = json.loads(m_txt)
    assert isinstance(m_json.get("reb_rone_api_key_configured"), bool)
    assert all(len(f.get("sha256", "")) == 64 for f in m_json.get("files", []))


def test_next_supply_no_lookahead_and_future_blanking(db_con: duckdb.DuckDBPyConnection) -> None:
    """공고일 직전 공개 미분양의 선행참조 금지(post_date < notice_date), 미래 미도래 비움, 무공급과 경쟁률 미관측 분리를 검증한다."""
    df = db_con.execute("SELECT * FROM phase3_next_supply_notices").fetchdf()
    assert len(df) >= 115

    # 조합원 취소·자격상실 후속 재공고가 최초 분양 모집단에서 제외되었는지 확인
    assert not df["house_name"].str.contains(r"조합원\s*(?:취소|자격상실)", regex=True).any()

    # 모든 행에서 직전 미분양 원표 게시일이 모집공고일보다 엄격히 앞서는지 확인
    valid_prior = df[df["prior_disclosed_post_date"].notna()]
    assert len(valid_prior) == len(df)
    assert (valid_prior["prior_disclosed_post_date"] < valid_prior["notice_date"]).all(), "공고일 이후 게시된 미분양 원표가 선행 참조됨!"

    for h in (3, 6, 12):
        end_dates = df["notice_date"].apply(lambda s: add_months(date.fromisoformat(s), h))
        unobserved = df[end_dates > LATEST_OBSERVED_DATE]
        observed = df[end_dates <= LATEST_OBSERVED_DATE]

        assert len(unobserved) > 0, f"+{h}개월 미도래 표본이 존재해야 합니다."
        assert (unobserved[f"next_{h}m_status"] == "관측기간미도래_비움").all()
        for col in (
            f"next_{h}m_notice_cnt",
            f"next_{h}m_supply_units",
            f"next_{h}m_premium_median_pct",
            f"next_{h}m_rank1_comp_weighted",
            f"next_{h}m_shortfall_unit_share_pct",
        ):
            assert unobserved[col].isna().all(), f"미래 미도래 구간({col})에 값이 채워져 있습니다!"

        zero_sup = observed[observed[f"next_{h}m_status"] == "관측완료_무공급"]
        if not zero_sup.empty:
            assert (zero_sup[f"next_{h}m_notice_cnt"] == 0).all()
            assert (zero_sup[f"next_{h}m_supply_units"] == 0).all()
            assert zero_sup[f"next_{h}m_rank1_comp_weighted"].isna().all(), "무공급 구간의 경쟁률이 NULL(미관측)이 아닙니다!"
            assert zero_sup[f"next_{h}m_shortfall_unit_share_pct"].isna().all()


def test_supply_weighted_competition_rate_formula() -> None:
    """청약 경쟁률이 단순 평균이 아닌 '신청 수 합계 ÷ 공급 세대수 합계'로 정확히 산출되는지 단위 테스트한다."""
    notices = pd.DataFrame([{"pblanc_no": "P1", "total_supply_cnt": 110}])
    # 주택형 A: 공급 100호, 1순위 신청 50건 (0.5배, 미달)
    # 주택형 B: 공급 10호, 1순위 신청 220건 (22.0배, 마감)
    # 단순 평균이면 (0.5 + 22.0)/2 = 11.25배로 왜곡되지만, 공급가중 합계비는 (50+220)/(100+10) = 270/110 = 2.45배여야 함!
    units = pd.DataFrame(
        [
            {"pblanc_no": "P1", "general_final_supply_cnt": 100, "general_supply_cnt": 100, "rank1_apply_cnt": 50},
            {"pblanc_no": "P1", "general_final_supply_cnt": 10, "general_supply_cnt": 10, "rank1_apply_cnt": 220},
        ]
    )
    price = pd.DataFrame([{"pblanc_no": "P1", "launch_premium_pct": 15.0}])
    res = _summarize_window_notices(notices, units, price)
    assert res["rank1_comp_weighted"] == round(270 / 110, 2)
    assert res["shortfall_unit_share_pct"] == 50.0


def test_trade_deduplication_and_repeat_cell_vs_simple_mean() -> None:
    """취소·중복 계약 제거와 반복관측 셀 고정효과 지수의 구성 왜곡(Composition bias) 제거를 단위 테스트한다."""
    synth = pd.DataFrame(
        [
            # 동일 셀(단지A, 84㎡, 중층 10층): 2023-11과 2023-12 모두 전용㎡당 600만원으로 가격 불변(0% 변화) (월 5건씩)
            *[
                {
                    "sgg": "남구", "emd": "대연동", "bonbun": "100", "bubun": "0", "complex_name": "단지A",
                    "complex_key": "남구|대연동|100-0|단지A", "exclusive_area_sqm": 84.9,
                    "contract_ym": "2023-11", "contract_date": f"2023-11-0{i}", "floor": 10,
                    "price_manwon": 50940, "price_per_sqm_manwon": 600.0, "dong_label": "101", "is_cancelled": False,
                }
                for i in range(1, 6)
            ],
            *[
                {
                    "sgg": "남구", "emd": "대연동", "bonbun": "100", "bubun": "0", "complex_name": "단지A",
                    "complex_key": "남구|대연동|100-0|단지A", "exclusive_area_sqm": 84.9,
                    "contract_ym": "2023-12", "contract_date": f"2023-12-0{i}", "floor": 10,
                    "price_manwon": 50940, "price_per_sqm_manwon": 600.0, "dong_label": "101", "is_cancelled": False,
                }
                for i in range(1, 6)
            ],
            # 완전 중복 행 1건 + 취소 행 1건 (둘 다 제거되어야 함)
            {
                "sgg": "남구", "emd": "대연동", "bonbun": "100", "bubun": "0", "complex_name": "단지A",
                "complex_key": "남구|대연동|100-0|단지A", "exclusive_area_sqm": 84.9,
                "contract_ym": "2023-12", "contract_date": "2023-12-01", "floor": 10,
                "price_manwon": 50940, "price_per_sqm_manwon": 600.0, "dong_label": "101", "is_cancelled": False,
            },
            {
                "sgg": "남구", "emd": "대연동", "bonbun": "100", "bubun": "0", "complex_name": "단지A",
                "complex_key": "남구|대연동|100-0|단지A", "exclusive_area_sqm": 84.9,
                "contract_ym": "2023-12", "contract_date": "2023-12-09", "floor": 12,
                "price_manwon": 99000, "price_per_sqm_manwon": 1166.0, "dong_label": "101", "is_cancelled": True,
            },
            # 2023-12에만 1회성 초고가 펜트하우스 거래 3건 등장 -> 단순 평균은 급등하지만 반복관측 셀 지수는 100.0으로 불변이어야 함!
            *[
                {
                    "sgg": "남구", "emd": "대연동", "bonbun": "200", "bubun": "0", "complex_name": "신축펜트B",
                    "complex_key": "남구|대연동|200-0|신축펜트B", "exclusive_area_sqm": 160.0,
                    "contract_ym": "2023-12", "contract_date": f"2023-12-1{i}", "floor": 35,
                    "price_manwon": 240000, "price_per_sqm_manwon": 1500.0, "dong_label": "201", "is_cancelled": False,
                }
                for i in range(1, 4)
            ],
        ]
    )
    cleaned, stats = clean_and_deduplicate_trades(synth, min_ym="2023-11", max_ym="2023-12")
    assert stats["cancelled_removed"] == 1
    assert stats["exact_duplicates_removed"] == 1
    assert stats["valid_dedup_trades"] == 13

    metrics = compute_repeat_and_simple_trade_metrics(cleaned, all_yms=["2023-11", "2023-12"], base_ym="2023-11")
    nam = metrics[metrics["sgg"] == "남구"].set_index("ym")
    assert nam.loc["2023-12", "simple_mean_per_sqm"] > nam.loc["2023-11", "simple_mean_per_sqm"] * 1.4
    assert nam.loc["2023-11", "repeat_cell_index"] == 100.0
    assert nam.loc["2023-12", "repeat_cell_index"] == 100.0


def test_surge_events_comparators_sensitivity_and_future_blanking(db_con: duckdb.DuckDBPyConnection) -> None:
    """급증 사건의 인접 월 병합, 비교군 사전 추세 근접성, 미래 구간 비움, 상위 10%·20% 민감도 산출을 검증한다."""
    ev = db_con.execute("SELECT * FROM phase3_surge_events").fetchdf()
    assert len(ev) >= 10

    # 동일 구·군 내 인접 사건은 최소 4개월 이상 떨어져 있어야 함(3개월 이내 트리거 병합 검증)
    for _, g in ev.groupby("sgg"):
        yms = sorted(g["event_ym"].tolist())
        for a, b in zip(yms, yms[1:]):
            diff_m = (int(b[:4]) - int(a[:4])) * 12 + (int(b[5:7]) - int(a[5:7]))
            assert diff_m > 3, f"인접 이벤트가 최초 달로 병합되지 않았습니다: {a}, {b}"

    # 매칭 완료 사건은 자기 자신을 비교군에 포함하지 않으며 사전 6개월 가격추세 격차가 2.0%p 이내여야 함
    matched = ev[ev["comparator_status"].str.startswith("매칭완료")]
    assert len(matched) >= 5
    for _, r in matched.iterrows():
        comps = r["comparators"].split("+")
        assert r["sgg"] not in comps
        assert abs(float(r["pre6_rone_chg_pct"]) - float(r["comp_pre6_rone_chg_pct"])) <= 2.001

    # 미래 미도래 시점 비움 확인
    for h in (3, 6, 12):
        unobs = ev[ev["event_ym"].apply(lambda y: ym_add(y, h) > LATEST_UNSOLD_YM)]
        if not unobs.empty:
            assert (unobs[f"horizon_{h}m_status"] == "관측기간미도래_비움").all()
            assert unobs[f"rone_chg_{h}m_pct"].isna().all()
            assert unobs[f"rone_diff_{h}m_pp"].isna().all()

    sens = db_con.execute("SELECT * FROM phase3_event_sensitivity").fetchdf()
    assert len(sens) == 4
    assert sens["quantile_pct"].isin(["상위 10%", "상위 20%"]).all()


def test_fe_models_counterexamples_and_dong_trajectories(db_con: duckdb.DuckDBPyConnection) -> None:
    """이원 FE 모형(금리 미중복), 가격 선행하락 반례, 대연동·우동 사례(유효거래·미분양매칭 우선 제시)를 검증한다."""
    fe = db_con.execute("SELECT * FROM phase3_fe_models").fetchdf()
    assert len(fe) >= 20
    assert (fe["n_districts"] == 16).all()
    assert not fe["regressor"].str.contains("rate|금리", case=False).any()

    ce = db_con.execute("SELECT * FROM phase3_counterexamples").fetchdf()
    assert ce["counterexample_type"].str.contains("반례유형A_가격하락_선행").any()
    assert ce["counterexample_type"].str.contains("반례유형B_급증후_기존아파트_가격반등").any()

    dong = db_con.execute("SELECT * FROM phase3_dong_trajectories").fetchdf()
    assert set(dong["case"].unique()) == {"남구 대연동", "해운대구 우동"}
    cols = list(dong.columns)
    # 유효 거래 수와 공개 미분양 매칭 상태가 시세 열들보다 앞쪽에 배치되었는지 확인
    assert cols.index("valid_dedup_trades_2021_202610") < cols.index("median_per_sqm_2023H2")
    assert cols.index("public_unsold_match_status") < cols.index("median_per_sqm_2023H2")

    # 구 전체 합계(남구 201호, 해운대구 734호) 배분 금지 확인
    nam_u = dong[(dong["case"] == "남구 대연동") & dong["unsold_202610_units"].notna()]["unsold_202610_units"]
    hae_u = dong[(dong["case"] == "해운대구 우동") & dong["unsold_202610_units"].notna()]["unsold_202610_units"]
    assert (nam_u < 201).all()
    assert (hae_u < 734).all()


def test_phase3_store_idempotency(tmp_path: Path) -> None:
    """동일 데이터프레임 2회 연속 적재 시 중복 행이 생기지 않는 원자적 멱등성을 검증한다."""
    tmp_db = tmp_path / "test_p3_idempotent.duckdb"
    sample = {
        "rone_coverage_review": pd.DataFrame([{"series_name": "테스트지수", "busan_district_available": True}]),
    }
    c1 = store_phase3_tables(sample, db_path=tmp_db)
    c2 = store_phase3_tables(sample, db_path=tmp_db)
    assert c1["rone_coverage_review"] == 1
    assert c2["rone_coverage_review"] == 1
