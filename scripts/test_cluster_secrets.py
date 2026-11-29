"""Tests for scripts/cluster-secrets. Run: python3 -m unittest discover -s scripts

The script copies NetBox addresses into the cluster-secrets Secret, which Flux cannot
read from NetBox itself; why: docs/design/netbox-source-of-truth.md.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("cluster_secrets", os.path.join(HERE, "cluster-secrets"))
_spec = importlib.util.spec_from_loader("cluster_secrets", _loader)
cs = importlib.util.module_from_spec(_spec)
_loader.exec_module(cs)


def ip(address):
    return {"address": address}


class FakeNetbox:
    """Answers the API paths the script requests from a fixed table; any other path is a test failure."""

    def __init__(self, pages):
        self.pages = pages

    def __call__(self, path):
        if path not in self.pages:
            raise AssertionError(f"unexpected NetBox request: {path}")
        return {"results": self.pages[path]}


NETBOX = FakeNetbox({
    "dcim/devices/?name=Rumba": [{"name": "Rumba", "primary_ip4": ip("192.168.1.10/24")}],
    "dcim/devices/?name=Ghost": [],
    "dcim/devices/?name=Bare": [{"name": "Bare", "primary_ip4": None}],
    "virtualization/virtual-machines/?name=pihole-01": [{"name": "pihole-01", "primary_ip4": ip("192.168.1.53/24")}],
    "ipam/ip-addresses/?tag=traefik-lb": [ip("192.168.1.100/24")],
    "ipam/ip-addresses/?tag=twice": [ip("192.168.1.101/24"), ip("192.168.1.102/24")],
    "ipam/prefixes/?tag=lan": [{"prefix": "192.168.1.0/24"}],
    "dcim/devices/?platform=talos&site=homelab&limit=1000": [
        {"name": "Kosmos", "primary_ip4": ip("192.168.1.21/24")},
    ],
    "virtualization/virtual-machines/?platform=talos&site=homelab&limit=1000": [
        {"name": "k8s-agent-01", "primary_ip4": ip("192.168.1.35/24")},
        {"name": "k8s-server-01", "primary_ip4": ip("192.168.1.31/24")},
    ],
})


class ResolveTest(unittest.TestCase):
    def test_device_gives_its_primary_address_without_the_mask(self):
        self.assertEqual(cs.resolve({"RUMBA_IP": {"device": "Rumba"}}, NETBOX), {"RUMBA_IP": "192.168.1.10"})

    def test_vm_gives_its_primary_address_without_the_mask(self):
        self.assertEqual(cs.resolve({"PIHOLE_01_IP": {"vm": "pihole-01"}}, NETBOX), {"PIHOLE_01_IP": "192.168.1.53"})

    def test_ip_tag_gives_the_one_tagged_address(self):
        self.assertEqual(cs.resolve({"TRAEFIK_LB_IP": {"ip_tag": "traefik-lb"}}, NETBOX), {"TRAEFIK_LB_IP": "192.168.1.100"})

    def test_prefix_tag_gives_the_prefix_with_its_mask(self):
        self.assertEqual(cs.resolve({"LAN_PREFIX": {"prefix_tag": "lan"}}, NETBOX), {"LAN_PREFIX": "192.168.1.0/24"})

    def test_node_ranges_lists_every_device_and_vm_as_a_sorted_slash_32(self):
        got = cs.resolve({"RANGES": {"node_ranges": {"platform": "talos", "site": "homelab"}}}, NETBOX)
        self.assertEqual(json.loads(got["RANGES"]), ["192.168.1.21/32", "192.168.1.31/32", "192.168.1.35/32"])

    def test_a_missing_object_is_an_error_that_names_the_key_and_the_object(self):
        with self.assertRaisesRegex(LookupError, "GHOST_IP.*device 'Ghost'.*0"):
            cs.resolve({"GHOST_IP": {"device": "Ghost"}}, NETBOX)

    def test_a_tag_on_two_addresses_is_an_error(self):
        with self.assertRaisesRegex(LookupError, "TWICE.*'twice'.*2"):
            cs.resolve({"TWICE": {"ip_tag": "twice"}}, NETBOX)

    def test_a_device_without_a_primary_address_is_an_error(self):
        with self.assertRaisesRegex(LookupError, "BARE_IP.*no primary IPv4"):
            cs.resolve({"BARE_IP": {"device": "Bare"}}, NETBOX)

    def test_an_unknown_source_kind_is_an_error(self):
        with self.assertRaisesRegex(LookupError, "ODD.*unknown source"):
            cs.resolve({"ODD": {"interface": "eth0"}}, NETBOX)


class DriftTest(unittest.TestCase):
    MAPPING = {"RUMBA_IP": {"device": "Rumba"}, "RANGES": {"node_ranges": {"platform": "talos", "site": "homelab"}}}

    def test_equal_values_are_no_drift(self):
        wanted = {"RUMBA_IP": "192.168.1.10", "RANGES": '["192.168.1.21/32", "192.168.1.31/32"]'}
        self.assertEqual(cs.drift(self.MAPPING, dict(wanted), wanted), [])

    def test_a_different_address_is_drift_named_by_key_only(self):
        current = {"RUMBA_IP": "192.168.1.99", "RANGES": "[]"}
        wanted = {"RUMBA_IP": "192.168.1.10", "RANGES": "[]"}
        self.assertEqual(cs.drift(self.MAPPING, current, wanted), ["RUMBA_IP"])

    def test_node_ranges_in_another_order_or_spacing_are_no_drift(self):
        # A rewrite for order alone would roll every Service that reads the list.
        current = {"RUMBA_IP": "192.168.1.10", "RANGES": '["192.168.1.31/32","192.168.1.21/32"]'}
        wanted = {"RUMBA_IP": "192.168.1.10", "RANGES": '["192.168.1.21/32", "192.168.1.31/32"]'}
        self.assertEqual(cs.drift(self.MAPPING, current, wanted), [])

    def test_a_missing_or_unparseable_current_value_is_drift(self):
        current = {"RUMBA_IP": None, "RANGES": "not json"}
        wanted = {"RUMBA_IP": "192.168.1.10", "RANGES": "[]"}
        self.assertEqual(cs.drift(self.MAPPING, current, wanted), ["RANGES", "RUMBA_IP"])


# CI installs both for the secrets-bundle test.
AGE = shutil.which("age-keygen")
SOPS = shutil.which("sops")


class SecretFileTest(unittest.TestCase):
    """The sops read and write, on a decoy Secret encrypted to a throwaway key."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        key = os.path.join(self.tmp, "age.key")
        subprocess.run([AGE, "-o", key], check=True, capture_output=True)
        public = subprocess.run([AGE, "-y", key], check=True, capture_output=True, text=True).stdout.strip()
        self.secret = os.path.join(self.tmp, "secrets.sops.yaml")
        with open(self.secret, "w") as f:
            f.write("kind: Secret\nstringData:\n  RUMBA_IP: 192.168.1.99\n  DOMAIN: example.com\n")
        subprocess.run([SOPS, "--encrypt", "--age", public, "--encrypted-regex", "^stringData$", "--in-place", self.secret],
                       cwd=self.tmp, check=True, capture_output=True)
        patch = mock.patch.dict(os.environ, {"SOPS_AGE_KEY_FILE": key})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_written_key_reads_back_and_other_keys_are_untouched(self):
        cs.write_key(self.secret, "RUMBA_IP", "192.168.1.10")
        self.assertEqual(cs.read_secret(self.secret, ["RUMBA_IP", "DOMAIN"]),
                         {"RUMBA_IP": "192.168.1.10", "DOMAIN": "example.com"})

    def test_a_key_the_secret_lacks_reads_as_none(self):
        self.assertEqual(cs.read_secret(self.secret, ["VOYAGER_IP"]), {"VOYAGER_IP": None})

    def test_the_file_stays_encrypted_after_a_write(self):
        cs.write_key(self.secret, "RUMBA_IP", "192.168.1.10")
        with open(self.secret) as f:
            self.assertNotIn("192.168.1.10", f.read())


if __name__ == "__main__":
    unittest.main()
