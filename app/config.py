import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _database_url() -> str:
    url = _env("DATABASE_URL", f"sqlite:///{(ROOT / 'twiggy.db').as_posix()}")
    # Neon / Render hand out postgres:// URLs; SQLAlchemy needs the psycopg3 driver name.
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _database_url()
DATA_DIR = Path(_env("TWIGGY_DATA_DIR", str(ROOT / "data")))
PORT = int(_env("PORT", "8000"))
PUBLIC_BASE_URL = _env("PUBLIC_BASE_URL", f"http://127.0.0.1:{PORT}").rstrip("/")
INTERNAL_MCP_URL = _env("INTERNAL_MCP_URL", f"http://127.0.0.1:{PORT}/mcp")

# Business rules
HIGH_VALUE_LIMIT = int(_env("HIGH_VALUE_LIMIT", "2000"))
PREVIEW_TTL_SECONDS = int(_env("PREVIEW_TTL_SECONDS", "300"))
MAX_ITEM_QUANTITY = int(_env("MAX_ITEM_QUANTITY", "20"))
DEFAULT_BUDGET = int(_env("DEFAULT_BUDGET", "500"))
ENFORCE_DELIVERY_CITY = _env("ENFORCE_DELIVERY_CITY", "true").lower() == "true"
ENFORCE_OPEN_HOURS = _env("ENFORCE_OPEN_HOURS", "false").lower() == "true"
EVAL_TOKEN_ENABLED = _env("EVAL_TOKEN_ENABLED", "true").lower() == "true"

# Order simulator: how many real seconds one simulated minute takes.
SIM_SECONDS_PER_MINUTE = float(_env("SIM_SECONDS_PER_MINUTE", "2"))
SIM_TICK_SECONDS = float(_env("SIM_TICK_SECONDS", "2"))

# Genie / LLM (any OpenAI-compatible endpoint; Groq by default)
LLM_BASE_URL = _env("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_API_KEY = _env("GROQ_API_KEY", _env("LLM_API_KEY", ""))
LLM_MODEL = _env("GENIE_MODEL", "openai/gpt-oss-120b")
# USD per 1M tokens, used by the eval cost report.
LLM_PRICE_INPUT = float(_env("LLM_PRICE_INPUT_PER_M", "0.15"))
LLM_PRICE_OUTPUT = float(_env("LLM_PRICE_OUTPUT_PER_M", "0.60"))
GENIE_MAX_STEPS = int(_env("GENIE_MAX_STEPS", "8"))
GENIE_REASONING_EFFORT = _env("GENIE_REASONING_EFFORT", "low")

TOKEN_TTL_DAYS = int(_env("TOKEN_TTL_DAYS", "30"))
