"""3단계 원천 수집 및 파싱 모듈: 한국부동산원 R-ONE 월간 가격지수·단위가격 및 KOSIS 월간 인구 순이동.

왜 별도 수집 모듈로 분리했는가:
- README 3단계 지침('구·군별 월간 지표는 한국부동산원 R-ONE에서 제공 범위를 검토한다', '인구 이동을 점검한다')에 따라
  외부 공식 통계 원본을 SHA-256 해시·게시일·출처 메타데이터와 함께 data/raw/rone 및 data/raw/kosis에 보존하고,
  오프라인 재실행이나 data/manual/ 수동 파일 투입 시에도 동일한 파서로 동작하도록 격리하기 위함이다.
"""
from __future__ import annotations

import io
import json
import os
import re
import warnings
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import requests
from bs4 import BeautifulSoup

from src.collector import sha256_bytes
from src.config import (
    BUSAN_DISTRICTS,
    CITY_TOTAL_NAME,
    MANUAL_DIR,
    PROJECT_ROOT,
    RAW_KOSIS_DIR,
    RAW_RONE_DIR,
    ensure_directories,
)
from src.phase2_collector import _clean_int, create_legacy_tls_session

RONE_STATDATA_LIST_URL = "https://www.reb.or.kr/r-one/portal/bbs/statdata/searchBulletin.do"
RONE_STATDATA_DETAIL_URL = "https://www.reb.or.kr/r-one/portal/bbs/statdata/selectBulletin.do"
RONE_STATDATA_DOWNLOAD_URL = "https://www.reb.or.kr/r-one/portal/bbs/statdata/downloadAttachFile.do"
RONE_STATDATA_PAGE_URL = "https://www.reb.or.kr/r-one/portal/bbs/statdata/searchBulletinPage.do"

TREND_SALE_INDEX_INNER = "02.주택_월간_아파트/01.매매가격지수/(월) 매매가격지수_아파트.xlsx"
TREND_JEONSE_INDEX_INNER = "02.주택_월간_아파트/03.전세가격지수/(월) 전세가격지수_아파트.xlsx"
TREND_MEDIAN_UNIT_PRICE_INNER = "02.주택_월간_아파트/05.매매가격/(월) 중위단위매매가격_아파트.xlsx"
RT_SALE_INDEX_INNER = "아파트/(월) 지역별 매매지수_아파트.xlsx"


def _has_env_key(key_name: str) -> bool:
    """키 값 자체를 로그나 메모리에 노출하지 않고 설정 여부(bool)만 안전하게 확인한다."""
    if os.environ.get(key_name, "").strip():
        return True
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return False
    for line in env_path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == key_name and v.strip():
            return True
    return False


def _decode_zip_member_name(raw_name: str) -> str:
    """한글 파일명이 CP949(CP437 플래그)로 압축된 R-ONE ZIP 엔트리명을 복원한다."""
    try:
        return raw_name.encode("cp437").decode("cp949")
    except Exception:
        return raw_name


def _find_zip_member_bytes(zf: zipfile.ZipFile, target_decoded_name: str) -> bytes:
    """압축 파일 내부에서 복원된 경로명과 일치하는 엑셀 바이트를 꺼낸다."""
    for info in zf.infolist():
        if _decode_zip_member_name(info.filename) == target_decoded_name:
            return zf.read(info.filename)
    raise KeyError(f"R-ONE ZIP 내부에서 대상 시트를 찾지 못했습니다: {target_decoded_name}")


def _parse_ym_header(header_row: tuple[Any, ...]) -> dict[int, str]:
    """'2024년 7월' 형태의 R-ONE 열 헤더를 {열인덱스: 'YYYY-MM'} 사전으로 변환한다."""
    ym_map: dict[int, str] = {}
    for col_idx, cell in enumerate(header_row):
        m = re.match(r"^\s*(20\d{2})년\s*(\d{1,2})월\s*$", str(cell or ""))
        if m:
            ym_map[col_idx] = f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    return ym_map


def parse_rone_district_xlsx_bytes(
    xlsx_bytes: bytes,
    value_col_name: str,
    min_ym: str = "2021-01",
    max_ym: str = "2026-10",
) -> pd.DataFrame:
    """R-ONE 전국주택가격동향조사 월간 엑셀에서 부산 전체 및 16개 구·군 시계열을 추출한다."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if len(rows) < 8:
        raise ValueError("R-ONE 월간 통계표 행 수가 비정상적으로 적습니다.")

    ym_map = _parse_ym_header(rows[3])
    valid_districts = set(BUSAN_DISTRICTS)
    records: list[dict[str, Any]] = []

    for row in rows[7:]:
        if str(row[0] or "").strip() != "부산":
            continue
        col1 = str(row[1] or "").strip()
        col2 = str(row[2] or "").strip()
        col3 = str(row[3] or "").strip()

        if col1 == "부산" and col2 == "부산" and col3 == "부산":
            sgg = CITY_TOTAL_NAME
            is_city = True
        elif col2 in valid_districts and col3 == col2:
            sgg = col2
            is_city = False
        else:
            # 중부산권·동부산권·서부산권 권역 소계 행은 16개 구·군과 이중 집계되지 않도록 제외
            continue

        for idx, ym in ym_map.items():
            if not (min_ym <= ym <= max_ym):
                continue
            raw_val = row[idx] if idx < len(row) else None
            val = None
            if raw_val not in (None, "", "-"):
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    val = None
            records.append(
                {
                    "sgg": sgg,
                    "is_city_total": is_city,
                    "ym": ym,
                    value_col_name: val,
                }
            )
    return pd.DataFrame(records)


def parse_rone_city_rt_index_bytes(
    xlsx_bytes: bytes,
    min_ym: str = "2021-01",
    max_ym: str = "2026-10",
) -> tuple[pd.DataFrame, list[str]]:
    """R-ONE 공동주택 실거래 가격지수 엑셀에서 부산 시계열과 실제 수록 지역 목록을 함께 반환한다.

    왜 수록 지역 목록을 함께 반환하는가:
    - R-ONE 공동주택 실거래 가격지수가 부산에서 '부산' 시·도 단일 행만 제공하고 16개 구·군은 미제공함을
      코드로 직접 실증하여 README의 'R-ONE 제공 범위 검토' 근거로 남기기 위함이다.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    ym_map = _parse_ym_header(rows[3])

    busan_regions: list[str] = []
    records: list[dict[str, Any]] = []
    for row in rows[7:]:
        c0 = str(row[0] or "").strip()
        c1 = str(row[1] or "").strip()
        if "부산" in c0 or "부산" in c1:
            busan_regions.append(f"{c0}/{c1}")
            if c0 == "부산" and c1 == "부산":
                for idx, ym in ym_map.items():
                    if not (min_ym <= ym <= max_ym):
                        continue
                    raw_val = row[idx] if idx < len(row) else None
                    val = float(raw_val) if raw_val not in (None, "", "-") else None
                    records.append({"ym": ym, "rone_city_rt_sale_index": val})
    return pd.DataFrame(records), busan_regions


def _download_rone_statdata_zip(keyword: str, dest_path: Path) -> dict[str, Any]:
    """R-ONE 통계자료실(STATDATA)에서 키워드에 매칭되는 최신 공식 ZIP 첨부파일을 내려받는다."""
    r_list = requests.post(
        RONE_STATDATA_LIST_URL,
        data={"bbsCd": "STATDATA", "page": "1", "rows": "20"},
        timeout=25,
    )
    r_list.raise_for_status()
    items = r_list.json().get("data", [])
    matched = next((x for x in items if keyword in str(x.get("bbsTit", ""))), None)
    if not matched:
        raise RuntimeError(f"R-ONE STATDATA 게시판에서 '{keyword}' 게시물을 찾지 못했습니다.")

    seq = matched["seq"]
    r_det = requests.post(
        RONE_STATDATA_DETAIL_URL,
        data={"bbsCd": "STATDATA", "seq": str(seq)},
        timeout=25,
    )
    r_det.raise_for_status()
    files = r_det.json().get("data", {}).get("files", [])
    if not files:
        raise RuntimeError(f"R-ONE 게시물(seq={seq})에 첨부파일이 없습니다.")
    fmeta = files[0]
    file_seq = fmeta["fileSeq"]

    r_dl = requests.get(
        RONE_STATDATA_DOWNLOAD_URL,
        params={"bbsCd": "STATDATA", "seq": seq, "fileSeq": file_seq},
        timeout=90,
    )
    r_dl.raise_for_status()
    dest_path.write_bytes(r_dl.content)

    return {
        "keyword": keyword,
        "seq": seq,
        "file_seq": file_seq,
        "title": matched.get("bbsTit", ""),
        "published_date": matched.get("userDttm", ""),
        "view_file_name": fmeta.get("viewFileNm", ""),
        "source_page_url": RONE_STATDATA_PAGE_URL,
        "local_path": str(dest_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "sha256": sha256_bytes(r_dl.content),
        "size_bytes": len(r_dl.content),
        "collected_at": datetime.now(timezone.utc).isoformat(),
    }


def collect_rone_indices(
    force: bool = False,
    min_ym: str = "2021-01",
    max_ym: str = "2026-10",
) -> dict[str, Any]:
    """한국부동산원 R-ONE 월간 가격지수·중위가격을 수집·파싱하고 제공 범위 검토표를 생성한다."""
    ensure_directories()
    trend_zip = RAW_RONE_DIR / "rone_monthly_housing_trend_2611.zip"
    rt_zip = RAW_RONE_DIR / "rone_rt_price_index_2610.zip"
    manifest_path = RAW_RONE_DIR / "manifest_rone.json"

    # 수동 배치(data/manual) 폴백 지원
    if not trend_zip.exists() and (MANUAL_DIR / trend_zip.name).exists():
        trend_zip = MANUAL_DIR / trend_zip.name
    if not rt_zip.exists() and (MANUAL_DIR / rt_zip.name).exists():
        rt_zip = MANUAL_DIR / rt_zip.name

    files_meta: list[dict[str, Any]] = []
    if manifest_path.exists() and trend_zip.exists() and rt_zip.exists() and not force:
        files_meta = json.loads(manifest_path.read_text(encoding="utf-8")).get("files", [])
    else:
        for kw, zp, default_title, default_pub in (
            ("전국주택가격동향조사_월간", trend_zip, "전국주택가격동향조사_월간 (2026년 11월)", "2026-12-21"),
            ("공동주택 실거래 가격지수", rt_zip, "공동주택 실거래 가격지수 (2026년 10월)", "2026-12-21"),
        ):
            if zp.exists() and not force:
                raw_b = zp.read_bytes()
                files_meta.append(
                    {
                        "keyword": kw,
                        "title": default_title,
                        "published_date": default_pub,
                        "source_page_url": RONE_STATDATA_PAGE_URL,
                        "local_path": str(zp.relative_to(PROJECT_ROOT)).replace("\\", "/"),
                        "sha256": sha256_bytes(raw_b),
                        "size_bytes": len(raw_b),
                        "collected_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
            else:
                files_meta.append(_download_rone_statdata_zip(kw, zp))

        manifest_path.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "reb_rone_api_key_configured": _has_env_key("REB_RONE_API_KEY"),
                    "collection_channel": "R-ONE 통계자료실(STATDATA) 공식 통계표 ZIP 원표",
                    "files": files_meta,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    with zipfile.ZipFile(trend_zip) as zt:
        df_sale = parse_rone_district_xlsx_bytes(
            _find_zip_member_bytes(zt, TREND_SALE_INDEX_INNER),
            "rone_apt_sale_index",
            min_ym=min_ym,
            max_ym=max_ym,
        )
        df_jeonse = parse_rone_district_xlsx_bytes(
            _find_zip_member_bytes(zt, TREND_JEONSE_INDEX_INNER),
            "rone_apt_jeonse_index",
            min_ym=min_ym,
            max_ym=max_ym,
        )
        df_med_price = parse_rone_district_xlsx_bytes(
            _find_zip_member_bytes(zt, TREND_MEDIAN_UNIT_PRICE_INNER),
            "rone_median_unit_price_k_sqm",
            min_ym=min_ym,
            max_ym=max_ym,
        )

    with zipfile.ZipFile(rt_zip) as zr:
        df_city_rt, busan_rt_regions = parse_rone_city_rt_index_bytes(
            _find_zip_member_bytes(zr, RT_SALE_INDEX_INNER),
            min_ym=min_ym,
            max_ym=max_ym,
        )

    panel = (
        df_sale.merge(df_jeonse, on=["sgg", "is_city_total", "ym"], how="left")
        .merge(df_med_price, on=["sgg", "is_city_total", "ym"], how="left")
        .merge(df_city_rt, on="ym", how="left")
        .sort_values(["is_city_total", "sgg", "ym"])
        .reset_index(drop=True)
    )

    api_key_ready = _has_env_key("REB_RONE_API_KEY")
    coverage_df = pd.DataFrame(
        [
            {
                "series_name": "전국주택가격동향조사 월간 아파트 매매가격지수",
                "provider": "한국부동산원 R-ONE (STATDATA 공식 원표)",
                "regional_granularity": "부산광역시 전체 + 3개 권역 + 16개 구·군 전수",
                "busan_district_available": True,
                "observed_period_used": f"{min_ym}~{max_ym}",
                "unit": "지수(2025.03=100, 원자료 기준)",
                "usage_in_phase3": "구·군별 사건 전후 3·6·12개월 주 가격지수 및 고정효과 모형 종속변수",
                "limitation_note": "표본주택 조사 기반 지수이므로 실제 실거래 계약분과 시차·평활화 차이가 있을 수 있음",
            },
            {
                "series_name": "전국주택가격동향조사 월간 아파트 전세가격지수·중위단위매매가격",
                "provider": "한국부동산원 R-ONE (STATDATA 공식 원표)",
                "regional_granularity": "부산광역시 전체 + 3개 권역 + 16개 구·군 전수",
                "busan_district_available": True,
                "observed_period_used": f"{min_ym}~{max_ym}",
                "unit": "지수 / 천원/㎡",
                "usage_in_phase3": "사건 직전 가격대(천원/㎡) 유사 비교군 매칭 및 전세 동향 보조 확인",
                "limitation_note": "표본 개편 시점에 단위가격 레벨 점프 가능성 유의",
            },
            {
                "series_name": "공동주택 실거래 가격지수 (월간 아파트 매매)",
                "provider": "한국부동산원 R-ONE (STATDATA 공식 원표)",
                "regional_granularity": f"시·도 단위만 제공(부산 수록 행: {', '.join(busan_rt_regions)}; 16개 구·군 미제공)",
                "busan_district_available": False,
                "observed_period_used": f"{min_ym}~{max_ym}",
                "unit": "지수(원자료)",
                "usage_in_phase3": "부산 전체 실거래 흐름 참조용으로만 병기, 구·군별 실거래 변동은 국토부 실거래 반복관측 보조지표로 직접 산출",
                "limitation_note": "부산 16개 기초지자체(구·군) 단위는 공식 공표 대상이 아님",
            },
            {
                "series_name": "한국부동산원 R-ONE OpenAPI (SttsApiTblData)",
                "provider": "한국부동산원 R-ONE OpenAPI",
                "regional_granularity": "통계표별 상이(인증키 필요)",
                "busan_district_available": True,
                "observed_period_used": "인증키 미설정으로 공식 ZIP 원표 경로 사용" if not api_key_ready else "인증키 설정됨(원표 병행)",
                "unit": "JSON/XML",
                "usage_in_phase3": "로컬 .env의 REB_RONE_API_KEY 미설정 시 R-ONE 공식 통계자료실 ZIP 및 data/manual 수동 투입 경로 자동 적용",
                "limitation_note": "인증 API 호출 응답 페이지네이션은 키 설정 환경에서 별도 검증 대상",
            },
        ]
    )

    return {
        "rone_panel": panel,
        "coverage_review": coverage_df,
        "files_meta": files_meta,
    }


def _iter_yms(min_ym: str, max_ym: str) -> list[str]:
    """min_ym부터 max_ym까지의 모든 'YYYY-MM' 리스트를 순서대로 생성한다."""
    out: list[str] = []
    y, m = int(min_ym[:4]), int(min_ym[5:7])
    end_y, end_m = int(max_ym[:4]), int(max_ym[5:7])
    while (y, m) <= (end_y, end_m):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y += 1
            m = 1
    return out


def collect_kosis_net_migration(
    force: bool = False,
    min_ym: str = "2021-01",
    max_ym: str = "2026-10",
) -> pd.DataFrame:
    """통계청 KOSIS 국내인구이동통계(DT_1B26001_A01)에서 부산 전체 및 16개 구·군 월별 순이동(명)을 수집한다.

    왜 월 목록을 24개월 단위 청크로 명시 전달하는가:
    - KOSIS html.do의 'M,시작월,종료월,@' 문법은 범위가 아니라 '나열된 개별 월만 선택'으로 동작하므로,
      모든 대상 월(YYYYMM)을 명시적으로 나열해 요청해야 중간 월 누락이 발생하지 않는다.
    """
    ensure_directories()
    cache_path = RAW_KOSIS_DIR / "kosis_busan_net_migration_monthly.json"
    expected_yms = _iter_yms(min_ym, max_ym)

    if cache_path.exists() and not force:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        cached_df = pd.DataFrame(payload.get("rows", []))
        if not cached_df.empty and set(expected_yms).issubset(set(cached_df["ym"].unique())):
            return cached_df[(cached_df["ym"] >= min_ym) & (cached_df["ym"] <= max_ym)].reset_index(drop=True)

    sess = create_legacy_tls_session()
    sess.get(
        "https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1B26001_A01&conn_path=I2",
        timeout=20,
    )
    rc = sess.post(
        "https://kosis.kr/statHtml/statHtmlContent.do",
        data={
            "orgId": "101",
            "tblId": "DT_1B26001_A01",
            "vw_cd": "MT_ZTITLE",
            "vwCd": "MT_ZTITLE",
            "dbUser": "NSI.",
            "language": "ko",
            "conn_path": "I2",
            "serverType": "service",
            "dataOpt": "ko",
        },
        headers={"Referer": "https://kosis.kr/statHtml/right_layout.do"},
        timeout=20,
    )
    rc.raise_for_status()
    soup = BeautifulSoup(rc.text, "lxml")
    form = soup.find("form", {"id": "ParamInfo"})
    if form is None:
        raise RuntimeError("KOSIS DT_1B26001_A01 ParamInfo 폼을 찾지 못했습니다.")
    base_params = {inp.get("name"): inp.get("value", "") for inp in form.find_all("input") if inp.get("name")}

    codes = [
        "26",
        "26110",
        "26140",
        "26170",
        "26200",
        "26230",
        "26260",
        "26290",
        "26320",
        "26350",
        "26380",
        "26410",
        "26440",
        "26470",
        "26500",
        "26530",
        "26710",
    ]
    valid_districts = set(BUSAN_DISTRICTS)
    rows_out: list[dict[str, Any]] = []

    for start_i in range(0, len(expected_yms), 24):
        chunk_yms = expected_yms[start_i : start_i + 24]
        prd_list = ",".join(ym.replace("-", "") for ym in chunk_yms)
        make_json = [
            {"targetId": "PRD", "targetValue": "", "prdValue": f"M,{prd_list},@"},
            {"targetId": "ITM_ID", "targetValue": "T25", "prdValue": ""},
        ] + [{"targetId": "OV_L1_ID", "targetValue": c, "prdValue": ""} for c in codes]

        params = dict(base_params)
        params.update(
            {
                "rowAxis": "A",
                "colAxis": "TIME,ITEM",
                "fieldList": json.dumps(make_json),
                "classSet": json.dumps([{"objVarId": "A", "ovlSn": "1", "visible": "true"}]),
                "classAllArr": json.dumps([{"objVarId": "A", "ovlSn": "1"}]),
                "viewKind": "1",
                "view": "table",
                "orderStr": "OV_L1_ID,TIME,CHAR_ITM_ID",
                "diviSearchYn": "N",
                "endNum": "5000",
                "reqCellCnt": str(len(codes) * len(chunk_yms) * 2),
            }
        )
        rh = sess.post(
            "https://kosis.kr/statHtml/html.do",
            data=params,
            headers={"Referer": "https://kosis.kr/statHtml/statHtmlContent.do", "X-Requested-With": "XMLHttpRequest"},
            timeout=30,
        )
        rh.raise_for_status()
        grid_html = str(rh.json()["result"][0])
        gs = BeautifulSoup(grid_html, "lxml")
        trs = gs.select("tr")
        if not trs:
            raise RuntimeError("KOSIS DT_1B26001_A01 결과 테이블이 비어 있습니다.")

        hdr_cells = [c.get_text(" ", strip=True) for c in trs[0].find_all(["th", "td"])]
        yms: list[str] = []
        for cell in hdr_cells:
            m = re.match(r"^(20\d{2})\.(\d{2})$", cell.strip())
            if m:
                yms.append(f"{m.group(1)}-{m.group(2)}")

        for tr in trs[3:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) < 2 + len(yms):
                continue
            sgg_norm = re.sub(r"\s+", "", cells[1])
            if sgg_norm == "소계":
                sgg_name = CITY_TOTAL_NAME
                is_city = True
            elif sgg_norm in valid_districts:
                sgg_name = sgg_norm
                is_city = False
            else:
                continue

            data_cells = cells[2:]
            step = 2 if len(data_cells) >= 2 * len(yms) else 1
            for idx, ym in enumerate(yms):
                pos = idx * step
                raw_v = data_cells[pos] if pos < len(data_cells) else ""
                rows_out.append(
                    {
                        "sgg": sgg_name,
                        "is_city_total": is_city,
                        "ym": ym,
                        "net_migration_persons": _clean_int(raw_v),
                    }
                )

    out_df = (
        pd.DataFrame(rows_out)
        .drop_duplicates(subset=["sgg", "ym"], keep="last")
        .sort_values(["is_city_total", "sgg", "ym"])
        .reset_index(drop=True)
    )
    cache_path.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "table_id": "DT_1B26001_A01",
                "source": "통계청 KOSIS 국내인구이동통계 시군구별 순이동(명)",
                "rows": out_df.to_dict("records"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return out_df
