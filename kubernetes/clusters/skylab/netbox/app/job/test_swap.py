import unittest

import swap


class RenameTest(unittest.TestCase):
    def test_first_swap(self):
        self.assertEqual(swap.rename_statements({"netbox", "netbox_next"}), [
            "ALTER DATABASE netbox RENAME TO netbox_previous",
            "ALTER DATABASE netbox_next RENAME TO netbox"])

    def test_the_older_previous_goes_first(self):
        self.assertEqual(swap.rename_statements({"netbox", "netbox_next", "netbox_previous"})[0],
                         "DROP DATABASE netbox_previous WITH (FORCE)")

    def test_nothing_to_swap_in_is_an_error(self):
        with self.assertRaises(RuntimeError):
            swap.rename_statements({"netbox", "netbox_previous"})

    def test_a_swap_that_stopped_halfway_keeps_the_previous(self):
        self.assertEqual(swap.rename_statements({"netbox_next", "netbox_previous"}),
                         ["ALTER DATABASE netbox_next RENAME TO netbox"])


class Postgres:
    """Keeps the database names; fails the statement it is told to."""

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


class SwapTest(unittest.TestCase):
    def test_the_replaced_database_stays_closed_to_connections(self):
        postgres = Postgres({"netbox", "netbox_next", "netbox_previous"})
        swap.swap(postgres)
        self.assertEqual(postgres.names, {"netbox", "netbox_previous"})
        self.assertEqual(postgres.closed, {"netbox_previous"})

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
