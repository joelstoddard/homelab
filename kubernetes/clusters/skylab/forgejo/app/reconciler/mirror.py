"""Gives every GitHub repository the account owns a pull mirror in Forgejo, with pruning off.

Runs as the forgejo-mirror CronJob. Forgejo's own repository list is the only state.
Why and how: docs/design/skylab-forgejo.md, "The reconciler".
"""
import base64
import functools
import http.client
import json
import os
import socket
import ssl
import sys
import urllib.parse

GITHUB = "https://api.github.com"
TIMEOUT = 600


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(f"{status} {message}")
        self.status = status


def request(base, authorization, method, path, body=None, dial=None):
    """One JSON call to base + path. dial names the host to connect to when it is not the URL's."""
    url = urllib.parse.urlsplit(base + path)
    if url.scheme == "https":
        conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=TIMEOUT)
    else:
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=TIMEOUT)
    try:
        if dial:
            # The certificate is still checked against the URL's name.
            conn.sock = socket.create_connection((dial, conn.port), TIMEOUT)
            if url.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=url.hostname)
        conn.request(method, url.path + (f"?{url.query}" if url.query else ""),
                     json.dumps(body) if body is not None else None,
                     {"Authorization": authorization, "Content-Type": "application/json",
                      "Accept": "application/json", "User-Agent": "forgejo-mirror"})
        response = conn.getresponse()
        text = response.read().decode()
    finally:
        conn.close()
    if response.status >= 400:
        raise ApiError(response.status, text[:300])
    return json.loads(text) if text else None


def github_repos(call):
    """Every repository the token's account owns, forks included and no organisation's."""
    repos, page = [], 1
    while True:
        batch = call("GET", f"/user/repos?affiliation=owner&visibility=all&per_page=100&page={page}")
        repos += batch
        if len(batch) < 100:
            return repos
        page += 1


def forgejo_repos(call):
    repos, page = [], 1
    while True:
        batch = call("GET", f"/user/repos?limit=50&page={page}")
        if not batch:
            return repos
        repos += batch
        page += 1


def reconcile(repos, call, owner, token):
    """Mirrors each GitHub repository Forgejo lacks and turns pruning off on every mirror.

    Returns one line per failed call, so one bad repository does not stop the rest.
    """
    failed = []

    def attempt(name, what, method, path, body=None, ignore=None):
        """The call's error status (0 with no HTTP answer), or None when it worked."""
        try:
            call(method, path, body)
        except (ApiError, OSError, http.client.HTTPException) as e:
            status = getattr(e, "status", 0)
            if status != ignore:
                failed.append(f"{name}: {what}: {e}".replace(token, "<token>"))
            return status
        return None

    existing = {r["name"].lower(): r for r in forgejo_repos(call)}
    for repo in repos:
        name = repo["name"]
        have = existing.get(name.lower())
        if have is None:
            status = attempt(name, "migrate", "POST", "/repos/migrate", {
                "clone_addr": repo["clone_url"], "service": "github", "auth_token": token,
                "mirror": True, "private": True, "repo_name": name, "repo_owner": owner})
            if status is not None:
                # Forgejo keeps an empty repository after a failed migration, which the next run
                # would take for a mirror. A 409 is a repository that was already there.
                if status != 409:
                    attempt(name, "remove stub", "DELETE", f"/repos/{owner}/{name}", ignore=404)
                continue
        elif not have["mirror"]:
            continue
        attempt(name, "prune off", "PATCH", f"/repos/{owner}/{name}", {"enable_prune": False})
    return failed


def main():
    token = os.environ["GITHUB_TOKEN"]
    owner = os.environ["FORGEJO_USERNAME"]
    basic = base64.b64encode(f"{owner}:{os.environ['FORGEJO_PASSWORD']}".encode()).decode()
    forgejo = functools.partial(request, os.environ["FORGEJO_URL"] + "/api/v1", f"Basic {basic}",
                                dial=os.environ.get("FORGEJO_DIAL"))
    repos = github_repos(functools.partial(request, GITHUB, f"Bearer {token}"))
    failed = reconcile(repos, forgejo, owner, token)
    for line in failed:
        print(line, file=sys.stderr)
    print(f"{len(repos)} GitHub repositories, {len(failed)} failed calls")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
