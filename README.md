# fwall

An edge router, stateful firewall and inline IPS for a home network, behind any ISP gateway that hands
out an address by DHCP. Plain Ubuntu Server 26.04 LTS, `systemd-networkd`, `nftables` and Suricata, all
from this repo. No web GUI.

```
                      ┌───────────────────────────┐
ISP gateway ── WAN ───┤ nftables → Suricata (NFQ) ├─── LAN ── switch ─┬─ VLAN 10 Main
                      │ Unbound · Kea · chrony    │                   ├─ VLAN 20 Lab/Servers
management port ──────┤ WireGuard · Vector        │                   ├─ VLAN 30 IoT/Cameras
(SSH only)            └───────────────────────────┘                   └─ VLAN 99 OOB management
```

You choose which network card does what during `setup`; no interface name is fixed. A simple example,
a small box with one WiFi and one Ethernet card:

| Card | Chosen as | Connects to |
|---|---|---|
| `wlan0` | WAN | your existing WiFi |
| `eth0` | LAN | a computer or a plain switch |

With a third card, make it the management port. It accepts SSH and nothing else, and is safe to plug into
an existing network, unlike the LAN port, which hands out addresses.

After the reboot the chosen cards are called `wan0`, `lan0` and `mgmt0`, whatever they were before. The rest of the
documentation uses those names.

## Quick start

```bash
sudo apt install -y git ethtool
git clone https://github.com/realsystem/fwall && cd fwall
sudo ./install.sh setup              # asks for every setting, checks them, offers to install
# read docs/runbook.md, then reboot and move the cables
```

`setup` shows your network cards, takes your SSH key, and saves nothing until you accept its summary. Run
it again to change a setting. No spare cards yet? It can also use WiFi as WAN for a test, see
[the runbook](docs/runbook.md#trying-it-with-wifi-as-wan). By hand instead: `cp config.env.example config.env`, edit it,
then `sudo ./install.sh check` and `sudo ./install.sh install`.

Later changes: run `setup` again, or edit the repo or `config.env`, then

```bash
sudo ./install.sh deploy             # validates, copies, restarts only what changed
sudo fwall-net confirm               # only if deploy says so: keep a network change
sudo fwall-fw apply                  # firewall only: live, reverts in 60 s
sudo fwall-fw confirm                # from a NEW ssh login: keep it
```

| `install.sh` | What it does |
|---|---|
| `setup` | Asks for every setting, writes `config.env`, then offers `install` or `deploy` |
| `check` | Lists everything that needs fixing, with the commands to fix it. Installs nothing |
| `install` | First installation. The network changes at the next reboot |
| `deploy` | Applies changed settings to a running router |
| `restore` | Undoes the last deploy, or the installation (then reboot) |

**With Ansible:** the role [`realsystem.fwall.router`](ansible/collection/roles/router/README.md) wraps `install.sh`. It keeps a
change only after it has logged in again and seen the router work.

## Status

| Tested | Where |
|---|---|
| Firewall zones, DHCP, DNS, IPv6, IDS and IPS mode, fail-open, all rollbacks, WiFi as WAN | VM lab, `tests/vm` |
| `setup`, WiFi join, `install`, Suricata 8 from the PPA, 53,621 Emerging Threats rules loaded, IDS self-test | A real machine with WiFi as WAN, 2026-12-24 |
| **Not yet:** 10GbE cards, throughput, an ISP gateway in passthrough mode, the switch commands, IPS mode with the full rule set | |

## Placeholders

Files under `rootfs/` use `<NAME>` placeholders. `render.py` fills them from `config.env` and
refuses missing, unknown, overlapping or malformed values.

| Placeholder | Example | Meaning |
|---|---|---|
| `<HOSTNAME>` `<DOMAIN>` `<TIMEZONE>` | `fwall` `home.arpa` `America/Los_Angeles` | Identity and local DNS zone |
| `<WAN_IF>` / `<WAN_MAC>` | `wan0` | Port to the ISP gateway, pinned by MAC |
| `<WAN_TYPE>` | `ethernet` | `wifi` joins a WiFi network as WAN, for a test |
| `<LAN_SFP_IF>` / `<LAN_MAC>` | `lan0` | 10GbE trunk to the switch, pinned by MAC. Empty: no LAN card yet |
| `<LAN_UNTAGGED_MAIN>` | `no` | `yes`: Main is untagged on the LAN port, so a PC or plain switch works |
| `<MGMT_MAC>` | empty | Spare copper port for management, SSH only. **Recommended** |
| `<MGMT_DHCP>` | `no` | `yes`: that port is plugged into an existing network and also takes an address there |
| `<ISP_GW_IP>` | `192.168.1.254` | The ISP gateway's own page, reachable from Main. With WiFi as WAN: that network's router |
| `<MAIN_VLAN>` `<LAB_VLAN>` `<IOT_VLAN>` `<OOB_VLAN>` | `10` `20` `30` `99` | VLAN IDs |
| `<…_GW_CIDR>` `<…_POOL>` | `10.10.10.1/24` | Router address and DHCP pool per VLAN |
| `<ADMIN_IPS>` | `10.10.10.10,10.10.10.11` | Main hosts allowed to SSH in and reach OOB |
| `<NVR_IP>` | `10.10.20.30` | Camera recorder |
| `<SIEM_SERVER_IP>` `<SIEM_TYPE>` `<SIEM_PORT>` | `10.10.20.40` `loki` `3100` | Log target, `loki` or `opensearch` |
| `<PROMETHEUS_IP>` | `10.10.20.41` | The only host allowed to scrape metrics |
| `<WEBHOOK_URL>` | empty | Alert webhook (Slack, Discord, or generic JSON) |
| `<WG_ENABLE>` `<WG_PORT>` `<WG_GW_CIDR>` `<WG_ADMIN_IPS>` | `yes` `51820` `10.10.200.1/24` | WireGuard |
| `<TAILSCALE_ENABLE>` | `no` | Accept traffic from `tailscale0` |
| `<SURICATA_SOURCE>` | `ppa` | `ppa` (OISF stable) or `archive` (Ubuntu universe) |
| `<SURICATA_CPUS>` | `1,2,3` | Physical cores for inspection, one queue each |
| `<IPS_EAST_WEST>` | `no` | Also inspect Main↔Lab |
| `<DNS_BLOCKLIST_URL>` | HaGeZi Pro (RPZ) | DNS blocklist |
| `<VECTOR_VERSION>` `<VECTOR_SHA256>` | `0.63.0` | Pinned log shipper package |

`render.py` derives the rest, such as `<MAIN_IF>`, `<MAIN_NET>`, `<HOME_NETS>` and `<NFT_QUEUES>`.

## What may talk to what

| from ↓ to → | WAN | Main | Lab | IoT | OOB | Router |
|---|---|---|---|---|---|---|
| **WAN** | – | no | no | no | no | WireGuard only |
| **Main** | yes | – | yes | yes | admins, listed ports | DNS NTP DHCP; SSH for admins |
| **Lab** | yes | no | – | NVR → cameras | Prometheus → exporters | DNS NTP DHCP; metrics for Prometheus |
| **IoT** | no | no | camera → NVR video | – | no | DNS NTP DHCP |
| **OOB** | no | no | no | no | – | DNS NTP DHCP SSH |
| **WireGuard** | yes | yes | yes | admins | admins | DNS NTP; SSH for admins |

Replies to allowed connections always pass. `tests/vm/matrix.py` checks this table with real connections.

## When things break

| Failure | What happens |
|---|---|
| Suricata crashes, is stopped or updating | Kernel accepts packets directly (`queue flags bypass`) |
| Suricata too slow | Overflow is accepted, not dropped (`fail-open: yes`), and `fwall-health` alerts |
| Suricata hangs | Watchdog kills it within seconds, then it restarts |
| Out of memory | Vector and Suricata die first; DNS and DHCP last |
| Bad firewall change | Reverts by itself unless confirmed from a new login |
| `/etc/nftables.conf` broken at boot | Last confirmed ruleset, then a built-in emergency ruleset |
| Bad network change | Reverts after 120 s, or at the next boot, unless confirmed |
| Disk filling | Log sizes are capped; at 95% old IDS logs are deleted and a 256 MB reserve is freed |
| SIEM down | Vector buffers up to 1 GB on disk, then drops new events |
| Webhook down | Alerts queue on disk and are sent later |
| WAN down | Local routing, DNS for local names and DHCP keep working; alert sent |
| Kernel hang or panic | Hardware watchdog or panic timer reboots the box |
| Switch or VLANs broken | Plug a laptop into the emergency port |

## Layout

| Path | Content |
|---|---|
| `config.env.example`, `configure.py`, `wifi.py`, `render.py`, `install.sh` | Settings, guided setup, templating, installation |
| `rootfs/` | Every file as it lands on the router |
| `server/` | Prometheus scrape config and alert rules |
| `ansible/` | Ansible collection, example playbook and its tests |
| `docs/architecture.md` | Design decisions, including NFQUEUE versus AF_PACKET |
| `docs/runbook.md` | Installation, ISP gateway settings, cutover, rollback |
| `docs/operations.md` | IDS→IPS switch, VPN, DNS, logs, commands, tuning |
| `tests/` | Static checks, and a two-VM lab that tests the installed router |

## License

Apache License 2.0, see [LICENSE](LICENSE).
