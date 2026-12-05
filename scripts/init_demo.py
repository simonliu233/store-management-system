"""Create fresh Docker Compose secrets for an isolated local demo."""
import base64
import os
import secrets
from pathlib import Path


def private_write(path, content, *, exclusive=False):
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8", newline="\n") as target:
        target.write(content)


def main():
    Path(".local/demo").mkdir(parents=True, exist_ok=True, mode=0o700)
    path = Path(".env")
    if path.exists():
        print(".env already exists.")
        return
    key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    values = [
        "FT_DB_OWNER_PASSWORD=" + secrets.token_urlsafe(32),
        "FT_DB_RUNTIME_PASSWORD=" + secrets.token_urlsafe(32),
        "FT_TEMPLATE_KEYS='{\"v1\":\"" + key + "\"}'",
        "FT_ACTIVE_TEMPLATE_KEY=v1",
        "FT_LOCAL_UID=" + str(os.getuid() if hasattr(os, "getuid") else 10001),
        "FT_LOCAL_GID=" + str(os.getgid() if hasattr(os, "getgid") else 10001),
    ]
    private_write(path, "\n".join(values) + "\n", exclusive=True)
    print("Created .env and .local/demo.")


if __name__ == "__main__":
    main()
