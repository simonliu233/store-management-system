"""Paths and local-only defaults shared by all application components."""
import os
from pathlib import Path

from vision.config import PROJECT_ROOT

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("FACE_APP_DATA_DIR", str(PROJECT_ROOT / ".local" / "standalone"))).resolve()
PHOTO_DIR = Path(os.environ.get("FACE_APP_PHOTO_DIR", str(DATA_DIR / "photos"))).resolve()
LOGIN_DB = Path(os.environ.get("FACE_APP_LOGIN_DB", str(DATA_DIR / "login_database.db"))).resolve()
ANALYTICS_DB = DATA_DIR / "analytics.db"

def prepare_directories():
    for path in (DATA_DIR, PHOTO_DIR, LOGIN_DB.parent):
        path.mkdir(parents=True, exist_ok=True)

def secret_key(data_dir=None):
    """Persist a random local session key without changing the user's accounts."""
    import secrets
    root = Path(data_dir) if data_dir else DATA_DIR
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".session-key"
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text(encoding="ascii").strip()
