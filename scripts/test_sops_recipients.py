"""Tests for scripts/sops-recipients. Run: python3 -m unittest discover -s scripts

Every SOPS file must be encrypted to exactly its .sops.yaml rule's recipients, so a
forgotten `make sops-updatekeys` fails CI; why: docs/design/sops-recipients.md.
"""
import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "sops-recipients")
_loader = importlib.machinery.SourceFileLoader("sops_recipients", SCRIPT)
_spec = importlib.util.spec_from_loader("sops_recipients", _loader)
sr = importlib.util.module_from_spec(_spec)
_loader.exec_module(sr)

A, B, C = "age1aaa", "age1bbb", "age1ccc"

CONFIG = f"""\
---
# comment
recipients:
  mac: &mac {A}
  pi: &pi {B}
  cluster: &cluster {C}
creation_rules:
  # skylab first
  - path_regex: kubernetes/clusters/skylab/.*\\.sops\\.ya?ml$
    encrypted_regex: ^(data|stringData|spec)$
    age: [*mac, *cluster]
  - path_regex: kubernetes/.*\\.sops\\.ya?ml$
    age: [*mac, *pi]
  - path_regex: opentofu/resources/.*/secrets\\.env$
    age: [*mac, *pi]
"""


def yaml_file(*recipients):
    body = "".join(f"        - recipient: {r}\n          enc: |\n            x\n" for r in recipients)
    return f"data:\n    k: ENC[AES256_GCM,data:x]\nsops:\n    age:\n{body}    lastmodified: \"t\"\n"


def dotenv_file(*recipients):
    lines = "".join(f"sops_age__list_{i}__map_recipient={r}\n" for i, r in enumerate(recipients))
    return f"K=ENC[AES256_GCM,data:x]\n{lines}sops_version=3.12.2\n"


class ParseRules(unittest.TestCase):
    def test_aliases_resolve(self):
        rules = sr.parse_rules(CONFIG)
        self.assertEqual(rules[1], ("kubernetes/.*\\.sops\\.ya?ml$", frozenset({A, B})))

    def test_unknown_alias_exits_2(self):
        with self.assertRaises(SystemExit) as e:
            sr.parse_rules(CONFIG.replace("[*mac, *pi]", "[*mac, *typo]", 1))
        self.assertEqual(e.exception.code, 2)

    def test_comma_string_rule_exits_2(self):
        with self.assertRaises(SystemExit) as e:
            sr.parse_rules(CONFIG.replace("[*mac, *pi]", f"{A},{B}", 1))
        self.assertEqual(e.exception.code, 2)


class FileRecipients(unittest.TestCase):
    def test_yaml_and_dotenv_recipients(self):
        self.assertEqual(sr.file_recipients(yaml_file(A, B)), frozenset({A, B}))
        self.assertEqual(sr.file_recipients(dotenv_file(A, B)), frozenset({A, B}))


class Drift(unittest.TestCase):
    def setUp(self):
        self.rules = sr.parse_rules(CONFIG)

    def test_matching_files_pass(self):
        self.assertEqual(sr.drift(self.rules, {
            "kubernetes/clusters/homelab/x/secret.sops.yaml": yaml_file(A, B),
            "opentofu/resources/rumba/secrets.env": dotenv_file(B, A),
        }), [])

    def test_first_match_wins(self):
        self.assertEqual(sr.drift(self.rules, {
            "kubernetes/clusters/skylab/x/secret.sops.yaml": yaml_file(A, C),
        }), [])

    def test_missing_recipient_reported(self):
        problems = sr.drift(self.rules, {"kubernetes/a/s.sops.yaml": yaml_file(A)})
        self.assertEqual(len(problems), 1)
        self.assertIn("kubernetes/a/s.sops.yaml", problems[0])
        self.assertIn(B, problems[0])

    def test_extra_recipient_reported(self):
        problems = sr.drift(self.rules, {"kubernetes/a/s.sops.yaml": yaml_file(A, B, C)})
        self.assertEqual(len(problems), 1)
        self.assertIn(C, problems[0])

    def test_unmatched_file_reported(self):
        problems = sr.drift(self.rules, {"elsewhere/s.sops.yaml": yaml_file(A)})
        self.assertEqual(len(problems), 1)
        self.assertIn("elsewhere/s.sops.yaml", problems[0])


class Cli(unittest.TestCase):
    def run_in(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo = tmp.name
        subprocess.run(["git", "init", "-q", repo], check=True)
        with open(os.path.join(repo, ".sops.yaml"), "w") as f:
            f.write(CONFIG)
        for path, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
            with open(os.path.join(repo, path), "w") as f:
                f.write(text)
        return subprocess.run([SCRIPT], cwd=repo, capture_output=True, text=True)

    def test_exit_0_when_clean(self):
        r = self.run_in({"kubernetes/a/s.sops.yaml": yaml_file(A, B)})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_exit_1_on_drift_names_the_file(self):
        r = self.run_in({"kubernetes/a/s.sops.yaml": yaml_file(A)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("kubernetes/a/s.sops.yaml", r.stderr)


if __name__ == "__main__":
    unittest.main()
