# Changelog

## Unreleased

### Upgrade notes (action needed)

- **Configuration changes now bounce keepalived through handlers.** `configure.yml` notifies `restart keepalived` / `reload keepalived` instead of restarting the service mid-play, so a host restarts once at the end of the play rather than flapping VIP ownership between tasks.
- **`fapolicyd` trust moved to the trust.d drop-in format.** The helper is registered as a `<path> <size> <sha256>` line in `/etc/fapolicyd/trust.d/ansible-keepalived` (`keepalived_fapolicyd_trust_file`) instead of `fapolicyd-cli --file add`, and `fapolicyd-cli --update` runs only when that file changed.
- **Peers must agree on VRRP timing and mode.** The cross-host check now compares `advert_int`, `vrrp_version` and unicast settings in addition to virtual router IDs, and VRRPv2 requires a whole-number `advert_int` ≥ 1. Mixed groups that used to start and desync now fail preflight.

### Added

- Preflight validates router-id characters (no characters that break VRRP config syntax), that `keepalived_manage_firewall` and `keepalived_allow_limit` are true/false, and that `keepalived_fapolicyd_trust_file` names a safe file.
- IPv6 unicast sources skip addresses owned by the host's own VIPs, so a VIP-first interface listing no longer sends unicast adverts sourced from the floating address.
- `examples/requirements.yml` lists `community.general`.

### Fixed

- Interface facts for VLAN interfaces (`eth0.100`) resolved correctly; dots in device names are now normalised like colons and dashes, so `bind`-style fact lookups no longer crash on `ansible_facts['eth0.100']`.
- A check with `ca_path: null` no longer renders `ca_path None` into `keepalived.conf`; preflight accepts null or string and the template omits empty values.
- Turning `keepalived_nonlocal_bind` off removes `/etc/sysctl.d/90-keepalived.conf`, and the IPv6 sysctl is written only when the host has IPv6. Values are written as strings (`value: "1"`).
- Non-mapping entries in `keepalived_instances` are filtered before use, so preflight reports them instead of crashing on attribute access.
- Molecule: `prepare.yml` detects the default-route interface dynamically, guards `nmcli` when absent, and skips `dnf makecache` on apt-based guests; the side-effect wait retries instead of failing on first probe; `verify.yml` asserts the VRRP protocol and allowed source are in firewalld's permanent config.
- The check helper quotes `$2` after a flag (`-- `), so an argument starting with `-` cannot be eaten as an option, and the Debian install adds `curl` when any check is `http`/`https`.
- README documents binding directly to the VIP and the readiness-wait behaviour for extra `global_defs`.
