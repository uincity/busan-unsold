"""프로젝트 공통 경로, 16개 구·군 표준 목록 및 상수 설정 모듈.

왜 분리했는가:
- 원본·수동입력·가공DB·보고서 경로를 한 곳에서 관리하여 재실행 시 경로 혼선을 막고,
  테스트 환경에서도 임시 디렉터리로 손쉽게 치환할 수 있도록 하기 위함이다.
"""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

REFERENCE_DIR = PROJECT_ROOT / "reference"
DATA_DIR = PROJECT_ROOT / "data"
RAW_BUSAN_DIR = DATA_DIR / "raw" / "busan_city"
RAW_APPLYHOME_DIR = DATA_DIR / "raw" / "applyhome"
RAW_MOLIT_RT_DIR = DATA_DIR / "raw" / "molit_rt"
RAW_GEO_DIR = DATA_DIR / "raw" / "geo"
RAW_KOSIS_DIR = DATA_DIR / "raw" / "kosis"
RAW_COUNCIL_DIR = DATA_DIR / "raw" / "council"
RAW_RONE_DIR = DATA_DIR / "raw" / "rone"
MANUAL_DIR = DATA_DIR / "manual"
PROCESSED_DIR = DATA_DIR / "processed"
REPORTS_DIR = PROJECT_ROOT / "reports"

DUCKDB_PATH = PROCESSED_DIR / "busan_unsold.duckdb"
MANIFEST_PATH = RAW_BUSAN_DIR / "manifest.json"

BUSAN_BOARD_URL = "https://www.busan.go.kr/depart/absalesinfo"
BUSAN_BASE_URL = "https://www.busan.go.kr"

# 부산광역시 16개 기초지자체 공식 표준 순서
# 총괄표의 '강서구(경자청)'은 행정구역상 강서구에 속하므로 강서구로 통합 집계하되 별도 컬럼으로 추적한다.
BUSAN_DISTRICTS: tuple[str, ...] = (
    "중구",
    "서구",
    "동구",
    "영도구",
    "부산진구",
    "동래구",
    "남구",
    "북구",
    "해운대구",
    "사하구",
    "금정구",
    "강서구",
    "연제구",
    "수영구",
    "사상구",
    "기장군",
)

CITY_TOTAL_NAME = "부산광역시"


def ensure_directories() -> None:
    """파이프라인 실행 전 필수 디렉터리가 없으면 자동 생성한다."""
    for directory in (
        RAW_BUSAN_DIR,
        RAW_APPLYHOME_DIR,
        RAW_MOLIT_RT_DIR,
        RAW_GEO_DIR,
        RAW_KOSIS_DIR,
        RAW_COUNCIL_DIR,
        RAW_RONE_DIR,
        MANUAL_DIR,
        PROCESSED_DIR,
        REPORTS_DIR,
    ):
        directory.mkdir(parents=True, exist_ok=True)
