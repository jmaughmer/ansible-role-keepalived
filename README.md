# ansible-role-keepalived

An Ansible role that gives a group of hosts a shared virtual IP address with keepalived (VRRP), on RHEL, AlmaLinux and Rocky Linux 9 and 10, and on Ubuntu 24.04 and 26.04. It is built to sit in front of Kibana, Logstash and Fleet Server, so users, senders and agents reach one name whichever instance is serving.

What it does:

- Runs one VRRP instance per virtual address. A host can carry several addresses, and several groups can share one run.
- Keeps an address only on a host whose service passes a health check (TCP connect, HTTP or HTTPS status, or your own command). A host that fails its check gives the address up.
- Works out each host's priority from its place in the inventory group, so the first host is preferred and nothing has to be set per host.
- Leaves the address where it is when a preferred host recovers (`nopreempt`), unless you ask for it to move back.
- Uses multicast by default, or unicast to the other hosts for networks that drop multicast.
- Checks the settings on every host, and compares them across hosts, before changing anything: clashing router ids, hosts that disagree on an address, equal priorities, missing interfaces.
- Tests the configuration with `keepalived --config-test` before it replaces the running one, and reloads rather than restarts.
- After a change, waits until each address is held by a host whose configured TCP, HTTP or HTTPS check passes.
- Accepts VRRP in firewalld (or ufw on Ubuntu), and trusts its health check helper in fapolicyd.

## Requirements

- **Control node:** ansible-core 2.15 or later, plus the `ansible.utils` (6.0.0 or later, for subnet calculation), `ansible.posix` (1.5.2 or later) and `community.general` (10.3.0 or later, for ufw's `vrrp` protocol) collections:

  ```bash
  ansible-galaxy collection install -r requirements.yml
  ```

- **Target hosts:** RHEL, AlmaLinux or Rocky Linux 9 or 10, or Ubuntu 24.04 or 26.04 (see [Supported platforms](#supported-platforms)). keepalived comes from AppStream on Enterprise Linux and from Ubuntu's main archive, so the hosts need that repository or a mirror of it. On STIG-hardened hosts see [Hardened hosts](#hardened-hosts-fips-selinux-fapolicyd).
- **One layer 2 network** per address: the hosts sharing it must be on the same subnet, and the address must be free in it. Clouds that filter addresses a NIC does not own usually need their own mechanism instead of VRRP.

## Supported platforms

| Distribution | `ansible_facts['distribution']` | Versions |
|---|---|---|
| Red Hat Enterprise Linux | `RedHat` | 9, 10 |
| AlmaLinux | `AlmaLinux` | 9, 10 |
| Rocky Linux | `Rocky` | 9, 10 |
| Ubuntu | `Ubuntu` | 24.04, 26.04 |

On Ubuntu the package comes through apt, the daemon options go in `/etc/default/keepalived` (`DAEMON_ARGS`) instead of `/etc/sysconfig/keepalived` (`KEEPALIVED_OPTIONS`), and the firewall is ufw. SELinux and fapolicyd are normally absent there, so their settings do nothing.

Preflight stops the run on any other distribution or version. To try another Enterprise Linux 9 or 10 rebuild, add its distribution fact to `keepalived_supported_distributions`. Those aren't tested.

## Installation

Add the role to your project's `requirements.yml`:

```yaml
roles:
  - name: keepalived
    src: https://github.com/jmaughmer/ansible-role-keepalived.git
    scm: git
    version: main          # or a release tag

collections:
  - name: ansible.utils
    version: ">=6.0.0"
  - name: ansible.posix
    version: ">=1.5.2"
  - name: community.general
    version: ">=10.3.0"
```

```bash
ansible-galaxy install -r requirements.yml
```

## Quick start

[`examples/`](examples/) puts one address in front of each pair of Kibana, Logstash and Fleet Server hosts:

```
examples/
├── ansible.cfg                      # SSH settings for slow links, roles/collections paths
├── requirements.yml                 # ansible.posix + community.general
├── playbook.yml
└── inventory/
    ├── hosts.yml                    # kibana, logstash and fleet_server pairs
    └── group_vars/
        ├── all/network.yml          # retries/timeouts for satellite links
        ├── kibana/main.yml          # kibana.example.com, https check on /api/status
        ├── logstash/main.yml        # logstash.example.com, tcp check on 5514
        └── fleet_server/main.yml    # fleet.example.com, https check on /api/status
```

```bash
cd examples
ansible-galaxy install -r requirements.yml
ansible-playbook playbook.yml
```

To run the examples against your working copy instead of the published role, link it into place instead of installing it:

```bash
mkdir -p roles && ln -s ../.. roles/keepalived
```

Useful tags: `keepalived_config`, `keepalived_service`, `keepalived_system`.

## Defining addresses

Each entry in `keepalived_instances` is one virtual address. Every host that shares it lists the same entry, so the natural place for it is the `group_vars` of the group that serves it:

```yaml
# group_vars/kibana/main.yml
keepalived_instances:
  - name: kibana
    address: 192.0.2.10/24
    virtual_router_id: 51
    check:
      type: https
      port: 5601
      path: /api/status
```

| Key | Required | Default | |
|---|---|---|---|
| `name` | yes | | Letters, digits, `_`, `.` and `-`; unique on the host. Names the VRRP instance. |
| `address` | yes | | IPv4 or IPv6 address, with an optional prefix length. Unique across instances. |
| `virtual_router_id` | yes | | 1-255. Unique per interface, layer-2 subnet and address family among all VRRP routers on that network, including ones this role does not manage. Unmanaged routers outside the inventory cannot be checked. |
| `interface` | | `keepalived_interface` (the IPv4 default route's interface, falling back to IPv6) | Interface the address is added to. |
| `group` | | the group named like the instance, if there is one | Inventory group of the hosts sharing the address. Gives the order of preference and the unicast peers. Without one, the hosts in the play that list the instance share it. |
| `priority` | | from the group order | 1-254; the highest healthy host holds the address. |
| `preempt` | | `keepalived_preempt` (`false`) | |
| `advert_int` | | `keepalived_advert_int` (1 s) | |
| `check` | | `keepalived_check_defaults` | See [Health checks](#health-checks). |

**Hosts in more than one group.** `group_vars` of two groups would each set `keepalived_instances`, and only one wins. Give each group's address its own variable and collect them in the play, as the [site playbook](https://github.com/jmaughmer/ansible-elastic-stack) does:

```yaml
# group_vars/kibana/keepalived.yml
site_vrrp_kibana:
  name: kibana
  address: 192.0.2.10/24
  virtual_router_id: 51
  check: {type: tcp, port: 5601}

# playbooks/keepalived.yml
- name: Deploy keepalived
  hosts: kibana:logstash:fleet_server
  become: true
  any_errors_fatal: true
  vars:
    keepalived_instances: >-
      {{ [site_vrrp_kibana | default(none), site_vrrp_logstash | default(none),
          site_vrrp_fleet_server | default(none)] | select | list }}
  roles:
    - role: keepalived
```

## Health checks

keepalived runs the check every `interval` seconds as the unprivileged `keepalived_script_user`. After `fall` failures in a row the host leaves the election and gives the address up; after `rise` passes it takes part again.

| `type` | Passes when | Keys |
|---|---|---|
| `tcp` (default) | a TCP connection to `host:port` opens | `port`, `host` |
| `http` | `GET http://host:port/path` answers 2xx or 3xx | `port`, `host`, `path` |
| `https` | the same over TLS | `port`, `host`, `path`, `validate_certs`, `ca_path` |
| `script` | `command` exits 0 | `command` (an executable root owns, with arguments; no shell, no quotes) |
| `none` | always; the address follows VRRP alone | |

- `host` defaults to the host's own address on the instance's interface, which works whether the service listens on that address or on `0.0.0.0`. On an IPv6 link-local-only interface, multicast `none` and `script` checks may have no local address; TCP/HTTP(S) checks and unicast still require one.
- `https` verifies certificates by default. Set `validate_certs: true` with a `host` the certificate names and `ca_path` for a private CA (or the system CAs for a publicly trusted certificate). `validate_certs: false` is an explicit insecure opt-in for compatibility with placeholder/self-signed test certificates.
- `interval`, `timeout`, `fall` and `rise` default to 2, 3, 2 and 2 (`keepalived_check_defaults`), so an address moves about 4 to 7 seconds after its service stops.
- **If every host fails its check, nobody holds the address.** That is the point of the check, but it means a service outage also takes the address away.

`tcp`, `http` and `https` run [`ansible-keepalived-check`](files/ansible-keepalived-check), a small bash helper the role installs in `/usr/libexec/keepalived`.

## Which host holds the address

Every instance starts as BACKUP on every host, and the healthy host with the highest priority wins the election. Unless `priority` or `keepalived_priority` is set, a host's priority is

```
keepalived_priority_base - keepalived_priority_step × (its position in the group)
```

that is 150, 140, 130... in inventory order. Preflight refuses hosts that would share a priority.

**Preemption.** With `keepalived_preempt: false` (the default, `nopreempt`) an address moves only when the host holding it fails. A preferred host that comes back does not take it back, which saves clients a second interruption. With `true` it moves back as soon as the preferred host is healthy again.

**Configuration changes** are applied with a reload, which keeps the address where it is unless the change itself moves it, for example a new priority with preemption on.

## Multicast or unicast

By default advertisements go to the VRRP multicast group (224.0.0.18, or ff02::12 for IPv6). Where multicast doesn't get through, set `keepalived_unicast: true`: each host then sends to the others directly.

- A host's address is its own address on the instance's interface, of the same family as the virtual address, or `keepalived_unicast_src_ip` when set.
- The peers are the other hosts in the instance's `group`. A peer outside the play (with `--limit`) has no facts, so give it `keepalived_unicast_src_ip` in its `host_vars`, or run without `--limit`. Preflight says which peer is missing.

## Running on part of the hosts

Priorities and peers come from the inventory group. By default, preflight refuses a run when any intended group member is outside the active play, because interface, subnet, VRID and health-check comparisons would otherwise be incomplete. For instances without a group, a limited run is also refused because priorities and peers would come only from the play. Set `group` and include every peer, or explicitly set `keepalived_allow_limit: true` to accept an unverified partial run.

## Using it with the Elastic roles

Run it after the services, so the addresses come up on hosts whose service already answers. In the [site playbook](https://github.com/jmaughmer/ansible-elastic-stack) it is the play after Fleet Server and before the agents.

- **Certificates.** Clients verify the name behind the address, so add it to each host's certificate. With [ansible-role-elastic-tls](https://github.com/jmaughmer/ansible-role-elastic-tls), list it in that group's `elastic_tls_certificates` SANs.
- **Kibana:** set `kibana_server_public_base_url` to the address's name. An `https` check on `/api/status` follows Kibana's own readiness: it answers 503 while starting or migrating.
- **Fleet Server:** put the address's name in `elastic_fleet_public_urls`, so agents enroll and connect through it. Its `/api/status` answers 200 only while it is healthy.
- **Logstash:** senders that take only one destination, such as syslog devices, send to the address. Every node certificate must include its own name plus `logstash.example.com` and `192.0.2.11`; the example sets `logstash_ssl_certificate_names` accordingly. Manual `ssl_certificates` entries take precedence, so replace/remove them when using generated certificates. The Logstash role opens its own ports; list them in `keepalived_firewall_ports` as well if you run this role on its own.
- **Elasticsearch** doesn't need it: its clients take a list of nodes.

## Firewall

With `keepalived_manage_firewall` (on by default) the role accepts VRRP (IP protocol 112) in firewalld, permanently and immediately, in `keepalived_firewall_zone`. firewalld evaluates traffic against the zone bound to the *receiving interface*, so when an instance's interface sits in a different zone than `keepalived_firewall_zone` — a common multi-homed or hardened setup — preflight fails instead of adding ineffective rules. Set `keepalived_allow_firewall_zone_mismatch: true` only for an intentional mismatch with rules managed elsewhere. On Ubuntu, while ufw is active, it adds ufw rules for VRRP and the ports instead (commented `keepalived`). It never starts or enables a firewall.

| Variable | Default | |
|---|---|---|
| `keepalived_manage_firewall` | `true` | Set to `false` to manage the firewall yourself |
| `keepalived_firewall_zone` | `public` | firewalld zone the rules go in |
| `keepalived_allow_firewall_zone_mismatch` | `false` | Explicit opt-in to manage rules for a different receiving-interface zone |
| `keepalived_firewall_ports` | `[]` | Service ports reached through the addresses, e.g. `["5601/tcp"]` |

Firewall management is deliberately additive: changing `keepalived_firewall_ports` to `[]` or removing an entry does not delete an existing rule. Remove stale role-owned rules explicitly if that is the desired policy; unrelated administrator rules are never purged. If neither firewalld nor ufw is running the role says what still has to be allowed rather than failing.

## Hardened hosts (FIPS, SELinux, fapolicyd)

The role is meant to run on hosts with the DISA STIG applied.

- **fapolicyd.** Ansible needs no rule of its own while it runs as root; see the [Kibana role's README](https://github.com/jmaughmer/ansible-role-kibana#fapolicyd). fapolicyd refuses to run programs and scripts rpm did not install, so with `keepalived_fapolicyd_trust: auto` the role adds the health check helper to the trust database (`/etc/fapolicyd/trust.d/ansible-keepalived`) when fapolicyd is running, and rewrites the entry when the helper changes. The role records its desired filename in `/etc/keepalived/fapolicyd-trust-state`; disabling trust or renaming the file removes the stale role-owned trust file and reloads fapolicyd when active, without touching unrelated entries. A `script` check's own command has to be trusted too.
- **SELinux.** keepalived runs confined as `keepalived_t`. The helper lives in `/usr/libexec/keepalived`, which the policy labels `keepalived_unconfined_script_exec_t`, so checks can reach any port without changing booleans. A `script` check elsewhere runs confined, and may need `keepalived_connect_any`.
- **FIPS.** Nothing to do: VRRP version 3 has no authentication, and the checks only open connections.
- **Health checks run unprivileged** (`enable_script_security`, `script_user keepalived_script`), and keepalived refuses scripts in paths that user could change.

## Slow and unreliable networks

The role installs one package and otherwise changes a few files, so slow links mostly affect the download. It runs as an async job that survives a dropped SSH session, and is retried. For satellite links use the values in [`examples/inventory/group_vars/all/network.yml`](examples/inventory/group_vars/all/network.yml) and the SSH settings in [`examples/ansible.cfg`](examples/ansible.cfg).

## Notes and caveats

- **Check mode** is not supported for first-time installs, because the service doesn't exist yet. It works on hosts where keepalived is installed.
- **Mixed plays:** configuration is applied by role-local restart/reload tasks; the role never flushes handlers belonging to other roles.
- **One address per instance.** Give a second address its own instance and router id.
- **VRRP version.** `keepalived_vrrp_version` defaults to 3, which carries IPv4 and IPv6. Use 2 only to match existing routers; IPv6 addresses need 3.
- **Removing an address:** drop its entry and run the role; the reload removes it from the host holding it. Setting `keepalived_instances: []` is supported and removes the final address as well.
- **Binding directly to the VIP:** services that listen on the virtual address itself rather than `0.0.0.0` need `keepalived_nonlocal_bind: true`.
- **Readiness wait and extra `global_defs`:** `keepalived_wait_for_address` (`true`) waits up to `keepalived_wait_timeout` (`60` s) for a host to own each TCP/HTTP(S) VIP and pass its configured health check; `keepalived_global_defs_extra` appends custom directives to `global_defs`.

## Variables

[`defaults/main.yml`](defaults/main.yml) documents every variable.

## Testing

[`molecule/default/`](molecule/default/) runs the role against three real KVM VMs cloned from
the Proxmox test lab's fleet onto VLAN 10, with one NIC per guest — SELinux enforcing,
VRRP on real interfaces (firewalld rules are verified only on guests whose image actually
runs it; the current lab templates ship without firewalld): `ka-default-web1` and `ka-default-web2`, which share two
addresses outside the lab's DHCP range (shown here as RFC 5737 `192.0.2.240` and `192.0.2.241`) in front of a
small web server on port 8080, and `ka-default-client`. One address carries an `http` check and
the inventory group `web`, the other a `tcp` check and no group. The sequence is
syntax → create → prepare → converge → idempotence → check → side effect → verify, with no raw
destroy actions (`check` converges in check mode on the installed hosts, which must not fail):

- **side effect** ([`side_effect.yml`](molecule/default/side_effect.yml)): the web server on the host holding the addresses is stopped, and both addresses must move to the other host; it is started again, and they must stay where they are;
- **verify** ([`verify.yml`](molecule/default/verify.yml)): keepalived is running and enabled; the configuration passes `keepalived --config-test` and holds the expected priorities and checks; the helper belongs to root and runs as the script user; each address is held by exactly one host; and the client reaches the same web server through both.

Tests run only on the lab's molecule control machine through its `mlab` wrapper. Raw Molecule
invocation is prohibited, even when VMIDs are explicitly supplied. `mlab` claims a free ephemeral
VMID band in `9400–9499` and an isolated ephemeral directory per run, and exports the required
`LAB_VMID_0..2` values; the scenario has no VMID fallbacks and fails closed if they are absent.
Never hand-pick VMIDs. For stepped actions on the claimed run, prefix the individual `mlab`
commands with `MLAB_RESUME=1` so it resumes the same VMs and ephemeral directory. The driver's
connection secrets and SSH key live only in its own config files. The Test Lab project's
`molecule-labnet/` directory documents the lab itself.

`MOLECULE_KEEPALIVED_UNICAST=true` runs the whole scenario with unicast peers instead of multicast.
The scenario's driver overrides are:

| Variable | Default | Purpose |
|---|---|---|
| `LAB_PROXMOX_SECRETS` | `/root/.config/molecule/proxmox-secrets.yml` | Proxmox connection secrets file |
| `LAB_NODE` | `galactica` | Proxmox node running the guests |
| `LAB_SSH_USER` | `labadmin` | SSH user for the guests |
| `LAB_SSH_KEY` | `/root/.ssh/id_ed25519` | SSH private key for the guests |
| `LAB_FULL` | `true` | Driver's full-clone setting |
| `LAB_STORAGE` | `galactica-fast` | Proxmox storage for guest disks |
| `LAB_POOL` | `testlab` | Proxmox resource pool |
| `LAB_TIMEOUT` | `300` | Driver timeout in seconds |
| `LAB_TEMPLATE` | `template-alma9` | Guest template; also use `template-alma10` for EL 10 |

```bash
/root/labnet/mlab test -s default
LAB_TEMPLATE=template-alma10 /root/labnet/mlab test -s default
MOLECULE_KEEPALIVED_UNICAST=true /root/labnet/mlab test -s default

# Resume the claimed run for stepped actions.
MLAB_RESUME=1 /root/labnet/mlab converge -s default
MLAB_RESUME=1 /root/labnet/mlab side-effect -s default
MLAB_RESUME=1 /root/labnet/mlab verify -s default
```

Lint with `yamllint .` and `ansible-lint` (configured by [`.yamllint`](.yamllint) and
[`.ansible-lint`](.ansible-lint)). There is no CI; run static lint checks locally and run the
scenario only through `mlab` on the control machine.

Not covered by the scenario: settings preflight must refuse, each in its own check (the removed
`preflight` container scenario); fapolicyd trust entries (needs fapolicyd running); and the
Ubuntu guest path with ufw (the removed `kvm-ubuntu*` scenarios), and the firewalld rules on
EL (the current lab templates ship without firewalld, so verify skips those assertions; the
ufw rules are no longer tested either).

## Role layout

```
├── defaults/main.yml
├── vars/main.yml
├── meta/main.yml
├── files/ansible-keepalived-check   # tcp / http(s) health check helper
├── tasks/
│   ├── main.yml
│   ├── facts.yml                # resolves instances, group members, priorities, peers
│   ├── preflight.yml            # per host, then across hosts
│   ├── install.yml
│   ├── system.yml               # script user, helper, sysctl, firewalld or ufw
│   ├── fapolicyd.yml
│   ├── configure.yml            # daemon options, keepalived.conf (config-tested)
│   ├── service.yml
│   └── wait_ready.yml           # VIP ownership plus protocol-aware health
├── templates/
├── examples/
└── molecule/                   # the lab default scenario
```

## Related roles

- [ansible-role-kibana](https://github.com/jmaughmer/ansible-role-kibana), [ansible-role-logstash](https://github.com/jmaughmer/ansible-role-logstash) and [ansible-role-elastic-fleet](https://github.com/jmaughmer/ansible-role-elastic-fleet): the services behind the addresses.
- [ansible-role-elastic-tls](https://github.com/jmaughmer/ansible-role-elastic-tls): issues certificates that name the addresses.
- [ansible-elastic-stack](https://github.com/jmaughmer/ansible-elastic-stack): the site playbook that runs them all.

## License

MIT
