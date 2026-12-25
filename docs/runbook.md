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
- [ ] Only without `setup`, which shows them: read the permanent MAC addresses:
      `for n in /sys/class/net/e*; do ethtool -P $(basename $n); done`
      To see which port is which: `sudo ethtool --identify <nic>` blinks its LED.

## 3. Configure and install

```bash
git clone https://github.com/realsystem/fwall && cd fwall
sudo ./install.sh setup
```

`setup` asks for every setting, then shows a summary where any section can be changed. After that it

1. asks for an SSH key if the machine has none: a GitHub user name, a pasted public key, or it waits while
   you run `ssh-copy-id`,
2. writes `config.env`; an older one is kept as `config.env.<time>.bak`,
3. runs `check`, which lists all problems at once with the commands that fix them,
4. offers to run `install`, or `deploy` on a machine that is already a router.

Ctrl-C before the summary is accepted leaves without changes. To edit the file by hand instead:
`cp config.env.example config.env`, then run `check` and `install` yourself.

What `install` does, in order:

1. Checks the OS, NIC MACs, CPU cores, SSH key and disk space.
2. Installs packages without starting them.
3. Validates every rendered config with its own daemon. Any failure stops here.
4. Backs up replaced files to `/var/backups/fwall/`, then copies the new ones.
5. Disables netplan and cloud-init networking (files are kept in the backup).
6. Enables the services, downloads rules (alert-only) and rebuilds the initramfs.

The live network does not change until you reboot.

### The management port on an existing network

Usually the onboard port. In `setup`, choose it as management port and answer `2`: a network that already
has a router. After the reboot it is called `mgmt0` and

- is an ordinary client there: an address by DHCP, often the same one as before, plus the fixed
  `192.168.254.1` for a laptop plugged in directly,
- accepts SSH (keys only) and ping from that network, and nothing else,
- **hands out nothing:** no DHCP, no DNS, no IPv6 announcements, and it forwards no traffic,
- takes no route or DNS server from there, so SSH works from that network itself, not from behind its router.

That network must not use the same addresses as the WAN or a VLAN. If it does, only the management port
stops working. After the cutover the old network is gone: put the port into OOB, or answer `1`.

**When a port changes from LAN to management**, it hands out addresses until the reboot. Keep its cable out
of your network until then.

`setup` also accepts `none` for the LAN card, if it has not arrived. The router then runs, reachable over the
management port, and serves no one.

### Making the LAN port an ordinary DHCP client for a while

For example to download something when no WAN card works. Until the next reboot the machine is then not a
router: it has no firewall, forwards nothing and serves nothing. At the monitor, **with the cable unplugged**:

```bash
sudo systemctl stop kea-dhcp4-server fwall-health.timer
sudo nft destroy table inet fwall
sudo sysctl -w net.ipv4.ip_forward=0 net.ipv6.conf.all.forwarding=0
printf '[Match]\nName=lan0\n[Network]\nDHCP=ipv4\nIPv6AcceptRA=no\n' | sudo tee /run/systemd/network/05-client.network
sudo networkctl reload
systemctl is-active kea-dhcp4-server      # must say: inactive
```

Then plug the cable into the existing network. **Unplug it again before `deploy` or a reboot:** both bring the
DHCP server back.

### Trying it with WiFi as WAN

For a test before the real cards arrive, a machine with one Ethernet port and a WiFi card is enough. In
`setup`, choose the WiFi card as WAN, pick the network, enter its password, choose the Ethernet port as LAN
and answer `2` (a computer or a plain switch) for the other end of the cable.

- `setup` connects for a moment to test the password, asks that network for its router (`ISP_GW_IP`), and
  disconnects. The WiFi card then stays down until the reboot. That is normal.
- The password is tried at once if the card is not in use, then stored encrypted in
  `/etc/fwall/wifi.cred`. The key is this machine's own (`/var/lib/systemd/credential.secret`), so a copied
  file or a backup of it is useless elsewhere. It does not protect against root on this machine, or against
  someone who has the whole disk, unless the disk is encrypted.
- **Unplug the LAN port from your home network before the reboot.** The router serves DHCP on it.
- Main is untagged, and SSH with a key is open to all of Main, because there is no emergency port.
- Not a performance test: WiFi is the bottleneck, and the ISP gateway's passthrough mode is not involved. WireGuard
  cannot be reached from outside.
- DHCP on an untagged Main can also answer devices in tagged VLANs. Do not mix the two beyond a test.

Order of events:

1. Keep the Ethernet cable in the home network during `install`: the packages come through it.
2. When it says "done", unplug that cable, then `sudo reboot`.
3. Connect a computer to the port, turn off the computer's own WiFi, and `ssh you@10.10.10.1`.
4. The cards are now called `wan0` (WiFi) and `lan0` (Ethernet). Check:

   ```bash
   ip -br a                  # wan0 has an address of the WiFi network, lan0 has 10.10.10.1
   sudo fwall-fw status      # boot state: ok
   sudo fwall-ips status     # mode ids, service active
   systemctl --failed        # empty
   ```
5. Self-test, from the computer: `curl http://example.com/fwall-ips-selftest`. Then on the router,
   `sudo fwall-ips report 1` lists "FWALL self-test". The web page itself may say "not found".

No internet? `journalctl -u fwall-wifi -b`. A `siem DOWN` alert is expected while there is no log server.
To give up the test: `sudo ./install.sh restore`, reboot, and plug the cable back into the home network.

### From the WiFi test to the real cards

Work at the **monitor and keyboard**: the LAN port stops being a plain port, so an SSH login over it ends.

1. Shut down, put the cards in, start, and run `sudo ./install.sh setup`.
2. Change section 1: WAN, LAN (now answer `1`, a switch trunk) and the management port. Then section 3:
   the address of the ISP gateway. Section 8 if the CPU changed.
3. Accept, and answer `y` to deploy. The stored WiFi password is deleted.
4. Keep the network change, and load the firewall that belongs to it. **Both are needed before the reboot**:
   an unconfirmed network change is undone at boot, and the old firewall does not know the VLAN of Main.

   ```bash
   sudo fwall-net confirm        # within 120 s of the deploy
   sudo fwall-fw apply && sudo fwall-fw confirm
   sudo reboot
   ```
5. Continue with section 4. The emergency port works whatever the switch does.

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

## 6. ISP gateway

The router should get the public address itself. Most ISP gateways can do that; the setting is called *IP
passthrough*, *bridge mode* or *DMZ+*. If yours is a plain modem, skip this section. Open the gateway's
own page (`ISP_GW_IP`) and write down or photograph the current settings first. Menu names differ.

- [ ] **Passthrough or bridge mode** on. If it asks for a device, choose a fixed MAC address: `WAN_MAC`. Set
      a short lease time, for example 10 minutes, if there is one.
- [ ] **Its firewall off:** packet filters, flood protection and "advanced" protections. They can break
      inbound IPv6 replies and WireGuard.
- [ ] **Old port forwards** deleted.
- [ ] **Its WiFi** off, guest network included.
- [ ] **IPv6** on, with DHCPv6 *prefix delegation*, if you want IPv6 on Main.
- [ ] **Its own LAN** must not overlap your VLANs (`render.py` checks this against `ISP_GW_IP`).
- [ ] Restart the gateway.

Some gateways keep their own session table even in passthrough mode. If many connections stall while the
router looks healthy, look for a NAT or session table in the gateway's diagnostics.

## 7. Cutover

1. Note a time by which you roll back if it is not working, for example 30 minutes from now.
2. Move the ISP cable to `wan0`. Connect the switch trunk to `lan0`.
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

If `wan0` gets a private address such as `192.168.1.x`, passthrough is not active: check the MAC, restart the gateway, then run
`sudo networkctl reconfigure wan0`.

## 8. Roll back

| Situation | Do |
|---|---|
| Firewall change was wrong | Wait 60 s, or `sudo fwall-fw rollback` |
| Network change was wrong | Wait 120 s, or `sudo fwall-net rollback`, or power-cycle |
| The whole installation was a mistake | `sudo ./install.sh restore` right after `install`, then reboot. netplan is back |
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
