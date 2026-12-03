from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


PACKAGE_ROOT = Path(__file__).resolve().parent
STATIC_ROOT = PACKAGE_ROOT / "static"
DEFAULT_DB_PATH = Path(os.getenv("EWA_DB_PATH", "data/elliott-wave.sqlite3"))
DEFAULT_HOST = os.getenv("EWA_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("EWA_PORT", "8000"))
DATABENTO_API_KEY = os.getenv("DATABENTO_API_KEY")
RULES_VERSION = "elliott-structure-v4.4"
FEATURE_VERSION = "fibonacci-gann-dc-dtw-scale-v6"
