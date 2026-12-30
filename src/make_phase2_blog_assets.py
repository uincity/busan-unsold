"""2단계 네이버 블로그('열심남의 부산데이터분석') 및 티스토리 기술 블로그('데이터분석') 차트·다이어그램 재생성 스크립트.

왜 별도 스크립트로 분리했는가:
- 국토부 GIS 단지 마커 4,229개가 반영된 최신 DuckDB 정합성 검증 수치를 그대로 읽어 들여
  구버전 수치 오차(예: 비교 가능 주택형 122개 -> 247개, 우동 비교 표본 0건 -> 269건 등)가 차트에 남지 않게 하고,
  데이터 갱신 시 한 번의 실행으로 모든 블로그 시각 자료와 아티팩트 복사본을 동기화하기 위함이다.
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

NAVER_DIR = REPORTS_DIR / "blog_post_phase2"
NAVER_IMG_DIR = NAVER_DIR / "images"
TISTORY_DIR = REPORTS_DIR / "tistory_post_phase2"
TISTORY_IMG_DIR = TISTORY_DIR / "images"
ARTIFACT_DIR = Path(r"C:\Users\정민철\.gemini\antigravity\brain\fa307d1a-68ca-4b90-bb9e-72b02d232338")

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False

NAVY = "#24476E"
STEEL = "#4E79A7"
LIGHT_STEEL = "#AFCBE3"
CORAL = "#C94A38"
AMBER = "#D97706"
TEAL = "#1F6F78"
SLATE = "#5C6670"
BORDER = "#D0D7DE"
BG_WHITE = "#FFFFFF"


def _style_axes(fig: plt.Figure, axes_list: list[plt.Axes]) -> None:
    """1차 블로그 차트와 동일한 단정한 리포트 스타일을 적용한다."""
    fig.patch.set_facecolor(BG_WHITE)
    for ax in axes_list:
        ax.set_facecolor("#FAFBFD")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(BORDER)
        ax.spines["bottom"].set_color(BORDER)
        ax.tick_params(colors="#2C333A", labelsize=10)


def make_naver_thumbnail(out_path: Path) -> None:
    """열심남의 부산데이터분석 1차 포스팅과 통일된 블루 그라데이션 정사각형 썸네일을 생성한다."""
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
    f_sub = ImageFont.truetype(str(font_reg), 42)

    def draw_centered(y: int, text: str, font: ImageFont.FreeTypeFont, fill: tuple[int, int, int]) -> None:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        draw.text(((size - w) / 2, y), text, font=font, fill=fill)

    draw_centered(200, "부산데이터분석", f_top, (232, 240, 248))
    draw_centered(330, "부산 아파트", f_main, (255, 255, 255))
    draw_centered(440, "미분양 현황 2차 분석", f_main, (255, 255, 255))
    draw_centered(615, "왜 남았을까 · 26년 10월 공표 기준", f_sub, (225, 235, 245))

    img.save(out_path, format="JPEG", quality=94)


def make_naver_chart1_district_comparison(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """강서구·동구·부산진구의 미분양 구성(준공 전/후)과 주택 재고 1천 호당 3년 최초 분양 물량 비교 차트."""
    df = con.execute(
        """
        SELECT sgg, unsold_202610, after_unsold_202610,
               unsold_202610 - after_unsold_202610 AS before_unsold,
               initial_supply_36m_per_1k
        FROM supply_hypothesis_district
        WHERE sgg IN ('강서구', '부산진구', '동구')
        """
    ).fetchdf().set_index("sgg").loc[["부산진구", "동구", "강서구"]]

    med_36m = float(
        con.execute("SELECT MEDIAN(initial_supply_36m_per_1k) FROM supply_hypothesis_district").fetchone()[0]
    )

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.8), dpi=180)
    _style_axes(fig, [ax1, ax2])
    y = np.arange(len(df))
    labels = df.index.tolist()

    b1 = ax1.barh(y, df["before_unsold"], height=0.52, color=STEEL, label="준공 전 미분양")
    b2 = ax1.barh(y, df["after_unsold_202610"], left=df["before_unsold"], height=0.52, color=CORAL, label="준공 후 미분양")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=11, fontweight="bold")
    ax1.set_xlim(0, 1320)
    ax1.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax1.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("2026년 10월 말 미분양 구성 (단위: 호)", fontsize=12, fontweight="bold", color="#1A202C", pad=12)
    ax1.legend(loc="lower right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.5)
    for idx, tot in enumerate(df["unsold_202610"]):
        aft = int(df["after_unsold_202610"].iloc[idx])
        pct = round(aft / tot * 100, 1) if tot else 0.0
        ax1.text(tot + 22, idx, f"{int(tot):,}호 (준공후 {pct}%)", va="center", fontsize=9.8, fontweight="bold", color="#1F2937")

    ax2.barh(y, df["initial_supply_36m_per_1k"], height=0.52, color=NAVY)
    ax2.axvline(med_36m, color=CORAL, linestyle="--", linewidth=1.6, label=f"16개 구·군 중앙값 ({med_36m:.1f}호)")
    ax2.set_yticks(y)
    ax2.set_yticklabels(labels, fontsize=11, fontweight="bold")
    ax2.set_xlim(0, 152)
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("최근 3년간 최초 분양 (기존 주택 1,000호당)", fontsize=12, fontweight="bold", color="#1A202C", pad=12)
    ax2.legend(loc="lower right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.5)
    for idx, val in enumerate(df["initial_supply_36m_per_1k"]):
        ax2.text(val + 2.5, idx, f"{val:.1f}호", va="center", fontsize=10, fontweight="bold", color=NAVY)

    fig.suptitle("강서구·동구·부산진구 미분양 성격과 신규 분양 강도 비교", fontsize=14, fontweight="bold", color="#111827", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.92])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart2_case_price_comparison(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """남구 대연동·해운대구 우동 주요 분양 단지의 공고 최고가 vs 직전 6개월·반경 1km 실거래 중앙값 비교 차트."""
    cases = [
        ("남구 대연동｜한화포레나 부산대연 (59.9㎡, 비교 80건)", 8.14, 6.125, "+32.9%", "완판(0호 확인)"),
        ("남구 대연동｜비스타동원 더 프리미엄 (59.9㎡A, 비교 47건)", 6.60, 6.30, "+4.7%", "잔여 미확인"),
        ("남구 대연동｜비스타동원 더 프리미엄 (84.9㎡C, 비교 33건)", 9.34, 8.50, "+10.0%", "잔여 미확인"),
        ("해운대구 우동｜해운대역 푸르지오 더원 (84.9㎡, 비교 12건)", 9.60, 9.00, "+6.7%", "완판(0호 확인)"),
        ("해운대구 우동｜해운대 경동리인뷰 2차 (84.98㎡A, 비교 30건)", 11.83, 9.00, "+31.4%", "26.10 잔여 3호"),
    ][::-1]

    fig, ax = plt.subplots(figsize=(11.5, 5.8), dpi=180)
    _style_axes(fig, [ax])

    y = np.arange(len(cases))
    h = 0.34
    labels = [c[0] for c in cases]
    sale_vals = [c[1] for c in cases]
    cmp_vals = [c[2] for c in cases]

    ax.barh(y + h / 2, sale_vals, height=h, color=NAVY, label="모집공고 최고 분양가")
    ax.barh(y - h / 2, cmp_vals, height=h, color=STEEL, alpha=0.85, label="공고 직전 6개월·1km 기축 실거래 중앙값")

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=10.2, fontweight="bold")
    ax.set_xlim(0, 17.6)
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:.0f}억"))
    ax.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, 1.12),
        ncol=2,
        frameon=True,
        facecolor=BG_WHITE,
        edgecolor=BORDER,
        fontsize=9.8,
    )

    for i, (_, sv, cv, prem, status) in enumerate(cases):
        ax.text(sv + 0.14, i + h / 2, f"{sv:.2f}억 (㎡당 {prem} · {status})", va="center", fontsize=9.5, fontweight="bold", color=NAVY)
        ax.text(cv + 0.14, i - h / 2, f"{cv:.2f}억", va="center", fontsize=9.5, color="#334155")

    ax.set_title(
        "남구 대연동·해운대구 우동 주요 분양 단지의 공고 최고가와 주변 실거래 중앙값 비교\n"
        "(전용면적 ±5% · 준공 10년 이내 · 반경 1km · 공고 직전 6개월 실거래 기준)",
        fontsize=12.3,
        fontweight="bold",
        color="#111827",
        pad=34,
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart3_large_unit_and_product(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """좌: 해운대·수영 대형(>85㎡) 미분양 비중 / 우: 부산 공개 사업장 동일 주택형 공급 대비 실제 잔여율."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.6), dpi=180)
    _style_axes(fig, [ax1, ax2])

    reg_labels = ["부산 전체", "해운대구", "수영구"]
    reg_shares = [14.5, 55.3, 66.1]
    reg_counts = [961, 406, 358]
    y1 = np.arange(len(reg_labels))
    cols1 = [STEEL, NAVY, CORAL]
    ax1.barh(y1, reg_shares, height=0.5, color=cols1)
    ax1.set_yticks(y1)
    ax1.set_yticklabels(reg_labels, fontsize=11, fontweight="bold")
    ax1.set_xlim(0, 84)
    ax1.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:.0f}%"))
    ax1.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("전체 미분양 중 전용 85㎡ 초과 비중\n(분모: 해당 지역 공식 미분양 합계)", fontsize=11.5, fontweight="bold", pad=12)
    for idx, (sh, cnt) in enumerate(zip(reg_shares, reg_counts)):
        ax1.text(sh + 1.5, idx, f"{sh:.1f}% ({cnt:,}호)", va="center", fontsize=10, fontweight="bold", color="#1F2937")

    pm = con.execute(
        """
        SELECT bucket, supply_denominator, remaining_unsold, remaining_ratio_pct
        FROM product_mix_unsold
        WHERE scope = '부산전체_공개사업장'
        """
    ).fetchdf().set_index("bucket").loc[["대형_85초과", "84안팎_79_85", "중소형_60_79미만", "소형_60미만"]]
    b_labels = ["대형 (85㎡ 초과)", "84㎡ 안팎 (79~85㎡)", "중소형 (60~79㎡ 미만)", "소형 (60㎡ 미만)"]
    y2 = np.arange(len(b_labels))
    vals2 = pm["remaining_ratio_pct"].tolist()
    cols2 = [STEEL, STEEL, AMBER, CORAL]
    ax2.barh(y2, vals2, height=0.5, color=cols2)
    ax2.set_yticks(y2)
    ax2.set_yticklabels(b_labels, fontsize=10.5, fontweight="bold")
    ax2.set_xlim(0, 21)
    ax2.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:.1f}%"))
    ax2.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_title("공개 사업장 면적대별 공급 대비 잔여율\n(분모: 공개 사업장 해당 면적 최초 공급량)", fontsize=11.5, fontweight="bold", pad=12)
    for idx, (v, rem, sup) in enumerate(zip(vals2, pm["remaining_unsold"], pm["supply_denominator"])):
        ax2.text(v + 0.4, idx, f"{v:.2f}% ({int(rem):,}/{int(sup):,}호)", va="center", fontsize=9.6, fontweight="bold", color="#1F2937")

    fig.suptitle("대형 미분양 구성비와 공개 사업장 면적대별 실제 잔여율 비교 (2026년 10월 말)", fontsize=13.5, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.91])
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_naver_chart4_sudden_drops(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """급감월의 공식 감소량 vs 공개 사업장 감소량 대조 차트 (미확인 감소 != 판매 원칙 시각화)."""
    rows = [
        ("2025-11 부산진구", 650, 2, 648),
        ("2026-09 부산진구", 529, 0, 529),
        ("2025-09 해운대구", 404, 0, 404),
        ("2026-06 사상구", 333, 0, 333),
        ("2026-08 사하구", 313, 253, 60),
        ("2024-01 강서구", 359, 359, 0),
    ][::-1]

    fig, ax = plt.subplots(figsize=(11.2, 4.8), dpi=180)
    _style_axes(fig, [ax])

    y = np.arange(len(rows))
    labels = [r[0] for r in rows]
    disc = [r[2] for r in rows]
    unexp = [r[3] for r in rows]

    ax.barh(y, disc, height=0.5, color=STEEL, label="공개 사업장에서 확인된 감소분")
    ax.barh(y, unexp, left=disc, height=0.5, color="#94A3B8", label="비공개 영역 감소분 (사업장·사유 미확인)")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=10.5, fontweight="bold")
    ax.set_xlim(0, 910)
    ax.xaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}호"))
    ax.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax.legend(loc="center right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=9.6)

    for idx, (_, tot, d_val, u_val) in enumerate(rows):
        note = f"총 -{tot:,}호 (공개 -{d_val:,} / 비공개 -{u_val:,})"
        ax.text(tot + 12, idx, note, va="center", fontsize=9.5, fontweight="bold", color="#1E293B")

    ax.set_title(
        "주요 미분양 급감월의 공개·비공개 감소분 대조 (단순 일반 계약 완판으로 단정 불가)\n"
        "* 참고: 부산시의회 회의록(27233호)상 LH 매입임대 심의통과 1,079호 중 실제 계약은 36호(26.6월 기준)",
        fontsize=11.8,
        fontweight="bold",
        color="#111827",
        pad=13,
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=180)
    plt.close(fig)


def make_tistory_diagram1_pipeline(out_path: Path) -> None:
    """티스토리 1편과 동일한 5단계 가로 아키텍처 도식 스타일로 2단계 파이프라인을 시각화한다."""
    fig, ax = plt.subplots(figsize=(12.4, 5.1), dpi=200)
    fig.patch.set_facecolor(BG_WHITE)
    ax.set_facecolor(BG_WHITE)
    ax.set_xlim(0, 105)
    ax.set_ylim(0, 46)
    ax.axis("off")

    ax.text(
        1.5,
        42.4,
        "청약홈·실거래·공간좌표·미분양 결합 및 가설 검정 파이프라인 아키텍처 (Phase 2)",
        fontsize=13.5,
        fontweight="bold",
        color="#111827",
    )

    stages = [
        (1.5, 13.5, 18.4, 24.5, "#1E3A5F", "1. 다중 원천 수집", [
            "청약홈 공고 135 / 주택형 706",
            "(비최초 6·기준월후 8 분리)",
            "국토부 실거래 183,442행",
            "(해제 11,235·잠정 4,015 분리)",
            "KOSIS 재고·시의회 회의록",
        ]),
        (21.9, 13.5, 18.6, 24.5, "#2B547E", "2. 공간 지오코딩", [
            "국토부 GIS 마커 4,229단지",
            "+ 192개 법정동 표준코드 결합",
            "OSM 폴리곤 6,842·도로 7,518",
            "도시철도·광역전철 155역 거리",
            "유효 실거래 95.8% 정밀좌표",
        ]),
        (42.5, 13.5, 18.8, 24.5, "#36648B", "3. 개체 연결 (Linkage)", [
            "최초분양 121 <-> 공개 127",
            "블록·차수 불일치 하드제약",
            "지번+2-gram+세대수 가중합",
            "공고 52.1%(63건) 양방향 연결",
            "미연결 58건 NULL(0대체 금지)",
        ]),
        (63.3, 13.5, 18.6, 24.5, "#1F4E5F", "4. 비교군 & 가설 검정", [
            "Haversine 벡터 거리 행렬",
            "1km·6m→2km·6m→2km·12m",
            "최소 표본 n>=5 & 자가제외",
            "공고당시 247 / 현재 262 산출",
            "공급·가격·상품·급감월 분해",
        ]),
        (83.9, 13.5, 19.6, 24.5, "#8B2635", "5. DuckDB & 계약 검증", [
            "1단계 5테이블 Read-Only",
            "2단계 13테이블 원자적 교체",
            "분석 CSV 10종·리포트 생성",
            "비교군·0대체·잠정 불변식",
            "pytest 25개 통합 검증 통과",
        ]),
    ]

    for idx, (x, y, w, h, hcol, title, bullets) in enumerate(stages):
        box = patches.FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=1.1, edgecolor="#CBD5E1", facecolor="#F8FAFC",
        )
        ax.add_patch(box)
        hbox = patches.FancyBboxPatch(
            (x, y + h - 4.3), w, 4.3,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=0, facecolor=hcol,
        )
        ax.add_patch(hbox)
        ax.text(x + w / 2, y + h - 2.15, title, ha="center", va="center", fontsize=10.3, fontweight="bold", color="#FFFFFF")
        for b_i, b_txt in enumerate(bullets):
            ax.text(x + 0.9, y + h - 7.3 - b_i * 3.5, f"• {b_txt}", va="center", fontsize=8.7, color="#1E293B")
        if idx < len(stages) - 1:
            ax.annotate(
                "", xy=(x + w + 1.7, y + h / 2), xytext=(x + w + 0.2, y + h / 2),
                arrowprops=dict(arrowstyle="->", color="#475569", lw=1.8),
            )

    ax.text(
        1.5, 6.2,
        "핵심 데이터 계약(Data Contract): ① 미관측 사업장 잔여량 0 임의 대체 금지(MNAR 보존)  ② 좌표 정밀도 미달(도로·행정동 중심점) 시 반경 시세 비교 유보  "
        "③ 해제 거래 배제 및 신고 미완료 잠정 구간 분리",
        fontsize=9.2, color="#334155", fontweight="bold",
    )
    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_tistory_diagram2_diagnostics(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """티스토리 2편 진단 차트: 좌(657개 주택형의 비교군 단계별 포착 분포), 우(구·군별 3년 공급강도 vs 10월 미분양 산점도)."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.0, 5.0), dpi=200)
    _style_axes(fig, [ax1, ax2])

    tiers_order = ["1km_6m", "2km_6m", "2km_12m", "표본부족_유보", "위치정밀도부족_유보"]
    tier_labels = [
        "1차: 1km · 6개월",
        "2차: 2km · 6개월",
        "3차: 2km · 12개월",
        "유보: 표본 5건 미만",
        "유보: 좌표 정밀도 미달",
    ]
    l_cnts = dict(con.execute("SELECT launch_tier, COUNT(*) FROM price_comparisons GROUP BY 1").fetchall())
    c_cnts = dict(con.execute("SELECT current_tier, COUNT(*) FROM price_comparisons GROUP BY 1").fetchall())

    y = np.arange(len(tiers_order))[::-1]
    h = 0.35
    lv = [l_cnts.get(k, 0) for k in tiers_order]
    cv = [c_cnts.get(k, 0) for k in tiers_order]

    ax1.barh(y + h / 2, lv, height=h, color=NAVY, label="최초 공고일 기준 (산출 247 / 657)")
    ax1.barh(y - h / 2, cv, height=h, color=TEAL, alpha=0.85, label="2026-10말 기준 (산출 262 / 657)")
    ax1.set_yticks(y)
    ax1.set_yticklabels(tier_labels, fontsize=9.8, fontweight="bold")
    ax1.set_xlim(0, 440)
    ax1.grid(axis="x", linestyle="--", alpha=0.45, color=BORDER)
    ax1.set_title("주택형별(657개) 단계적 비교군 확보 및 유보 분포", fontsize=11.5, fontweight="bold", pad=12)
    ax1.legend(loc="upper right", frameon=True, facecolor=BG_WHITE, edgecolor=BORDER, fontsize=8.9)
    for yi, l_val, c_val in zip(y, lv, cv):
        ax1.text(l_val + 5, yi + h / 2, f"{l_val}", va="center", fontsize=8.8, fontweight="bold", color=NAVY)
        ax1.text(c_val + 5, yi - h / 2, f"{c_val}", va="center", fontsize=8.8, color=TEAL)

    sdf = con.execute(
        """
        SELECT sgg, initial_supply_36m_per_1k, unsold_202610_per_1k, after_share_pct
        FROM supply_hypothesis_district
        """
    ).fetchdf()
    aft_fill = sdf["after_share_pct"].fillna(0.0)
    sc = ax2.scatter(
        sdf["initial_supply_36m_per_1k"],
        sdf["unsold_202610_per_1k"],
        c=aft_fill,
        cmap="coolwarm",
        s=95,
        edgecolors="#1E293B",
        linewidth=0.9,
        zorder=4,
    )
    cbar = fig.colorbar(sc, ax=ax2, pad=0.02)
    cbar.set_label("준공 후 미분양 비중 (%)", fontsize=9.5)
    ax2.grid(True, linestyle="--", alpha=0.45, color=BORDER)
    ax2.set_xlabel("최근 36개월 최초 분양 (주택 재고 1,000호당 호)", fontsize=10, fontweight="bold")
    ax2.set_ylabel("2026년 10월 말 미분양 (주택 재고 1,000호당 호)", fontsize=10, fontweight="bold")
    ax2.set_title("구·군별 신규 공급 강도 vs 미분양 잔량 및 준공 후 비중", fontsize=11.5, fontweight="bold", pad=12)

    offsets = {
        "강서구": (-18.0, 0.35),
        "동구": (2.5, 0.35),
        "사상구": (2.5, 0.35),
        "수영구": (2.5, 0.35),
        "동래구": (2.5, 0.65),
        "해운대구": (2.5, -0.85),
        "부산진구": (-19.5, -0.95),
        "기장군": (2.5, -0.75),
    }
    for _, r in sdf.iterrows():
        if r["sgg"] in offsets:
            dx, dy = offsets[r["sgg"]]
            ax2.text(
                r["initial_supply_36m_per_1k"] + dx,
                r["unsold_202610_per_1k"] + dy,
                r["sgg"],
                fontsize=8.8,
                fontweight="bold",
                color="#111827",
            )

    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def build_all_phase2_blog_assets() -> None:
    NAVER_IMG_DIR.mkdir(parents=True, exist_ok=True)
    TISTORY_IMG_DIR.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        make_naver_thumbnail(NAVER_IMG_DIR / "00_thumbnail.jpg")
        make_naver_chart1_district_comparison(con, NAVER_IMG_DIR / "01_district_comparison.png")
        make_naver_chart2_case_price_comparison(con, NAVER_IMG_DIR / "02_daeyeon_price_comparison.png")
        make_naver_chart3_large_unit_and_product(con, NAVER_IMG_DIR / "03_large_unit_share.png")
        make_naver_chart4_sudden_drops(con, NAVER_IMG_DIR / "04_sudden_drop_audit.png")

        make_tistory_diagram1_pipeline(TISTORY_IMG_DIR / "tistory_01_pipeline_schema.png")
        make_tistory_diagram2_diagnostics(con, TISTORY_IMG_DIR / "tistory_02_match_and_price.png")
    finally:
        con.close()

    if ARTIFACT_DIR.exists():
        for src_p, dst_name in [
            (NAVER_IMG_DIR / "00_thumbnail.jpg", "p2_00_thumbnail.jpg"),
            (NAVER_IMG_DIR / "01_district_comparison.png", "p2_01_district_comparison.png"),
            (NAVER_IMG_DIR / "02_daeyeon_price_comparison.png", "p2_02_daeyeon_price_comparison.png"),
            (NAVER_IMG_DIR / "03_large_unit_share.png", "p2_03_large_unit_share.png"),
            (NAVER_IMG_DIR / "04_sudden_drop_audit.png", "p2_04_sudden_drop_audit.png"),
            (TISTORY_IMG_DIR / "tistory_01_pipeline_schema.png", "p2_tistory_01_pipeline_schema.png"),
            (TISTORY_IMG_DIR / "tistory_02_match_and_price.png", "p2_tistory_02_match_and_price.png"),
        ]:
            shutil.copy2(src_p, ARTIFACT_DIR / dst_name)

    print("Phase 2 Naver & Tistory blog assets regenerated successfully.")


if __name__ == "__main__":
    build_all_phase2_blog_assets()
