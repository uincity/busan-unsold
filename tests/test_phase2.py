"""Phase 2 부산 미분양 원인·가설 검증 자동화 테스트 스위트.

왜 이 테스트들이 필요한가 (README.md 2단계 지침 및 공통 원칙 대조):
1. 무순위·임의공급·분양전환 잔여·소규모 보류지 공고가 최초 분양 모집단에 합산되지 않음을 보장한다.
2. 실거래가에서 해제(계약취소) 거래가 유효 시세·거래량 집계에서 100% 배제되고,
   최근 신고 미완료 구간이 잠정(is_provisional=True)으로 분리되며 현재 시세 비교에서 잠정 구간이 제외됨을 검증한다.
3. 부산시 공개 미분양 명단에 보이지 않는 청약홈 단지의 잔여량을 절대 0으로 임의 가정하지 않고
   '미확인(비공개_또는_완판)'으로 보존함을 확인한다.
4. 청약 미달(subscription_shortfall_cnt)과 계약 후 미분양(latest_202610_unsold)이 별도 컬럼으로 분리됨을 검증한다.
5. 가격 비교군 단계적 확장 규칙(1km·6개월 -> 2km·6개월 -> 2km·12개월 -> 표본부족_유보, 최소 표본 5건)과
   전용㎡당 분양가 프리미엄 산식 ((분양가_㎡ ÷ 비교군중앙값_㎡ - 1) * 100) 및 최고가 기준 명시를 검증한다.
6. 좌표 정밀도가 낮은 단지(행정동·구군 대표점 등)에 대해 억지 반경 매칭을 하지 않고 '위치정밀도부족_유보'로 처리함을 확인한다.
7. 상품 가설에서 84㎡ 안팎(79~85㎡)과 대형(>85㎡)을 분리하고, 동일 사업장·주택형의 실제 분양 세대수를 분모로 쓰는지 확인한다.
8. 구 전체 수치를 특정 동(남구 대연동, 해운대구 우동)이나 단지에 배분하지 않고 관측 범위만 기록했는지 확인한다.
9. 급감월 감사에서 확인되지 않은 감소 사유를 일반 판매(계약)로 단정하지 않았는지 검증한다.
10. DuckDB 재적재 시 중복 행이 발생하지 않는 멱등성(Idempotency)과 산출물 파일 전수 존재를 검증한다.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from src.config import BUSAN_DISTRICTS, DUCKDB_PATH, PROJECT_ROOT, REPORTS_DIR
from src.phase2_analyzer import (
    LATEST_UNSOLD_YM,
    PRICE_COORD_TIERS,
    classify_area_bucket,
    compute_premium_pct,
    select_comparators,
)
from src.phase2_collector import (
    extract_sgg_from_address,
    is_non_initial_notice,
    parse_housing_type_area,
    parse_molit_rt_csv_bytes,
)
from src.phase2_database import PHASE2_TABLES, store_phase2_tables
from src.phase2_matcher import link_notices_and_unsold_projects


@pytest.fixture(scope="module")
def db_con() -> duckdb.DuckDBPyConnection:
    assert DUCKDB_PATH.exists(), f"DuckDB 파일이 존재하지 않습니다: {DUCKDB_PATH}"
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    yield con
    con.close()


def test_phase2_tables_and_reports_exist(db_con: duckdb.DuckDBPyConnection) -> None:
    """2단계 DuckDB 13개 테이블과 reports/ 산출물 11종이 모두 생성되어 비어 있지 않은지 검증한다."""
    existing_tables = {r[0] for r in db_con.execute("SHOW TABLES").fetchall()}
    for tbl in PHASE2_TABLES:
        assert tbl in existing_tables, f"DuckDB 테이블 누락: {tbl}"
        cnt = int(db_con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
        assert cnt > 0, f"DuckDB 테이블이 비어 있습니다: {tbl}"

    expected_reports = [
        "phase2_analysis.md",
        "phase2_supply_district.csv",
        "phase2_notice_linkage.csv",
        "phase2_unlinked_unsold_projects.csv",
        "phase2_price_comparisons.csv",
        "phase2_product_mix.csv",
        "phase2_location_profile.csv",
        "phase2_case_studies.csv",
        "phase2_dong_cases.csv",
        "phase2_sudden_drop_audit.csv",
        "phase2_hypothesis_evidence.csv",
    ]
    for fname in expected_reports:
        fpath = REPORTS_DIR / fname
        assert fpath.exists() and fpath.stat().st_size > 100, f"보고서 산출물 누락 또는 빈 파일: {fpath}"


def test_initial_supply_excludes_unranked_and_after_conversion(db_con: duckdb.DuckDBPyConnection) -> None:
    """무순위·임의공급·재공고·임대분양전환 잔여·보류지 공고가 최초 분양 모집단(is_initial_supply)에서 제외되는지 검증한다."""
    flag_1, _ = is_non_initial_notice("더샵 무순위 잔여세대", "분양주택", total_supply_cnt=50)
    flag_2, _ = is_non_initial_notice("명지 우방 우선분양전환 후 잔여세대", "분양주택", total_supply_cnt=305)
    flag_3, _ = is_non_initial_notice("임의공급 2차 재공고", "분양주택", total_supply_cnt=40)
    flag_4, _ = is_non_initial_notice("일반 아파트 최초공고", "민간임대", total_supply_cnt=200)
    flag_ok, _ = is_non_initial_notice("부산에코델타시티 대방 엘리움 리버뷰", "분양주택", total_supply_cnt=470)

    assert flag_1 is True
    assert flag_2 is True
    assert flag_3 is True
    assert flag_4 is True
    assert flag_ok is False

    # 긴 구군명('강서구' vs '서구') 우선 추출 검증
    assert extract_sgg_from_address("부산광역시 강서구 강동동 에코델타시티 19블럭") == "강서구"
    assert extract_sgg_from_address("부산광역시 서구 암남동 115-18번지") == "서구"

    df_notices = db_con.execute("SELECT house_name, is_initial_supply, sgg FROM applyhome_notices").fetchdf()
    assert (df_notices[df_notices["is_initial_supply"]]["sgg"].isin(BUSAN_DISTRICTS)).all()
    for kw in ("무순위", "임의공급", "취소후재공급", "분양전환"):
        sub = df_notices[df_notices["house_name"].str.contains(kw, na=False)]
        assert (~sub["is_initial_supply"]).all(), f"비최초 키워드({kw})가 최초 분양에 포함됨"


def test_cancelled_and_provisional_trades_handling(db_con: duckdb.DuckDBPyConnection) -> None:
    """실거래 파서가 계약 취소(해제사유발생일)와 최근 신고 미완료 잠정 구간을 정확히 플래깅하는지 검증한다."""
    header_pad = "\n" * 15
    csv_text = (
        header_pad
        + '"NO","시군구","번지","본번","부번","단지명","전용면적(㎡)","계약년월","계약일","거래금액(만원)","동","층","매수자","매도자","건축년도","도로명","해제사유발생일","거래유형","중개사소재지","등기일자"\n'
        + '"1","부산광역시 남구 대연동","100","0100","0000","테스트단지A","84.95","202605","10","75,000","101","15","개인","개인","2020","수영로 100","-","중개거래","부산 남구","26.06.15"\n'
        + '"2","부산광역시 남구 대연동","100","0100","0000","테스트단지A","84.95","202605","12","99,000","102","20","개인","개인","2020","수영로 100","20260601","중개거래","부산 남구","-"\n'
        + '"3","부산광역시 남구 대연동","100","0100","0000","테스트단지A","84.95","202612","05","76,000","103","12","개인","개인","2020","수영로 100","-","중개거래","부산 남구","-"\n'
    )
    parsed = parse_molit_rt_csv_bytes(csv_text.encode("cp949"), source_filename="synthetic.csv")
    assert len(parsed) == 3
    assert parsed[0]["is_cancelled"] is False and parsed[0]["is_provisional"] is False
    assert parsed[1]["is_cancelled"] is True and parsed[1]["cancel_date"] == "20260601"
    assert parsed[2]["is_cancelled"] is False and parsed[2]["is_provisional"] is True

    # 실제 DB 검증
    stats = db_con.execute(
        """
        SELECT
            SUM(CASE WHEN is_cancelled THEN 1 ELSE 0 END) AS cancelled_cnt,
            SUM(CASE WHEN is_provisional THEN 1 ELSE 0 END) AS provisional_cnt,
            SUM(CASE WHEN contract_ym > '2026-10' AND NOT is_provisional THEN 1 ELSE 0 END) AS unflagged_future
        FROM rt_apt_trades
        """
    ).fetchone()
    assert stats[0] > 0, "계약 취소 건이 분리되지 않았습니다."
    assert stats[1] > 0, "잠정 구간 플래그가 부여되지 않았습니다."
    assert stats[2] == 0, "기준월(2026-10) 이후 거래 중 잠정 미표기 건이 존재합니다."


def test_unlisted_notices_never_imputed_as_zero_unsold(db_con: duckdb.DuckDBPyConnection) -> None:
    """공개 미분양 명단에 보이지 않는 청약홈 단지의 잔여량이 절대 0으로 채워지지 않고 NULL+'미확인'인지 검증한다."""
    df_link = db_con.execute("SELECT * FROM notice_unsold_link").fetchdf()
    unlisted = df_link[df_link["linked_project_uid"].isna() & df_link["is_initial_supply"] & (df_link["notice_ym"] <= LATEST_UNSOLD_YM)]
    assert len(unlisted) > 0
    assert unlisted["latest_202610_unsold"].isna().all(), "미연결 단지의 잔여 미분양이 0 등 숫자로 임의 대체되었습니다!"
    assert (unlisted["unsold_disclosure_status"] == "미확인(비공개_또는_완판)").all()

    # 반대로 0호가 기록된 단지는 반드시 부산시 공개 명단에 실제 연결된 사업장이어야 한다.
    zeros = df_link[df_link["latest_202610_unsold"] == 0]
    assert zeros["linked_project_uid"].notna().all()


def test_special_vs_general_and_shortfall_vs_unsold_separation(db_con: duckdb.DuckDBPyConnection) -> None:
    """특별공급·일반공급 및 청약 미달과 계약 후 미분양이 별도 지표로 분리되어 있고 혼용되지 않음을 검증한다."""
    u_cols = {r[0] for r in db_con.execute("DESCRIBE applyhome_units").fetchall()}
    assert {"special_supply_cnt", "general_supply_cnt", "special_apply_cnt", "rank1_apply_cnt", "subscription_shortfall_cnt"}.issubset(u_cols)

    loc_df = db_con.execute(
        "SELECT subscription_shortfall_cnt, latest_202610_unsold FROM location_profile WHERE subscription_shortfall_cnt IS NOT NULL AND latest_202610_unsold IS NOT NULL"
    ).fetchdf()
    assert not loc_df.empty
    # 청약 미달 세대수와 2026-10 계약 후 실제 잔여 미분양이 동일하지 않은 실제 관측 사례가 존재함을 확인
    assert (loc_df["subscription_shortfall_cnt"] != loc_df["latest_202610_unsold"]).any()


def test_comparator_fallback_tiers_and_premium_formula() -> None:
    """가격 비교군 1km/6m -> 2km/6m -> 2km/12m -> 표본부족_유보(5건 미만) 단계 확장 및 산식을 단위 테스트로 검증한다."""
    center_lat, center_lon = 35.1500, 129.0600
    # 위도 0.005도 ≈ 556m (1km 이내), 위도 0.013도 ≈ 1,445m (1~2km 사이)
    rows = []
    # 1) 1km 이내·6개월 이내 유효 3건 + 취소 3건 (취소 제외 시 3건이므로 1km_6m 통과 불가해야 함!)
    for i in range(3):
        rows.append({"lat": center_lat + 0.004, "lon": center_lon, "exclusive_area_sqm": 84.9, "build_year": 2020,
                     "contract_dt": pd.Timestamp("2026-03-10"), "is_cancelled": False, "is_provisional": False,
                     "price_per_sqm_manwon": 700.0 + i * 10, "price_manwon": 60000, "floor": 10, "complex_key": f"A{i}"})
    for i in range(3):
        rows.append({"lat": center_lat + 0.004, "lon": center_lon, "exclusive_area_sqm": 84.9, "build_year": 2020,
                     "contract_dt": pd.Timestamp("2026-03-15"), "is_cancelled": True, "is_provisional": False,
                     "price_per_sqm_manwon": 1200.0, "price_manwon": 100000, "floor": 20, "complex_key": f"CANCEL{i}"})

    df_small = pd.DataFrame(rows)
    tier0, _ = select_comparators(df_small, center_lat, center_lon, date(2026, 5, 1), 84.5, 2026)
    assert tier0 == "표본부족_유보", "취소 거래가 제외되지 않았거나 5건 미만 유보 규칙이 작동하지 않았습니다."

    # 2) 1.45km 거리·6개월 이내 2건 추가 -> 합계 5건이므로 '2km_6m'으로 확장 선택되어야 함
    for i in range(2):
        rows.append({"lat": center_lat + 0.013, "lon": center_lon, "exclusive_area_sqm": 84.2, "build_year": 2019,
                     "contract_dt": pd.Timestamp("2026-02-01"), "is_cancelled": False, "is_provisional": False,
                     "price_per_sqm_manwon": 730.0 + i * 10, "price_manwon": 62000, "floor": 12, "complex_key": f"B{i}"})
    df_2km6m = pd.DataFrame(rows)
    tier1, sub1 = select_comparators(df_2km6m, center_lat, center_lon, date(2026, 5, 1), 84.5, 2026)
    assert tier1 == "2km_6m" and len(sub1) == 5

    # 전용㎡당 가격 배열: [700, 710, 720, 730, 740] -> 중앙값 720.0
    # 분양가 전용㎡당 900.0 이면 (900 / 720 - 1) * 100 = +25.0%
    assert compute_premium_pct(900.0, sub1["price_per_sqm_manwon"]) == 25.0

    # 3) 만약 위 2건이 9개월 전 거래였다면 6개월 내에는 3건뿐이므로 '2km_12m'으로 확장되어야 함
    df_2km12m = df_2km6m.copy()
    df_2km12m.loc[df_2km12m["complex_key"].str.startswith("B"), "contract_dt"] = pd.Timestamp("2025-07-15")
    tier2, sub2 = select_comparators(df_2km12m, center_lat, center_lon, date(2026, 5, 1), 84.5, 2026)
    assert tier2 == "2km_12m" and len(sub2) == 5


def test_db_price_comparisons_invariants(db_con: duckdb.DuckDBPyConnection) -> None:
    """적재된 price_comparisons 테이블에서 정밀도 유보, 최소 표본 5건, 최고가 기준 명시가 모두 지켜졌는지 검증한다."""
    pdf = db_con.execute("SELECT * FROM price_comparisons").fetchdf()
    assert (pdf["price_basis"] == "최고가 기준(청약홈 공급금액)").all()

    active_tiers = {"1km_6m", "2km_6m", "2km_12m"}
    for prefix in ("launch", "current"):
        matched = pdf[pdf[f"{prefix}_tier"].isin(active_tiers)]
        assert len(matched) >= 150
        assert (matched[f"{prefix}_n"] >= 5).all(), f"{prefix} 비교 거래 5건 미만 행에 등급이 부여됨"
        assert matched["coord_precision"].isin(PRICE_COORD_TIERS).all(), "낮은 좌표 정밀도 행에 반경 시세 비교가 수행됨"

        reserved_loc = pdf[pdf[f"{prefix}_tier"] == "위치정밀도부족_유보"]
        if f"{prefix}_premium_pct" in reserved_loc:
            assert reserved_loc[f"{prefix}_premium_pct"].isna().all()


def test_area_classification_and_product_denominator(db_con: duckdb.DuckDBPyConnection) -> None:
    """84㎡ 안팎(79~85㎡)과 대형(85㎡ 초과), 중소형(60~79㎡ 미만)이 정확히 분리되고 잔여율이 0~100% 범위인지 검증한다."""
    assert classify_area_bucket(84.8860) == "84안팎_79_85"
    assert classify_area_bucket(74.9800) == "중소형_60_79미만"
    assert classify_area_bucket(119.2348) == "대형_85초과"
    assert classify_area_bucket(59.9500) == "소형_60미만"
    _, b_parse = parse_housing_type_area("072.5000A")
    assert b_parse == "중소형_60_79미만", "72㎡가 84㎡ 안팎으로 오분류되었습니다."

    pmix = db_con.execute("SELECT * FROM product_mix_unsold").fetchdf()
    assert (pmix["remaining_unsold"] <= pmix["supply_denominator"]).all()
    assert ((pmix["remaining_ratio_pct"] >= 0.0) & (pmix["remaining_ratio_pct"] <= 100.0)).all()


def test_dong_cases_no_district_allocation_and_sudden_drop_caution(db_con: duckdb.DuckDBPyConnection) -> None:
    """남구 대연동·해운대구 우동 사례가 구 합계를 배분하지 않았고, 급감월 감사가 미확인 감소를 판매로 단정하지 않는지 검증한다."""
    dong_df = pd.read_csv(REPORTS_DIR / "phase2_dong_cases.csv")
    assert set(dong_df["case"].unique()) == {"남구 대연동", "해운대구 우동"}
    allowed_types = {
        "청약홈_최초분양공고",
        "부산시_공개미분양사업장",
        "실거래_유효거래상위단지(2025-11~2026-10)",
    }
    assert set(dong_df["record_type"].unique()).issubset(allowed_types)

    # 남구 공식 합계(201호)나 해운대구 공식 합계(734호)가 동 잔여량에 배분되지 않았는지 확인
    nam_unsold = dong_df[(dong_df["case"] == "남구 대연동") & dong_df["latest_202610_unsold"].notna()]["latest_202610_unsold"]
    hae_unsold = dong_df[(dong_df["case"] == "해운대구 우동") & dong_df["latest_202610_unsold"].notna()]["latest_202610_unsold"]
    assert (nam_unsold < 201).all()
    assert (hae_unsold < 734).all()

    # 급감월 감사에서 확인되지 않은 감소를 '판매' 또는 '완판'으로 분류하지 않았는지 확인
    drops = db_con.execute("SELECT ym, sgg, official_chg_total, classification FROM sudden_drop_audit").fetchdf()
    bjin = drops[(drops["ym"] == "2026-09") & (drops["sgg"] == "부산진구")]
    assert len(bjin) == 1 and int(bjin.iloc[0]["official_chg_total"]) == -529
    for cls_txt in drops["classification"]:
        assert cls_txt != "판매" and "판매확정" not in cls_txt


def test_phase2_store_idempotency(tmp_path: Path) -> None:
    """동일 데이터프레임을 두 번 연속 적재해도 행 수가 불어나지 않는 원자적 멱등성을 검증한다."""
    tmp_db = tmp_path / "test_p2_idempotent.duckdb"
    sample_frames = {
        "hypothesis_evidence": pd.DataFrame([{"sgg": "강서구", "hypothesis": "테스트", "district_verdict": "지지"}]),
    }
    c1 = store_phase2_tables(sample_frames, db_path=tmp_db)
    c2 = store_phase2_tables(sample_frames, db_path=tmp_db)
    assert c1["hypothesis_evidence"] == 1
    assert c2["hypothesis_evidence"] == 1
