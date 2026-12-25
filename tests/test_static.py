#!/usr/bin/env python3
"""Static and mocked-fixture checks for the Keepalived role.

These tests intentionally do not run Molecule, package, service, firewall, or
network mutations.  They complement (rather than replace) the controlled lab.
"""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_yaml(relative_path):
    with (ROOT / relative_path).open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def task_named(tasks, name):
    return next(task for task in tasks if task.get("name") == name)


class KeepalivedStaticTests(unittest.TestCase):
    def test_kp01_ipv4_selection_excludes_vips_and_secondaries(self):
        tasks = load_yaml("tasks/facts.yml")
        resolve = task_named(tasks, "Facts | Resolve each instance")
        expression = resolve["vars"]["_ka_if_address"]
        self.assertIn("ipv4_secondaries", expression)
        self.assertIn("reject('in', _ka_vips)", expression)

        # Mocked address ordering: the floating address must never win.
        vips = ["192.0.2.10"]
        addresses = ["192.0.2.10", "192.0.2.20", "192.0.2.21"]
        selected = next((a for a in addresses if a and a not in vips), "")
        self.assertEqual(selected, "192.0.2.20")
        selected = next((a for a in reversed(addresses) if a and a not in vips), "")
        self.assertEqual(selected, "192.0.2.21")

    def test_kp02_dnf_installs_curl_for_http_checks(self):
        tasks = load_yaml("tasks/install.yml")
        dnf = task_named(tasks, "Install | Install keepalived (dnf)")
        apt = task_named(tasks, "Install | Install keepalived (apt)")
        for task in (dnf, apt):
            package_expression = task["ansible.builtin.dnf" if "ansible.builtin.dnf" in task else "ansible.builtin.apt"]["name"]
            self.assertIn("['curl']", package_expression)
            self.assertIn("['http', 'https']", package_expression)

        # Mocked package-list cases: TCP-only needs no extra executable.
        def packages(check_types):
            return ["keepalived"] + (["curl"] if any(t in ("http", "https") for t in check_types) else [])
        self.assertEqual(packages(["tcp"]), ["keepalived"])
        self.assertEqual(packages(["http"]), ["keepalived", "curl"])
        self.assertEqual(packages(["https"]), ["keepalived", "curl"])


if __name__ == "__main__":
    unittest.main()
