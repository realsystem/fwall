# realsystem.fwall.router

Installs a fwall router, changes it, and checks it. The work is done by the repository's own `install.sh`; this role adds
the settings, the proof that a change works, and a memory of what is installed. Target: Ubuntu Server 26.04 on x86_64.

```yaml
- hosts: router
  become: true
  tasks:
    - ansible.builtin.include_role:
        name: realsystem.fwall.router
      vars:
        fwall_version: 0123456789abcdef0123456789abcdef01234567   # full commit SHA
        fwall_wan_mac: "02:00:00:00:00:01"      # on the machine: ethtool -P NIC
        fwall_lan_mac: "02:00:00:00:00:02"
        fwall_mgmt_mac: "02:00:00:00:00:03"
        fwall_mgmt_dhcp: true
        fwall_isp_gw_ip: 192.168.1.254
        fwall_admin_ips: [10.10.10.20]
        fwall_nvr_ip: 10.10.20.31
        fwall_siem_server_ip: 10.10.20.40
        fwall_prometheus_ip: 10.10.20.42
        fwall_accept_example_values: [siem_server_ip]   # there is no log server
        fwall_webhook_url: "{{ vault_webhook }}"
```

There is a `fwall_<lower case>` variable for every key of `config.env.example`, with the same default. All options, with
types: [`meta/argument_specs.yml`](meta/argument_specs.yml), or `ansible-doc -t role realsystem.fwall.router`.
Let Ansible log in **over the management port**: its firewall rules never change.

## How a change is kept

1. The router runs `install.sh deploy` and `fwall-fw apply` as a systemd service, so a lost connection does not stop it.
2. The role drops its SSH connection, logs in again, and checks services, firewall, addresses, internet, DNS, DNSSEC
   and DHCP.
3. Only then it runs `fwall-net confirm` and `fwall-fw confirm`, over the new login.

If anything fails, or Ansible is killed, nothing is confirmed. fwall's own timers undo a network or firewall change after
120 s, and the service then restores every other file of that deploy, `config.env`, the host name and the time zone. A change
without its own timer, such as SSH or DNS settings, is undone after 150 s. A power cut in the middle is undone at the next boot (`fwall-transaction-boot.service`). The role then fails and says why. The log is
`/var/lib/realsystem/fwall.last/log`. Not undone: a changed Vector package. The next successful run corrects it.

**A change that waits for confirmation at the start** is never confirmed by this role. It waits up to 200 s for it to end,
then refuses.

## First installation

It replaces the network setup and the firewall, and needs a reboot after which nothing rolls back. Read the
[runbook](../../../../docs/runbook.md) and have a console at hand.

- `fwall_allow_first_install: true` installs. The live network does not change yet, and the role reports that a reboot is needed.
- `fwall_allow_reboot: true` also reboots, then checks the router. It refuses if the current login comes in through the card
  that becomes the WAN.
- After the reboot the machine must answer at `ansible_host`. With `fwall_mgmt_dhcp`, reserve that address in the DHCP
  server of the network the management port is in.

On an installed router the role never reboots by itself. If a card changes its role, it prints `REBOOT NEEDED` and sets
`fwall_reboot_required`.

## Taking over a router that was installed by hand

The role uses `/opt/realsystem/fwall` and does not touch your clone. First compare your `config.env` with the variables. Secrets
are only shown as "set" or "different":

```yaml
- ansible.builtin.include_role:
    name: realsystem.fwall.router
    tasks_from: compare
  vars:
    fwall_compare_config: /home/me/fwall/config.env
```

With no differences, the first run changes neither network nor firewall. If any file would change, it stops and lists
them, unless `fwall_allow_adoption_changes` is true. fwall keeps **DHCP reservations, local DNS names and rule exceptions** in
files of the repository. If you edited those in your clone, put them in a fork and set `fwall_repo_url`, or they are lost.

IDS or IPS mode, VPN peers and keys, bans, leases and downloaded rules live on the router, and a deploy leaves them alone.

## Who may reach the router

fwall has a fixed [zone matrix](../../../../README.md#what-may-talk-to-what) and no list of single connections. So
`fwall_firewall_allow` creates **no rules**. The role checks that each entry is already allowed by the settings, such as
`fwall_admin_ips` for SSH, and otherwise fails and names the entry.

## Other entry points (`tasks_from`)

| | |
|---|---|
| `validate` | All input, cards, pending changes, access list. Read-only, no checkout. `main` starts with it |
| `verify` | Is the router working? Read-only. `main` ends with it |
| `compare` | An existing `config.env` against the variables |

`verify` fails when a service is down, the firewall is not loaded or not confirmed, the internet or DNSSEC does not work, a
bad signature is accepted, DHCP does not listen on a connected LAN, or `fwall-health` is old or reports something down.
Only a warning: a LAN without link, a log server that you declared missing, and the names in `fwall_verify_ignore`.
It asks for DHCP sockets, not for a lease; the tests do that from a real client.

`--check --diff` shows which settings, and on an installed version which files, would change. It never runs the installer.

## Tests

`ansible/tests/cases.sh` runs the role against a fresh machine and breaks it on purpose. `ansible/tests/vm.sh` does that in a
local VM, which is also what CI runs. Not tested: real 10GbE cards, WiFi as WAN, and opensearch through this role.
