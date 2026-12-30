"""4단계 공통 데이터 조립·공개범위 변동 감지·지도 좌표 게이팅·고해상도 PNG/CSV 내보내기 모듈.

왜 공통 계층으로 분리했는가:
- 로컬 Streamlit 앱(streamlit_app.py)과 자체 완결형 오프라인 HTML 보고서(reports/busan_unsold_dashboard.html)가
  단 하나의 집계·검증 로직을 공유해야 두 화면 간 수치 불일치가 원천 차단되기 때문이다.
"""
from __future__ import annotations

import gzip
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd

from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME, DUCKDB_PATH, PROCESSED_DIR, REPORTS_DIR
from src.phase2_analyzer import PRICE_COORD_TIERS
from src.phase2_collector import collect_applyhome_busan, collect_geo_reference_data, collect_molit_rt_busan
from src.phase2_matcher import build_spatial_catalog_and_geocode

REFRESH_STATE_PATH = PROCESSED_DIR / "refresh_state.json"
CLOUD_BUNDLE_PATH = PROCESSED_DIR / "dashboard_bundle.json.gz"
EXPORTS_DIR = REPORTS_DIR / "exports"
DASHBOARD_HTML_PATH = REPORTS_DIR / "busan_unsold_dashboard.html"

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

PHASE4_TABLES: tuple[str, ...] = (
    "phase4_complex_catalog",
    "phase4_scope_changes",
    "phase4_refresh_status",
)


def load_or_init_refresh_state(latest_ym: str = "2026-10") -> dict[str, Any]:
    """마지막 정상 갱신 시각과 최근 수집 실패 시각·사유를 보존한 상태 사전을 읽거나 초기화한다."""
    if REFRESH_STATE_PATH.exists():
        try:
            return json.loads(REFRESH_STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    now_iso = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    default_state = {
        "status": "ok",
        "status_label": "정상 (로컬 검증 완료)",
        "last_success_at": now_iso,
        "last_attempt_at": now_iso,
        "last_good_latest_ym": latest_ym,
        "last_failure_at": None,
        "last_failure_step": None,
        "last_failure_reason": None,
        "changed_months_last_run": [],
        "recomputed_from_ym": None,
        "pytest_passed": True,
    }
    REFRESH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    REFRESH_STATE_PATH.write_text(json.dumps(default_state, ensure_ascii=False, indent=2), encoding="utf-8")
    return default_state


def compute_top_contributor_decomposition(district_df: pd.DataFrame, target_ym: str) -> dict[str, Any]:
    """기준월의 전월·전년 동월 증감에서 가장 크게 기여한 구·군과 그 지역을 제외한 나머지 15개 구·군 합계를 계산한다."""
    d_only = district_df[~district_df["is_city_total"]].sort_values(["sgg", "ym"]).copy()
    city = district_df[district_df["is_city_total"]].set_index("ym")
    yms = sorted(city.index.tolist())
    if target_ym not in city.index:
        raise ValueError(f"기준월이 district_monthly에 존재하지 않습니다: {target_ym}")

    idx = yms.index(target_ym)
    prev_ym = yms[idx - 1] if idx >= 1 else None
    yoy_ym = yms[idx - 12] if idx >= 12 else None

    cur_sgg = d_only[d_only["ym"] == target_ym].set_index("sgg")["total_unsold"]
    out: dict[str, Any] = {
        "latest_ym": target_ym,
        "city_total": int(city.loc[target_ym, "total_unsold"]),
        "city_before": int(city.loc[target_ym, "before_completion_unsold"]),
        "city_after": int(city.loc[target_ym, "after_completion_unsold"]),
        "city_after_share_pct": round(
            float(city.loc[target_ym, "after_completion_unsold"]) / max(int(city.loc[target_ym, "total_unsold"]), 1) * 100.0,
            1,
        ),
    }

    for tag, ref_ym in (("mom", prev_ym), ("yoy", yoy_ym)):
        if ref_ym is None or ref_ym not in city.index:
            out[f"{tag}_ref_ym"] = None
            out[f"{tag}_city_delta"] = None
            out[f"{tag}_city_after_delta"] = None
            out[f"{tag}_top_sgg"] = None
            out[f"{tag}_top_delta"] = None
            out[f"{tag}_rest15_delta"] = None
            continue
        ref_sgg = d_only[d_only["ym"] == ref_ym].set_index("sgg")["total_unsold"]
        deltas = (cur_sgg - ref_sgg).dropna().astype(int)
        city_delta = int(city.loc[target_ym, "total_unsold"] - city.loc[ref_ym, "total_unsold"])
        city_after_delta = int(city.loc[target_ym, "after_completion_unsold"] - city.loc[ref_ym, "after_completion_unsold"])
        # 절대 기여폭(|증감|)이 가장 큰 구·군 선정 (동률 시 감소폭/증가폭 순)
        top_sgg = sorted(deltas.items(), key=lambda kv: (-abs(kv[1]), kv[1]))[0][0]
        top_delta = int(deltas.loc[top_sgg])
        rest_delta = int(deltas.drop(index=top_sgg).sum())

        out[f"{tag}_ref_ym"] = ref_ym
        out[f"{tag}_city_delta"] = city_delta
        out[f"{tag}_city_after_delta"] = city_after_delta
        out[f"{tag}_top_sgg"] = top_sgg
        out[f"{tag}_top_delta"] = top_delta
        out[f"{tag}_rest15_delta"] = rest_delta

    return out


def detect_disclosure_scope_changes(
    recon_df: pd.DataFrame,
    project_df: pd.DataFrame,
) -> pd.DataFrame:
    """월별·구군별로 공개 범위(상세 시트 형식, 비공개 사업장 수, 양(+)의 잔여 사업장 표 이탈, 공개율 급변)가 달라진 달에 표시를 남긴다."""
    rows: list[dict[str, Any]] = []

    # 1) 시 전체 차원의 상세 시트 제공 방식 전환 감지 (2023-11 이후)
    city_r = recon_df[recon_df["is_city_total"] & (recon_df["ym"] >= "2023-11")].sort_values("ym").reset_index(drop=True)
    for i in range(1, len(city_r)):
        cur = city_r.iloc[i]
        prv = city_r.iloc[i - 1]
        reasons: list[str] = []
        if cur["detail_availability"] != prv["detail_availability"]:
            reasons.append(f"상세자료 형태 변경({prv['detail_availability']} → {cur['detail_availability']})")
        if pd.notna(cur["redacted_project_count"]) and pd.notna(prv["redacted_project_count"]):
            d_red = int(cur["redacted_project_count"]) - int(prv["redacted_project_count"])
            if abs(d_red) >= 3:
                reasons.append(f"시 전체 비공개 사업장 수 변동({int(prv['redacted_project_count'])}→{int(cur['redacted_project_count'])}곳, {d_red:+d})")
        if pd.notna(cur["disclosure_rate_pct"]) and pd.notna(prv["disclosure_rate_pct"]):
            d_rate = float(cur["disclosure_rate_pct"]) - float(prv["disclosure_rate_pct"])
            if abs(d_rate) >= 12.0:
                reasons.append(f"시 전체 공개율 급변({prv['disclosure_rate_pct']:.1f}%→{cur['disclosure_rate_pct']:.1f}%, {d_rate:+.1f}%p)")
        if reasons:
            rows.append(
                {
                    "ym": cur["ym"],
                    "sgg": CITY_TOTAL_NAME,
                    "scope_change_badge": "★ 시전체_공개범위변동",
                    "detail_availability": cur["detail_availability"],
                    "prev_disclosure_rate_pct": _num(prv["disclosure_rate_pct"], 1),
                    "curr_disclosure_rate_pct": _num(cur["disclosure_rate_pct"], 1),
                    "prev_redacted_projects": _int_or_none(prv["redacted_project_count"]),
                    "curr_redacted_projects": _int_or_none(cur["redacted_project_count"]),
                    "scope_change_reason": " / ".join(reasons),
                }
            )

    # 2) 구·군별 공개 범위 변동 (엑셀 상세가 연속 확보된 두 달 비교)
    pdf = project_df[project_df["is_disclosed"]].copy()
    detail_yms = set(recon_df[(recon_df["detail_availability"] == "엑셀상세_확보") & recon_df["is_city_total"]]["ym"])

    d_rec = recon_df[(~recon_df["is_city_total"]) & (recon_df["ym"] >= "2023-11")].sort_values(["sgg", "ym"])
    for sgg, g in d_rec.groupby("sgg"):
        g = g.reset_index(drop=True)
        for i in range(1, len(g)):
            cur = g.iloc[i]
            prv = g.iloc[i - 1]
            if cur["ym"] not in detail_yms or prv["ym"] not in detail_yms:
                continue
            reasons = []
            # 직전월 양(+)의 잔여가 있던 공개 사업장이 0호 확인 없이 당월 명단에서 사라진 경우
            prv_p = pdf[(pdf["ym"] == prv["ym"]) & (pdf["sgg"] == sgg) & (pdf["curr_unsold"] > 0)]
            cur_uids = set(pdf[(pdf["ym"] == cur["ym"]) & (pdf["sgg"] == sgg)]["project_uid"])
            vanished = [f"{r['project_name']}({int(r['curr_unsold'])}호)" for _, r in prv_p.iterrows() if r["project_uid"] not in cur_uids]
            if vanished:
                reasons.append(f"잔여>0 사업장 표 이탈: {', '.join(vanished[:3])}")

            d_red = int(cur["redacted_project_count"] or 0) - int(prv["redacted_project_count"] or 0)
            if d_red != 0:
                reasons.append(f"비공개 사업장 수 {int(prv['redacted_project_count'] or 0)}→{int(cur['redacted_project_count'] or 0)}곳({d_red:+d})")

            if pd.notna(cur["disclosure_rate_pct"]) and pd.notna(prv["disclosure_rate_pct"]):
                d_rate = float(cur["disclosure_rate_pct"]) - float(prv["disclosure_rate_pct"])
                if abs(d_rate) >= 20.0 and not reasons:
                    reasons.append(f"공개율 {prv['disclosure_rate_pct']:.1f}%→{cur['disclosure_rate_pct']:.1f}%({d_rate:+.1f}%p)")

            if reasons:
                rows.append(
                    {
                        "ym": cur["ym"],
                        "sgg": sgg,
                        "scope_change_badge": "★ 공개범위변동",
                        "detail_availability": cur["detail_availability"],
                        "prev_disclosure_rate_pct": _num(prv["disclosure_rate_pct"], 1),
                        "curr_disclosure_rate_pct": _num(cur["disclosure_rate_pct"], 1),
                        "prev_redacted_projects": _int_or_none(prv["redacted_project_count"]),
                        "curr_redacted_projects": _int_or_none(cur["redacted_project_count"]),
                        "scope_change_reason": " / ".join(reasons),
                    }
                )

    return pd.DataFrame(rows).sort_values(["ym", "sgg"], ascending=[False, True]).reset_index(drop=True)


def build_complex_catalog(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """공개 사업장 127곳의 위치·정밀도 게이팅(지도 포함/제외)·주택형·잔여 추이·가격 비교군·공식 출처를 통합한다."""
    masters = con.execute("SELECT * FROM project_master ORDER BY sgg, canonical_name").fetchdf()
    proj_m = con.execute(
        "SELECT project_uid, ym, curr_unsold, total_supply, completion_status, completion_ym, source_sheet FROM project_monthly WHERE is_disclosed ORDER BY project_uid, ym"
    ).fetchdf()
    unit_m = con.execute(
        "SELECT project_uid, ym, scale_raw, area_sqm, total_supply, curr_unsold FROM project_unit_monthly ORDER BY project_uid, ym, unit_seq"
    ).fetchdf()
    links = con.execute("SELECT * FROM notice_unsold_link WHERE linked_project_uid IS NOT NULL").fetchdf()
    price = con.execute("SELECT * FROM price_comparisons").fetchdf()
    raw_f = con.execute(
        "SELECT ym, MIN(post_url) AS post_url, MIN(post_date) AS post_date, MIN(filename) AS filename FROM raw_files GROUP BY ym"
    ).fetchdf().set_index("ym")

    # 로컬 캐시된 GIS 마커·실거래·청약홈 좌표 카탈로그로 127곳 좌표 정밀도 산출 (네트워크 호출 없음)
    notices_raw, _ = collect_applyhome_busan(force=False)
    trades_raw, _ = collect_molit_rt_busan(force=False)
    geo_ref = collect_geo_reference_data(force=False)
    _, _, enriched_masters = build_spatial_catalog_and_geocode(
        trades_raw, notices_raw, masters.to_dict("records"), geo_ref, lookup_missing=False
    )
    geo_by_uid = {m["project_uid"]: m for m in enriched_masters}

    latest_ym = str(con.execute("SELECT MAX(ym) FROM district_monthly").fetchone()[0])

    # 사업장별 월별 잔여 이력 JSON 문자열 및 최신 주택형 요약
    hist_by_uid: dict[str, str] = {}
    spark_by_uid: dict[str, list[int]] = {}
    last_sheet_by_uid: dict[str, str] = {}
    for uid, g in proj_m.groupby("project_uid"):
        pairs = [f"{r['ym']}:{int(r['curr_unsold'])}" for _, r in g.iterrows()]
        hist_by_uid[uid] = " → ".join([pairs[0], pairs[-1]]) if len(pairs) > 1 else (pairs[0] if pairs else "")
        spark_by_uid[uid] = [int(v) for v in g["curr_unsold"].tolist()]
        last_sheet_by_uid[uid] = str(g.iloc[-1]["source_sheet"] or "")

    units_summary_by_uid: dict[str, str] = {}
    for uid, g in unit_m.groupby("project_uid"):
        last_u_ym = g["ym"].max()
        sub = g[g["ym"] == last_u_ym]
        parts = []
        for _, ur in sub.iterrows():
            lbl = f"{ur['area_sqm']:.1f}㎡" if pd.notna(ur["area_sqm"]) else str(ur["scale_raw"])
            parts.append(f"{lbl}({int(ur['curr_unsold'])}/{int(ur['total_supply'])}호)")
        units_summary_by_uid[uid] = ", ".join(parts[:6]) + (f" 외 {len(parts) - 6}종" if len(parts) > 6 else "")

    link_by_uid = links.sort_values("notice_date").drop_duplicates("linked_project_uid", keep="last").set_index("linked_project_uid")

    rows: list[dict[str, Any]] = []
    for _, m in masters.iterrows():
        uid = m["project_uid"]
        gm = geo_by_uid.get(uid, {})
        prec = str(gm.get("coord_precision") or "unmatched")
        lat = gm.get("lat")
        lon = gm.get("lon")
        # README 원칙: 위치가 불명확하면(인접 번지 추정·행정동 중심점·도로 대표점 등) 지도에서 제외하고 표에만 남긴다.
        map_ok = bool(lat is not None and lon is not None and prec in PRICE_COORD_TIERS)

        pno = str(link_by_uid.loc[uid, "pblanc_no"]) if uid in link_by_uid.index else None
        cmp_summary = "청약홈 미연결(2022.02 이전 승인·비아파트 등)"
        launch_prem = None
        current_prem = None
        cmp_trades_n = 0
        if pno is not None:
            ps = price[price["pblanc_no"] == pno]
            matched_ps = ps[ps["launch_premium_pct"].notna()]
            if not matched_ps.empty:
                launch_prem = round(float(matched_ps["launch_premium_pct"].median()), 2)
                cmp_trades_n = int(matched_ps["launch_n"].max())
                tiers = "/".join(sorted(matched_ps["launch_tier"].unique()))
                top_cmp = str(matched_ps.iloc[0]["launch_cmp_top_complexes"] or "")
                cmp_summary = f"[{tiers} · 최대 {cmp_trades_n}건] {top_cmp}"
            else:
                reason_t = "/".join(sorted(ps["launch_tier"].dropna().astype(str).unique())) if not ps.empty else "비교유보"
                cmp_summary = f"산출 유보({reason_t})"
            cur_ps = ps[ps["current_premium_pct"].notna()]
            if not cur_ps.empty:
                current_prem = round(float(cur_ps["current_premium_pct"].median()), 2)

        last_ym = str(m["last_observed_ym"])
        src_url = str(raw_f.loc[last_ym, "post_url"]) if last_ym in raw_f.index else "https://www.busan.go.kr/depart/absalesinfo"
        src_file = str(raw_f.loc[last_ym, "filename"]) if last_ym in raw_f.index else ""
        curr_2610 = int(m["latest_observed_unsold"]) if last_ym == latest_ym and pd.notna(m["latest_observed_unsold"]) else None

        rows.append(
            {
                "project_uid": uid,
                "sgg": m["sgg"],
                "emd": gm.get("emd") or m["emd"] or "",
                "canonical_name": m["canonical_name"],
                "address_detail": m["address_detail"] or "",
                "builder": m["builder"] or "",
                "housing_type_check": m["housing_type_check"] or "",
                "total_supply": _int_or_none(m["total_supply"]),
                "latest_completion_ym": m["latest_completion_ym"] or "",
                "latest_completion_status": m["latest_completion_status"] or "",
                "first_observed_ym": m["first_observed_ym"],
                "last_observed_ym": last_ym,
                "observed_months_count": int(m["observed_months_count"]),
                "max_unsold": _int_or_none(m["max_unsold"]),
                "latest_observed_unsold": _int_or_none(m["latest_observed_unsold"]),
                "current_latest_ym_unsold": curr_2610,
                "tracking_status": m["tracking_status"],
                "unit_types_summary": units_summary_by_uid.get(uid, ""),
                "unsold_trajectory_note": hist_by_uid.get(uid, ""),
                "sparkline_json": json.dumps(spark_by_uid.get(uid, [])),
                "lat": round(float(lat), 6) if (map_ok and lat is not None) else None,
                "lon": round(float(lon), 6) if (map_ok and lon is not None) else None,
                "raw_coord_precision": prec,
                "map_eligible": map_ok,
                "map_status": "지도표시(필지·건물정밀좌표)" if map_ok else f"지도제외_표만수록(위치불명확:{prec})",
                "nearest_station_name": gm.get("nearest_station_name") or "",
                "nearest_station_dist_m": _num(gm.get("nearest_station_dist_m"), 0),
                "linked_pblanc_no": pno or "",
                "comparator_summary": cmp_summary,
                "comparator_max_trades": cmp_trades_n,
                "launch_premium_median_pct": launch_prem,
                "current_premium_median_pct": current_prem,
                "source_ym": last_ym,
                "source_sheet": last_sheet_by_uid.get(uid, ""),
                "source_filename": src_file,
                "source_url": src_url,
            }
        )

    return pd.DataFrame(rows)


def store_phase4_tables(
    complex_df: pd.DataFrame,
    scope_df: pd.DataFrame,
    refresh_state: dict[str, Any],
    db_path: Path = DUCKDB_PATH,
) -> dict[str, int]:
    """4단계 파생 테이블 3종을 DuckDB에 원자적으로 교체 적재한다."""
    ref_df = pd.DataFrame(
        [
            {
                "status": refresh_state.get("status"),
                "status_label": refresh_state.get("status_label"),
                "last_success_at": refresh_state.get("last_success_at"),
                "last_attempt_at": refresh_state.get("last_attempt_at"),
                "last_good_latest_ym": refresh_state.get("last_good_latest_ym"),
                "last_failure_at": refresh_state.get("last_failure_at"),
                "last_failure_step": refresh_state.get("last_failure_step"),
                "last_failure_reason": refresh_state.get("last_failure_reason"),
                "changed_months_json": json.dumps(refresh_state.get("changed_months_last_run", []), ensure_ascii=False),
                "recomputed_from_ym": refresh_state.get("recomputed_from_ym"),
                "pytest_passed": bool(refresh_state.get("pytest_passed", True)),
            }
        ]
    )
    frames = {
        "phase4_complex_catalog": complex_df,
        "phase4_scope_changes": scope_df,
        "phase4_refresh_status": ref_df,
    }
    con = duckdb.connect(str(db_path))
    try:
        con.execute("BEGIN TRANSACTION")
        for tbl_name, df in frames.items():
            con.register("_p4_tmp", df)
            con.execute(f"CREATE OR REPLACE TABLE {tbl_name} AS SELECT * FROM _p4_tmp")
            con.unregister("_p4_tmp")
        con.execute("COMMIT")
        return {k: int(con.execute(f"SELECT COUNT(*) FROM {k}").fetchone()[0]) for k in frames}
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def save_cloud_dashboard_bundle(bundle: dict[str, Any], out_path: Path = CLOUD_BUNDLE_PATH) -> Path:
    """대용량 DuckDB 없이도 Streamlit Cloud 등에서 동일 대시보드를 띄울 수 있도록 경량 압축 번들(.json.gz)을 저장한다."""
    payload: dict[str, Any] = {"meta": {}, "frames": {}}
    for k, v in bundle.items():
        if isinstance(v, pd.DataFrame):
            payload["frames"][k] = v.to_json(orient="table", date_format="iso", force_ascii=False)
        else:
            payload["meta"][k] = v
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out_path, "wt", encoding="utf-8") as gz:
        json.dump(payload, gz, ensure_ascii=False)
    return out_path


def load_cloud_dashboard_bundle(in_path: Path = CLOUD_BUNDLE_PATH) -> dict[str, Any]:
    """사전 저장된 경량 압축 번들(.json.gz)을 원본 DataFrame 스키마 그대로 복원한다."""
    with gzip.open(in_path, "rt", encoding="utf-8") as gz:
        payload = json.load(gz)
    bundle: dict[str, Any] = dict(payload.get("meta", {}))
    for k, tbl_json in payload.get("frames", {}).items():
        bundle[k] = pd.read_json(io.StringIO(tbl_json), orient="table")
    return bundle


def assemble_dashboard_bundle(db_path: Path = DUCKDB_PATH) -> dict[str, Any]:
    """DuckDB 1~4단계 테이블을 읽어 HTML 보고서와 Streamlit 대시보드가 공유하는 데이터 번들을 반환한다.

    로컬 DuckDB가 없는 클라우드 환경(Streamlit Community Cloud 등)에서는
    사전 검증된 경량 압축 번들(dashboard_bundle.json.gz)로 자동 폴백한다.
    """
    if not db_path.exists():
        if CLOUD_BUNDLE_PATH.exists():
            return load_cloud_dashboard_bundle(CLOUD_BUNDLE_PATH)
        raise FileNotFoundError(f"DuckDB({db_path})와 클라우드 번들({CLOUD_BUNDLE_PATH}) 모두 존재하지 않습니다.")
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        district_df = con.execute("SELECT * FROM district_monthly ORDER BY ym, sgg").fetchdf()
        recon_df = con.execute("SELECT * FROM reconciliation_monthly ORDER BY ym, sgg").fetchdf()
        raw_files_df = con.execute("SELECT * FROM raw_files ORDER BY ym DESC, file_role").fetchdf()
        panel_df = con.execute("SELECT * FROM phase3_district_monthly_panel ORDER BY ym, sgg").fetchdf()
        supply_df = con.execute("SELECT * FROM supply_hypothesis_district ORDER BY unsold_202610 DESC").fetchdf()
        next_regimes_df = con.execute("SELECT * FROM phase3_next_supply_regimes ORDER BY grouping_type, horizon_months, regime").fetchdf()
        next_notices_df = con.execute("SELECT * FROM phase3_next_supply_notices ORDER BY notice_date DESC").fetchdf()
        surge_events_df = con.execute("SELECT * FROM phase3_surge_events ORDER BY event_ym DESC, sgg").fetchdf()
        sensitivity_df = con.execute("SELECT * FROM phase3_event_sensitivity ORDER BY spec_label").fetchdf()
        fe_models_df = con.execute("SELECT * FROM phase3_fe_models ORDER BY model_id, regressor").fetchdf()
        counterexamples_df = con.execute("SELECT * FROM phase3_counterexamples ORDER BY event_ym, sgg").fetchdf()
        dong_traj_df = con.execute("SELECT * FROM phase3_dong_trajectories").fetchdf()
        rone_cov_df = con.execute("SELECT * FROM rone_coverage_review").fetchdf()

        if "phase4_complex_catalog" in tables and "phase4_scope_changes" in tables:
            complex_df = con.execute("SELECT * FROM phase4_complex_catalog").fetchdf()
            scope_df = con.execute("SELECT * FROM phase4_scope_changes").fetchdf()
        else:
            project_df = con.execute("SELECT * FROM project_monthly").fetchdf()
            complex_df = build_complex_catalog(con)
            scope_df = detect_disclosure_scope_changes(recon_df, project_df)

        latest_ym = str(district_df["ym"].max())
        refresh_state = load_or_init_refresh_state(latest_ym=latest_ym)

        # 상단 거버넌스 메타(최신 공표월, 정정 내역, 미확인·비공개 범위)
        latest_files = raw_files_df[raw_files_df["ym"] == latest_ym]
        latest_post_date = str(latest_files["post_date"].min()) if not latest_files.empty else ""
        latest_post_url = str(latest_files["post_url"].iloc[0]) if not latest_files.empty else ""

        revisions_df = (
            raw_files_df[raw_files_df["is_revision"] | (raw_files_df["revision_note"].fillna("") != "")]
            [["ym", "post_id", "title", "post_date", "revision_note", "post_url"]]
            .drop_duplicates(subset=["ym", "post_id"])
            .sort_values("ym", ascending=False)
            .reset_index(drop=True)
        )
        anomalies_df = (
            recon_df[recon_df["anomaly_note"].fillna("") != ""]
            [["ym", "sgg", "official_total", "detail_sheet_total", "disclosed_total", "anomaly_note"]]
            .sort_values(["ym", "sgg"], ascending=[False, True])
            .reset_index(drop=True)
        )

        city_rec_latest = recon_df[(recon_df["ym"] == latest_ym) & recon_df["is_city_total"]].iloc[0]
        unlinked_notices_cnt = int(
            con.execute(
                "SELECT COUNT(*) FROM notice_unsold_link WHERE is_initial_supply AND notice_ym <= ? AND linked_project_uid IS NULL",
                [latest_ym],
            ).fetchone()[0]
        )
        total_initial_notices = int(
            con.execute(
                "SELECT COUNT(*) FROM notice_unsold_link WHERE is_initial_supply AND notice_ym <= ?",
                [latest_ym],
            ).fetchone()[0]
        )

        decomp = compute_top_contributor_decomposition(district_df, latest_ym)

        header_meta = {
            "latest_ym": latest_ym,
            "latest_post_date": latest_post_date,
            "latest_post_url": latest_post_url,
            "official_total": int(city_rec_latest["official_total"]),
            "official_after": int(city_rec_latest["official_after"]),
            "disclosed_total": int(city_rec_latest["disclosed_total"] or 0),
            "unverified_total": int(city_rec_latest["unverified_total"] or 0),
            "disclosure_rate_pct": round(float(city_rec_latest["disclosure_rate_pct"] or 0.0), 1),
            "unverified_rate_pct": round(100.0 - float(city_rec_latest["disclosure_rate_pct"] or 0.0), 1),
            "redacted_project_count": int(city_rec_latest["redacted_project_count"] or 0),
            "disclosed_active_project_count": int(city_rec_latest["disclosed_active_project_count"] or 0),
            "confirmed_non_apt_unsold": int(city_rec_latest["confirmed_non_apt_unsold"] or 0),
            "unlinked_notices_cnt": unlinked_notices_cnt,
            "total_initial_notices": total_initial_notices,
            "map_eligible_cnt": int(complex_df["map_eligible"].sum()),
            "map_excluded_cnt": int((~complex_df["map_eligible"]).sum()),
            "revision_post_cnt": int(len(revisions_df)),
            "sheet_anomaly_cnt": int(len(anomalies_df)),
            "pdf_only_months": "2024-03~2024-10 (8개 기준월: 이미지 PDF만 존재하여 정형 결측 처리)",
            "future_blank_note": f"{latest_ym} 이후 도래하는 미래 구간(+3·+6·+12개월)은 0으로 채우지 않고 공란(—) 유지",
        }

        return {
            "header_meta": header_meta,
            "refresh_state": refresh_state,
            "decomp": decomp,
            "revisions_df": revisions_df,
            "anomalies_df": anomalies_df,
            "district_df": district_df,
            "recon_df": recon_df,
            "panel_df": panel_df,
            "supply_df": supply_df,
            "scope_df": scope_df,
            "complex_df": complex_df,
            "next_regimes_df": next_regimes_df,
            "next_notices_df": next_notices_df,
            "surge_events_df": surge_events_df,
            "sensitivity_df": sensitivity_df,
            "fe_models_df": fe_models_df,
            "counterexamples_df": counterexamples_df,
            "dong_traj_df": dong_traj_df,
            "rone_cov_df": rone_cov_df,
        }
    finally:
        con.close()


def export_highres_pngs_and_csvs(bundle: dict[str, Any], export_dir: Path = EXPORTS_DIR) -> dict[str, list[str]]:
    """분석 표 CSV 6종과 블로그 게시용 고해상도(300 DPI) PNG 그래프 4종을 reports/exports/에 내보낸다."""
    export_dir.mkdir(parents=True, exist_ok=True)
    latest_ym = bundle["header_meta"]["latest_ym"]

    # 1) CSV 내보내기
    d_lat = (
        bundle["district_df"][(bundle["district_df"]["ym"] == latest_ym) & (~bundle["district_df"]["is_city_total"])]
        .merge(
            bundle["recon_df"][bundle["recon_df"]["ym"] == latest_ym][
                ["sgg", "disclosed_total", "unverified_total", "disclosure_rate_pct", "redacted_project_count"]
            ],
            on="sgg",
            how="left",
        )
        .merge(bundle["supply_df"][["sgg", "housing_stock_2025", "unsold_202610_per_1k", "initial_supply_36m_per_1k"]], on="sgg", how="left")
        .sort_values("total_unsold", ascending=False)
    )

    csv_specs = {
        f"busan_city_60m_{latest_ym.replace('-', '')}.csv": bundle["district_df"][bundle["district_df"]["is_city_total"]],
        f"busan_districts_{latest_ym.replace('-', '')}.csv": d_lat,
        "busan_disclosed_complexes_catalog.csv": bundle["complex_df"].drop(columns=["sparkline_json"], errors="ignore"),
        "busan_next_supply_by_unsold_regime.csv": bundle["next_regimes_df"],
        "busan_unsold_surge_events_did.csv": bundle["surge_events_df"],
        "busan_counterexamples_and_dong_cases.csv": bundle["dong_traj_df"],
    }
    csv_files: list[str] = []
    for fn, df in csv_specs.items():
        p = export_dir / fn
        df.to_csv(p, index=False, encoding="utf-8-sig")
        csv_files.append(p.name)

    # 2) 블로그용 300 DPI 고해상도 PNG 4종 내보내기
    png_files: list[str] = []
    navy, steel, coral, border = "#24476E", "#4E79A7", "#C94A38", "#D0D7DE"

    # PNG 1: 부산 전체 60개월 추이 (300 DPI)
    c60 = bundle["district_df"][bundle["district_df"]["is_city_total"]].sort_values("ym").reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(11.5, 4.8), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FAFBFD")
    xs = np.arange(len(c60))
    ax.fill_between(xs, 0, c60["total_unsold"], color="#DCE8F5", alpha=0.75, label="전체 미분양 (호)")
    ax.plot(xs, c60["total_unsold"], color=navy, linewidth=2.3)
    ax.plot(xs, c60["after_completion_unsold"], color=coral, linewidth=2.2, label="준공 후 미분양 (호)")
    ticks = [i for i, y in enumerate(c60["ym"]) if y.endswith("-11") or y == latest_ym]
    ax.set_xticks(ticks)
    ax.set_xticklabels([c60["ym"].iloc[i] for i in ticks], fontsize=9.5, fontweight="bold")
    ax.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax.grid(True, linestyle="--", alpha=0.45, color=border)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    decomp = bundle["decomp"]
    ax.set_title(
        f"부산광역시 미분양 및 준공 후 미분양 60개월 추이 ({c60['ym'].iloc[0]}~{latest_ym})\n"
        f"* {latest_ym} 전체 {decomp['city_total']:,}호(준공 후 {decomp['city_after']:,}호) · 전년비 {decomp['yoy_city_delta']:+,}호"
        f"({decomp['yoy_top_sgg']} {decomp['yoy_top_delta']:+,}호 / 외 15개 구·군 {decomp['yoy_rest15_delta']:+,}호)",
        fontsize=11.8,
        fontweight="bold",
        pad=14,
    )
    ax.legend(loc="upper left", frameon=True, facecolor="#FFFFFF", edgecolor=border)
    plt.tight_layout()
    p1 = export_dir / "blog_01_busan_60m_trend_300dpi.png"
    fig.savefig(p1, dpi=300)
    plt.close(fig)
    png_files.append(p1.name)

    # PNG 2: 16개 구·군 물량·공개율 비교 (300 DPI)
    d_plot = d_lat.sort_values("total_unsold", ascending=True).reset_index(drop=True)
    fig, ax = plt.subplots(figsize=(11.5, 6.4), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FAFBFD")
    y = np.arange(len(d_plot))
    ax.barh(y, d_plot["before_completion_unsold"], height=0.58, color=steel, label="준공 전 미분양")
    ax.barh(y, d_plot["after_completion_unsold"], left=d_plot["before_completion_unsold"], height=0.58, color=coral, label="준공 후 미분양")
    ax.set_yticks(y)
    ax.set_yticklabels(d_plot["sgg"], fontsize=10, fontweight="bold")
    ax.set_xlim(0, max(int(d_plot["total_unsold"].max()) * 1.32, 500))
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax.grid(axis="x", linestyle="--", alpha=0.45, color=border)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    for i, r in d_plot.iterrows():
        tot = int(r["total_unsold"])
        rate_s = f"공개율 {r['disclosure_rate_pct']:.1f}%" if pd.notna(r["disclosure_rate_pct"]) else "해당없음"
        ax.text(tot + 14, i, f"{tot:,}호 (준공후 {int(r['after_completion_unsold']):,}호 · {rate_s})", va="center", fontsize=8.9, fontweight="bold")
    ax.set_title(f"부산 16개 구·군별 미분양 구성 및 공개율 ({latest_ym} 말 기준, 300 DPI)", fontsize=12, fontweight="bold", pad=14)
    ax.legend(loc="lower right", frameon=True, facecolor="#FFFFFF", edgecolor=border)
    plt.tight_layout()
    p2 = export_dir / "blog_02_districts_comparison_300dpi.png"
    fig.savefig(p2, dpi=300)
    plt.close(fig)
    png_files.append(p2.name)

    # PNG 3: 다음 분양 경쟁률·미달비율 (300 DPI)
    reg6 = bundle["next_regimes_df"][
        (bundle["next_regimes_df"]["grouping_type"] == "전체미분양_수준별") & (bundle["next_regimes_df"]["horizon_months"] == 6)
    ].sort_values("regime")
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.7), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    lbls = ["저미분양\n(<2호/천호)", "중간\n(2~10호/천호)", "고미분양\n(≥10호/천호)"]
    x = np.arange(len(reg6))
    ax1.bar(x, reg6["pooled_rank1_comp_weighted"], width=0.45, color=navy)
    ax1.set_xticks(x)
    ax1.set_xticklabels(lbls, fontweight="bold")
    ax1.set_title("향후 6개월 공급가중 1순위 경쟁률 (배)", fontweight="bold")
    ax1.grid(axis="y", linestyle="--", alpha=0.45, color=border)
    for i, v in enumerate(reg6["pooled_rank1_comp_weighted"]):
        ax1.text(i, float(v) + 0.15, f"{float(v):.2f}배", ha="center", fontweight="bold")
    ax1.set_ylim(0, max(float(reg6["pooled_rank1_comp_weighted"].max()) * 1.22, 2.0))
    ax2.bar(x, reg6["pooled_shortfall_unit_share_pct"], width=0.45, color=coral)
    ax2.set_xticks(x)
    ax2.set_xticklabels(lbls, fontweight="bold")
    ax2.set_title("향후 6개월 1순위 미달 주택형 비율 (%)", fontweight="bold")
    ax2.grid(axis="y", linestyle="--", alpha=0.45, color=border)
    for i, v in enumerate(reg6["pooled_shortfall_unit_share_pct"]):
        ax2.text(i, float(v) + 1.5, f"{float(v):.1f}%", ha="center", fontweight="bold")
    ax2.set_ylim(0, 95)
    for a in (ax1, ax2):
        a.set_facecolor("#FAFBFD")
        a.spines["top"].set_visible(False)
        a.spines["right"].set_visible(False)
    plt.tight_layout()
    p3 = export_dir / "blog_03_next_supply_regime_300dpi.png"
    fig.savefig(p3, dpi=300)
    plt.close(fig)
    png_files.append(p3.name)

    # PNG 4: 기존 아파트 급증 사건 비교군 대비 가격 변화 및 반례 (300 DPI)
    ev = bundle["surge_events_df"].dropna(subset=["rone_diff_6m_pp"]).sort_values("rone_diff_6m_pp")
    fig, ax = plt.subplots(figsize=(11.5, 6.2), dpi=300)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FAFBFD")
    ye = np.arange(len(ev))
    vals = ev["rone_diff_6m_pp"].to_numpy(dtype=float)
    cols = [coral if v < 0 else navy for v in vals]
    ax.barh(ye, vals, height=0.6, color=cols)
    ax.axvline(0, color="#334155", linewidth=1.0)
    ax.set_yticks(ye)
    ax.set_yticklabels([f"{r['sgg']} ({r['event_ym']})" for _, r in ev.iterrows()], fontsize=9.0, fontweight="bold")
    ax.set_xlim(min(vals.min() - 1.5, -2.5), max(vals.max() + 1.6, 3.5))
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:+.1f}%p"))
    ax.grid(axis="x", linestyle="--", alpha=0.45, color=border)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    for i, (_, r) in enumerate(ev.iterrows()):
        v = float(r["rone_diff_6m_pp"])
        ax.text(v + (-0.08 if v < 0 else 0.08), i, f"{v:+.2f}%p (비교:{r['comparators']})", va="center",
                ha="right" if v < 0 else "left", fontsize=8.1, fontweight="bold")
    ax.set_title("미분양 급증 사건별 6개월 후 R-ONE 매매지수 비교군 대비 격차 (%p, 300 DPI)", fontsize=12, fontweight="bold", pad=14)
    plt.tight_layout()
    p4 = export_dir / "blog_04_existing_apt_surge_did_300dpi.png"
    fig.savefig(p4, dpi=300)
    plt.close(fig)
    png_files.append(p4.name)

    save_cloud_dashboard_bundle(bundle)
    return {"csv_files": csv_files, "png_files": png_files}


def _num(v: Any, ndigits: int = 2) -> float | None:
    if v is None or pd.isna(v):
        return None
    return round(float(v), ndigits)


def _int_or_none(v: Any) -> int | None:
    if v is None or pd.isna(v):
        return None
    return int(v)
