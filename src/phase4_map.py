"""4단계 공개 단지 지도 마커 스타일 산식 및 Folium 실제 지도 HTML 생성 모듈.

왜 별도 모듈로 분리했는가:
1. 마커 크기·색상 규칙(양의 잔여량 비례 크기, 0호는 소형 청색, 잔여량 None은 회색 최소 크기)을
   단일 순수 함수(compute_map_marker_style)로 관리하여 Streamlit 지도, 자체 HTML 지도, 자동화 테스트가
   100% 동일한 시각 규칙을 검증·공유하도록 하기 위함이다.
2. 오른쪽 표에서 체크한 단지의 좌표로 즉시 이동(zoom=16 포커스)하고 단지표기명 팝업을 자동 오픈하는
   실제 도로명/지형 타일 지도(Folium/Leaflet) 렌더링 책임을 깔끔하게 격리한다.
"""
from __future__ import annotations

import html
import math
from typing import Any

import folium
import pandas as pd

BUSAN_DEFAULT_CENTER: tuple[float, float] = (35.1796, 129.0756)
BUSAN_DEFAULT_ZOOM: int = 11
SELECTED_FOCUS_ZOOM: int = 16

NONE_MARKER_COLOR = "#94A3B8"      # 회색 (잔여량 None: 과거 공개 후 이탈·미관측)
NONE_MARKER_STROKE = "#64748B"
NONE_MARKER_RADIUS = 4.5           # 가장 작은 크기

ZERO_MARKER_COLOR = "#2563EB"      # 청색 (최신월 잔여 0호 확인)
ZERO_MARKER_STROKE = "#1D4ED8"
ZERO_MARKER_RADIUS = 6.5

ACTIVE_MARKER_COLOR = "#C94A38"    # 코랄/적색 (양의 잔여 물량 보유)
ACTIVE_MARKER_STROKE = "#991B1B"
ACTIVE_MIN_BASE_RADIUS = 8.0
ACTIVE_MAX_RADIUS = 25.0


def compute_map_marker_style(
    unsold_val: int | float | None,
    *,
    is_selected: bool = False,
) -> dict[str, Any]:
    """최신월 잔여량(current_latest_ym_unsold)에 따른 지도 마커 반지름(px)·색상·그리기 순서를 계산한다.

    규칙:
    - 잔여량이 None(결측/표 이탈)인 곳: 회색(#94A3B8) + 전체 마커 중 가장 작은 크기(4.5px).
    - 잔여량이 0호인 곳: 청색(#2563EB) + 소형 크기(6.5px, None 회색보다 큼).
    - 잔여량이 양수(>0)인 곳: 적색(#C94A38) + 잔여 세대수 제곱근에 비례하여 단조 증가(8.0 + sqrt(n)*1.55, 최대 25px).
    """
    if unsold_val is None or pd.isna(unsold_val):
        category = "none"
        radius = NONE_MARKER_RADIUS
        fill_color = NONE_MARKER_COLOR
        stroke_color = NONE_MARKER_STROKE
        fill_opacity = 0.72
        z_order = 1
        status_short = "잔여 미관측(None)"
    else:
        u_int = int(unsold_val)
        if u_int <= 0:
            category = "zero"
            radius = ZERO_MARKER_RADIUS
            fill_color = ZERO_MARKER_COLOR
            stroke_color = ZERO_MARKER_STROKE
            fill_opacity = 0.82
            z_order = 2
            status_short = "잔여 0호 확인"
        else:
            category = "active"
            radius = round(min(ACTIVE_MIN_BASE_RADIUS + math.sqrt(u_int) * 1.55, ACTIVE_MAX_RADIUS), 2)
            fill_color = ACTIVE_MARKER_COLOR
            stroke_color = ACTIVE_MARKER_STROKE
            fill_opacity = 0.86
            z_order = 3
            status_short = f"잔여 {u_int:,}호"

    if is_selected:
        stroke_color = "#111827"
        stroke_weight = 3.5
        z_order = 10
    else:
        stroke_weight = 1.3

    return {
        "category": category,
        "radius": radius,
        "fill_color": fill_color,
        "stroke_color": stroke_color,
        "stroke_weight": stroke_weight,
        "fill_opacity": fill_opacity,
        "z_order": z_order,
        "status_short": status_short,
    }


def build_folium_complex_map_html(
    map_df: pd.DataFrame,
    *,
    selected_uid: str | None = None,
) -> str:
    """정밀 좌표 확인 사업장(map_eligible=True)을 실제 도로 지도(Folium/OpenStreetMap)로 렌더링한 HTML을 반환한다.

    - 각 마커 클릭 시 간단하고 선명하게 '단지 표기명'(+ 잔여 요약 1줄) 팝업을 표시한다.
    - 오른쪽 표에서 특정 단지를 체크해 selected_uid가 전달되면 해당 아파트 좌표로 즉시 이동(zoom=16)하고
      강조 링과 함께 단지 표기명 팝업을 자동으로 열어 보여준다.
    """
    center_lat, center_lon = BUSAN_DEFAULT_CENTER
    zoom = BUSAN_DEFAULT_ZOOM

    if selected_uid and not map_df.empty:
        hit = map_df[map_df["project_uid"] == selected_uid]
        if not hit.empty:
            r0 = hit.iloc[0]
            center_lat = float(r0["lat"])
            center_lon = float(r0["lon"])
            zoom = SELECTED_FOCUS_ZOOM

    fmap = folium.Map(
        location=[center_lat, center_lon],
        zoom_start=zoom,
        tiles="OpenStreetMap",
        control_scale=True,
    )

    if map_df.empty:
        return fmap.get_root().render()

    # 회색 최소 마커 -> 0호 마커 -> 양의 잔여(큰 원 아래, 작은 원 위) -> 선택된 단지(최상단) 순으로 렌더링해 클릭 가림 방지
    records: list[tuple[tuple[int, float], dict[str, Any], dict[str, Any], bool]] = []
    for rec in map_df.to_dict("records"):
        is_sel = bool(selected_uid and rec.get("project_uid") == selected_uid)
        style = compute_map_marker_style(rec.get("current_latest_ym_unsold"), is_selected=is_sel)
        # 양의 잔여(z_order=3) 내부에서는 반지름이 큰 원을 먼저 그려 작은 원이 위에 올라오게 함
        sort_key = (style["z_order"], -style["radius"] if not is_sel else 999.0)
        records.append((sort_key, rec, style, is_sel))

    records.sort(key=lambda x: x[0])

    for _, rec, style, is_sel in records:
        lat = float(rec["lat"])
        lon = float(rec["lon"])
        cname = html.escape(str(rec.get("canonical_name") or ""))
        sgg = html.escape(str(rec.get("sgg") or ""))
        sub_txt = html.escape(style["status_short"])

        # 선택된 아파트는 외곽 포커스 링을 먼저 추가해 위치 이동 후 한눈에 식별되게 한다
        if is_sel:
            folium.CircleMarker(
                location=[lat, lon],
                radius=style["radius"] + 6.0,
                color="#111827",
                weight=2.2,
                dash_array="4,4",
                fill=False,
            ).add_to(fmap)

        popup_html = (
            '<div style="font-family:\'Malgun Gothic\',sans-serif;font-size:13px;'
            'line-height:1.4;white-space:nowrap;padding:2px 4px;">'
            f'<strong style="color:#0f172a;">{cname}</strong>'
            f'<div style="font-size:11.5px;color:#475569;margin-top:2px;">{sgg} · {sub_txt}</div>'
            "</div>"
        )

        folium.CircleMarker(
            location=[lat, lon],
            radius=style["radius"],
            color=style["stroke_color"],
            weight=style["stroke_weight"],
            fill=True,
            fill_color=style["fill_color"],
            fill_opacity=style["fill_opacity"],
            popup=folium.Popup(popup_html, max_width=300, show=is_sel),
            tooltip=cname,
        ).add_to(fmap)

    return fmap.get_root().render()
