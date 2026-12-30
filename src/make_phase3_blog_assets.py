"""3단계 네이버 블로그('열심남의 부산데이터분석') 및 티스토리 기술 블로그('데이터분석') 차트·다이어그램 생성 스크립트.

설계 의도:
- DuckDB 3단계 검증 완료 테이블(phase3_*)에서 직접 수치를 읽어 차트를 렌더링하므로 본문·보고서·차트 숫자가 100% 일치한다.
- 범례와 값 라벨이 막대나 축과 겹치지 않도록 상단 외부 범례 및 넉넉한 축 여백을 적용한다.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd
from PIL import Image, ImageDraw, ImageFont

from src.config import DUCKDB_PATH, REPORTS_DIR

NAVER_DIR = REPORTS_DIR / "blog_post_phase3"
NAVER_IMG_DIR = NAVER_DIR / "images"
TISTORY_DIR = REPORTS_DIR / "tistory_post_phase3"
TISTORY_IMG_DIR = TISTORY_DIR / "images"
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


def _style_axes(fig: plt.Figure, axes_list: list[plt.Axes]) -> None:
    fig.patch.set_facecolor(BG_WHITE)
    for ax in axes_list:
        ax.set_facecolor("#FAFBFD")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(BORDER)
        ax.spines["bottom"].set_color(BORDER)
        ax.tick_params(colors="#2C333A", labelsize=9.8)


def make_naver_thumbnail(out_path: Path) -> None:
    """1·2차 및 중간편과 동일한 정사각형 블루 그라데이션 썸네일을 생성한다."""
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
    f_main = ImageFont.truetype(str(font_bold), 82)
    f_sub = ImageFont.truetype(str(font_reg), 40)

    def draw_centered(y: int, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((size - w) / 2, y), text, font=font, fill=fill)

    draw_centered(200, "부산데이터분석", f_top, (232, 240, 248))
    draw_centered(330, "부산 아파트", f_main, (255, 255, 255))
    draw_centered(440, "미분양 현황 3차 분석", f_main, (255, 255, 255))
    draw_centered(615, "다음 분양과 주변 매매가격 · 26년 10월 기준", f_sub, (225, 235, 245))

    img.save(out_path, format="JPEG", quality=94)


def make_naver_chart1_next_supply(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """직전 공개 미분양 수준별 향후 6·12개월 신규 분양 경쟁률·미달 비율·무공급 비율 차트."""
    df6 = con.execute(
        """
        SELECT regime, zero_supply_month_share_pct, pooled_rank1_comp_weighted, pooled_shortfall_unit_share_pct
        FROM phase3_next_supply_regimes
        WHERE grouping_type = '전체미분양_수준별' AND horizon_months = 6
        ORDER BY regime
        """
    ).fetchdf()
    df12 = con.execute(
        """
        SELECT regime, zero_supply_month_share_pct, pooled_rank1_comp_weighted, pooled_shortfall_unit_share_pct
        FROM phase3_next_supply_regimes
        WHERE grouping_type = '전체미분양_수준별' AND horizon_months = 12
        ORDER BY regime
        """
    ).fetchdf()

    labels = ["저미분양\n(재고 천호당 2호 미만)", "중간 미분양\n(천호당 2~10호)", "고미분양\n(천호당 10호 이상)"]
    x = np.arange(len(labels))
    w = 0.34

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 5.0), dpi=180)
    _style_axes(fig, [ax1, ax2])

    c6 = df6["pooled_rank1_comp_weighted"].to_numpy(dtype=float)
    c12 = df12["pooled_rank1_comp_weighted"].to_numpy(dtype=float)
    ax1.bar(x - w / 2, c6, width=w, color=NAVY, label="향후 6개월 공급가중 1순위 경쟁률")
    ax1.bar(x + w / 2, c12, width=w, color=STEEL, label="향후 12개월 공급가중 1순위 경쟁률")
    ax1.axhline(1.0, color=CORAL, linestyle="--", linewidth=1.2, alpha=0.8)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9.8, fontweight="bold")
    ax1.set_ylim(0, 8.2)
    ax1.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:.1f}배"))
    ax1.grid(axis="y", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("후속 신규 분양 1순위 청약경쟁률 (신청합계÷공급합계)", fontsize=11.3, fontweight="bold", pad=12)
    ax1.legend(loc="upper right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.0)
    for i in range(len(x)):
        ax1.text(x[i] - w / 2, c6[i] + 0.18, f"{c6[i]:.2f}배", ha="center", fontsize=9.0, fontweight="bold", color=NAVY)
        ax1.text(x[i] + w / 2, c12[i] + 0.18, f"{c12[i]:.2f}배", ha="center", fontsize=9.0, fontweight="bold", color=STEEL)

    s6 = df6["pooled_shortfall_unit_share_pct"].to_numpy(dtype=float)
    s12 = df12["pooled_shortfall_unit_share_pct"].to_numpy(dtype=float)
    z6 = df6["zero_supply_month_share_pct"].to_numpy(dtype=float)
    ax2.bar(x - w / 2, s6, width=w, color=CORAL, label="향후 6개월 1순위 미달 주택형 비율")
    ax2.bar(x + w / 2, s12, width=w, color="#E07A5F", label="향후 12개월 1순위 미달 주택형 비율")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=9.8, fontweight="bold")
    ax2.set_ylim(0, 98)
    ax2.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:.0f}%"))
    ax2.grid(axis="y", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("후속 분양 미달 주택형 비율 및 6개월 무공급 비중", fontsize=11.3, fontweight="bold", pad=12)
    ax2.legend(loc="upper left", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.0)
    for i in range(len(x)):
        ax2.text(x[i] - w / 2, s6[i] + 1.8, f"{s6[i]:.1f}%", ha="center", fontsize=9.0, fontweight="bold", color=CORAL)
        ax2.text(x[i] + w / 2, s12[i] + 1.8, f"{s12[i]:.1f}%", ha="center", fontsize=9.0, fontweight="bold", color="#B84A32")
        ax2.text(x[i], 6.0, f"6개월 무공급\n{z6[i]:.1f}%", ha="center", va="bottom", fontsize=8.3, fontweight="bold",
                 color="#1E293B", bbox=dict(boxstyle="round,pad=0.22", facecolor="#F1F5F9", edgecolor="#CBD5E1"))

    fig.suptitle("직전 공개 미분양 수준에 따른 다음 신규 분양 성적 비교 (2022.02~2026.10 관측 완료 구간)", fontsize=13.0, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart2_surge_vs_comparator(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """급증 사건 20건의 비교군 대비 전체 중앙값 요약(좌) 및 주요 사건별 6개월 가격지수 비교군차(%p)(우)."""
    sens = con.execute("SELECT * FROM phase3_event_sensitivity WHERE spec_label LIKE '1_주기준%'").fetchdf().iloc[0]
    ev = con.execute(
        """
        SELECT sgg, event_ym, rone_diff_6m_pp, comparators
        FROM phase3_surge_events
        WHERE rone_diff_6m_pp IS NOT NULL
        ORDER BY rone_diff_6m_pp ASC
        """
    ).fetchdf()

    # 양 끝 대표 5건 + 5건 선택하여 가독성 확보
    pick = pd.concat([ev.head(5), ev.tail(5)], ignore_index=True).drop_duplicates(subset=["sgg", "event_ym"])

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.8, 5.3), dpi=180, gridspec_kw={"width_ratios": [1.0, 1.35]})
    _style_axes(fig, [ax1, ax2])

    m_labels = [
        "R-ONE 매매지수\n3개월 격차(%p)",
        "R-ONE 매매지수\n6개월 격차(%p)",
        "R-ONE 매매지수\n12개월 격차(%p)",
        "반복관측 실거래지수\n6개월 격차(%p)",
        "유효 매매거래량(YoY)\n6개월 격차(%p)",
    ]
    m_vals = [
        float(sens["rone_diff_3m_median_pp"]),
        float(sens["rone_diff_6m_median_pp"]),
        float(sens["rone_diff_12m_median_pp"]),
        float(sens["repeat_diff_6m_median_pp"]),
        float(sens["vol_yoy_diff_6m_median_pp"]),
    ]
    y1 = np.arange(len(m_labels))[::-1]
    cols1 = [CORAL if v < -0.5 else (TEAL if v > 0.5 else SLATE) for v in m_vals]
    ax1.barh(y1, m_vals, height=0.50, color=cols1)
    ax1.axvline(0, color="#334155", linewidth=1.0)
    ax1.set_yticks(y1)
    ax1.set_yticklabels(m_labels, fontsize=9.4, fontweight="bold")
    ax1.set_xlim(-12.5, 4.5)
    ax1.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("부산 급증 사건(20건) 비교군 대비 중앙값", fontsize=11.3, fontweight="bold", pad=12)
    for yi, val in zip(y1, m_vals):
        dx = -0.35 if val < 0 else 0.35
        ha = "right" if val < 0 else "left"
        ax1.text(val + dx, yi, f"{val:+.2f}%p", va="center", ha=ha, fontsize=9.2, fontweight="bold", color="#111827")

    y2 = np.arange(len(pick))
    vals2 = pick["rone_diff_6m_pp"].to_numpy(dtype=float)
    cols2 = [CORAL if v < 0 else NAVY for v in vals2]
    lbls2 = [f"{r['sgg']} ({r['event_ym']})" for _, r in pick.iterrows()]
    ax2.barh(y2, vals2, height=0.56, color=cols2)
    ax2.axvline(0, color="#334155", linewidth=1.0)
    ax2.set_yticks(y2)
    ax2.set_yticklabels(lbls2, fontsize=9.4, fontweight="bold")
    ax2.set_xlim(-4.3, 4.5)
    ax2.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:+.1f}%p"))
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("사건별 6개월 뒤 매매지수 비교군 대비 차이 (하위·상위 대표)", fontsize=11.3, fontweight="bold", pad=12)
    for yi, (_, r) in enumerate(pick.iterrows()):
        v = float(r["rone_diff_6m_pp"])
        dx = -0.10 if v < 0 else 0.10
        ha = "right" if v < 0 else "left"
        ax2.text(v + dx, yi, f"{v:+.2f}%p ({r['comparators']})", va="center", ha=ha, fontsize=8.3, fontweight="bold", color="#1E293B")

    fig.suptitle("미분양 급증 지역 vs 유사 비교 지역 전후 변화 대조 (R-ONE 지수 및 실거래 기준)", fontsize=13.0, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart3_counterexamples(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """가격 하락이 먼저 시작된 선행 하락 사례와 급증 후 기축 반등 반례의 사건 전 6개월 vs 사건 후 6개월 비교."""
    targets = [
        ("강서구", "2023-12", "공급집중 후 약세"),
        ("강서구", "2026-04", "공급집중 후 약세"),
        ("동구", "2024-07", "가격하락 선행"),
        ("사하구", "2024-10", "가격하락 선행"),
        ("사상구", "2025-11", "가격하락 선행"),
        ("부산진구", "2025-08", "급증 후 기축반등"),
        ("해운대구", "2025-08", "급증 후 기축반등"),
    ]
    ev = con.execute("SELECT sgg, event_ym, pre6_rone_chg_pct, rone_chg_6m_pct FROM phase3_surge_events").fetchdf()
    ev_map = ev.set_index(["sgg", "event_ym"])

    labels, pre_vals, post_vals = [], [], []
    for sgg, ym, tag in targets:
        r = ev_map.loc[(sgg, ym)]
        labels.append(f"{sgg} ({ym})\n[{tag}]")
        pre_vals.append(float(r["pre6_rone_chg_pct"]))
        post_vals.append(float(r["rone_chg_6m_pct"]))

    fig, ax = plt.subplots(figsize=(11.5, 5.2), dpi=180)
    _style_axes(fig, [ax])

    x = np.arange(len(labels))
    w = 0.35
    ax.bar(x - w / 2, pre_vals, width=w, color=SLATE, label="미분양 급증 직전 6개월 매매지수 변화율 (%)")
    ax.bar(x + w / 2, post_vals, width=w, color=NAVY, label="미분양 급증 이후 6개월 매매지수 변화율 (%)")
    ax.axhline(0, color="#334155", linewidth=1.0)

    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=9.2, fontweight="bold")
    ax.set_ylim(-3.1, 4.4)
    ax.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:+.1f}%"))
    ax.grid(axis="y", linestyle="--", alpha=0.45, color=BORDER)
    ax.legend(loc="upper left", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.5)

    for i, (pv, fv) in enumerate(zip(pre_vals, post_vals)):
        ax.text(x[i] - w / 2, pv + (0.14 if pv >= 0 else -0.26), f"{pv:+.2f}%", ha="center", fontsize=8.8, fontweight="bold", color="#334155")
        ax.text(x[i] + w / 2, fv + (0.14 if fv >= 0 else -0.26), f"{fv:+.2f}%", ha="center", fontsize=8.8, fontweight="bold",
                color=NAVY if fv >= 0 else CORAL)

    ax.set_title(
        "미분양 급증이 곧바로 가격 하락 원인일까? 사건 전·후 6개월 R-ONE 매매지수 궤적 대조\n"
        "* 동구·사상구는 미분양 급증 전부터 이미 하락세가 진행 중이었고, 해운대·부산진구는 급증 후에도 기축 가격이 반등함",
        fontsize=11.8,
        fontweight="bold",
        pad=16,
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart4_dong_trajectories(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """남구 대연동(좌)과 해운대구 우동(우) 주요 기축 대단지 vs 장기 미분양 단지 전용㎡당 실거래 중위가 추이."""
    df = con.execute("SELECT * FROM phase3_dong_trajectories").fetchdf()
    periods = ["23년 하반기", "24년 하반기", "25년 하반기", "26년 5~10월"]
    p_cols = ["median_per_sqm_2023H2", "median_per_sqm_2024H2", "median_per_sqm_2025H2", "median_per_sqm_2026_05_10"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.8, 5.1), dpi=180)
    _style_axes(fig, [ax1, ax2])

    nam_specs = [
        ("대연힐스테이트푸르지오", "대연힐스테이트푸르지오 (84㎡대·566건)", NAVY, "o", "-"),
        ("대연자이", "대연자이 (60㎡대·394건)", STEEL, "s", "-"),
        ("대연롯데캐슬레전드1단지", "대연롯데캐슬레전드1 (84㎡대·1,026건)", TEAL, "^", "-"),
        ("정성재 아파트", "정성재 아파트 (미분양 6호·30건)", CORAL, "D", "--"),
    ]
    nam_offsets = {
        "대연힐스테이트푸르지오": 26,
        "대연자이": -42,
        "대연롯데캐슬레전드1단지": 24,
        "정성재 아파트": 24,
    }
    nam_df = df[df["case"] == "남구 대연동"].set_index("complex_name")
    for cname, label, col, mk, ls in nam_specs:
        if cname not in nam_df.index:
            continue
        r = nam_df.loc[cname]
        if isinstance(r, pd.DataFrame):
            r = r.iloc[0]
        ys = [float(r[c]) if pd.notna(r[c]) else np.nan for c in p_cols]
        ax1.plot(range(4), ys, marker=mk, linestyle=ls, linewidth=2.2, color=col, label=label)
        for xi, yv in enumerate(ys):
            if not np.isnan(yv) and xi in (1, 3):
                ax1.text(xi, yv + nam_offsets[cname], f"{yv:,.0f}", ha="center", fontsize=8.4, fontweight="bold", color=col)

    ax1.set_xticks(range(4))
    ax1.set_xticklabels(periods, fontsize=9.5, fontweight="bold")
    ax1.set_ylim(410, 1480)
    ax1.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}만"))
    ax1.grid(True, linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("남구 대연동 주요 기축 vs 장기 미분양 (전용㎡당 중위가)", fontsize=11.2, fontweight="bold", pad=12)
    ax1.legend(loc="upper left", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=8.3)

    hae_specs = [
        ("해운대 경동 제이드", "해운대 경동 제이드 (미분양 1호·41건)", CORAL, "D", "--"),
        ("해운대자이2차1단지", "해운대자이2차1단지 (84㎡대·174건)", NAVY, "o", "-"),
        ("해운대자이1단지", "해운대자이1단지 (84㎡대·196건)", STEEL, "s", "-"),
        ("동부올림픽타운", "동부올림픽타운 (84㎡대·271건)", TEAL, "^", "-"),
    ]
    hae_offsets = {
        "해운대 경동 제이드": 28,
        "해운대자이2차1단지": 28,
        "해운대자이1단지": -40,
        "동부올림픽타운": -44,
    }
    hae_df = df[df["case"] == "해운대구 우동"].set_index("complex_name")
    for cname, label, col, mk, ls in hae_specs:
        if cname not in hae_df.index:
            continue
        r = hae_df.loc[cname]
        if isinstance(r, pd.DataFrame):
            r = r.iloc[0]
        ys = [float(r[c]) if pd.notna(r[c]) else np.nan for c in p_cols]
        ax2.plot(range(4), ys, marker=mk, linestyle=ls, linewidth=2.2, color=col, label=label)
        for xi, yv in enumerate(ys):
            if not np.isnan(yv) and xi in (1, 3):
                # 자이1단지와 2차1단지가 거의 같은 값(1,319 vs 1,323)이므로 1단지는 끝점만 아래에 표시
                if cname == "해운대자이1단지" and xi == 1:
                    continue
                ax2.text(xi, yv + hae_offsets[cname], f"{yv:,.0f}", ha="center", fontsize=8.4, fontweight="bold", color=col)

    ax2.set_xticks(range(4))
    ax2.set_xticklabels(periods, fontsize=9.5, fontweight="bold")
    ax2.set_ylim(880, 2040)
    ax2.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}만"))
    ax2.grid(True, linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("해운대구 우동 주요 기축 vs 장기 잔여 단지 (전용㎡당 중위가)", fontsize=11.2, fontweight="bold", pad=12)
    ax2.legend(loc="upper right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=8.5)

    fig.suptitle("같은 동 안에서도 갈린 흐름: 남구 대연동·해운대구 우동 단지별 유효 실거래 궤적", fontsize=13.0, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_tistory_diagram1_pipeline(out_path: Path) -> None:
    """티스토리 3편 아키텍처 다이어그램: Point-in-Time 정렬 -> 반복관측 WLS 지수 -> 사건·비교군 매칭 -> 이원 FE."""
    fig, ax = plt.subplots(figsize=(12.4, 5.1), dpi=200)
    fig.patch.set_facecolor(BG_WHITE)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 42)
    ax.axis("off")

    ax.text(
        1.5, 39.2,
        "Phase 3 동태적 파급 분석 아키텍처: 후속 신규 분양(Next Supply) & 기존 아파트 사건연구·이원 고정효과 파이프라인",
        fontsize=12.4, fontweight="bold", color="#0F172A",
    )

    stages = [
        (
            1.5, 11.0, 22.5, 25.0, NAVY,
            "1. 시점정렬 & 외부통계 결합",
            [
                "R-ONE 월간 매매·전세지수(16구)",
                "R-ONE 실거래지수(시·도 한계 실증)",
                "KOSIS 월간 인구순이동(70개월)",
                "공고일 이전 실제 게시원표만 매칭",
                "미래 미도래 구간 NULL 강제 비움",
            ],
        ),
        (
            26.2, 11.0, 22.5, 25.0, TEAL,
            "2. 거래정제 & 반복관측 지수",
            [
                "원천 179,847 → 취소 11,130 제거",
                "동일계약 완전중복 1,018건 제거",
                "셀: 단지 × 2㎡버킷 × 층군(3단계)",
                "2개 이상 월 관측 셀 WLS 교대투영",
                "단순 평균 구성왜곡 분리·희박월 유보",
            ],
        ),
        (
            50.9, 11.0, 22.5, 25.0, STEEL,
            "3. 급증 사건 & 비교군 매칭",
            [
                "36개월 Δ3m/천호 상위 10%·+2/천호",
                "3개월 이내 인접 트리거 최초월 병합",
                "±6개월 비급증 & 월평균 15건 이상",
                "사전추세·단가·공급 5차원 거리 매칭",
                "상위 20% 및 풀링분포 민감도 4종",
            ],
        ),
        (
            75.6, 11.0, 22.9, 25.0, "#334155",
            "4. 이원 FE & 반례·동별 검증",
            [
                "구·군 FE + 월 FE (공통금리 흡수)",
                "구·군 군집 강건 표준오차(CR1)",
                "선행하락·공급·인구순이동 동시 통제",
                "선행하락(동구)·반등(해운대) 반례",
                "DuckDB 10개 테이블 & 33 pytest",
            ],
        ),
    ]

    for idx, (x, y, w, h, hcol, title, bullets) in enumerate(stages):
        card = patches.FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=1.1, edgecolor="#CBD5E1", facecolor="#F8FAFC",
        )
        ax.add_patch(card)
        hbox = patches.FancyBboxPatch(
            (x, y + h - 4.4), w, 4.4,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=0, facecolor=hcol,
        )
        ax.add_patch(hbox)
        ax.text(x + w / 2, y + h - 2.2, title, ha="center", va="center", fontsize=9.8, fontweight="bold", color="#FFFFFF")
        for b_i, b_txt in enumerate(bullets):
            ax.text(x + 0.85, y + h - 7.3 - b_i * 3.6, f"• {b_txt}", va="center", fontsize=8.45, color="#1E293B")
        if idx < len(stages) - 1:
            ax.annotate(
                "", xy=(x + w + 2.0, y + h / 2), xytext=(x + w + 0.2, y + h / 2),
                arrowprops=dict(arrowstyle="->", color="#475569", lw=1.8),
            )

    ax.text(
        1.5, 5.5,
        "핵심 데이터 계약(Data Contract): ① post_date < notice_date 선행참조 원천 차단  ② 2026-10 이후 미도래 시점 0 대체 금지(NULL 보존)  "
        "③ 무공급(0) vs 경쟁률 미관측(NULL) 분리  ④ 단방향 인과 표현 배제",
        fontsize=8.9, color="#334155", fontweight="bold",
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_tistory_diagram2_diagnostics(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """티스토리 3편 진단 차트: 좌(부산 전체 R-ONE vs 실거래지수 vs 자체 반복관측지수 vs 단순평균 비교), 우(민감도 4종 격차 안정성)."""
    city = con.execute(
        """
        SELECT ym, rone_apt_sale_index, rone_city_rt_sale_index, repeat_cell_index, simple_mean_per_sqm
        FROM phase3_district_monthly_panel
        WHERE is_city_total AND ym >= '2021-01' AND ym <= '2026-10'
        ORDER BY ym
        """
    ).fetchdf()
    base_row = city[city["ym"] == "2023-11"].iloc[0]
    for col in ("rone_apt_sale_index", "rone_city_rt_sale_index", "repeat_cell_index", "simple_mean_per_sqm"):
        city[f"{col}_norm"] = city[col] / float(base_row[col]) * 100.0

    sens = con.execute("SELECT * FROM phase3_event_sensitivity ORDER BY spec_label").fetchdf()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 5.0), dpi=200)
    _style_axes(fig, [ax1, ax2])

    xs = np.arange(len(city))
    ax1.plot(xs, city["simple_mean_per_sqm_norm"], color="#94A3B8", linestyle=":", linewidth=1.4, label="단순 거래 평균단가 (구성왜곡 노출)")
    ax1.plot(xs, city["rone_city_rt_sale_index_norm"], color=STEEL, linestyle="--", linewidth=1.8, label="R-ONE 공동주택 실거래지수 (시·도)")
    ax1.plot(xs, city["repeat_cell_index_norm"], color=CORAL, linewidth=2.0, label="자체 반복관측 셀 FE 지수 (단지×면적×층군)")
    ax1.plot(xs, city["rone_apt_sale_index_norm"], color=NAVY, linewidth=2.2, label="R-ONE 월간 매매가격지수 (표본조사)")

    tick_idx = [i for i, ym in enumerate(city["ym"]) if ym.endswith("-01") or ym == "2026-10"]
    ax1.set_xticks(tick_idx)
    ax1.set_xticklabels([city["ym"].iloc[i][2:] for i in tick_idx], fontsize=8.8, fontweight="bold")
    ax1.set_ylim(78, 144)
    ax1.grid(True, linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("부산 전체 가격지수 4종 교차 비교 (2023-11 = 100 재기준화)", fontsize=11.3, fontweight="bold", pad=12)
    ax1.legend(loc="upper right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=8.3)

    s_labels = [
        "주기준: 구·군 상위10%\n(최소 +2/천호, N=20)",
        "민감도1: 구·군 상위20%\n(최소 +2/천호, N=23)",
        "민감도2: 풀링 상위10%\n(+3.49/천호, N=20)",
        "민감도3: 풀링 상위20%\n(+0.85/천호, N=32)",
    ]
    y = np.arange(len(sens))[::-1]
    h = 0.25
    r6 = sens["rone_diff_6m_median_pp"].to_numpy(dtype=float)
    r12 = sens["rone_diff_12m_median_pp"].to_numpy(dtype=float)
    rep6 = sens["repeat_diff_6m_median_pp"].to_numpy(dtype=float)

    ax2.barh(y + h, r6, height=h, color=NAVY, label="R-ONE 6개월 비교군차 중앙값(%p)")
    ax2.barh(y, r12, height=h, color=STEEL, label="R-ONE 12개월 비교군차 중앙값(%p)")
    ax2.barh(y - h, rep6, height=h, color=TEAL, label="반복관측지수 6개월 비교군차 중앙값(%p)")
    ax2.axvline(0, color="#334155", linewidth=1.0)
    ax2.set_yticks(y)
    ax2.set_yticklabels(s_labels, fontsize=8.9, fontweight="bold")
    ax2.set_xlim(-0.85, 1.15)
    ax2.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:+.2f}%p"))
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("급증 임계값 민감도 4종별 가격지수 격차(%p) 안정성 진단", fontsize=11.3, fontweight="bold", pad=12)
    ax2.legend(loc="lower right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=8.3)

    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def build_all_phase3_blog_assets() -> None:
    NAVER_IMG_DIR.mkdir(parents=True, exist_ok=True)
    TISTORY_IMG_DIR.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        make_naver_thumbnail(NAVER_IMG_DIR / "00_thumbnail.jpg")
        make_naver_chart1_next_supply(con, NAVER_IMG_DIR / "01_next_supply_by_unsold_regime.png")
        make_naver_chart2_surge_vs_comparator(con, NAVER_IMG_DIR / "02_surge_event_comparator_summary.png")
        make_naver_chart3_counterexamples(con, NAVER_IMG_DIR / "03_counterexamples_pre_post.png")
        make_naver_chart4_dong_trajectories(con, NAVER_IMG_DIR / "04_daeyeon_udong_trajectories.png")

        make_tistory_diagram1_pipeline(TISTORY_IMG_DIR / "tistory_01_pipeline_schema.png")
        make_tistory_diagram2_diagnostics(con, TISTORY_IMG_DIR / "tistory_02_fe_and_repeat_diagnostics.png")
    finally:
        con.close()

    if ARTIFACT_DIR.exists():
        for src_p, dst_name in [
            (NAVER_IMG_DIR / "00_thumbnail.jpg", "p3_00_thumbnail.jpg"),
            (NAVER_IMG_DIR / "01_next_supply_by_unsold_regime.png", "p3_01_next_supply_by_unsold_regime.png"),
            (NAVER_IMG_DIR / "02_surge_event_comparator_summary.png", "p3_02_surge_event_comparator_summary.png"),
            (NAVER_IMG_DIR / "03_counterexamples_pre_post.png", "p3_03_counterexamples_pre_post.png"),
            (NAVER_IMG_DIR / "04_daeyeon_udong_trajectories.png", "p3_04_daeyeon_udong_trajectories.png"),
            (TISTORY_IMG_DIR / "tistory_01_pipeline_schema.png", "p3_tistory_01_pipeline_schema.png"),
            (TISTORY_IMG_DIR / "tistory_02_fe_and_repeat_diagnostics.png", "p3_tistory_02_fe_and_repeat_diagnostics.png"),
        ]:
            shutil.copy2(src_p, ARTIFACT_DIR / dst_name)

    print("Phase 3 Naver & Tistory blog assets generated successfully.")


if __name__ == "__main__":
    build_all_phase3_blog_assets()
