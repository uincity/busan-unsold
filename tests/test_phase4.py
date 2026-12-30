"""Phase 4(월간 원클릭 갱신·자체 HTML 보고서·로컬 Streamlit 대시보드) 자동화 테스트 스위트.

왜 이 테스트들이 필요한가 (README.md 4단계 지침 검증):
1. 상단 거버넌스(최신 공표월, 정정 내역, 미확인·비공개 범위)가 누락 없이 조립·표출되는지 확인한다.
2. 부산 전체의 전월·전년 증감에서 '최대 기여 지역 증감 + 나머지 15개 구·군 합계 == 시 전체 증감' 항등식을 검증한다.
3. 공개 범위가 달라진 달(상세 시트 형식 변경, 비공개 사업장 수 변동, 잔여>0 표 이탈)에 표시가 남는지 검증한다.
4. 단지 위치가 불명확한 사업장(인접 번지 추정·행정동 중심점 등)이 지도 좌표에서 제외되고 표에는 남는지 검증한다.
5. 자체 HTML 보고서가 외부 CDN 의존성 없이 오프라인에서 자립 동작하며, 민감 조건·반례·CSV/PNG 내보내기를 포함하는지 확인한다.
6. 블로그용 내보내기 PNG가 실제 300 DPI 고해상도(폭 3,000px 이상)로 생성되는지 검증한다.
7. 원본 해시 변경 감지(detect_changed_months) 및 수집 실패 시 마지막 정상 DB 보존 + 실패 시각 표시 폴백을 검증한다.
8. 로컬 Streamlit 앱(streamlit_app.py)의 4개 화면 모두 헤드리스(AppTest) 실행 시 예외 없이 렌더링됨을 확인한다.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import duckdb
from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from src.config import DUCKDB_PATH, PROJECT_ROOT, REPORTS_DIR
from src.phase2_analyzer import PRICE_COORD_TIERS
from src.phase4_data import (
    DASHBOARD_HTML_PATH,
    EXPORTS_DIR,
    PHASE4_TABLES,
    assemble_dashboard_bundle,
)
from src.phase4_map import (
    NONE_MARKER_COLOR,
    NONE_MARKER_RADIUS,
    SELECTED_FOCUS_ZOOM,
    build_folium_complex_map_html,
    compute_map_marker_style,
)
from src.phase4_pipeline import detect_changed_months, execute_refresh_pipeline


@pytest.fixture(scope="module")
def db_con() -> duckdb.DuckDBPyConnection:
    assert DUCKDB_PATH.exists(), f"DuckDB 파일이 존재하지 않습니다: {DUCKDB_PATH}"
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    yield con
    con.close()


def test_phase4_tables_html_and_highres_exports_exist(db_con: duckdb.DuckDBPyConnection) -> None:
    """4단계 DuckDB 테이블 3종(누적 32개), 자체 HTML 대시보드, 300 DPI PNG 4종 및 CSV 6종 존재를 검증한다."""
    tables = {r[0] for r in db_con.execute("SHOW TABLES").fetchall()}
    for tbl in PHASE4_TABLES:
        assert tbl in tables, f"4단계 DuckDB 테이블 누락: {tbl}"
        assert int(db_con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]) > 0

    assert DASHBOARD_HTML_PATH.exists() and DASHBOARD_HTML_PATH.stat().st_size > 30_000
    assert (PROJECT_ROOT / "index.html").exists(), "기존 참고자료용 index.html이 보존되어야 합니다."

    pngs = sorted(EXPORTS_DIR.glob("*.png"))
    csvs = sorted(EXPORTS_DIR.glob("*.csv"))
    assert len(pngs) >= 4, "블로그용 고해상도 PNG 내보내기 파일이 부족합니다."
    assert len(csvs) >= 6, "분석표 CSV 내보내기 파일이 부족합니다."

    for png in pngs:
        with Image.open(png) as im:
            w, h = im.size
            assert w >= 3000 and h >= 1200, f"고해상도(300 DPI급) 픽셀 규격 미달: {png.name} ({w}x{h})"


def test_top_contributor_decomposition_identity() -> None:
    """부산 전체 전월·전년 증감에서 최대 기여 구·군과 나머지 15개 구·군 합계의 합이 시 전체 증감과 정확히 일치하는지 검증한다."""
    bundle = assemble_dashboard_bundle()
    dc = bundle["decomp"]
    assert dc["mom_top_delta"] + dc["mom_rest15_delta"] == dc["mom_city_delta"]
    assert dc["yoy_top_delta"] + dc["yoy_rest15_delta"] == dc["yoy_city_delta"]

    if dc["latest_ym"] == "2026-10":
        assert dc["yoy_city_delta"] == -1415
        assert dc["yoy_top_sgg"] == "부산진구"
        assert dc["yoy_top_delta"] == -2011
        assert dc["yoy_rest15_delta"] == 596


def test_disclosure_scope_changes_flagged(db_con: duckdb.DuckDBPyConnection) -> None:
    """공개 범위가 달라진 달(2024-03 이미지PDF 전환, 2024-11 부분비공개 엑셀 재개 및 구군별 변동)에 표시가 남는지 검증한다."""
    scope_df = db_con.execute("SELECT * FROM phase4_scope_changes").fetchdf()
    assert len(scope_df) >= 10
    city_yms = set(scope_df[scope_df["sgg"] == "부산광역시"]["ym"].tolist())
    assert {"2024-03", "2024-11"}.issubset(city_yms)
    assert (scope_df["scope_change_badge"].str.contains("★")).all()


def test_complex_map_gating_excludes_ambiguous_locations(db_con: duckdb.DuckDBPyConnection) -> None:
    """위치가 불명확한 단지(인접 번지 추정·행정동 중심점 등)가 지도에서 제외되고 표에는 100% 보존되는지 검증한다."""
    cdf = db_con.execute("SELECT * FROM phase4_complex_catalog").fetchdf()
    master_cnt = int(db_con.execute("SELECT COUNT(*) FROM project_master").fetchone()[0])
    assert len(cdf) == master_cnt

    on_map = cdf[cdf["map_eligible"]]
    off_map = cdf[~cdf["map_eligible"]]
    assert len(on_map) > 50 and len(off_map) > 10

    assert on_map["raw_coord_precision"].isin(PRICE_COORD_TIERS).all()
    assert on_map["lat"].notna().all() and on_map["lon"].notna().all()

    # 지도 제외 단지는 lat/lon이 비워져 지도에 절대 찍히지 않으면서 표에는 남아 있어야 함
    assert (~off_map["raw_coord_precision"].isin(PRICE_COORD_TIERS)).all()
    assert off_map["lat"].isna().all() and off_map["lon"].isna().all()
    assert (off_map["map_status"].str.contains("지도제외_표만수록")).all()


def test_standalone_html_offline_and_required_sections() -> None:
    """자체 HTML 대시보드가 외부 스크립트·스타일 의존성 없이 오프라인 동작하며 필수 거버넌스·반례·내보내기를 포함하는지 검증한다."""
    html_text = DASHBOARD_HTML_PATH.read_text(encoding="utf-8")
    assert not re.search(r'<script[^>]+src=["\']https?://', html_text, flags=re.I), "외부 CDN 스크립트가 포함되어 오프라인 자립성이 깨졌습니다."
    assert not re.search(r'<link[^>]+href=["\']https?://', html_text, flags=re.I), "외부 CDN 스타일시트가 포함되어 있습니다."

    for must_have in (
        "최신 공표월",
        "정정 공표",
        "미확인·비공개",
        "외 15개 구·군 합계",
        "공개 범위가 달라진 달",
        "지도 제외",
        "[구분 A] 다음 분양",
        "[구분 B] 기존 아파트",
        "민감하게 달라지는 조건",
        "반드시 함께 봐야 할 반례",
        "exportSvgToPng",
        "downloadCsv",
    ):
        assert must_have in html_text, f"HTML 보고서 필수 요소 누락: {must_have}"


def test_delta_hash_detection_and_failure_fallback(tmp_path: Path) -> None:
    """원본 해시 변경 월 감지 규칙과 수집 실패 시 마지막 정상 DB 보존 + 갱신 실패 시각 표시 폴백을 검증한다."""
    before = {"2026-08": {"a.xlsx": "h1"}, "2026-09": {"b.xlsx": "h2"}, "2026-10": {"c.xlsx": "h3"}}
    same = {"2026-08": {"a.xlsx": "h1"}, "2026-09": {"b.xlsx": "h2"}, "2026-10": {"c.xlsx": "h3"}}
    modified = {"2026-08": {"a.xlsx": "h1_rev"}, "2026-09": {"b.xlsx": "h2"}, "2026-10": {"c.xlsx": "h3"}, "2026-11": {"d.xlsx": "h4"}}

    assert detect_changed_months(before, same) == []
    assert detect_changed_months(before, modified) == ["2026-08", "2026-11"]

    # 수집 실패 시뮬레이션: 임시 복사본 DB에서 checker_fn이 네트워크 예외를 던질 때
    tmp_db = tmp_path / "fallback_test.duckdb"
    shutil.copy2(DUCKDB_PATH, tmp_db)
    tmp_state = tmp_path / "refresh_state_fail.json"
    tmp_html = tmp_path / "dashboard_fail.html"

    def failing_checker(_db: Path) -> dict[str, object]:
        raise ConnectionError("부산시 게시판 연결 시간 초과 시뮬레이션")

    res = execute_refresh_pipeline(
        offline=False,
        force_recompute=False,
        run_tests=False,
        db_path=tmp_db,
        state_path=tmp_state,
        html_out_path=tmp_html,
        checker_fn=failing_checker,
    )
    st_obj = res["refresh_state"]
    assert st_obj["status"] == "refresh_failed_using_last_good"
    assert st_obj["last_failure_at"] is not None
    assert st_obj["last_success_at"] is not None
    assert "ConnectionError" in st_obj["last_failure_reason"]

    # 임시 DB의 기존 공식 미분양 수치(2026-10 = 6,625호)가 전혀 훼손되지 않았고 HTML 상단에 실패 시각과 마지막 정상 시각이 표시되는지 검증
    con = duckdb.connect(str(tmp_db), read_only=True)
    try:
        tot = int(con.execute("SELECT total_unsold FROM district_monthly WHERE ym='2026-10' AND is_city_total").fetchone()[0])
    finally:
        con.close()
    assert tot == 6625

    fail_html = tmp_html.read_text(encoding="utf-8")
    assert "갱신 실패 경보 (마지막 정상 결과 유지 중)" in fail_html
    assert st_obj["last_failure_at"] in fail_html
    assert st_obj["last_success_at"] in fail_html


def test_map_marker_sizing_popup_and_table_check_focus(db_con: duckdb.DuckDBPyConnection) -> None:
    """잔여량 비례 마커 크기, None 회색 최소 마커, 클릭 시 단지표기명 팝업, 표 체크 시 해당 아파트 좌표 이동(zoom=16)을 검증한다."""
    st_none = compute_map_marker_style(None)
    st_zero = compute_map_marker_style(0)
    st_small = compute_map_marker_style(5)
    st_mid = compute_map_marker_style(40)
    st_large = compute_map_marker_style(107)

    # 1) None은 회색(#94A3B8)이며 전체 마커 중 엄격히 가장 작은 반지름이어야 함
    assert st_none["fill_color"] == NONE_MARKER_COLOR
    assert st_none["radius"] == NONE_MARKER_RADIUS
    assert st_none["radius"] < st_zero["radius"] < st_small["radius"] < st_mid["radius"] < st_large["radius"]

    # 2) 실제 지도 HTML에서 단지 표기명 팝업과 체크된 단지(selected_uid) 위치 이동·자동 팝업 오픈 검증
    map_df = db_con.execute(
        "SELECT * FROM phase4_complex_catalog WHERE map_eligible ORDER BY COALESCE(current_latest_ym_unsold, -1) DESC LIMIT 12"
    ).fetchdf()
    target = map_df.iloc[0]
    uid = str(target["project_uid"])
    cname = str(target["canonical_name"])
    t_lat = f"{float(target['lat']):.4f}"
    t_lon = f"{float(target['lon']):.4f}"

    html_default = build_folium_complex_map_html(map_df, selected_uid=None)
    assert cname in html_default
    assert NONE_MARKER_COLOR.lower() in build_folium_complex_map_html(
        db_con.execute("SELECT * FROM phase4_complex_catalog WHERE map_eligible").fetchdf()
    ).lower()

    html_focused = build_folium_complex_map_html(map_df, selected_uid=uid)
    assert t_lat in html_focused and t_lon in html_focused
    assert f'"zoom": {SELECTED_FOCUS_ZOOM}' in html_focused
    assert ".openPopup()" in html_focused

    # 자체 HTML 보고서에도 우측 표 체크 연동(toggleTableCheck) 및 마커 클릭 단지명 팝업(onMapMarkerClick)이 반영되었는지 확인
    standalone_html = DASHBOARD_HTML_PATH.read_text(encoding="utf-8")
    assert "toggleTableCheck" in standalone_html
    assert "onMapMarkerClick" in standalone_html
    assert "잔여 None(회색 최소)" in standalone_html


def test_streamlit_app_renders_all_views_headless() -> None:
    """Streamlit 1.59 AppTest로 streamlit_app.py의 4개 뷰가 모두 예외 없이 렌더링되는지 검증한다."""
    at = AppTest.from_file(str(PROJECT_ROOT / "streamlit_app.py"), default_timeout=30)
    at.run()
    assert not at.exception, f"Streamlit 초기 렌더링 예외 발생: {at.exception}"

    for target_view in (
        "2. 16개 구·군 비교·공개범위",
        "3. 공개 단지·위치 지도",
        "4. 가격 분석 (다음 분양 vs 기존 매매)",
        "1. 부산 전체 추이·기여도",
    ):
        at.segmented_control(key="main_view_selector").set_value(target_view)
        at.run()
        assert not at.exception, f"Streamlit 뷰 전환({target_view}) 중 예외 발생: {at.exception}"


def test_spatial_legal_dong_and_jibun_coordinate_integrity(db_con: duckdb.DuckDBPyConnection) -> None:
    """전체 지도 표출 단지·청약홈 공고·실거래 단지의 좌표가 실제 (구·군, 법정동, 지번)과 일치하는지 전수 검증한다."""
    import json
    from src.phase2_matcher import haversine_m, load_legal_emds_by_sgg, normalize_to_legal_emd, verify_coord_in_sgg_emd

    markers_data = json.loads((PROJECT_ROOT / "data/raw/geo/molit_busan_apt_markers.json").read_text(encoding="utf-8"))
    markers = markers_data["markers"]
    assert len(markers) >= 4000

    # 1) 기장군(26710) 법정리 코드를 포함한 전 마커에 구·군(sgg)과 법정동/읍/면(emd)이 100% 채워져 있어야 함
    missing_meta = [m for m in markers if not m.get("sgg") or not m.get("emd")]
    assert not missing_meta, f"sgg/emd가 누락된 국토부 단지 마커가 존재합니다: {len(missing_meta)}건"
    assert sum(1 for m in markers if m["sgg"] == "기장군") >= 180

    legal_emds = load_legal_emds_by_sgg()
    markers_by_sgg: dict[str, list[dict]] = {}
    markers_by_sgg_emd: dict[tuple[str, str], list[dict]] = {}
    marker_lot_keys: set[tuple[str, str, str, str]] = set()
    for mk in markers:
        m_sgg = str(mk["sgg"])
        m_emd = normalize_to_legal_emd(m_sgg, str(mk["emd"]), legal_emds)
        markers_by_sgg.setdefault(m_sgg, []).append(mk)
        markers_by_sgg_emd.setdefault((m_sgg, m_emd), []).append(mk)
        marker_lot_keys.add((m_sgg, m_emd, str(mk["bonbun"]), str(mk["bubun"])))

    # 2) 사용자 제보 단지: 동구 범일동 830-90번지 'e편한세상 범일 국제금융시티' 정확 위치 및 오매칭(남구 문현동 한양) 배제 검증
    beomil_cat = db_con.execute(
        "SELECT sgg, emd, address_detail, canonical_name, lat, lon, raw_coord_precision, map_eligible "
        "FROM phase4_complex_catalog WHERE sgg='동구' AND canonical_name LIKE '%국제금융시티%'"
    ).fetchdf()
    assert len(beomil_cat) == 1
    bc = beomil_cat.iloc[0]
    assert bool(bc["map_eligible"]) is True
    assert bc["emd"] == "범일동"
    assert "830-90" in bc["address_detail"]
    # 실제 동구 범일동 830-90번지 좌표(35.140062, 129.064237) 반경 80m 이내여야 하며, 과거 오매칭점(남구 문현동 41-0: 35.144237, 129.072723)과 500m 이상 분리되어야 함
    assert haversine_m(float(bc["lat"]), float(bc["lon"]), 35.140062, 129.064237) < 80.0
    assert haversine_m(float(bc["lat"]), float(bc["lon"]), 35.144237, 129.072723) > 500.0

    # 청약홈 공고(2024000240: 원문 '동구 범일2동 830-90번지 일원') 역시 법정동 '범일동'으로 정규화되어 동일 필지 좌표를 가져야 함
    beomil_not = db_con.execute(
        "SELECT sgg, emd, bonbun, bubun, lat, lon, coord_precision FROM applyhome_notices WHERE pblanc_no='2024000240'"
    ).fetchdf()
    assert len(beomil_not) == 1
    bn = beomil_not.iloc[0]
    assert bn["emd"] == "범일동" and bn["bonbun"] == "830" and bn["bubun"] == "90"
    assert haversine_m(float(bn["lat"]), float(bn["lon"]), 35.140062, 129.064237) < 80.0

    # 3) 지도 표출 대상(map_eligible=True) 전 사업장이 선언된 (구·군, 법정동) 공간 범위 검증을 100% 통과해야 함
    on_map = db_con.execute("SELECT * FROM phase4_complex_catalog WHERE map_eligible").fetchdf()
    assert len(on_map) >= 100
    for _, row in on_map.iterrows():
        r_emd = normalize_to_legal_emd(str(row["sgg"]), str(row["emd"]), legal_emds)
        assert verify_coord_in_sgg_emd(
            float(row["lat"]),
            float(row["lon"]),
            str(row["sgg"]),
            r_emd,
            markers,
            markers_by_sgg,
            markers_by_sgg_emd,
        ), f"지도 단지 공간 범위 이탈 감지: {row['sgg']} {row['emd']} {row['canonical_name']}"

    # 4) 청약홈 공고 중 PRICE_COORD_TIERS 전 건 역시 선언된 (구·군, 법정동) 공간 범위 검증을 100% 통과해야 함
    p_notices = db_con.execute("SELECT * FROM applyhome_notices").fetchdf()
    p_notices = p_notices[p_notices["coord_precision"].isin(PRICE_COORD_TIERS)]
    assert len(p_notices) >= 100
    for _, row in p_notices.iterrows():
        r_emd = normalize_to_legal_emd(str(row["sgg"]), str(row["emd"]), legal_emds)
        assert verify_coord_in_sgg_emd(
            float(row["lat"]),
            float(row["lon"]),
            str(row["sgg"]),
            r_emd,
            markers,
            markers_by_sgg,
            markers_by_sgg_emd,
        ), f"청약홈 공고 공간 범위 이탈 감지: {row['pblanc_no']} {row['sgg']} {row['emd']} {row['house_name']}"

    # 5) 실거래 단지(complex_coordinates) 중 지번이 있는 molit_marker_exact 전 건은 지번(본번-부번)이 공식 마커와 100% 일치해야 함
    cc_exact = db_con.execute(
        "SELECT sgg, emd, bonbun, bubun, complex_name FROM complex_coordinates WHERE coord_precision='molit_marker_exact'"
    ).fetchdf()
    assert len(cc_exact) >= 3900
    for _, row in cc_exact.iterrows():
        clean_bon = str(row["bonbun"]).replace("산", "").strip().lstrip("0") or "0"
        clean_bub = str(row["bubun"]).strip().lstrip("0") or "0"
        if clean_bon != "0":
            r_emd = normalize_to_legal_emd(str(row["sgg"]), str(row["emd"]), legal_emds)
            assert (str(row["sgg"]), r_emd, clean_bon, clean_bub) in marker_lot_keys, (
                f"실거래 단지 지번 불일치 이름 오매칭 감지: {row['sgg']} {row['emd']} {row['bonbun']}-{row['bubun']} {row['complex_name']}"
            )
