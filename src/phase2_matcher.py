"""2단계 공간 지오코딩(역 접근성 포함) 및 청약홈 최초 분양 <-> 부산시 공개 미분양 사업장 연결 모듈.

왜 이렇게 설계했는가:
1. 1km/2km 반경 비교군 실거래 추출과 도시철도 역 접근성 계산의 신뢰도를 보장하기 위해,
   모든 단지·공고의 좌표에 정밀도 등급(coord_precision)을 부여하고 법정동 대표점(emd_centroid) 수준에
   그친 경우에는 반경 1km 시세 비교를 강행하지 않고 '위치정밀도부족_유보'로 투명하게 유보 처리하기 위함이다.
2. 청약홈 최초 분양 모집단과 부산시 공개 미분양 사업장(project_master)을 연결할 때 단지명 유사도만 쓰면
   차수(1차/2차)나 블록(에코델타 18BL vs 28BL)이 섞일 위험이 있으므로,
   (구·군 일치) + (블록번호 / 지번 본번·부번 / 정규화 단지명 토큰 / 공급세대수·공고시점) 다중 검증으로 연결하고
   공개 명단에 없는 단지의 잔여 물량은 절대 0으로 가정하지 않고 '미확인(비공개_또는_완판)'으로 남긴다.
"""
from __future__ import annotations

import json
import math
import re
import socket
from pathlib import Path
from typing import Any

import requests
import urllib3.util.connection as urllib3_conn

from src.config import BUSAN_DISTRICTS, RAW_GEO_DIR

# 단지명 비교 시 제거할 일반 접미어 및 브랜드 외 노이즈 토큰
GENERIC_NAME_STOPWORDS: tuple[str, ...] = (
    "아파트",
    "주상복합",
    "공동주택",
    "공공분양주택",
    "민간임대",
    "도시형생활주택",
    "부산",
    "에코델타시티",
    "에코델타",
    "주식회사",
)

# 영문·한글 브랜드 표기 통일 사전 (공백·하이픈 제거 후 적용)
BRAND_SYNONYMS: tuple[tuple[str, str], ...] = (
    ("skview", "sk뷰"),
    ("sk뷰", "sk뷰"),
    ("e편한세상", "이편한세상"),
    ("sclass", "s클래스"),
    ("s클래스", "s클래스"),
    ("디에르트", "디에트르"),  # 부산시 원표 오타('대방 디에르트') 보정
    ("헤모로", "해모로"),  # 부산시 원표 오타('시청역 헤모로 센티아') 보정
    ("ncity", "엔시티"),
    ("롯데캐슬", "롯데캐슬"),
    ("푸르지오", "푸르지오"),
    ("더샵", "더샵"),
    ("자이", "자이"),
)

HIGH_PRECISION_TIERS: frozenset[str] = frozenset(
    {
        "molit_marker_exact",
        "parcel_jibun_exact",
        "osm_addr_exact",
        "osm_building_name",
        "osm_road_sgg",
        "same_lot_rt_complex",
        "nearby_lot_rt_complex",
        "photon_place_or_street",
    }
)

# 지번(본번-부번) 단위 실거래 좌표 사전에 등록 가능한 검증 완료 필지·건물 등급
VERIFIED_PARCEL_TIERS: frozenset[str] = frozenset(
    {
        "molit_marker_exact",
        "parcel_jibun_exact",
        "osm_addr_exact",
    }
)

# 지번이 다른데 단지명만으로 매칭할 때 오매칭 위험이 높은 범용 시공사·연립·다차수 브랜드명
AMBIGUOUS_GENERIC_COMPLEX_NAMES: frozenset[str] = frozenset(
    {
        "한양",
        "삼익",
        "현대",
        "삼성",
        "우성",
        "벽산",
        "동원",
        "대동",
        "협성",
        "삼환",
        "동아",
        "국제",
        "자유",
        "태평양",
        "롯데",
        "대우",
        "경동",
        "반도",
        "한신",
        "진로",
        "유림",
        "일신",
        "동일",
        "삼성빌라",
        "현대빌라",
        "한양빌라",
        "삼한골든뷰",
        "경보센트리안",
        "봄여름가을겨울",
    }
)

ARCGIS_GEOCODE_URL = "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """두 위경도 좌표 사이의 대원거리(m)를 계산한다."""
    r_earth = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r_earth * math.asin(min(1.0, math.sqrt(a)))


def normalize_project_name(name: str) -> str:
    """단지명 비교를 위해 소문자 변환, 브랜드 표기 통일, 특수문자·일반명사 제거를 수행한다."""
    txt = (name or "").lower().strip()
    txt = re.sub(r"\[[^\]]*\]", " ", txt)
    for sw in GENERIC_NAME_STOPWORDS:
        txt = txt.replace(sw, " ")
    txt = re.sub(r"[^가-힣a-z0-9]", "", txt)
    for src, dst in BRAND_SYNONYMS:
        txt = txt.replace(src, dst)
    return txt


DISTINCTIVE_BRAND_TOKENS: tuple[str, ...] = (
    "자이",
    "푸르지오",
    "롯데캐슬",
    "더샵",
    "아이파크",
    "힐스테이트",
    "스위첸",
    "유보라",
    "하늘채",
    "해모로",
    "이편한세상",
    "디에트르",
    "sk뷰",
    "엘시티",
    "젠시티",
)


def _is_distinctive_redev_name(norm_nm: str) -> bool:
    """재개발·재건축 환지(구 지번 -> 준공 후 신 지번) 시 동일 법정동 내에서 이름 매칭을 허용할 고유 단지명인지 판별한다."""
    if not norm_nm or norm_nm in AMBIGUOUS_GENERIC_COMPLEX_NAMES:
        return False
    if len(norm_nm) >= 5:
        return True
    if len(norm_nm) >= 4 and any(bt in norm_nm for bt in DISTINCTIVE_BRAND_TOKENS):
        return True
    return False


def load_legal_emds_by_sgg(geo_ref: dict[str, Any] | None = None) -> dict[str, set[str]]:
    """구·군별 공식 법정동(읍·면·동·가) 집합을 로드한다."""
    emds_raw = (geo_ref or {}).get("emds") or []
    if not emds_raw:
        emd_path = RAW_GEO_DIR / "molit_busan_emd_codes.json"
        if emd_path.exists():
            emds_raw = json.loads(emd_path.read_text(encoding="utf-8")).get("emds", [])
    out: dict[str, set[str]] = {}
    for item in emds_raw:
        sgg = str(item.get("sgg") or "").strip()
        emd = str(item.get("emd") or "").strip()
        if sgg and emd:
            out.setdefault(sgg, set()).add(emd)
    return out


def normalize_to_legal_emd(
    sgg: str,
    raw_emd: str,
    legal_emds_by_sgg: dict[str, set[str]],
) -> str:
    """행정동 표기(예: 범일2동, 대연3동, 우1동), 복합 동 표기(예: '민락동 망미동'), 구 면 표기(일광면->일광읍)를 공식 법정동으로 정규화한다.

    왜 법정동 목록 대조가 필수인가:
    - 강서구 '대저1동', '대저2동'이나 중구 '남포동1가'는 실제 공식 법정동이므로 숫자를 지우면 안 되는 반면,
      청약홈 공고에 자주 등장하는 '동구 범일2동', '남구 대연3동', '강서구 명지1동'은 행정동이므로
      공식 법정동 집합(molit_busan_emd_codes.json)과 대조해 행정동일 때만 법정동('범일동', '대연동', '명지동')으로 치환해야 한다.
    """
    txt = (raw_emd or "").strip()
    if not txt:
        return ""
    valid_set = legal_emds_by_sgg.get(sgg, set())
    # 복합 표기('민락동 망미동')일 때는 상세 번지에 더 가까운 뒤쪽 토큰부터 검사한다.
    candidates = [t.strip("(),") for t in txt.split() if t.strip("(),")]
    for tok in reversed(candidates):
        if not re.search(r"(?:읍|면|동|가)$", tok):
            continue
        if tok in BUSAN_DISTRICTS or tok.endswith(("시", "구", "군")):
            continue
        if tok in valid_set:
            return tok
        stripped = re.sub(r"제?\d+(?=동$)", "", tok)
        if stripped != tok and (stripped in valid_set or not valid_set):
            return stripped
        if tok.endswith("면") and (tok[:-1] + "읍") in valid_set:
            return tok[:-1] + "읍"
    # 유효 집합에 없더라도 마지막 읍/면/동/가 토큰 반환
    for tok in reversed(candidates):
        if re.search(r"(?:읍|면|동|가)$", tok) and not tok.endswith(("시", "구", "군")):
            return re.sub(r"제?\d+(?=동$)", "", tok) if not valid_set else tok
    return candidates[-1] if candidates else txt


def extract_block_no(text: str) -> str | None:
    """택지지구(에코델타시티, 일광, 장안, 명지 등) 주소나 단지명에서 블록 번호(예: '31BL', '28BL')를 추출한다."""
    txt = (text or "").upper()
    m = re.search(r"(?:공동주택용지|공동주택|공동|블록|블럭|BL)\s*(\d{1,3})\s*(?:BL|블록|블럭)?", txt)
    if m:
        return f"{int(m.group(1))}BL"
    m2 = re.search(r"\b(\d{1,3})\s*(?:BL|블록|블럭)", txt)
    if m2:
        return f"{int(m2.group(1))}BL"
    return None


def extract_phase_no(text: str) -> str | None:
    """단지명에서 '1차', '2차', '1단지', '2단지' 등 차수/단지 구분자를 추출하여 오매칭을 방지한다."""
    m = re.search(r"(\d+)\s*(차|단지)", text or "")
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return None


def parse_korean_address_tokens(address: str) -> dict[str, str]:
    """공급위치 또는 상세주소 문자열에서 법정동(읍/면/동/리), 산 여부, 지번(본번-부번), 도로명, 블록번호를 추출한다."""
    addr = (address or "").strip()

    road_name = ""
    road_no = ""
    m_road = re.search(r"([가-힣0-9]+(?:대로|로|길)\d*(?:번길)?)\s*(\d+(?:-\d+)?)", addr)
    if m_road:
        road_name = f"{m_road.group(1)} {m_road.group(2)}"
        road_no = m_road.group(2)

    # 지번 추출: 도로명 번호나 택지 BL 번호를 먼저 제거한 뒤 '산' 여부와 본번-부번을 정확히 분리한다.
    bonbun = ""
    bubun = "0"
    is_san = "0"
    addr_no_bl = re.sub(r"\d+\s*(?:BL|블록|블럭)", " ", addr, flags=re.IGNORECASE)
    if road_name:
        addr_no_bl = addr_no_bl.replace(road_name, " ")
    m_lot = re.search(
        r"(?:(?:읍|면|동|가|리)\s*|\s+)(산\s*)?(\d{1,4})(?:-(\d{1,4}))?(?=\s*(?:번지|일원|외|\)|,|\s|$))",
        addr_no_bl,
    )
    if m_lot:
        is_san = "1" if m_lot.group(1) else "0"
        bonbun = str(int(m_lot.group(2)))
        bubun = str(int(m_lot.group(3))) if m_lot.group(3) else "0"

    # 읍/면/동/가 추출: 복합 동('민락동 망미동 777-3번지')일 때 번지 바로 앞에 위치한 동을 우선 선택한다.
    emd_matches = [
        m
        for m in re.finditer(r"(?<![가-힣0-9])([가-힣0-9]+(?:읍|면|동|가))(?=\s|\)|,|\(|$)", addr)
        if not m.group(1).endswith(("시", "구", "군")) and m.group(1) not in BUSAN_DISTRICTS
    ]
    emd = ""
    if emd_matches:
        if m_lot:
            lot_pos = addr.find(m_lot.group(2))
            before_lot = [m.group(1) for m in emd_matches if lot_pos < 0 or m.start() < lot_pos]
            emd = before_lot[-1] if before_lot else emd_matches[0].group(1)
        else:
            emd = emd_matches[-1].group(1)

    ri = ""
    m_ri = re.search(r"(?<![가-힣0-9])([가-힣0-9]+리)(?=\s|\)|,|\(|$)", addr)
    if m_ri:
        ri = m_ri.group(1)

    return {
        "emd": emd,
        "ri": ri,
        "is_san": is_san,
        "bonbun": bonbun,
        "bubun": bubun,
        "road_name": road_name,
        "road_street": m_road.group(1) if m_road else "",
        "road_building_no": road_no,
        "block_no": extract_block_no(addr) or "",
    }


def verify_coord_in_sgg_emd(
    lat: float | None,
    lon: float | None,
    sgg: str,
    emd: str,
    markers_all: list[dict[str, Any]],
    markers_by_sgg: dict[str, list[dict[str, Any]]],
    markers_by_sgg_emd: dict[tuple[str, str], list[dict[str, Any]]],
) -> bool:
    """후보 좌표가 실제 선언된 (구·군, 법정동) 공간 범위 안에 위치하는지 공식 국토부 단지 마커 분포로 교차검증한다.

    왜 이 최종 공간 게이트가 필요한가:
    - 단지명·도로명·외부 지오코더가 타 구·군이나 타 법정동의 동명 아파트(예: 동구 범일동 -> 남구 문현동 한양아파트,
      금정구 부곡동 -> 구서동 삼한골든뷰, 강서구 강동동 -> 금정구 청룡동)를 반환하더라도,
      지도 핀이나 반경 1km 가격 비교군에 오염된 좌표가 절대 유입되지 않도록 원천 차단하기 위함이다.
    """
    if lat is None or lon is None:
        return False
    if not (34.98 <= lat <= 35.42 and 128.75 <= lon <= 129.36):
        return False
    if not markers_all:
        return True

    # 1) 전체 마커 중 최근접 마커 확인: 특정 기존 아파트 마커와 사실상 동일 좌표(5m 이내)인데 구·동이 다르면 100% 오매칭
    near_mk = min(markers_all, key=lambda m: haversine_m(lat, lon, m["lat"], m["lon"]))
    d_any = haversine_m(lat, lon, near_mk["lat"], near_mk["lon"])
    if d_any < 5.0:
        if near_mk["sgg"] and near_mk["sgg"] != sgg:
            return False
        if emd and (sgg, emd) in markers_by_sgg_emd and near_mk["emd"] and near_mk["emd"] != emd:
            return False

    # 2) 동일 구·군 마커 분포 검증
    sgg_mks = markers_by_sgg.get(sgg)
    if sgg_mks:
        d_sgg = min(haversine_m(lat, lon, m["lat"], m["lon"]) for m in sgg_mks)
        if d_sgg > 5000.0:
            return False
        # 타 구·군 아파트 밀집지 한가운데(450m 이내)에 떨어졌는데 정작 본인 구·군 마커는 멀리 떨어져 있으면 차단
        if near_mk["sgg"] and near_mk["sgg"] != sgg and d_any < 450.0 and d_sgg > max(900.0, d_any * 3.5):
            return False

    # 3) 동일 법정동(읍·면·동) 마커 분포 검증
    emd_mks = markers_by_sgg_emd.get((sgg, emd)) if emd else None
    if emd_mks:
        d_emd = min(haversine_m(lat, lon, m["lat"], m["lon"]) for m in emd_mks)
        max_emd_r = 5500.0 if (sgg in ("강서구", "기장군") or emd.endswith(("읍", "면"))) else 2600.0
        if d_emd > max_emd_r:
            return False
        if near_mk["emd"] and near_mk["emd"] != emd and d_any < 350.0 and d_emd > max(1100.0, d_any * 4.5):
            return False

    return True


def _query_exact_parcel_or_road_arcgis(
    session: requests.Session,
    sgg: str,
    emd: str,
    ri: str,
    is_san: str,
    bon: str,
    bub: str,
    road_name: str,
    road_street: str,
    road_no: str,
    parcel_cache: dict[str, dict[str, Any]],
    lookup_missing: bool,
    markers_all: list[dict[str, Any]],
    markers_by_sgg: dict[str, list[dict[str, Any]]],
    markers_by_sgg_emd: dict[tuple[str, str], list[dict[str, Any]]],
) -> tuple[tuple[float, float] | None, bool]:
    """지번(본번-부번, 산 포함) 또는 도로명 건물번호를 ArcGIS 주소 후보 API로 정밀 조회하고 토큰 일치까지 검증한다.

    중요 안전장치(Guardrail):
    - 예컨대 '부곡동 267-6'을 조회했을 때 지오코더가 유사 번지인 '부곡동 26-7'(score=97.3)을 반환하는 현상을 막기 위해,
      (1) Addr_type이 PointAddress/Subaddress/Parcel이고 score >= 99.0 이어야 하며,
      (2) 반환 주소 문자열에 구·군명, 법정동(또는 리)명, '산' 여부, 그리고 정확한 독립 번지 토큰('{bon}-{bub}' 또는 단독 '{bon}')이
          정규식으로 100% 일치할 때만 채택한다.
    """
    dirty = False
    queries: list[tuple[str, str]] = []
    if emd and bon and bon != "0":
        lot_token = f"{bon}-{bub}" if (bub and bub != "0") else f"{bon}"
        san_prefix = "산 " if is_san == "1" else ""
        if ri:
            q_lot = f"부산광역시 {sgg} {emd} {ri} {san_prefix}{lot_token}".strip()
        else:
            q_lot = f"부산광역시 {sgg} {emd} {san_prefix}{lot_token}".strip()
        queries.append(("jibun", q_lot))
    if road_name and road_street and road_no:
        queries.append(("road", f"부산광역시 {sgg} {road_name}".strip()))

    for q_kind, q_str in queries:
        if q_str not in parcel_cache and lookup_missing:
            fetched: dict[str, Any] = {"matched": False}
            orig_gai = urllib3_conn.allowed_gai_family
            try:
                # Windows 듀얼스택 환경에서 IPv6 AAAA 타임아웃(40초 지연)을 방지하고 Keep-Alive 세션을 재사용하기 위함
                urllib3_conn.allowed_gai_family = lambda: socket.AF_INET
                resp = session.get(
                    ARCGIS_GEOCODE_URL,
                    params={
                        "SingleLine": q_str,
                        "countryCode": "KOR",
                        "outFields": "Addr_type,Match_addr,StAddr",
                        "maxLocations": 5,
                        "f": "json",
                    },
                    timeout=8,
                )
                if resp.status_code == 200:
                    for cand in resp.json().get("candidates", []):
                        attrs = cand.get("attributes") or {}
                        addr_type = str(attrs.get("Addr_type") or "")
                        score = float(cand.get("score") or 0.0)
                        m_addr = str(cand.get("address") or attrs.get("Match_addr") or "").strip()
                        loc = cand.get("location") or {}
                        if addr_type not in ("PointAddress", "Subaddress", "Parcel") or score < 99.0:
                            continue
                        if "부산" not in m_addr or sgg not in m_addr:
                            continue
                        if q_kind == "jibun":
                            if emd not in m_addr and (not ri or ri not in m_addr):
                                continue
                            has_san = bool(re.search(rf"(?:동|리|가|읍|면|\s)산\s*{re.escape(bon)}(?=-|\b|\s|$)", m_addr))
                            if has_san != (is_san == "1"):
                                continue
                            if bub and bub != "0":
                                lot_pat = rf"(?<![0-9-]){re.escape(bon)}-{re.escape(bub)}(?![0-9-])"
                            else:
                                lot_pat = rf"(?<![0-9-]){re.escape(bon)}(?![0-9-])"
                            if not re.search(lot_pat, m_addr):
                                continue
                        else:
                            if road_street not in m_addr:
                                continue
                            if not re.search(rf"(?<![0-9-]){re.escape(road_no)}(?![0-9-])", m_addr):
                                continue

                        c_lat = round(float(loc["y"]), 6)
                        c_lon = round(float(loc["x"]), 6)
                        fetched = {
                            "matched": True,
                            "lat": c_lat,
                            "lon": c_lon,
                            "match_addr": m_addr,
                            "addr_type": addr_type,
                            "score": score,
                        }
                        break
            except requests.RequestException:
                fetched = {"matched": False, "error": "network"}
            finally:
                urllib3_conn.allowed_gai_family = orig_gai
            if "error" not in fetched:
                parcel_cache[q_str] = fetched
                dirty = True

        cached = parcel_cache.get(q_str) or {}
        if cached.get("matched") and cached.get("lat") and cached.get("lon"):
            c_lat, c_lon = float(cached["lat"]), float(cached["lon"])
            if verify_coord_in_sgg_emd(c_lat, c_lon, sgg, emd, markers_all, markers_by_sgg, markers_by_sgg_emd):
                return (c_lat, c_lon), dirty

    return None, dirty


def find_nearest_station(
    lat: float | None,
    lon: float | None,
    stations: list[dict[str, Any]],
) -> tuple[str | None, float | None]:
    """주어진 좌표에서 가장 가까운 부산권 도시철도·광역전철 역명과 직선거리(m)를 반환한다."""
    if lat is None or lon is None or not stations:
        return None, None
    best_name = None
    best_dist = float("inf")
    for st in stations:
        d = haversine_m(lat, lon, st["lat"], st["lon"])
        if d < best_dist:
            best_dist = d
            best_name = st["station_name"]
    return best_name, round(best_dist, 1)


def build_spatial_catalog_and_geocode(
    trades: list[dict[str, Any]],
    notices: list[dict[str, Any]],
    project_masters: list[dict[str, Any]],
    geo_ref: dict[str, Any],
    *,
    lookup_missing: bool = True,
) -> tuple[dict[tuple[str, str, str, str, str], dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """실거래 단지, 청약홈 공고, 부산시 공개 미분양 사업장에 법정동·지번 검증 완료 좌표와 최근접 역 거리를 일괄 부여한다."""
    osm_geo = geo_ref["osm_geo"]
    stations = geo_ref["stations"]
    markers = geo_ref.get("markers") or []
    legal_emds_by_sgg = load_legal_emds_by_sgg(geo_ref)

    # 1) 공간 검증용 마커 인덱스 및 (구·군, 법정동) 엄격 잠금 인덱스 구성
    markers_valid: list[dict[str, Any]] = [m for m in markers if m.get("sgg") and m.get("emd")]
    markers_by_sgg: dict[str, list[dict[str, Any]]] = {}
    markers_by_sgg_emd: dict[tuple[str, str], list[dict[str, Any]]] = {}
    marker_by_lot: dict[tuple[str, str, str, str], tuple[float, float]] = {}
    # 핵심 교정: 이름 인덱스는 절대 부산 전역으로 풀지 않고 반드시 (sgg, emd, norm_nm) 단위로만 격리한다!
    marker_by_sgg_emd_name: dict[tuple[str, str, str], list[dict[str, Any]]] = {}

    for mk in markers_valid:
        m_sgg = str(mk["sgg"])
        m_emd = normalize_to_legal_emd(m_sgg, str(mk["emd"]), legal_emds_by_sgg)
        m_bon = str(mk.get("bonbun") or "0").strip()
        m_bub = str(mk.get("bubun") or "0").strip()
        markers_by_sgg.setdefault(m_sgg, []).append(mk)
        markers_by_sgg_emd.setdefault((m_sgg, m_emd), []).append(mk)
        marker_by_lot[(m_sgg, m_emd, m_bon, m_bub)] = (float(mk["lat"]), float(mk["lon"]))
        norm_nm = normalize_project_name(mk["complex_name"])
        if norm_nm:
            marker_by_sgg_emd_name.setdefault((m_sgg, m_emd, norm_nm), []).append(mk)

    osm_addr_idx: dict[str, list[tuple[float, float]]] = {}
    for a in osm_geo.get("addresses", []):
        osm_addr_idx.setdefault(a["road_addr"].replace(" ", ""), []).append((float(a["lat"]), float(a["lon"])))

    osm_apt_idx: dict[str, list[tuple[float, float, str]]] = {}
    for a in osm_geo.get("apartments", []):
        nn = normalize_project_name(a["name"])
        if nn:
            osm_apt_idx.setdefault(nn, []).append((float(a["lat"]), float(a["lon"]), str(a["name"])))

    osm_roads: dict[str, list[list[float]]] = osm_geo.get("roads", {})
    osm_places: dict[str, tuple[float, float]] = {}
    for pl in osm_geo.get("places", []):
        osm_places[pl["name"].replace(" ", "")] = (float(pl["lat"]), float(pl["lon"]))

    unique_rt: dict[tuple[str, str, str, str, str], str] = {}
    for t in trades:
        k = (t["sgg"], t["emd"], t["bonbun"], t["bubun"], t["complex_name"])
        if k not in unique_rt or (not unique_rt[k] and t["road_name"]):
            unique_rt[k] = t["road_name"]

    # 1차 패스: 국토부 GIS 정밀 마커로 구·군/법정동 중심점을 먼저 산출
    sgg_pts: dict[str, list[tuple[float, float]]] = {}
    emd_pts: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for mk in markers_valid:
        m_sgg = str(mk["sgg"])
        m_emd = normalize_to_legal_emd(m_sgg, str(mk["emd"]), legal_emds_by_sgg)
        pt_mk = (float(mk["lat"]), float(mk["lon"]))
        sgg_pts.setdefault(m_sgg, []).append(pt_mk)
        emd_pts.setdefault((m_sgg, m_emd), []).append(pt_mk)

    def _median_pt(pts: list[tuple[float, float]]) -> tuple[float, float]:
        lats = sorted(p[0] for p in pts)
        lons = sorted(p[1] for p in pts)
        return lats[len(lats) // 2], lons[len(lons) // 2]

    for (sgg, raw_emd, _, _, _), rnm in unique_rt.items():
        emd = normalize_to_legal_emd(sgg, raw_emd, legal_emds_by_sgg)
        st_token = rnm.split()[0].replace(" ", "") if rnm else ""
        if st_token and st_token in osm_roads:
            r_pts = [(p[0], p[1]) for p in osm_roads[st_token]]
            if haversine_m(r_pts[0][0], r_pts[0][1], r_pts[-1][0], r_pts[-1][1]) <= 2500:
                pt = _median_pt(r_pts)
                if not sgg_pts.get(sgg) or haversine_m(pt[0], pt[1], *_median_pt(sgg_pts[sgg])) <= 9000:
                    sgg_pts.setdefault(sgg, []).append(pt)
                    emd_pts.setdefault((sgg, emd), []).append(pt)

    sgg_centroids = {sgg: _median_pt(pts) for sgg, pts in sgg_pts.items() if pts}
    emd_centroids = {k: _median_pt(pts) for k, pts in emd_pts.items() if pts}
    for (sgg, raw_emd, _, _, _) in unique_rt:
        emd = normalize_to_legal_emd(sgg, raw_emd, legal_emds_by_sgg)
        if (sgg, emd) not in emd_centroids and emd in osm_places:
            pt = osm_places[emd]
            if sgg not in sgg_centroids or haversine_m(pt[0], pt[1], *sgg_centroids[sgg]) <= 10000:
                emd_centroids[(sgg, emd)] = pt

    def _pick_closest_to_anchor(
        candidates: list[tuple[float, float]],
        sgg: str,
        emd: str,
        max_dist_from_sgg_m: float = 10000.0,
    ) -> tuple[float, float] | None:
        if not candidates:
            return None
        anchor = emd_centroids.get((sgg, emd)) or sgg_centroids.get(sgg)
        if not anchor:
            return candidates[0]
        best = min(candidates, key=lambda p: haversine_m(p[0], p[1], anchor[0], anchor[1]))
        sgg_anc = sgg_centroids.get(sgg)
        if sgg_anc and haversine_m(best[0], best[1], sgg_anc[0], sgg_anc[1]) > max_dist_from_sgg_m:
            return None
        return best

    # 2차 패스: 실거래 고유 단지 전수 지오코딩 (지번이 명시된 실거래 단지는 절대 타 지번·타 구/동 마커를 빌려오지 않음!)
    rt_catalog: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    # 정확히 동일한 (sgg, emd, is_san, bon, bub)이고 VERIFIED_PARCEL_TIERS로 검증된 좌표만 same_lot_rt_complex 후보로 등록
    rt_by_exact_lot: dict[tuple[str, str, str, str, str], tuple[float, float, str]] = {}
    # 인접 번지 폴백(nearby_lot_rt_complex: 지도 제외 참고용) 역시 검증된 필지 좌표에서만 구성
    rt_by_sgg_emd_all_bon: dict[tuple[str, str], list[tuple[int, float, float]]] = {}

    for (sgg, raw_emd, bon, bub, cnm), rnm in unique_rt.items():
        lat: float | None = None
        lon: float | None = None
        precision = "unmatched"

        emd = normalize_to_legal_emd(sgg, raw_emd, legal_emds_by_sgg)
        is_san_rt = "1" if str(bon).startswith("산") else "0"
        clean_bon = str(bon).replace("산", "").strip().lstrip("0") or "0"
        clean_bub = str(bub).strip().lstrip("0") or "0"
        lot_key = (sgg, emd, clean_bon, clean_bub)
        r_clean = rnm.replace(" ", "")
        norm_cnm = normalize_project_name(cnm)
        st_token = rnm.split()[0].replace(" ", "") if rnm else ""
        base_st = re.sub(r"\d+(?:번|가|나|다)?길$", "", st_token)

        # (1) 국토부 GIS 단지 마커의 (구·군, 법정동, 본번, 부번) 완전 일치
        if is_san_rt == "0" and clean_bon != "0" and lot_key in marker_by_lot:
            lat, lon = marker_by_lot[lot_key]
            precision = "molit_marker_exact"
        # (2) 실거래 원본에 지번이 마스킹/누락된 경우에만 동일 (구·군, 법정동) 내 유일 단지명 마커 허용
        elif clean_bon == "0" and norm_cnm and (sgg, emd, norm_cnm) in marker_by_sgg_emd_name:
            same_emd_mks = marker_by_sgg_emd_name[(sgg, emd, norm_cnm)]
            if len({(m["bonbun"], m["bubun"]) for m in same_emd_mks}) == 1:
                lat, lon = float(same_emd_mks[0]["lat"]), float(same_emd_mks[0]["lon"])
                precision = "molit_marker_exact"

        # (3) OSM 도로명+건물번호 정확 일치 (단, 반드시 선언된 sgg/emd 공간 범위 검증 통과 시에만 채택)
        if lat is None and r_clean and r_clean in osm_addr_idx:
            valid_addr_pts = [
                pt
                for pt in osm_addr_idx[r_clean]
                if verify_coord_in_sgg_emd(pt[0], pt[1], sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd)
            ]
            picked = _pick_closest_to_anchor(valid_addr_pts, sgg, emd, max_dist_from_sgg_m=6000.0)
            if picked:
                lat, lon = picked
                precision = "osm_addr_exact"

        # (4) OSM 아파트 건물 폴리곤명 일치 (범용 2~4자 이름 제외 + 반드시 선언된 sgg/emd 공간 검증 통과 시에만 채택)
        if lat is None and norm_cnm and _is_distinctive_redev_name(norm_cnm) and norm_cnm in osm_apt_idx:
            rt_phase = extract_phase_no(cnm)
            valid_apt_pts = [
                (pt[0], pt[1])
                for pt in osm_apt_idx[norm_cnm]
                if (not rt_phase or extract_phase_no(pt[2]) in (None, rt_phase))
                and verify_coord_in_sgg_emd(pt[0], pt[1], sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd)
            ]
            picked = _pick_closest_to_anchor(valid_apt_pts, sgg, emd, max_dist_from_sgg_m=6000.0)
            if picked:
                lat, lon = picked
                precision = "osm_building_name"

        # (5) 도로 세그먼트 대표점 (PRICE_COORD_TIERS / 지도 핀에는 사용되지 않는 개략 등급)
        if lat is None and st_token and st_token in osm_roads:
            r_pts = [
                (p[0], p[1])
                for p in osm_roads[st_token]
                if verify_coord_in_sgg_emd(p[0], p[1], sgg, "", markers_valid, markers_by_sgg, markers_by_sgg_emd)
            ]
            picked = _pick_closest_to_anchor(r_pts, sgg, emd, max_dist_from_sgg_m=9000.0)
            if picked:
                lat, lon = picked
                precision = "osm_road_sgg"
        if lat is None and base_st:
            for cand_road in (base_st, base_st + "로", base_st + "대로", base_st + "길"):
                if cand_road in osm_roads:
                    r_pts = [
                        (p[0], p[1])
                        for p in osm_roads[cand_road]
                        if verify_coord_in_sgg_emd(p[0], p[1], sgg, "", markers_valid, markers_by_sgg, markers_by_sgg_emd)
                    ]
                    picked = _pick_closest_to_anchor(r_pts, sgg, emd, max_dist_from_sgg_m=9000.0)
                    if picked:
                        lat, lon = picked
                        precision = "osm_road_sgg"
                        break
        if lat is None and (sgg, emd) in emd_centroids:
            lat, lon = emd_centroids[(sgg, emd)]
            precision = "emd_centroid"

        rt_catalog[(sgg, raw_emd, bon, bub, cnm)] = {
            "sgg": sgg,
            "emd": raw_emd,
            "bonbun": bon,
            "bubun": bub,
            "complex_name": cnm,
            "road_name": rnm,
            "lat": lat,
            "lon": lon,
            "coord_precision": precision,
            "is_high_precision": precision in HIGH_PRECISION_TIERS,
        }
        if (
            lat is not None
            and lon is not None
            and precision in VERIFIED_PARCEL_TIERS
            and clean_bon != "0"
            and clean_bon.isdigit()
        ):
            exact_key = (sgg, emd, is_san_rt, clean_bon, clean_bub)
            if exact_key not in rt_by_exact_lot:
                rt_by_exact_lot[exact_key] = (lat, lon, cnm)
            if is_san_rt == "0":
                rt_by_sgg_emd_all_bon.setdefault((sgg, emd), []).append((int(clean_bon), lat, lon))

    # 지번 정밀 지오코딩 캐시 및 Photon 보조 캐시 로드
    parcel_cache_path = RAW_GEO_DIR / "parcel_jibun_cache.json"
    parcel_cache: dict[str, dict[str, Any]] = (
        json.loads(parcel_cache_path.read_text(encoding="utf-8")) if parcel_cache_path.exists() else {}
    )
    parcel_dirty = False

    photon_cache_path = RAW_GEO_DIR / "photon_geocode_cache.json"
    photon_cache: dict[str, dict[str, Any]] = (
        json.loads(photon_cache_path.read_text(encoding="utf-8")) if photon_cache_path.exists() else {}
    )
    photon_dirty = False
    geo_http_session = requests.Session()

    def _geocode_project_address(
        sgg: str,
        name: str,
        raw_addr: str,
        emd_hint: str = "",
    ) -> tuple[float | None, float | None, str, str]:
        """단일 분양공고 또는 공개 미분양 사업장 주소를 법정동·지번 검증 기반으로 정밀 지오코딩한다."""
        nonlocal parcel_dirty, photon_dirty
        toks = parse_korean_address_tokens(raw_addr)
        # 상세주소에 구체적인 동이 적혀 있으면(예: '민락동 망미동' + '망미동 777-3번지') 번지 앞 동을 우선 적용
        raw_emd = toks["emd"] or emd_hint
        emd = normalize_to_legal_emd(sgg, raw_emd, legal_emds_by_sgg)
        ri = toks["ri"]
        is_san = toks["is_san"]
        bon = toks["bonbun"]
        bub = toks["bubun"]
        r_clean = toks["road_name"].replace(" ", "")
        st_tok = toks["road_street"].replace(" ", "")
        norm_nm = normalize_project_name(name)
        proj_phase = extract_phase_no(name)
        blk = toks["block_no"] or extract_block_no(name) or ""

        def _finalize_high_tier(c_lat: float, c_lon: float, tier: str) -> tuple[float, float, str, str] | None:
            """고정밀(지도·가격비교 허용) 등급은 반드시 선언된 (구·군, 법정동) 공간 범위 검증을 통과해야만 승인한다."""
            if verify_coord_in_sgg_emd(c_lat, c_lon, sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd):
                return c_lat, c_lon, tier, emd
            return None

        # 1) 에코델타시티 등 택지지구 블록 번호(예: '28BL')가 명시된 OSM 단지 폴리곤
        if blk:
            blk_num = blk.replace("BL", "")
            for apt_item in osm_geo.get("apartments", []):
                anm = apt_item["name"].upper()
                if (f"{blk_num}BL" in anm or f"{blk_num}블록" in anm or f"{blk_num}블럭" in anm) and (
                    "에코델타" in anm or sgg == "강서구"
                ):
                    ok = _finalize_high_tier(float(apt_item["lat"]), float(apt_item["lon"]), "osm_building_name")
                    if ok:
                        return ok

        # 2) 국토부 GIS 단지 마커의 (구·군, 법정동, 본번, 부번) 완전 일치
        if is_san == "0" and emd and bon and (sgg, emd, bon, bub) in marker_by_lot:
            pt = marker_by_lot[(sgg, emd, bon, bub)]
            ok = _finalize_high_tier(pt[0], pt[1], "molit_marker_exact")
            if ok:
                return ok

        # 3) 동일 (구·군, 법정동, 산 여부, 본번, 부번) 완전 일치 검증 실거래 단지 (부번이 다르면 절대 동일 필지로 취급하지 않음!)
        if emd and bon and (sgg, emd, is_san, bon, bub) in rt_by_exact_lot:
            rt_pt = rt_by_exact_lot[(sgg, emd, is_san, bon, bub)]
            ok = _finalize_high_tier(rt_pt[0], rt_pt[1], "same_lot_rt_complex")
            if ok:
                return ok

        # 4) OSM 도로명+건물번호 완전 일치 (공간 검증 필수)
        if r_clean and r_clean in osm_addr_idx:
            for pt in osm_addr_idx[r_clean]:
                ok = _finalize_high_tier(pt[0], pt[1], "osm_addr_exact")
                if ok:
                    return ok

        # 5) 지번(본번-부번) 또는 도로명 건물번호 ArcGIS 정밀 필지 지오코딩 (토큰 100% 일치 + 공간 검증 필수)
        if (emd and bon) or (toks["road_name"] and toks["road_building_no"]):
            pt_arc, was_dirty = _query_exact_parcel_or_road_arcgis(
                session=geo_http_session,
                sgg=sgg,
                emd=emd,
                ri=ri,
                is_san=is_san,
                bon=bon,
                bub=bub,
                road_name=toks["road_name"],
                road_street=toks["road_street"],
                road_no=toks["road_building_no"],
                parcel_cache=parcel_cache,
                lookup_missing=lookup_missing,
                markers_all=markers_valid,
                markers_by_sgg=markers_by_sgg,
                markers_by_sgg_emd=markers_by_sgg_emd,
            )
            if was_dirty:
                parcel_dirty = True
            if pt_arc is not None:
                return pt_arc[0], pt_arc[1], "parcel_jibun_exact", emd

        # 6) 재개발·재건축 환지(구 지번 말소 -> 준공 후 신 지번 부여) 또는 블록형 주소 단지:
        #    반드시 동일 (구·군, 법정동) 안에서만, 고유 브랜드 단지명이 유일한 1개 마커와 일치할 때만 허용
        if norm_nm and _is_distinctive_redev_name(norm_nm) and (sgg, emd, norm_nm) in marker_by_sgg_emd_name:
            same_emd_mks = [
                m
                for m in marker_by_sgg_emd_name[(sgg, emd, norm_nm)]
                if not proj_phase or extract_phase_no(m["complex_name"]) == proj_phase
            ]
            if len({(m["bonbun"], m["bubun"]) for m in same_emd_mks}) == 1:
                ok = _finalize_high_tier(float(same_emd_mks[0]["lat"]), float(same_emd_mks[0]["lon"]), "molit_marker_exact")
                if ok:
                    return ok

        # 7) OSM 아파트 폴리곤 고유 단지명 일치 (반드시 선언된 구·군 및 법정동 공간 검증 통과 시에만 허용)
        if norm_nm and _is_distinctive_redev_name(norm_nm) and norm_nm in osm_apt_idx:
            valid_apt_pts = [
                (pt[0], pt[1])
                for pt in osm_apt_idx[norm_cnm_q]
                if (not proj_phase or extract_phase_no(pt[2]) in (None, proj_phase))
                and verify_coord_in_sgg_emd(pt[0], pt[1], sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd)
            ] if (norm_cnm_q := norm_nm) else []
            picked = _pick_closest_to_anchor(valid_apt_pts, sgg, emd, max_dist_from_sgg_m=6000.0)
            if picked:
                ok = _finalize_high_tier(picked[0], picked[1], "osm_building_name")
                if ok:
                    return ok

        # --- 이하 등급부터는 개략 위치(PRICE_COORD_TIERS 외: 지도 표시 제외 · 표 수록) ---
        if st_tok and st_tok in osm_roads:
            r_pts = [
                (p[0], p[1])
                for p in osm_roads[st_tok]
                if verify_coord_in_sgg_emd(p[0], p[1], sgg, "", markers_valid, markers_by_sgg, markers_by_sgg_emd)
            ]
            picked = _pick_closest_to_anchor(r_pts, sgg, emd, max_dist_from_sgg_m=9000.0)
            if picked:
                return picked[0], picked[1], "osm_road_sgg", emd

        # 동일 법정동 내 동일 본번의 타 부번 또는 인접 본번(80번지 이내) 실거래 단지 -> nearby_lot_rt_complex (지도 제외)
        if is_san == "0" and emd and bon and bon.isdigit() and (sgg, emd) in rt_by_sgg_emd_all_bon:
            bon_int = int(bon)
            cand_lots = rt_by_sgg_emd_all_bon[(sgg, emd)]
            nearest = min(cand_lots, key=lambda x: abs(x[0] - bon_int))
            if abs(nearest[0] - bon_int) <= 80:
                return nearest[1], nearest[2], "nearby_lot_rt_complex", emd

        if "에코델타" in raw_addr or "EDC" in raw_addr.upper() or "에코델타" in name:
            edc_pts = [
                (float(a["lat"]), float(a["lon"]))
                for a in osm_geo.get("apartments", [])
                if "에코델타" in a["name"]
            ]
            if edc_pts:
                pt = _median_pt(edc_pts)
                return pt[0], pt[1], "photon_place_or_street", emd

        q_key = f"부산광역시 {sgg} {emd} {name}".strip()
        if lookup_missing and q_key not in photon_cache:
            try:
                rp = requests.get("https://photon.komoot.io/api/", params={"q": q_key, "limit": 2}, timeout=6)
                if rp.status_code == 200:
                    feats = rp.json().get("features", [])
                    picked_ph = None
                    for f in feats:
                        lon_f, lat_f = f["geometry"]["coordinates"]
                        if verify_coord_in_sgg_emd(
                            float(lat_f), float(lon_f), sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd
                        ):
                            ptype = f["properties"].get("osm_value", "")
                            picked_ph = {
                                "lat": round(float(lat_f), 6),
                                "lon": round(float(lon_f), 6),
                                "tier": "emd_centroid" if ptype in ("quarter", "suburb", "borough") else "photon_place_or_street",
                            }
                            break
                    photon_cache[q_key] = picked_ph or {}
                    photon_dirty = True
            except requests.RequestException:
                photon_cache[q_key] = {}

        cached_ph = photon_cache.get(q_key) or {}
        if cached_ph.get("lat") and cached_ph.get("lon"):
            c_lat, c_lon = float(cached_ph["lat"]), float(cached_ph["lon"])
            if verify_coord_in_sgg_emd(c_lat, c_lon, sgg, emd, markers_valid, markers_by_sgg, markers_by_sgg_emd):
                return c_lat, c_lon, cached_ph.get("tier", "photon_place_or_street"), emd

        if emd and (sgg, emd) in emd_centroids:
            pt = emd_centroids[(sgg, emd)]
            return pt[0], pt[1], "emd_centroid", emd
        if emd and emd in osm_places:
            pt = osm_places[emd]
            if verify_coord_in_sgg_emd(pt[0], pt[1], sgg, "", markers_valid, markers_by_sgg, markers_by_sgg_emd):
                return pt[0], pt[1], "emd_centroid", emd
        if sgg in sgg_centroids:
            pt = sgg_centroids[sgg]
            return pt[0], pt[1], "sgg_centroid", emd
        return None, None, "unmatched", emd

    # 3) 청약홈 공고 지오코딩 + 역 거리 산출
    enriched_notices: list[dict[str, Any]] = []
    for n in notices:
        toks = parse_korean_address_tokens(n["supply_location"])
        lat, lon, prec, norm_emd = _geocode_project_address(
            n["sgg"],
            n["house_name"],
            n["supply_location"],
            emd_hint=toks["emd"],
        )
        st_name, st_dist = find_nearest_station(lat, lon, stations)
        enriched_notices.append(
            {
                **n,
                "emd": norm_emd or toks["emd"],
                "bonbun": toks["bonbun"],
                "bubun": toks["bubun"],
                "block_no": toks["block_no"] or extract_block_no(n["house_name"]) or "",
                "lat": lat,
                "lon": lon,
                "coord_precision": prec,
                "is_high_precision": prec in HIGH_PRECISION_TIERS,
                "nearest_station_name": st_name,
                "nearest_station_dist_m": st_dist,
            }
        )

    # 4) 부산시 공개 미분양 사업장(project_master) 지오코딩 + 역 거리 산출
    enriched_masters: list[dict[str, Any]] = []
    for pm in project_masters:
        full_addr = f"부산광역시 {pm['sgg']} {pm.get('emd') or ''} {pm.get('address_detail') or ''}".strip()
        toks = parse_korean_address_tokens(full_addr)
        lat, lon, prec, norm_emd = _geocode_project_address(
            pm["sgg"],
            pm["canonical_name"],
            full_addr,
            emd_hint=pm.get("emd") or toks["emd"],
        )
        st_name, st_dist = find_nearest_station(lat, lon, stations)
        enriched_masters.append(
            {
                **pm,
                "emd": norm_emd or pm.get("emd") or toks["emd"],
                "parsed_bonbun": toks["bonbun"],
                "parsed_bubun": toks["bubun"],
                "block_no": toks["block_no"] or extract_block_no(pm["canonical_name"]) or "",
                "lat": lat,
                "lon": lon,
                "coord_precision": prec,
                "is_high_precision": prec in HIGH_PRECISION_TIERS,
                "nearest_station_name": st_name,
                "nearest_station_dist_m": st_dist,
            }
        )

    if parcel_dirty:
        parcel_cache_path.write_text(json.dumps(parcel_cache, ensure_ascii=False, indent=2), encoding="utf-8")
    if photon_dirty:
        photon_cache_path.write_text(json.dumps(photon_cache, ensure_ascii=False, indent=2), encoding="utf-8")

    return rt_catalog, enriched_notices, enriched_masters


def _char_bigram_jaccard(a: str, b: str) -> float:
    """정규화 단지명 간 2-gram 자카드 유사도를 계산한다."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    sa = {a[i : i + 2] for i in range(max(1, len(a) - 1))}
    sb = {b[i : i + 2] for i in range(max(1, len(b) - 1))}
    inter = len(sa & sb)
    union = len(sa | sb)
    return inter / union if union else 0.0


def link_notices_and_unsold_projects(
    enriched_notices: list[dict[str, Any]],
    enriched_masters: list[dict[str, Any]],
    latest_unsold_ym: str = "2026-10",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """청약홈 최초 분양 공고 모집단과 부산시 공개 미분양 명단(project_master)을 양방향 대조·연결한다.

    중요 원칙:
    - 미분양 명단에 보이지 않는 청약홈 단지는 잔여 미분양을 절대 0으로 두지 않고 '미확인(비공개_또는_완판)'으로 표기한다.
    - 최신 미분양 기준월(2026-10) 이후에 공고된 단지(2026-11~12)는 '기준월이후분양_대사대상외'로 분리한다.
    - 반대로 부산시 공개 미분양 명단(127개) 중 청약홈과 연결되지 않은 사업장에 대해서도
      '2022년2월이전_승인분양', '소규모30세대미만_임의분양', '비아파트_또는_도시형생활주택', '기타_명칭주소불일치'로
      미연결 사유를 전수 분류하여 보고한다.
    """
    masters_by_sgg: dict[str, list[dict[str, Any]]] = {}
    for pm in enriched_masters:
        masters_by_sgg.setdefault(pm["sgg"], []).append(pm)

    notice_links: list[dict[str, Any]] = []
    matched_master_uids: set[str] = set()

    for n in enriched_notices:
        if not n["is_initial_supply"]:
            notice_links.append(
                {
                    "pblanc_no": n["pblanc_no"],
                    "sgg": n["sgg"],
                    "emd": n["emd"],
                    "house_name": n["house_name"],
                    "notice_date": n["notice_date"],
                    "notice_ym": n["notice_ym"],
                    "is_initial_supply": False,
                    "total_supply_cnt": n["total_supply_cnt"],
                    "linked_project_uid": None,
                    "linked_project_name": None,
                    "match_method": "모집단제외_비최초공급",
                    "match_score": None,
                    "unsold_disclosure_status": f"제외({n['exclude_reason']})",
                    "first_observed_unsold_ym": None,
                    "last_observed_unsold_ym": None,
                    "max_observed_unsold": None,
                    "latest_202610_unsold": None,
                }
            )
            continue

        if n["notice_ym"] > latest_unsold_ym:
            notice_links.append(
                {
                    "pblanc_no": n["pblanc_no"],
                    "sgg": n["sgg"],
                    "emd": n["emd"],
                    "house_name": n["house_name"],
                    "notice_date": n["notice_date"],
                    "notice_ym": n["notice_ym"],
                    "is_initial_supply": True,
                    "total_supply_cnt": n["total_supply_cnt"],
                    "linked_project_uid": None,
                    "linked_project_name": None,
                    "match_method": "기준월이후공고_대사대상외",
                    "match_score": None,
                    "unsold_disclosure_status": f"기준월({latest_unsold_ym})이후_신규공고",
                    "first_observed_unsold_ym": None,
                    "last_observed_unsold_ym": None,
                    "max_observed_unsold": None,
                    "latest_202610_unsold": None,
                }
            )
            continue

        n_norm = normalize_project_name(n["house_name"])
        n_phase = extract_phase_no(n["house_name"])
        n_blk = n["block_no"]
        n_bon = n["bonbun"]
        n_bub = n["bubun"]

        best_pm: dict[str, Any] | None = None
        best_score = 0.0
        best_method = ""

        for pm in masters_by_sgg.get(n["sgg"], []):
            pm_phases = {extract_phase_no(v) for v in pm["name_variants"].split(" | ") if extract_phase_no(v)}
            # 차수/단지 번호가 둘 다 명시되어 있는데 서로 다르면(예: 1차 vs 2차, 1단지 vs 2단지) 절대 연결 금지
            if n_phase and pm_phases and n_phase not in pm_phases:
                continue
            # 택지 블록 번호가 둘 다 명시되어 있는데 서로 다르면(예: 18BL vs 28BL) 절대 연결 금지
            if n_blk and pm["block_no"] and n_blk != pm["block_no"]:
                continue

            name_sims = [
                _char_bigram_jaccard(n_norm, normalize_project_name(v))
                for v in pm["name_variants"].split(" | ")
            ]
            max_sim = max(name_sims) if name_sims else 0.0
            substr_hit = any(
                (n_norm and len(n_norm) >= 4 and (n_norm in normalize_project_name(v) or normalize_project_name(v) in n_norm))
                for v in pm["name_variants"].split(" | ")
                if len(normalize_project_name(v)) >= 3
            )

            score = 0.0
            reasons: list[str] = []

            if n_blk and pm["block_no"] and n_blk == pm["block_no"]:
                score += 0.70
                reasons.append(f"블록일치({n_blk})")

            if n["emd"] and pm.get("emd") and n["emd"] == pm["emd"]:
                score += 0.12
                if n_bon and pm["parsed_bonbun"] and n_bon == pm["parsed_bonbun"]:
                    if n_bub == pm["parsed_bubun"]:
                        score += 0.58
                        reasons.append(f"지번정확일치({n['emd']} {n_bon}-{n_bub})")
                    else:
                        score += 0.35
                        reasons.append(f"본번일치({n['emd']} {n_bon})")

            if max_sim >= 0.75:
                score += 0.55
                reasons.append(f"단지명고유사({max_sim:.2f})")
            elif substr_hit or max_sim >= 0.45:
                score += 0.35
                reasons.append(f"단지명부분일치({max_sim:.2f})")

            # 공급세대수 근접성 (정비사업은 총세대수 vs 일반분양세대수 차이가 있으므로 가점만 부여)
            sup_n = n["total_supply_cnt"] or 0
            sup_pm = pm.get("total_supply") or 0
            if sup_n > 0 and sup_pm > 0:
                ratio = min(sup_n, sup_pm) / max(sup_n, sup_pm)
                if ratio >= 0.95:
                    score += 0.20
                    reasons.append("세대수일치")
                elif ratio >= 0.75:
                    score += 0.10

            if score > best_score:
                best_score = score
                best_pm = pm
                best_method = "+".join(reasons)

        if best_pm is not None and best_score >= 0.62:
            matched_master_uids.add(best_pm["project_uid"])
            is_active_202610 = best_pm["last_observed_ym"] == latest_unsold_ym
            latest_val = int(best_pm["latest_observed_unsold"]) if is_active_202610 else None
            if is_active_202610:
                disc_status = (
                    "공개미분양_202610잔여0호확인"
                    if latest_val == 0
                    else "공개미분양_202610잔여확인"
                )
            else:
                disc_status = f"과거공개후이탈({best_pm['tracking_status']})"

            notice_links.append(
                {
                    "pblanc_no": n["pblanc_no"],
                    "sgg": n["sgg"],
                    "emd": n["emd"],
                    "house_name": n["house_name"],
                    "notice_date": n["notice_date"],
                    "notice_ym": n["notice_ym"],
                    "is_initial_supply": True,
                    "total_supply_cnt": n["total_supply_cnt"],
                    "linked_project_uid": best_pm["project_uid"],
                    "linked_project_name": best_pm["canonical_name"],
                    "match_method": best_method,
                    "match_score": round(best_score, 3),
                    "unsold_disclosure_status": disc_status,
                    "first_observed_unsold_ym": best_pm["first_observed_ym"],
                    "last_observed_unsold_ym": best_pm["last_observed_ym"],
                    "max_observed_unsold": best_pm["max_unsold"],
                    "latest_202610_unsold": latest_val,
                }
            )
        else:
            notice_links.append(
                {
                    "pblanc_no": n["pblanc_no"],
                    "sgg": n["sgg"],
                    "emd": n["emd"],
                    "house_name": n["house_name"],
                    "notice_date": n["notice_date"],
                    "notice_ym": n["notice_ym"],
                    "is_initial_supply": True,
                    "total_supply_cnt": n["total_supply_cnt"],
                    "linked_project_uid": None,
                    "linked_project_name": None,
                    "match_method": "부산시공개명단_미관측",
                    "match_score": round(best_score, 3) if best_score > 0 else 0.0,
                    "unsold_disclosure_status": "미확인(비공개_또는_완판)",
                    "first_observed_unsold_ym": None,
                    "last_observed_unsold_ym": None,
                    "max_observed_unsold": None,
                    "latest_202610_unsold": None,
                }
            )

    # 역방향 감사: 부산시 공개 미분양 명단(127개) 중 청약홈(2022.03~2026.10)과 미연결된 사업장 원인 분류
    unlinked_unsold_projects: list[dict[str, Any]] = []
    for pm in enriched_masters:
        if pm["project_uid"] in matched_master_uids:
            continue
        appr = str(pm.get("approval_date") or "")
        sup = int(pm.get("total_supply") or 0)
        htype = str(pm.get("housing_type_check") or "")
        if htype == "비아파트_확인":
            reason = "비아파트_확인(도시형생활주택_연립등_청약홈APT외)"
        elif 0 < sup < 30:
            reason = f"30세대미만_임의분양({sup}세대_청약홈의무대상외)"
        elif appr and appr < "2022-02-01":
            reason = f"청약홈수집범위이전_승인분양(승인일:{appr})"
        else:
            reason = f"청약홈APT미등재(소규모도시형_후분양임의공급_또는_2022초분양,승인일:{appr or '미상'},{sup}세대)"

        unlinked_unsold_projects.append(
            {
                "project_uid": pm["project_uid"],
                "sgg": pm["sgg"],
                "emd": pm.get("emd") or "",
                "canonical_name": pm["canonical_name"],
                "address_detail": pm.get("address_detail") or "",
                "total_supply": sup,
                "approval_date": appr,
                "housing_type_check": htype,
                "first_observed_ym": pm["first_observed_ym"],
                "last_observed_ym": pm["last_observed_ym"],
                "latest_observed_unsold": pm["latest_observed_unsold"],
                "tracking_status": pm["tracking_status"],
                "unlinked_reason": reason,
            }
        )

    return notice_links, unlinked_unsold_projects
