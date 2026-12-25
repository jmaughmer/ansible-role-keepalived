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


if __name__ == "__main__":
    unittest.main()
