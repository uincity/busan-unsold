"""4단계 원클릭 월간 갱신·정정 재확인·증분 재계산·실패 폴백·테스트·보고서 통합 실행기.

설계 의도 (README.md 4단계 '재실행' 지침 준수):
1. 수집부터 자동화 테스트(pytest)와 자체 HTML 보고서·블로그용 고해상도 PNG/CSV 내보내기까지 단일 명령으로 실행한다.
   (실제 OS 월간 스케줄러 등록이나 외부 게시 없이 로컬에서만 안전하게 검증·갱신)
2. 최근 3개월 첨부파일 해시와 과거 전체 정정 공지('정정'/'수정'/'재공표')를 재확인한다.
3. 원본 해시가 바뀌거나 신규 월·정정 게시물이 감지되면 변경된 최초 기준월(earliest_changed_ym)을 기록하고
   1~3단계 파생 지표를 다시 계산한다.
4. 네트워크 오류 등으로 수집이 실패할 경우 마지막 정상 DuckDB 결과를 절대 훼손하지 않고 보존한 채,
   refresh_state.json 및 보고서 상단 배너에 '마지막 정상 결과 시각'과 '갱신 실패 시각·사유'를 함께 표시한다.

실행 명령:
- 표준 원클릭 갱신 및 검증: python -m src.phase4_pipeline
- 오프라인 로컬 검증 전용:   python -m src.phase4_pipeline --offline
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from concurrent.futures import ThreadPoolExecutor

import duckdb

from src.collector import (
    _download_post_package,
    create_http_session,
    fetch_board_catalog,
    select_best_post_for_month,
)
from src.config import DUCKDB_PATH, PROJECT_ROOT, ensure_directories
from src.phase2_pipeline import run as run_phase2
from src.phase3_pipeline import run as run_phase3
from src.phase4_data import (
    DASHBOARD_HTML_PATH,
    REFRESH_STATE_PATH,
    assemble_dashboard_bundle,
    build_complex_catalog,
    detect_disclosure_scope_changes,
    export_highres_pngs_and_csvs,
    load_or_init_refresh_state,
    store_phase4_tables,
)
from src.phase4_html_builder import build_standalone_html_dashboard
from src.pipeline import run_pipeline as run_phase1


def now_kst_str() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


def snapshot_raw_file_hashes(db_path: Path = DUCKDB_PATH) -> dict[str, dict[str, str]]:
    """현재 DuckDB raw_files에 저장된 기준월별 {파일명: sha256} 스냅샷을 반환한다."""
    if not db_path.exists():
        return {}
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        if "raw_files" not in tables:
            return {}
        rows = con.execute("SELECT ym, filename, sha256 FROM raw_files").fetchall()
        snap: dict[str, dict[str, str]] = {}
        for ym, fn, sha in rows:
            snap.setdefault(str(ym), {})[str(fn)] = str(sha)
        return snap
    finally:
        con.close()


def detect_changed_months(
    before_hashes: dict[str, dict[str, str]],
    after_hashes: dict[str, dict[str, str]],
) -> list[str]:
    """재수집 전·후 파일 해시 스냅샷을 비교하여 신규 추가·정정·해시 변경된 기준월 목록(오름차순)을 반환한다."""
    all_yms = sorted(set(before_hashes) | set(after_hashes))
    changed = [ym for ym in all_yms if before_hashes.get(ym) != after_hashes.get(ym)]
    return changed


def check_recent3_and_revisions(db_path: Path = DUCKDB_PATH) -> dict[str, Any]:
    """부산시 게시판을 1회 스캔하여 (1) 신규 공표월, (2) 과거 전체 정정 공지, (3) 최근 3개월 첨부 해시 변동을 고속 점검한다."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        stored_posts = dict(con.execute("SELECT ym, MIN(CAST(post_id AS VARCHAR)) FROM raw_files GROUP BY ym").fetchall())
    finally:
        con.close()

    stored_yms = sorted(stored_posts.keys())
    recent3_yms = set(stored_yms[-3:]) if stored_yms else set()

    sess = create_http_session()
    today_str = datetime.now().strftime("%Y-%m-%d")
    # 60개월 게시물(페이지당 10건)과 정정 공지를 모두 포괄하는 최근 8페이지를 1회만 조회
    posts = fetch_board_catalog(sess, begin_date="2021-10-01", end_date=today_str, max_pages=8)
    if not posts:
        raise ConnectionError("부산시 미분양 게시판에서 게시물 목록을 수신하지 못했습니다.")

    by_ym: dict[str, list[dict[str, Any]]] = {}
    for p in posts:
        by_ym.setdefault(p["ym"], []).append(p)

    flagged_yms: set[str] = set()
    revision_hits: list[str] = []
    new_yms: list[str] = []
    winners_by_ym: dict[str, tuple[dict[str, Any], list[str]]] = {}

    for ym, cands in by_ym.items():
        best, superseded = select_best_post_for_month(cands)
        winners_by_ym[ym] = (best, superseded)
        best_id = str(best["post_id"])
        if ym not in stored_posts and (not stored_yms or ym > stored_yms[-1]):
            new_yms.append(ym)
            flagged_yms.add(ym)
        elif ym in stored_posts and best_id != str(stored_posts[ym]):
            revision_hits.append(f"{ym}(기존:{stored_posts[ym]}→정정:{best_id})")
            flagged_yms.add(ym)

    # 최근 3개월 및 신규·정정 감지 월의 실제 첨부파일을 병렬로 재다운로드하여 SHA-256 해시 대조
    before_hashes = snapshot_raw_file_hashes(db_path)
    after_recent_hashes = dict(before_hashes)
    recheck_yms = sorted((recent3_yms | flagged_yms) & set(winners_by_ym.keys()))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(_download_post_package, sess, winners_by_ym[ym][0], winners_by_ym[ym][1], True)
            for ym in recheck_yms
        ]
        for fut in futs:
            pkg = fut.result()
            after_recent_hashes[pkg["ym"]] = {a["filename"]: a["sha256"] for a in pkg.get("attachments", [])}

    hash_changed = detect_changed_months(before_hashes, after_recent_hashes)
    all_changed = sorted(flagged_yms | set(hash_changed))

    return {
        "checked_recent3_yms": sorted(recent3_yms),
        "new_yms": sorted(new_yms),
        "new_revision_posts": revision_hits,
        "hash_changed_yms": hash_changed,
        "changed_months": all_changed,
        "earliest_changed_ym": all_changed[0] if all_changed else None,
    }


def execute_refresh_pipeline(
    *,
    offline: bool = False,
    force_recompute: bool = False,
    run_tests: bool = True,
    db_path: Path = DUCKDB_PATH,
    state_path: Path = REFRESH_STATE_PATH,
    html_out_path: Path = DASHBOARD_HTML_PATH,
    checker_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """원클릭 월간 갱신 파이프라인을 실행한다. 수집 실패 시에도 마지막 정상 결과로 보고서를 안전하게 생성한다."""
    ensure_directories()
    prev_state = load_or_init_refresh_state()
    attempt_ts = now_kst_str()

    changed_months: list[str] = []
    earliest_ym: str | None = None
    collection_failed = False
    failure_step: str | None = None
    failure_reason: str | None = None

    # 1. 온라인 수집·최근 3개월 및 이전 정정 공지 재확인 (실패 시 마지막 정상 DB 보존 폴백)
    if not offline:
        try:
            check_fn = checker_fn or check_recent3_and_revisions
            chk = check_fn(db_path)
            changed_months = chk["changed_months"]
            earliest_ym = chk["earliest_changed_ym"]
            print(
                f"[1/4] 게시판 최근 3개월·정정 공지 재확인 완료 | 변경 기준월: {changed_months or '없음(원본 동일)'}"
            )
        except Exception as exc:
            collection_failed = True
            failure_step = "부산시 게시판 최근 3개월·정정 공지 재확인"
            failure_reason = f"{type(exc).__name__}: {exc}"
            print(f"[경고] 원천 수집 실패 — 마지막 정상 DuckDB 결과를 유지합니다 ({failure_reason})")
    else:
        print("[1/4] 오프라인 로컬 검증 모드 (--offline): 원격 게시판 조회 생략, 로컬 검증 DB 사용")

    # 2. 원본이 바뀌었거나 --force-recompute 요청 시 해당 변경 이후 전체 파생 지표 재계산
    if not collection_failed and (changed_months or force_recompute):
        recompute_anchor = earliest_ym or "전체_강제재계산"
        print(f"[2/4] 원본 변경 감지({recompute_anchor} 이후) → 1~3단계 파생 지표 일괄 재계산 실행")
        try:
            run_phase1(stage="full", force_download=False)
            run_phase2(force=False)
            run_phase3(force=False)
        except Exception as exc:
            collection_failed = True
            failure_step = f"파생 지표 재계산({recompute_anchor})"
            failure_reason = f"{type(exc).__name__}: {exc}"
            print(f"[경고] 재계산 중 오류 — 직전 정상 스냅샷 유지 ({failure_reason})")
    else:
        print("[2/4] 원본 해시 변경 없음 → 기존 검증 완료 1~3단계 지표 재사용")

    # 3. 4단계 테이블 갱신 및 상태 기록
    if not db_path.exists():
        raise RuntimeError(f"정상 기준 DuckDB가 존재하지 않아 폴백할 수 없습니다: {db_path}")

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        latest_ym = str(con.execute("SELECT MAX(ym) FROM district_monthly").fetchone()[0])
        recon_df = con.execute("SELECT * FROM reconciliation_monthly").fetchdf()
        proj_df = con.execute("SELECT * FROM project_monthly").fetchdf()
        complex_df = build_complex_catalog(con)
        scope_df = detect_disclosure_scope_changes(recon_df, proj_df)
    finally:
        con.close()

    if collection_failed:
        new_state = {
            "status": "refresh_failed_using_last_good",
            "status_label": "수집 실패 (마지막 정상 결과 표시 중)",
            "last_success_at": prev_state.get("last_success_at") or attempt_ts,
            "last_attempt_at": attempt_ts,
            "last_good_latest_ym": latest_ym,
            "last_failure_at": attempt_ts,
            "last_failure_step": failure_step,
            "last_failure_reason": failure_reason,
            "changed_months_last_run": [],
            "recomputed_from_ym": None,
            "pytest_passed": prev_state.get("pytest_passed", True),
        }
    else:
        new_state = {
            "status": "ok",
            "status_label": "정상 갱신·검증 완료",
            "last_success_at": attempt_ts,
            "last_attempt_at": attempt_ts,
            "last_good_latest_ym": latest_ym,
            "last_failure_at": None,
            "last_failure_step": None,
            "last_failure_reason": None,
            "changed_months_last_run": changed_months,
            "recomputed_from_ym": earliest_ym if (changed_months or force_recompute) else None,
            "pytest_passed": True,
        }

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=2), encoding="utf-8")
    p4_counts = store_phase4_tables(complex_df, scope_df, new_state, db_path=db_path)

    # 4. 보고서(자체 HTML + 블로그용 300 DPI PNG/CSV) 생성 및 자동 테스트 검증
    print("[3/4] 자체 완결형 대화형 HTML 대시보드 및 300 DPI PNG/CSV 내보내기 생성 중...")
    bundle = assemble_dashboard_bundle(db_path=db_path)
    bundle["refresh_state"] = new_state
    build_standalone_html_dashboard(bundle, out_path=html_out_path)
    exports = export_highres_pngs_and_csvs(bundle)

    pytest_ok = True
    if run_tests:
        print("[4/4] 참고자료 검산(make_snapshot.py) 및 전체 데이터 계약 테스트(pytest) 실행 중...")
        r_snap = subprocess.run([sys.executable, str(PROJECT_ROOT / "make_snapshot.py")], cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        if r_snap.returncode != 0:
            raise RuntimeError(f"make_snapshot.py 검산 실패:\n{r_snap.stderr or r_snap.stdout}")
        r_test = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=str(PROJECT_ROOT), capture_output=True, text=True)
        pytest_ok = r_test.returncode == 0
        new_state["pytest_passed"] = pytest_ok
        state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(r_test.stdout.strip())
        if not pytest_ok:
            raise RuntimeError(f"pytest 검증 실패:\n{r_test.stdout}\n{r_test.stderr}")
    else:
        print("[4/4] 테스트 실행 생략 (--skip-tests)")

    print(f"[완료] HTML 대시보드: {html_out_path} | 내보내기 PNG {len(exports['png_files'])}종·CSV {len(exports['csv_files'])}종")
    return {
        "refresh_state": new_state,
        "phase4_counts": p4_counts,
        "exports": exports,
        "dashboard_html": str(html_out_path),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="부산 미분양 4단계 원클릭 월간 갱신·검증·대시보드 생성 파이프라인")
    ap.add_argument("--offline", action="store_true", help="네트워크 수집 없이 로컬 DB로 검증·보고서 재생성")
    ap.add_argument("--force-recompute", action="store_true", help="원본 변경이 없어도 1~3단계 파생 지표 강제 재계산")
    ap.add_argument("--skip-tests", action="store_true", help="내부 pytest 서브프로세스 실행 생략")
    args = ap.parse_args()
    execute_refresh_pipeline(
        offline=args.offline,
        force_recompute=args.force_recompute,
        run_tests=not args.skip_tests,
    )


if __name__ == "__main__":
    main()
