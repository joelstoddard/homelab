"""Tests for tasks/home-targets.yaml. Run from ansible/roles/talos: python3 -m unittest discover tests

Each test runs the real task file through ansible-playbook against a static
inventory with home Talos hosts and one skylab host.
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
        tasks_from: home-targets
    - ansible.builtin.debug:
        msg: "HOME={{ talos_home_hosts | sort | join(',') }}"
"""


class HomeTargetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name, content in (("inventory.yaml", INVENTORY), ("play.yaml", PLAYBOOK)):
            with open(os.path.join(self.tmp, name), "w") as f:
                f.write(content)

    def _run(self, targets):
        args = [PLAYBOOK_BIN, "-i", "inventory.yaml", "play.yaml",
                "-e", f'{{"talos_targets": {targets}}}']
        env = dict(os.environ, ANSIBLE_ROLES_PATH=ROLES)
        return subprocess.run(args, cwd=self.tmp, env=env, capture_output=True, text=True)

    def test_home_hosts_are_the_talos_hosts_at_the_home_site(self):
        result = self._run('["home-a"]')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("HOME=home-a,home-b", result.stdout)

    def test_a_skylab_target_is_refused_by_name(self):
        result = self._run('["home-a", "Skylab"]')
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("['Skylab'] not in the home cluster", result.stdout)


if __name__ == "__main__":
    unittest.main()
