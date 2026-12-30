"""4단계 자체 완결형 오프라인 대화형 HTML 보고서(reports/busan_unsold_dashboard.html) 생성 모듈.

설계 의도 (README.md 공통 원칙 및 4단계 지침 준수):
- 외부 CDN 스크립트 없이 순수 내장 CSS·SVG·Canvas·바닐라 JS만으로 동작하여 오프라인에서도 100% 작동한다.
- 상단에 최신 공표월, 정정 공표 내역, 미확인·비공개 범위, 파이프라인 갱신 상태(수집 실패 시 마지막 정상 결과 시각 + 실패 시각)를 고정 노출한다.
- 부산 전체 / 구·군 / 단지(정밀 좌표만 지도 표시, 불명확 좌표는 지도 제외·표 수록) / 가격 분석(다음 분양·기존 매매 분리, 민감 조건·반례 본문 명시) 4개 탭을 제공한다.
- 모든 분석 표를 브라우저에서 즉시 UTF-8 BOM CSV로, 그래프를 블로그용 고해상도(2400px급) PNG로 내보낼 수 있게 한다.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import pandas as pd

from src.config import BUSAN_DISTRICTS
from src.phase4_data import DASHBOARD_HTML_PATH


def _clean_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """DataFrame의 NaN/NaT를 JSON null로 안전하게 치환한 레코드 리스트를 반환한다."""
    if df.empty:
        return []
    clean = df.astype(object).where(pd.notna(df), None)
    return clean.to_dict("records")


def _safe_json_for_script(obj: Any) -> str:
    """</script> 태그 탈출을 방지한 안전한 내장 JSON 문자열을 생성한다."""
    return json.dumps(obj, ensure_ascii=False).replace("<", r"\u003c")


def build_standalone_html_dashboard(
    bundle: dict[str, Any],
    out_path: Path = DASHBOARD_HTML_PATH,
) -> Path:
    """검증된 1~4단계 번들로부터 단일 파일 대화형 HTML 대시보드를 생성한다."""
    hm = bundle["header_meta"]
    rs = bundle["refresh_state"]
    dc = bundle["decomp"]
    latest_ym = hm["latest_ym"]

    # 구·군×월 결합 데이터 (정렬·비교·공개범위 변동 배지 결합)
    d_df = bundle["district_df"]
    r_df = bundle["recon_df"]
    p_df = bundle["panel_df"]
    sup_df = bundle["supply_df"]
    scope_df = bundle["scope_df"]

    city_60m = (
        d_df[d_df["is_city_total"]]
        .merge(
            r_df[r_df["is_city_total"]][["ym", "disclosed_total", "unverified_total", "disclosure_rate_pct", "detail_availability"]],
            on="ym",
            how="left",
        )
        .sort_values("ym")
    )

    scope_flags = {
        (r["ym"], r["sgg"]): r["scope_change_reason"]
        for _, r in scope_df.iterrows()
    }

    # 구·군별 전월·전년 증감 및 재고 천 호당 비율 사전 계산
    d_sub = d_df[~d_df["is_city_total"]].sort_values(["sgg", "ym"]).copy()
    d_sub["mom_chg"] = d_sub["total_unsold"] - d_sub.groupby("sgg")["total_unsold"].shift(1)
    d_sub["yoy_chg"] = d_sub["total_unsold"] - d_sub.groupby("sgg")["total_unsold"].shift(12)
    d_sub["after_share_pct"] = (
        d_sub["after_completion_unsold"] / d_sub["total_unsold"].replace(0, pd.NA) * 100.0
    ).round(1)

    d_merged = (
        d_sub[
            [
                "ym",
                "sgg",
                "total_unsold",
                "before_completion_unsold",
                "after_completion_unsold",
                "after_share_pct",
                "mom_chg",
                "yoy_chg",
            ]
        ]
        .merge(
            r_df[~r_df["is_city_total"]][
                [
                    "ym",
                    "sgg",
                    "disclosed_total",
                    "unverified_total",
                    "disclosure_rate_pct",
                    "redacted_project_count",
                    "detail_availability",
                ]
            ],
            on=["ym", "sgg"],
            how="left",
        )
        .merge(
            p_df[~p_df["is_city_total"]][["ym", "sgg", "unsold_per_1k", "rone_apt_sale_index", "repeat_cell_index", "valid_trade_cnt"]],
            on=["ym", "sgg"],
            how="left",
        )
    )
    d_merged["scope_change_note"] = [
        scope_flags.get((r["ym"], r["sgg"]), "") for _, r in d_merged.iterrows()
    ]

    # 구·군 대표 라벨 위치 (정밀 지도 배경 참조용)
    comp_df = bundle["complex_df"]
    sgg_centroids: list[dict[str, Any]] = []
    for sgg in BUSAN_DISTRICTS:
        sub_c = comp_df[(comp_df["sgg"] == sgg) & comp_df["map_eligible"]]
        if not sub_c.empty:
            sgg_centroids.append(
                {"sgg": sgg, "lat": round(float(sub_c["lat"].mean()), 5), "lon": round(float(sub_c["lon"].mean()), 5)}
            )

    payload = {
        "header": hm,
        "refresh": rs,
        "decomp": dc,
        "revisions": _clean_records(bundle["revisions_df"]),
        "anomalies": _clean_records(bundle["anomalies_df"].head(20)),
        "city60m": _clean_records(
            city_60m[
                [
                    "ym",
                    "total_unsold",
                    "before_completion_unsold",
                    "after_completion_unsold",
                    "disclosed_total",
                    "unverified_total",
                    "disclosure_rate_pct",
                    "detail_availability",
                ]
            ]
        ),
        "districtMonthly": _clean_records(d_merged),
        "scopeChanges": _clean_records(scope_df),
        "complexes": _clean_records(comp_df),
        "sggCentroids": sgg_centroids,
        "nextRegimes": _clean_records(bundle["next_regimes_df"]),
        "nextNotices": _clean_records(
            bundle["next_notices_df"][
                [
                    "sgg",
                    "house_name",
                    "notice_date",
                    "total_supply_cnt",
                    "prior_disclosed_unsold_ym",
                    "prior_unsold_per_1k",
                    "own_launch_premium_pct",
                    "own_rank1_comp_weighted",
                    "next_6m_status",
                    "next_6m_notice_cnt",
                    "next_6m_supply_units",
                    "next_6m_rank1_comp_weighted",
                    "next_12m_status",
                    "next_12m_supply_units",
                    "next_12m_rank1_comp_weighted",
                ]
            ]
        ),
        "surgeEvents": _clean_records(
            bundle["surge_events_df"][
                [
                    "sgg",
                    "event_ym",
                    "clustered_yms",
                    "d3_unsold_per_1k_at_start",
                    "unsold_at_start",
                    "comparators",
                    "comparator_status",
                    "pre6_rone_chg_pct",
                    "comp_pre6_rone_chg_pct",
                    "rone_chg_3m_pct",
                    "rone_diff_3m_pp",
                    "rone_chg_6m_pct",
                    "rone_diff_6m_pp",
                    "rone_chg_12m_pct",
                    "rone_diff_12m_pp",
                    "repeat_diff_6m_pp",
                    "vol_yoy_diff_6m_pp",
                ]
            ]
        ),
        "sensitivity": _clean_records(bundle["sensitivity_df"]),
        "feModels": _clean_records(bundle["fe_models_df"]),
        "counterexamples": _clean_records(bundle["counterexamples_df"]),
        "dongTrajectories": _clean_records(bundle["dong_traj_df"]),
    }

    is_failed = rs.get("status") != "ok"
    status_banner_html = (
        f'<div class="alert-fail">'
        f'<strong>갱신 실패 경보 (마지막 정상 결과 유지 중)</strong> · '
        f'갱신 실패 시각: <code>{html.escape(str(rs.get("last_failure_at") or ""))}</code> · '
        f'단계: {html.escape(str(rs.get("last_failure_step") or ""))} · '
        f'사유: {html.escape(str(rs.get("last_failure_reason") or ""))}<br/>'
        f'현재 화면은 마지막 정상 검증 완료 시점(<code>{html.escape(str(rs.get("last_success_at") or ""))}</code>, '
        f'기준월 <code>{html.escape(str(rs.get("last_good_latest_ym") or latest_ym))}</code>) 결과를 안전하게 표시하고 있습니다.'
        f"</div>"
        if is_failed
        else f'<div class="alert-ok">'
        f'<strong>로컬 파이프라인 검증 정상</strong> · 마지막 정상 갱신: <code>{html.escape(str(rs.get("last_success_at") or ""))}</code> · '
        f'데이터 계약 테스트(pytest): <strong>{"통과" if rs.get("pytest_passed", True) else "점검필요"}</strong>'
        f"</div>"
    )

    rev_items_html = "".join(
        f'<li><code>{html.escape(str(r["ym"]))}</code> — <a href="{html.escape(str(r["post_url"]))}" target="_blank" rel="noopener">{html.escape(str(r["title"]))}</a> '
        f'(게시일 {html.escape(str(r["post_date"]))})</li>'
        for r in payload["revisions"]
    ) or "<li>확인된 제목상 정정 공표 게시물 없음</li>"

    anom_items_html = "".join(
        f'<li><code>{html.escape(str(a["ym"]))}</code> {html.escape(str(a["sgg"]))}: {html.escape(str(a["anomaly_note"]))}</li>'
        for a in payload["anomalies"][:10]
    )

    doc = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>부산 미분양과 아파트 가격 통합 분석 보고서 ({html.escape(latest_ym)} 기준)</title>
  <style>
    :root {{
      --navy: #24476e;
      --steel: #4e79a7;
      --coral: #c94a38;
      --teal: #1f6f78;
      --bg: #f4f6f9;
      --card: #ffffff;
      --border: #d8e0e8;
      --text: #18222d;
      --muted: #5b6876;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: "Malgun Gothic", "Apple SD Gothic Neo", sans-serif;
      line-height: 1.6;
      font-variant-numeric: tabular-nums;
      word-break: keep-all;
    }}
    .wrap {{ max-width: 1260px; margin: 0 auto; padding: 24px 18px 64px; }}
    .gov-header {{
      background: var(--card);
      border: 1px solid var(--border);
      border-top: 5px solid var(--navy);
      border-radius: 10px;
      padding: 20px 24px;
      margin-bottom: 18px;
      box-shadow: 0 2px 6px rgba(15,23,42,0.04);
    }}
    .gov-top {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 12px; }}
    .gov-title {{ margin: 0; font-size: 24px; color: #0f172a; letter-spacing: -0.03em; }}
    .badge {{
      display: inline-block; padding: 3px 9px; border-radius: 999px;
      font-size: 12.5px; font-weight: 700;
    }}
    .b-navy {{ background: #e6eef7; color: var(--navy); }}
    .b-warn {{ background: #fef3c7; color: #92400e; }}
    .b-red {{ background: #fee2e2; color: #991b1b; }}
    .alert-ok {{
      margin-top: 12px; padding: 10px 14px; border-radius: 7px;
      background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46; font-size: 13.5px;
    }}
    .alert-fail {{
      margin-top: 12px; padding: 12px 15px; border-radius: 7px;
      background: #fef2f2; border: 2px solid #ef4444; color: #991b1b; font-size: 13.8px;
    }}
    .gov-grid {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr));
      gap: 12px; margin-top: 14px;
    }}
    .gov-box {{
      background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px;
      padding: 11px 14px; font-size: 13.2px;
    }}
    .gov-box strong {{ color: #0f172a; }}
    details.gov-det {{ margin-top: 10px; font-size: 13px; color: var(--muted); }}
    details.gov-det summary {{ cursor: pointer; font-weight: 700; color: var(--navy); }}
    .tabs {{
      display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px;
    }}
    .tab-btn {{
      border: 1px solid var(--border); background: var(--card); color: var(--text);
      padding: 10px 18px; border-radius: 8px; font-size: 14.5px; font-weight: 700;
      cursor: pointer; transition: all 0.15s;
    }}
    .tab-btn.active {{ background: var(--navy); color: #fff; border-color: var(--navy); }}
    .tab-pane {{ display: none; }}
    .tab-pane.active {{ display: block; }}
    .kpi-row {{
      display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 12px; margin-bottom: 16px;
    }}
    .kpi-card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 9px;
      padding: 14px 16px;
    }}
    .kpi-label {{ font-size: 12.5px; color: var(--muted); font-weight: 700; }}
    .kpi-val {{ font-size: 24px; font-weight: 800; margin: 4px 0; color: #0f172a; }}
    .kpi-sub {{ font-size: 12.5px; color: var(--muted); }}
    .card {{
      background: var(--card); border: 1px solid var(--border); border-radius: 10px;
      padding: 18px 20px; margin-bottom: 16px;
    }}
    .card-head {{
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      gap: 10px; margin-bottom: 12px;
    }}
    .card-title {{ margin: 0; font-size: 17.5px; color: #0f172a; }}
    .toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
    select, input[type="text"] {{
      font: inherit; font-size: 13.5px; padding: 6px 10px;
      border: 1px solid #cbd5e1; border-radius: 6px; background: #fff;
    }}
    .btn-sm {{
      border: 1px solid #cbd5e1; background: #f8fafc; color: #1e293b;
      padding: 6px 11px; border-radius: 6px; font-size: 12.5px; font-weight: 700;
      cursor: pointer; text-decoration: none;
    }}
    .btn-sm:hover {{ background: #e2e8f0; }}
    .table-scroll {{ overflow-x: auto; max-height: 520px; overflow-y: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13.3px; }}
    th, td {{ border-bottom: 1px solid #e5e7eb; padding: 8px 9px; text-align: right; }}
    th {{ position: sticky; top: 0; background: #f8fafc; color: #334155; font-weight: 700; z-index: 1; }}
    th.left, td.left {{ text-align: left; }}
    tr:hover {{ background: #f1f5f9; }}
    .pos {{ color: var(--coral); font-weight: 700; }}
    .neg {{ color: #1d4ed8; font-weight: 700; }}
    .split-2 {{ display: grid; grid-template-columns: 1.15fr 0.85fr; gap: 16px; }}
    @media (max-width: 900px) {{ .split-2 {{ grid-template-columns: 1fr; }} }}
    .note-box {{
      background: #f8fafc; border-left: 4px solid var(--navy);
      padding: 12px 16px; margin: 12px 0; font-size: 13.8px;
    }}
    .svg-box {{ width: 100%; overflow-x: auto; }}
    svg {{ display: block; width: 100%; height: auto; background: #fafbfd; border: 1px solid #e5e7eb; border-radius: 6px; }}
    .meta-caption {{ font-size: 12.2px; color: var(--muted); margin-top: 8px; }}
  </style>
</head>
<body>
<div class="wrap">
  <header class="gov-header">
    <div class="gov-top">
      <div>
        <span class="badge b-navy">최신 공표월 {html.escape(latest_ym)} 말 기준 (게시일 {html.escape(hm["latest_post_date"])})</span>
        <span class="badge b-warn">공개율 {hm["disclosure_rate_pct"]}% · 미확인(비공개) {hm["unverified_total"]:,}호({hm["unverified_rate_pct"]}%)</span>
        <h1 class="gov-title" style="margin-top:8px;">부산 미분양과 아파트 가격 통합 대시보드 (1~4단계 검증판)</h1>
      </div>
      <div>
        <a class="btn-sm" href="{html.escape(hm["latest_post_url"])}" target="_blank" rel="noopener">부산시 최신 공표 원문</a>
      </div>
    </div>
    {status_banner_html}
    <div class="gov-grid">
      <div class="gov-box">
        <strong>모집단 및 단위 구분</strong><br/>
        부산시 미분양 공식 통계는 민간분양 주택 전체(단위: 호, 비아파트 확인 {hm["confirmed_non_apt_unsold"]}호 포함)이며,
        청약홈 분양·한국부동산원 R-ONE 지수·국토부 실거래는 아파트 기준입니다.
      </div>
      <div class="gov-box">
        <strong>미확인·비공개 및 결측 범위</strong><br/>
        {html.escape(latest_ym)} 비공개 사업장 {hm["redacted_project_count"]}곳({hm["unverified_total"]:,}호, 단지명 추측 금지) ·
        청약홈 미관측 공고 {hm["unlinked_notices_cnt"]}/{hm["total_initial_notices"]}건(잔여 미확인) ·
        {html.escape(hm["pdf_only_months"])}
      </div>
      <div class="gov-box">
        <strong>정정 내역 및 미래 구간 원칙</strong><br/>
        정정 공표 우선 적용 {hm["revision_post_cnt"]}개 기준월 · 원표 시트 간 차이 기록 {hm["sheet_anomaly_cnt"]}건 ·
        {html.escape(hm["future_blank_note"])}
      </div>
    </div>
    <details class="gov-det">
      <summary>정정 공표 이력({hm["revision_post_cnt"]}건) 및 원표 시트 대사 특이사항({hm["sheet_anomaly_cnt"]}건) 펼쳐 보기</summary>
      <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px;margin-top:8px;">
        <div><strong>부산시 정정·재공표 채택 이력</strong><ul>{rev_items_html}</ul></div>
        <div><strong>총괄표 vs 업체별시트·참고자료 대사 기록(상위 10건)</strong><ul>{anom_items_html}</ul></div>
      </div>
    </details>
  </header>

  <nav class="tabs" role="tablist">
    <button class="tab-btn active" onclick="switchTab('city', this)">1. 부산 전체 추이·기여도</button>
    <button class="tab-btn" onclick="switchTab('district', this)">2. 16개 구·군 비교·공개범위</button>
    <button class="tab-btn" onclick="switchTab('complex', this)">3. 공개 단지·위치 지도</button>
    <button class="tab-btn" onclick="switchTab('price', this)">4. 가격 분석 (다음 분양 vs 기존 매매)</button>
  </nav>

  <!-- TAB 1: 부산 전체 -->
  <section id="tab-city" class="tab-pane active">
    <div class="kpi-row">
      <div class="kpi-card">
        <div class="kpi-label">{html.escape(latest_ym)} 부산 전체 미분양</div>
        <div class="kpi-val">{dc["city_total"]:,}호</div>
        <div class="kpi-sub">준공 전 {dc["city_before"]:,}호 · 준공 후 {dc["city_after"]:,}호 ({dc["city_after_share_pct"]}%)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">전월({html.escape(str(dc["mom_ref_ym"] or ""))}) 대비 증감 및 최대 기여</div>
        <div class="kpi-val">{dc["mom_city_delta"]:+,}호</div>
        <div class="kpi-sub">최대 기여: <strong>{html.escape(str(dc["mom_top_sgg"]))} ({dc["mom_top_delta"]:+,}호)</strong> · 외 15개 구·군 합계 <strong>{dc["mom_rest15_delta"]:+,}호</strong></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">전년 동월({html.escape(str(dc["yoy_ref_ym"] or ""))}) 대비 증감 및 착시 분해</div>
        <div class="kpi-val">{dc["yoy_city_delta"]:+,}호</div>
        <div class="kpi-sub">최대 기여: <strong>{html.escape(str(dc["yoy_top_sgg"]))} ({dc["yoy_top_delta"]:+,}호)</strong> · 외 15개 구·군 합계 <strong>{dc["yoy_rest15_delta"]:+,}호</strong></div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">공개 사업장 대사 (공개율)</div>
        <div class="kpi-val">{hm["disclosure_rate_pct"]}%</div>
        <div class="kpi-sub">공개 {hm["disclosed_total"]:,}호({hm["disclosed_active_project_count"]}곳) · 미확인 {hm["unverified_total"]:,}호({hm["redacted_project_count"]}곳)</div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2 class="card-title">부산광역시 전체 및 준공 후 미분양 60개월 추이 (막대 클릭 시 월별 상세 조회)</h2>
        <div class="toolbar">
          <button class="btn-sm" onclick="exportSvgToPng('svg-city60m', 'busan_city_60m_300dpi.png')">블로그용 고해상도 PNG 저장</button>
          <button class="btn-sm" onclick="downloadCsv('city60m')">60개월 시계열 CSV 저장</button>
        </div>
      </div>
      <div class="svg-box"><svg id="svg-city60m" viewBox="0 0 1040 330"></svg></div>
      <div id="city-month-readout" class="note-box"></div>
      <div class="meta-caption">모집단: 부산시 민간분양 미분양 주택 전체(60개 기준월, 결측월 0건) · 단위: 호 · 출처: 부산광역시 미분양주택 현황 원표</div>
    </div>
  </section>

  <!-- TAB 2: 16개 구·군 -->
  <section id="tab-district" class="tab-pane">
    <div class="card">
      <div class="card-head">
        <h2 class="card-title">16개 구·군별 미분양·재고 대비 비율·준공 후 비중·공개율 비교</h2>
        <div class="toolbar">
          <label>기준월 <select id="sel-dist-ym" onchange="renderDistrictView()"></select></label>
          <label>정렬 기준
            <select id="sel-dist-sort" onchange="renderDistrictView()">
              <option value="total_unsold">전체 미분양 물량순</option>
              <option value="unsold_per_1k">주택 재고 1천 호당 비율순</option>
              <option value="after_completion_unsold">준공 후 물량순</option>
              <option value="after_share_pct">준공 후 비중(%)순</option>
              <option value="disclosure_rate_pct">공개율(%) 높은순</option>
              <option value="yoy_chg">전년 대비 증가순</option>
              <option value="mom_chg">전월 대비 증가순</option>
            </select>
          </label>
          <button class="btn-sm" onclick="exportSvgToPng('svg-districts', 'busan_16districts_300dpi.png')">고해상도 PNG 저장</button>
          <button class="btn-sm" onclick="downloadDistrictCsv()">현재 표 CSV 저장</button>
        </div>
      </div>
      <div class="svg-box"><svg id="svg-districts" viewBox="0 0 1040 360"></svg></div>
      <div class="table-scroll" style="margin-top:14px;">
        <table>
          <thead>
            <tr>
              <th class="left">구·군</th>
              <th>전체(호)</th>
              <th>준공 전(호)</th>
              <th>준공 후(호)</th>
              <th>준공후 비중(%)</th>
              <th>재고 천호당(호)</th>
              <th>공개 합계(호)</th>
              <th>미확인(호)</th>
              <th>공개율(%)</th>
              <th>전월비(호)</th>
              <th>전년비(호)</th>
              <th class="left">공개범위 변동 표시</th>
            </tr>
          </thead>
          <tbody id="tbody-districts"></tbody>
        </table>
      </div>
      <div class="meta-caption">모집단: 부산 16개 기초지자체(강서구 경자청 물량 통합) · 재고 분모: KOSIS 주택총조사(2024·2025) · 공식 합계가 0호인 경우 비율은 '—'로 표시</div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2 class="card-title">공개 범위가 달라진 달 기록 (상세 시트 형식 전환·비공개 사업장 수 변동·잔여&gt;0 표 이탈)</h2>
        <button class="btn-sm" onclick="downloadCsv('scopeChanges')">공개범위 변동 이력 CSV 저장</button>
      </div>
      <div class="table-scroll" style="max-height:300px;">
        <table>
          <thead>
            <tr>
              <th class="left">기준월</th>
              <th class="left">대상</th>
              <th class="left">표시</th>
              <th>직전 공개율(%)</th>
              <th>당월 공개율(%)</th>
              <th>비공개 사업장(직전→당월)</th>
              <th class="left">변동 근거</th>
            </tr>
          </thead>
          <tbody id="tbody-scope"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 3: 단지 -->
  <section id="tab-complex" class="tab-pane">
    <div class="card">
      <div class="card-head">
        <h2 class="card-title">부산시 공개 미분양 사업장 위치 지도 및 선택 연동 표 (정밀 좌표 {hm["map_eligible_cnt"]}곳 지도 표시 / 위치 불명확 {hm["map_excluded_cnt"]}곳 지도 제외·표 수록)</h2>
        <div class="toolbar">
          <label>구·군 <select id="sel-cmp-sgg" onchange="renderComplexView()"><option value="ALL">전체 구·군</option></select></label>
          <label>추적 상태
            <select id="sel-cmp-status" onchange="renderComplexView()">
              <option value="ALL">전체 이력(127곳)</option>
              <option value="ACTIVE">{html.escape(latest_ym)} 현재 양(+)의 잔여 보유</option>
              <option value="SOLDOUT">0호 확인(완판 확인)</option>
              <option value="DROPPED">잔여&gt;0 표 이탈(소진 미상)</option>
            </select>
          </label>
          <input type="text" id="inp-cmp-q" placeholder="단지명·주소 검색" oninput="renderComplexView()" />
          <button class="btn-sm" onclick="resetMapFocus()">부산 전체 보기</button>
          <button class="btn-sm" onclick="exportSvgToPng('svg-map', 'busan_complex_map_300dpi.png')">지도 PNG 저장</button>
          <button class="btn-sm" onclick="downloadCsv('complexes')">공개 단지 전체 CSV 저장</button>
        </div>
      </div>

      <div class="split-2" style="grid-template-columns: 1.02fr 1.18fr;">
        <!-- 왼쪽: 잔여량 비례 마커 + 클릭 단지명 팝업 + 포커스 이동 지도 -->
        <div>
          <div id="map-focus-banner" class="meta-caption" style="margin:0 0 6px 0;font-weight:700;color:#1e293b;">
            마커 클릭 시 단지 표기명이 표시되며, 오른쪽 표의 체크박스를 선택하면 해당 아파트 위치로 확대 이동합니다.
          </div>
          <div class="svg-box"><svg id="svg-map" viewBox="0 0 640 490"></svg></div>
          <div class="meta-caption">
            지도에는 필지·건물 정밀 좌표가 확인된 단지만 표시하며, 인접 번지 추정·행정동 대표점 등 위치가 불명확한 {hm["map_excluded_cnt"]}곳은 지도 오표시를 막기 위해 제외하고 오른쪽 표에 남겼습니다.
          </div>
        </div>

        <!-- 오른쪽: 체크박스 선택 시 지도 위치 이동 표 -->
        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
            <strong style="font-size:14px;">공개 사업장 목록 (체크 시 지도 위치 이동)</strong>
            <span id="cmp-count-label" class="badge b-navy"></span>
          </div>
          <div class="table-scroll" style="max-height:485px;border:1px solid #e2e8f0;border-radius:6px;">
            <table>
              <thead>
                <tr>
                  <th style="width:42px;text-align:center;">선택</th>
                  <th class="left">구·군</th>
                  <th class="left">단지 표기명</th>
                  <th class="left">법정동·번지</th>
                  <th>공급(호)</th>
                  <th>{html.escape(latest_ym)} 잔여</th>
                  <th class="left">지도 구분</th>
                  <th class="left">출처</th>
                </tr>
              </thead>
              <tbody id="tbody-complexes"></tbody>
            </table>
          </div>
        </div>
      </div>

      <div id="complex-detail-panel" class="gov-box" style="font-size:13.6px;margin-top:14px;"></div>
    </div>
  </section>

  <!-- TAB 4: 가격 분석 -->
  <section id="tab-price" class="tab-pane">
    <div class="note-box">
      <strong>해석 원칙 및 민감 조건·반례 요약 (인과 표현 배제)</strong><br/>
      1. <strong>민감하게 달라지는 조건</strong>: ① 공개율이 낮은 구(강서 0.5%, 사하 1.8%, 해운대 7.6%, 수영 10.5%, 남구 11.9%)는 비공개 사업장 할인 조건이 관측되지 않아 단지 표본 해석이 제한됩니다. ② 분양가 비교 반경을 1km·6개월(155개 주택형)에서 2km·12개월(247개 주택형)로 넓히면 택지지구 주변 연식 차이가 커질 수 있습니다. ③ 급증 기준을 구·군 상위 10%(20건)에서 상위 20%(23건) 및 풀링 상위 20%(32건)로 바꾸어도 6개월 매매지수 비교군 격차 중앙값은 -0.01~+0.06%p 범위로 유지됩니다.<br/>
      2. <strong>반드시 함께 봐야 할 반례</strong>: <strong>동구(2024-07, 사전 6개월 -2.17%)·사상구(2025-11, 사전 -1.53%)</strong>는 미분양 급증 이전에 이미 기존 아파트 가격 하락이 먼저 시작된 역인과·공통 침체 사례이며, 반대로 <strong>해운대구(2025-08, 사후 6개월 +3.46%·비교군차 +2.75%p)·부산진구(2025-08, 비교군차 +1.20%p)</strong>는 고분양가 미분양 급증 이후에도 주변 기축 대단지 가격이 반등한 사례입니다.
    </div>

    <div class="split-2">
      <div class="card">
        <div class="card-head">
          <h2 class="card-title">[구분 A] 다음 분양 — 직전 공개 미분양 수준별 후속 청약 성과</h2>
          <div class="toolbar">
            <button class="btn-sm" onclick="exportSvgToPng('svg-next-supply', 'blog_next_supply_300dpi.png')">PNG 저장</button>
            <button class="btn-sm" onclick="downloadCsv('nextRegimes')">구간 요약 CSV</button>
            <button class="btn-sm" onclick="downloadCsv('nextNotices')">공고별 CSV</button>
          </div>
        </div>
        <div class="svg-box"><svg id="svg-next-supply" viewBox="0 0 560 280"></svg></div>
        <div class="table-scroll" style="margin-top:10px;max-height:240px;">
          <table>
            <thead>
              <tr>
                <th class="left">직전 미분양 구간</th>
                <th>기간</th>
                <th>무공급(%)</th>
                <th>분양가 시세차(%)</th>
                <th>공급가중 1순위(배)</th>
                <th>미달 주택형(%)</th>
              </tr>
            </thead>
            <tbody id="tbody-next-regimes"></tbody>
          </table>
        </div>
        <div class="meta-caption">선행참조 차단(post_date &lt; notice_date) · 경쟁률 = 신청 합계 ÷ 일반공급 합계 · 미도래 미래 구간 공란 유지</div>
      </div>

      <div class="card">
        <div class="card-head">
          <h2 class="card-title">[구분 B] 기존 아파트 — 급증 기준 민감도 4종 및 반례</h2>
          <div class="toolbar">
            <button class="btn-sm" onclick="exportSvgToPng('svg-sensitivity', 'blog_surge_sensitivity_300dpi.png')">PNG 저장</button>
            <button class="btn-sm" onclick="downloadCsv('sensitivity')">민감도 CSV</button>
            <button class="btn-sm" onclick="downloadCsv('counterexamples')">반례 CSV</button>
          </div>
        </div>
        <div class="svg-box"><svg id="svg-sensitivity" viewBox="0 0 560 280"></svg></div>
        <div class="table-scroll" style="margin-top:10px;max-height:240px;">
          <table>
            <thead>
              <tr>
                <th class="left">민감도 기준</th>
                <th>사건(매칭)</th>
                <th>3개월차(%p)</th>
                <th>6개월차(%p)</th>
                <th>12개월차(%p)</th>
                <th>6개월 거래량차(%p)</th>
              </tr>
            </thead>
            <tbody id="tbody-sensitivity"></tbody>
          </table>
        </div>
        <div class="meta-caption">주지표: 한국부동산원 R-ONE 월간 매매가격지수 · 보조지표: 동일 단지×2㎡버킷×층군 반복관측 WLS 지수</div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2 class="card-title">미분양 급증 사건(20건) vs 유사 비교 지역 전후 비교표 (미도래 미래 시점은 '—' 비움)</h2>
        <div class="toolbar">
          <button class="btn-sm" onclick="downloadCsv('surgeEvents')">급증 사건 전후 비교 CSV 저장</button>
          <button class="btn-sm" onclick="downloadCsv('feModels')">이원 고정효과(Two-Way FE) CSV 저장</button>
        </div>
      </div>
      <div class="table-scroll" style="max-height:360px;">
        <table>
          <thead>
            <tr>
              <th class="left">급증 구·군</th>
              <th class="left">최초월</th>
              <th>3개월 증가(천호당)</th>
              <th>당월 미분양(호)</th>
              <th class="left">매칭 비교군</th>
              <th>사전 6개월(%)</th>
              <th>비교군 사전(%)</th>
              <th>사후 3개월차(%p)</th>
              <th>사후 6개월(% / 비교군차)</th>
              <th>사후 12개월(% / 비교군차)</th>
              <th>반복거래 6개월차(%p)</th>
              <th>거래량 YoY 6개월차(%p)</th>
            </tr>
          </thead>
          <tbody id="tbody-surges"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h2 class="card-title">남구 대연동·해운대구 우동 단지별 유효 거래 수·공개 미분양 매칭 및 대표 면적 단가 궤적</h2>
        <button class="btn-sm" onclick="downloadCsv('dongTrajectories')">대연동·우동 단지 궤적 CSV 저장</button>
      </div>
      <div class="table-scroll" style="max-height:340px;">
        <table>
          <thead>
            <tr>
              <th class="left">법정동</th>
              <th class="left">구분</th>
              <th class="left">단지명</th>
              <th>유효 거래(건)</th>
              <th>반복셀 거래(건)</th>
              <th class="left">공개 미분양 매칭</th>
              <th>{html.escape(latest_ym)} 잔여</th>
              <th>23하(만/㎡)</th>
              <th>24하(만/㎡)</th>
              <th>25하(만/㎡)</th>
              <th>26.05~10(만/㎡)</th>
              <th>24하→26(%)</th>
            </tr>
          </thead>
          <tbody id="tbody-dong"></tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<script>
const DB = {_safe_json_for_script(payload)};
const fmt = (v, d=0) => (v === null || v === undefined || Number.isNaN(v)) ? '—' : Number(v).toLocaleString('ko-KR', {{minimumFractionDigits: d, maximumFractionDigits: d}});
const fmtSign = (v, d=2, suf='') => (v === null || v === undefined || Number.isNaN(v)) ? '—' : ((Number(v) > 0 ? '+' : '') + Number(v).toFixed(d) + suf);
const esc = s => String(s ?? '').replace(/[&<>"']/g, m => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]));

function switchTab(name, btn) {{
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  btn.classList.add('active');
}}

/* 1. 부산 전체 60개월 차트 */
function renderCityChart() {{
  const svg = document.getElementById('svg-city60m');
  const rows = DB.city60m;
  const W = 1040, H = 330, padL = 64, padR = 24, padT = 26, padB = 42;
  const pw = W - padL - padR, ph = H - padT - padB;
  const maxV = Math.max(...rows.map(r => r.total_unsold), 9000);
  const bw = pw / rows.length;
  let parts = [];
  for (let g = 0; g <= 4; g++) {{
    const val = Math.round(maxV * g / 4);
    const y = padT + ph - (val / maxV) * ph;
    parts.push(`<line x1="${{padL}}" y1="${{y}}" x2="${{W-padR}}" y2="${{y}}" stroke="#e2e8f0" stroke-dasharray="3,3"/>`);
    parts.push(`<text x="${{padL-8}}" y="${{y+4}}" text-anchor="end" font-size="11" fill="#64748b">${{fmt(val)}}</text>`);
  }}
  rows.forEach((r, idx) => {{
    const x = padL + idx * bw + 1;
    const w = Math.max(bw - 2.2, 2);
    const hPre = (r.before_completion_unsold / maxV) * ph;
    const hPost = (r.after_completion_unsold / maxV) * ph;
    const yPost = padT + ph - hPost;
    const yPre = yPost - hPre;
    parts.push(`<g style="cursor:pointer" onclick="showCityMonth(${{idx}})">
      <rect x="${{x}}" y="${{yPre}}" width="${{w}}" height="${{hPre}}" fill="#4e79a7"><title>${{r.ym}} 전체 ${{fmt(r.total_unsold)}}호</title></rect>
      <rect x="${{x}}" y="${{yPost}}" width="${{w}}" height="${{hPost}}" fill="#c94a38"><title>${{r.ym}} 준공후 ${{fmt(r.after_completion_unsold)}}호</title></rect>
    </g>`);
    if (r.ym.endsWith('-11') || idx === rows.length - 1) {{
      parts.push(`<text x="${{x + w/2}}" y="${{H-14}}" text-anchor="middle" font-size="11" font-weight="bold" fill="#334155">${{r.ym}}</text>`);
    }}
  }});
  parts.push(`<rect x="${{padL+10}}" y="${{padT+6}}" width="12" height="12" fill="#4e79a7"/><text x="${{padL+27}}" y="${{padT+16}}" font-size="12" font-weight="bold" fill="#1e293b">준공 전 미분양</text>`);
  parts.push(`<rect x="${{padL+125}}" y="${{padT+6}}" width="12" height="12" fill="#c94a38"/><text x="${{padL+142}}" y="${{padT+16}}" font-size="12" font-weight="bold" fill="#1e293b">준공 후 미분양</text>`);
  svg.innerHTML = parts.join('');
  showCityMonth(rows.length - 1);
}}

function showCityMonth(idx) {{
  const r = DB.city60m[idx];
  const rateTxt = r.disclosure_rate_pct !== null ? `공개 ${{fmt(r.disclosed_total)}}호 (공개율 ${{fmt(r.disclosure_rate_pct,1)}}%) · 미확인 ${{fmt(r.unverified_total)}}호` : `상세 구분: ${{esc(r.detail_availability)}}`;
  document.getElementById('city-month-readout').innerHTML =
    `<strong>선택 기준월: ${{esc(r.ym)}}</strong> · 전체 <strong>${{fmt(r.total_unsold)}}호</strong> ` +
    `(준공 전 ${{fmt(r.before_completion_unsold)}}호 / 준공 후 <strong>${{fmt(r.after_completion_unsold)}}호</strong>, ${{fmt(r.after_completion_unsold / Math.max(r.total_unsold,1)*100, 1)}}%) · ${{rateTxt}}`;
}}

/* 2. 구·군 비교 뷰 */
function initDistrictControls() {{
  const yms = [...new Set(DB.districtMonthly.map(r => r.ym))].sort().reverse();
  const sel = document.getElementById('sel-dist-ym');
  sel.innerHTML = yms.map(y => `<option value="${{y}}">${{y}}</option>`).join('');
  renderDistrictView();

  const tbScope = document.getElementById('tbody-scope');
  tbScope.innerHTML = DB.scopeChanges.map(r => `<tr>
    <td class="left"><code>${{esc(r.ym)}}</code></td>
    <td class="left"><strong>${{esc(r.sgg)}}</strong></td>
    <td class="left"><span class="badge b-warn">${{esc(r.scope_change_badge)}}</span></td>
    <td>${{fmt(r.prev_disclosure_rate_pct, 1)}}</td>
    <td>${{fmt(r.curr_disclosure_rate_pct, 1)}}</td>
    <td>${{fmt(r.prev_redacted_projects)}} → ${{fmt(r.curr_redacted_projects)}}</td>
    <td class="left">${{esc(r.scope_change_reason)}}</td>
  </tr>`).join('');
}}

let currentDistrictRows = [];
function renderDistrictView() {{
  const ym = document.getElementById('sel-dist-ym').value;
  const sortKey = document.getElementById('sel-dist-sort').value;
  const rows = DB.districtMonthly.filter(r => r.ym === ym);
  rows.sort((a, b) => (Number(b[sortKey] ?? -999999) - Number(a[sortKey] ?? -999999)));
  currentDistrictRows = rows;

  const svg = document.getElementById('svg-districts');
  const W = 1040, H = 360, padL = 82, padR = 130, padT = 22, padB = 28;
  const pw = W - padL - padR, ph = H - padT - padB;
  const maxV = Math.max(...rows.map(r => Number(r[sortKey] ?? 0)), 1);
  const minV = Math.min(...rows.map(r => Number(r[sortKey] ?? 0)), 0);
  const span = Math.max(maxV - minV, 1);
  const zeroX = padL + ((0 - minV) / span) * pw;
  const bh = ph / rows.length;
  let p = [`<line x1="${{zeroX}}" y1="${{padT}}" x2="${{zeroX}}" y2="${{H-padB}}" stroke="#334155"/>`];
  rows.forEach((r, i) => {{
    const y = padT + i * bh + 2;
    const h = Math.max(bh - 5, 8);
    if (sortKey === 'total_unsold') {{
      const wPre = (r.before_completion_unsold / maxV) * pw;
      const wPost = (r.after_completion_unsold / maxV) * pw;
      p.push(`<rect x="${{padL}}" y="${{y}}" width="${{wPre}}" height="${{h}}" fill="#4e79a7"/>`);
      p.push(`<rect x="${{padL+wPre}}" y="${{y}}" width="${{wPost}}" height="${{h}}" fill="#c94a38"/>`);
      p.push(`<text x="${{padL+wPre+wPost+6}}" y="${{y+h-2}}" font-size="11" font-weight="bold" fill="#1e293b">${{fmt(r.total_unsold)}}호 (공개율 ${{r.disclosure_rate_pct===null?'—':fmt(r.disclosure_rate_pct,1)+'%'}})</text>`);
    }} else {{
      const val = Number(r[sortKey] ?? 0);
      const x1 = val >= 0 ? zeroX : zeroX - (Math.abs(val) / span) * pw;
      const w = (Math.abs(val) / span) * pw;
      p.push(`<rect x="${{x1}}" y="${{y}}" width="${{w}}" height="${{h}}" fill="${{val >= 0 ? '#24476e' : '#4e79a7'}}"/>`);
      p.push(`<text x="${{val >= 0 ? x1 + w + 6 : x1 - 6}}" y="${{y+h-2}}" text-anchor="${{val>=0?'start':'end'}}" font-size="11" font-weight="bold" fill="#1e293b">${{r[sortKey]===null?'—':fmt(val, 1)}}</text>`);
    }}
    p.push(`<text x="${{padL-8}}" y="${{y+h-2}}" text-anchor="end" font-size="11.5" font-weight="bold" fill="#0f172a">${{r.sgg}}</text>`);
  }});
  svg.innerHTML = p.join('');

  document.getElementById('tbody-districts').innerHTML = rows.map(r => `<tr>
    <td class="left"><strong>${{esc(r.sgg)}}</strong></td>
    <td><strong>${{fmt(r.total_unsold)}}</strong></td>
    <td>${{fmt(r.before_completion_unsold)}}</td>
    <td>${{fmt(r.after_completion_unsold)}}</td>
    <td>${{fmt(r.after_share_pct, 1)}}</td>
    <td>${{fmt(r.unsold_per_1k, 2)}}</td>
    <td>${{fmt(r.disclosed_total)}}</td>
    <td>${{fmt(r.unverified_total)}}</td>
    <td>${{fmt(r.disclosure_rate_pct, 1)}}</td>
    <td class="${{(r.mom_chg||0)>0?'pos':(r.mom_chg||0)<0?'neg':''}}">${{r.mom_chg===null?'—':fmtSign(r.mom_chg,0)}}</td>
    <td class="${{(r.yoy_chg||0)>0?'pos':(r.yoy_chg||0)<0?'neg':''}}">${{r.yoy_chg===null?'—':fmtSign(r.yoy_chg,0)}}</td>
    <td class="left">${{r.scope_change_note ? '<span class="badge b-warn">★ 변동</span> ' + esc(r.scope_change_note) : '—'}}</td>
  </tr>`).join('');
}}

function downloadDistrictCsv() {{
  exportObjectsToCsv(currentDistrictRows, `busan_districts_${{document.getElementById('sel-dist-ym').value}}.csv`);
}}

/* 3. 공개 단지 & 위치 지도 (잔여량 비례 크기 + None 회색 최소 마커 + 클릭 단지명 팝업 + 우측 표 체크 위치 이동) */
let checkedComplexUid = null;
let popupComplexUid = null;
let mapFocusLon = null;
let mapFocusLat = null;
let mapZoomFactor = 1.0;

function computeMarkerStyle(unsoldVal, isSelected) {{
  let cat, radius, fill, stroke, zOrder, shortTxt;
  if (unsoldVal === null || unsoldVal === undefined || Number.isNaN(unsoldVal)) {{
    cat = 'none';
    radius = 4.5;         // 잔여량이 None인 곳: 회색 최소 크기
    fill = '#94a3b8';
    stroke = '#64748b';
    zOrder = 1;
    shortTxt = '잔여 미관측(None)';
  }} else if (Number(unsoldVal) <= 0) {{
    cat = 'zero';
    radius = 6.5;         // 최신월 0호 확인: 소형 청색
    fill = '#2563eb';
    stroke = '#1d4ed8';
    zOrder = 2;
    shortTxt = '잔여 0호 확인';
  }} else {{
    cat = 'active';
    const n = Number(unsoldVal);
    radius = Math.min(8.0 + Math.sqrt(n) * 1.55, 25.0);  // 양(+)의 잔여량 비례 크기
    fill = '#c94a38';
    stroke = '#991b1b';
    zOrder = 3;
    shortTxt = `잔여 ${{fmt(n)}}호`;
  }}
  if (isSelected) {{
    stroke = '#111827';
    zOrder = 10;
  }}
  return {{ cat, radius, fill, stroke, strokeW: isSelected ? 2.8 : 1.2, zOrder, shortTxt }};
}}

function initComplexControls() {{
  const sggs = [...new Set(DB.complexes.map(c => c.sgg))];
  const sel = document.getElementById('sel-cmp-sgg');
  sggs.forEach(s => sel.insertAdjacentHTML('beforeend', `<option value="${{esc(s)}}">${{esc(s)}}</option>`));
  renderComplexView();
}}

function resetMapFocus() {{
  checkedComplexUid = null;
  popupComplexUid = null;
  mapFocusLon = null;
  mapFocusLat = null;
  mapZoomFactor = 1.0;
  renderComplexView();
}}

function onMapMarkerClick(uid) {{
  popupComplexUid = uid;
  showComplexDetail(uid);
  drawComplexMapOnly();
}}

function toggleTableCheck(uid, isChecked) {{
  if (!isChecked) {{
    resetMapFocus();
    return;
  }}
  checkedComplexUid = uid;
  popupComplexUid = uid;
  const target = DB.complexes.find(x => x.project_uid === uid);
  if (target && target.map_eligible && target.lat && target.lon) {{
    mapFocusLon = Number(target.lon);
    mapFocusLat = Number(target.lat);
    mapZoomFactor = 4.2;
  }} else {{
    mapFocusLon = null;
    mapFocusLat = null;
    mapZoomFactor = 1.0;
  }}
  renderComplexView();
}}

let currentFilteredComplexes = [];
function renderComplexView() {{
  const sgg = document.getElementById('sel-cmp-sgg').value;
  const st = document.getElementById('sel-cmp-status').value;
  const q = document.getElementById('inp-cmp-q').value.trim().toLowerCase();

  const filtered = DB.complexes.filter(c => {{
    if (sgg !== 'ALL' && c.sgg !== sgg) return false;
    if (st === 'ACTIVE' && !(c.current_latest_ym_unsold !== null && c.current_latest_ym_unsold > 0)) return false;
    if (st === 'SOLDOUT' && !(String(c.tracking_status).includes('0호') || c.current_latest_ym_unsold === 0)) return false;
    if (st === 'DROPPED' && !String(c.tracking_status).includes('이탈_소진여부미상')) return false;
    if (q && !(String(c.canonical_name).toLowerCase().includes(q) || String(c.address_detail).toLowerCase().includes(q) || String(c.emd).toLowerCase().includes(q))) return false;
    return true;
  }});
  currentFilteredComplexes = filtered;

  const mapItems = filtered.filter(c => c.map_eligible && c.lat && c.lon);
  document.getElementById('cmp-count-label').textContent =
    `검색 ${{filtered.length}}곳 (지도 ${{mapItems.length}} · 제외 ${{filtered.length - mapItems.length}})`;

  drawComplexMapOnly();

  const detailUid = checkedComplexUid || popupComplexUid || (filtered.length > 0 ? filtered[0].project_uid : null);
  if (detailUid) showComplexDetail(detailUid);
  else document.getElementById('complex-detail-panel').innerHTML = '조건에 맞는 공개 사업장이 없습니다.';

  document.getElementById('tbody-complexes').innerHTML = filtered.map(c => {{
    const isChk = c.project_uid === checkedComplexUid;
    return `<tr style="background:${{isChk ? '#e0f2fe' : ''}}">
      <td style="text-align:center;">
        <input type="checkbox" ${{isChk ? 'checked' : ''}} onchange="toggleTableCheck('${{c.project_uid}}', this.checked)" title="체크 시 지도에서 이 단지 위치로 이동"/>
      </td>
      <td class="left">${{esc(c.sgg)}}</td>
      <td class="left" style="cursor:pointer" onclick="toggleTableCheck('${{c.project_uid}}', ${{!isChk}})"><strong>${{esc(c.canonical_name)}}</strong></td>
      <td class="left">${{esc(c.emd)}} ${{esc(c.address_detail)}}</td>
      <td>${{fmt(c.total_supply)}}</td>
      <td class="${{(c.current_latest_ym_unsold||0)>0?'pos':''}}">${{c.current_latest_ym_unsold===null?'None':fmt(c.current_latest_ym_unsold)}}</td>
      <td class="left">${{c.map_eligible ? '<span class="badge b-navy">지도표시</span>' : '<span class="badge b-warn">지도제외</span>'}}</td>
      <td class="left"><a href="${{esc(c.source_url)}}" target="_blank" rel="noopener">${{esc(c.source_ym)}}</a></td>
    </tr>`;
  }}).join('');
}}

function drawComplexMapOnly() {{
  const filtered = currentFilteredComplexes;
  const mapItems = filtered.filter(c => c.map_eligible && c.lat && c.lon);
  const banner = document.getElementById('map-focus-banner');
  const checkedObj = checkedComplexUid ? DB.complexes.find(x => x.project_uid === checkedComplexUid) : null;

  if (checkedObj && !checkedObj.map_eligible) {{
    banner.style.color = '#b45309';
    banner.textContent = `선택하신 '${{checkedObj.canonical_name}}'은 위치 불명확(${{checkedObj.raw_coord_precision}})으로 지도 표시 제외 대상입니다 (하단 상세 카드 참조).`;
  }} else if (checkedObj && checkedObj.map_eligible) {{
    banner.style.color = '#0f172a';
    banner.textContent = `위치 이동됨: ${{checkedObj.sgg}} ${{checkedObj.canonical_name}} (체크 해제 또는 '부산 전체 보기' 클릭 시 전체 복귀)`;
  }} else {{
    banner.style.color = '#475569';
    banner.textContent = '마커 클릭 시 단지 표기명이 표시되며, 오른쪽 표의 체크박스를 선택하면 해당 아파트 위치로 확대 이동합니다.';
  }}

  // 기본 부산 전체 범위 또는 체크된 단지 중심 확대(zoom 4.2x) 범위 계산
  const baseLonSpan = 0.49, baseLatSpan = 0.33;
  const lonSpan = baseLonSpan / mapZoomFactor;
  const latSpan = baseLatSpan / mapZoomFactor;
  const cLon = mapFocusLon !== null ? mapFocusLon : 129.065;
  const cLat = mapFocusLat !== null ? mapFocusLat : 35.195;
  const minLon = cLon - lonSpan / 2, maxLon = cLon + lonSpan / 2;
  const minLat = cLat - latSpan / 2, maxLat = cLat + latSpan / 2;

  const W = 640, H = 490, pad = 28;
  const projX = lon => pad + ((lon - minLon) / (maxLon - minLon)) * (W - 2*pad);
  const projY = lat => H - pad - ((lat - minLat) / (maxLat - minLat)) * (H - 2*pad);

  let mp = [
    `<defs><clipPath id="map-clip"><rect x="${{pad}}" y="${{pad+18}}" width="${{W-2*pad}}" height="${{H-2*pad-18}}"/></clipPath></defs>`,
    `<rect x="0" y="0" width="${{W}}" height="${{H}}" fill="#eef5fa"/>`,
    `<g clip-path="url(#map-clip)">`
  ];

  const stepLon = mapZoomFactor > 2 ? 0.02 : 0.1;
  const stepLat = mapZoomFactor > 2 ? 0.02 : 0.05;
  for (let gx = Math.floor(minLon*50)/50; gx <= maxLon; gx += stepLon) {{
    const x = projX(gx);
    mp.push(`<line x1="${{x}}" y1="${{pad+18}}" x2="${{x}}" y2="${{H-pad}}" stroke="#dbe7f0"/>`);
  }}
  for (let gy = Math.floor(minLat*50)/50; gy <= maxLat; gy += stepLat) {{
    const y = projY(gy);
    mp.push(`<line x1="${{pad}}" y1="${{y}}" x2="${{W-pad}}" y2="${{y}}" stroke="#dbe7f0"/>`);
  }}
  DB.sggCentroids.forEach(sc => {{
    const sx = projX(sc.lon), sy = projY(sc.lat);
    if (sx >= pad && sx <= W-pad && sy >= pad+18 && sy <= H-pad) {{
      mp.push(`<text x="${{sx}}" y="${{sy}}" text-anchor="middle" font-size="11.5" font-weight="bold" fill="#94a3b8">${{esc(sc.sgg)}}</text>`);
    }}
  }});

  // 회색 최소 마커 -> 청색 0호 -> 적색 잔여량 비례(큰 원 먼저) -> 선택 마커 최상단 순 정렬
  const styledItems = mapItems.map(c => {{
    const isSel = (c.project_uid === checkedComplexUid || c.project_uid === popupComplexUid);
    return {{ c, isSel, st: computeMarkerStyle(c.current_latest_ym_unsold, isSel) }};
  }});
  styledItems.sort((a, b) => (a.st.zOrder - b.st.zOrder) || (b.st.radius - a.st.radius));

  let popupTarget = null;
  styledItems.forEach(({{ c, isSel, st }}) => {{
    const x = projX(c.lon), y = projY(c.lat);
    if (x < pad - 30 || x > W - pad + 30 || y < pad || y > H - pad + 30) return;
    if (c.project_uid === checkedComplexUid) {{
      mp.push(`<circle cx="${{x}}" cy="${{y}}" r="${{st.radius + 7}}" fill="none" stroke="#111827" stroke-width="2.2" stroke-dasharray="4,3"/>`);
    }}
    mp.push(`<circle cx="${{x}}" cy="${{y}}" r="${{st.radius}}" fill="${{st.fill}}" fill-opacity="0.84" stroke="${{st.stroke}}" stroke-width="${{st.strokeW}}" style="cursor:pointer" onclick="onMapMarkerClick('${{c.project_uid}}')">
      <title>${{esc(c.canonical_name)}} (${{st.shortTxt}})</title>
    </circle>`);
    if (c.project_uid === popupComplexUid) {{
      popupTarget = {{ c, st, x, y }};
    }}
  }});

  // 클릭 또는 체크된 마커 위에 단지 표기명 말풍선 팝업 표시
  if (popupTarget) {{
    const labelTxt = popupTarget.c.canonical_name;
    const subTxt = `${{popupTarget.c.sgg}} · ${{popupTarget.st.shortTxt}}`;
    const boxW = Math.min(Math.max(labelTxt.length * 13 + 28, 150), 310);
    const boxH = 42;
    const bx = Math.min(Math.max(popupTarget.x - boxW / 2, pad + 4), W - pad - boxW - 4);
    const by = Math.max(popupTarget.y - popupTarget.st.radius - boxH - 8, pad + 22);
    mp.push(`<g>
      <rect x="${{bx}}" y="${{by}}" width="${{boxW}}" height="${{boxH}}" rx="6" ry="6" fill="#0f172a" fill-opacity="0.93" stroke="#ffffff" stroke-width="1.3"/>
      <text x="${{bx + boxW/2}}" y="${{by + 18}}" text-anchor="middle" font-size="12.5" font-weight="bold" fill="#ffffff">${{esc(labelTxt)}}</text>
      <text x="${{bx + boxW/2}}" y="${{by + 34}}" text-anchor="middle" font-size="10.8" fill="#cbd5e1">${{esc(subTxt)}}</text>
    </g>`);
  }}
  mp.push(`</g>`);

  // 상단 고정 3종 마커 범례
  mp.push(`<rect x="14" y="8" width="${{W-28}}" height="28" rx="5" fill="#ffffff" fill-opacity="0.92" stroke="#cbd5e1"/>`);
  mp.push(`<circle cx="32" cy="22" r="7" fill="#c94a38"/><text x="44" y="26" font-size="11" font-weight="bold" fill="#1e293b">양(+)의 잔여(크기=잔여량)</text>`);
  mp.push(`<circle cx="222" cy="22" r="5.5" fill="#2563eb"/><text x="233" y="26" font-size="11" font-weight="bold" fill="#1e293b">0호 확인(소형)</text>`);
  mp.push(`<circle cx="342" cy="22" r="4" fill="#94a3b8"/><text x="352" y="26" font-size="11" font-weight="bold" fill="#475569">잔여 None(회색 최소)</text>`);
  if (mapZoomFactor > 1.0) {{
    mp.push(`<text x="${{W-24}}" y="26" text-anchor="end" font-size="11" font-weight="bold" fill="#2563eb" style="cursor:pointer" onclick="resetMapFocus()">[전체 지도 복귀]</text>`);
  }}
  document.getElementById('svg-map').innerHTML = mp.join('');
}}

function showComplexDetail(uid) {{
  const c = DB.complexes.find(x => x.project_uid === uid);
  if (!c) return;
  const spark = JSON.parse(c.sparkline_json || '[]');
  let sparkSvg = '';
  if (spark.length > 1) {{
    const sw = 280, sh = 54, mx = Math.max(...spark, 1);
    const pts = spark.map((v, i) => `${{8 + (i/(spark.length-1))*(sw-16)}},${{sh - 8 - (v/mx)*(sh-16)}}`).join(' ');
    sparkSvg = `<svg viewBox="0 0 ${{sw}} ${{sh}}" style="max-width:280px;height:54px;margin:6px 0;"><polyline fill="none" stroke="#c94a38" stroke-width="2.2" points="${{pts}}"/></svg>`;
  }}
  document.getElementById('complex-detail-panel').innerHTML = `
    <div class="badge ${{c.map_eligible ? 'b-navy' : 'b-warn'}}">${{esc(c.map_status)}}</div>
    <h3 style="margin:8px 0 4px;font-size:18px;">${{esc(c.canonical_name)}}</h3>
    <div><strong>위치:</strong> ${{esc(c.sgg)}} ${{esc(c.emd)}} ${{esc(c.address_detail)}} ${{c.nearest_station_name ? '(최근접역: '+esc(c.nearest_station_name)+' '+fmt(c.nearest_station_dist_m)+'m)' : ''}}</div>
    <div><strong>시공·유형:</strong> ${{esc(c.builder || '—')}} · ${{esc(c.housing_type_check)}} · ${{esc(c.latest_completion_status)}}(${{esc(c.latest_completion_ym || '미상')}})</div>
    <div><strong>공급 및 잔여:</strong> 총 공급 ${{fmt(c.total_supply)}}호 · 최대 관측 미분양 ${{fmt(c.max_unsold)}}호 · 최신월 잔여 <strong>${{c.current_latest_ym_unsold===null ? '미관측('+esc(c.tracking_status)+')' : fmt(c.current_latest_ym_unsold)+'호'}}</strong></div>
    <div><strong>관측 기간(${{c.observed_months_count}}개월):</strong> <code>${{esc(c.unsold_trajectory_note)}}</code></div>
    ${{sparkSvg}}
    <div><strong>주택형별 내역:</strong> ${{esc(c.unit_types_summary || '단일·미세분')}}</div>
    <div style="margin-top:6px;"><strong>분양가 비교군:</strong> ${{esc(c.comparator_summary)}}<br/>
      공고 당시 주변 시세차: <strong>${{fmtSign(c.launch_premium_median_pct, 2, '%')}}</strong> · 최신 시세차: <strong>${{fmtSign(c.current_premium_median_pct, 2, '%')}}</strong>
    </div>
    <div style="margin-top:8px;"><strong>공식 출처:</strong> <a href="${{esc(c.source_url)}}" target="_blank" rel="noopener">부산시 ${{esc(c.source_ym)}} 공표 원표 (${{esc(c.source_sheet)}})</a></div>
  `;
}}

/* 4. 가격 분석 탭 */
function renderPriceTab() {{
  const reg = DB.nextRegimes.filter(r => r.grouping_type === '전체미분양_수준별' && (r.horizon_months === 6 || r.horizon_months === 12));
  document.getElementById('tbody-next-regimes').innerHTML = reg.map(r => `<tr>
    <td class="left">${{esc(r.regime)}}</td>
    <td>${{r.horizon_months}}개월</td>
    <td>${{fmt(r.zero_supply_month_share_pct, 1)}}</td>
    <td>${{fmtSign(r.pooled_launch_premium_median_pct, 2)}}</td>
    <td><strong>${{fmt(r.pooled_rank1_comp_weighted, 2)}}</strong></td>
    <td>${{fmt(r.pooled_shortfall_unit_share_pct, 1)}}</td>
  </tr>`).join('');

  // 다음 분양 6개월 SVG 차트
  const r6 = reg.filter(r => r.horizon_months === 6);
  const svgN = document.getElementById('svg-next-supply');
  let np = [];
  const lbls = ['저미분양(<2/천호)', '중간(2~10/천호)', '고미분양(≥10/천호)'];
  r6.forEach((r, i) => {{
    const x = 65 + i * 165;
    const hComp = (Number(r.pooled_rank1_comp_weighted || 0) / 8.0) * 180;
    const hShort = (Number(r.pooled_shortfall_unit_share_pct || 0) / 100.0) * 180;
    np.push(`<rect x="${{x}}" y="${{225-hComp}}" width="42" height="${{hComp}}" fill="#24476e"/>`);
    np.push(`<text x="${{x+21}}" y="${{219-hComp}}" text-anchor="middle" font-size="11" font-weight="bold" fill="#24476e">${{fmt(r.pooled_rank1_comp_weighted,2)}}배</text>`);
    np.push(`<rect x="${{x+48}}" y="${{225-hShort}}" width="42" height="${{hShort}}" fill="#c94a38"/>`);
    np.push(`<text x="${{x+69}}" y="${{219-hShort}}" text-anchor="middle" font-size="11" font-weight="bold" fill="#c94a38">${{fmt(r.pooled_shortfall_unit_share_pct,1)}}%</text>`);
    np.push(`<text x="${{x+45}}" y="248" text-anchor="middle" font-size="11.5" font-weight="bold" fill="#1e293b">${{lbls[i] || r.regime}}</text>`);
  }});
  np.push(`<line x1="40" y1="225" x2="535" y2="225" stroke="#334155"/>`);
  np.push(`<rect x="45" y="14" width="11" height="11" fill="#24476e"/><text x="61" y="24" font-size="11.5" font-weight="bold">향후 6개월 공급가중 1순위 경쟁률(배)</text>`);
  np.push(`<rect x="295" y="14" width="11" height="11" fill="#c94a38"/><text x="311" y="24" font-size="11.5" font-weight="bold">1순위 미달 주택형 비율(%)</text>`);
  svgN.innerHTML = np.join('');

  // 민감도 표 및 SVG
  document.getElementById('tbody-sensitivity').innerHTML = DB.sensitivity.map(s => `<tr>
    <td class="left">${{esc(s.spec_label)}}</td>
    <td>${{s.total_events}}(${{s.matched_events}})</td>
    <td>${{fmtSign(s.rone_diff_3m_median_pp, 2, '%p')}}</td>
    <td><strong>${{fmtSign(s.rone_diff_6m_median_pp, 2, '%p')}}</strong></td>
    <td>${{fmtSign(s.rone_diff_12m_median_pp, 2, '%p')}}</td>
    <td class="neg">${{fmtSign(s.vol_yoy_diff_6m_median_pp, 2, '%p')}}</td>
  </tr>`).join('');

  const svgS = document.getElementById('svg-sensitivity');
  let sp = [`<line x1="290" y1="36" x2="290" y2="248" stroke="#334155"/>`];
  const sShort = ['주기준(구군 상위10%)', '민감도1(구군 상위20%)', '민감도2(풀링 상위10%)', '민감도3(풀링 상위20%)'];
  DB.sensitivity.forEach((s, i) => {{
    const y = 52 + i * 50;
    const v6 = Number(s.rone_diff_6m_median_pp || 0);
    const vRep = Number(s.repeat_diff_6m_median_pp || 0);
    const w6 = Math.abs(v6) * 160;
    const wRep = Math.abs(vRep) * 160;
    sp.push(`<text x="175" y="${{y+14}}" text-anchor="end" font-size="11.5" font-weight="bold" fill="#1e293b">${{sShort[i]}}</text>`);
    sp.push(`<rect x="${{v6>=0?290:290-w6}}" y="${{y}}" width="${{Math.max(w6,2)}}" height="13" fill="#24476e"/>`);
    sp.push(`<text x="${{v6>=0?296+w6:284-w6}}" y="${{y+11}}" text-anchor="${{v6>=0?'start':'end'}}" font-size="10.5" font-weight="bold" fill="#24476e">R-ONE ${{fmtSign(v6,2,'%p')}}</text>`);
    sp.push(`<rect x="${{vRep>=0?290:290-wRep}}" y="${{y+16}}" width="${{Math.max(wRep,2)}}" height="13" fill="#1f6f78"/>`);
    sp.push(`<text x="${{vRep>=0?296+wRep:284-wRep}}" y="${{y+27}}" text-anchor="${{vRep>=0?'start':'end'}}" font-size="10.5" font-weight="bold" fill="#1f6f78">반복거래 ${{fmtSign(vRep,2,'%p')}}</text>`);
  }});
  sp.push(`<text x="290" y="24" text-anchor="middle" font-size="12" font-weight="bold">급증 기준 변경 시 6개월 후 비교군 대비 가격지수 격차 중앙값(%p)</text>`);
  svgS.innerHTML = sp.join('');

  document.getElementById('tbody-surges').innerHTML = DB.surgeEvents.map(e => `<tr>
    <td class="left"><strong>${{esc(e.sgg)}}</strong></td>
    <td class="left"><code>${{esc(e.event_ym)}}</code></td>
    <td>+${{fmt(e.d3_unsold_per_1k_at_start, 2)}}</td>
    <td>${{fmt(e.unsold_at_start)}}</td>
    <td class="left">${{esc(e.comparators || e.comparator_status)}}</td>
    <td>${{fmtSign(e.pre6_rone_chg_pct, 2, '%')}}</td>
    <td>${{fmtSign(e.comp_pre6_rone_chg_pct, 2, '%')}}</td>
    <td>${{fmtSign(e.rone_diff_3m_pp, 2, '%p')}}</td>
    <td>${{e.rone_chg_6m_pct===null ? '—' : fmtSign(e.rone_chg_6m_pct,2,'%') + ' (' + fmtSign(e.rone_diff_6m_pp,2,'%p') + ')'}}</td>
    <td>${{e.rone_chg_12m_pct===null ? '—' : fmtSign(e.rone_chg_12m_pct,2,'%') + ' (' + fmtSign(e.rone_diff_12m_pp,2,'%p') + ')'}}</td>
    <td>${{fmtSign(e.repeat_diff_6m_pp, 2, '%p')}}</td>
    <td>${{fmtSign(e.vol_yoy_diff_6m_pp, 2, '%p')}}</td>
  </tr>`).join('');

  document.getElementById('tbody-dong').innerHTML = DB.dongTrajectories.map(d => `<tr>
    <td class="left">${{esc(d.case)}}</td>
    <td class="left">${{esc(d.complex_role)}}</td>
    <td class="left"><strong>${{esc(d.complex_name)}}</strong></td>
    <td><strong>${{fmt(d.valid_dedup_trades_2021_202610)}}</strong></td>
    <td>${{fmt(d.repeat_cell_trades)}}</td>
    <td class="left">${{esc(d.public_unsold_match_status)}}</td>
    <td>${{d.unsold_202610_units===null?'—':fmt(d.unsold_202610_units)}}</td>
    <td>${{fmt(d.median_per_sqm_2023H2, 1)}}</td>
    <td>${{fmt(d.median_per_sqm_2024H2, 1)}}</td>
    <td>${{fmt(d.median_per_sqm_2025H2, 1)}}</td>
    <td>${{fmt(d.median_per_sqm_2026_05_10, 1)}}</td>
    <td class="${{(d.chg_2024H2_to_2026_pct||0)>0?'pos':(d.chg_2024H2_to_2026_pct||0)<0?'neg':''}}">${{fmtSign(d.chg_2024H2_to_2026_pct, 2, '%')}}</td>
  </tr>`).join('');
}}

/* CSV 및 블로그용 고해상도 PNG 내보내기 */
function exportObjectsToCsv(rows, filename) {{
  if (!rows || !rows.length) return;
  const cols = Object.keys(rows[0]);
  const csvLines = [cols.join(',')];
  rows.forEach(r => {{
    csvLines.push(cols.map(k => {{
      const v = r[k] === null || r[k] === undefined ? '' : String(r[k]);
      return '"' + v.replace(/"/g, '""') + '"';
    }}).join(','));
  }});
  const blob = new Blob(['\\uFEFF' + csvLines.join('\\r\\n')], {{type: 'text/csv;charset=utf-8;'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
}}

function downloadCsv(key) {{
  exportObjectsToCsv(DB[key], `busan_${{key}}_${{DB.header.latest_ym}}.csv`);
}}

function exportSvgToPng(svgId, filename) {{
  const svgEl = document.getElementById(svgId);
  const vb = svgEl.viewBox.baseVal;
  const scale = 2.6; // 약 2700px 폭 블로그용 고해상도 렌더링
  const canvas = document.createElement('canvas');
  canvas.width = vb.width * scale;
  canvas.height = vb.height * scale;
  const ctx = canvas.getContext('2d');
  const xml = new XMLSerializer().serializeToString(svgEl);
  const img = new Image();
  img.onload = () => {{
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const a = document.createElement('a');
    a.href = canvas.toDataURL('image/png');
    a.download = filename;
    a.click();
  }};
  img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(xml);
}}

renderCityChart();
initDistrictControls();
initComplexControls();
renderPriceTab();
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
