"""Download a fresh NetBox Cloud backup: docs/design/netbox-mirror.md, "Nightly job".

API: https://netboxlabs.com/docs/cloud/cloud-api/api-reference-backups/
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

API = "https://api.netboxlabs.com"
DEADLINE = 1200
POLL = 10
TIMEOUT = 60
DIGESTS = {32: "md5", 64: "sha256"}


class FetchError(Exception):
    pass


def version(text):
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def open_url(what, url, data=None, headers=()):
    # Cloudflare refuses Python's default client name with error 1010.
    request = urllib.request.Request(url, data, {"User-Agent": "netbox-mirror", **dict(headers)})
    try:
        return urllib.request.urlopen(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as error:
        raise FetchError(f"HTTP {error.code} from NetBox Cloud for {what}") from None


class Cloud:
    def __init__(self, base, organisation, key):
        self.root = f"{base}/v2/organization/{organisation}"
        self.headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        with open_url(path, f"{self.root}/{path}", data, self.headers) as response:
            return json.load(response)

    def list(self, kind):
        items, page, pages = [], 1, 1
        while page <= pages:
            answer = self.call(f"{kind}/?page={page}")
            items += answer["data"]
            pages = answer["metadata"]["pagination"]["total_pages"]
            page += 1
        return items

    def create(self, kind, body):
        return self.call(f"{kind}/", body)["id"]


def download(url, checksum, dest):
    if len(checksum) not in DIGESTS:
        raise FetchError(f"unknown checksum of {len(checksum)} characters")
    digest = hashlib.new(DIGESTS[len(checksum)])
    partial = f"{dest}.tmp"
    try:
        with open_url("the dump", url) as response, open(partial, "wb") as file:
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != checksum.lower():
            raise FetchError("the dump does not match its checksum")
        os.replace(partial, dest)
    finally:
        if os.path.exists(partial):
            os.unlink(partial)


def fetch(cloud, instance, image_version, dest, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + DEADLINE

    def wait(what, find):
        while not (found := find()):
            if clock() >= deadline:
                raise FetchError(f"{what} not complete after {DEADLINE} s")
            sleep(POLL)
        return found

    def completed(kind, id):
        return next((item for item in cloud.list(kind) if item["id"] == id and item["completed"]), None)

    def newest_since(started):
        ours = [item for item in cloud.list("backups") if item["obj_id"] == instance
                and datetime.fromisoformat(item["created"]) >= datetime.fromisoformat(started)]
        return max(ours, key=lambda item: datetime.fromisoformat(item["created"]), default=None)

    request = cloud.create("backup-requests", {"obj_id": instance, "obj_type": "netbox"})
    started = wait("backup", lambda: completed("backup-requests", request))["started"]
    backup = wait("backup listing", lambda: newest_since(started))
    if version(backup["obj_version"]) > version(image_version):
        raise FetchError(f"NetBox Cloud runs {backup['obj_version']}, newer than this image's {image_version}")
    retrieval = cloud.create("backup-retrieved", {"backup_id": backup["id"]})
    ready = wait("retrieval", lambda: completed("backup-retrieved", retrieval))
    download(ready["presigned_url"], backup["checksum"], dest)
    print(f"downloaded a NetBox {backup['obj_version']} backup from {backup['created']}")


def main(env):
    role = env.get("NETBOX_ROLE")
    if role == "primary":
        print("primary: nothing to fetch")
        return
    if role != "mirror":
        raise FetchError("NETBOX_ROLE must be mirror or primary")
    with open("/opt/netbox/netbox/release.yaml") as file:
        image_version = re.search(r'^version: "?([\d.]+)', file.read(), re.M)[1]
    cloud = Cloud(API, env["CLOUD_ORGANISATION_ID"], env["CLOUD_API_KEY"])
    fetch(cloud, env["CLOUD_INSTANCE_ID"], image_version, "/dumps/next.dump")


if __name__ == "__main__":
    try:
        main(os.environ)
    except FetchError as error:
        sys.exit(str(error))
