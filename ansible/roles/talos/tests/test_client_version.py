"""Tests for tasks/client-version.yaml. Run from ansible/roles/talos: python3 -m unittest discover tests

Each test runs the real task file through ansible-playbook with a stub
talosctl that prints a fixed client version.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROLES = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PLAYBOOK_BIN = os.path.join(os.path.dirname(sys.executable), "ansible-playbook")

PLAYBOOK = """\
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: talos
        tasks_from: client-version
"""


class ClientVersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        with open(os.path.join(self.tmp, "play.yaml"), "w") as f:
            f.write(PLAYBOOK)

    def _run(self, client, nodes):
        stub = os.path.join(self.tmp, "talosctl")
        with open(stub, "w") as f:
            f.write(f"#!/bin/sh\nprintf 'Client:\\nTalos {client}\\n'\n")
        os.chmod(stub, stat.S_IRWXU)
        args = [PLAYBOOK_BIN, "-i", "localhost,", "play.yaml",
                "-e", json.dumps({"talosctl_bin": stub, "talos_version": nodes})]
        env = dict(os.environ, ANSIBLE_ROLES_PATH=ROLES)
        return subprocess.run(args, cwd=self.tmp, env=env, capture_output=True, text=True)

    def test_a_client_on_the_nodes_minor_passes(self):
        result = self._run("v1.13.10", "v1.13.13")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_a_client_a_minor_ahead_fails(self):
        result = self._run("v1.14.0", "v1.13.13")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("talosctl is v1.14.0; the nodes run v1.13.13", result.stdout)


if __name__ == "__main__":
    unittest.main()
