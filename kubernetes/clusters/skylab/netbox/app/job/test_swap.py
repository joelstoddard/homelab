import contextlib
import unittest

import swap


class Postgres:
    """Keeps the database names; fails the statement it is told to; undoes a failed transaction."""

    def __init__(self, names, fail=None):
        self.names, self.fail, self.closed = set(names), fail, set()

    def execute(self, sql, params=()):
        if self.fail and self.fail in sql:
            raise RuntimeError("rename failed")
        words = sql.split()
        if "RENAME" in words:
            # A database keeps its connection setting through a rename.
            for group in (self.names, self.closed & {words[2]} and self.closed):
                if group:
                    group.remove(words[2])
                    group.add(words[5])
        elif "ALLOW_CONNECTIONS" in words:
            (self.closed.discard if words[4] == "true" else self.closed.add)(words[2])
        elif words[0] == "DROP":
            self.names.remove(words[2])
        return [(name,) for name in self.names]

    @contextlib.contextmanager
    def transaction(self):
        before = set(self.names), set(self.closed)
        try:
            yield
        except BaseException:
            self.names, self.closed = before
            raise


class SwapTest(unittest.TestCase):
    def test_the_replaced_database_stays_closed_to_connections(self):
        postgres = Postgres({"netbox", "netbox_next", "netbox_previous"})
        swap.swap(postgres)
        self.assertEqual(postgres.names, {"netbox", "netbox_previous"})
        self.assertEqual(postgres.closed, {"netbox_previous"})

    def test_first_swap(self):
        postgres = Postgres({"netbox", "netbox_next"})
        swap.swap(postgres)
        self.assertEqual(postgres.names, {"netbox", "netbox_previous"})

    def test_a_failure_between_the_renames_keeps_the_live_name(self):
        postgres = Postgres({"netbox", "netbox_next"}, fail="netbox_next RENAME")
        with self.assertRaises(RuntimeError):
            swap.swap(postgres)
        self.assertEqual(postgres.names, {"netbox", "netbox_next"})
        self.assertEqual(postgres.closed, set())

    def test_nothing_to_swap_in_leaves_everything(self):
        postgres = Postgres({"netbox", "netbox_previous"})
        with self.assertRaises(RuntimeError):
            swap.swap(postgres)
        self.assertEqual(postgres.names, {"netbox", "netbox_previous"})

    def test_a_failed_rename_reopens_the_live_database(self):
        postgres = Postgres({"netbox", "netbox_next"}, fail="netbox RENAME")
        with self.assertRaises(RuntimeError):
            swap.swap(postgres)
        self.assertEqual(postgres.closed, set())


class RoleTest(unittest.TestCase):
    def test_a_primary_is_never_connected_to(self):
        def connect(*args, **kwargs):
            self.fail("connected")
        swap.main({"NETBOX_ROLE": "primary"}, connect=connect, flush=connect)

    def test_an_unknown_role_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "NETBOX_ROLE"):
            swap.main({}, connect=None, flush=None)


if __name__ == "__main__":
    unittest.main()
