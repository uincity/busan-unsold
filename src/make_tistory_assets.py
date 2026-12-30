"""티스토리 기술 블로그('데이터분석' 카테고리) 포스팅용 최소 핵심 다이어그램(2종) 생성 및 DB 프로파일 출력."""
from __future__ import annotations

import shutil
from pathlib import Path

import duckdb
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np

from src.config import DUCKDB_PATH, REPORTS_DIR

TISTORY_DIR = REPORTS_DIR / "tistory_post_phase1"
IMG_DIR = TISTORY_DIR / "images"
ARTIFACT_DIR = Path(r"C:\Users\정민철\.gemini\antigravity\brain\fa307d1a-68ca-4b90-bb9e-72b02d232338")

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False


def make_pipeline_architecture_diagram(out_path: Path) -> None:
    """수집 -> 고속 OOXML 파싱 -> 개체 식별 -> DuckDB 정규화 -> 3중 대사 및 pytest 검증 아키텍처 도식."""
    fig, ax = plt.subplots(figsize=(12.2, 5.0), dpi=200)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FFFFFF")
    ax.set_xlim(0, 104)
    ax.set_ylim(0, 45)
    ax.axis("off")

    ax.text(
        1.5,
        41.8,
        "부산 미분양 행정 원표 수집·정규화·정합성 검증 파이프라인 아키텍처 (Phase 1)",
        fontsize=13.5,
        fontweight="bold",
        color="#111827",
    )

    stages = [
        (1.5, 14.5, 18.2, 23, "#1E3A5F", "1. 수집 (Collector)", [
            "TLS 1.2 / SECLEVEL=1",
            "날짜필터 확장 (60개월)",
            "정정·수정본 우선 선택",
            "SHA-256 멱등 매니페스트",
            "수동 폴백 (data/manual)",
        ]),
        (21.7, 14.5, 18.5, 23, "#2B547E", "2. 고속 파싱 (Parser)", [
            "lxml OOXML 직접 파싱",
            "(10.9s → 0.03s / 파일)",
            "병합셀 잔존노드 마스킹",
            "무표기 소계·시군구 보정",
            "이미지 PDF 결측 분리",
        ]),
        (42.2, 14.5, 18.8, 23, "#36648B", "3. 개체 식별 & 피처", [
            "복합키 project_uid 생성",
            "(지번/블록+차수+승인연도)",
            "경자청 행정구역 통합",
            "월말 확정치 Lag 차분",
            "주택유형 확인등급 분류",
        ]),
        (63.0, 14.5, 17.8, 23, "#1F4E5F", "4. DuckDB SSOT", [
            "raw_files (83)",
            "district_monthly (1,020)",
            "project_monthly (2,917)",
            "unit_monthly (12,296)",
            "project_master (127)",
            "reconciliation (1,020)",
        ]),
        (82.8, 14.5, 19.5, 23, "#8B2635", "5. 대사 & 계약 검증", [
            "3중 대사(총괄·세부·공개)",
            "공개율·선택편향 정량화",
            "표 이탈 vs 완판 분리",
            "KOSIS 외부통계 교차대조",
            "pytest 15개 불변식 검증",
        ]),
    ]

    for x, y, w, h, header_col, title, bullets in stages:
        rect_bg = patches.FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=1.1,
            edgecolor="#CBD5E1",
            facecolor="#F8FAFC",
        )
        ax.add_patch(rect_bg)

        rect_hdr = patches.FancyBboxPatch(
            (x, y + h - 4.3),
            w,
            4.3,
            boxstyle="round,pad=0.25,rounding_size=0.8",
            linewidth=0,
            facecolor=header_col,
        )
        ax.add_patch(rect_hdr)
        ax.text(x + w / 2, y + h - 2.15, title, ha="center", va="center", fontsize=9.4, fontweight="bold", color="white")

        step_y = 2.7 if len(bullets) <= 5 else 2.35
        for b_idx, b_txt in enumerate(bullets):
            ax.text(x + 0.7, y + h - 6.8 - b_idx * step_y, f"· {b_txt}", ha="left", va="center", fontsize=7.9, color="#1F2937")

    arrow_xs = [(20.0, 21.4), (40.5, 41.9), (61.3, 62.7), (81.1, 82.5)]
    for x0, x1 in arrow_xs:
        ax.annotate(
            "",
            xy=(x1, 26),
            xytext=(x0, 26),
            arrowprops=dict(arrowstyle="->", color="#475569", lw=1.8),
        )

    footer_box = patches.FancyBboxPatch(
        (1.5, 2.2),
        100.8,
        8.8,
        boxstyle="round,pad=0.25,rounding_size=0.6",
        linewidth=1.0,
        edgecolor="#CBD5E1",
        facecolor="#F1F5F9",
    )
    ax.add_patch(footer_box)
    ax.text(
        3.2,
        8.1,
        "핵심 데이터 정합성 원칙 (Data Integrity Rules)",
        fontsize=8.8,
        fontweight="bold",
        color="#0F172A",
        va="center",
    )
    ax.text(
        3.2,
        4.6,
        "① 비공개(54개 단지, 5,293호) 임의 추정 금지(MNAR 분리)   "
        "② 당월 15일 중간집계 비교열(25개월) 폐기 및 월말 확정치 차분   "
        "③ 잔여>0 표 이탈 단지(22곳) 완판 오분류 차단",
        fontsize=8.3,
        color="#334155",
        va="center",
    )

    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def make_eda_diagnostic_figure(con: duckdb.DuckDBPyConnection, out_path: Path) -> None:
    """기술 포스팅용 핵심 진단 차트 1장 (좌: 36개월 공개율 및 비공개 물량 추이 / 우: 구군별 준공후 비중 vs 공개율 산점도)."""
    ts = con.execute(
        """
        SELECT ym, official_total, disclosed_total, unverified_total, disclosure_rate_pct, detail_availability
        FROM reconciliation_monthly
        WHERE is_city_total = TRUE AND ym >= '2023-11'
        ORDER BY ym
        """
    ).fetchdf()

    sc = con.execute(
        """
        SELECT d.sgg, d.total_unsold, d.after_completion_unsold,
               ROUND(d.after_completion_unsold * 100.0 / d.total_unsold, 1) AS after_pct,
               r.disclosure_rate_pct
        FROM district_monthly d
        JOIN reconciliation_monthly r ON d.ym = r.ym AND d.sgg = r.sgg
        WHERE d.ym = '2026-10' AND d.is_city_total = FALSE AND d.total_unsold > 0
        """
    ).fetchdf()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.8, 5.1), dpi=200)
    fig.patch.set_facecolor("#FFFFFF")

    for ax in (ax1, ax2):
        ax.set_facecolor("#FAFBFD")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#CBD5E1")
        ax.spines["bottom"].set_color("#CBD5E1")

    x = np.arange(len(ts))
    ax1.plot(x, ts["official_total"], color="#1E3A5F", lw=2.2, label="공식 전체 미분양(총괄표)")
    disc_series = ts["disclosed_total"].astype("float")
    ax1.plot(x, disc_series, color="#C94A38", lw=2.0, marker="o", markersize=3.5, label="공개 사업장 합계(업체별현황)")

    miss_idx = ts.index[ts["detail_availability"] != "엑셀상세_확보"].tolist()
    if miss_idx:
        ax1.axvspan(min(miss_idx) - 0.4, max(miss_idx) + 0.4, color="#94A3B8", alpha=0.22, label="이미지 PDF 구간(정형결측 8개월)")

    ticks = [i for i in range(0, len(ts), 5)]
    if (len(ts) - 1) not in ticks:
        ticks.append(len(ts) - 1)
    ax1.set_xticks(ticks)
    ax1.set_xticklabels([ts.loc[i, "ym"][2:].replace("-", ".") for i in ticks], fontsize=9)
    ax1.yaxis.set_major_formatter(ticker.StrMethodFormatter("{x:,.0f}"))
    ax1.set_ylim(0, 9600)
    ax1.grid(axis="y", color="#E2E8F0", lw=0.8)
    ax1.set_title("공식 미분양 총량 vs 공개 세부내역 합계 (2023.11~2026.10)", fontsize=11.5, fontweight="bold", loc="left", pad=10)
    ax1.legend(fontsize=8.3, frameon=True, facecolor="white", edgecolor="#CBD5E1", loc="upper left")

    sizes = sc["total_unsold"] * 0.38 + 32
    ax2.scatter(
        sc["after_pct"],
        sc["disclosure_rate_pct"],
        s=sizes,
        color="#2B547E",
        alpha=0.72,
        edgecolors="#1E3A5F",
        linewidth=1.2,
        zorder=4,
    )

    # 밀집 구간 라벨 충돌 방지를 위한 구군별 개별 오프셋 지정
    offsets = {
        "강서구": (4, 14),
        "연제구": (14, -7),
        "해운대구": (-10, -16),
        "남구": (-8, 22),
        "기장군": (18, 13),
        "수영구": (14, -14),
        "동래구": (14, 1),
        "사상구": (8, 8),
        "북구": (6, 5),
        "부산진구": (7, 5),
        "금정구": (-24, 9),
        "사하구": (-28, 8),
        "동구": (-42, 8),
        "서구": (-38, -11),
        "영도구": (-48, -4),
    }
    for _, r in sc.iterrows():
        dx, dy = offsets.get(r["sgg"], (5, 5))
        ax2.annotate(
            f"{r['sgg']}({int(r['total_unsold']):,})",
            (r["after_pct"], r["disclosure_rate_pct"]),
            xytext=(dx, dy),
            textcoords="offset points",
            fontsize=8.1,
            color="#1F2937",
            arrowprops=dict(arrowstyle="-", color="#94A3B8", lw=0.6) if abs(dx) + abs(dy) >= 18 else None,
        )

    ax2.set_xlabel("준공 후 미분양 비중 (%)", fontsize=9.5, fontweight="bold")
    ax2.set_ylabel("사업장 세부내역 공개율 (%)", fontsize=9.5, fontweight="bold")
    ax2.set_xlim(-8, 112)
    ax2.set_ylim(-10, 110)
    ax2.axhline(20.1, color="#C94A38", ls="--", lw=1.0, alpha=0.7)
    ax2.text(56, 22.0, "부산 전체 공개율 20.1%", fontsize=8.2, color="#C94A38", fontweight="bold")
    ax2.grid(True, color="#E2E8F0", lw=0.8)
    ax2.set_title("구·군별 준공 후 비중 vs 공개율 분포 (2026.10, 원 크기=물량)", fontsize=11.5, fontweight="bold", loc="left", pad=10)

    plt.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def main() -> None:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    p1 = IMG_DIR / "tistory_01_pipeline_schema.png"
    p2 = IMG_DIR / "tistory_02_eda_diagnostics.png"

    make_pipeline_architecture_diagram(p1)
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        make_eda_diagnostic_figure(con, p2)
        print("=== DUCKDB TABLE SUMMARY ===")
        for tbl in ("raw_files", "district_monthly", "project_monthly", "project_unit_monthly", "project_master", "reconciliation_monthly"):
            cnt = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            cols = con.execute(f"DESCRIBE {tbl}").fetchdf()[["column_name", "column_type"]]
            print(f"{tbl}: rows={cnt}, cols={len(cols)}")
    finally:
        con.close()

    for p in (p1, p2):
        shutil.copy2(p, ARTIFACT_DIR / p.name)
        print("Saved:", p)


if __name__ == "__main__":
    main()
