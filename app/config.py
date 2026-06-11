"""설정 로딩: .env + config.yaml (정적 데이터라 import 시 1회 로드. API 클라이언트는 ai.py/vectorstore.py에서 지연 초기화)"""
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
AUDIO_DIR = DATA_DIR / "audio"
FRAMES_DIR = DATA_DIR / "frames"
REPORTS_DIR = DATA_DIR / "reports"
CHROMA_DIR = DATA_DIR / "chroma"
DB_PATH = DATA_DIR / "archive.db"
STATIC_DIR = ROOT / "static"

load_dotenv(ROOT / ".env")
load_dotenv(ROOT / ".env.local", override=True)

with open(ROOT / "config.yaml", encoding="utf-8") as f:
    _cfg = yaml.safe_load(f)

MODELS = _cfg["models"]
# OPENAI_MODEL 환경변수가 있으면 config.yaml의 chat 모델보다 우선
if os.environ.get("OPENAI_MODEL"):
    MODELS["chat"] = os.environ["OPENAI_MODEL"]
PIPELINE = _cfg["pipeline"]
SEARCH = _cfg["search"]
PROHIBITED_CATEGORIES = _cfg["prohibited_categories"]


def legal_basis(category: str) -> str | None:
    """카테고리명 → 방송심의에 관한 규정 근거 조항"""
    for c in PROHIBITED_CATEGORIES:
        if c["name"] == category:
            return c.get("legal_basis")
    return None


def env(name: str) -> str | None:
    return os.environ.get(name)


def ensure_dirs() -> None:
    for d in (DATA_DIR, UPLOAD_DIR, AUDIO_DIR, FRAMES_DIR, REPORTS_DIR, CHROMA_DIR):
        d.mkdir(parents=True, exist_ok=True)
