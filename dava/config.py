import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Minimal .env loader so local runs don't need extra tooling."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

DATA_DIR = (ROOT / os.environ.get("DATA_DIR", "veri")).resolve()
DB_PATH = DATA_DIR / "dava.db"
WHATSAPP_DIR = DATA_DIR / "whatsapp"
UPLOAD_DIR = DATA_DIR / "yuklemeler"
CASE_SUMMARY_PATH = DATA_DIR / "dava_ozeti.md"

# Folders scanned for evidence documents, relative to DATA_DIR. Order matters:
# when two files are identical, the one found first is kept, so the original
# evidence (drive) wins over copies in the working backup.
DOCUMENT_ROOTS = ["rehber", "drive", "calisma_yedegi", "yazisma", "yuklemeler", "analizler"]
EVIDENCE_GUIDE_PATH = DATA_DIR / "rehber" / "Delil_Rehberi.md"
ANALYSIS_DIR = DATA_DIR / "analizler"
CORRESPONDENCE_DIR = DATA_DIR / "yazisma"     # files shared between client and lawyer
PREVIEW_DIR = DATA_DIR / "onizleme"           # browser-playable MP4 copies of videos

# WhatsApp numbers for the "notify" button, e.g. "avukat:+905321234567,abdulkadir:+491701234567"
WHATSAPP_NUMBERS = dict(
    pair.split(":", 1) for pair in os.environ.get("WHATSAPP_NUMBERS", "").replace(" ", "").split(",") if ":" in pair
)
# Address of the site, used in notification texts (falls back to https://DOMAIN)
PUBLIC_URL = os.environ.get("PUBLIC_URL") or (f"https://{os.environ['DOMAIN']}" if os.environ.get("DOMAIN") else "")
ADMIN_USERS = {u.strip() for u in os.environ.get("ADMIN_USERS", "").split(",") if u.strip()}

# OpenAI key: the SDK's standard name, or OPEN_AI_KEY as written in this project's .env
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY") or os.environ.get("OPEN_AI_KEY", "")

# Models per tier (dava/router.py). Override in .env to try others.
MODEL_FAST = os.environ.get("MODEL_FAST") or "gpt-6-luna"
MODEL_BALANCED = os.environ.get("MODEL_BALANCED") or "gpt-6.1-terra"
MODEL_DEEP = os.environ.get("MODEL_DEEP") or "gpt-6.1-sol"
EFFORT_DEEP = os.environ.get("EFFORT_DEEP") or "medium"
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"
