"""2단계 후속 중간 발행용 블로그('구별 미분양 아파트 물량 상세분석') 썸네일 및 차트·표 생성 스크립트.

왜 별도 검증 기준을 반영했는가:
- 부산시 공식 미분양 원표는 민간분양 '주택 전체'를 집계하므로 도시형생활주택(예: 동구 범일역 신화하니엘 팔라시오 101호,
  북항에코하임센트럴뷰 86호, 기장군 일광 우성라파드 더 테라스 15호, 해운대 경보이리스 오션 4호 등)이 섞여 있다.
- 사용자 요청('각 구별 미분양 물량 상위 1위 내용은 아파트 기준으로만')에 따라 청약홈 APT 분양공고·국토부 아파트 실거래
  및 공부상 용도를 교차 검증하여 비아파트를 제외한 '순수 공개 아파트 기준 각 구·군 1위 단지'만 정확히 표출한다.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.config import DUCKDB_PATH, REPORTS_DIR

BLOG_DIR = REPORTS_DIR / "blog_post_district_detail"
IMG_DIR = BLOG_DIR / "images"
ARTIFACT_DIR = Path(r"C:\Users\정민철\.gemini\antigravity\brain\fa307d1a-68ca-4b90-bb9e-72b02d232338")

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

NAVY = "#24476E"
STEEL = "#4E79A7"
LIGHT_STEEL = "#BFD4E8"
CORAL = "#C94A38"
AMBER = "#D97706"
SLATE_BG = "#CBD5E1"
BORDER = "#D0D7DE"
BG_WHITE = "#FFFFFF"


def _style_axes(fig: plt.Figure, axes_list: list[plt.Axes]) -> None:
    fig.patch.set_facecolor(BG_WHITE)
    for ax in axes_list:
        ax.set_facecolor("#FAFBFD")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(BORDER)
        ax.spines["bottom"].set_color(BORDER)
        ax.tick_params(colors="#2C333A", labelsize=10)


def make_thumbnail(out_path: Path) -> None:
    """열심남의 부산데이터분석 정사각형 블루 그라데이션 썸네일 생성."""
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
    f_sub = ImageFont.truetype(str(font_reg), 42)

    def draw_centered(y: int, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((size - w) / 2, y), text, font=font, fill=fill)

    draw_centered(200, "부산데이터분석", f_top, (232, 240, 248))
    draw_centered(330, "구별 미분양 아파트", f_main, (255, 255, 255))
    draw_centered(440, "물량 상세분석", f_main, (255, 255, 255))
    draw_centered(615, "남구·수영구 집중점검 및 16개 구·군 1위 단지", f_sub, (225, 235, 245))

    img.save(out_path, format="JPEG", quality=94)


def make_chart1_16districts_disclosed_vs_redacted(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """16개 구·군별 공식 미분양 합계 중 '공개된 물량'과 '비공개(미확인) 물량' 및 공개율 비교 차트."""
    df = con.execute(
        """
        SELECT d.sgg, d.total_unsold, r.disclosed_total, r.unverified_total, r.disclosure_rate_pct
        FROM district_monthly d
        JOIN reconciliation_monthly r ON d.ym = r.ym AND d.sgg = r.sgg
        WHERE d.ym = '2026-10' AND NOT d.is_city_total
        ORDER BY d.total_unsold ASC
        """
    ).fetchdf()

    fig, ax = plt.subplots(figsize=(11.5, 6.8), dpi=180)
    _style_axes(fig, [ax])

    y = np.arange(len(df))
    ax.barh(y, df["disclosed_total"], height=0.58, color=NAVY, label="단지명·세대수 공개 물량")
    ax.barh(y, df["unverified_total"], left=df["disclosed_total"], height=0.58, color=SLATE_BG, label="사업주체 비공개 물량 (단지 특정 불가)")

    ax.set_yticks(y)
    ax.set_yticklabels(df["sgg"].tolist(), fontsize=10.5, fontweight="bold")
    ax.set_xlim(0, 1460)
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, 1.08),
        ncol=2,
        frameon=True,
        facecolor=BG_WHITE,
        edgecolor=BORDER,
        fontsize=10,
    )

    for idx, r in df.iterrows():
        tot = int(r["total_unsold"])
        disc = int(r["disclosed_total"])
        rate = r["disclosure_rate_pct"]
        if tot == 0:
            lbl = "0호 (미분양 없음)"
        else:
            lbl = f"{tot:,}호 (공개 {disc:,}호 · 공개율 {rate:.1f}%)"
        col = CORAL if r["sgg"] in ("남구", "수영구") else "#1E293B"
        ax.text(tot + 16, idx, lbl, va="center", fontsize=9.4, fontweight="bold", color=col)

    ax.set_title(
        "부산 16개 구·군별 공식 미분양 합계와 단지 공개 범위 비교 (2026년 10월 말 기준)\n"
        "* 부산 전체 6,625호 중 단지명 공개는 1,332호(20.1%) · 나머지 5,293호(79.9%)는 비공개",
        fontsize=12.5,
        fontweight="bold",
        color="#111827",
        pad=32,
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_chart2_namgu_suyeonggu_comparison(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """남구(201호) vs 수영구(542호)의 준공 전/후, 면적대 구성, 공개/비공개 구조 심층 비교 차트."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.9), dpi=180)
    _style_axes(fig, [ax1, ax2])

    # 좌측: 준공 전·후 및 공개·비공개 구조 비교
    cats = ["남구\n(공식 201호)", "수영구\n(공식 542호)"]
    x = np.arange(len(cats))
    w = 0.34

    # 막대 1: 준공 후 공개 + 준공 후 비공개 + 준공 전 비공개
    after_disc = [24, 57]
    after_unv = [0, 113]
    before_unv = [177, 372]

    ax1.bar(x, after_disc, width=w, color=CORAL, label="준공 후 (단지 공개)")
    ax1.bar(x, after_unv, width=w, bottom=after_disc, color="#E89A8E", label="준공 후 (비공개)")
    ax1.bar(x, before_unv, width=w, bottom=np.array(after_disc) + np.array(after_unv), color=STEEL, label="준공 전 (전량 비공개)")

    ax1.set_xticks(x)
    ax1.set_xticklabels(cats, fontsize=11, fontweight="bold")
    ax1.set_ylim(0, 650)
    ax1.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax1.grid(axis="y", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("준공 여부 × 공개 여부 교차 구성", fontsize=12, fontweight="bold", pad=12)
    ax1.legend(loc="upper left", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.2)

    ax1.text(0, 212, "준공후 24호(100% 공개)\n준공전 177호(4곳 비공개)", ha="center", va="bottom", fontsize=9.2, fontweight="bold", color="#1E293B")
    ax1.text(1, 554, "준공후 170호(공개 57·비공개 113)\n준공전 372호(3곳 비공개)", ha="center", va="bottom", fontsize=9.2, fontweight="bold", color="#1E293B")

    # 우측: 전용면적 4구간 분포 비교
    area_labels = ["40㎡ 이하", "40~60㎡", "60~85㎡", "85㎡ 초과(대형)"]
    nam_areas = [12, 8, 181, 0]
    suy_areas = [7, 50, 127, 358]
    y2 = np.arange(len(area_labels))
    h = 0.35

    ax2.barh(y2 + h / 2, nam_areas, height=h, color=STEEL, label="남구 (총 201호)")
    ax2.barh(y2 - h / 2, suy_areas, height=h, color=NAVY, label="수영구 (총 542호)")
    ax2.set_yticks(y2)
    ax2.set_yticklabels(area_labels, fontsize=10.5, fontweight="bold")
    ax2.set_xlim(0, 430)
    ax2.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("전용면적 구간별 미분양 분포", fontsize=12, fontweight="bold", pad=12)
    ax2.legend(loc="lower right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.5)

    for i, (nv, sv) in enumerate(zip(nam_areas, suy_areas)):
        ax2.text(nv + 6, i + h / 2, f"{nv}호", va="center", fontsize=9.3, fontweight="bold", color=STEEL)
        ax2.text(sv + 6, i - h / 2, f"{sv}호", va="center", fontsize=9.3, fontweight="bold", color=NAVY)

    fig.suptitle("부산 남구 vs 수영구 미분양 내부 구조 상세 비교 (2026년 10월 말 기준)", fontsize=13.5, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.92])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_chart3_namgu_suyeonggu_projects_table(out_path: Path) -> None:
    """남구·수영구 현재 공개 단지(잔여>0) 및 비공개 사업장 현황 한눈에 보기 요약표 이미지."""
    headers = ["구분", "단지명 (또는 공개 상태)", "위치", "준공연월 (상태)", "총공급", "26.10 잔여", "전용면적별 잔여 상세 및 비고"]
    rows = [
        ["남구\n(공개)", "롯데캐슬 인피니엘 (구 1위)", "문현동 295-1", "2026-06 (준공)", "313호", "12호", "36.2㎡ 초소형 12호만 미분양 (59·84㎡는 전량 0호)"],
        ["남구\n(공개)", "정성재 아파트", "대연동 1918", "2019-09 (준공)", "58호", "6호", "58.6㎡ 단일 평형 6호 장기 잔여"],
        ["남구\n(공개)", "국제금융센터 퀸즈W", "문현동 511-19", "2023-12 (준공)", "256호", "4호", "84.8㎡ 3호 + 85.0㎡ 1호 잔여 (59㎡는 0호)"],
        ["남구\n(공개)", "유창그린2차", "감만동 189-78", "2016-12 (준공)", "106호", "2호", "50.1㎡ 1호 + 59.5㎡ 1호 잔여 (85㎡는 0호)"],
        ["남구\n(공개)", "문현경동리인", "문현동 1244", "2020-07 (준공)", "600호", "0호", "전월 1호 → 10월 0호 소진 확인"],
        ["남구\n(비공개)", "비공개 미준공 사업장 4곳", "남구 관내", "26.12~30.08 예정", "비공개", "합계 177호", "전량 준공 전 · 전용 60~85㎡ 구간 (개별 추측 불가)"],
        ["수영구\n(공개)", "광안 스윗팰리스 (구 1위)", "광안동 74-5", "2022-05 (준공)", "72호", "57호", "53㎡ 18호·47㎡ 17호·54㎡ 15호·37㎡ 7호 (79.2% 잔여)"],
        ["수영구\n(비공개)", "비공개 준공 사업장 2곳", "수영구 관내", "24.03 / 26.06 준공", "비공개", "합계 113호", "준공 후 미분양 비공개분 (60~85㎡ 111호 + 85㎡초과 2호)"],
        ["수영구\n(비공개)", "비공개 미준공 사업장 3곳", "수영구 관내", "27.09~29.07 예정", "비공개", "합계 372호", "준공 전 비공개분 (85㎡초과 대형 356호 + 60~85㎡ 16호)"],
    ]

    fig, ax = plt.subplots(figsize=(12.4, 5.9), dpi=180)
    fig.patch.set_facecolor(BG_WHITE)
    ax.axis("off")

    ax.text(
        0.0, 0.97,
        "부산 남구·수영구 미분양 사업장 상세 현황표 (2026년 10월 말 부산시 공표 원표 기준)",
        fontsize=13.2, fontweight="bold", color="#111827", transform=ax.transAxes,
    )

    col_widths = [0.08, 0.19, 0.11, 0.13, 0.07, 0.09, 0.33]
    tbl = ax.table(
        cellText=rows,
        colLabels=headers,
        colWidths=col_widths,
        loc="center",
        cellLoc="center",
        bbox=[0.0, 0.03, 1.0, 0.89],
    )
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(9.1)

    for (r_idx, c_idx), cell in tbl.get_celld().items():
        cell.set_edgecolor("#CBD5E1")
        cell.set_linewidth(0.8)
        if r_idx == 0:
            cell.set_facecolor(NAVY)
            cell.get_text().set_color("#FFFFFF")
            cell.get_text().set_weight("bold")
            cell.set_fontsize(9.5)
        else:
            is_redacted = "비공개" in rows[r_idx - 1][0]
            cell.set_facecolor("#F1F5F9" if is_redacted else ("#FFFFFF" if r_idx % 2 == 1 else "#FAFBFD"))
            if c_idx in (1, 6):
                cell.get_text().set_ha("left")
            if c_idx == 5:
                cell.get_text().set_weight("bold")
                cell.get_text().set_color(CORAL if not is_redacted else "#334155")

    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_chart4_16districts_top1_apartments_table(out_path: Path) -> None:
    """16개 구·군별 공개 아파트 기준 미분양 물량 1위 단지 일람표 이미지 (도시형생활주택 제외 검증 반영)."""
    headers = ["구·군", "구 공식 합계\n(공개율)", "공개 아파트 1위 단지명", "위치", "준공 상태\n(준공·예정월)", "총공급", "1위 단지\n잔여(호)", "비아파트 제외 및 해석 비고"]
    rows = [
        ["강서구", "1,109호 (0.5%)", "에코델타 16BL 중흥S-클래스", "강동동 16BL", "미준공 (26.11)", "1,067호", "6호", "비공개 4곳(1,103호) 외 유일 잔여 공개 아파트"],
        ["사상구", "1,025호 (24.0%)", "모라역 베스티움 더 시티", "모라동 1375-1", "준공 (20.10)", "213호", "87호", "소형 주상복합 아파트 (2위 풍경아파트 71호)"],
        ["해운대구", "734호 (7.6%)", "해운대 하이루프33", "중동 1394-72", "준공 (25.08)", "44호", "43호", "경보이리스오션(4호·도시형) 제외, 대형 4곳 비공개"],
        ["부산진구", "692호 (30.2%)", "두산위브더제니스 센트럴 양정", "양정동 399-2", "준공 (25.04)", "244호", "107호", "부산 공개 아파트 중 최다 잔여 (59~76㎡)"],
        ["동래구", "558호 (11.8%)", "이룸 더 시티", "수안동 329", "준공 (24.04)", "104호", "59호", "청약홈 APT 공고 단지 (비공개 6곳 492호 별도)"],
        ["동구", "543호 (37.6%)", "장원하이드파크", "초량동 1160-11", "준공 (17.08)", "39호", "8호", "팔라시오(101호)·북항에코하임(86호)은 도시형이라 제외"],
        ["수영구", "542호 (10.5%)", "광안 스윗팰리스", "광안동 74-5", "준공 (22.05)", "72호", "57호", "유일 공개 아파트 (비공개 5곳 485호 별도)"],
        ["금정구", "375호 (74.7%)", "구서 다움포레", "구서동 203-14", "준공 (26.06)", "68호", "68호", "68세대 전량 미분양 (2위 아센시아 더 플러스 67호)"],
        ["사하구", "285호 (1.8%)", "사하 경남아너스빌 시그니처", "감천동 582-1", "미준공 (27.12)", "380호", "5호", "유일 잔여 공개 아파트 (비공개 4곳 280호 별도)"],
        ["북구", "228호 (49.6%)", "신화하니엘 에비뉴힐", "덕천동 573-3", "준공 (24.07)", "107호", "105호", "107세대 중 105호 장기 준공 후 미분양"],
        ["남구", "201호 (11.9%)", "롯데캐슬 인피니엘", "문현동 295-1", "준공 (26.06)", "313호", "12호", "36㎡ 초소형 12호 잔여 (미준공 4곳 177호 비공개)"],
        ["기장군", "192호 (12.5%)", "정관가화만사성 더 테라스 2차", "정관읍 방곡리", "준공 (18.03)", "396호", "7호", "우성라파드(15호)는 도시형(단지형연립)이라 제외"],
        ["서구", "85호 (27.1%)", "송도 자이르네 디오션", "암남동 115-18", "준공 (25.03)", "227호", "15호", "84㎡ 3호 + 105~161㎡ 대형 12호 잔여"],
        ["연제구", "37호 (0.0%)", "공개 단지 없음 (전량 비공개)", "연제구 관내", "비공개 2곳", "비공개", "미확인", "준공전 35호·준공후 2호 전량 비공개"],
        ["영도구", "19호 (100%)", "정림위더스하임", "남항동1가 1", "준공 (18.04)", "68호", "19호", "영도구 전체 미분양 19호와 100% 일치 (70~79㎡)"],
        ["중구", "0호 (—)", "미분양 단지 없음", "—", "—", "—", "0호", "16개 구·군 중 유일하게 공식 미분양 0호"],
    ]

    fig, ax = plt.subplots(figsize=(13.0, 8.6), dpi=180)
    fig.patch.set_facecolor(BG_WHITE)
    ax.axis("off")

    ax.text(
        0.0, 0.975,
        "부산 16개 구·군별 공개 아파트 기준 미분양 1위 단지 전수 일람 (2026년 10월 말 기준 · 비아파트 제외)",
        fontsize=13.5, fontweight="bold", color="#111827", transform=ax.transAxes,
    )

    col_widths = [0.065, 0.115, 0.185, 0.105, 0.105, 0.065, 0.075, 0.285]
    tbl = ax.table(
        cellText=rows,
        colLabels=headers,
        colWidths=col_widths,
        loc="center",
        cellLoc="center",
        bbox=[0.0, 0.015, 1.0, 0.935],
    )
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(8.8)

    for (r_idx, c_idx), cell in tbl.get_celld().items():
        cell.set_edgecolor("#CBD5E1")
        cell.set_linewidth(0.75)
        if r_idx == 0:
            cell.set_facecolor(NAVY)
            cell.get_text().set_color("#FFFFFF")
            cell.get_text().set_weight("bold")
            cell.set_fontsize(9.1)
        else:
            sgg_nm = rows[r_idx - 1][0]
            if sgg_nm in ("남구", "수영구"):
                cell.set_facecolor("#FEF2F2")
            elif sgg_nm in ("연제구", "중구"):
                cell.set_facecolor("#F1F5F9")
            else:
                cell.set_facecolor("#FFFFFF" if r_idx % 2 == 1 else "#FAFBFD")
            if c_idx in (2, 7):
                cell.get_text().set_ha("left")
            if c_idx in (0, 6):
                cell.get_text().set_weight("bold")
            if c_idx == 6 and rows[r_idx - 1][6] not in ("미확인", "0호"):
                cell.get_text().set_color(CORAL)

    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def build_district_detail_blog_assets() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        make_thumbnail(IMG_DIR / "00_thumbnail.jpg")
        make_chart1_16districts_disclosed_vs_redacted(con, IMG_DIR / "01_16districts_disclosure_gap.png")
        make_chart2_namgu_suyeonggu_comparison(con, IMG_DIR / "02_namgu_suyeonggu_structure.png")
        make_chart3_namgu_suyeonggu_projects_table(IMG_DIR / "03_namgu_suyeonggu_projects_table.png")
        make_chart4_16districts_top1_apartments_table(IMG_DIR / "04_16districts_top1_apartments.png")
    finally:
        con.close()

    if ARTIFACT_DIR.exists():
        for fname in (
            "00_thumbnail.jpg",
            "01_16districts_disclosure_gap.png",
            "02_namgu_suyeonggu_structure.png",
            "03_namgu_suyeonggu_projects_table.png",
            "04_16districts_top1_apartments.png",
        ):
            shutil.copy2(IMG_DIR / fname, ARTIFACT_DIR / f"dd_{fname}")

    print("District detail blog assets generated successfully.")


if __name__ == "__main__":
    build_district_detail_blog_assets()
