"""Keep the device session-signing key in its local data folder."""
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]


def secret_key(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / ".session-key"
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    return path.read_text(encoding="ascii").strip()
