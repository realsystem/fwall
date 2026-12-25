# Operations

## From IDS to IPS

The router starts in IDS mode. Traffic already goes through the queue, so you are testing the real
data path, but no rule can drop anything.

1. **Burn-in, 2 to 4 weeks.** Use everything you normally use: game consoles, work VPN, TV, backups.
2. **Review weekly.** `sudo fwall-ips report` lists what fired and marks what IPS mode would block:

   ```
        41  alert       2013504    ET INFO GNU/Linux APT User-Agent Outbound …
         3  WOULD-DROP  2027865    ET MALWARE …
   ```

   For each `WOULD-DROP`, decide whether it is an attack or a false positive. Put false positives in
   `rootfs/etc/suricata/update/disable.conf` (whole rule) or `threshold.config` (one host), then
   run `sudo ./install.sh deploy`.
3. **Switch** after a week with no false `WOULD-DROP`: `sudo fwall-ips mode ips`.
4. **Widen slowly.** `rootfs/etc/suricata/update/drop-ips.conf` starts with malware, C2, phishing and
   reputation lists, plus rules marked high-confidence *and* major. Add one category at a time.
5. **Back out** at any time: `sudo fwall-ips mode ids`. Suricata reloads without a restart.

Rules update nightly. A new set is tested before use. If the test fails, the old set stays.

### Automatic bans

In IPS mode `fwall-responder` bans an *external* address for 1 hour when a severity 1, high-confidence
rule fires. Internal networks, your WAN address and `/etc/fwall/ban-allow.txt` are never banned. It
stops at 60 bans per hour, because more than that means a bad rule. In IDS mode it only reports whom
it would ban. A ban on a CDN address can break unrelated sites:

```bash
sudo fwall-ban list
sudo fwall-ban del 203.0.113.7
```

## Remote access

**WireGuard**

```bash
sudo fwall-wg add laptop 10.10.200.10 vpn.example.net > laptop.conf   # an address in WG_ADMIN_IPS
sudo fwall-wg add phone  10.10.200.20 vpn.example.net > phone.conf    # normal peer
sudo fwall-wg del phone
```

The config holds the only copy of the private key. Move it to the device and delete the file. The
AT&T address changes rarely but is not fixed, so use a dynamic-DNS name as the endpoint.

**Tailscale** (optional) needs no open port. Set `TAILSCALE_ENABLE=yes`, deploy, install the package
from <https://tailscale.com/download/linux>, then:

```bash
sudo tailscale up --netfilter-mode=off --accept-dns=false \
  --advertise-routes=10.10.10.0/24,10.10.20.0/24,10.10.99.0/24
```

`--netfilter-mode=off` matters: otherwise Tailscale inserts its own accept rules. Approve the routes in
the admin console, and restrict them with ACLs, because every tailnet user you let in gets SSH access to the router's login.

## DNS and DHCP

- **Fixed address:** add a reservation in `rootfs/etc/kea/kea-dhcp4.conf`, outside the pool.
- **Local name:** add a `local-data:` line in `rootfs/etc/unbound/unbound.conf.d/fwall.conf`.
- **Blocked by mistake:** `journalctl -u unbound | grep 'applied \[blocklist\]'` shows the name.
  To allow it, add above the existing `rpz:` section:

  ```
  rpz:
      name: "allow.fwall."
      zonefile: "/var/lib/unbound/allow.rpz"
  ```

  and put `good.example.com CNAME rpz-passthru.` into that file, after a `$ORIGIN allow.fwall.` line and
  an SOA record. The first matching zone wins.
- Devices with built-in DNS-over-HTTPS skip Unbound. IoT cannot, since it has no internet access.

## Changing the network

`install.sh deploy` applies changes to addresses, VLANs or WireGuard at once and undoes them after 120 s
unless you log in again and run `sudo fwall-net confirm`. Pulling the plug also undoes them.
Without such changes `setup` and `deploy` need no confirmation, except for the firewall.

The firewall refers to VLAN interfaces by name, so a new VLAN *ID* or subnet needs the new ruleset too.
Work from the emergency port, whose rules do not change:

```bash
sudo ./install.sh deploy && sudo fwall-fw apply
# from a new login, within 60 s:
sudo fwall-fw confirm && sudo fwall-net confirm
```

**WiFi as WAN** (test setups): the unit is `fwall-wifi`, the encrypted credentials are in
`/etc/fwall/wifi.cred`. For another network or password run `sudo ./install.sh setup` and change section 1.

## Logs and metrics

| What | Where on the router | Shipped as |
|---|---|---|
| Alerts, DNS, TLS, HTTP metadata | `/var/log/suricata/eve.json` | `source="suricata"` |
| Firewall drops | `journalctl -k -g NFT_DROP_` | `source="nftables"` |
| Service logs | `journalctl` | `source="service"` |
| Metrics | `:9100/metrics` | Prometheus scrape |

Useful Loki queries:

```logql
{source="suricata", kind="alert"} | json | alert_severity = 1
topk(10, sum by (src_ip) (count_over_time({source="nftables", kind="NFT_DROP_IOT"} | json [1h])))
{source="suricata", kind="dns"} | json | src_ip = "10.10.30.50"
```

Flow records stay on the router; to ship them, remove the filter in `vector.yaml`.

Logs leave the router as plain HTTP inside your Lab VLAN. If that VLAN is not trusted, put TLS and
authentication in front of the log server. For alerts, prefer a webhook that is not on the SIEM host.

`fwall-health` runs every minute and alerts when something goes down or recovers: WAN, LAN link,
firewall state, Suricata, Suricata overload, Unbound, Kea, Vector, SIEM, disk, conntrack, temperature.
Test the path with `sudo fwall-notify info "test"`. Nobody can report their own death, so set up the
`RouterDown` rule in `server/fwall-alerts.yml`.

## Commands

| Command | Purpose |
|---|---|
| `sudo ./install.sh setup` | Change settings by question and answer, then deploy |
| `fwall-fw status \| check \| apply \| confirm \| rollback` | Firewall changes |
| `fwall-net status \| confirm \| rollback` | Network changes made by `install.sh deploy` |
| `fwall-ips status \| report \| mode \| update \| test` | Suricata |
| `fwall-ban list \| add \| del \| flush` | Ban list |
| `fwall-wg list \| add \| del` | VPN peers |
| `sudo nft list ruleset`, `sudo conntrack -L` | Live state |
| `sudo tcpdump -ni lan0.30` | See one VLAN |
