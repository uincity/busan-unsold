"""부산시 미분양주택 현황 원본 엑셀(총괄표·업체별현황) 및 PDF 대조 파서 모듈.

왜 이렇게 설계했는가:
1. 총괄표: 연도별로 '준공후' 표의 시작 행(23행 vs 24행)이 다르고, 우측 비교 열이 '전월 말일'이 아닌
   '당월 15일'인 달(2023-11, 2024-06 등)이 존재하므로 동적 섹션 탐색과 비교기준 라벨 분리를 수행한다.
   또한 '강서구'와 '강서구(경자청)'을 합산해야 16개 구·군 합계가 부산시 합계와 일치한다.
2. 업체별현황: 주택형별 행과 '소계'·'합계' 행의 이중 합산을 원천 차단하고, '사업주체 비공개 요청'
   블록은 단지명이나 물량을 절대 추정하지 않고 비공개 메타데이터(승인일·준공여부·택지종류)만 기록한다.
3. 사업장 식별(project_uid): 단지명만 같은 이종 단지(범전동 삼한골든뷰 vs 부곡동 삼한골든뷰)와
   차수 분리 단지, 단지명 소폭 변경 단지를 정확히 식별하기 위해 (구군, 동, 정규화 지번/블록, 승인일)을 결합한다.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pymupdf

from src.config import BUSAN_DISTRICTS, CITY_TOTAL_NAME
from src.xlsx_fast import SheetData, load_xlsx_sheets

DISTRICT_SET = set(BUSAN_DISTRICTS)


def clean_str(val: Any) -> str:
    """셀 값을 공백 정규화된 문자열로 변환한다."""
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def compact_str(val: Any) -> str:
    """모든 공백·개행을 제거한 문자열을 반환한다('소  계', '합     계' 판별용)."""
    if val is None:
        return ""
    return re.sub(r"\s+", "", str(val))


def to_int_or_zero(val: Any) -> int:
    """수치 셀을 정수로 변환한다. 신규 분양 단지의 전월 표기('.','-', '신규') 및 공란은 0으로 처리한다."""
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return int(round(float(val)))
    txt = str(val).strip().replace(",", "")
    if txt in ("", "-", ".", "·", "신규", "해당없음"):
        return 0
    m = re.search(r"[-+]?\d+(?:\.\d+)?", txt)
    if not m:
        return 0
    return int(round(float(m.group(0))))


def to_optional_int(val: Any) -> int | None:
    """수치 셀을 정수로 변환하되 공란·비공개(None)는 None을 유지한다(비공개 0 오인 방지)."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return int(round(float(val)))
    txt = str(val).strip().replace(",", "")
    if txt == "":
        return None
    if txt == "-":
        return 0
    try:
        return int(round(float(txt)))
    except ValueError:
        return None


def normalize_date_str(val: Any, ym_only: bool = False) -> str:
    """엑셀 날짜(datetime, '2017.8.23', '2017-08-23', '2020.2')를 ISO 문자열로 표준화한다."""
    if val is None:
        return ""
    if isinstance(val, (datetime, date)):
        return val.strftime("%Y-%m") if ym_only else val.strftime("%Y-%m-%d")
    txt = clean_str(val)
    if txt in ("", "-"):
        return ""
    # YYYY-MM-DD 또는 YYYY.M.D 형태 매칭
    m_full = re.search(r"(19\d{2}|20\d{2})[.\-/년\s]+(\d{1,2})[.\-/월\s]+(\d{1,2})", txt)
    if m_full:
        y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        return f"{y:04d}-{mo:02d}" if ym_only else f"{y:04d}-{mo:02d}-{d:02d}"
    m_ym = re.search(r"(19\d{2}|20\d{2})[.\-/년\s]+(\d{1,2})", txt)
    if m_ym:
        y, mo = int(m_ym.group(1)), int(m_ym.group(2))
        return f"{y:04d}-{mo:02d}"
    return txt


def normalize_sgg_name(raw: Any) -> tuple[str | None, bool]:
    """시군구 셀 문자열을 16개 표준 구·군명 또는 '부산광역시'로 정규화하고 경자청 여부를 반환한다."""
    txt = compact_str(raw)
    if not txt:
        return None, False
    if txt in ("부산광역시", "부산시", "합계", "총계") and "부산" in txt:
        return CITY_TOTAL_NAME, False
    if txt.startswith("강서구") and ("경자청" in txt or "경제자유" in txt):
        return "강서구", True
    if txt in DISTRICT_SET:
        return txt, False
    return None, False


def classify_comparison_basis(ym: str, comp_header: str) -> str:
    """총괄표 우측 비교 열이 '전월 말일'인지 '당월 15일(중간집계)'인지 판별한다."""
    compact = compact_str(comp_header)
    if ".15." in compact or "15일" in compact:
        return "mid_month_15th"
    # 기준월과 동일한 월 숫자가 비교 헤더에 들어 있으면 당월 중간 비교로 분류
    month_num = int(ym.split("-")[1])
    m = re.search(r"'\d{2}\.(\d{1,2})(?:월|\.)", compact)
    if m and int(m.group(1)) == month_num:
        return "mid_month_or_same_month"
    return "prev_month_end"


def parse_summary_sheet(sheet: SheetData, ym: str) -> list[dict[str, Any]]:
    """'총괄표' 시트에서 부산광역시 및 16개 구·군의 전체·준공후·면적별 공식 집계를 추출한다."""
    # 섹션 시작 행 탐지: 상단(총괄)과 하단(준공후) 두 블록을 찾는다.
    section_starts: list[tuple[str, int]] = []
    for r_no in range(1, sheet.max_row + 1):
        c1 = compact_str(sheet.cell(r_no, 1))
        if "미분양주택현황" in c1:
            sec_type = "after" if "준공후" in c1 else "total"
            section_starts.append((sec_type, r_no))

    if len(section_starts) < 2:
        # 제목 행 문구가 달라도 '시군별' 헤더 2개를 기준으로 안전하게 탐지
        section_starts = []
        for r_no in range(1, sheet.max_row + 1):
            if compact_str(sheet.cell(r_no, 1)) == "시군별":
                sec_type = "total" if not section_starts else "after"
                section_starts.append((sec_type, r_no - 1))

    if len(section_starts) < 2:
        raise ValueError(f"[{ym}] 총괄표에서 총괄/준공후 2개 섹션을 찾지 못했습니다.")

    parsed_sections: dict[str, dict[str, dict[str, Any]]] = {"total": {}, "after": {}}
    basis_meta: dict[str, tuple[str, str, str]] = {}

    for idx, (sec_type, title_row) in enumerate(section_starts[:2]):
        end_row = section_starts[idx + 1][1] - 1 if idx + 1 < len(section_starts) else sheet.max_row
        header_row = title_row + 1
        curr_label = clean_str(sheet.cell(header_row, 3))
        comp_label = clean_str(sheet.cell(header_row, 8))
        comp_type = classify_comparison_basis(ym, comp_label)
        basis_meta[sec_type] = (curr_label, comp_label, comp_type)

        sec_store = parsed_sections[sec_type]
        for r_no in range(header_row + 2, end_row + 1):
            sgg_name, is_fez = normalize_sgg_name(sheet.cell(r_no, 1))
            if sgg_name is None:
                continue

            reported_diff = to_int_or_zero(sheet.cell(r_no, 2))
            total_val = to_int_or_zero(sheet.cell(r_no, 3))
            le40 = to_int_or_zero(sheet.cell(r_no, 4))
            a40_60 = to_int_or_zero(sheet.cell(r_no, 5))
            a60_85 = to_int_or_zero(sheet.cell(r_no, 6))
            gt85 = to_int_or_zero(sheet.cell(r_no, 7))

            if sgg_name not in sec_store:
                sec_store[sgg_name] = {
                    "reported_diff": reported_diff,
                    "count": total_val,
                    "area_le40": le40,
                    "area_40_60": a40_60,
                    "area_60_85": a60_85,
                    "area_gt85": gt85,
                    "fez_count": total_val if is_fez else 0,
                    "row_no": r_no,
                }
            else:
                # 강서구 + 강서구(경자청) 행을 통합 합산하되 경자청 물량을 별도 보존한다.
                entry = sec_store[sgg_name]
                entry["reported_diff"] += reported_diff
                entry["count"] += total_val
                entry["area_le40"] += le40
                entry["area_40_60"] += a40_60
                entry["area_60_85"] += a60_85
                entry["area_gt85"] += gt85
                if is_fez:
                    entry["fez_count"] += total_val

    curr_label, comp_label, comp_type = basis_meta["total"]
    records: list[dict[str, Any]] = []
    expected_entities = (CITY_TOTAL_NAME,) + BUSAN_DISTRICTS

    for entity in expected_entities:
        if entity not in parsed_sections["total"] or entity not in parsed_sections["after"]:
            raise ValueError(f"[{ym}] 총괄표에서 '{entity}' 행이 누락되었습니다.")

        tot = parsed_sections["total"][entity]
        aft = parsed_sections["after"][entity]
        records.append(
            {
                "ym": ym,
                "sgg": entity,
                "is_city_total": entity == CITY_TOTAL_NAME,
                "total_unsold": tot["count"],
                "before_completion_unsold": tot["count"] - aft["count"],
                "after_completion_unsold": aft["count"],
                "area_le40": tot["area_le40"],
                "area_40_60": tot["area_40_60"],
                "area_60_85": tot["area_60_85"],
                "area_gt85": tot["area_gt85"],
                "after_area_le40": aft["area_le40"],
                "after_area_40_60": aft["area_40_60"],
                "after_area_60_85": aft["area_60_85"],
                "after_area_gt85": aft["area_gt85"],
                "fez_total_unsold": tot["fez_count"],
                "fez_after_unsold": aft["fez_count"],
                "raw_reported_diff_total": tot["reported_diff"],
                "raw_reported_diff_after": aft["reported_diff"],
                "current_basis_label": curr_label,
                "comparison_basis_label": comp_label,
                "comparison_basis_type": comp_type,
                "source_sheet": sheet.name,
                "total_row_no": tot["row_no"],
                "after_row_no": aft["row_no"],
            }
        )

    return records


def parse_location_field(sgg: str, emd: str, raw_location: str) -> dict[str, str]:
    """소재지 원문에서 지번/블록 주소, 괄호 안 단지 표기명, 주택유형 주석 및 확인 등급을 추출한다."""
    lines = [line.strip() for line in str(raw_location).splitlines() if line.strip()]
    joined = " ".join(lines)

    # '*도시형생활주택(원룸형)' 같은 별표 주석 분리
    notes = [ln for ln in lines if ln.startswith("*") or ln.startswith("※")]
    non_note_text = " ".join(ln for ln in lines if not (ln.startswith("*") or ln.startswith("※")))

    # 괄호 안 단지명 추출: 전화번호(예: 1544-3701, 051-...) 괄호는 제외하고 실제 단지명을 선택
    paren_matches = re.findall(r"\(([^()]+)\)", non_note_text)
    valid_parens = [
        p for p in paren_matches if not re.fullmatch(r"[\d\-\s~.~]+", p.strip())
    ]
    project_name = ""
    address_part = non_note_text
    for p in paren_matches:
        if p not in valid_parens:
            address_part = address_part.replace(f"({p})", " ")
    if valid_parens:
        project_name = clean_str(valid_parens[-1])
        last_paren = f"({valid_parens[-1]})"
        idx = address_part.rfind(last_paren)
        if idx >= 0:
            address_part = (address_part[:idx] + " " + address_part[idx + len(last_paren) :]).strip()

    # 주소 앞부분에 중복 기재된 '부산광역시', 시군구, 읍면동 접두어 제거
    addr_clean = clean_str(address_part)
    for prefix in ("부산광역시", "부산시", sgg, emd):
        if prefix and addr_clean.startswith(prefix):
            addr_clean = addr_clean[len(prefix) :].strip()

    # 주택유형 확인 등급 분류 (추정 금지: 명시된 경우만 확인 처리)
    check_target = f"{joined} {project_name}"
    if any(k in check_target for k in ("도시형", "연립", "다세대", "오피스텔", "생활숙박", "원룸형", "타운하우스")):
        housing_type_check = "비아파트_확인"
    elif "아파트" in check_target or "APT" in check_target.upper():
        housing_type_check = "아파트_표기확인"
    else:
        housing_type_check = "주택유형_미명시"

    return {
        "address_detail": addr_clean,
        "project_name": project_name or addr_clean,
        "housing_note": " ".join(notes),
        "housing_type_check": housing_type_check,
    }


def build_project_uid(
    sgg: str,
    emd: str,
    address_detail: str,
    project_name: str,
    approval_date: str,
) -> str:
    """주소(핵심 지번/블록)·차수·분양승인연도를 결합하여 시계열 추적용 사업장 고유키(project_uid)를 생성한다.

    왜 이렇게 정규화하는가:
    - '삼한골든뷰'(범전동 450 vs 부곡동 267-6), '문현경동리인'(문현동 1244 vs 산89-1)처럼 실제 지번이 다른
      별개 단지는 엄격히 분리하면서도,
    - 동일 단지에 도로명 병기('연수로 340/ 광안동 1027-8'), 법정동 중복 기재('부암동' 내 '부전동 80-53'),
      승인일 일자 오기('2018-10-08' vs '2018-10-15')가 섞인 경우 하나의 고유 사업장으로 일관되게 연결하기 위함이다.
    """
    raw_part = address_detail.split("/")[-1] if "/" in address_detail else address_detail
    addr_norm = compact_str(raw_part)
    addr_norm = re.sub(r"(도시형생활주택|아파트|연립주택|다세대주택)", "", addr_norm)
    addr_norm = re.sub(r"[가-힣0-9]+(?:읍|면|동|가|리)(?=\d|산\d)", "", addr_norm)
    addr_norm = re.sub(r"(번지일원|번지외\d+필지|외\d+필지|번지|일원)$", "", addr_norm)

    # 1순위: 공공택지 블록 코드(예: EDC공동16블록, 공동28블록)
    block_match = re.search(r"([A-Za-z가-힣]*\d+\s*블록|[A-Za-z0-9\-]+BL)", addr_norm, re.IGNORECASE)
    if block_match:
        lot_token = block_match.group(1).upper()
    else:
        # 2순위: 지번(산89-1, 1027-8, 450 등)
        lot_match = re.search(r"(산?\d+(?:-\d+)?)", addr_norm)
        lot_token = lot_match.group(1) if lot_match else addr_norm[:20]

    phase_match = re.search(r"(\d+차)", project_name)
    phase_token = phase_match.group(1) if phase_match else ""

    year_token = approval_date[:4] if (approval_date and len(approval_date) >= 4) else "NOYEAR"
    raw_key = f"{sgg}|{lot_token}|{phase_token}|{year_token}"
    short_hash = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:10]
    return f"{sgg}_{lot_token}_{short_hash}"


def parse_scale_area(raw_scale: Any) -> tuple[str, float | None, str]:
    """'규모별(전용 ㎡)' 셀에서 원문 표기, 전용면적(㎡) 수치, 총괄표 기준 4개 면적구간을 추출한다.

    주의: '34A'처럼 평형 또는 약칭만 적힌 경우와 '84.9357', '49A(49.20㎡)'처럼 ㎡가 적힌 경우가 혼재한다.
    괄호 안 ㎡ 표기가 있으면 우선 추출하고, 모호한 약칭도 수치 범위 그대로만 기록한다.
    """
    raw_txt = clean_str(raw_scale)
    if not raw_txt:
        return "", None, "미상"

    sqm_val: float | None = None
    if isinstance(raw_scale, (int, float)):
        sqm_val = float(raw_scale)
    else:
        paren_sqm = re.search(r"\((\d+(?:\.\d+)?)\s*㎡?\)", raw_txt)
        if paren_sqm:
            sqm_val = float(paren_sqm.group(1))
        else:
            num_match = re.search(r"(\d+(?:\.\d+)?)", raw_txt)
            if num_match:
                sqm_val = float(num_match.group(1))

    if sqm_val is None:
        bucket = "미상"
    elif sqm_val <= 40.0:
        bucket = "40㎡이하"
    elif sqm_val <= 60.0:
        bucket = "40~60㎡"
    elif sqm_val <= 85.0:
        bucket = "60~85㎡"
    else:
        bucket = "85㎡초과"

    return raw_txt, sqm_val, bucket


def _build_merge_top_lookup(sheet: SheetData, target_col: int) -> dict[int, Any]:
    """특정 열(예: 4열 읍면동)이 여러 행에 걸쳐 실제 병합된 경우에만 상단 셀 값을 매핑한다."""
    lookup: dict[int, Any] = {}
    for min_r, min_c, max_r, max_c in sheet.merges:
        if min_c <= target_col <= max_c:
            top_val = sheet.cell(min_r, min_c)
            if top_val is not None:
                for r in range(min_r, max_r + 1):
                    lookup[r] = top_val
    return lookup


def parse_detail_sheet(sheet: SheetData, ym: str) -> dict[str, Any]:
    """'업체별현황' 시트를 파싱하여 사업장 월별 내역, 주택형별 내역, 시트 내 구·군 합계행을 반환한다."""
    emd_merge_map = _build_merge_top_lookup(sheet, 4)

    projects: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []
    sheet_district_totals: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    current_sgg: str | None = None
    current_is_fez: bool = False
    after_district_total: bool = False
    open_proj: dict[str, Any] | None = None
    record_seq = 0
    seen_uids_in_month: dict[str, int] = {}

    def finalize_open_project(end_row: int) -> None:
        nonlocal open_proj, record_seq
        if open_proj is None:
            return
        proj = open_proj
        open_proj = None
        record_seq += 1
        proj["record_seq"] = record_seq
        proj["end_row"] = end_row

        if proj["is_disclosed"]:
            u_list = proj.pop("_unit_rows", [])
            sum_supply = sum(u["total_supply"] for u in u_list)
            sum_prev = sum(u["prev_unsold"] for u in u_list)
            sum_curr = sum(u["curr_unsold"] for u in u_list)

            sub = proj.pop("_subtotal", None)
            if sub is not None and u_list:
                if sub["curr_unsold"] != sum_curr or sub["total_supply"] != sum_supply:
                    warnings.append(
                        f"[{ym}] {proj['sgg']} {proj['project_name']} (R{proj['start_row']}): "
                        f"주택형 합계({sum_supply}/{sum_curr}) != 소계행({sub['total_supply']}/{sub['curr_unsold']})"
                    )
                proj["total_supply"] = sub["total_supply"]
                proj["prev_unsold"] = sub["prev_unsold"]
                proj["curr_unsold"] = sub["curr_unsold"]
            elif sub is not None:
                proj["total_supply"] = sub["total_supply"]
                proj["prev_unsold"] = sub["prev_unsold"]
                proj["curr_unsold"] = sub["curr_unsold"]
            else:
                proj["total_supply"] = sum_supply
                proj["prev_unsold"] = sum_prev
                proj["curr_unsold"] = sum_curr

            proj["unit_type_count"] = len(u_list)
            for u_idx, u in enumerate(u_list, start=1):
                u["unit_seq"] = u_idx
                units.append(u)
        else:
            proj.pop("_unit_rows", None)
            sub = proj.pop("_subtotal", None)
            # 비공개 사업장은 원본에 수치가 없으므로 절대 0이나 추정치를 넣지 않고 None으로 유지한다.
            proj["total_supply"] = sub["total_supply"] if sub else None
            proj["prev_unsold"] = sub["prev_unsold"] if sub else None
            proj["curr_unsold"] = sub["curr_unsold"] if sub else None
            proj["unit_type_count"] = 0

        projects.append(proj)

    # 데이터 시작 행 탐색 (보통 5행부터 시작)
    start_scan_row = 5
    for r_no in range(1, min(10, sheet.max_row + 1)):
        if "당해월" in compact_str(sheet.cell(r_no, 15)) or "당해월" in compact_str(sheet.cell(r_no, 14)):
            start_scan_row = r_no + 1
            break

    skip_dummy_subtotal = False

    for r_no in range(start_scan_row, sheet.max_row + 1):
        c1 = compact_str(sheet.cell(r_no, 1))
        c2 = compact_str(sheet.cell(r_no, 2))
        c3_raw = sheet.cell(r_no, 3)
        c3 = compact_str(c3_raw)
        c5_raw = sheet.cell(r_no, 5)
        c5_clean = clean_str(c5_raw)
        c8_compact = compact_str(sheet.cell(r_no, 8))

        # 1) 시군구 시작 감지
        sgg_candidate, is_fez = normalize_sgg_name(c3_raw)
        if sgg_candidate and sgg_candidate != CITY_TOTAL_NAME:
            finalize_open_project(r_no - 1)
            current_sgg = sgg_candidate
            current_is_fez = is_fez
            after_district_total = False
            skip_dummy_subtotal = False
        elif after_district_total and current_sgg and (c5_clean or "해당없음" in "".join(compact_str(sheet.cell(r_no, col)) for col in range(8, 12))):
            # 원표 작성자가 이전 구·군 '합계' 직후 다음 구·군의 3열(시군구명) 기입을 누락한 경우(예: 2026-02 해운대구, 2026-03 수영구)
            # 표준 16개 구·군 순서에 따라 다음 구·군으로 자동 전환하고 경고를 기록한다.
            cur_idx = BUSAN_DISTRICTS.index(current_sgg)
            if cur_idx + 1 < len(BUSAN_DISTRICTS):
                next_sgg = BUSAN_DISTRICTS[cur_idx + 1]
                warnings.append(
                    f"[{ym}] R{r_no}: 이전 구·군({current_sgg}) 합계 이후 시군구명 기입 누락 감지 -> 표준 순서상 '{next_sgg}'로 보정"
                )
                current_sgg = next_sgg
                current_is_fez = False
                after_district_total = False
                skip_dummy_subtotal = False

        if current_sgg is None:
            continue

        # 2) 구·군 '합계' 행 처리 (이중 합산 방지를 위해 사업장 리스트와 분리 저장)
        if "합계" in (c1, c2, c3) or c2.startswith("합계"):
            finalize_open_project(r_no - 1)
            skip_dummy_subtotal = False
            after_district_total = True
            tot_entry = sheet_district_totals.setdefault(
                current_sgg,
                {"total_supply": 0, "prev_unsold": 0, "curr_unsold": 0, "row_nos": []},
            )
            tot_entry["total_supply"] += to_int_or_zero(sheet.cell(r_no, 13))
            tot_entry["prev_unsold"] += to_int_or_zero(sheet.cell(r_no, 14))
            tot_entry["curr_unsold"] += to_int_or_zero(sheet.cell(r_no, 15))
            tot_entry["row_nos"].append(r_no)
            continue

        # 3) '해당없음' 구·군(예: 중구) 처리
        joined_8_11 = "".join(compact_str(sheet.cell(r_no, col)) for col in range(8, 12))
        if "해당없음" in joined_8_11 or "해당없음" in compact_str(c5_raw):
            finalize_open_project(r_no - 1)
            skip_dummy_subtotal = True
            continue

        # 4) 사업장 '소계' 행 처리
        if c8_compact == "소계" or any(compact_str(sheet.cell(r_no, col)) == "소계" for col in (5, 6, 7, 9, 10, 11, 12)):
            if skip_dummy_subtotal:
                skip_dummy_subtotal = False
                continue
            if open_proj is not None:
                open_proj["_subtotal"] = {
                    "total_supply": to_int_or_zero(sheet.cell(r_no, 13)),
                    "prev_unsold": to_int_or_zero(sheet.cell(r_no, 14)),
                    "curr_unsold": to_int_or_zero(sheet.cell(r_no, 15)),
                    "row_no": r_no,
                }
                finalize_open_project(r_no)
            continue

        # 5) 신규 사업장 시작 행 (5열 소재지가 존재하는 경우)
        if c5_clean:
            finalize_open_project(r_no - 1)
            approval_dt = normalize_date_str(sheet.cell(r_no, 16), ym_only=False)
            deadline_dt = normalize_date_str(sheet.cell(r_no, 17), ym_only=False)
            completion_ym = normalize_date_str(sheet.cell(r_no, 18), ym_only=True)
            comp_status_raw = compact_str(sheet.cell(r_no, 19))
            if comp_status_raw in ("준공", "준공후"):
                comp_status = "준공"
            elif comp_status_raw in ("미준공", "준공전"):
                comp_status = "미준공"
            else:
                comp_status = clean_str(sheet.cell(r_no, 19))

            zone_name = clean_str(sheet.cell(r_no, 20))
            if zone_name == "-":
                zone_name = ""
            land_type = clean_str(sheet.cell(r_no, 21))

            if "비공개" in c5_clean:
                open_proj = {
                    "ym": ym,
                    "project_uid": None,
                    "is_disclosed": False,
                    "disclosure_status": "비공개",
                    "sgg": current_sgg,
                    "is_fez": current_is_fez,
                    "emd": "",
                    "location_raw": c5_clean,
                    "address_detail": "",
                    "project_name": None,
                    "housing_note": "",
                    "housing_type_check": "비공개_미확인",
                    "builder": None,
                    "developer": None,
                    "sector_type": None,
                    "sale_type": None,
                    "approval_date": approval_dt,
                    "contract_deadline": deadline_dt,
                    "completion_ym": completion_ym,
                    "completion_status": comp_status,
                    "zone_name": zone_name,
                    "land_type": land_type,
                    "source_sheet": sheet.name,
                    "start_row": r_no,
                    "_unit_rows": [],
                    "_subtotal": None,
                }
            else:
                raw_emd = sheet.cell(r_no, 4)
                if raw_emd is None:
                    raw_emd = emd_merge_map.get(r_no)
                emd = clean_str(raw_emd)
                loc_info = parse_location_field(current_sgg, emd, str(c5_raw))
                p_uid = build_project_uid(
                    sgg=current_sgg,
                    emd=emd,
                    address_detail=loc_info["address_detail"],
                    project_name=loc_info["project_name"],
                    approval_date=approval_dt,
                )
                seen_uids_in_month[p_uid] = seen_uids_in_month.get(p_uid, 0) + 1
                if seen_uids_in_month[p_uid] > 1:
                    p_uid = f"{p_uid}_b{seen_uids_in_month[p_uid]}"
                open_proj = {
                    "ym": ym,
                    "project_uid": p_uid,
                    "is_disclosed": True,
                    "disclosure_status": "공개",
                    "sgg": current_sgg,
                    "is_fez": current_is_fez,
                    "emd": emd,
                    "location_raw": c5_clean,
                    "address_detail": loc_info["address_detail"],
                    "project_name": loc_info["project_name"],
                    "housing_note": loc_info["housing_note"],
                    "housing_type_check": loc_info["housing_type_check"],
                    "builder": clean_str(sheet.cell(r_no, 8)),
                    "developer": clean_str(sheet.cell(r_no, 9)),
                    "sector_type": clean_str(sheet.cell(r_no, 10)),
                    "sale_type": clean_str(sheet.cell(r_no, 11)),
                    "approval_date": approval_dt,
                    "contract_deadline": deadline_dt,
                    "completion_ym": completion_ym,
                    "completion_status": comp_status,
                    "zone_name": zone_name,
                    "land_type": land_type,
                    "source_sheet": sheet.name,
                    "start_row": r_no,
                    "_unit_rows": [],
                    "_subtotal": None,
                }
                # 공개 사업장 첫 행에 함께 기재된 첫 번째 주택형 데이터 추출
                if any(sheet.cell(r_no, col) is not None for col in (12, 13, 14, 15)):
                    scale_raw, sqm, bucket = parse_scale_area(sheet.cell(r_no, 12))
                    open_proj["_unit_rows"].append(
                        {
                            "ym": ym,
                            "project_uid": p_uid,
                            "sgg": current_sgg,
                            "project_name": loc_info["project_name"],
                            "scale_raw": scale_raw,
                            "area_sqm": sqm,
                            "area_bucket": bucket,
                            "total_supply": to_int_or_zero(sheet.cell(r_no, 13)),
                            "prev_unsold": to_int_or_zero(sheet.cell(r_no, 14)),
                            "curr_unsold": to_int_or_zero(sheet.cell(r_no, 15)),
                            "completion_status": comp_status,
                            "row_no": r_no,
                        }
                    )
            continue

        # 6) 열려 있는 공개 사업장의 추가 주택형(규모별) 행 또는 '소계' 라벨 누락 소계행 처리
        if open_proj is not None and open_proj["is_disclosed"]:
            c12_val = sheet.cell(r_no, 12)
            has_nums_13_15 = any(sheet.cell(r_no, col) is not None for col in (13, 14, 15))
            if c12_val is None and has_nums_13_15 and len(open_proj["_unit_rows"]) >= 1:
                # 8열 '소계' 문구와 12열 '규모별'이 모두 비어 있고 13~15열 합계 숫자만 있는 행(예: 2023-11, 2025-01 등)은 무표기 소계행이다.
                open_proj["_subtotal"] = {
                    "total_supply": to_int_or_zero(sheet.cell(r_no, 13)),
                    "prev_unsold": to_int_or_zero(sheet.cell(r_no, 14)),
                    "curr_unsold": to_int_or_zero(sheet.cell(r_no, 15)),
                    "row_no": r_no,
                }
                finalize_open_project(r_no)
                continue
            if c12_val is not None or has_nums_13_15:
                scale_raw, sqm, bucket = parse_scale_area(c12_val)
                open_proj["_unit_rows"].append(
                    {
                        "ym": ym,
                        "project_uid": open_proj["project_uid"],
                        "sgg": open_proj["sgg"],
                        "project_name": open_proj["project_name"],
                        "scale_raw": scale_raw,
                        "area_sqm": sqm,
                        "area_bucket": bucket,
                        "total_supply": to_int_or_zero(sheet.cell(r_no, 13)),
                        "prev_unsold": to_int_or_zero(sheet.cell(r_no, 14)),
                        "curr_unsold": to_int_or_zero(sheet.cell(r_no, 15)),
                        "completion_status": open_proj["completion_status"],
                        "row_no": r_no,
                    }
                )

    finalize_open_project(sheet.max_row)

    return {
        "projects": projects,
        "units": units,
        "sheet_district_totals": sheet_district_totals,
        "warnings": warnings,
    }


def inspect_pdf_attachment(pdf_path: Path) -> dict[str, Any]:
    """첨부 PDF의 페이지 수·텍스트 레이어 유무(벡터 PDF vs 스캔 이미지 PDF) 및 총괄 수치를 점검한다.

    원본 게시판에 손상된 PDF(예: 2026-07 1차 업로드본)가 포함된 경우에도 파이프라인이 중단되지 않도록
    예외를 포착하여 손상 여부를 메타데이터로 기록한다.
    """
    try:
        doc = pymupdf.open(pdf_path)
    except Exception as exc:
        return {
            "page_count": 0,
            "total_words": 0,
            "total_images": 0,
            "is_scanned_image_only": False,
            "is_corrupt_pdf": True,
            "pdf_error": str(exc),
            "pdf_busan_total": None,
        }

    page_count = len(doc)
    total_words = 0
    total_images = 0
    page0_text = ""

    # 속도 최적화를 위해 앞 2페이지 샘플링으로 텍스트 레이어 유무 및 총괄표 수치를 판별한다.
    sample_pages = min(page_count, 2)
    for idx in range(sample_pages):
        page = doc[idx]
        words = page.get_text("words")
        total_words += len(words)
        total_images += len(page.get_images())
        if idx == 0:
            page0_text = page.get_text("text")

    doc.close()
    is_scanned_image_only = (total_words == 0 and total_images > 0)

    # 벡터 PDF의 첫 페이지가 총괄표인 경우 '부산광역시' 합계 숫자를 대조용으로 추출
    pdf_busan_total: int | None = None
    if page0_text and "부산광역시" in page0_text:
        m = re.search(r"부산광역시\s+([\-+]?\d[\d,]*)\s+(\d[\d,]*)", page0_text)
        if m:
            pdf_busan_total = int(m.group(2).replace(",", ""))

    return {
        "page_count": page_count,
        "total_words": total_words,
        "total_images": total_images,
        "is_scanned_image_only": is_scanned_image_only,
        "is_corrupt_pdf": False,
        "pdf_error": "",
        "pdf_busan_total": pdf_busan_total,
    }


def parse_month_package(pkg: dict[str, Any], project_root: Path) -> dict[str, Any]:
    """단일 기준월 수집 패키지(엑셀 우선, PDF 대조)를 파싱하여 표준화된 데이터 묶음을 반환한다."""
    ym = pkg["ym"]
    excel_att = next(
        (a for a in pkg["attachments"] if a["file_role"].startswith("excel_")),
        None,
    )
    if excel_att is None:
        raise FileNotFoundError(f"[{ym}] 파싱 가능한 엑셀 첨부파일이 없습니다.")

    excel_path = project_root / excel_att["local_path"]
    sheets = load_xlsx_sheets(excel_path)
    if not sheets:
        raise ValueError(f"[{ym}] 엑셀 시트가 비어 있습니다: {excel_path}")

    summary_sheet = next((s for s in sheets if "총괄" in s.name), sheets[0])
    detail_sheet = next((s for s in sheets if "업체" in s.name or "현황" in s.name and s != summary_sheet), None)
    if detail_sheet is None and len(sheets) >= 2:
        detail_sheet = sheets[1]

    district_rows = parse_summary_sheet(summary_sheet, ym=ym)

    detail_status = "excel_parsed"
    detail_result: dict[str, Any] = {
        "projects": [],
        "units": [],
        "sheet_district_totals": {},
        "warnings": [],
    }
    if detail_sheet is not None:
        detail_result = parse_detail_sheet(detail_sheet, ym=ym)
    else:
        detail_status = "missing_in_excel"

    # PDF 첨부파일이 있으면 벡터/스캔 여부를 점검하고 총괄표 합계와 교차 대조한다.
    pdf_checks: list[dict[str, Any]] = []
    for att in pkg["attachments"]:
        if att["file_role"].startswith("pdf_"):
            pdf_path = project_root / att["local_path"]
            if pdf_path.exists():
                p_info = inspect_pdf_attachment(pdf_path)
                p_info["filename"] = att["filename"]
                p_info["file_role"] = att["file_role"]
                pdf_checks.append(p_info)
                if detail_sheet is None and p_info["is_scanned_image_only"]:
                    detail_status = "image_pdf_only"

    return {
        "ym": ym,
        "package_meta": pkg,
        "excel_sha256": excel_att["sha256"],
        "excel_filename": excel_att["filename"],
        "detail_status": detail_status,
        "district_rows": district_rows,
        "project_rows": detail_result["projects"],
        "unit_rows": detail_result["units"],
        "sheet_district_totals": detail_result["sheet_district_totals"],
        "warnings": detail_result["warnings"],
        "pdf_checks": pdf_checks,
    }
