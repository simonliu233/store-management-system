"""Back up a stopped SQLite installation and restore to a new directory."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile

from .windows_start import private_directory


SAME_LAYOUT = {
    "local": ("login_database.db", "analytics.db", "photos", "archives", "flow-settings.json", ".session-key"),
    "edge": ("analytics.db", "flow-settings.json", ".session-key"),
}
LEGACY_LOCAL = {
    "instance/login_database.db": "login_database.db",
    "data/local/analytics.db": "analytics.db",
    "data/photo": "photos",
    "data/achieve": "archives",
    "data/local/flow-settings.json": "flow-settings.json",
    "data/local/.session-key": ".session-key",
}


def checksum(file):
    digest = hashlib.sha256()
    with file.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_sqlite(source, output, scratch):
    with tempfile.TemporaryDirectory(dir=scratch) as directory:
        clone = Path(directory) / source.name
        shutil.copyfile(source, clone)
        for suffix in ("-wal", "-journal"):
            sidecar = source.with_name(source.name + suffix)
            if sidecar.is_file():
                shutil.copyfile(sidecar, clone.with_name(clone.name + suffix))
        with closing(sqlite3.connect(clone)) as reader, closing(sqlite3.connect(output)) as result:
            reader.backup(result)
            if result.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError(f"SQLite quick_check failed for {source}")


def stage_backup(source, stage, layout):
    mapping = LEGACY_LOCAL if layout == "legacy-local" else {name: name for name in SAME_LAYOUT[layout]}
    files = {}
    for original, target in mapping.items():
        item = source / original
        if not item.exists():
            continue
        paths = item.rglob("*") if item.is_dir() else [item]
        for file in paths:
            if file.is_symlink() or not file.resolve().is_relative_to(source):
                raise ValueError(f"Backup input must stay within the source directory: {file}")
            if not file.is_file() or file.name.endswith(("-wal", "-shm", "-journal")):
                continue
            label = Path(target) if file == item else Path(target) / file.relative_to(item)
            output = stage / label
            output.parent.mkdir(parents=True, exist_ok=True)
            if file.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
                copy_sqlite(file, output, stage)
            else:
                shutil.copyfile(file, output)
            files[label.as_posix()] = checksum(output)
    if not files:
        raise ValueError(f"No recognized {layout} data was found in {source}")
    (stage / "backup-manifest.json").write_text(json.dumps({"version": 1, "layout": layout, "sha256": files},
                                                          indent=2) + "\n", encoding="utf-8")


def stage_restore(source, stage):
    manifest = json.loads((source / "backup-manifest.json").read_text(encoding="utf-8"))
    if manifest["version"] != 1 or not manifest["sha256"]:
        raise ValueError("Unsupported or empty backup manifest.")
    for relative, expected in manifest["sha256"].items():
        file = source / relative
        output = stage / relative
        if (file.is_symlink() or not file.resolve().is_relative_to(source)
                or not output.resolve().is_relative_to(stage) or checksum(file) != expected):
            raise ValueError(f"Invalid backup entry or checksum: {relative}")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, output)


def transfer(operation, source, destination, layout=None):
    source, destination = source.resolve(strict=True), destination.resolve()
    if destination.exists() or destination.is_relative_to(source):
        raise ValueError("Choose a new destination directory outside the source.")
    private_directory(destination.parent)
    with tempfile.TemporaryDirectory(prefix=".store-restore-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "data"
        private_directory(staged)
        if operation == "backup":
            stage_backup(source, staged, layout)
        else:
            stage_restore(source, staged)
        if destination.exists():
            raise FileExistsError(destination)
        staged.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["backup", "restore"])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--layout", choices=["legacy-local", "local", "edge"])
    args = parser.parse_args()
    if (args.operation == "backup") != (args.layout is not None):
        parser.error("--layout is required for backup.")
    try:
        transfer(args.operation, args.source, args.destination, args.layout)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{args.operation}: {args.destination.resolve()}")


if __name__ == "__main__":
    main()
