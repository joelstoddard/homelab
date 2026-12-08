"""Tests for mirror.py. Run: python3 -m unittest discover -s <this directory>

The reconciler gives every owned GitHub repository a pull mirror in Forgejo; why:
docs/design/skylab-forgejo.md, "The reconciler".
"""
import http.server
import json
import threading
import unittest

import mirror

TOKEN = "github_pat_example"


def github(name, owner="octocat"):
    return {"name": name, "clone_url": f"https://github.com/{owner}/{name}.git", "owner": {"login": owner}}


class Forgejo:
    """A fake of mirror.request bound to Forgejo: records every call and serves `repos` in pages."""

    def __init__(self, repos=(), fail=None, message="refused"):
        self.repos = list(repos)
        self.fail = fail or {}
        self.message = message
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if (method, path) in self.fail:
            raise mirror.ApiError(self.fail[(method, path)], self.message)
        if method == "GET":
            page = int(path.rsplit("page=", 1)[1])
            return self.repos[(page - 1) * 2:page * 2]
        return None

    def sent(self, method):
        return [(path, body) for m, path, body in self.calls if m == method]


class Reconcile(unittest.TestCase):
    def test_a_repository_with_no_mirror_becomes_a_private_pull_mirror(self):
        forgejo = Forgejo()
        failed = mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, [])
        self.assertEqual(forgejo.sent("POST"), [("/repos/migrate", {
            "clone_addr": "https://github.com/octocat/homelab.git", "service": "github",
            "auth_token": TOKEN, "mirror": True, "private": True,
            "repo_name": "homelab", "repo_owner": "mirror"})])

    def test_pruning_is_turned_off_on_a_new_mirror(self):
        # With pruning on, a branch deleted on GitHub leaves the mirror at the next sync.
        forgejo = Forgejo()
        mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(forgejo.sent("PATCH"), [("/repos/mirror/homelab", {"enable_prune": False})])

    def test_an_existing_mirror_is_not_migrated_again_and_keeps_pruning_off(self):
        # A run that died between the migrate and the PATCH left pruning on; the next run repairs it.
        forgejo = Forgejo([{"name": "homelab", "mirror": True}])
        self.assertEqual(mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN), [])
        self.assertEqual(forgejo.sent("POST"), [])
        self.assertEqual(forgejo.sent("PATCH"), [("/repos/mirror/homelab", {"enable_prune": False})])

    def test_a_repository_converted_for_failover_is_left_alone(self):
        forgejo = Forgejo([{"name": "homelab", "mirror": False}])
        self.assertEqual(mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN), [])
        self.assertEqual(forgejo.sent("POST") + forgejo.sent("PATCH"), [])

    def test_names_match_whatever_their_case(self):
        # Forgejo's names are case-insensitive: migrating "Homelab" over "homelab" is a 409.
        forgejo = Forgejo([{"name": "homelab", "mirror": True}])
        mirror.reconcile([github("Homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(forgejo.sent("POST"), [])

    def test_every_page_of_forgejo_is_read(self):
        forgejo = Forgejo([{"name": n, "mirror": True} for n in ("a", "b", "c")])
        mirror.reconcile([github("c")], forgejo, "mirror", TOKEN)
        self.assertEqual(forgejo.sent("POST"), [])
        self.assertEqual([p for p, _ in forgejo.sent("GET")],
                         [f"/user/repos?limit=50&page={n}" for n in (1, 2, 3)])

    def test_a_repository_deleted_on_github_stays_in_forgejo(self):
        forgejo = Forgejo([{"name": "gone", "mirror": True}])
        mirror.reconcile([], forgejo, "mirror", TOKEN)
        self.assertEqual(forgejo.sent("DELETE"), [])

    def test_a_failed_migration_is_reported_and_its_stub_removed(self):
        # Forgejo keeps an empty repository after a failed migration; left there, the next run
        # would take it for a mirror and never retry.
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 500})
        failed = mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, ["homelab: migrate: 500 refused"])
        self.assertEqual(forgejo.sent("DELETE"), [("/repos/mirror/homelab", None)])
        self.assertEqual(forgejo.sent("PATCH"), [])

    def test_a_name_clash_deletes_nothing(self):
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 409})
        failed = mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, ["homelab: migrate: 409 refused"])
        self.assertEqual(forgejo.sent("DELETE"), [])

    def test_a_failed_migration_with_no_stub_is_one_failure(self):
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 500, ("DELETE", "/repos/mirror/homelab"): 404})
        self.assertEqual(mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN),
                         ["homelab: migrate: 500 refused"])

    def test_a_stub_that_cannot_be_removed_is_reported_too(self):
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 500, ("DELETE", "/repos/mirror/homelab"): 403})
        self.assertEqual(mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN),
                         ["homelab: migrate: 500 refused", "homelab: remove stub: 403 refused"])

    def test_one_failure_does_not_stop_the_rest(self):
        forgejo = Forgejo([{"name": "old", "mirror": True}], fail={("PATCH", "/repos/mirror/old"): 500})
        failed = mirror.reconcile([github("old"), github("new")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, ["old: prune off: 500 refused"])
        self.assertEqual([p for p, _ in forgejo.sent("PATCH")], ["/repos/mirror/old", "/repos/mirror/new"])

    def test_a_failed_migration_does_not_stop_the_rest(self):
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 500})
        failed = mirror.reconcile([github("a"), github("b")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, ["a: migrate: 500 refused", "b: migrate: 500 refused"])

    def test_a_converted_repository_does_not_stop_the_rest(self):
        forgejo = Forgejo([{"name": "converted", "mirror": False}])
        mirror.reconcile([github("converted"), github("new")], forgejo, "mirror", TOKEN)
        self.assertEqual([body["repo_name"] for _, body in forgejo.sent("POST")], ["new"])

    def test_a_failure_never_prints_the_token(self):
        forgejo = Forgejo(fail={("POST", "/repos/migrate"): 500},
                          message=f"clone https://oauth2:{TOKEN}@github.com failed")
        failed = mirror.reconcile([github("homelab")], forgejo, "mirror", TOKEN)
        self.assertEqual(failed, ["homelab: migrate: 500 clone https://oauth2:<token>@github.com failed"])


class GithubRepos(unittest.TestCase):
    def pages(self, *pages):
        calls, served = [], list(pages)

        def call(method, path, body=None):
            calls.append((method, path))
            return served.pop(0)
        return call, calls

    def test_only_owned_repositories_are_asked_for(self):
        # affiliation=owner leaves out every organisation's repositories.
        call, calls = self.pages([github("a")])
        self.assertEqual(mirror.github_repos(call), [github("a")])
        self.assertEqual(calls, [("GET", "/user/repos?affiliation=owner&visibility=all&per_page=100&page=1")])

    def test_a_full_page_means_another_follows(self):
        full = [github(str(n)) for n in range(100)]
        call, calls = self.pages(full, [github("last")])
        self.assertEqual(len(mirror.github_repos(call)), 101)
        self.assertEqual([p.rsplit("=", 1)[1] for _, p in calls], ["1", "2"])

    def test_a_full_last_page_ends_on_the_empty_one(self):
        full = [github(str(n)) for n in range(100)]
        call, calls = self.pages(full, [])
        self.assertEqual(len(mirror.github_repos(call)), 100)
        self.assertEqual(len(calls), 2)


class Request(unittest.TestCase):
    """mirror.request against a local HTTP server that echoes what it was sent."""

    @classmethod
    def setUpClass(cls):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.handle_any()
            do_POST = do_DELETE = do_GET

            def handle_any(self):
                length = int(self.headers.get("Content-Length", 0))
                echo = {"method": self.command, "path": self.path, "host": self.headers["Host"],
                        "auth": self.headers["Authorization"], "body": self.rfile.read(length).decode()}
                status = 204 if self.command == "DELETE" else 418 if self.path == "/teapot" else 200
                payload = b"" if status == 204 else json.dumps(echo).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        cls.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_a_request_carries_its_authorisation_and_json_body(self):
        got = mirror.request(f"http://127.0.0.1:{self.port}/api", "Bearer x", "POST", "/things", {"a": 1})
        self.assertEqual(got, {"method": "POST", "path": "/api/things", "host": f"127.0.0.1:{self.port}",
                               "auth": "Bearer x", "body": '{"a": 1}'})

    def test_dial_connects_elsewhere_under_the_url_s_name(self):
        # Forgejo's certificate names its tailnet hostname, which no cluster resolver answers.
        got = mirror.request(f"http://forgejo.example.com:{self.port}", "Bearer x", "GET", "/", dial="127.0.0.1")
        self.assertEqual(got["host"], f"forgejo.example.com:{self.port}")

    def test_an_empty_answer_is_none(self):
        self.assertIsNone(mirror.request(f"http://127.0.0.1:{self.port}", "Bearer x", "DELETE", "/thing"))

    def test_an_error_status_raises_with_the_status(self):
        with self.assertRaises(mirror.ApiError) as raised:
            mirror.request(f"http://127.0.0.1:{self.port}", "Bearer x", "GET", "/teapot")
        self.assertEqual(raised.exception.status, 418)


if __name__ == "__main__":
    unittest.main()
