# Architecture

## Why NFQUEUE and not AF_PACKET

Suricata can sit inline in two ways.

**AF_PACKET inline** copies packets between a *pair* of interfaces in user space, like a
transparent bridge. It takes them at layer 2, before the kernel routes, filters or translates them.
That is the wrong place on this router:

- The router has one trunk with four VLANs plus a WAN. There is no pair of ports to bridge.
- Bridging `wan0` to `lan0` would bypass routing, NAT and nftables.
- Taps on both sides would see each flow twice, once before and once after NAT. On `wan0` every
  client looks like the public address, so an alert cannot name the infected machine.
- It fails closed. When Suricata stops, the copy stops, and so does the internet.

**NFQUEUE** is a verdict step inside netfilter. The kernel routes and filters as usual and asks
Suricata only about packets that the firewall has already accepted:

```
prerouting ─ ban/feed sets ─ conntrack ─ de-NAT ─ routing
                                                    │
forward, priority 0     zone policy: drop ──────────┤──▶ gone, no Suricata CPU spent
                                                    │ accept
forward, priority 10    queue flags bypass ─────────┤──▶ Suricata ──▶ accept / drop / accept+mark
forward, priority 20    save mark to conntrack ─────┤
postrouting             masquerade ─────────────────▶
```

- Suricata sees internal client addresses in both directions, because `forward` runs after de-NAT
  and before masquerade.
- With `bypass`, no listener means "accept".
- The cost is a kernel to user-space round trip per packet. **Bypass** pays for that: after the TLS
  handshake, or after 1 MiB of a stream, Suricata marks the flow and the kernel stops queueing it.
  In the VM test a 60 MB download took about 1,000 queued and 45,000 bypassed packets.

### What gets inspected

- Everything that crosses the WAN, and everything to or from IoT, OOB and VPN.
- Client DNS. Clients ask Unbound on the router, so their queries reach the `input` hook and never
  `forward`. The `ips_dns_*` chains queue them; otherwise every DNS rule would be blind.
- Not Main↔Lab, by default. Inspecting a 10GbE NAS path would use every core. Set
  `IPS_EAST_WEST=yes` if you want it.
- Not traffic inside one VLAN. The switch handles it, and it never reaches the router.

### Fail-open is a choice

A home router should keep working when its IPS does not. The price is that traffic is uninspected
during an outage, and that someone who can overload Suricata can get past it. nftables is never
fail-open. Three Suricata defaults would break this and are overridden: `exception-policy` and
`stream.midstream-policy` (both drop flows in IPS mode) and `stream.drop-invalid`.

## Offloads

GRO, LRO, TSO and GSO are off on `wan0` and `lan0`. LRO must be off on any router. For the others,
the kernel splits merged packets before NFQUEUE hands them over, so turning them off is about
exact packet visibility and predictable conntrack behavior more than about correctness.
It costs CPU: at multi-gig speeds this is the first setting to measure. To try GRO, remove `gro`
from `/usr/local/sbin/fwall-offload` and compare softirq load and queue overflow (below).

## Sizing

Nothing here was benchmarked on real hardware. Expect routing alone to reach multi-gig on an
i5-T or N305, and expect *uncached, un-bypassed* inspection to be far slower. The speed of a single
flow is limited by one core. Watch the `suricata-overload` alert after cutover.
The kernel does not count packets that a full fail-open queue lets through: its "dropped" columns stay 0.
`fwall-health` therefore compares the `ips_queued` counter with the packets the queues took in. With GRO
on, that comparison undercounts. If it fires, in this order:
add cores to `SURICATA_CPUS`, disable rule categories you do not need, then lower
`stream.reassembly.depth`.

| | i5-T (6+ P-cores) | N305 (8 E-cores) | N150 (4 E-cores) |
|---|---|---|---|
| `SURICATA_CPUS` | `1,2,3,4` | `1,2,3,4,5` | `1,2,3` |

Core 0 stays free for management threads. On CPUs with Hyper-Threading use one logical CPU per
physical core: `lscpu -e=CPU,CORE`.

Memory ceilings: Suricata 8 GB (hard cap, about 4 GB from its own limits), conntrack about 330 MB,
Unbound about 700 MB with a full cache, Vector 512 MB.

## IPv6

Many ISP gateways receive a larger block but delegate single /64s, one per request. `systemd-networkd`
makes one request per interface, so one VLAN can have IPv6, and that is Main. The other VLANs are IPv4
only, which also keeps IoT simpler to contain. Several /64s would need another DHCPv6 client (for
example `dhcpcd` with several `ia_pd` lines) running beside networkd.

The WAN port expects plain 1500-byte Ethernet with DHCP. PPPoE is not supported. MSS clamping is on because
of WireGuard.

## WiFi as WAN

Only for trying the router. `wpa_supplicant` runs in `fwall-wifi.service`, because networkd cannot join WiFi.
Its whole configuration is one systemd credential, encrypted with the machine's key and decrypted into
private memory at start, so no file on disk holds the password in clear. The unit skips itself while the
WAN card is not a WiFi card, for example between a deploy and the reboot that renames the cards.

`LAN_UNTAGGED_MAIN=yes` moves Main from `lan0.10` to `lan0` itself. It also opens SSH (keys only) to all of
Main, because such a machine may have neither an OOB network nor an emergency port.

`ISP_GW_IP` matters more here: it is the only private address the firewall accepts on the WAN side.

## The management port

`mgmt0` never appears in the forward chain, in Kea or in the router advertisements, so it cannot serve or
connect the network it is plugged into. Its anti-spoofing rule asks the port's own routes, because its
network is not known in advance. Its routes have the worst metric: when addresses collide, WAN and VLANs win.

Without a LAN card, `lan0` is a dummy device. Everything else runs unchanged on top of it.

## Threat feeds: what changed

- **SSLBL IP rules** were discontinued in January 2025 and the certificate rules stopped updating in
  June 2025, so they are not used.
- **Feodo Tracker** still exists but held five addresses when this was written. It is loaded, at no cost.
- **Spamhaus DROP** (IPv4 and IPv6) does the useful work in the nftables feed sets, before conntrack.
- **ET Open** contains the botnet C2, compromised-host and DShield lists as Suricata rules.

## Software choices

- **Suricata 8 from the OISF PPA.** Suricata 7 is end of life. Ubuntu 26.04 ships 8.0.3 in
  *universe*, which had no update when this was written, although 8.0.7 fixed many security
  issues. The PPA is pinned so it can supply only Suricata packages.
- **Vector** instead of Promtail, which reached end of life in March 2026.
- **`fwall-metrics`** instead of `suricata_exporter`, which has no Ubuntu package.
- **`fwall-responder`** instead of CrowdSec. Ubuntu packages CrowdSec 1.4.6, which is years old,
  and nothing on this router faces the internet for CrowdSec to watch.
- **No flowtable offload.** It would skip the `forward` hook, and Suricata with it.

## Changes made by Ansible

The role runs a deploy as a transaction: `fwall-transaction.service` on the router, one new login, then confirm.

- **The router decides, not the controller.** If the controller, its connection or its power is gone, nobody has to
  come back to undo a change.
- **fwall's own timers come first** (120 s). The service only adds what they do not cover: SSH, DNS and other files, which
  a deploy by hand applies without asking.
- **No rules from outside.** The zone matrix stays the only source of the firewall. The role checks a wanted
  connection against it and adds nothing.
- **Alternative not taken:** confirm in the same SSH session. Established connections always pass, so that proves nothing.
- **Revisit** if fwall gets per-host rules, or if `install.sh deploy` learns to undo all its files by itself.
