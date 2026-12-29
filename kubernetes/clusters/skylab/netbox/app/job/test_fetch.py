import http.server
import json
import os
import tempfile
import threading
import unittest

import fetch

DUMP = b"PGDMP" + bytes(range(256)) * 40
KEY = "nblc_test.sentinel-key"


class CloudStandIn(http.server.BaseHTTPRequestHandler):
    """The Backups API's documented shapes, one list item per page."""

    def log_message(self, *args):
        pass

    def reply(self, status, body, length=None):
        self.send_response(status)
        self.send_header("Content-Length", str(length or len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        state = self.server.state
        path, _, query = self.path.partition("?")
        if self.blocked():
            return
        state["seen"].append(("GET", path, self.headers.get("Authorization")))
        if path == "/file":
            return self.reply(200, state["dump"], state["length"])
        if state["fail"]:
            return self.reply(500, b"{}")
        items = state[path.rstrip("/").rsplit("/", 1)[1]]
        page = int(dict(p.split("=") for p in query.split("&") if p).get("page", 1))
        body = {"data": items[page - 1:page],
                "metadata": {"pagination": {"total_pages": max(len(items), 1)}}}
        self.reply(200, json.dumps(body).encode())

    def blocked(self):
        # Cloudflare, in front of the real API, refuses Python's default client name.
        if self.headers["User-Agent"].startswith("Python-urllib"):
            self.reply(403, b"error code: 1010")
            return True
        return False

    def do_POST(self):
        if self.blocked():
            return
        state = self.server.state
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        kind = self.path.rstrip("/").rsplit("/", 1)[1]
        state["seen"].append(("POST", kind, body))
        if kind == "backup-requests":
            state[kind].append({"id": "req", "started": "2026-01-02T00:00:01Z",
                                "completed": state["completed"]})
            return self.reply(201, b'{"id": "req"}')
        state[kind].append({"id": "ret", "completed": "2026-01-02T00:02:00Z",
                            "presigned_url": f"{state['base']}/file?signature=sentinel-url"})
        self.reply(201, b'{"id": "ret"}')


def backup(id, trigger="req", version="4.7.7"):
    return {"id": id, "trigger_id": trigger, "obj_version": version, "created": "2026-01-02T00:00:30Z"}


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CloudStandIn)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.state = self.server.state = {
            "seen": [], "fail": False, "dump": DUMP, "length": None, "base": self.base,
            "completed": "2026-01-02T00:01:00Z",
            "backups": [backup("new")], "backup-requests": [], "backup-retrieved": []}
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.dest = os.path.join(self.dir.name, "next.dump")
        self.now = 0

    def sleep(self, seconds):
        self.now += seconds

    def fetch(self, image="4.7.8"):
        cloud = fetch.Cloud(self.base, "org", KEY)
        fetch.fetch(cloud, "nb-1", image, self.dest, clock=lambda: self.now, sleep=self.sleep)

    def posts(self):
        return [(path, body) for method, path, body in self.state["seen"] if method == "POST"]

    def test_downloads_the_backup_it_requested(self):
        self.fetch()
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), DUMP)
        self.assertEqual(self.posts(), [
            ("backup-requests", {"obj_id": "nb-1", "obj_type": "netbox"}),
            ("backup-retrieved", {"backup_id": "new"})])

    def test_takes_no_backup_that_something_else_triggered(self):
        self.state["backups"] = [backup("scheduled", trigger=""), backup("other", trigger="req-2"), backup("new")]
        self.fetch()
        self.assertEqual(self.posts()[1][1], {"backup_id": "new"})

    def test_a_newer_cloud_fails_before_the_retrieval(self):
        self.state["backups"] = [backup("new", version="4.8.0")]
        with self.assertRaisesRegex(fetch.FetchError, "4.8.0.*4.7.8"):
            self.fetch()
        self.assertEqual(len(self.posts()), 1)

    def test_versions_compare_as_numbers(self):
        self.state["backups"] = [backup("new", version="4.7.9")]
        self.fetch(image="4.7.10")
        self.assertTrue(os.path.exists(self.dest))

    def test_a_download_cut_short_leaves_no_dump(self):
        self.state["length"] = len(DUMP) + 1
        with self.assertRaisesRegex(fetch.FetchError, "cut short"):
            self.fetch()
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_a_file_that_is_no_dump_is_refused(self):
        self.state["dump"] = b"<html>expired</html>"
        with self.assertRaisesRegex(fetch.FetchError, "not a PostgreSQL dump"):
            self.fetch()
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_a_backup_that_never_completes_times_out(self):
        self.state["completed"] = None
        with self.assertRaisesRegex(fetch.FetchError, "not complete"):
            self.fetch()
        self.assertGreaterEqual(self.now, fetch.DEADLINE)

    def test_a_server_error_fails(self):
        self.state["fail"] = True
        with self.assertRaisesRegex(fetch.FetchError, "HTTP 500 .* backup-requests"):
            self.fetch()

    def test_the_presigned_url_gets_no_key(self):
        self.fetch()
        sent = {path: auth for method, path, auth in self.state["seen"] if method == "GET"}
        self.assertIsNone(sent["/file"])
        self.assertEqual(sent["/v2/organization/org/backups/"], f"Bearer {KEY}")

    def test_errors_name_neither_the_key_nor_the_presigned_url(self):
        self.state["dump"] = b"no dump"
        with self.assertRaises(fetch.FetchError) as caught:
            self.fetch()
        self.assertNotIn("sentinel", str(caught.exception))

    def test_a_primary_makes_no_request(self):
        fetch.main({"NETBOX_ROLE": "primary"})
        self.assertEqual(self.state["seen"], [])

    def test_an_unknown_role_is_refused(self):
        with self.assertRaisesRegex(fetch.FetchError, "NETBOX_ROLE"):
            fetch.main({"NETBOX_ROLE": "Primary"})


if __name__ == "__main__":
    unittest.main()
