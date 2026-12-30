"""부산광역시 미분양주택 현황 게시판 수집기 및 수동 원본 병합 모듈.

왜 이렇게 설계했는가:
1. 한국 공공기관 웹서버(busan.go.kr)는 구형 TLS 암호수트를 사용하여 Python 3.12+ 기본 OpenSSL 설정에서
   연결이 강제 종료되므로 SECLEVEL=1 호환 어댑터를 세션에만 국소 적용한다.
2. 동일 기준월에 본공표와 '(정정)'/'(수정)' 게시물이 공존할 경우 정정본을 우선 채택하고 이력을 남긴다.
3. 동일 파일 재실행 시 SHA-256 해시를 검증하여 중복 다운로드를 방지하고, 자동 수집 실패 시
   data/manual/ 폴더의 수동 투입 원본을 동일한 메타 구조로 병합한다.
"""
from __future__ import annotations

import hashlib
import json
import re
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.config import (
    BUSAN_BASE_URL,
    BUSAN_BOARD_URL,
    MANIFEST_PATH,
    MANUAL_DIR,
    PROJECT_ROOT,
    RAW_BUSAN_DIR,
    ensure_directories,
)

REVISION_KEYWORDS = ("정정", "수정", "재공표")


class LegacyTLSAdapter(HTTPAdapter):
    """공공기관 레거시 TLS 핸드셰이크(TLS 1.2 고정 및 재시도) 호환을 위한 HTTPS 어댑터."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0)
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


def create_http_session() -> requests.Session:
    """재시도 정책과 TLS 1.2 호환 어댑터가 적용된 HTTP 세션을 생성한다."""
    retry_strategy = Retry(
        total=4,
        connect=4,
        read=4,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
    )
    session = requests.Session()
    session.mount(
        "https://",
        LegacyTLSAdapter(pool_connections=10, pool_maxsize=10, max_retries=retry_strategy),
    )
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
    )
    return session


def extract_ym_from_title(title: str) -> str | None:
    """게시물 제목에서 기준월(YYYY-MM)을 추출한다. 미분양 게시물이 아니면 None을 반환한다."""
    if "미분양" not in title:
        return None
    match = re.search(r"(20\d{2})\s*년\s*(\d{1,2})\s*월", title)
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if not (1 <= month <= 12):
        return None
    return f"{year:04d}-{month:02d}"


def is_revision_title(title: str) -> bool:
    """제목에 정정·수정·재공표 키워드가 포함되어 있는지 판별한다."""
    return any(keyword in title for keyword in REVISION_KEYWORDS)


def select_best_post_for_month(candidates: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """동일 기준월 후보 게시물 중 최우선 게시물을 선택하고 대체된 이전 게시물 ID 목록을 반환한다.

    우선순위:
    1) 정정/수정 키워드 포함 여부 (True 우선)
    2) 게시일(post_date) 최신순
    3) 게시물 고유번호(post_id) 큰 순서
    """
    if not candidates:
        raise ValueError("후보 게시물 목록이 비어 있습니다.")

    def sort_key(post: dict[str, Any]) -> tuple[int, str, int]:
        rev_flag = 1 if is_revision_title(post.get("title", "")) else 0
        post_date = str(post.get("post_date", ""))
        post_id_int = int(post["post_id"]) if str(post.get("post_id", "")).isdigit() else 0
        return (rev_flag, post_date, post_id_int)

    ordered = sorted(candidates, key=sort_key, reverse=True)
    winner = ordered[0]
    superseded_ids = [str(p["post_id"]) for p in ordered[1:]]
    return winner, superseded_ids


def classify_file_role(filename: str) -> str:
    """첨부파일명으로부터 파일 역할(총괄전용/업체별전용/통합엑셀/통합PDF)을 분류한다."""
    lower = filename.lower()
    ext = Path(lower).suffix
    if ext in (".xlsx", ".xls"):
        if "총괄" in filename and "통합" not in filename:
            return "excel_summary_only"
        return "excel_integrated"
    if ext == ".pdf":
        if "업체별" in filename and "통합" not in filename:
            return "pdf_detail_only"
        return "pdf_integrated"
    return f"other_{ext.lstrip('.')}"


def sanitize_filename(name: str) -> str:
    """윈도우 파일시스템에서 금지된 문자를 안전하게 치환한다."""
    return re.sub(r'[<>:"/\\|?*]', "_", name).strip()


def sha256_bytes(data: bytes) -> str:
    """바이트열의 SHA-256 해시를 계산한다."""
    return hashlib.sha256(data).hexdigest()


def fetch_board_catalog(
    session: requests.Session,
    begin_date: str = "2020-01-01",
    end_date: str = "2026-12-31",
    max_pages: int = 20,
) -> list[dict[str, Any]]:
    """부산시 분양정보 게시판의 날짜 범위를 확장하여 전체 미분양 게시물 목록을 수집한다."""
    posts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for page in range(1, max_pages + 1):
        params = {
            "curPage": str(page),
            "srchBeginDt": begin_date,
            "srchEndDt": end_date,
        }
        resp = session.get(BUSAN_BOARD_URL, params=params, timeout=25)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        new_count = 0
        for tr in soup.select("table tbody tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            link = tr.find("a", href=True)
            if not link or len(tds) < 5:
                continue

            path_parts = link["href"].split("?")[0].rstrip("/").split("/")
            post_id = path_parts[-1]
            if not post_id.isdigit() or post_id in seen_ids:
                continue

            # 2페이지 이후 상단에 반복 노출되는 NOTICE 고정글은 중복 카운트하지 않는다.
            if tds[0] == "NOTICE" and page > 1:
                continue

            seen_ids.add(post_id)
            ym = extract_ym_from_title(tds[1])
            if ym is None:
                new_count += 1
                continue

            posts.append(
                {
                    "ym": ym,
                    "post_id": post_id,
                    "title": tds[1],
                    "department": tds[3],
                    "post_date": tds[4],
                    "url": f"{BUSAN_BOARD_URL}/{post_id}",
                }
            )
            new_count += 1

        if new_count == 0:
            break

    return posts


def _download_post_package(
    session: requests.Session,
    post: dict[str, Any],
    superseded_ids: list[str],
    force: bool = False,
) -> dict[str, Any]:
    """단일 기준월 게시물의 본문 메타데이터와 첨부파일을 수집한다."""
    resp = session.get(post["url"], timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    body_el = soup.select_one(".boardView")
    body_text = body_el.get_text(" ", strip=True) if body_el else ""

    pub_match = re.search(r"공표일\s*[:：]\s*(\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2})", body_text)
    published_date = pub_match.group(1).rstrip(".") if pub_match else post["post_date"]

    rev_note_match = re.search(r"(?:정정사항|수정사항)\s*[:：]\s*([^\n※*]{3,120})", body_text)
    revision_note = rev_note_match.group(1).strip() if rev_note_match else ""

    has_redaction_notice = "비공개" in body_text

    attachments_meta: list[dict[str, Any]] = []
    role_counts: dict[str, int] = {}

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        if "/comm/getFile" not in href:
            continue
        raw_filename = a_tag.get_text(" ", strip=True)
        safe_fname = sanitize_filename(raw_filename)
        file_url = BUSAN_BASE_URL + href

        base_role = classify_file_role(raw_filename)
        role_counts[base_role] = role_counts.get(base_role, 0) + 1
        file_role = base_role if role_counts[base_role] == 1 else f"{base_role}_{role_counts[base_role]}"

        target_path = RAW_BUSAN_DIR / f"{post['ym']}_{post['post_id']}_{safe_fname}"
        legacy_path = RAW_BUSAN_DIR / f"{post['post_id']}_{safe_fname}"

        # 이전 탐색 단계에서 받아둔 동일 게시물 파일이 있으면 재활용하여 불필요한 트래픽을 줄인다.
        if not target_path.exists() and legacy_path.exists():
            legacy_path.rename(target_path)

        if target_path.exists() and target_path.stat().st_size > 0 and not force:
            content = target_path.read_bytes()
        else:
            file_resp = session.get(file_url, headers={"Referer": post["url"]}, timeout=40)
            file_resp.raise_for_status()
            content = file_resp.content
            target_path.write_bytes(content)

        attachments_meta.append(
            {
                "file_role": file_role,
                "filename": raw_filename,
                "source_url": file_url,
                "local_path": str(target_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                "sha256": sha256_bytes(content),
                "size_bytes": len(content),
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "source_type": "web_auto",
            }
        )

    return {
        "ym": post["ym"],
        "post_id": post["post_id"],
        "title": post["title"],
        "department": post["department"],
        "post_date": post["post_date"],
        "published_date": published_date,
        "is_revision": is_revision_title(post["title"]) or bool(revision_note),
        "revision_note": revision_note,
        "superseded_post_ids": superseded_ids,
        "has_redaction_notice": has_redaction_notice,
        "post_url": post["url"],
        "attachments": attachments_meta,
    }


def scan_manual_files() -> dict[str, dict[str, Any]]:
    """data/manual/ 폴더에 수동 투입된 원본 엑셀·PDF 파일을 스캔하여 매니페스트 형식으로 변환한다."""
    manual_packages: dict[str, dict[str, Any]] = {}
    if not MANUAL_DIR.exists():
        return manual_packages

    for path in sorted(MANUAL_DIR.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".xlsx", ".xls", ".pdf"):
            continue
        match = re.match(r"^(20\d{2}-\d{2})[_.\-\s](.+)$", path.name)
        if not match:
            continue
        ym = match.group(1)
        content = path.read_bytes()
        pkg = manual_packages.setdefault(
            ym,
            {
                "ym": ym,
                "post_id": "manual",
                "title": path.stem,
                "department": "수동투입",
                "post_date": "",
                "published_date": "",
                "is_revision": is_revision_title(path.name),
                "revision_note": "data/manual 수동 원본 사용",
                "superseded_post_ids": [],
                "has_redaction_notice": False,
                "post_url": "",
                "attachments": [],
            },
        )
        base_role = classify_file_role(path.name)
        existing_roles = {a["file_role"] for a in pkg["attachments"]}
        role = base_role if base_role not in existing_roles else f"{base_role}_{len(existing_roles)+1}"
        pkg["attachments"].append(
            {
                "file_role": role,
                "filename": path.name,
                "source_url": "local://data/manual",
                "local_path": str(path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                "sha256": sha256_bytes(content),
                "size_bytes": len(content),
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "source_type": "manual",
            }
        )

    return manual_packages


def collect_unsold_files(
    months_limit: int = 60,
    force: bool = False,
) -> list[dict[str, Any]]:
    """부산시 미분양 원본 자료를 수집하고 매니페스트(manifest.json)를 갱신한다.

    Args:
        months_limit: 최신 공표월 기준 수집할 개월 수 (1차 검증=3, 전체 확장=60).
        force: 기존 다운로드 파일이 있어도 강제 재다운로드할지 여부.
    """
    ensure_directories()
    existing_manifest: dict[str, dict[str, Any]] = {}
    if MANIFEST_PATH.exists():
        try:
            loaded = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
            existing_manifest = {item["ym"]: item for item in loaded.get("months", [])}
        except (json.JSONDecodeError, KeyError):
            existing_manifest = {}

    collected_by_ym: dict[str, dict[str, Any]] = dict(existing_manifest)

    try:
        session = create_http_session()
        # 이미 목표 개월 수 이상 캐시되어 있고 강제 갱신이 아니면 1페이지만 빠르게 확인하여 최신/정정 공지만 증분 반영한다.
        pages_to_scan = 1 if (not force and len(existing_manifest) >= months_limit) else 20
        raw_posts = fetch_board_catalog(session=session, max_pages=pages_to_scan)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for ym_cached, pkg_cached in existing_manifest.items():
            if str(pkg_cached.get("post_id", "")).isdigit():
                grouped.setdefault(ym_cached, []).append(
                    {
                        "ym": ym_cached,
                        "post_id": str(pkg_cached["post_id"]),
                        "title": pkg_cached.get("title", ""),
                        "department": pkg_cached.get("department", "주택정책과"),
                        "post_date": pkg_cached.get("post_date", ""),
                        "url": pkg_cached.get("post_url", f"{BUSAN_BOARD_URL}/{pkg_cached['post_id']}"),
                    }
                )
        for post in raw_posts:
            existing_ids = {str(x["post_id"]) for x in grouped.get(post["ym"], [])}
            if str(post["post_id"]) not in existing_ids:
                grouped.setdefault(post["ym"], []).append(post)

        all_yms_sorted = sorted(grouped.keys(), reverse=True)
        target_yms = sorted(all_yms_sorted[:months_limit])

        tasks: list[tuple[dict[str, Any], list[str]]] = []
        for ym in target_yms:
            winner, superseded = select_best_post_for_month(grouped[ym])
            # 이미 동일 post_id의 첨부파일이 모두 디스크에 존재하면 네트워크 재요청을 건너뛴다.
            cached = collected_by_ym.get(ym)
            if (
                not force
                and cached
                and str(cached.get("post_id")) == str(winner["post_id"])
                and cached.get("attachments")
                and all((PROJECT_ROOT / a["local_path"]).exists() for a in cached["attachments"])
            ):
                continue
            tasks.append((winner, superseded))

        if tasks:
            with ThreadPoolExecutor(max_workers=6) as executor:
                futures = [
                    executor.submit(_download_post_package, session, winner, superseded, force)
                    for winner, superseded in tasks
                ]
                for fut in futures:
                    pkg = fut.result()
                    collected_by_ym[pkg["ym"]] = pkg

        return_yms = target_yms
    except requests.RequestException as exc:
        # 네트워크 장애 시 수동 투입 폴더(data/manual/) 및 기존 캐시로 안전하게 폴백한다.
        manual_pkgs = scan_manual_files()
        for ym, pkg in manual_pkgs.items():
            collected_by_ym[ym] = pkg
        if not collected_by_ym:
            raise RuntimeError(
                f"부산시 게시판 자동 접근에 실패했으며 data/manual/ 에도 원본이 없습니다: {exc}"
            ) from exc
        return_yms = sorted(collected_by_ym.keys())[-months_limit:]

    # 수동 폴더에 추가 보완 파일이 있으면 누락된 기준월에 한해 병합한다.
    for ym, manual_pkg in scan_manual_files().items():
        if ym not in collected_by_ym:
            collected_by_ym[ym] = manual_pkg

    all_saved = [collected_by_ym[ym] for ym in sorted(collected_by_ym.keys())]
    MANIFEST_PATH.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "board_url": BUSAN_BOARD_URL,
                "total_months_cached": len(all_saved),
                "months": all_saved,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    return [collected_by_ym[ym] for ym in return_yms if ym in collected_by_ym]
