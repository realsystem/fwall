# Installation, cutover and rollback

Plan about 2 hours, of which 10 minutes are without internet. Keep the old router unchanged until
the new one has run for a week.

## 1. Prepare the hardware

- [ ] In the BIOS: "Restore on AC power loss" = on, watchdog on if offered.
- [ ] Serial console or keyboard and monitor at hand. The installer enables `ttyS0` at 115200.
      A box without a serial port needs a monitor.
- [ ] A spare copper NIC for the emergency port. Label it.
- [ ] Intel X520 (`ixgbe`) cards refuse non-Intel SFP+ modules. If yours is not Intel-coded:
      `echo 'options ixgbe allow_unsupported_sfp=1' | sudo tee /etc/modprobe.d/ixgbe.conf`

## 2. Install the OS

Ubuntu Server 26.04 LTS, minimized, whole NVMe disk, OpenSSH on, no snaps. Then:

- [ ] `sudo apt install -y git ethtool`
- [ ] Install your SSH **public key** for your user. The installer stops without one, because it turns
      password logins off. From your computer: `ssh-copy-id you@<router>`.
- [ ] Connect any port to the *old* network, for package downloads.
- [ ] Read the permanent MAC addresses:
      `for n in /sys/class/net/e*; do ethtool -P $(basename $n); done`
      To see which port is which: `sudo ethtool --identify <nic>` blinks its LED.

## 3. Configure and install

```bash
git clone https://github.com/realsystem/fwall && cd fwall
sudo ./install.sh setup
```

`setup` asks for every setting, writes `config.env`, runs `check` and offers to run `install`. To edit
the file by hand instead: `cp config.env.example config.env`, then run `check` and `install` yourself.

What `install` does, in order:

1. Checks the OS, NIC MACs, CPU cores, SSH key and disk space.
2. Installs packages without starting them.
3. Validates every rendered config with its own daemon. Any failure stops here.
4. Backs up replaced files to `/var/backups/fwall/`, then copies the new ones.
5. Disables netplan and cloud-init networking (files are kept in the backup).
6. Enables the services, downloads rules (alert-only) and rebuilds the initramfs.

The live network does not change until you reboot.

### Trying it with WiFi as WAN

For a test before the real cards arrive, a machine with one Ethernet port and a WiFi card is enough. In
`setup`, choose the WiFi card as WAN, pick the network, enter its password, choose the Ethernet port as LAN
and answer `2` (a computer or a plain switch) for the other end of the cable.

- The password is tried at once if the card is not in use, then stored encrypted in
  `/etc/fwall/wifi.cred`. The key is this machine's own (`/var/lib/systemd/credential.secret`), so a copied
  file or a backup of it is useless elsewhere. It does not protect against root on this machine, or against
  someone who has the whole disk, unless the disk is encrypted.
- **Unplug the LAN port from your home network before the reboot.** The router serves DHCP on it.
- Main is untagged, and SSH with a key is open to all of Main, because there is no emergency port.
- Not a performance test: WiFi is the bottleneck, and the AT&T passthrough is not involved. WireGuard
  cannot be reached from outside.
- DHCP on an untagged Main can also answer devices in tagged VLANs. Do not mix the two beyond a test.

When the cards are in, run `setup` again, change section 1, deploy, and reboot.

## 4. Bench test before cutover

- [ ] Give your admin workstation the address in `ADMIN_IPS`: static, or a reservation in
      `rootfs/etc/kea/kea-dhcp4.conf`. It must lie outside the DHCP pool.
- [ ] Reboot with WAN and LAN **unplugged**. Connect a laptop to the emergency port with address
      `192.168.254.2/24` and run `ssh you@192.168.254.1`.
- [ ] `systemctl --failed` is empty. `fwall-fw status` says `boot state: ok`.
- [ ] `ethtool -P wan0`, `ethtool -P lan0`: names match the right ports.
- [ ] `sudo reboot` once more over SSH, to prove that it comes back without help.

## 5. Prepare the switch (PowerConnect 8132)

```
configure
vlan 10,20,30,99,4000
exit
interface tengigabitethernet 1/0/1
description "fwall lan0"
switchport mode trunk
switchport trunk allowed vlan 10,20,30,99
switchport trunk native vlan 4000
spanning-tree portfast
exit
```

- [ ] VLAN 4000 is an unused native VLAN, so untagged frames lead nowhere. Assign no port to it.
- [ ] The switch's own management address belongs in VLAN 99.
- [ ] Do not save (`copy running-config startup-config`) until the cutover works. Then a power
      cycle is your rollback for the switch.

Syntax can differ between firmware versions. Check with `show interfaces switchport`.

## 6. AT&T gateway (BGW320 / BGW210)

Open `http://192.168.1.254`; the access code is on the gateway's label. Write down or photograph
the current settings first.

- [ ] **Firewall → IP Passthrough**: Allocation Mode *Passthrough*, Passthrough Mode *DHCPS-fixed*,
      Fixed MAC address = `WAN_MAC`. Lease time 10 minutes.
- [ ] **Firewall → Packet Filter**: *Disable Packet Filters*.
- [ ] **Firewall → Firewall Advanced**: turn everything off. "Reflexive ACL" breaks inbound IPv6 replies
      on some firmware, and flood protection breaks WireGuard under load.
- [ ] **Firewall → NAT/Gaming**: delete old port forwards.
- [ ] **Home Network → Wi-Fi**: 2.4 GHz, 5 GHz and guest *off*.
- [ ] **Home Network → IPv6**: IPv6 on, DHCPv6 on, *DHCPv6 Prefix Delegation* on.
- [ ] **Home Network → Subnets & DHCP**: the LAN must not overlap your VLANs (`render.py` checks
      this against `ATT_GW_IP`).
- [ ] Restart the gateway.

The gateway keeps its own session table even in passthrough mode. If many connections stall while
the router looks healthy, check **Diagnostics → NAT Table**.

## 7. Cutover

1. Note a time by which you roll back if it is not working, for example 30 minutes from now.
2. Move the AT&T cable to `wan0`. Connect the switch trunk to `lan0`.
3. Power off the old router, so there is only one DHCP server.
4. On the router:

   ```bash
   ip -br a                    # wan0 has a PUBLIC address, not 192.168.1.x
   sudo fwall-ips status       # mode ids, one line per queue
   dig @127.0.0.1 debian.org +dnssec | grep flags    # "ad" = DNSSEC works
   ```

5. From a client in each VLAN, after renewing its lease:

   | Check | Expect |
   |---|---|
   | Main: browse, `ping 10.10.20.x` | works |
   | Main, admin host: `ssh` to the router and to an OOB device | works |
   | Main, other host: `ssh` to the router | refused at once |
   | IoT: `ping 1.1.1.1` | fails |
   | Cameras visible in the NVR | yes |
   | `curl http://example.com/fwall-ips-selftest`, then `sudo fwall-ips report 1` | alert listed |

6. **Prove fail-open** once: start a long download on a client, then run `sudo fwall-ips test`. It
   stops Suricata for 20 seconds. The download must not stop.
7. **Prove the dead-man's switch** once: `sudo fwall-fw apply` and do *not* confirm. After 60 seconds
   `sudo fwall-fw status` shows no pending change.
8. Save the switch config.

If `wan0` gets `192.168.1.x`, passthrough is not active: check the MAC, restart the gateway, then run
`sudo networkctl reconfigure wan0`.

## 8. Roll back

| Situation | Do |
|---|---|
| Firewall change was wrong | Wait 60 s, or `sudo fwall-fw rollback` |
| Network change was wrong | Wait 120 s, or `sudo fwall-net rollback`, or power-cycle |
| Another config change was wrong | `sudo ./install.sh restore` (undoes the last deploy and restarts what it touched) |
| Locked out of Main | SSH from OOB, then the emergency port, then the serial console |
| Suricata blocks something it should not | `sudo fwall-ips mode ids` (instant), or `sudo systemctl stop suricata` |
| Suricata is suspected of anything | `sudo systemctl stop suricata`. Traffic continues, uninspected |
| The new router is a failure | Power it off, reconnect the old one, set the passthrough MAC to the old router's, restart the gateway |

From the console, when nothing else works:

```bash
sudo nft -f /etc/fwall/emergency.nft
```

## Upgrades

Security updates install by themselves, but the router never reboots on its own. Once a month:

```bash
sudo apt update && sudo apt full-upgrade
sudo fwall-ips test
sudo reboot
```
