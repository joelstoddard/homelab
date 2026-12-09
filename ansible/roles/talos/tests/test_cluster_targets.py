"""Tests for tasks/cluster-targets.yaml. Run from ansible/roles/talos: python3 -m unittest discover tests

Each test runs the real task file through ansible-playbook against a static
inventory with home Talos hosts and one skylab host.
"""
import json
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
    home-a: {site: homelab}
    home-b: {site: homelab}
    Skylab: {site: nuremberg}
"""

PLAYBOOK = """\
- hosts: localhost
  connection: local
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: talos
        tasks_from: cluster-targets
    - ansible.builtin.debug:
        msg: "HOSTS={{ talos_target_hosts | sort | join(',') }}"
"""


class ClusterTargetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name, content in (("inventory.yaml", INVENTORY), ("play.yaml", PLAYBOOK)):
            with open(os.path.join(self.tmp, name), "w") as f:
                f.write(content)

    def _run(self, targets, **extra):
        args = [PLAYBOOK_BIN, "-i", "inventory.yaml", "play.yaml",
                "-e", json.dumps({"talos_targets": targets, **extra})]
        env = dict(os.environ, ANSIBLE_ROLES_PATH=ROLES)
        return subprocess.run(args, cwd=self.tmp, env=env, capture_output=True, text=True)

    def test_the_home_cluster_is_the_default(self):
        result = self._run(["home-a"])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("HOSTS=home-a,home-b", result.stdout)

    def test_a_skylab_target_is_refused_by_name_for_the_home_cluster(self):
        result = self._run(["home-a", "Skylab"])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("['Skylab'] not in cluster homelab", result.stdout)

    def test_the_skylab_cluster_takes_only_skylab(self):
        result = self._run(["Skylab"], talos_targets_cluster="skylab")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("HOSTS=Skylab", result.stdout)

    def test_a_home_target_is_refused_for_the_skylab_cluster(self):
        result = self._run(["home-a"], talos_targets_cluster="skylab")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("['home-a'] not in cluster skylab", result.stdout)


if __name__ == "__main__":
    unittest.main()
