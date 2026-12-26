"""All settings in one place. Values come from environment variables or a .env file."""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
IST = ZoneInfo("Asia/Kolkata")



def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return

    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()

        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")

            if value and not os.environ.get(key):
                os.environ[key] = value


_load_dotenv()


def get(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


DATABASE_URL = get("DATABASE_URL", f"sqlite:///{ROOT / 'spotwise.db'}")
LLM_API_KEY = get("LLM_API_KEY") or get("OPENAI_API_KEY")
_GROQ = LLM_API_KEY.startswith("gsk_")  # a Groq key needs no other setting
LLM_BASE_URL = get("LLM_BASE_URL") or ("https://api.groq.com/openai/v1" if _GROQ else None)
LLM_MODEL = get("LLM_MODEL") or ("openai/gpt-oss-120b" if _GROQ else "gpt-4o-mini")
TAVILY_API_KEY = get("TAVILY_API_KEY")
USE_GEOCODER = get("USE_GEOCODER", "1") == "1"
DEMO_MODE = get("DEMO_MODE", "1") == "1"
ADMIN_PIN = get("ADMIN_PIN") or ("2468" if DEMO_MODE else "")
OWNER_TIMEOUT_MIN = int(get("OWNER_TIMEOUT_MIN", "15"))
MAX_DAYS_AHEAD = 30
MAX_HOURS = 72


def now() -> datetime:
    """Current Gurugram time, without tzinfo. Every time in the app is IST. Tests patch this."""
    return datetime.now(IST).replace(tzinfo=None, second=0, microsecond=0)
