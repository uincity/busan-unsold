"""네이버 블로그('열심남의 부산데이터분석') 1차 분석 포스팅용 썸네일 및 통계 차트 생성 스크립트.

설계 의도:
- 과장된 AI 일러스트 느낌을 배제하고, 기존 열심남 블로그(uuincity)의 단정한 블루 썸네일 스타일과
  KB부동산·통계 리포트 풍의 깔끔한 한글 차트·요약표(맑은 고딕, 절제된 채도, 명확한 수치 라벨)를 생성한다.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont

from src.config import DUCKDB_PATH, REPORTS_DIR

BLOG_DIR = REPORTS_DIR / "blog_post_phase1"
IMG_DIR = BLOG_DIR / "images"
ARTIFACT_DIR = Path(r"C:\Users\정민철\.gemini\antigravity\brain\fa307d1a-68ca-4b90-bb9e-72b02d232338")

# 한글 폰트 및 마이너스 기호 깨짐 방지
plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

# 절제된 리포트 컬러 팔레트 (과한 형광색 배제)
NAVY = "#24476E"
STEEL = "#4E79A7"
LIGHT_STEEL = "#A0CBE8"
CORAL = "#C94A38"
SOFT_CORAL = "#E17C6F"
SLATE_GRAY = "#5C6670"
LIGHT_GRAY = "#E9EDF2"
BG_WHITE = "#FFFFFF"
BORDER_GRAY = "#D0D7DE"


def make_thumbnail(out_path: Path) -> None:
    """기존 열심남 블로그(223975011769)의 정사각형 블루 그라데이션 썸네일 스타일을 재현한다."""
    size = 900
    yy, xx = np.mgrid[0:size, 0:size]
    dist = np.sqrt((xx - size / 2) ** 2 + (yy - size / 2) ** 2) / (size * 0.72)
    dist = np.clip(dist, 0.0, 1.0)

    # 중심부(#3A6EA5) -> 외곽(#254D7A) 부드러운 방사형 그라데이션
    center_rgb = np.array([58, 110, 165], dtype=np.float32)
    edge_rgb = np.array([37, 77, 122], dtype=np.float32)
    rgb = (center_rgb[None, None, :] * (1.0 - dist[:, :, None]) + edge_rgb[None, None, :] * dist[:, :, None]).astype(
        np.uint8
    )

    img = Image.fromarray(rgb)
    draw = ImageDraw.Draw(img)

    font_regular_path = Path(r"C:\Windows\Fonts\malgun.ttf")
    font_bold_path = Path(r"C:\Windows\Fonts\malgunbd.ttf")

    f_top = ImageFont.truetype(str(font_regular_path), 50)
    f_main = ImageFont.truetype(str(font_bold_path), 84)
    f_sub = ImageFont.truetype(str(font_regular_path), 44)

    def draw_centered(y: int, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((size - w) / 2, y), text, font=font, fill=fill)

    draw_centered(205, "부산데이터분석", f_top, (232, 240, 248))
    draw_centered(335, "부산 아파트", f_main, (255, 255, 255))
    draw_centered(445, "미분양 현황 1차 분석", f_main, (255, 255, 255))
    draw_centered(615, "26년 10월 공표 기준", f_sub, (225, 235, 245))

    img.save(out_path, format="JPEG", quality=94)


def _style_card_axes(fig: plt.Figure, axes_list: list[plt.Axes]) -> None:
    """차트 외곽과 격자선을 깔끔한 보고서 스타일로 정돈한다."""
    fig.patch.set_facecolor(BG_WHITE)
    for ax in axes_list:
        ax.set_facecolor("#FAFBFD")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(BORDER_GRAY)
        ax.spines["bottom"].set_color(BORDER_GRAY)
        ax.tick_params(colors="#2C333A", labelsize=10)


def make_chart_60m_trend(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """차트 1: 부산 전체 미분양 vs 준공 후 미분양 60개월(2021.11~2026.10) 추이."""
    df = con.execute(
        """
        SELECT ym, total_unsold, after_completion_unsold, before_completion_unsold
        FROM district_monthly
        WHERE is_city_total = TRUE
        ORDER BY ym
        """
    ).fetchdf()

    fig, ax = plt.subplots(figsize=(10.5, 5.4), dpi=200)
    _style_card_axes(fig, [ax])

    x = np.arange(len(df))
    ax.fill_between(x, 0, df["after_completion_unsold"], color= CORAL, alpha=0.18, label="준공 후 미분양 (입주 후 잔여)")
    ax.plot(x, df["total_unsold"], color=NAVY, linewidth=2.6, label="전체 미분양")
    ax.plot(x, df["after_completion_unsold"], color=CORAL, linewidth=2.3, linestyle="-", label="준공 후 미분양 추이")

    # 주요 변곡점 수치 표기 (선과 겹치지 않도록 우측 여백 확보 후 배치)
    key_points = [
        (0, "21.11\n976호", (6, 16), NAVY),
        (int(df["total_unsold"].idxmax()), "26.04 고점\n8,654호", (-28, 12), NAVY),
        (len(df) - 1, "26.10\n6,625호", (8, -4), NAVY),
    ]
    for idx, label, offset, col in key_points:
        y_val = int(df.loc[idx, "total_unsold"])
        ax.scatter([idx], [y_val], color=col, s=38, zorder=5)
        ax.annotate(
            label,
            xy=(idx, y_val),
            xytext=offset,
            textcoords="offset points",
            fontsize=9.5,
            fontweight="bold",
            color=col,
        )

    # 준공후 주요 포인트
    aft_peak_idx = int(df["after_completion_unsold"].idxmax())
    for idx, label, offset in [
        (0, "764호", (4, -18)),
        (aft_peak_idx, "26.06\n3,292호", (-18, 10)),
        (len(df) - 1, "2,552호\n(38.5%)", (8, -12)),
    ]:
        y_val = int(df.loc[idx, "after_completion_unsold"])
        ax.scatter([idx], [y_val], color=CORAL, s=34, zorder=5)
        ax.annotate(
            label,
            xy=(idx, y_val),
            xytext=offset,
            textcoords="offset points",
            fontsize=9,
            fontweight="bold",
            color=CORAL,
        )

    tick_indices = [i for i in range(0, len(df), 4)]
    if (len(df) - 1) not in tick_indices:
        tick_indices.append(len(df) - 1)
    ax.set_xticks(tick_indices)
    ax.set_xticklabels([df.loc[i, "ym"][2:].replace("-", ".") for i in tick_indices], fontsize=9.5)
    ax.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax.set_xlim(-1.5, len(df) + 5.0)
    ax.set_ylim(0, 9900)
    ax.grid(axis="y", color=LIGHT_GRAY, linewidth=0.9)

    ax.set_title(
        "부산 미분양주택 60개월 추이 (2021.11 ~ 2026.10, 단위: 호)",
        fontsize=14,
        fontweight="bold",
        color="#1B2430",
        pad=16,
        loc="left",
    )
    ax.legend(frameon=True, facecolor=BG_WHITE, edgecolor=BORDER_GRAY, fontsize=9.5, loc="upper left")
    fig.text(
        0.015,
        0.015,
        "자료: 부산광역시 미분양주택 현황 원표(매월 말일 기준) 자체 집계",
        fontsize=8.5,
        color=SLATE_GRAY,
    )
    plt.tight_layout(rect=[0, 0.04, 1, 1])
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_chart_district_stack(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """차트 2: 2026년 10월 16개 구·군별 준공 전 vs 준공 후 미분양 물량 구성."""
    df = con.execute(
        """
        SELECT d.sgg, d.total_unsold, d.before_completion_unsold, d.after_completion_unsold,
               r.disclosure_rate_pct
        FROM district_monthly d
        JOIN reconciliation_monthly r ON d.ym = r.ym AND d.sgg = r.sgg
        WHERE d.ym = '2026-10' AND d.is_city_total = FALSE
        ORDER BY d.total_unsold ASC
        """
    ).fetchdf()

    fig, ax = plt.subplots(figsize=(10.5, 6.8), dpi=200)
    _style_card_axes(fig, [ax])

    y = np.arange(len(df))
    ax.barh(y, df["after_completion_unsold"], color=CORAL, height=0.64, label="준공 후 미분양")
    ax.barh(
        y,
        df["before_completion_unsold"],
        left=df["after_completion_unsold"],
        color=STEEL,
        height=0.64,
        label="준공 전 미분양 (미준공)",
    )

    for idx, row in df.iterrows():
        tot = int(row["total_unsold"])
        aft = int(row["after_completion_unsold"])
        if tot == 0:
            ax.text(12, idx, "0호", va="center", fontsize=9.5, color=SLATE_GRAY)
        else:
            aft_pct = aft / tot * 100.0
            tag = f"{tot:,}호 (준공후 {aft:,}호, {aft_pct:.0f}%)" if aft > 0 else f"{tot:,}호 (전량 준공전)"
            ax.text(tot + 16, idx, tag, va="center", fontsize=9.2, color="#1F2933", fontweight="medium")

    ax.set_yticks(y)
    ax.set_yticklabels(df["sgg"], fontsize=10.5, fontweight="bold")
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax.set_xlim(0, 1480)
    ax.grid(axis="x", color=LIGHT_GRAY, linewidth=0.9)

    ax.set_title(
        "부산 16개 구·군별 미분양 구성 — 준공 후 vs 준공 전 (2026.10 기준, 단위: 호)",
        fontsize=13.5,
        fontweight="bold",
        color="#1B2430",
        pad=14,
        loc="left",
    )
    ax.legend(frameon=True, facecolor=BG_WHITE, edgecolor=BORDER_GRAY, fontsize=9.5, loc="lower right")
    fig.text(
        0.015,
        0.012,
        "자료: 부산광역시 2026년 10월말 미분양주택 현황 총괄표 (전체 6,625호 = 준공 후 2,552호 + 준공 전 4,073호)",
        fontsize=8.5,
        color=SLATE_GRAY,
    )
    plt.tight_layout(rect=[0, 0.035, 1, 1])
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_chart_yoy_change(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """차트 3: 전년 동월 대비(2025.10 -> 2026.10) 구·군별 미분양 순증감 비교."""
    df26 = con.execute(
        "SELECT sgg, total_unsold AS u26 FROM district_monthly WHERE ym = '2026-10' AND is_city_total = FALSE"
    ).fetchdf()
    df25 = con.execute(
        "SELECT sgg, total_unsold AS u25 FROM district_monthly WHERE ym = '2025-10' AND is_city_total = FALSE"
    ).fetchdf()
    df = df26.merge(df25, on="sgg")
    df["yoy"] = df["u26"] - df["u25"]
    df = df.sort_values("yoy", ascending=True).reset_index(drop=True)

    fig, ax = plt.subplots(figsize=(10.5, 6.4), dpi=200)
    _style_card_axes(fig, [ax])

    y = np.arange(len(df))
    colors = [CORAL if v > 0 else (STEEL if v < 0 else SLATE_GRAY) for v in df["yoy"]]
    ax.barh(y, df["yoy"], color=colors, height=0.62)
    ax.axvline(0, color="#2C333A", linewidth=1.1)

    for idx, row in df.iterrows():
        val = int(row["yoy"])
        if val >= 0:
            lbl = f"+{val:,}호" if val > 0 else "0호"
            ax.text(val + 25, idx, lbl, va="center", ha="left", fontsize=9.2, color="#1F2933", fontweight="bold" if val >= 100 else "normal")
        else:
            ax.text(val - 25, idx, f"{val:,}호", va="center", ha="right", fontsize=9.2, color=NAVY, fontweight="bold" if val <= -200 else "normal")

    ax.set_yticks(y)
    ax.set_yticklabels(df["sgg"], fontsize=10.5, fontweight="bold")
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax.set_xlim(-2450, 1050)
    ax.grid(axis="x", color=LIGHT_GRAY, linewidth=0.9)

    ax.set_title(
        "전년 동월 대비 구·군별 미분양 증감 (2025.10 대비 2026.10, 단위: 호)",
        fontsize=13.5,
        fontweight="bold",
        color="#1B2430",
        pad=14,
        loc="left",
    )
    fig.text(
        0.015,
        0.012,
        "주: 부산 전체 -1,415호 감소 중 부산진구 단독 -2,011호 감소 / 부산진구 제외 15개 구·군 합계는 +596호 순증",
        fontsize=8.8,
        color=SLATE_GRAY,
    )
    plt.tight_layout(rect=[0, 0.035, 1, 1])
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_chart_area_and_disclosure(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """차트 4: (좌) 전용면적 구간별 구성 및 대형 쏠림 / (우) 구·군별 공식 합계 대비 사업장 공개율."""
    city = con.execute(
        """
        SELECT area_le40, area_40_60, area_60_85, area_gt85,
               after_area_le40, after_area_40_60, after_area_60_85, after_area_gt85
        FROM district_monthly WHERE ym = '2026-10' AND is_city_total = TRUE
        """
    ).fetchdf().iloc[0]

    rec = con.execute(
        """
        SELECT sgg, official_total, disclosed_total, unverified_total, disclosure_rate_pct
        FROM reconciliation_monthly
        WHERE ym = '2026-10' AND is_city_total = FALSE AND official_total >= 150
        ORDER BY official_total ASC
        """
    ).fetchdf()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 5.4), dpi=200)
    _style_card_axes(fig, [ax1, ax2])

    # 좌측: 전용면적 4구간 (준공후 vs 준공전)
    buckets = ["40㎡ 이하", "40~60㎡", "60~85㎡", "85㎡ 초과"]
    totals = [int(city["area_le40"]), int(city["area_40_60"]), int(city["area_60_85"]), int(city["area_gt85"])]
    afters = [
        int(city["after_area_le40"]),
        int(city["after_area_40_60"]),
        int(city["after_area_60_85"]),
        int(city["after_area_gt85"]),
    ]
    befores = [t - a for t, a in zip(totals, afters)]

    xb = np.arange(len(buckets))
    ax1.bar(xb, afters, width=0.52, color=CORAL, label="준공 후")
    ax1.bar(xb, befores, width=0.52, bottom=afters, color=STEEL, label="준공 전")
    for i, (t, a) in enumerate(zip(totals, afters)):
        pct = t / sum(totals) * 100.0
        ax1.text(i, t + 90, f"{t:,}호\n({pct:.1f}%)", ha="center", va="bottom", fontsize=9, fontweight="bold", color="#1F2933")
    ax1.set_xticks(xb)
    ax1.set_xticklabels(buckets, fontsize=10, fontweight="bold")
    ax1.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax1.set_ylim(0, 4850)
    ax1.grid(axis="y", color=LIGHT_GRAY, linewidth=0.9)
    ax1.set_title("전용면적 구간별 미분양 분포", fontsize=12.5, fontweight="bold", loc="left", pad=12)
    ax1.legend(frameon=True, facecolor=BG_WHITE, edgecolor=BORDER_GRAY, fontsize=9)

    # 우측: 주요 구·군(150호 이상) 공식 물량 중 공개 vs 비공개(미확인)
    yr = np.arange(len(rec))
    ax2.barh(yr, rec["disclosed_total"], height=0.6, color=NAVY, label="세부내역 공개 물량")
    ax2.barh(
        yr,
        rec["unverified_total"],
        left=rec["disclosed_total"],
        height=0.6,
        color="#CBD5E1",
        label="사업주체 비공개 물량",
    )
    for idx, row in rec.iterrows():
        tot = int(row["official_total"])
        rate = float(row["disclosure_rate_pct"] or 0.0)
        ax2.text(tot + 18, idx, f"공개율 {rate:.1f}%", va="center", fontsize=9, color="#1F2933", fontweight="bold" if rate < 10 or rate > 60 else "normal")
    ax2.set_yticks(yr)
    ax2.set_yticklabels(rec["sgg"], fontsize=10, fontweight="bold")
    ax2.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax2.set_xlim(0, 1420)
    ax2.grid(axis="x", color=LIGHT_GRAY, linewidth=0.9)
    ax2.set_title("주요 구·군(150호↑) 공개 vs 비공개 물량", fontsize=12.5, fontweight="bold", loc="left", pad=12)
    ax2.legend(frameon=True, facecolor=BG_WHITE, edgecolor=BORDER_GRAY, fontsize=9, loc="lower right")

    fig.text(
        0.015,
        0.012,
        "자료: 부산광역시 2026년 10월말 총괄표 및 업체별현황 대사 결과 (부산 전체 공개 1,332호 / 비공개 5,293호, 공개율 20.1%)",
        fontsize=8.5,
        color=SLATE_GRAY,
    )
    plt.tight_layout(rect=[0, 0.04, 1, 1])
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_table_long_term_projects(out_path: Path) -> None:
    """차트 5: 모바일 가독성을 위한 주요 장기 준공 후 미분양 공개 단지 요약표 이미지."""
    lt = pd.read_csv(REPORTS_DIR / "long_term_projects.csv")
    active = lt[lt["is_currently_disclosed"] == True].head(10).copy()

    rows_data = []
    for rank, (_, r) in enumerate(active.iterrows(), start=1):
        m_cmp = f"{int(r['months_since_completion'])}개월" if pd.notna(r["months_since_completion"]) else "-"
        rows_data.append(
            [
                str(rank),
                f"{r['sgg']} {r['emd']}",
                str(r["project_name"]),
                f"{int(r['total_supply']):,}호",
                f"{int(r['latest_unsold']):,}호",
                f"{float(r['unsold_share_of_supply_pct']):.1f}%",
                str(r["completion_ym"]),
                m_cmp,
            ]
        )

    col_labels = ["순위", "지역", "단지 표기명(공개 기준)", "총분양", "미분양", "미분양률", "준공월", "준공후 경과"]
    col_widths = [0.06, 0.15, 0.29, 0.10, 0.10, 0.10, 0.10, 0.10]

    fig, ax = plt.subplots(figsize=(10.8, 5.1), dpi=200)
    fig.patch.set_facecolor(BG_WHITE)
    ax.axis("off")

    ax.set_title(
        "부산 주요 장기 준공 후 미분양 공개 사업장 상위 10곳 (2026.10 기준)",
        fontsize=13.5,
        fontweight="bold",
        color="#1B2430",
        loc="left",
        pad=10,
    )

    tbl = ax.table(
        cellText=rows_data,
        colLabels=col_labels,
        colWidths=col_widths,
        loc="center",
        cellLoc="center",
    )
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(9.5)
    tbl.scale(1.0, 1.65)

    for (r_idx, c_idx), cell in tbl.get_celld().items():
        cell.set_edgecolor(BORDER_GRAY)
        cell.set_linewidth(0.8)
        if r_idx == 0:
            cell.set_facecolor(NAVY)
            cell.set_text_props(color="white", fontweight="bold", fontsize=9.8)
        else:
            cell.set_facecolor("#F8FAFC" if r_idx % 2 == 0 else BG_WHITE)
            if c_idx == 2:
                cell._loc = "left"
            if c_idx in (4, 5):
                cell.set_text_props(color=CORAL if c_idx == 4 else "#1F2933", fontweight="bold")

    fig.text(
        0.02,
        0.02,
        "주: 사업주체 비공개 요청 사업장(54곳, 5,293호)은 제외된 수치이며, 부산시 공개 세부내역상 잔여 물량 기준 정렬임.",
        fontsize=8.5,
        color=SLATE_GRAY,
    )
    plt.tight_layout(rect=[0, 0.05, 1, 0.96])
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def generate_blog_visuals() -> list[Path]:
    """블로그용 시각 자료를 생성하고 아티팩트 미리보기 폴더로도 사본을 복사한다."""
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

    thumb_path = IMG_DIR / "00_thumbnail.jpg"
    make_thumbnail(thumb_path)

    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        p_trend = IMG_DIR / "02_busan_60m_trend.png"
        p_stack = IMG_DIR / "03_district_stack_202610.png"
        p_yoy = IMG_DIR / "04_yoy_change_by_district.png"
        p_area = IMG_DIR / "05_area_and_disclosure.png"
        make_chart_60m_trend(con, p_trend)
        make_chart_district_stack(con, p_stack)
        make_chart_yoy_change(con, p_yoy)
        make_chart_area_and_disclosure(con, p_area)
    finally:
        con.close()

    p_table = IMG_DIR / "06_long_term_projects_table.png"
    make_table_long_term_projects(p_table)

    generated = [thumb_path, p_trend, p_stack, p_yoy, p_area, p_table]
    for path in generated:
        shutil.copy2(path, ARTIFACT_DIR / path.name)
    return generated


if __name__ == "__main__":
    paths = generate_blog_visuals()
    for p in paths:
        print("Generated:", p)
