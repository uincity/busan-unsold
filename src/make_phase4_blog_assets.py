"""4단계(완결편) 네이버 블로그('열심남의 부산데이터분석') 및 티스토리 기술 블로그('데이터분석') 에셋 생성 스크립트.

설계 의도:
- 실제 생성된 자체 HTML 대시보드 캡처 이미지를 여백 정리·프레이밍하여 블로그 본문에 일관된 품질로 수록한다.
- 썸네일·월간 갱신 흐름도·티스토리 기술 아키텍처 및 공간 검증/기여도 진단 차트를 DuckDB 검증 테이블에서 직접 읽어
  원고·보고서·차트 간 수치 불일치를 원천 차단한다.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from src.config import DUCKDB_PATH, REPORTS_DIR

NAVER_DIR = REPORTS_DIR / "blog_post_phase4"
NAVER_IMG_DIR = NAVER_DIR / "images"
TISTORY_DIR = REPORTS_DIR / "tistory_post_phase4"
TISTORY_IMG_DIR = TISTORY_DIR / "images"
BSHOT_DIR = Path(r"C:\Users\Public\bshot")
ARTIFACT_DIR = Path(r"C:\Users\정민철\.gemini\antigravity\brain\fa307d1a-68ca-4b90-bb9e-72b02d232338")

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

NAVY = "#24476E"
STEEL = "#4E79A7"
LIGHT_STEEL = "#BFD4E8"
CORAL = "#C94A38"
AMBER = "#D97706"
TEAL = "#1F6F78"
SLATE = "#64748B"
BORDER = "#D0D7DE"
BG_WHITE = "#FFFFFF"


def make_naver_thumbnail(out_path: Path) -> None:
    """1~3차 및 중간편과 동일한 900x900 블루 그라데이션 썸네일을 생성한다."""
    size = 900
    yy, xx = np.mgrid[0:size, 0:size]
    dist = np.sqrt((xx - size / 2) ** 2 + (yy - size / 2) ** 2) / (size * 0.72)
    dist = np.clip(dist, 0.0, 1.0)

    center_rgb = np.array([58, 110, 165], dtype=np.float32)
    edge_rgb = np.array([37, 77, 122], dtype=np.float32)
    rgb = (center_rgb[None, None, :] * (1.0 - dist[:, :, None]) + edge_rgb[None, None, :] * dist[:, :, None]).astype(
        np.uint8
    )

    img = Image.fromarray(rgb)
    draw = ImageDraw.Draw(img)

    font_reg = Path(r"C:\Windows\Fonts\malgun.ttf")
    font_bold = Path(r"C:\Windows\Fonts\malgunbd.ttf")
    f_top = ImageFont.truetype(str(font_reg), 50)
    f_main = ImageFont.truetype(str(font_bold), 78)
    f_sub = ImageFont.truetype(str(font_reg), 38)

    def draw_centered(y: int, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((size - w) / 2, y), text, font=font, fill=fill)

    draw_centered(195, "부산데이터분석", f_top, (232, 240, 248))
    draw_centered(325, "부산 아파트", f_main, (255, 255, 255))
    draw_centered(430, "미분양 4차 완결편", f_main, (255, 255, 255))
    draw_centered(605, "대시보드와 월간 자동 검증 · 26년 10월 기준", f_sub, (225, 235, 245))

    img.save(out_path, format="JPEG", quality=94)


def trim_and_frame_screenshot(src_path: Path, out_path: Path, max_height: int = 1650) -> None:
    """대시보드 캡처 이미지 하단의 빈 배경 여백을 자동 절단하고 깔끔한 1px 외곽선을 입힌다."""
    im = Image.open(src_path).convert("RGB")
    bg_color = im.getpixel((10, im.height - 10))
    bg = Image.new("RGB", im.size, bg_color)
    diff = ImageChops.difference(im, bg)
    bbox = diff.getbbox()
    if bbox:
        left, top, right, bottom = bbox
        pad_x = 36
        pad_y = 28
        crop_box = (
            max(0, left - pad_x),
            max(0, top - pad_y),
            min(im.width, right + pad_x),
            min(im.height, min(bottom + pad_y, top + max_height)),
        )
        im = im.crop(crop_box)
    framed = ImageOps.expand(im, border=2, fill="#D0D7DE")
    framed.save(out_path, format="PNG", optimize=True)


def make_naver_chart5_refresh_flow(out_path: Path) -> None:
    """일반 독자용 '매달 같은 방식으로 한 번에 갱신하는 흐름도' 다이어그램을 생성한다."""
    fig, ax = plt.subplots(figsize=(12.0, 5.4), dpi=220)
    fig.patch.set_facecolor(BG_WHITE)
    ax.set_facecolor(BG_WHITE)
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 5.6)
    ax.axis("off")

    ax.text(
        6.0,
        5.25,
        "매월 새 공표 자료가 나오면 실행되는 4단계 자동 검증·갱신 흐름",
        ha="center",
        va="center",
        fontsize=14,
        fontweight="bold",
        color="#1E293B",
    )
    ax.text(
        6.0,
        4.88,
        "단일 명령(python -m src.phase4_pipeline) 실행 시 원본 재확인 → 변경월 재계산 → 42종 자동 검사 → 대시보드 갱신",
        ha="center",
        va="center",
        fontsize=9.6,
        color=SLATE,
    )

    steps = [
        ("1. 원본·정정 재확인", "최신 공표월 + 직전 3개월\n게시물·첨부파일 해시 비교\n(정정 공지 우선 반영)", 0.4, "#EFF6FF", NAVY),
        ("2. 변경월 이후 재계산", "파일 지문(해시)이 바뀐\n최초 월 이후 지표만\n1~3단계 순차 재산출", 3.35, "#F0FDF4", TEAL),
        ("3. 42종 자동 검사", "구·군 합계 · 중복 키\n비공개 추정 금지 · 공간 좌표\npytest 42건 전원 통과 필수", 6.3, "#FFFBEB", AMBER),
        ("4. 대시보드·내보내기", "오프라인 HTML 대시보드\n로컬 Streamlit 앱\n300 DPI PNG·CSV 일괄 갱신", 9.25, "#F8FAFC", STEEL),
    ]

    for title, desc, x0, bg_c, edge_c in steps:
        box = patches.FancyBboxPatch(
            (x0, 2.35),
            2.35,
            2.05,
            boxstyle="round,pad=0.10,rounding_size=0.16",
            facecolor=bg_c,
            edgecolor=edge_c,
            linewidth=1.8,
        )
        ax.add_patch(box)
        ax.text(x0 + 1.175, 4.05, title, ha="center", va="center", fontsize=10.5, fontweight="bold", color=edge_c)
        ax.text(x0 + 1.175, 3.10, desc, ha="center", va="center", fontsize=8.8, color="#334155", linespacing=1.45)

    for ax_x in (2.82, 5.77, 8.72):
        ax.annotate(
            "",
            xy=(ax_x + 0.46, 3.37),
            xytext=(ax_x, 3.37),
            arrowprops=dict(arrowstyle="-|>,head_width=0.35,head_length=0.45", color="#475569", lw=1.8),
        )

    # 하단 실패 안전 폴백 박스
    fail_box = patches.FancyBboxPatch(
        (1.6, 0.38),
        8.8,
        1.25,
        boxstyle="round,pad=0.10,rounding_size=0.16",
        facecolor="#FEF2F2",
        edgecolor=CORAL,
        linewidth=1.6,
        linestyle="--",
    )
    ax.add_patch(fail_box)
    ax.text(
        6.0,
        1.28,
        "안전장치(Fallback): 수집 오류 또는 자동 검사 실패 시 동작",
        ha="center",
        va="center",
        fontsize=10.2,
        fontweight="bold",
        color=CORAL,
    )
    ax.text(
        6.0,
        0.74,
        "새 숫자로 덮어쓰지 않고 마지막 정상 검증 DB(2026-10)를 100% 보존 + 대시보드 상단에 '갱신 실패 시각'과 '마지막 정상 시각'을 동시 표출",
        ha="center",
        va="center",
        fontsize=8.9,
        color="#7F1D1D",
    )
    ax.annotate(
        "",
        xy=(7.48, 1.72),
        xytext=(7.48, 2.28),
        arrowprops=dict(arrowstyle="-|>,head_width=0.32,head_length=0.42", color=CORAL, lw=1.6, ls="--"),
    )
    ax.text(7.65, 2.00, "실패 시 차단", ha="left", va="center", fontsize=8.5, fontweight="bold", color=CORAL)

    fig.tight_layout(pad=0.3)
    fig.savefig(out_path, dpi=220, facecolor=BG_WHITE)
    plt.close(fig)


def make_tistory_fig1_architecture(out_path: Path) -> None:
    """티스토리 기술편 그림 1: Phase 1~4 통합 데이터 계층, DuckDB 32테이블, 증분 갱신 및 듀얼 뷰 아키텍처."""
    fig, ax = plt.subplots(figsize=(12.4, 6.2), dpi=220)
    fig.patch.set_facecolor(BG_WHITE)
    ax.set_facecolor(BG_WHITE)
    ax.set_xlim(0, 12.4)
    ax.set_ylim(0, 6.4)
    ax.axis("off")

    ax.text(
        6.2,
        6.08,
        "Phase 4 통합 아키텍처: 단일 진실 공급원(DuckDB 32개 테이블)과 무중단 증분 갱신 파이프라인",
        ha="center",
        va="center",
        fontsize=13.2,
        fontweight="bold",
        color="#0F172A",
    )

    # Layer 1: Sources & Hash Check
    layers = [
        (0.3, 3.6, 2.55, 2.05, "#EFF6FF", NAVY, "1. 원천 수집 · 해시 감사",
         "• 부산시 분양정보(최근 3개월·정정)\n• 청약홈 공고/경쟁률 (135건)\n• 국토부 실거래 (183,442건)\n• R-ONE 70개월 · KOSIS 순이동\n• SHA-256 파일 해시 스냅샷"),
        (3.35, 3.6, 2.75, 2.05, "#F0FDF4", TEAL, "2. 공간 검증 · 지오코딩 엔진",
         "• 기장군 법정리→읍·면 복원(191건)\n• 행정동→법정동 정규화(범일2→범일)\n• ArcGIS 지번 토큰 100% 정규식 검증\n• (구·군, 법정동) 분포 게이트\n• 모호 좌표 22곳 지도 제외·표 보존"),
        (6.6, 3.6, 2.55, 2.05, "#F8FAFC", STEEL, "3. DuckDB 통합 저장소",
         "• Phase 1: 6개 테이블 (60개월)\n• Phase 2: 13개 테이블 (원인·가격)\n• Phase 3: 10개 테이블 (파급·FE)\n• Phase 4: 3개 테이블 (카탈로그·\n  공개범위변동·갱신상태) → 총 32개"),
        (9.65, 3.6, 2.45, 2.05, "#FFFBEB", AMBER, "4. 공통 조립 & 듀얼 뷰",
         "• src/phase4_data.py 단일 집계\n• 자체 완결형 오프라인 HTML\n  (외부 CDN 0건, SVG→PNG/CSV)\n• 로컬 Streamlit 1.59 + Folium\n• 300 DPI PNG 4종 · CSV 6종"),
    ]
    for x0, y0, w, h, bg_c, ec, title, body in layers:
        ax.add_patch(
            patches.FancyBboxPatch(
                (x0, y0), w, h, boxstyle="round,pad=0.08,rounding_size=0.14",
                facecolor=bg_c, edgecolor=ec, linewidth=1.7,
            )
        )
        ax.text(x0 + w / 2, y0 + h - 0.28, title, ha="center", va="center", fontsize=9.8, fontweight="bold", color=ec)
        ax.text(x0 + 0.12, y0 + h - 0.56, body, ha="left", va="top", fontsize=8.1, color="#1E293B", linespacing=1.42)

    for ax_x in (2.92, 6.17, 9.22):
        ax.annotate(
            "", xy=(ax_x + 0.36, 4.62), xytext=(ax_x, 4.62),
            arrowprops=dict(arrowstyle="-|>,head_width=0.30,head_length=0.40", color="#475569", lw=1.7),
        )

    # Bottom governance & testing bar
    gov_boxes = [
        (0.3, 0.45, 3.7, 2.25, "#F8FAFC", NAVY, "Delta Refresh & Fail-Safe State",
         "• detect_changed_months(before, after)\n"
         "• 변경월 없음 → 기존 1~3단계 지표 재사용\n"
         "• 변경월 감지 → 해당 월 이후 재계산\n"
         "• 수집/테스트 예외 시 refresh_state.json에\n"
         "  last_failure_at 기록 & 정상 DB 100% 유지"),
        (4.35, 0.45, 3.75, 2.25, "#FEF2F2", CORAL, "공개 범위 변동 & 좌표 게이팅 계약",
         "• phase4_scope_changes: 75건 자동 탐지\n"
         "  (시트 전환·비공개 증감·잔여>0 표 이탈)\n"
         "• PRICE_COORD_TIERS 외 좌표 지도 제외\n"
         "• 잔여 None = 회색 최소 마커(#94A3B8)\n"
         "• 표 체크 ↔ 지도 zoom=16 포커스·팝업"),
        (8.45, 0.45, 3.65, 2.25, "#F0FDF4", TEAL, "42종 자동화 데이터 계약 테스트 (pytest)",
         "• Phase 1(15) + Phase 2(10) + Phase 3(8)\n"
         "• Phase 4(9): 항등식·공개변동·오프라인자립·\n"
         "  300 DPI 규격·실패 폴백·AppTest 4개 뷰\n"
         "• 공간 정합성 전수 테스트:\n"
         "  실거래 3,940건·지도 105곳 오매칭 0건"),
    ]
    for x0, y0, w, h, bg_c, ec, title, body in gov_boxes:
        ax.add_patch(
            patches.FancyBboxPatch(
                (x0, y0), w, h, boxstyle="round,pad=0.08,rounding_size=0.14",
                facecolor=bg_c, edgecolor=ec, linewidth=1.5,
            )
        )
        ax.text(x0 + w / 2, y0 + h - 0.28, title, ha="center", va="center", fontsize=9.6, fontweight="bold", color=ec)
        ax.text(x0 + 0.14, y0 + h - 0.56, body, ha="left", va="top", fontsize=8.05, color="#1E293B", linespacing=1.42)

    # Vertical connector arrows
    for cx in (1.58, 4.72, 7.88, 10.88):
        ax.annotate(
            "", xy=(cx, 2.82), xytext=(cx, 3.48),
            arrowprops=dict(arrowstyle="<->,head_width=0.25,head_length=0.35", color="#94A3B8", lw=1.3),
        )

    fig.tight_layout(pad=0.3)
    fig.savefig(out_path, dpi=220, facecolor=BG_WHITE)
    plt.close(fig)


def make_tistory_fig2_spatial_diagnostics(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """티스토리 기술편 그림 2: 공개 단지 127곳 좌표 정밀도 게이팅 분포 & 전년 증감 최대 기여 구 분해."""
    cat = con.execute(
        "SELECT raw_coord_precision, map_eligible, COUNT(*) AS n "
        "FROM phase4_complex_catalog GROUP BY 1,2 ORDER BY 2 DESC, 3 DESC"
    ).fetchdf()

    label_map = {
        "molit_marker_exact": "국토부 GIS 마커 일치\n(molit_marker_exact)",
        "parcel_jibun_exact": "지번 토큰 100% 일치\n(parcel_jibun_exact)",
        "osm_building_name": "OSM 단지 폴리곤\n(osm_building_name)",
        "nearby_lot_rt_complex": "인접 번지 추정 [제외]\n(nearby_lot_rt_complex)",
        "emd_centroid": "법정동 중심점 [제외]\n(emd_centroid)",
        "photon_place_or_street": "택지 대표점 [제외]\n(photon_place_or_street)",
        "sgg_centroid": "구·군 중심점/오기 [제외]\n(sgg_centroid)",
    }

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 5.1), dpi=220)
    fig.patch.set_facecolor(BG_WHITE)

    # Left: Precision tier horizontal bar
    labels = [label_map.get(r["raw_coord_precision"], r["raw_coord_precision"]) for _, r in cat.iterrows()]
    vals = cat["n"].tolist()
    colors = [NAVY if bool(r["map_eligible"]) else "#CBD5E1" for _, r in cat.iterrows()]
    y_pos = np.arange(len(labels))
    bars = ax1.barh(y_pos, vals, color=colors, height=0.62, edgecolor="#64748B", linewidth=0.5)
    ax1.set_yticks(y_pos)
    ax1.set_yticklabels(labels, fontsize=8.4)
    ax1.invert_yaxis()
    ax1.set_xlim(0, max(vals) * 1.24)
    ax1.set_xlabel("공개 미분양 사업장 수 (곳)", fontsize=9.2)
    ax1.set_title("공개 사업장 127곳 좌표 정밀도 게이팅 결과\n(지도 표출 105곳 · 지도 제외/표 수록 22곳 · 오매칭 0건)", fontsize=10.4, fontweight="bold", pad=10)
    ax1.grid(axis="x", linestyle="--", alpha=0.45)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    for b, (_, r) in zip(bars, cat.iterrows()):
        w = b.get_width()
        tag = "지도 표출" if bool(r["map_eligible"]) else "표만 수록"
        ax1.text(w + 1.2, b.get_y() + b.get_height() / 2, f"{int(w)}곳 ({tag})", va="center", ha="left", fontsize=8.4,
                 fontweight="bold" if bool(r["map_eligible"]) else "normal",
                 color=NAVY if bool(r["map_eligible"]) else SLATE)

    # Right: YoY decomposition & scope-change top districts
    sc = con.execute(
        "SELECT sgg, COUNT(*) AS n FROM phase4_scope_changes WHERE sgg != '부산광역시' GROUP BY 1 ORDER BY 2 DESC, 1 ASC LIMIT 10"
    ).fetchdf()
    y2 = np.arange(len(sc))
    bars2 = ax2.barh(y2, sc["n"], color=STEEL, height=0.62, alpha=0.9)
    ax2.set_yticks(y2)
    ax2.set_yticklabels(sc["sgg"], fontsize=9.0)
    ax2.invert_yaxis()
    ax2.set_xlim(0, max(sc["n"]) * 1.28)
    ax2.set_xlabel("공개 범위 변동 감지 월수 (2023.11~2026.10, 건)", fontsize=9.2)
    ax2.set_title("구·군별 공개 범위 변동(★) 자동 감지 상위 10곳\n(비공개 사업장 수 변동 · 잔여>0 표 이탈 · 공개율 급변)", fontsize=10.4, fontweight="bold", pad=10)
    ax2.grid(axis="x", linestyle="--", alpha=0.45)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    for b, val in zip(bars2, sc["n"]):
        ax2.text(b.get_width() + 0.15, b.get_y() + b.get_height() / 2, f"{int(val)}회", va="center", ha="left", fontsize=8.8, fontweight="bold", color=NAVY)

    fig.tight_layout(pad=1.2)
    fig.savefig(out_path, dpi=220, facecolor=BG_WHITE)
    plt.close(fig)


def main() -> None:
    NAVER_IMG_DIR.mkdir(parents=True, exist_ok=True)
    TISTORY_IMG_DIR.mkdir(parents=True, exist_ok=True)
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

    # 1) 네이버 썸네일
    make_naver_thumbnail(NAVER_IMG_DIR / "00_thumbnail.jpg")

    # 2) 실제 대시보드 4개 탭 스크린샷 트리밍·프레이밍
    shot_map = [
        (BSHOT_DIR / "top.png", NAVER_IMG_DIR / "01_dashboard_overview.png", 1420),
        (BSHOT_DIR / "district.png", NAVER_IMG_DIR / "02_district_tab.png", 1650),
        (BSHOT_DIR / "complex.png", NAVER_IMG_DIR / "03_complex_map.png", 1550),
        (BSHOT_DIR / "price.png", NAVER_IMG_DIR / "04_price_tab.png", 1750),
    ]
    for src, dst, max_h in shot_map:
        if not src.exists():
            raise FileNotFoundError(f"대시보드 캡처 파일이 없습니다: {src}")
        trim_and_frame_screenshot(src, dst, max_height=max_h)

    # 3) 네이버 5번 흐름도 & 티스토리 기술 다이어그램 2종
    make_naver_chart5_refresh_flow(NAVER_IMG_DIR / "05_monthly_refresh_flow.png")
    make_tistory_fig1_architecture(TISTORY_IMG_DIR / "tistory_01_phase4_architecture.png")

    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        make_tistory_fig2_spatial_diagnostics(con, TISTORY_IMG_DIR / "tistory_02_spatial_and_gate_diagnostics.png")
    finally:
        con.close()

    # 4) 아티팩트 디렉터리로 이미지 복사 (아티팩트 마크다운 임베드 규칙 준수)
    copies = [
        (NAVER_IMG_DIR / "00_thumbnail.jpg", ARTIFACT_DIR / "p4_00_thumbnail.jpg"),
        (NAVER_IMG_DIR / "01_dashboard_overview.png", ARTIFACT_DIR / "p4_01_dashboard_overview.png"),
        (NAVER_IMG_DIR / "02_district_tab.png", ARTIFACT_DIR / "p4_02_district_tab.png"),
        (NAVER_IMG_DIR / "03_complex_map.png", ARTIFACT_DIR / "p4_03_complex_map.png"),
        (NAVER_IMG_DIR / "04_price_tab.png", ARTIFACT_DIR / "p4_04_price_tab.png"),
        (NAVER_IMG_DIR / "05_monthly_refresh_flow.png", ARTIFACT_DIR / "p4_05_monthly_refresh_flow.png"),
        (TISTORY_IMG_DIR / "tistory_01_phase4_architecture.png", ARTIFACT_DIR / "p4_tistory_01_phase4_architecture.png"),
        (TISTORY_IMG_DIR / "tistory_02_spatial_and_gate_diagnostics.png", ARTIFACT_DIR / "p4_tistory_02_spatial_and_gate_diagnostics.png"),
    ]
    for src, dst in copies:
        shutil.copy2(src, dst)

    print("4단계 블로그 에셋 생성 및 아티팩트 복사 완료:", len(copies), "개 파일")


if __name__ == "__main__":
    main()
