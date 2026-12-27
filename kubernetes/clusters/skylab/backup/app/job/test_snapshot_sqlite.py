"""Run from this directory: python3 -m unittest test_snapshot_sqlite"""
import contextlib
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import snapshot_sqlite


class SnapshotSqlite(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name, "data")
        self.staging = Path(temporary.name, "staging")
        self.root.mkdir()
        self.staging.mkdir()

    def database(self, relative, value=1, wal=False):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        live = sqlite3.connect(path)
        self.addCleanup(live.close)
        if wal:
            live.execute("PRAGMA journal_mode=WAL")
        live.execute("CREATE TABLE t (v)")
        live.execute("INSERT INTO t VALUES (?)", (value,))
        live.commit()
        return path

    def run_main(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return snapshot_sqlite.main(self.root, self.staging)

    def copied_rows(self, relative):
        copy = sqlite3.connect(self.staging / "databases" / relative)
        self.addCleanup(copy.close)
        return copy.execute("SELECT v FROM t").fetchall()

    def excludes(self):
        return (self.staging / "excludes").read_text().splitlines()

    def test_copy_holds_rows_still_in_the_wal(self):
        # The writer stays open, so the row is only in the -wal file: a plain file copy loses it.
        path = self.database("app/db.sqlite3", 42, wal=True)
        self.assertGreater(Path(f"{path}-wal").stat().st_size, 0)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.copied_rows("app/db.sqlite3"), [(42,)])

    def test_empty_root_fails(self):
        # An unmounted Volume is an empty directory; it must not become a successful backup of nothing.
        self.assertNotEqual(self.run_main(), 0)

    def test_corrupt_database_is_reported_and_the_rest_copied(self):
        self.database("good/db")
        (self.root / "bad").mkdir()
        (self.root / "bad/db").write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual((self.staging / "failed").read_text().splitlines(), ["bad/db"])
        self.assertEqual(self.copied_rows("good/db"), [(1,)])
        # Left in for restic: a damaged original is better than nothing.
        self.assertFalse([line for line in self.excludes() if "bad" in line])
        self.assertFalse((self.staging / "databases/bad/db").exists())

    def test_locked_database_does_not_stop_the_rest(self):
        # Python retries a locked source forever, so without a deadline restic never starts.
        self.database("good/db")
        holder = sqlite3.connect(self.database("locked/db"), isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        with mock.patch.object(snapshot_sqlite, "LOCKED_SECONDS", 0.2, create=True):
            self.assertEqual(self.run_main(), 0)
        self.assertEqual((self.staging / "failed").read_text().splitlines(), ["locked/db"])
        self.assertEqual(self.copied_rows("good/db"), [(1,)])

    def test_directory_removed_during_the_walk_is_skipped(self):
        # git creates and removes object directories in Forgejo's repositories all the time.
        path = self.database("app/db")
        (self.root / "gone").mkdir()
        scandir = os.scandir

        def vanish(directory):
            if Path(directory).name == "gone":
                raise FileNotFoundError(directory)
            return scandir(directory)

        with mock.patch("os.scandir", vanish):
            self.assertEqual(snapshot_sqlite.find_databases(self.root), [path])

    def test_unreadable_directory_fails(self):
        # Anything but a vanished directory is data that would be missed in silence.
        with mock.patch("os.scandir", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                snapshot_sqlite.find_databases(self.root)

    def test_success_leaves_no_failed_file(self):
        self.database("good/db")
        self.run_main()
        self.assertFalse((self.staging / "failed").exists())

    def test_special_characters_in_the_path(self):
        # `?` and `#` end a file: URI's path; the glob characters and $ are syntax in restic's exclude file.
        self.database("a b?#[1]*$HOME/db", 7)
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.copied_rows("a b?#[1]*$HOME/db"), [(7,)])
        self.assertIn(rf"{self.root}/a b\?#\[1]\*$$HOME/db", self.excludes())

    def test_excludes_the_live_database_and_its_side_files(self):
        path = self.database("app/db")
        self.run_main()
        self.assertEqual(self.excludes(), [str(path), f"{path}-wal", f"{path}-shm", f"{path}-journal"])

    def test_other_files_are_left_to_restic(self):
        path = self.database("app/db")
        (self.root / "notes.db").write_text("not a database")
        os.symlink(path, self.root / "link.db")
        self.assertEqual(snapshot_sqlite.find_databases(self.root), [path])

    def test_no_databases_is_a_success(self):
        (self.root / "notes.txt").write_text("text")
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.excludes(), [])


if __name__ == "__main__":
    unittest.main()
