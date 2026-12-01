"""Tests for tasks/endpoint.yaml. Run from ansible/roles/talos: python3 -m unittest discover tests

The task file names the bootstrap node twice: the endpoint talosctl dials and
the node address talosctl forwards to, which must be one the node resolves.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROLES = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PLAYBOOK_BIN = os.path.join(os.path.dirname(sys.executable), "ansible-playbook")

INVENTORY = """\
talos:
  hosts:
    node-a: {ansible_host: 192.0.2.10}
"""

PLAYBOOK = """\
- hosts: localhost
  connection: local
  gather_facts: false
  vars:
    talos_bootstrap_host: node-a
  tasks:
    - ansible.builtin.import_role:
        name: talos
        tasks_from: endpoint
    - ansible.builtin.debug:
        msg: "ENDPOINT={{ talos_bootstrap_endpoint }} NODE={{ talos_bootstrap_ip }}"
"""


class BootstrapEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name, content in (("inventory.yaml", INVENTORY), ("play.yaml", PLAYBOOK)):
            with open(os.path.join(self.tmp, name), "w") as f:
                f.write(content)

    def _run(self, *extra):
        args = [PLAYBOOK_BIN, "-i", "inventory.yaml", "play.yaml"]
        for e in extra:
            args += ["-e", e]
        env = dict(os.environ, ANSIBLE_ROLES_PATH=ROLES)
        return subprocess.run(args, cwd=self.tmp, env=env, capture_output=True, text=True)

    def test_an_addressed_cluster_uses_the_host_address_for_both(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ENDPOINT=192.0.2.10 NODE=192.0.2.10", result.stdout)

    def test_a_named_cluster_dials_the_name_and_targets_its_address(self):
        result = self._run("talos_api_address=localhost")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ENDPOINT=localhost NODE=127.0.0.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
