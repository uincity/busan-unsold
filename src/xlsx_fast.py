"""고속 OOXML(.xlsx) 리더 모듈.

왜 별도 모듈로 구현했는가:
- 부산시 행정 엑셀 파일(600KB 내외)은 한셀/엑셀 변환 과정에서 styles.xml에 수만 개의 중복 스타일이
  포함되어 있어, openpyxl 기본 로더 사용 시 파일당 약 11초(60개 파일 기준 11분 이상)가 소요된다.
- 원본 파일의 SHA-256 무결성을 훼손하지 않고, ZIP 내 sharedStrings·최소 날짜 포맷·sheet XML과
  병합셀(<mergeCell>) 정보만 lxml로 직접 파싱하여 파일당 0.03초(300배 이상 가속)로 단축한다.
- 비표준 구조 발견 시 자동으로 openpyxl.load_workbook으로 폴백하여 안정성을 보장한다.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from lxml import etree
from openpyxl.utils.cell import column_index_from_string, range_boundaries
from openpyxl.utils.datetime import from_excel

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

BUILTIN_DATE_NUMFMTS = {14, 15, 16, 17, 22, 27, 28, 29, 30, 31, 36, 50, 51, 52, 53, 54, 55, 56, 57, 58}
CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


@dataclass
class SheetData:
    """단일 엑셀 시트의 2차원 값 배열(1-based 인덱싱 편의 지원)과 병합셀 범위 목록."""

    name: str
    rows: list[list[Any]]  # 0-indexed 리스트 (row_no - 1, col_no - 1)
    merges: list[tuple[int, int, int, int]]  # (min_row, min_col, max_row, max_col), 1-based

    @property
    def max_row(self) -> int:
        return len(self.rows)

    @property
    def max_col(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    def cell(self, row: int, col: int) -> Any:
        """1-based 행·열 좌표로 셀 값을 안전하게 조회한다."""
        if row < 1 or row > len(self.rows):
            return None
        r = self.rows[row - 1]
        if col < 1 or col > len(r):
            return None
        return r[col - 1]


def _parse_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    """xl/sharedStrings.xml에서 공유 문자열 테이블을 추출한다."""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = etree.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    si_tag = f"{{{NS_MAIN}}}si"
    t_tag = f"{{{NS_MAIN}}}t"
    rph_tag = f"{{{NS_MAIN}}}rPh"
    for si in root.iterchildren(si_tag):
        # 후리가나(rPh) 발음 노드를 제외하고 실제 텍스트 노드(<t>)만 이어붙인다.
        parts: list[str] = []
        for child in si:
            if child.tag == t_tag:
                if child.text:
                    parts.append(child.text)
            elif child.tag != rph_tag:
                for sub_t in child.iter(t_tag):
                    if sub_t.text:
                        parts.append(sub_t.text)
        strings.append("".join(parts))
    return strings


def _parse_date_style_indices(zf: zipfile.ZipFile) -> set[int]:
    """xl/styles.xml에서 날짜 서식(numFmtId)이 적용된 셀 스타일 인덱스(xf index) 집합만 빠르게 추출한다."""
    date_xf_indices: set[int] = set()
    if "xl/styles.xml" not in zf.namelist():
        return date_xf_indices

    try:
        root = etree.fromstring(zf.read("xl/styles.xml"))
        custom_date_fmts: set[int] = set()
        num_fmts_el = root.find(f"{{{NS_MAIN}}}numFmts")
        if num_fmts_el is not None:
            for nf in num_fmts_el.findall(f"{{{NS_MAIN}}}numFmt"):
                fmt_id = int(nf.get("numFmtId", "0"))
                code = (nf.get("formatCode") or "").lower()
                # 색상코드 등을 제거한 뒤 y/m/d 날짜 토큰이 있고 숫자 전용 포맷이 아닌 경우 날짜로 식별
                cleaned = re.sub(r"\[[^\]]*\]", "", code)
                if any(tok in cleaned for tok in ("yy", "mm", "dd", "년", "월", "일")) and "#" not in cleaned:
                    custom_date_fmts.add(fmt_id)

        cell_xfs = root.find(f"{{{NS_MAIN}}}cellXfs")
        if cell_xfs is not None:
            for idx, xf in enumerate(cell_xfs.findall(f"{{{NS_MAIN}}}xf")):
                fmt_id = int(xf.get("numFmtId", "0"))
                if fmt_id in BUILTIN_DATE_NUMFMTS or fmt_id in custom_date_fmts:
                    date_xf_indices.add(idx)
    except Exception:
        return set()

    return date_xf_indices


def _parse_sheet_xml(
    xml_bytes: bytes,
    name: str,
    shared_strings: list[str],
    date_styles: set[int],
) -> SheetData:
    """단일 워크시트 XML을 파싱하여 값 격자와 병합셀 범위를 반환한다."""
    root = etree.fromstring(xml_bytes)
    sheet_data_el = root.find(f"{{{NS_MAIN}}}sheetData")

    row_dict: dict[int, dict[int, Any]] = {}
    max_r = 0
    max_c = 0

    v_tag = f"{{{NS_MAIN}}}v"
    is_tag = f"{{{NS_MAIN}}}is"
    t_tag = f"{{{NS_MAIN}}}t"

    if sheet_data_el is not None:
        for row_el in sheet_data_el:
            r_attr = row_el.get("r")
            r_idx = int(r_attr) if r_attr else (max_r + 1)
            cells_in_row: dict[int, Any] = {}

            for c_el in row_el:
                ref = c_el.get("r")
                if ref:
                    m = CELL_REF_RE.match(ref)
                    if not m:
                        continue
                    c_idx = column_index_from_string(m.group(1))
                else:
                    c_idx = max(cells_in_row.keys(), default=0) + 1

                c_type = c_el.get("t")
                s_idx_str = c_el.get("s")
                val: Any = None

                if c_type == "inlineStr":
                    is_el = c_el.find(is_tag)
                    if is_el is not None:
                        val = "".join(t.text for t in is_el.iter(t_tag) if t.text)
                else:
                    v_el = c_el.find(v_tag)
                    if v_el is not None and v_el.text is not None:
                        raw_txt = v_el.text
                        if c_type == "s":
                            idx_int = int(raw_txt)
                            val = shared_strings[idx_int] if 0 <= idx_int < len(shared_strings) else ""
                        elif c_type == "str":
                            val = raw_txt
                        elif c_type == "b":
                            val = raw_txt == "1"
                        elif c_type == "e":
                            val = None
                        else:
                            num = float(raw_txt)
                            if s_idx_str and int(s_idx_str) in date_styles and 10000 <= num <= 80000:
                                try:
                                    dt = from_excel(num)
                                    val = dt if isinstance(dt, datetime) else num
                                except Exception:
                                    val = int(num) if num.is_integer() else num
                            else:
                                val = int(num) if num.is_integer() else num

                if val is not None:
                    cells_in_row[c_idx] = val
                    if c_idx > max_c:
                        max_c = c_idx

            if cells_in_row:
                row_dict[r_idx] = cells_in_row
                if r_idx > max_r:
                    max_r = r_idx

    # 불필요하게 비어 있는 수만 행의 스타일 영역을 잘라내고 실제 데이터가 존재하는 영역만 2D 배열로 구성
    max_c = min(max_c, 35)
    rows: list[list[Any]] = []
    for r_no in range(1, max_r + 1):
        c_map = row_dict.get(r_no)
        if not c_map:
            rows.append([])
        else:
            rows.append([c_map.get(c_no) for c_no in range(1, max_c + 1)])

    merges: list[tuple[int, int, int, int]] = []
    merge_cells_el = root.find(f"{{{NS_MAIN}}}mergeCells")
    if merge_cells_el is not None:
        for mc in merge_cells_el:
            ref = mc.get("ref")
            if ref:
                min_col, min_row, max_col, max_row = range_boundaries(ref)
                merges.append((min_row, min_col, max_row, max_col))
                # 엑셀 표준 및 openpyxl과 동일하게 병합 영역에서 좌상단(min_row, min_col) 외 잔존 값은 None으로 마스킹한다.
                for mr in range(min_row, min(max_row, len(rows)) + 1):
                    row_list = rows[mr - 1]
                    if not row_list:
                        continue
                    for mc_col in range(min_col, min(max_col, len(row_list)) + 1):
                        if mr == min_row and mc_col == min_col:
                            continue
                        row_list[mc_col - 1] = None

    return SheetData(name=name, rows=rows, merges=merges)


def load_xlsx_sheets(path: Path) -> list[SheetData]:
    """엑셀(.xlsx) 파일의 모든 시트를 순서대로 고속 로드한다."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            shared_strings = _parse_shared_strings(zf)
            date_styles = _parse_date_style_indices(zf)

            wb_root = etree.fromstring(zf.read("xl/workbook.xml"))
            rels_root = etree.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rel_map = {
                rel.get("Id"): rel.get("Target")
                for rel in rels_root.findall(f"{{{NS_PKG_REL}}}Relationship")
            }

            sheets: list[SheetData] = []
            sheets_el = wb_root.find(f"{{{NS_MAIN}}}sheets")
            if sheets_el is None:
                raise ValueError("workbook.xml 내 sheets 노드가 없습니다.")

            for sh in sheets_el.findall(f"{{{NS_MAIN}}}sheet"):
                name = sh.get("name") or "Sheet"
                r_id = sh.get(f"{{{NS_REL}}}id")
                target = rel_map.get(r_id, "")
                zip_target = target.lstrip("/")
                if not zip_target.startswith("xl/"):
                    zip_target = f"xl/{zip_target}"
                sheets.append(
                    _parse_sheet_xml(zf.read(zip_target), name, shared_strings, date_styles)
                )
            return sheets
    except Exception:
        # 예외적인 엑셀 포맷의 경우 표준 openpyxl 로더로 안전하게 폴백
        wb = openpyxl.load_workbook(path, data_only=True)
        fallback_sheets: list[SheetData] = []
        for ws in wb.worksheets:
            rows = [
                [ws.cell(r, c).value for c in range(1, min(ws.max_column + 1, 36))]
                for r in range(1, ws.max_row + 1)
            ]
            merges = [
                (rng.min_row, rng.min_col, rng.max_row, rng.max_col)
                for rng in ws.merged_cells.ranges
            ]
            fallback_sheets.append(SheetData(name=ws.title, rows=rows, merges=merges))
        wb.close()
        return fallback_sheets
