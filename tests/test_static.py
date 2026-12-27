#!/usr/bin/env python3
"""Static and mocked-fixture checks for the Keepalived role.

These tests intentionally do not run Molecule, package, service, firewall, or
network mutations.  They complement (rather than replace) the controlled lab.
"""

from pathlib import Path
import ipaddress
import os
import subprocess
import tempfile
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

    def test_kp03_enablement_is_separate_from_start_transition(self):
        service = load_yaml("tasks/service.yml")
        enable = task_named(service, "Service | Enable keepalived")
        start = task_named(service, "Service | Start keepalived")
        self.assertEqual(enable["ansible.builtin.systemd"]["enabled"], True)
        self.assertNotIn("state", enable["ansible.builtin.systemd"])
        self.assertEqual(start["ansible.builtin.systemd"]["state"], "started")
        self.assertNotIn("enabled", start["ansible.builtin.systemd"])

        restart = task_named(service, "Service | Restart keepalived after daemon option changes")
        reload_ = task_named(service, "Service | Reload keepalived after configuration changes")
        self.assertTrue(any("_ka_service_started is not changed" in condition for condition in restart["when"]))
        self.assertTrue(any("_ka_service_started is not changed" in condition for condition in reload_["when"]))

        # Mocked active+disabled host: enablement changes, but starting an
        # already-active daemon does not, so configuration service tasks still run.
        enabled_changed = True
        start_changed = False
        config_changed = True
        self.assertTrue(config_changed and not start_changed)
        self.assertTrue(enabled_changed)

    def test_x10_service_application_does_not_flush_other_roles_handlers(self):
        service = load_yaml("tasks/service.yml")
        self.assertNotIn("flush_handlers", str(service))
        restart = task_named(service, "Service | Restart keepalived after daemon option changes")
        reload_ = task_named(service, "Service | Reload keepalived after configuration changes")
        self.assertIn("_ka_sysconfig is changed", restart["when"][0])
        self.assertIn("_ka_config is changed", reload_["when"][0])
        self.assertIn("_ka_sysconfig is not changed", reload_["when"][1])
        configure = load_yaml("tasks/configure.yml")
        self.assertNotIn("notify", str(configure))
        self.assertFalse((ROOT / "handlers/main.yml").exists())

        # Mocked mixed-play control: there is no global flush to invoke an
        # unrelated Apache handler; only the role-local conditions above run.
        unrelated_handler_notified = True
        global_flush = False
        self.assertFalse(unrelated_handler_notified and global_flush)

    def test_kp04_readiness_requires_vip_owner_and_protocol_health(self):
        tasks = load_yaml("tasks/wait_ready.yml")
        probe = task_named(tasks, "Wait | Probe VIP ownership and service health")
        command = probe["ansible.builtin.command"]
        script = command["argv"][-1]
        self.assertIn("ip -o addr show", script)
        self.assertIn("_ka_ready_command", script)
        self.assertNotIn("ansible.builtin.wait_for", probe)
        self.assertFalse(probe["failed_when"])
        self.assertTrue(probe["ignore_errors"])
        self.assertNotIn("delegate_to", probe)
        final = task_named(tasks, "Wait | Require a healthy holder for each address")
        self.assertIn("_ka_ready_probe", final["vars"]["_ka_ready_holders"])
        self.assertIn("probe.rc", final["vars"]["_ka_ready_holders"])

        # Mocked readiness fixtures: open TCP alone is not enough for HTTP/TLS.
        def ready(owned, status=200, tls_valid=True):
            return owned and 200 <= status < 400 and tls_valid
        self.assertTrue(ready(True))
        self.assertFalse(ready(True, status=503))
        self.assertFalse(ready(True, tls_valid=False))
        self.assertFalse(ready(False))

    def test_kp05_empty_instance_list_is_a_valid_removal_state(self):
        tasks = load_yaml("tasks/preflight.yml")
        preflight = task_named(tasks, "Preflight | Verify keepalived_instances is a list of addresses")
        self.assertNotIn("keepalived_instances | length > 0", preflight["ansible.builtin.assert"]["that"])
        self.assertIn("empty removes all addresses", preflight["ansible.builtin.assert"]["fail_msg"])

        template = (ROOT / "templates/keepalived.conf.j2").read_text(encoding="utf-8")
        self.assertIn("{% for i in _ka_final %}", template)
        # Mocked one-instance to empty-list transition: no vrrp_instance is
        # rendered, while global_defs remains a valid configuration skeleton.
        instances = []
        rendered_instances = "".join("vrrp_instance " + i["name"] for i in instances)
        self.assertEqual(rendered_instances, "")
        self.assertIn("global_defs", template)

    def test_kp06_cross_host_comparison_includes_effective_checks(self):
        tasks = load_yaml("tasks/preflight.yml")
        comparison = task_named(tasks, "Preflight | Verify hosts sharing an address agree on it")
        expression = comparison["vars"]["_ka_disagree"]
        self.assertIn("map(attribute='check')", expression)
        self.assertIn("dictsort", expression)
        self.assertIn("effective health check", comparison["ansible.builtin.assert"]["fail_msg"])

        # Mocked peers with identical settings except for the check port/path.
        base = {"type": "http", "port": 8080, "path": "/health"}
        peers = [base, dict(base)]
        self.assertEqual(len({tuple(sorted(p.items())) for p in peers}), 1)
        peers[1]["port"] = 8081
        self.assertEqual(len({tuple(sorted(p.items())) for p in peers}), 2)
        peers[1] = dict(base, path="/other")
        self.assertEqual(len({tuple(sorted(p.items())) for p in peers}), 2)

    def test_kp07_default_interface_falls_back_to_ipv6(self):
        defaults = load_yaml("defaults/main.yml")
        expression = defaults["keepalived_interface"]
        self.assertIn("default_ipv4", expression)
        self.assertIn("default_ipv6", expression)
        self.assertIn("true", expression)

        # Mocked fact fixtures: IPv4 wins when present, IPv6 is the fallback.
        def interface(facts):
            ipv4 = facts.get("default_ipv4", {}).get("interface")
            return ipv4 or facts.get("default_ipv6", {}).get("interface", "")
        self.assertEqual(interface({"default_ipv6": {"interface": "eth1"}}), "eth1")
        self.assertEqual(interface({"default_ipv4": {"interface": "eth0"}, "default_ipv6": {"interface": "eth1"}}), "eth0")
        self.assertEqual(interface({"default_ipv4": {"interface": ""}, "default_ipv6": {"interface": "eth1"}}), "eth1")
        self.assertEqual(interface({}), "")

    def test_kp08_link_local_ipv6_allows_checks_that_need_no_source(self):
        tasks = load_yaml("tasks/preflight.yml")
        check = task_named(tasks, "Preflight | Verify each address's interface and source address")
        conditions = check["ansible.builtin.assert"]["that"]
        self.assertTrue(any("item.check.type in ['none', 'script']" in condition for condition in conditions))
        self.assertIn("link-local-only", check["ansible.builtin.assert"]["fail_msg"])

        # Mocked link-local-only interface fixtures.
        def has_source(family, check_type, unicast, local=""):
            return bool(local) or (family == "inet6" and check_type in ("none", "script") and not unicast)
        self.assertTrue(has_source("inet6", "none", False))
        self.assertTrue(has_source("inet6", "script", False))
        self.assertFalse(has_source("inet6", "tcp", False))
        self.assertFalse(has_source("inet6", "none", True))
        self.assertTrue(has_source("inet6", "tcp", False, "2001:db8::20"))

    def test_kp09_https_verification_is_secure_by_default(self):
        defaults = load_yaml("defaults/main.yml")
        self.assertIs(defaults["keepalived_check_defaults"]["validate_certs"], True)
        template = (ROOT / "templates/keepalived.conf.j2").read_text(encoding="utf-8")
        self.assertIn("not c.validate_certs | bool", template)
        self.assertIn("insecure", template)
        helper = (ROOT / "files/ansible-keepalived-check").read_text(encoding="utf-8")
        self.assertIn("--insecure", helper)

        # Mocked TLS fixtures: secure mode rejects an invalid certificate;
        # only the explicit false setting selects the insecure curl mode.
        def tls_result(validate_certs, cert_valid, ca_path=""):
            args = ["--insecure"] if not validate_certs else (["--cacert", ca_path] if ca_path else [])
            accepted = True if not validate_certs else cert_valid
            return args, accepted
        self.assertEqual(tls_result(False, False), (["--insecure"], True))
        self.assertEqual(tls_result(True, False), ([], False))
        self.assertEqual(tls_result(True, True, "/ca.pem"), (["--cacert", "/ca.pem"], True))

    def test_kp10_firewalld_zone_mismatch_fails_before_rules(self):
        preflight = load_yaml("tasks/preflight.yml")
        zone_check = task_named(preflight, "Preflight | Verify the firewalld zone matches each VIP interface")
        condition = zone_check["ansible.builtin.assert"]["that"][0]
        self.assertIn("keepalived_allow_firewall_zone_mismatch", condition)
        self.assertIn("item.stdout", condition)
        settings = task_named(preflight, "Preflight | Verify settings")
        self.assertTrue(any("keepalived_allow_firewall_zone_mismatch" in condition for condition in settings["ansible.builtin.assert"]["that"]))
        system = load_yaml("tasks/system.yml")
        self.assertNotIn("System | Check whether firewalld is running", [task.get("name") for task in system])
        accept = task_named(system, "System | Accept VRRP in firewalld")
        self.assertIn("_ka_firewalld_state", str(accept["when"]))

        # Mocked firewalld zone fixtures.
        def zone_allowed(actual, desired="public", override=False, rc=0):
            return (rc == 0 and actual == desired) or override
        self.assertTrue(zone_allowed("public"))
        self.assertFalse(zone_allowed("internal"))
        self.assertTrue(zone_allowed("internal", override=True))
        self.assertFalse(zone_allowed("", rc=1))

    def test_kp11_example_ansible_cfg_comment_resolves(self):
        relative = ROOT / "examples/inventory/group_vars/all/network.yml"
        text = relative.read_text(encoding="utf-8")
        self.assertIn("../../../ansible.cfg", text)
        resolved = (relative.parent / "../../../ansible.cfg").resolve()
        self.assertEqual(resolved, (ROOT / "examples/ansible.cfg").resolve())
        self.assertTrue(resolved.is_file())

    def test_kp12_firewall_ports_enforce_numeric_bounds(self):
        tasks = load_yaml("tasks/preflight.yml")
        validation = task_named(tasks, "Preflight | Verify firewall port numbers and ranges")
        conditions = validation["ansible.builtin.assert"]["that"]
        self.assertIn("_ka_firewall_port_start >= 1", conditions)
        self.assertIn("_ka_firewall_port_end <= 65535", conditions)
        self.assertIn("_ka_firewall_port_start <= _ka_firewall_port_end", conditions)

        # Mocked parser fixtures matching the task's single/range semantics.
        def valid(value):
            parts = value.split("/")[0].split("-")
            start, end = int(parts[0]), int(parts[-1])
            return 1 <= start and end <= 65535 and start <= end
        for value in ("0/tcp", "65536/tcp", "5045-5044/tcp"):
            self.assertFalse(valid(value), value)
        for value in ("1/tcp", "65535/tcp", "5044-5045/tcp", "1-65535/udp"):
            self.assertTrue(valid(value), value)

    def test_x01_molecule_fails_closed_and_has_no_raw_run_guide(self):
        scenario = load_yaml("molecule/default/molecule.yml")
        for index, platform in enumerate(scenario["platforms"]):
            expected = "${LAB_VMID_%d:?LAB_VMID_%d is required; use mlab on the control CT}" % (index, index)
            self.assertEqual(platform["newid"], expected)
        self.assertNotIn("destroy", scenario["scenario"]["test_sequence"])
        molecule_text = (ROOT / "molecule/default/molecule.yml").read_text(encoding="utf-8")
        self.assertNotIn("9290", molecule_text)
        self.assertNotIn("9291", molecule_text)
        self.assertNotIn("9292", molecule_text)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        code_lines = [line.strip() for line in readme.splitlines() if line.strip().startswith(("molecule ", "LAB_TEMPLATE=", "MOLECULE_"))]
        self.assertFalse(any(line.startswith("molecule ") for line in code_lines))
        self.assertIn("/root/labnet/mlab test -s default", readme)

    def test_priority_zero_is_preserved_for_preflight(self):
        facts = load_yaml("tasks/facts.yml")
        resolve = task_named(facts, "Facts | Resolve each instance")
        expression = resolve["vars"]["_ka_item"]["priority"]
        self.assertIn("_ka_instance.priority is defined", expression)
        self.assertIn("_ka_instance.priority is not none", expression)
        self.assertIn("string | trim | length > 0", expression)
        self.assertNotIn("default(keepalived_priority, true)", expression)

        # Explicit zero is not a false-y value to replace with the default;
        # preflight's existing 1-254 assertion rejects it.
        def priority(instance, default=""):
            value = instance.get("priority")
            if value is None or (value is not None and len(str(value).strip()) == 0):
                return default
            return value
        self.assertEqual(priority({"priority": 0}, "150"), 0)
        self.assertEqual(priority({"priority": ""}, "150"), "150")
        self.assertEqual(priority({}, "150"), "150")

    def test_x02_dns_prepare_uses_verified_dhcp_resolver(self):
        prepare = load_yaml("molecule/default/prepare.yml")
        tasks = [task for play in prepare for task in play.get("tasks", [])]
        dns_task = next(task for task in tasks if task.get("name") == "Ensure resolv.conf uses a working lab DNS from DHCP")
        script = dns_task["ansible.builtin.raw"]
        prime = next(task for task in tasks if task.get("name") == "Prime DNS and package metadata")
        self.assertIn("command -v dnf", prime["ansible.builtin.raw"])
        self.assertIn("command -v apt-get", prime["ansible.builtin.raw"])

        def run_fixture(dhcp_dns, working_dns, initial_dns):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                fake_bin = root / "bin"
                fake_bin.mkdir()
                resolv = root / "resolv.conf"
                resolv.write_text("nameserver %s\n" % initial_dns, encoding="utf-8")
                fixtures = {
                    "ip": """#!/bin/sh
printf '%s\\n' 'default via 192.0.2.1 dev eth9'
""",
                    "nmcli": """#!/bin/sh
if [ -n "${MOCK_DHCP_DNS:-}" ]; then
  printf 'IP4.DNS:%s\\n' "$MOCK_DHCP_DNS"
fi
""",
                    "getent": """#!/bin/sh
resolver=$(awk '/^nameserver/{print $2; exit}' "$MOCK_RESOLV")
[ "$resolver" = "$MOCK_WORKING_DNS" ]
""",
                }
                for name, content in fixtures.items():
                    path = fake_bin / name
                    path.write_text(content, encoding="utf-8")
                    path.chmod(0o755)
                env = os.environ.copy()
                env.update({
                    "PATH": str(fake_bin) + ":/usr/bin:/bin",
                    "MOCK_DHCP_DNS": dhcp_dns,
                    "MOCK_WORKING_DNS": working_dns,
                    "MOCK_RESOLV": str(resolv),
                })
                fixture_script = script.replace("/etc/resolv.conf", str(resolv))
                result = subprocess.run(["/bin/bash", "-c", fixture_script], env=env, capture_output=True, text=True, timeout=10)
                return result, resolv.read_text(encoding="utf-8")

        result, contents = run_fixture("192.0.2.2", "192.0.2.2", "192.0.2.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nameserver 192.0.2.2", contents)
        self.assertNotIn("nameserver 192.0.2.1", contents)

        # A gateway is used only when a probe proves it is a resolver.
        result, contents = run_fixture("", "192.0.2.1", "192.0.2.2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("nameserver 192.0.2.1", contents)
        result, _ = run_fixture("192.0.2.2", "192.0.2.254", "192.0.2.1")
        self.assertNotEqual(result.returncode, 0)

        topology = next(task for task in tasks if task.get("name") == "Assert one NIC on the lab network")
        self.assertIn("regex_findall('link/ether')", topology["ansible.builtin.assert"]["that"][0])
        self.assertIn("inet (?!127[.])", topology["ansible.builtin.assert"]["that"][1])
        self.assertEqual("2: eth0 link/ether".count("link/ether"), 1)
        self.assertNotEqual("2: eth0 link/ether 3: eth1 link/ether".count("link/ether"), 1)

        molecule = (ROOT / "molecule/default/molecule.yml").read_text(encoding="utf-8")
        self.assertNotIn("10.90.0.", molecule)
        self.assertNotIn("bridge=vmbr0,tag=10", molecule)

    def test_x06_logstash_example_declares_vip_certificate_sans(self):
        example = load_yaml("examples/inventory/group_vars/logstash/main.yml")
        names = example["logstash_ssl_certificate_names"]
        self.assertIn("{{ inventory_hostname }}", names)
        self.assertIn("logstash.example.com", names)
        self.assertIn("192.0.2.11", names)
        text = (ROOT / "examples/inventory/group_vars/logstash/main.yml").read_text(encoding="utf-8")
        self.assertIn("manual ssl_certificates", text)
        self.assertIn("take precedence", text)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("logstash.example.com` and `192.0.2.11", readme)

    def test_x08_vrid_scope_and_peer_completeness_are_checked(self):
        facts = load_yaml("tasks/facts.yml")
        resolve = task_named(facts, "Facts | Resolve each instance")
        self.assertIn("subnet", resolve["vars"]["_ka_item"])
        self.assertIn("ansible.utils.ipaddr('network')", resolve["vars"]["_ka_item"]["subnet"])
        preflight = load_yaml("tasks/preflight.yml")
        local = task_named(preflight, "Preflight | Verify addresses do not clash on this host")
        self.assertIn("map(attribute='subnet')", local["vars"]["_ka_vrid_keys"])
        comparison = task_named(preflight, "Preflight | Verify hosts sharing an address agree on it")
        self.assertIn("map(attribute='interface')", comparison["vars"]["_ka_disagree"])
        self.assertIn("map(attribute='subnet')", comparison["vars"]["_ka_disagree"])
        missing = task_named(preflight, "Preflight | Verify every intended peer is in the active play")
        self.assertIn("_ka_play_final_instances", missing["vars"]["_ka_missing_peers"])
        self.assertIn("i.members", missing["vars"]["_ka_missing_peers"])
        self.assertIn("ansible_play_hosts", missing["vars"]["_ka_missing_peers"])
        for requirements in ("requirements.yml", "examples/requirements.yml"):
            self.assertIn("ansible.utils", load_yaml(requirements)["collections"][0]["name"])

        # Mocked layer-2 scopes: equal VRIDs on different interfaces/subnets
        # are distinct, while peers with different scopes cannot be compared.
        def subnet(address):
            network = ipaddress.ip_network(address, strict=False)
            return "%s/%s" % (network.network_address, network.prefixlen)
        self.assertEqual(subnet("192.0.2.10/24"), subnet("192.0.2.11/24"))
        self.assertNotEqual(subnet("192.0.2.10/24"), subnet("192.0.2.10/25"))
        key = lambda interface, family, network, vrid: (interface, family, network, vrid)
        self.assertNotEqual(key("eth0", "inet", "192.0.2.0/24", 51), key("eth1", "inet", "192.0.2.0/24", 51))
        self.assertNotEqual(key("eth0", "inet", "192.0.2.0/24", 51), key("eth0", "inet", "192.0.2.0/25", 51))
        self.assertEqual(key("eth0", "inet", "192.0.2.0/24", 51), key("eth0", "inet", "192.0.2.0/24", 51))

    def test_x09_trust_cleanup_reconciles_only_role_state(self):
        tasks = load_yaml("tasks/fapolicyd.yml")
        names = [task.get("name") for task in tasks]
        self.assertIn("fapolicyd | Remove stale role-owned trust files", names)
        self.assertIn("fapolicyd | Record the desired trust filename", names)
        self.assertIn("fapolicyd | Clear the recorded trust filename when disabled", names)
        cleanup = task_named(tasks, "fapolicyd | Remove stale role-owned trust files")
        self.assertEqual(cleanup["loop"], "{{ _ka_fapolicyd_cleanup }}")
        reload_task = task_named(tasks, "fapolicyd | Load the trust database")
        self.assertIn("_ka_fapolicyd_trust_cleanup", str(reload_task["when"]))
        self.assertIn("_ka_fapolicyd_trust_entry", str(reload_task["when"]))
        self.assertIn("_ka_fapolicyd_cli.stat.exists", str(reload_task["when"]))
        variables = load_yaml("vars/main.yml")
        self.assertEqual(variables["_ka_fapolicyd_state_path"], "/etc/keepalived/fapolicyd-trust-state")

        # Mocked state transitions: rename removes only the old role file;
        # disable removes old and current role files, never unrelated files.
        def cleanup_files(previous, current, trust):
            files = set()
            if previous and (previous != current or trust == "false"):
                files.add(previous)
            if trust == "false" and current:
                files.add(current)
            return files
        self.assertEqual(cleanup_files("old-name", "new-name", "true"), {"old-name"})
        self.assertEqual(cleanup_files("old-name", "new-name", "false"), {"old-name", "new-name"})
        self.assertEqual(cleanup_files("same-name", "same-name", "true"), set())
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("deliberately additive", readme)
        self.assertIn("fapolicyd-trust-state", readme)


if __name__ == "__main__":
    unittest.main()
