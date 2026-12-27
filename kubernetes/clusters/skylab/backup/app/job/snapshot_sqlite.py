"""Copy every SQLite database under a directory with SQLite's online backup.

Restic then takes the copies in place of the live files, which can be torn
mid-write: docs/design/backups.md, "Skylab".
"""
import os
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote

MAGIC = b"SQLite format 3\x00"
SIDE_FILES = ("", "-wal", "-shm", "-journal")
# Glob syntax in a restic exclude file, which also expands $VARIABLES.
ESCAPES = str.maketrans({"\\": r"\\", "*": r"\*", "?": r"\?", "[": r"\[", "$": "$$"})
# How long one database may stay locked before the job moves on without it.
LOCKED_SECONDS = 300


def skip_vanished(error):
    # git removes directories in Forgejo's repositories while the walk runs.
    if not isinstance(error, FileNotFoundError):
        raise error


def is_database(path):
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as file:
            return file.read(len(MAGIC)) == MAGIC
    except FileNotFoundError:  # an app removed it after the listing
        return False


def find_databases(root: Path) -> list[Path]:
    paths = (Path(directory, name) for directory, _, names in os.walk(root, onerror=skip_vanished) for name in names)
    return sorted(path for path in paths if is_database(path))


def copy_database(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCKED_SECONDS

    def give_up(status, remaining, total):
        # backup() retries a locked source forever, whatever the connection's timeout.
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > deadline:
            raise sqlite3.OperationalError(f"still locked after {LOCKED_SECONDS} s")

    # mode=rw: a read-only open fails on a WAL database whose -shm file is absent.
    live = sqlite3.connect(f"file:{quote(str(source))}?mode=rw", uri=True, timeout=1)
    copy = sqlite3.connect(target)
    try:
        live.backup(copy, progress=give_up)
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(result)
    except sqlite3.Error:
        target.unlink(missing_ok=True)
        raise
    finally:
        copy.close()
        live.close()


def exclude_lines(databases: list[Path]) -> list[str]:
    return [f"{path}{suffix}".translate(ESCAPES) for path in databases for suffix in SIDE_FILES]


def write_lines(path, lines):
    path.write_text("".join(f"{line}\n" for line in lines))


def main(root: Path, staging: Path) -> int:
    if not any(root.iterdir()):
        print(f"{root} is empty: is the Volume mounted?", file=sys.stderr)
        return 1
    copied, failed = [], []
    for path in find_databases(root):
        relative = path.relative_to(root)
        try:
            copy_database(path, staging / "databases" / relative)
        except sqlite3.Error as error:
            print(f"failed: {relative}: {error}", file=sys.stderr)
            failed.append(relative)
        else:
            print(f"copied: {relative}")
            copied.append(path)
    (staging / "databases").mkdir(exist_ok=True)
    write_lines(staging / "excludes", exclude_lines(copied))
    if failed:
        # The job still backs up the rest, then fails on this file.
        write_lines(staging / "failed", failed)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
