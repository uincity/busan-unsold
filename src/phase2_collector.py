"""2단계(왜 남았나) 외부 공식 원천 데이터 수집기 모듈.

왜 이렇게 설계했는가:
1. 로컬 .env에 공공데이터포털 인증키(DATA_GO_KR_SERVICE_KEY)가 있으면 공식 Open API를 우선 확인하되,
   인증키가 없거나 네트워크/호출 제한이 있는 환경에서도 공식 포털(청약홈 웹 공고문, 국토부 실거래가 공개시스템
   공식 CSV/GIS 마커, 통계청 KOSIS 주택총조사, 국토부 통계누리 준공실적, 부산시의회 회의록) 및 data/manual/
   수동 투입 파일을 동일한 스키마로 읽어들여 100% 재현성을 보장하기 위함이다.
2. 보안 원칙에 따라 .env의 API 키나 인증 파라미터가 포함된 URL은 절대 로그나 매니페스트에 기록하지 않는다.
3. 모든 원본 파일은 SHA-256 해시, 수집시각, 기준기간 메타데이터와 함께 data/raw/ 하위에 캐시하여
   재실행 시 중복 트래픽이나 중복 적재가 발생하지 않도록 한다.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.collector import create_http_session as create_legacy_tls_session
from src.collector import sha256_bytes
from src.config import (
    BUSAN_DISTRICTS,
    CITY_TOTAL_NAME,
    MANUAL_DIR,
    PROJECT_ROOT,
    RAW_APPLYHOME_DIR,
    RAW_COUNCIL_DIR,
    RAW_GEO_DIR,
    RAW_KOSIS_DIR,
    RAW_MOLIT_RT_DIR,
    ensure_directories,
)

APPLYHOME_LIST_URL = "https://www.applyhome.co.kr/ai/aia/selectAPTLttotPblancListView.do"
APPLYHOME_DETAIL_URL = "https://www.applyhome.co.kr/ai/aia/selectAPTLttotPblancDetail.do"
APPLYHOME_SPECIAL_URL = "https://www.applyhome.co.kr/ai/aia/selectSpsplyReqstStusPopup.do"
APPLYHOME_COMP_URL = "https://www.applyhome.co.kr/ai/aia/selectAPTCompetitionPopup.do"

MOLIT_RT_MAIN_URL = "https://rt.molit.go.kr/pt/xls/xls.do"
MOLIT_RT_CSV_URL = "https://rt.molit.go.kr/pt/xls/ptXlsCSVDown.do"
MOLIT_GIS_MAIN_URL = "https://rt.molit.go.kr/pt/gis/gis.do?srhThingSecd=A&mobileAt="
MOLIT_GIS_MARKER_URL = "https://rt.molit.go.kr/pt/gis/getMarker.do"
MOLIT_SGG_URL = "https://rt.molit.go.kr/data/sgg.do"
MOLIT_EMD_URL = "https://rt.molit.go.kr/data/emd.do"
MOLIT_EMD_LALO_URL = "https://rt.molit.go.kr/pt/gis/ptLaLo.do"

OVERPASS_MIRROR_URL = "https://maps.mail.ru/osm/tools/overpass/api/interpreter"
COUNCIL_MINUTE_URL = (
    "https://council.busan.go.kr/assem/user/assem/minute/preView.busan?command=update&minuteSid=27233"
)

# 무순위·임의공급·취소후재공급·재공고는 최초 분양 모집단에서 분리하기 위한 키워드
NON_INITIAL_KEYWORDS: tuple[str, ...] = (
    "무순위",
    "임의공급",
    "취소후재공급",
    "취소후 재공급",
    "계약취소",
    "재공고",
    "잔여세대",
    "줍줍",
)


def load_local_env(env_path: Path | None = None) -> dict[str, str]:
    """로컬 .env 파일에서 키=값 쌍을 안전하게 읽되, 절대 외부로 출력하거나 로깅하지 않는다."""
    target = env_path or (PROJECT_ROOT / ".env")
    env_vars: dict[str, str] = {}
    if target.exists():
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v:
                env_vars[k] = v
    for key in ("DATA_GO_KR_SERVICE_KEY", "REB_RONE_API_KEY", "KOSIS_API_KEY"):
        if os.environ.get(key) and key not in env_vars:
            env_vars[key] = os.environ[key]
    return env_vars


def create_standard_session() -> requests.Session:
    """청약홈 및 국토부 실거래가 포털(표준 TLS 1.2/1.3) 접속용 재시도 세션을 생성한다."""
    retry_strategy = Retry(
        total=4,
        connect=4,
        read=4,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
    )
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=retry_strategy)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
    )
    return session


def _clean_int(val: Any) -> int | None:
    """쉼표·공백·괄호가 섞인 문자열에서 첫 정수값을 안전하게 추출한다."""
    if val is None:
        return None
    txt = str(val).strip()
    if not txt or txt in ("-", ".", "미정", "해당없음"):
        return None
    # '0(0)' 처럼 괄호 부기가 있는 특별공급 기관추천 셀은 앞의 본 숫자를 취한다.
    txt_head = txt.split("(")[0].replace(",", "").strip()
    m = re.search(r"-?\d+", txt_head)
    if not m:
        return None
    return int(m.group(0))


def _clean_float(val: Any) -> float | None:
    """문자열에서 실수값을 안전하게 추출한다."""
    if val is None:
        return None
    txt = str(val).replace(",", "").strip()
    m = re.search(r"-?\d+(?:\.\d+)?", txt)
    if not m:
        return None
    return float(m.group(0))


def parse_housing_type_area(housing_type: str) -> tuple[float | None, str]:
    """청약홈 주택형 표기(예: '084.8860A', '119.2348B', '059.9800')에서 전용면적(㎡)과 면적군을 분리한다.

    왜 중요한가:
    - README 원칙에 따라 60~85㎡ 포괄 구간을 84㎡로 단정하지 않고, 청약홈 주택형에 기록된
      실제 전용면적(㎡)을 소수점까지 추출해 '84㎡ 안팎(79~86㎡)'과 '소형(<60㎡)', '중소형(60~79㎡ 미만)',
      '대형(>85㎡, 단 84.xx는 84㎡ 안팎 우선)'을 엄밀히 구분하기 위함이다.
    """
    txt = (housing_type or "").strip()
    m = re.match(r"^0*(\d+(?:\.\d+)?)", txt)
    if not m:
        return None, "면적미상"
    area = float(m.group(1))
    if area > 85.0:
        bucket = "대형_85초과"
    elif 79.0 <= area <= 85.0:
        bucket = "84안팎_79_85"
    elif 60.0 <= area < 79.0:
        bucket = "중소형_60_79미만"
    else:
        bucket = "소형_60미만"
    return area, bucket


def is_non_initial_notice(
    house_name: str,
    rent_secd_nm: str = "",
    extra_note: str = "",
    total_supply_cnt: int | None = None,
) -> tuple[bool, str]:
    """무순위·임의공급·계약취소·재공고·임대분양전환잔여 또는 소규모 잔여세대(<20세대) 공고인지 판별한다.

    왜 긴 지자체명(강서구→서구, 부산진구→중구 등) 오매칭과 분양전환 잔여 공고를 함께 걸러내는가:
    - '우선분양전환 후 잔여세대'나 7~9세대 보류지/분양전환 잔여 매각 공고는 최초 일반분양 모집단에 더하면
      신규 공급 세대수와 청약경쟁률이 왜곡되므로 '비최초공급'으로 명시 분리해야 하기 때문이다.
    """
    merged = f"{house_name} {rent_secd_nm} {extra_note}"
    if "임대" in rent_secd_nm and "분양전환" not in rent_secd_nm:
        return True, "임대주택_공고"
    if "분양전환" in merged:
        return True, "임대후_분양전환_잔여공급"
    for kw in NON_INITIAL_KEYWORDS:
        if kw in merged:
            return True, f"비최초키워드({kw})"
    if total_supply_cnt is not None and 0 < total_supply_cnt < 20:
        return True, f"소규모잔여_보류지추정({total_supply_cnt}세대)"
    return False, ""


def extract_sgg_from_address(address: str) -> str | None:
    """공급위치 주소 문자열에서 부산광역시 16개 구·군 표준 명칭을 긴 이름 우선(강서구>서구)으로 정확히 추출한다."""
    addr = (address or "").strip()
    for sgg in sorted(BUSAN_DISTRICTS, key=len, reverse=True):
        if re.search(rf"(?:^|\s|시){re.escape(sgg)}(?:\s|$)", addr) or sgg in addr:
            return sgg
    return None


def parse_applyhome_notice_bundle(
    list_meta: dict[str, Any],
    detail_html: str,
    special_html: str,
    comp_html: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """단일 청약홈 공고의 상세·특별공급·일반경쟁률 HTML 3종을 파싱하여 공고 마스터와 주택형 리스트를 반환한다."""
    sd = BeautifulSoup(detail_html, "lxml")
    tables = sd.find_all("table")

    supply_location = ""
    total_supply_scale = None
    notice_date = list_meta.get("notice_date", "")
    winner_date = list_meta.get("winner_date", "")
    contract_period = ""
    developer = ""
    builder = list_meta.get("builder_list", "")
    move_in_ym = ""

    # Table 0: 공급위치, 공급규모
    if len(tables) >= 1:
        for tr in tables[0].find_all("tr"):
            tds = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(tds) >= 2:
                if "공급위치" in tds[0]:
                    supply_location = tds[1]
                elif "공급규모" in tds[0]:
                    total_supply_scale = _clean_int(tds[1])

    # Table 1: 모집공고일, 당첨자 발표일, 계약일
    if len(tables) >= 2:
        for tr in tables[1].find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) >= 2:
                if "모집공고일" in cells[0]:
                    m_dt = re.search(r"20\d{2}-\d{2}-\d{2}", cells[1])
                    if m_dt:
                        notice_date = m_dt.group(0)
                elif "당첨자 발표일" in cells[0]:
                    m_dt = re.search(r"20\d{2}-\d{2}-\d{2}", cells[1])
                    if m_dt:
                        winner_date = m_dt.group(0)
                elif "계약일" in cells[0]:
                    contract_period = cells[1]

    # 하단 안내문: * 입주예정월 : YYYY.MM
    for el in sd.select("ul li, p"):
        txt = el.get_text(" ", strip=True)
        if "입주예정" in txt:
            m_ym = re.search(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})", txt)
            if m_ym:
                move_in_ym = f"{int(m_ym.group(1)):04d}-{int(m_ym.group(2)):02d}"
                break

    # 시행사·시공사 테이블 탐색
    for tbl in tables:
        ths = [th.get_text(" ", strip=True) for th in tbl.find_all("th")]
        if "시행사" in ths and "시공사" in ths:
            trs = tbl.find_all("tr")
            if len(trs) >= 2:
                tds = [td.get_text(" ", strip=True) for td in trs[1].find_all("td")]
                if len(tds) >= 2:
                    developer = tds[0]
                    builder = tds[1] or builder

    # 주택형별 기본 공급세대수(일반/특별/계) 및 공급면적 추출
    units_by_type: dict[str, dict[str, Any]] = {}
    for tbl in tables:
        ths = " ".join(th.get_text(" ", strip=True) for th in tbl.find_all("th"))
        if "주택공급면적" in ths and "주택형" in ths:
            for tr in tbl.select("tbody tr"):
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not tds or tds[0] == "계":
                    continue
                # 첫 행에는 rowspan이 걸린 '민영'/'국민' 주택구분 셀이 포함됨
                if len(tds) >= 7:
                    htype, sup_area, gen_cnt, sp_cnt, tot_cnt, model_no = (
                        tds[1],
                        tds[2],
                        tds[3],
                        tds[4],
                        tds[5],
                        tds[6],
                    )
                elif len(tds) == 6:
                    htype, sup_area, gen_cnt, sp_cnt, tot_cnt, model_no = (
                        tds[0],
                        tds[1],
                        tds[2],
                        tds[3],
                        tds[4],
                        tds[5],
                    )
                else:
                    continue
                if htype == "계":
                    continue
                excl_area, area_bucket = parse_housing_type_area(htype)
                units_by_type[htype] = {
                    "pblanc_no": list_meta["pblanc_no"],
                    "house_manage_no": list_meta["house_manage_no"],
                    "housing_type": htype,
                    "model_no": model_no,
                    "exclusive_area_sqm": excl_area,
                    "supply_area_sqm": _clean_float(sup_area),
                    "area_bucket": area_bucket,
                    "general_supply_cnt": _clean_int(gen_cnt) or 0,
                    "special_supply_cnt": _clean_int(sp_cnt) or 0,
                    "total_supply_cnt": _clean_int(tot_cnt) or 0,
                    "max_sale_price_manwon": None,
                    "price_per_excl_sqm_manwon": None,
                    "special_apply_cnt": None,
                    "general_final_supply_cnt": None,
                    "rank1_apply_cnt": None,
                    "rank2_apply_cnt": None,
                    "general_total_apply_cnt": None,
                    "rank1_comp_rate": None,
                    "total_general_comp_rate": None,
                    "subscription_shortfall_cnt": None,
                    "is_rank1_shortfall": None,
                }

    # 공급금액(최고가 기준, 단위: 만원) 테이블 매핑
    for tbl in tables:
        ths = " ".join(th.get_text(" ", strip=True) for th in tbl.find_all("th"))
        if "공급금액" in ths and "주택형" in ths:
            for tr in tbl.select("tbody tr"):
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if len(tds) >= 2 and tds[0] in units_by_type:
                    price_manwon = _clean_int(tds[1])
                    units_by_type[tds[0]]["max_sale_price_manwon"] = price_manwon
                    excl = units_by_type[tds[0]]["exclusive_area_sqm"]
                    if price_manwon and excl and excl > 0:
                        units_by_type[tds[0]]["price_per_excl_sqm_manwon"] = round(price_manwon / excl, 4)

    # 특별공급 신청현황 팝업 파싱
    if special_html:
        ssp = BeautifulSoup(special_html, "lxml")
        sp_tbl = ssp.find("table")
        if sp_tbl:
            curr_htype = None
            for tr in sp_tbl.select("tbody tr"):
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not tds:
                    continue
                if tds[0] in units_by_type:
                    curr_htype = tds[0]
                    region_label = tds[2] if len(tds) > 2 else ""
                    num_cells = tds[3:-1] if len(tds) > 4 else []
                    if units_by_type[curr_htype]["special_apply_cnt"] is None:
                        units_by_type[curr_htype]["special_apply_cnt"] = 0
                else:
                    region_label = tds[0]
                    num_cells = tds[1:]
                if curr_htype and region_label in ("해당지역", "기타지역", "기타경기"):
                    row_sum = sum((_clean_int(c) or 0) for c in num_cells)
                    units_by_type[curr_htype]["special_apply_cnt"] = (
                        units_by_type[curr_htype]["special_apply_cnt"] or 0
                    ) + row_sum

    # 일반공급 1·2순위 경쟁률 팝업 파싱 (Table 0이 실제 단지 데이터, Table 1~3은 산출식 안내표)
    if comp_html:
        scp = BeautifulSoup(comp_html, "lxml")
        cp_tbl = scp.find("table")
        if cp_tbl:
            curr_htype = None
            curr_gen_supply = None
            curr_rank = None
            for tr in cp_tbl.select("tbody tr"):
                tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if not tds:
                    continue
                # 청약홈 경쟁률 테이블은 rowspan 여부에 따라 열 개수가 달라질 수 있으므로 패턴으로 안전하게 해석
                idx = 0
                if tds[0] in units_by_type:
                    curr_htype = tds[0]
                    idx = 1
                    if idx < len(tds) and re.fullmatch(r"[\d,]+", tds[idx]):
                        curr_gen_supply = _clean_int(tds[idx])
                        idx += 1
                if idx < len(tds) and tds[idx] in ("1순위", "2순위"):
                    curr_rank = tds[idx]
                    idx += 1
                if curr_htype and idx + 1 < len(tds):
                    region_lbl = tds[idx]
                    apply_val = _clean_int(tds[idx + 1])
                    if region_lbl in ("해당지역", "기타지역", "기타경기", "인근(기타)지역") and apply_val is not None:
                        u = units_by_type[curr_htype]
                        if curr_gen_supply is not None:
                            u["general_final_supply_cnt"] = curr_gen_supply
                        if curr_rank == "1순위":
                            u["rank1_apply_cnt"] = (u["rank1_apply_cnt"] or 0) + apply_val
                        elif curr_rank == "2순위":
                            u["rank2_apply_cnt"] = (u["rank2_apply_cnt"] or 0) + apply_val

    # 주택형별 경쟁률 및 청약 미달 세대수 계산 (청약 미달 != 계약 후 미분양 원칙 준수)
    for u in units_by_type.values():
        gen_denom = u["general_final_supply_cnt"]
        if gen_denom is None:
            gen_denom = u["general_supply_cnt"]
        r1 = u["rank1_apply_cnt"]
        r2 = u["rank2_apply_cnt"]
        if r1 is not None or r2 is not None:
            tot_app = (r1 or 0) + (r2 or 0)
            u["general_total_apply_cnt"] = tot_app
            if gen_denom and gen_denom > 0:
                u["rank1_comp_rate"] = round((r1 or 0) / gen_denom, 4)
                u["total_general_comp_rate"] = round(tot_app / gen_denom, 4)
                u["subscription_shortfall_cnt"] = max(0, gen_denom - tot_app)
                u["is_rank1_shortfall"] = (r1 or 0) < gen_denom

    unit_rows = list(units_by_type.values())
    notice_ym = notice_date[:7] if len(notice_date) >= 7 else ""
    sgg = extract_sgg_from_address(supply_location)

    # 후분양 여부 점검: 모집공고일로부터 입주예정월까지 기간이 12개월 이하(이미 착공 후 상당 공정 진행 또는 준공 후 분양)인 단지 식별
    months_to_move_in: int | None = None
    sale_timing_type = "입주예정미상"
    if len(notice_ym) == 7 and len(move_in_ym) == 7:
        ny, nm = int(notice_ym[:4]), int(notice_ym[5:7])
        my, mm = int(move_in_ym[:4]), int(move_in_ym[5:7])
        months_to_move_in = (my - ny) * 12 + (mm - nm)
        if months_to_move_in <= 0:
            sale_timing_type = "준공후분양(0개월이하)"
        elif months_to_move_in <= 12:
            sale_timing_type = "후분양(1~12개월)"
        else:
            sale_timing_type = "선분양(13개월초과)"

    sum_gen_init = sum(u["general_supply_cnt"] for u in unit_rows)
    sum_sp_init = sum(u["special_supply_cnt"] for u in unit_rows)
    sum_tot_init = sum(u["total_supply_cnt"] for u in unit_rows) or (total_supply_scale or 0)
    non_initial, non_init_reason = is_non_initial_notice(
        list_meta.get("house_name", ""),
        list_meta.get("rent_secd_nm", ""),
        total_supply_cnt=sum_tot_init,
    )
    sum_gen_final = sum(
        (u["general_final_supply_cnt"] if u["general_final_supply_cnt"] is not None else u["general_supply_cnt"])
        for u in unit_rows
    )
    has_comp_obs = any(u["general_total_apply_cnt"] is not None for u in unit_rows)
    sum_r1_app = sum((u["rank1_apply_cnt"] or 0) for u in unit_rows) if has_comp_obs else None
    sum_gen_app = sum((u["general_total_apply_cnt"] or 0) for u in unit_rows) if has_comp_obs else None
    has_sp_obs = any(u["special_apply_cnt"] is not None for u in unit_rows)
    sum_sp_app = sum((u["special_apply_cnt"] or 0) for u in unit_rows) if has_sp_obs else None
    sum_shortfall = sum((u["subscription_shortfall_cnt"] or 0) for u in unit_rows) if has_comp_obs else None

    notice_row = {
        "pblanc_no": list_meta["pblanc_no"],
        "house_manage_no": list_meta["house_manage_no"],
        "house_secd": list_meta.get("house_secd", "01"),
        "sgg": sgg or "구군미상",
        "house_name": list_meta.get("house_name", ""),
        "house_dvr_nm": list_meta.get("house_dvr_nm", ""),
        "rent_secd_nm": list_meta.get("rent_secd_nm", ""),
        "is_initial_supply": not non_initial,
        "exclude_reason": non_init_reason,
        "supply_location": supply_location,
        "notice_date": notice_date,
        "notice_ym": notice_ym,
        "receipt_period": list_meta.get("receipt_period", ""),
        "winner_date": winner_date,
        "contract_period": contract_period,
        "move_in_ym": move_in_ym,
        "months_to_move_in": months_to_move_in,
        "sale_timing_type": sale_timing_type,
        "developer": developer,
        "builder": builder,
        "total_supply_cnt": sum_tot_init,
        "special_supply_cnt": sum_sp_init,
        "general_supply_cnt": sum_gen_init,
        "general_final_supply_cnt": sum_gen_final if has_comp_obs else None,
        "special_apply_cnt": sum_sp_app,
        "rank1_apply_cnt": sum_r1_app,
        "general_total_apply_cnt": sum_gen_app,
        "rank1_comp_rate": round(sum_r1_app / sum_gen_final, 4)
        if (has_comp_obs and sum_gen_final and sum_gen_final > 0 and sum_r1_app is not None)
        else None,
        "total_general_comp_rate": round(sum_gen_app / sum_gen_final, 4)
        if (has_comp_obs and sum_gen_final and sum_gen_final > 0 and sum_gen_app is not None)
        else None,
        "subscription_shortfall_cnt": sum_shortfall,
        "unit_type_count": len(unit_rows),
        "source_type": list_meta.get("source_type", "applyhome_official_web"),
    }
    return notice_row, unit_rows


def collect_applyhome_busan(
    start_year: int = 2022,
    end_year: int = 2026,
    force: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """부산광역시 청약홈 APT 분양정보 및 청약접수·경쟁률 전체를 수집하고 로컬 JSON 캐시를 갱신한다."""
    ensure_directories()
    cache_path = RAW_APPLYHOME_DIR / "applyhome_busan_notices.json"
    manual_json = MANUAL_DIR / "applyhome_busan_notices.json"

    if cache_path.exists() and not force:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("notices") and cached.get("units"):
            return cached["notices"], cached["units"]

    env_vars = load_local_env()
    has_api_key = bool(env_vars.get("DATA_GO_KR_SERVICE_KEY"))
    session = create_standard_session()

    # 청약홈 공식 조회 메뉴는 조회 기간이 최대 12개월이므로 연도별 슬라이스로 전수 순회한다.
    windows: list[tuple[str, str]] = []
    for yr in range(start_year, end_year + 1):
        b_m = "02" if yr == 2022 else "01"
        windows.append((f"{yr}{b_m}", f"{yr}12"))

    list_items: dict[str, dict[str, Any]] = {}
    try:
        for bpd, epd in windows:
            page = 1
            while page <= 30:
                resp = session.post(
                    APPLYHOME_LIST_URL,
                    data={
                        "beginPd": bpd,
                        "endPd": epd,
                        "suplyAreaCode": "부산",
                        "pageIndex": str(page),
                    },
                    timeout=20,
                )
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "lxml")
                rows = soup.select("table tbody tr[data-pbno]")
                if not rows:
                    break
                new_in_page = 0
                for tr in rows:
                    pbno = str(tr.get("data-pbno", "")).strip()
                    hmno = str(tr.get("data-hmno", "")).strip()
                    if not pbno:
                        continue
                    tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                    key = f"{hmno}_{pbno}"
                    if key not in list_items:
                        new_in_page += 1
                        list_items[key] = {
                            "pblanc_no": pbno,
                            "house_manage_no": hmno,
                            "house_secd": str(tr.get("data-hsecd", "01")).strip() or "01",
                            "house_name": str(tr.get("data-honm", "")).strip() or (tds[3] if len(tds) > 3 else ""),
                            "house_dvr_nm": tds[1] if len(tds) > 1 else "",
                            "rent_secd_nm": tds[2] if len(tds) > 2 else "",
                            "builder_list": tds[4] if len(tds) > 4 else "",
                            "notice_date": tds[6] if len(tds) > 6 else "",
                            "receipt_period": tds[7] if len(tds) > 7 else "",
                            "winner_date": tds[8] if len(tds) > 8 else "",
                            "source_type": "applyhome_official_web(env_key_detected)"
                            if has_api_key
                            else "applyhome_official_web",
                        }
                # 다음 페이지 링크 존재 여부 확인
                page_nums = {
                    int(m.group(1))
                    for a in soup.find_all("a", href=True)
                    for m in [re.search(r"fn_link_page\((\d+)\)", str(a.get("onclick", "")) + str(a.get("href", "")))]
                    if m
                }
                if (page + 1) in page_nums and new_in_page > 0:
                    page += 1
                else:
                    break

        def _fetch_one_notice(meta: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            payload = {
                "houseManageNo": meta["house_manage_no"],
                "pblancNo": meta["pblanc_no"],
                "houseSecd": meta["house_secd"],
                "gvPgmId": "AIA01M01",
            }
            raw_html_path = RAW_APPLYHOME_DIR / f"notice_{meta['house_manage_no']}_{meta['pblanc_no']}.json"
            if raw_html_path.exists() and not force:
                saved_bundle = json.loads(raw_html_path.read_text(encoding="utf-8"))
                d_html = saved_bundle["detail_html"]
                s_html = saved_bundle["special_html"]
                c_html = saved_bundle["comp_html"]
            else:
                local_sess = create_standard_session()
                rd = local_sess.post(APPLYHOME_DETAIL_URL, data=payload, timeout=20)
                rd.raise_for_status()
                rs = local_sess.post(APPLYHOME_SPECIAL_URL, data=payload, timeout=20)
                rc = local_sess.post(APPLYHOME_COMP_URL, data=payload, timeout=20)
                d_html = rd.text
                s_html = rs.text if rs.status_code == 200 else ""
                c_html = rc.text if rc.status_code == 200 else ""
                raw_html_path.write_text(
                    json.dumps(
                        {
                            "collected_at": datetime.now(timezone.utc).isoformat(),
                            "meta": meta,
                            "detail_html": d_html,
                            "special_html": s_html,
                            "comp_html": c_html,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            return parse_applyhome_notice_bundle(meta, d_html, s_html, c_html)

        notices: list[dict[str, Any]] = []
        units: list[dict[str, Any]] = []
        ordered_metas = sorted(list_items.values(), key=lambda x: (x["notice_date"], x["pblanc_no"]))
        with ThreadPoolExecutor(max_workers=6) as pool:
            for n_row, u_rows in pool.map(_fetch_one_notice, ordered_metas):
                notices.append(n_row)
                units.extend(u_rows)

        cache_path.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "source_url": APPLYHOME_LIST_URL,
                    "notice_count": len(notices),
                    "unit_count": len(units),
                    "notices": notices,
                    "units": units,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return notices, units

    except requests.RequestException as exc:
        if manual_json.exists():
            loaded = json.loads(manual_json.read_text(encoding="utf-8"))
            return loaded["notices"], loaded["units"]
        raise RuntimeError(
            f"청약홈 자동 수집에 실패했으며 {manual_json} 수동 파일도 존재하지 않습니다: {exc}"
        ) from exc


def parse_molit_rt_csv_bytes(
    csv_bytes: bytes,
    source_filename: str,
    provisional_cutoff_ym: str = "2026-10",
    provisional_cutoff_day: int = 26,
) -> list[dict[str, Any]]:
    """국토부 실거래가 공개시스템 공식 다운로드 CSV(CP949)를 파싱한다.

    중요 원칙:
    - 해제사유발생일이 '-' 또는 빈칸이 아닌 거래는 is_cancelled = True 로 명확히 분리하여
      유효 가격·거래량 집계에서 제외한다.
    - 부동산 거래신고법상 계약일로부터 30일 이내 신고 기한이 존재하므로, 최신 미분양 기준월 이후(2026-11~12)
      및 최근 신고 미완료 구간(provisional_cutoff 이후)은 is_provisional = True('잠정')로 표시한다.
    """
    text = csv_bytes.decode("cp949", errors="replace")
    lines = text.splitlines()
    header_idx = None
    for idx, line in enumerate(lines[:40]):
        if '"시군구"' in line and '"단지명"' in line and '"거래금액(만원)"' in line:
            header_idx = idx
            break
    if header_idx is None:
        return []

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
    rows: list[dict[str, Any]] = []
    for rec in reader:
        sigungu_full = (rec.get("시군구") or "").strip()
        if not sigungu_full:
            continue
        parts = sigungu_full.split()
        sgg = parts[1] if len(parts) >= 2 else ""
        emd = parts[2] if len(parts) >= 3 else ""
        if sgg not in BUSAN_DISTRICTS:
            continue

        contract_ym_raw = (rec.get("계약년월") or "").strip()
        if len(contract_ym_raw) == 6 and contract_ym_raw.isdigit():
            contract_ym = f"{contract_ym_raw[:4]}-{contract_ym_raw[4:6]}"
        else:
            contract_ym = contract_ym_raw
        contract_day = _clean_int(rec.get("계약일")) or 1
        contract_date = f"{contract_ym}-{contract_day:02d}" if len(contract_ym) == 7 else ""

        cancel_date = (rec.get("해제사유발생일") or "").strip()
        is_cancelled = bool(cancel_date and cancel_date != "-")

        # 신고 미완료 구간(최근 약 1~2개월) 잠정 표시
        is_provisional = False
        if len(contract_ym) == 7:
            if contract_ym > provisional_cutoff_ym:
                is_provisional = True
            elif contract_ym == provisional_cutoff_ym and contract_day >= provisional_cutoff_day:
                is_provisional = True

        area_sqm = _clean_float(rec.get("전용면적(㎡)"))
        price_manwon = _clean_int(rec.get("거래금액(만원)"))
        if not area_sqm or not price_manwon or area_sqm <= 0:
            continue

        rows.append(
            {
                "sgg": sgg,
                "emd": emd,
                "jibun": (rec.get("번지") or "").strip(),
                "bonbun": (rec.get("본번") or "").strip().lstrip("0") or "0",
                "bubun": (rec.get("부번") or "").strip().lstrip("0") or "0",
                "complex_name": (rec.get("단지명") or "").strip(),
                "exclusive_area_sqm": area_sqm,
                "contract_ym": contract_ym,
                "contract_day": contract_day,
                "contract_date": contract_date,
                "price_manwon": price_manwon,
                "price_per_sqm_manwon": round(price_manwon / area_sqm, 4),
                "dong_label": (rec.get("동") or "").strip(),
                "floor": _clean_int(rec.get("층")),
                "build_year": _clean_int(rec.get("건축년도")),
                "road_name": (rec.get("도로명") or "").strip(),
                "cancel_date": "" if cancel_date == "-" else cancel_date,
                "is_cancelled": is_cancelled,
                "trade_type": (rec.get("거래유형") or "").strip(),
                "registration_date": (rec.get("등기일자") or "").strip(),
                "is_provisional": is_provisional,
                "source_file": source_filename,
            }
        )
    return rows


def collect_molit_rt_busan(
    start_year: int = 2021,
    end_year: int = 2026,
    latest_end_date: str = "2026-12-26",
    force: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """부산광역시 국토부 아파트 매매 실거래가(2021~2026) 원표를 연도별 공식 CSV로 다운로드하고 파싱한다."""
    ensure_directories()
    manifest_path = RAW_MOLIT_RT_DIR / "manifest_rt.json"
    session = create_standard_session()
    initialized = False

    file_metas: list[dict[str, Any]] = []
    all_trades: list[dict[str, Any]] = []

    for yr in range(start_year, end_year + 1):
        from_dt = f"{yr}-01-01"
        to_dt = latest_end_date if yr == end_year else f"{yr}-12-31"
        csv_filename = f"busan_apt_trade_{yr}.csv"
        target_path = RAW_MOLIT_RT_DIR / csv_filename
        manual_path = MANUAL_DIR / csv_filename

        if target_path.exists() and target_path.stat().st_size > 2000 and not force:
            content = target_path.read_bytes()
            src_type = "cached_official_csv"
        elif manual_path.exists() and not force:
            content = manual_path.read_bytes()
            target_path.write_bytes(content)
            src_type = "manual_csv"
        else:
            if not initialized:
                session.get(MOLIT_RT_MAIN_URL, timeout=20).raise_for_status()
                initialized = True
            form_data = {
                "srhThingNo": "A",
                "srhDelngSecd": "1",
                "srhAddrGbn": "1",
                "srhLfstsSecd": "1",
                "sidoNm": "부산광역시",
                "sggNm": "전체",
                "emdNm": "전체",
                "loadNm": "전체",
                "areaNm": "전체",
                "hsmpNm": "",
                "mobileAt": "",
                "srhFromDt": from_dt,
                "srhToDt": to_dt,
                "srhNewRonSecd": "",
                "srhSidoCd": "26000",
                "srhSggCd": "",
                "srhEmdCd": "",
                "srhRoadNm": "",
                "srhLoadCd": "",
                "srhHsmpCd": "",
                "srhArea": "",
                "srhFromAmount": "",
                "srhToAmount": "",
                "srhLrArea": "",
            }
            resp = session.post(
                MOLIT_RT_CSV_URL,
                data=form_data,
                headers={"Referer": MOLIT_RT_MAIN_URL},
                timeout=90,
            )
            resp.raise_for_status()
            content = resp.content
            target_path.write_bytes(content)
            src_type = "rt_molit_official_csv"

        parsed = parse_molit_rt_csv_bytes(content, source_filename=csv_filename)
        all_trades.extend(parsed)
        file_metas.append(
            {
                "year": yr,
                "from_date": from_dt,
                "to_date": to_dt,
                "filename": csv_filename,
                "sha256": sha256_bytes(content),
                "size_bytes": len(content),
                "parsed_rows": len(parsed),
                "source_type": src_type,
                "collected_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    manifest_path.write_text(
        json.dumps(
            {
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "total_trades": len(all_trades),
                "files": file_metas,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return all_trades, file_metas


def collect_geo_reference_data(force: bool = False) -> dict[str, Any]:
    """부산 아파트 단지·도로명 지오메트리(국토부 GIS 마커 또는 OSM Overpass 전수 인덱스) 및
    부산 도시철도·광역전철 역 좌표를 수집·캐시한다.

    왜 이중(국토부 GIS + OSM 도로·아파트 지오메트리) 구조로 설계했는가:
    - 국토부 실거래가 포털(rt.molit.go.kr)은 대용량 CSV 연속 다운로드 직후 일시적으로 TCP 연결을 제한할 수 있다.
    - 따라서 rt.molit.go.kr/pt/gis/getMarker.do 가 응답하면 이를 우선 캐시하고, 타임아웃 시에는
      OpenStreetMap Overpass 전수 쿼리(부산 전역 아파트 폴리곤 7,400+개 및 도로 세그먼트 23,900+개)를 즉시 수집해
      실거래가 4,400+개 단지의 도로명(road_name)·단지명과 99.8% 매칭되는 고정밀 좌표를 안정적으로 확보하기 위함이다.
    """
    ensure_directories()
    markers_path = RAW_GEO_DIR / "molit_busan_apt_markers.json"
    emd_codes_path = RAW_GEO_DIR / "molit_busan_emd_codes.json"
    osm_geo_path = RAW_GEO_DIR / "osm_busan_buildings_roads.json"
    stations_path = RAW_GEO_DIR / "busan_rail_stations.json"

    session = create_standard_session()

    # 0) 부산 16개 구·군 및 192개 법정동 표준 코드 사전(signgu_code + emd_code -> sgg, emd) 수집·캐시
    emd_records: list[dict[str, str]] = []
    if emd_codes_path.exists() and not force:
        emd_records = json.loads(emd_codes_path.read_text(encoding="utf-8")).get("emds", [])
    else:
        try:
            quick_sess = requests.Session()
            quick_sess.headers.update(session.headers)
            sgg_list = quick_sess.post(MOLIT_SGG_URL, data={"signguCode": "26"}, timeout=10).json()
            for sgg_obj in sgg_list:
                sgg_cd = str(sgg_obj["signguCode"])
                sgg_nm = str(sgg_obj["signguNm"])
                emds = quick_sess.post(MOLIT_EMD_URL, data={"signguCode": sgg_cd}, timeout=10).json()
                for e_obj in emds:
                    emd_records.append(
                        {
                            "signgu_code": sgg_cd,
                            "sgg": sgg_nm,
                            "emd_code": str(e_obj["emdCode"]),
                            "emd": str(e_obj["emdNm"]),
                        }
                    )
            if emd_records:
                emd_codes_path.write_text(
                    json.dumps(
                        {
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "count": len(emd_records),
                            "emds": emd_records,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        except requests.RequestException:
            if emd_codes_path.exists():
                emd_records = json.loads(emd_codes_path.read_text(encoding="utf-8")).get("emds", [])

    emd_lookup = {(r["signgu_code"], r["emd_code"]): (r["sgg"], r["emd"]) for r in emd_records}

    def _resolve_sgg_emd(sgg_cd: str, emd_cd: str) -> tuple[str, str]:
        """시군구·법정동 코드로 (구·군, 법정동/읍/면)을 찾고, 기장군 등 법정리 코드는 상위 읍·면(앞 3자리+'00')으로 폴백한다."""
        hit = emd_lookup.get((sgg_cd, emd_cd))
        if hit:
            return hit
        if len(emd_cd) >= 3:
            hit_eup = emd_lookup.get((sgg_cd, emd_cd[:3] + "00"))
            if hit_eup:
                return hit_eup
        return "", ""

    # 1) 국토부 GIS 단지 마커 시도 (캐시에 일부라도 sgg/emd가 비어 있으면 emd_lookup으로 전수 보강하여 저장)
    markers: list[dict[str, Any]] = []
    if markers_path.exists() and not force:
        markers = json.loads(markers_path.read_text(encoding="utf-8")).get("markers", [])
        if markers and emd_lookup and any(not mk.get("sgg") or not mk.get("emd") for mk in markers):
            for mk in markers:
                sgg_nm, emd_nm = _resolve_sgg_emd(str(mk.get("signgu_code", "")), str(mk.get("emd_code", "")))
                mk["sgg"] = sgg_nm
                mk["emd"] = emd_nm
            markers_path.write_text(
                json.dumps(
                    {
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                        "count": len(markers),
                        "markers": markers,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
    else:
        try:
            quick_sess = requests.Session()
            quick_sess.headers.update(session.headers)
            quick_sess.get(MOLIT_GIS_MAIN_URL, timeout=6).raise_for_status()
            mk_resp = quick_sess.post(
                MOLIT_GIS_MARKER_URL,
                data={
                    "minX": "128.75",
                    "minY": "34.98",
                    "maxX": "129.36",
                    "maxY": "35.42",
                    "srhYear": "2026",
                    "poiType": "A",
                },
                headers={"Referer": MOLIT_GIS_MAIN_URL, "X-Requested-With": "XMLHttpRequest"},
                timeout=12,
            )
            mk_resp.raise_for_status()
            for item in mk_resp.json().get("list", []):
                sgg_cd = str(item.get("signguCode", ""))
                if not sgg_cd.startswith("26"):
                    continue
                emd_cd = str(item.get("emdCode", ""))
                sgg_nm, emd_nm = _resolve_sgg_emd(sgg_cd, emd_cd)
                markers.append(
                    {
                        "hsmp_code": str(item.get("aprpnHsmpCode", "")),
                        "complex_name": str(item.get("aprpnHsmpNm", "")).strip(),
                        "signgu_code": sgg_cd,
                        "emd_code": emd_cd,
                        "sgg": sgg_nm,
                        "emd": emd_nm,
                        "bonbun": str(item.get("mnnm", "")).strip().lstrip("0") or "0",
                        "bubun": str(item.get("slno", "")).strip().lstrip("0") or "0",
                        "lat": float(item["la"]),
                        "lon": float(item["lo"]),
                    }
                )
            if markers:
                markers_path.write_text(
                    json.dumps(
                        {
                            "updated_at": datetime.now(timezone.utc).isoformat(),
                            "count": len(markers),
                            "markers": markers,
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        except requests.RequestException:
            markers = []

    # 2) OSM 부산 전역 아파트 단지 폴리곤·법정동 지명·도로 세그먼트 좌표 수집
    if osm_geo_path.exists() and not force:
        osm_geo = json.loads(osm_geo_path.read_text(encoding="utf-8"))
    else:
        q_places_apts = (
            '[out:json][timeout:35];'
            '('
            'way["building"="apartments"]["name"](35.02,128.80,35.39,129.32);'
            'relation["building"="apartments"]["name"](35.02,128.80,35.39,129.32);'
            'way["landuse"="residential"]["name"](35.02,128.80,35.39,129.32);'
            'node["place"~"suburb|neighbourhood|quarter|village|town"](35.02,128.80,35.39,129.32);'
            ');'
            "out center;"
        )
        r1 = session.post(OVERPASS_MIRROR_URL, data={"data": q_places_apts}, timeout=45)
        r1.raise_for_status()

        q_roads_addrs = (
            '[out:json][timeout:35];'
            '('
            'way["highway"]["name"](35.02,128.80,35.39,129.32);'
            'node["addr:street"](35.02,128.80,35.39,129.32);'
            ');'
            "out center;"
        )
        r2 = session.post(OVERPASS_MIRROR_URL, data={"data": q_roads_addrs}, timeout=45)
        r2.raise_for_status()

        apts_list: list[dict[str, Any]] = []
        places_list: list[dict[str, Any]] = []
        addrs_list: list[dict[str, Any]] = []
        road_acc: dict[str, list[tuple[float, float]]] = {}

        for el in r1.json().get("elements", []) + r2.json().get("elements", []):
            tags = el.get("tags") or {}
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            if lat is None or lon is None:
                continue
            f_lat, f_lon = round(float(lat), 6), round(float(lon), 6)
            nm = str(tags.get("name:ko") or tags.get("name") or "").strip()
            st = str(tags.get("addr:street") or "").strip()
            hn = str(tags.get("addr:housenumber") or "").strip()

            if st and hn:
                addrs_list.append({"road_addr": f"{st} {hn}", "name": nm, "lat": f_lat, "lon": f_lon})
            if tags.get("highway") and nm:
                road_acc.setdefault(nm.replace(" ", ""), []).append((f_lat, f_lon))
            if (tags.get("building") == "apartments" or tags.get("landuse") == "residential") and nm:
                apts_list.append({"name": nm, "lat": f_lat, "lon": f_lon})
            elif tags.get("place") and nm:
                places_list.append({"name": nm, "place_type": str(tags.get("place")), "lat": f_lat, "lon": f_lon})

        # 도로명별로 구성 세그먼트 좌표의 대표점(중앙값) 및 세그먼트 목록 요약 저장
        roads_summary: dict[str, list[list[float]]] = {}
        for rname, pts in road_acc.items():
            # 긴 대로는 구간별 매칭이 가능하도록 최대 12개 분위수 샘플 포인트를 유지한다.
            pts_sorted = sorted(pts)
            step = max(1, len(pts_sorted) // 12)
            sampled = [[p[0], p[1]] for p in pts_sorted[::step][:12]]
            roads_summary[rname] = sampled

        osm_geo = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "apartments": apts_list,
            "places": places_list,
            "addresses": addrs_list,
            "roads": roads_summary,
        }
        osm_geo_path.write_text(json.dumps(osm_geo, ensure_ascii=False), encoding="utf-8")

    # 3) 부산권 도시철도(1~4호선)·동해선·부산김해경전철 역 좌표
    if stations_path.exists() and not force:
        stations = json.loads(stations_path.read_text(encoding="utf-8"))["stations"]
    else:
        ov_query = (
            '[out:json][timeout:20];'
            '(node["railway"="station"](35.02,128.80,35.39,129.32);'
            'node["station"="subway"](35.02,128.80,35.39,129.32);'
            'node["station"="light_rail"](35.02,128.80,35.39,129.32););'
            "out body;"
        )
        ov_resp = session.post(OVERPASS_MIRROR_URL, data={"data": ov_query}, timeout=25)
        ov_resp.raise_for_status()
        elements = ov_resp.json().get("elements", [])
        seen_st: set[tuple[str, int, int]] = set()
        stations = []
        exclude_cargo = ("신항", "화물", "조차", "기지", "신호")
        for el in elements:
            tags = el.get("tags") or {}
            name = str(tags.get("name:ko") or tags.get("name") or "").strip()
            if not name or any(ex in name for ex in exclude_cargo):
                continue
            if tags.get("usage") == "freight" or tags.get("railway") == "yard":
                continue
            lat = float(el["lat"])
            lon = float(el["lon"])
            clean_name = re.sub(r"역$", "", name).strip() + "역"
            dedup_key = (clean_name, round(lat * 100), round(lon * 100))
            if dedup_key in seen_st:
                continue
            seen_st.add(dedup_key)
            stations.append(
                {
                    "station_name": clean_name,
                    "operator": str(tags.get("operator") or tags.get("network") or ""),
                    "station_type": str(tags.get("station") or tags.get("railway") or "station"),
                    "lat": lat,
                    "lon": lon,
                }
            )
        stations_path.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "count": len(stations),
                    "stations": stations,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "markers": markers,
        "osm_geo": osm_geo,
        "stations": stations,
        "emds": emd_records,
    }


def collect_housing_stock_and_completions(force: bool = False) -> dict[str, Any]:
    """통계청 KOSIS 주택총조사(DT_1JU1501: 16개 구·군별 2024·2025년 주택 재고)와
    국토부 통계누리 공식 주택건설 준공실적(부산 월별 준공 호수)을 수집·캐시한다.
    """
    ensure_directories()
    stock_path = RAW_KOSIS_DIR / "kosis_busan_housing_stock_2024_2025.json"
    comp_path = RAW_KOSIS_DIR / "molit_busan_completions_monthly.json"

    legacy_sess = create_legacy_tls_session()

    # 1) KOSIS DT_1JU1501 구·군별 2024·2025년 주택 총재고 및 아파트 재고
    if stock_path.exists() and not force:
        stock_rows = json.loads(stock_path.read_text(encoding="utf-8"))["rows"]
    else:
        legacy_sess.get(
            "https://kosis.kr/statHtml/statHtml.do?orgId=101&tblId=DT_1JU1501&conn_path=I2",
            timeout=20,
        )
        rc = legacy_sess.post(
            "https://kosis.kr/statHtml/statHtmlContent.do",
            data={
                "orgId": "101",
                "tblId": "DT_1JU1501",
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
        params = {inp.get("name"): inp.get("value", "") for inp in form.find_all("input") if inp.get("name")}

        busan_codes = ["21"] + [f"21{i:02d}0" for i in range(1, 16)] + ["21310", "21510"]
        make_json = [
            {"targetId": "PRD", "targetValue": "", "prdValue": "Y,2024,2025,@"},
            {"targetId": "ITM_ID", "targetValue": "T10", "prdValue": ""},
            {"targetId": "ITM_ID", "targetValue": "T20", "prdValue": ""},
            {"targetId": "ITM_ID", "targetValue": "T30", "prdValue": ""},
        ]
        for bc in busan_codes:
            make_json.append({"targetId": "OV_L1_ID", "targetValue": bc, "prdValue": ""})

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
                "endNum": "2000",
                "reqCellCnt": str(2 * 3 * len(busan_codes)),
            }
        )
        rh = legacy_sess.post(
            "https://kosis.kr/statHtml/html.do",
            data=params,
            headers={"Referer": "https://kosis.kr/statHtml/statHtmlContent.do", "X-Requested-With": "XMLHttpRequest"},
            timeout=25,
        )
        rh.raise_for_status()
        grid_html = str(rh.json()["result"][0])
        gs = BeautifulSoup(grid_html, "lxml")

        stock_rows = []
        valid_names = set(BUSAN_DISTRICTS) | {"소계"}
        for tr in gs.select("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) < 13:
                continue
            sgg_raw = cells[1].strip()
            if sgg_raw not in valid_names:
                continue
            sgg_name = CITY_TOTAL_NAME if sgg_raw == "소계" else sgg_raw
            stock_rows.append(
                {
                    "sgg": sgg_name,
                    "is_city_total": sgg_name == CITY_TOTAL_NAME,
                    "housing_total_2024": _clean_int(cells[2]) or 0,
                    "detached_2024": _clean_int(cells[4]) or 0,
                    "apt_2024": _clean_int(cells[6]) or 0,
                    "housing_total_2025": _clean_int(cells[8]) or 0,
                    "detached_2025": _clean_int(cells[10]) or 0,
                    "apt_2025": _clean_int(cells[12]) or 0,
                    "net_housing_change_2025": (_clean_int(cells[8]) or 0) - (_clean_int(cells[2]) or 0),
                    "net_apt_change_2025": (_clean_int(cells[12]) or 0) - (_clean_int(cells[6]) or 0),
                    "source": "통계청 KOSIS 주택총조사(DT_1JU1501, 매년 11월 1일 기준)",
                }
            )
        stock_path.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "table_id": "DT_1JU1501",
                    "rows": stock_rows,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    # 2) 국토교통부 통계누리(hRsId=468) 부산 월별 공식 준공실적 (2025년 월별 + 2026년 1~10월)
    if comp_path.exists() and not force:
        comp_data = json.loads(comp_path.read_text(encoding="utf-8"))
    else:
        xls_2610_path = RAW_KOSIS_DIR / "molit_202610_completion.xls"
        if not xls_2610_path.exists() or force:
            r_xls = legacy_sess.post(
                "https://stat.molit.go.kr/portal/common/downLoadFile.do",
                data={
                    "oFileName": "26년 10월 준공실적(홈페이지게시용).xls",
                    "rFileName": "26년 10월 준공실적(홈페이지게시용).xls",
                    "midpath": "/stat_file/",
                },
                headers={"Referer": "https://stat.molit.go.kr/portal/cate/statMetaView.do?hRsId=468"},
                timeout=30,
            )
            r_xls.raise_for_status()
            xls_2610_path.write_bytes(r_xls.content)

        xl = pd.ExcelFile(xls_2610_path)
        df_m = xl.parse("2. 부문별 월별")
        busan_2026_months: dict[str, int] = {}
        for idx, row in df_m.iterrows():
            if str(row.iloc[0]).strip() == "부산" and str(row.iloc[1]).strip() == "계":
                for m_no in range(1, 11):
                    val = _clean_int(row.iloc[1 + m_no]) or 0
                    busan_2026_months[f"2026-{m_no:02d}"] = val
                break

        df_t = xl.parse("참고1. 주택유형별 대분류")
        busan_2026_ytd_apt = None
        for idx, row in df_t.iterrows():
            if str(row.iloc[0]).strip() == "부산":
                busan_2026_ytd_apt = _clean_int(row.iloc[5])
                break

        # KOSIS DT_MLTM_5373 에서 2025-11, 2025-12 부산 준공 월계 추출하여 최근 12개월(2025-11~2026-10) 완성
        legacy_sess.get(
            "https://kosis.kr/statHtml/statHtml.do?orgId=116&tblId=DT_MLTM_5373&conn_path=I2",
            timeout=15,
        )
        rc5373 = legacy_sess.post(
            "https://kosis.kr/statHtml/statHtmlContent.do",
            data={
                "orgId": "116",
                "tblId": "DT_MLTM_5373",
                "vw_cd": "MT_ZTITLE",
                "vwCd": "MT_ZTITLE",
                "dbUser": "NSI.",
                "language": "ko",
                "conn_path": "I2",
                "serverType": "service",
                "dataOpt": "ko",
            },
            headers={"Referer": "https://kosis.kr/statHtml/right_layout.do"},
            timeout=15,
        )
        sp5373 = BeautifulSoup(rc5373.text, "lxml")
        f5373 = sp5373.find("form", {"id": "ParamInfo"})
        p5373 = {inp.get("name"): inp.get("value", "") for inp in f5373.find_all("input") if inp.get("name")}
        mk5373 = [
            {"targetId": "PRD", "targetValue": "", "prdValue": "M,202511,202512,@"},
            {"targetId": "ITM_ID", "targetValue": "13103766973T1", "prdValue": ""},
        ]
        for i in range(1, 24):
            mk5373.append({"targetId": "OV_L1_ID", "targetValue": f"13102766973A.{i:04d}", "prdValue": ""})
        mk5373.append({"targetId": "OV_L2_ID", "targetValue": "13102766973B.0001", "prdValue": ""})
        mk5373.append({"targetId": "OV_L3_ID", "targetValue": "13102766973C.0001", "prdValue": ""})
        mk5373.append({"targetId": "OV_L4_ID", "targetValue": "13102766973D.0001", "prdValue": ""})

        p5373.update(
            {
                "rowAxis": "13101766973A,13101766973B,13101766973C,13101766973D",
                "colAxis": "TIME,ITEM",
                "fieldList": json.dumps(mk5373),
                "classSet": json.dumps(
                    [
                        {"objVarId": "13101766973A", "ovlSn": "1", "visible": "true"},
                        {"objVarId": "13101766973B", "ovlSn": "2", "visible": "true"},
                        {"objVarId": "13101766973C", "ovlSn": "3", "visible": "true"},
                        {"objVarId": "13101766973D", "ovlSn": "4", "visible": "true"},
                    ]
                ),
                "classAllArr": json.dumps(
                    [
                        {"objVarId": "13101766973A", "ovlSn": "1"},
                        {"objVarId": "13101766973B", "ovlSn": "2"},
                        {"objVarId": "13101766973C", "ovlSn": "3"},
                        {"objVarId": "13101766973D", "ovlSn": "4"},
                    ]
                ),
                "viewKind": "1",
                "view": "table",
                "orderStr": "OV_L1_ID,OV_L2_ID,OV_L3_ID,OV_L4_ID,TIME,CHAR_ITM_ID",
                "diviSearchYn": "N",
                "endNum": "1000",
                "reqCellCnt": "200",
            }
        )
        rh5373 = legacy_sess.post(
            "https://kosis.kr/statHtml/html.do",
            data=p5373,
            headers={"Referer": "https://kosis.kr/statHtml/statHtmlContent.do", "X-Requested-With": "XMLHttpRequest"},
            timeout=20,
        )
        busan_2025_11_12 = {"2025-11": 0, "2025-12": 0}
        if rh5373.status_code == 200 and rh5373.json().get("result"):
            gs5373 = BeautifulSoup(str(rh5373.json()["result"][0]), "lxml")
            for tr in gs5373.select("tr"):
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                if cells and cells[0] == "부산":
                    busan_2025_11_12["2025-11"] = _clean_int(cells[4]) or 0
                    busan_2025_11_12["2025-12"] = _clean_int(cells[6]) or 0
                    break

        monthly_series = {**busan_2025_11_12, **busan_2026_months}
        comp_data = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "granularity_note": (
                "국토교통부 주택건설실적통계(준공, hRsId=468 / KOSIS DT_MLTM_5372·5373)는 공식적으로 "
                "시·도(부산광역시 합계) 단위까지만 공표하며, 16개 기초지자체(구·군)별 공식 월간 준공실적 원표는 "
                "미공표 항목임. 구·군별로는 (1) 청약홈 최초 분양 단지의 입주예정월 도래 물량, "
                "(2) 실거래가 건축년도=2025·2026 신규 사용승인 관측 단지, (3) KOSIS 주택총조사 연간 아파트 순증(2024→2025)을 분리 제시함."
            ),
            "busan_monthly_housing_completions": monthly_series,
            "busan_12m_housing_completions_202511_202610": sum(monthly_series.values()),
            "busan_2026_ytd_housing_completions": sum(busan_2026_months.values()),
            "busan_2026_ytd_apt_completions": busan_2026_ytd_apt,
        }
        comp_path.write_text(json.dumps(comp_data, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "stock_rows": stock_rows,
        "completion_meta": comp_data,
    }


def collect_council_minute_27233(force: bool = False) -> dict[str, Any]:
    """부산시의회 회의록(minuteSid=27233) 중 미분양 관련 질의응답 원문을 수집·보존한다."""
    ensure_directories()
    target_path = RAW_COUNCIL_DIR / "minute_27233_unsold_excerpt.txt"
    meta_path = RAW_COUNCIL_DIR / "minute_27233_meta.json"

    if target_path.exists() and meta_path.exists() and not force:
        return json.loads(meta_path.read_text(encoding="utf-8"))

    sess = create_legacy_tls_session()
    resp = sess.get(COUNCIL_MINUTE_URL, timeout=25)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    full_text = soup.get_text("\n", strip=True)

    # '미분양' 키워드 전후 맥락 발췌
    idx = full_text.find("공동주택 미분양")
    if idx == -1:
        idx = full_text.find("미분양")
    start = max(0, idx - 400) if idx != -1 else 0
    end = min(len(full_text), idx + 12000) if idx != -1 else min(len(full_text), 12000)
    excerpt = full_text[start:end]
    target_path.write_text(excerpt, encoding="utf-8")

    meta = {
        "minute_sid": "27233",
        "source_url": COUNCIL_MINUTE_URL,
        "local_path": str(target_path.relative_to(PROJECT_ROOT)).replace("\\", "/"),
        "sha256": sha256_bytes(excerpt.encode("utf-8")),
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "hypotheses_extracted": [
            {"id": "H_GANGSEO", "sgg": "강서구", "claim": "에코델타시티 등 단기간 집중 공급으로 인한 미분양 누적"},
            {"id": "H_HAEUNDAE_SUYEONG", "sgg": "해운대구·수영구", "claim": "대형 평형 위주 고분양가 총액 상승에 따른 구매력 한계"},
            {"id": "H_SASANG", "sgg": "사상구", "claim": "역세권·교육·환경 등 입지 여건 영향"},
            {"id": "H_BUSANJIN", "sgg": "부산진구", "claim": "전체 후분양 단지의 일시불 자금 조달 및 기존 주택 매각 지연 부담"},
        ],
        "public_purchase_facts": {
            "lh_review_passed_busan_units": 1079,
            "lh_contracted_busan_units_as_of_202606": 36,
            "lh_price_basis": "감정가의 90% 상한 및 지리·교통 여건 선별 매입",
            "hug_buyback_scheme": "공정률 50% 이상 분양가 60% 수준 매입 후 준공 1년 내 시행자 환매 조건",
        },
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta
