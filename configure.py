#!/usr/bin/env python3
"""Asks for everything the router needs and writes config.env.

Run it through `sudo ./install.sh setup`. Nothing is written before the summary is
accepted, and Ctrl-C leaves at any point. Run it again to change answers: the
current config.env supplies the defaults. render.py stays the only judge of what
is valid.
"""
import ipaddress as ip
import getpass
import json
import os
import pathlib
import pwd
import re
import shutil
import subprocess
import sys
import time
import urllib.request

import render
import wifi

ROOT = pathlib.Path(__file__).resolve().parent
CONF = ROOT / "config.env"
EXAMPLE = ROOT / "config.env.example"
INSTALLED = pathlib.Path("/var/lib/fwall/manifest")
ZONES = {"MAIN": "Main LAN (computers, phones)", "LAB": "Lab (servers, NAS, recorder)",
         "IOT": "IoT (cameras, smart devices; no internet)", "OOB": "OOB (switch and server management)"}


# --- Asking ---------------------------------------------------------------------
def say(*lines):
    for line in lines or ("",):
        print(line)


def ask(text, default="", valid=None, optional=False):
    """valid(answer) returns the value to store, or raises ValueError with the reason."""
    while True:
        a = input(f"  {text}{f' [{default}]' if default else ''}: ").strip() or default
        if a == "-" and optional:
            return ""
        if not a:
            if optional:
                return ""
            say("    An answer is needed.")
            continue
        try:
            return valid(a) if valid else a
        except ValueError as e:
            say(f"    {e}")


def yes(text, default):
    while True:
        a = input(f"  {text} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
        if a in ("", "y", "yes", "n", "no"):
            return default if not a else a[0] == "y"
        say("    Please answer y or n.")


def pattern(rx, why):
    def check(a):
        if not re.fullmatch(rx, a):
            raise ValueError(why)
        return a
    return check


def number(low, high):
    def check(a):
        if not a.isdecimal() or not low <= int(a) <= high:
            raise ValueError(f"A number from {low} to {high}.")
        return str(int(a))
    return check


def address(net=None, many=False):
    def check(a):
        out = []
        for x in a.split(",") if many else [a]:
            try:
                h = ip.IPv4Address(x.strip())
            except ValueError:
                raise ValueError(f"{x.strip()} is not an IPv4 address.") from None
            if net and h not in net:
                raise ValueError(f"{h} is not inside {net}.")
            out.append(str(h))
        return ",".join(out)
    return check


def gateway(a):
    try:
        i = ip.IPv4Interface(a)
    except ValueError:
        raise ValueError("An address with a prefix, for example 10.10.10.1/24.") from None
    if not 16 <= i.network.prefixlen <= 28:
        raise ValueError("The prefix must be from /16 to /28, for example 10.10.10.1/24.")
    return str(i)


def url(a):
    if not re.fullmatch(r"https?://[^\s\"'`\\<>]+", a):
        raise ValueError("A URL that starts with http:// or https://, without quotes or spaces.")
    return a


# --- What this machine looks like -------------------------------------------------
def out(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(path):
    try:
        return pathlib.Path(path).read_text().strip()
    except OSError:
        return ""


def nics():
    """Physical cards: (name, permanent MAC, driver, link, in use now)."""
    m = re.search(r" dev (\S+)", out("ip", "-4", "route", "get", "1.1.1.1"))
    found = []
    for n in sorted(pathlib.Path("/sys/class/net").iterdir()):
        if not (n / "device").exists():
            continue
        mac = re.search(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", out("ethtool", "-P", n.name).lower())
        if not mac:
            continue
        speed = read(n / "speed")
        link = f"link up, {speed} Mb/s" if read(n / "carrier") == "1" and speed.isdecimal() else \
            "link up" if read(n / "carrier") == "1" else "no link"
        found.append((n.name, mac[0], (n / "device/driver").resolve().name, link, bool(m) and m[1] == n.name))
    return found


def dead_cards(root="/sys/bus/pci/devices"):
    """Ethernet cards on the PCI bus that have no network interface: (slot, driver)."""
    found = []
    for d in sorted(pathlib.Path(root).glob("*")):
        if read(d / "class").startswith("0x0200") and not (d / "net").exists():
            found.append((d.name, (d / "driver").resolve().name if (d / "driver").exists() else ""))
    return found


def router_now(mac):
    """The router that the card with this MAC uses now, if private. A router on another
    card says nothing about the WAN side."""
    dev = next((n[0] for n in nics() if n[1] == mac), None)
    m = re.search(r"default via (\S+)", out("ip", "-4", "route", "show", "default", "dev", dev)) if dev else None
    try:
        return m[1] if m and ip.IPv4Address(m[1]).is_private else ""
    except ValueError:
        return ""


def my_address():
    # Over SSH, the address that evidently works. Sudo may have removed the variable.
    ssh = os.environ.get("SSH_CONNECTION", "").split()
    if len(ssh) == 4:
        return ssh[2]
    m = re.search(r" src (\S+)", out("ip", "-4", "route", "get", "1.1.1.1"))
    return m[1] if m else "<this-machine>"


def cores():
    """One logical CPU per physical core, without core 0. P-cores only on hybrids."""
    def expand(text):
        r = []
        for part in filter(None, text.split(",")):
            a, _, b = part.partition("-")
            r += range(int(a), int(b or a) + 1)
        return r
    base = pathlib.Path("/sys/devices/system/cpu")
    online = expand(read(base / "online") or "0")
    fast = expand(read("/sys/devices/cpu_core/cpus")) or online
    first = {min(expand(read(base / f"cpu{c}/topology/thread_siblings_list")) or [c]) for c in fast}
    use = sorted(first - {0})[:5] or [c for c in online if c][:1] or [0]
    return ",".join(map(str, use))


# --- The sections -------------------------------------------------------------------
def s_nics(c, fresh):
    say("Which port goes where. The list shows the cards in this machine.",
        "To tell ports apart: 'b 2' blinks the LED of number 2 for 10 seconds; 'r' reads the",
        "list again after you plug or unplug a cable.")
    cards, taken = [], {}

    def show(wired_only=False):
        cards[:] = nics()
        for i, (name, mac, drv, link, used) in enumerate(cards, 1):
            radio = wifi.is_wifi(name)
            note = f"   <- chosen as {taken[mac]}" if mac in taken else "   (WiFi: only for WAN)" if radio and wired_only \
                else "   <- in use now" if used else ""
            say(f"    {i}  {name:10} {mac}  {'WiFi' if radio else 'Ethernet':8}  {drv:10} {link}{note}")
    show()
    for slot, drv in dead_cards():
        say(f"  NOTE: the machine has another Ethernet port at {slot}, but it does not work"
            + (f" (driver {drv})." if drv else ": no driver took it."),
            f"        See why:   lspci -nnk -s {slot}; sudo dmesg | grep -iE 'ixgbe|{slot}'",
            "        An Intel SFP+ card (ixgbe) stops when a module is not Intel-coded. If dmesg says",
            "        'unsupported SFP+', unplug the module, or allow it, then reboot:",
            "          echo 'options ixgbe allow_unsupported_sfp=1' | sudo tee /etc/modprobe.d/ixgbe.conf",
            "          sudo update-initramfs -u")
    if len(cards) < 2:
        raise SystemExit(f"This machine has {len(cards)} usable network card(s). A router needs two, "
                         "better three. Install the card, or check that its driver loads: lspci -k")

    def pick(key, text, optional=False):
        now = next((str(i) for i, n in enumerate(cards, 1) if n[1] == c[key] and n[1] not in taken), "")
        while True:
            a = ask(text, now or ("none" if key == "MGMT_MAC" or optional and not fresh else "")).lower()
            if a == "r":
                show(key != "WAN_MAC")
            elif re.fullmatch(r"b ?\d+", a) and 1 <= int(a[1:]) <= len(cards):
                dev = cards[int(a[1:]) - 1][0]
                say(f"    blinking {dev} ...")
                if subprocess.run(["ethtool", "--identify", dev, "10"], capture_output=True).returncode:
                    say("    This card cannot blink. Pull its cable and use 'r' instead.")
            elif optional and a in ("none", "n", "-"):
                c[key] = ""
                return
            elif a.isdecimal() and 1 <= int(a) <= len(cards):
                mac = cards[int(a) - 1][1]
                if mac in taken:
                    say(f"    That one is already {taken[mac]}.")
                    continue
                if key != "WAN_MAC" and wifi.is_wifi(cards[int(a) - 1][0]):
                    say("    WiFi works only as WAN here. This port needs a cable.")
                    continue
                taken[mac] = key[:-4]
                c[key] = mac
                return
            else:
                say(f"    A number from 1 to {len(cards)}, 'b <number>' or 'r'.")
    pick("WAN_MAC", "Port to the internet (WAN): the ISP gateway, or a WiFi card for a test")
    wan = next(n for n in cards if n[1] == c["WAN_MAC"])
    c["WAN_TYPE"] = "wifi" if wifi.is_wifi(wan[0]) else "ethernet"
    if c["WAN_TYPE"] == "wifi":
        ask_wifi(c, wan)
    else:
        JOIN.clear()
    say()
    show(wired_only=True)
    say("  The LAN port SERVES a network: it hands out addresses there. Never plug it into a network that",
        "  already has a router. Card not here yet, or only one Ethernet port that you want for management?",
        "  Answer 'none'.")
    pick("LAN_MAC", "Port to the network behind this router (LAN), or 'none'", optional=True)
    if c["LAN_MAC"]:
        say("  What is at the other end of the LAN cable?",
            "    1  a switch port set up as a trunk, with all VLANs tagged",
            "    2  a computer or a plain switch, no VLANs: simple, good for a test")
    c["LAN_UNTAGGED_MAIN"] = "no" if not c["LAN_MAC"] else "yes" if ask("1 or 2", "2" if c["LAN_UNTAGGED_MAIN"] == "yes" or
                                          (fresh and c["WAN_TYPE"] == "wifi") else "1", pattern("[12]", "1 or 2")) == "2" else "no"
    if any(n[1] not in taken and not wifi.is_wifi(n[0]) for n in cards):
        say()
        show(wired_only=True)
        say("  A management port accepts SSH and nothing else, and works even if the switch or VLANs break.")
        pick("MGMT_MAC", "Management port, or 'none'", optional=True)
    else:
        c["MGMT_MAC"] = ""
    if c["MGMT_MAC"]:
        say("  What is the management port plugged into?",
            "    1  nothing, or a laptop when needed: fixed address 192.168.254.1",
            "    2  a network that already has a router: it also takes an address there. It hands out nothing,",
            "       so this is safe")
        dhcp = ask("1 or 2", "2" if c["MGMT_DHCP"] == "yes" or fresh and not c["LAN_MAC"] else "1", pattern("[12]", "1 or 2"))
        c["MGMT_DHCP"] = "yes" if dhcp == "2" else "no"
    else:
        c["MGMT_DHCP"] = "no"
        say("  No management port: if the switch or the VLANs break, you need a monitor or serial console.")


# The accepted WiFi network, kept in memory until the summary is accepted.
JOIN = {}


def ask_wifi(c, card):
    """Pick a network, ask for its password, prove it, remember it in JOIN."""
    dev, busy = card[0], card[4]
    missing = [pkg for tool, pkg in wifi.TOOLS.items() if not shutil.which(tool)]
    if missing:
        say("  Installing the WiFi tools: " + " ".join(missing))
        if subprocess.run(["apt-get", "install", "-y", "-q", "--no-install-recommends", *missing, "wireless-regdb"],
                          stdout=subprocess.DEVNULL, env={**os.environ, "NEEDRESTART_SUSPEND": "1"}).returncode:
            raise SystemExit("That failed. Try:  sudo apt update && sudo apt install -y " + " ".join(missing))
    if wifi.CRED.exists() and not JOIN and not yes("A WiFi network is already stored. Choose another?", False):
        return
    found = []

    def show():
        say("  Scanning ...")
        rows, err = wifi.scan(dev)
        found[:] = rows
        if err:
            say(f"    The scan failed: {err}")
        for i, (ssid, sig, band, sec) in enumerate(found, 1):
            bars = "strong" if sig > -60 else "medium" if sig > -72 else "weak"
            say(f"    {i:2}  {wifi.show(ssid):32}  {bars:6}  {band:>3} GHz  {sec}")
        if not found:
            say("    No networks seen.")
    show()
    while True:
        a = ask("Which WiFi network? A number, 'r' to scan again, 'h' for a hidden one").lower()
        if a == "r":
            show()
            continue
        if a == "h":
            ssid = ask("Exact network name").encode()
            if len(ssid) > 32:
                say("    A name has at most 32 bytes.")
                continue
            sec = ask("Security: wpa2, wpa3 or open", "wpa2", pattern("wpa2|wpa3|open", "wpa2, wpa3 or open"))
        elif a.isdecimal() and 1 <= int(a) <= len(found):
            ssid, _, _, sec = found[int(a) - 1]
        else:
            say("    A number from the list, 'r' or 'h'.")
            continue
        if sec == "unsupported":
            say("    Company logins (802.1X), WEP and old WPA are not supported. Choose another.")
            continue
        if sec == "open":
            if not yes("This network has no password: everyone nearby can read what is not encrypted. Use it?", False):
                continue
            pw = ""
        else:
            pw = getpass.getpass(f"  Password for {wifi.show(ssid)} (not shown): ")
            if why := wifi.check_password(sec, pw):
                say(f"    {why}")
                continue
        text = wifi.conf(ssid, sec, pw, wifi.country(c["TIMEZONE"]))
        lease = None
        if busy:
            say("  This card carries your current connection, so the password is not tested now.")
        else:
            say("  Trying it, up to 40 seconds ...")
            why, lease = wifi.try_join(dev, text)
            if why:
                say(f"    {why}")
                if not yes("Use it anyway?", False):
                    continue
            else:
                say("    Connected. The password works.")
                if lease:
                    say(f"    This network offers the address {lease[0]}, its router is {lease[1] or 'not named'}.")
                else:
                    say("    The network gave no answer to a DHCP request.")
                say("    Disconnected again. The card stays off until the router runs, after the reboot.")
        JOIN.clear()
        JOIN.update(text=text, name=wifi.show(ssid), router=lease[1] if lease else router_now(card[1]) if busy else "")
        # Also when only this section is changed: the old address belongs to the old network.
        if JOIN["router"]:
            c["ISP_GW_IP"] = JOIN["router"]
        return


def s_names(c, fresh):
    def zone(a):
        if not re.fullmatch(r"[A-Za-z0-9_+/-]+", a) or not pathlib.Path("/usr/share/zoneinfo", a).is_file():
            raise ValueError("No such time zone. List them with: timedatectl list-timezones")
        return a
    c["HOSTNAME"] = ask("Name of this router", c["HOSTNAME"],
                        pattern(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", "Lower-case letters, digits and dashes."))
    c["DOMAIN"] = ask("Local DNS domain (nvr.<domain> and so on)", c["DOMAIN"],
                      pattern(r"[a-z0-9-]+(\.[a-z0-9-]+)*", "For example home.arpa"))
    c["TIMEZONE"] = ask("Time zone", c["TIMEZONE"], zone)


def move(value, old, new):
    """The same host number in another network."""
    n = int(ip.IPv4Address(value)) - int(old.network_address)
    return str(new[n]) if 0 < n < new.num_addresses - 1 else str(new[-2])


def s_vlans(c, fresh):
    say("Networks now:")
    for z, name in ZONES.items():
        say(f"    VLAN {c[z + '_VLAN']:>4}  {c[z + '_GW_CIDR']:18} {name}")
    if yes("Keep these VLANs and addresses?", True):
        return
    for z, name in ZONES.items():
        say(f"  {name}")
        old = ip.IPv4Interface(c[z + "_GW_CIDR"]).network
        c[z + "_VLAN"] = ask("  VLAN ID", c[z + "_VLAN"], number(2, 4094))
        c[z + "_GW_CIDR"] = ask("  Router address with prefix", c[z + "_GW_CIDR"], gateway)
        new = ip.IPv4Interface(c[z + "_GW_CIDR"]).network
        pool = [x.strip() for x in c[z + "_POOL"].split("-")]
        if new != old:
            # Everything that lived in the old network moves along.
            pool = [move(x, old, new) for x in pool] if new.prefixlen <= 24 else \
                [str(new[new.num_addresses // 2]), str(new[-2])]
            for k in ("NVR_IP", "SIEM_SERVER_IP", "PROMETHEUS_IP", "ADMIN_IPS"):
                c[k] = ",".join(move(x, old, new) if ip.IPv4Address(x) in old else x
                                for x in filter(None, c[k].split(",")))

        def rng(a, net=new):
            parts = a.split("-")
            if len(parts) != 2:
                raise ValueError("Two addresses with a dash between them.")
            return "-".join(address(net)(x.strip()) for x in parts)
        c[z + "_POOL"] = ask("  Addresses that DHCP hands out", "-".join(pool), rng)


def s_hosts(c, fresh):
    nets = {z: ip.IPv4Interface(c[z + "_GW_CIDR"]).network for z in ZONES}
    say("Machines with special rights. Use addresses outside the DHCP pools",
        "(" + ", ".join(f"{z.title()} pool: {c[z + '_POOL']}" for z in ("MAIN", "LAB")) + ").",
        "A machine you do not have yet: press Enter to reserve the suggested address.")
    c["ADMIN_IPS"] = ask("Your admin computers in Main: SSH to the router and OOB. Comma-separated", c["ADMIN_IPS"],
                         address(nets["MAIN"], many=True))
    c["NVR_IP"] = ask("Camera recorder (NVR)", c["NVR_IP"], address())
    c["SIEM_SERVER_IP"] = ask("Log server", c["SIEM_SERVER_IP"], address())
    kind = ask("Log server software: loki or opensearch", c["SIEM_TYPE"],
               pattern("loki|opensearch", "loki or opensearch"))
    port = c["SIEM_PORT"] if kind == c["SIEM_TYPE"] else {"loki": "3100", "opensearch": "9200"}[kind]
    c["SIEM_TYPE"], c["SIEM_PORT"] = kind, ask("Log server port", port, number(1, 65535))
    c["PROMETHEUS_IP"] = ask("Prometheus server", c["PROMETHEUS_IP"], address())
    say("  Without a running log server the router keeps up to 1 GB of logs and alerts once that it is missing.")


def s_gateway(c, fresh):
    if c["WAN_TYPE"] == "wifi":
        say("With WiFi as WAN this is the router of that WiFi network. Its private address must be",
            "known, because the firewall drops all other private addresses on the WAN side.")
        known = JOIN["router"] if JOIN else c["ISP_GW_IP"]
        if JOIN and known:
            say(f"  Found on '{JOIN['name']}'. Press Enter to use it.")
        elif not known:
            say("  It could not be found. A phone on that WiFi shows it as 'Router' or 'Gateway'.")
        c["ISP_GW_IP"] = ask("Address of the WiFi network's router", known, address())
        return
    c["ISP_GW_IP"] = ask("Address of the ISP gateway's own web page", fresh and router_now(c["WAN_MAC"]) or c["ISP_GW_IP"], address())


def s_vpn(c, fresh):
    c["WG_ENABLE"] = "yes" if yes("WireGuard VPN, to reach home from outside?", c["WG_ENABLE"] == "yes") else "no"
    if c["WG_ENABLE"] == "yes":
        old = ip.IPv4Interface(c["WG_GW_CIDR"]).network
        c["WG_PORT"] = ask("UDP port", c["WG_PORT"], number(1, 65535))
        c["WG_GW_CIDR"] = ask("Router address inside the tunnel", c["WG_GW_CIDR"], gateway)
        new = ip.IPv4Interface(c["WG_GW_CIDR"]).network
        admins = ",".join(move(x, old, new) for x in filter(None, c["WG_ADMIN_IPS"].split(",")))
        c["WG_ADMIN_IPS"] = ask("Tunnel addresses with admin rights, '-' for none", admins,
                                address(new, many=True), optional=True)
    c["TAILSCALE_ENABLE"] = "yes" if yes("Will you also use Tailscale?", c["TAILSCALE_ENABLE"] == "yes") else "no"


def s_alerts(c, fresh):
    say("Alerts (WAN down, Suricata down, attacks) can go to a webhook: Slack, Discord,",
        "or anything that takes JSON. Without one they are only in the router's journal.")
    c["WEBHOOK_URL"] = ask("Webhook URL, '-' for none", c["WEBHOOK_URL"], url, optional=True)
    if c["WEBHOOK_URL"] and yes("Send a test message there now?", True):
        sys.path.insert(0, str(ROOT / "rootfs/usr/local/lib/fwall"))
        from fwall_common import post
        os.environ["WEBHOOK_URL"] = c["WEBHOOK_URL"]
        text = f"[INFO] {c['HOSTNAME']}: test message from the fwall setup"
        good = post({"text": text, "content": text, "severity": "info", "title": "test", "body": "",
                     "host": c["HOSTNAME"], "time": int(time.time())})
        say("    Sent. Check that it arrived." if good else
            "    FAILED. If the server runs in a VLAN that does not exist yet, that is expected. Otherwise check the URL.")


def s_ips(c, fresh):
    if fresh:
        c["SURICATA_CPUS"] = cores()
    count = os.cpu_count() or 1

    def cpus(a):
        got = [number(0, count - 1)(x.strip()) for x in a.split(",")]
        if len(set(got)) != len(got):
            raise ValueError("Each core only once.")
        return ",".join(got)
    say("Suricata inspects traffic. It starts in alert-only mode and cannot block anything until you",
        "switch it with `fwall-ips mode ips`.")
    c["SURICATA_CPUS"] = ask(f"CPU cores for it (this machine has 0 to {count - 1}; leave 0 free)",
                             c["SURICATA_CPUS"], cpus)
    c["IPS_EAST_WEST"] = "yes" if yes("Also inspect Main<->Lab traffic? Slows down a 10GbE NAS a lot",
                                      c["IPS_EAST_WEST"] == "yes") else "no"


SECTIONS = [("Network cards", s_nics, ("WAN_TYPE", "WAN_MAC", "LAN_MAC", "LAN_UNTAGGED_MAIN", "MGMT_MAC", "MGMT_DHCP")),
            ("Names", s_names, ("HOSTNAME", "DOMAIN", "TIMEZONE")),
            ("Upstream router", s_gateway, ("ISP_GW_IP",)),
            ("VLANs", s_vlans, tuple(f"{z}_{k}" for z in ZONES for k in ("VLAN", "GW_CIDR", "POOL"))),
            ("Special machines", s_hosts, ("ADMIN_IPS", "NVR_IP", "SIEM_SERVER_IP", "SIEM_TYPE", "SIEM_PORT",
                                           "PROMETHEUS_IP")),
            ("Remote access", s_vpn, ("WG_ENABLE", "WG_PORT", "WG_GW_CIDR", "WG_ADMIN_IPS", "TAILSCALE_ENABLE")),
            ("Alerts", s_alerts, ("WEBHOOK_URL",)),
            ("Inspection", s_ips, ("SURICATA_CPUS", "IPS_EAST_WEST"))]


# --- SSH key -----------------------------------------------------------------------------
def key_files():
    return [f for f in [pathlib.Path("/root/.ssh/authorized_keys"),
                        *pathlib.Path("/home").glob("*/.ssh/authorized_keys")] if f.is_file() and f.stat().st_size]


def fingerprint(line):
    r = subprocess.run(["ssh-keygen", "-l", "-f", "-"], input=line + "\n", capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def ssh_key():
    """Returns (user, keys to add). The install turns password logins off."""
    user = os.environ.get("SUDO_USER") or "root"
    have = key_files()
    if have:
        say("SSH keys are installed for: " + ", ".join(f.parent.parent.name for f in have))
        if not yes("Add another key?", False):
            return user, []
    else:
        say("No SSH key is installed. The install turns password logins off, so one is needed.")
    say(f"  The key will be added for user '{user}'. Give either",
        "    - your GitHub user name, to fetch your public keys from there, or",
        "    - the public key itself: the one line in ~/.ssh/id_ed25519.pub on your computer",
        "      (no such file? run there:  ssh-keygen -t ed25519)",
        "    - or run this on your computer, then press Enter here:",
        f"          ssh-copy-id {user}@{my_address()}")
    while True:
        a = input("  GitHub name, public key, or Enter after ssh-copy-id" + (" ('-' for no other key)" if have else "") + ": ").strip()
        if a == "-" and have:
            return user, []
        if not a:
            now = key_files()
            if now:
                say("  SSH keys are installed for: " + ", ".join(f.parent.parent.name for f in now))
                return user, []
            say("    There is still no key on this machine, and the install needs one. Ctrl-C leaves without changes.")
            continue
        if "PRIVATE KEY" in a:
            say("    That is a PRIVATE key. Never paste it anywhere. The public one ends in .pub.")
            continue
        if " " in a:
            keys = [a]
        elif re.fullmatch(r"[A-Za-z0-9-]{1,39}", a):
            try:
                with urllib.request.urlopen(f"https://github.com/{a}.keys", timeout=15) as r:
                    keys = r.read(100_000).decode().split("\n")
            except (OSError, ValueError) as e:
                say(f"    Could not fetch them: {e}")
                continue
        else:
            say("    That is neither a GitHub name nor a public key.")
            continue
        keys = [k.strip() for k in keys if k.strip()]
        prints = [fingerprint(k) for k in keys]
        if not keys or None in prints:
            say("    No valid public key there.")
            continue
        for p in prints:
            say(f"    {p}")
        if yes("Are these yours? Whoever holds them can log in to the router", False):
            return user, keys


def add_keys(user, keys):
    p = pwd.getpwnam(user)
    pid = os.fork()   # as the user, so ownership is right and links cannot misdirect root
    if pid == 0:
        try:
            if os.geteuid() == 0:
                os.initgroups(user, p.pw_gid)
                os.setgid(p.pw_gid)
                os.setuid(p.pw_uid)
            os.umask(0o077)
            f = pathlib.Path(p.pw_dir) / ".ssh/authorized_keys"
            f.parent.mkdir(mode=0o700, exist_ok=True)
            old = f.read_text() if f.exists() else ""
            new = [k for k in keys if k not in old.splitlines()]
            with open(f, "a") as h:
                h.write(("\n" if old and not old.endswith("\n") else "") + "".join(k + "\n" for k in new))
            os._exit(0)
        except OSError as e:
            print(f"    {e}", file=sys.stderr)
            os._exit(1)
    if os.waitpid(pid, 0)[1]:
        raise SystemExit("Could not write the SSH key.")
    say(f"  SSH key added for {user}.")


# --- Putting it together -------------------------------------------------------------------
def verdict(c):
    """What render.py objects to, or None."""
    err, sys.stderr = sys.stderr, open(os.devnull, "w")
    try:
        render.derive(dict(c), render.load(EXAMPLE))
    except SystemExit as e:
        return str(e).removeprefix("render: ")
    finally:
        sys.stderr.close()
        sys.stderr = err
    return None


def start():
    """The example, overlaid with an existing config.env. Returns (config, is it new)."""
    c = render.load(EXAMPLE)
    if not CONF.exists():
        c["LAN_MAC"] = c["MGMT_MAC"] = ""
        c["TIMEZONE"] = out("timedatectl", "show", "-p", "Timezone", "--value").strip() or c["TIMEZONE"]
        return c, True
    old = render.load(CONF)
    for name, new in render.RENAMED.items():
        if name in old:
            old.setdefault(new, old.pop(name))
    for k, v in render.DEFAULTS.items():
        old.setdefault(k, v)
    unknown = [k for k in old if k not in c]
    if unknown:
        say("Ignoring unknown settings in config.env: " + ", ".join(unknown))
    c.update({k: v for k, v in old.items() if k in c})
    return c, False


def section(c, i, fresh):
    title, fn, _ = SECTIONS[i]
    while True:
        say("", f"--- {i + 1}. {title} " + "-" * (60 - len(title)))
        before, new = verdict(c), dict(c)
        fn(new, fresh)
        problem = verdict(new)
        # An older problem of another section must not trap the user in this one.
        if problem is None or problem == before:
            c.clear()
            c.update(new)
            return
        say(f"  This does not fit together: {problem}")
        if not yes("Answer this section again?", True):
            c.clear()
            c.update(new)
            return


def summary(c):
    say("", "=== Summary " + "=" * 55)
    for i, (title, _, keys) in enumerate(SECTIONS, 1):
        say(f"{i}. {title}")
        for k in keys:
            shown = c[k] or "(none)"
            if k == "WEBHOOK_URL" and c[k]:
                shown = "/".join(c[k].split("/")[:3]) + "/..."   # the path is a secret
            say(f"     {k:18} {shown}")
            if k == "WAN_TYPE" and c[k] == "wifi":
                say(f"     {'(network)':18} {JOIN.get('name', 'the stored one')}, password hidden")


def write(c):
    if CONF.exists():
        bak = CONF.with_name(f"config.env.{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy2(CONF, bak)
        say(f"  The old settings are in {bak.name}.")
    text = "".join(f"{m[1]}={c[m[1]]}\n" if (m := re.match(r"([A-Z0-9_]+)=", line)) else line
                   for line in EXAMPLE.read_text().splitlines(keepends=True))
    tmp = CONF.with_name("config.env.tmp")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(text)
    owner = ROOT.stat()
    if os.geteuid() == 0:
        os.chown(tmp, owner.st_uid, owner.st_gid)
    tmp.rename(CONF)
    say("  Wrote config.env.")


def install(*args):
    return subprocess.run([str(ROOT / "install.sh"), *args]).returncode == 0


def next_steps(c):
    if not c["LAN_MAC"]:
        return mgmt_steps(c)
    if c["WAN_TYPE"] == "wifi" or c["LAN_UNTAGGED_MAIN"] == "yes":
        return test_steps(c)
    vlans = ",".join(c[z + "_VLAN"] for z in ZONES)
    say("", "=== What is left, in this order " + "=" * 35,
        "Details for each step are in docs/runbook.md, sections 4 to 7.",
        "1. Reboot with the WAN and LAN cables unplugged:  sudo reboot",
        "2. " + ("Connect a laptop to the management port, set it to 192.168.254.2/24, then:  ssh <user>@192.168.254.1"
                 if c["MGMT_MAC"] else "Log in at the monitor or serial console (there is no management port)."),
        "   `systemctl --failed` must be empty and `sudo fwall-fw status` must say: boot state: ok",
        f"3. Switch: make the router's port a trunk with tagged VLANs {vlans}.",
        f"4. ISP gateway, http://{c['ISP_GW_IP']}: passthrough or bridge mode, for MAC {c['WAN_MAC']}.",
        "5. Move the ISP cable to the WAN port, connect the switch, and power off the old router.",
        f"6. Give your admin computer the fixed address {c['ADMIN_IPS'].split(',')[0] or '(none set)'}.")
    if c["WG_ENABLE"] == "yes":
        say("7. VPN devices:  sudo fwall-wg add <name> <tunnel-ip> <your-public-name>")


def mgmt_steps(c):
    say("", "=== What is left " + "=" * 50, "1. Reboot:  sudo reboot")
    if c["MGMT_DHCP"] == "yes":
        say("2. The management cable can stay in your network. The port takes an address there, often the same as",
            "   now. To see it, at the monitor:   ip -4 -br a show mgmt0",
            "3. Log in from a computer in that network:   ssh <user>@<that address>")
    else:
        say("2. Connect a laptop to the management port, set it to 192.168.254.2/24:   ssh <user>@192.168.254.1")
    say("4. Check:   ip -br a show " + c["WAN_IF"] + "      has an address",
        "            sudo fwall-fw status       says: boot state: ok",
        "When the LAN card is in:  sudo ./install.sh setup, section 1.")


def test_steps(c):
    gw = str(ip.IPv4Interface(c["MAIN_GW_CIDR"]).ip)
    flat = c["LAN_UNTAGGED_MAIN"] == "yes"
    say("", "=== What is left " + "=" * 50,
        "AFTER THE REBOOT THIS MACHINE'S ADDRESS CHANGES, and its LAN port hands out addresses by DHCP.",
        "1. Unplug the LAN port from your home network first. Two DHCP servers on it would disturb everyone.",
        "2. Reboot:  sudo reboot",
        "3. " + ("Connect a computer (or a plain switch) to the LAN port. It gets its address by itself." if flat else
                 f"Connect the switch trunk. A computer in VLAN {c['MAIN_VLAN']} gets its address by itself."),
        "   Turn off that computer's own WiFi, so that it really uses the router.",
        f"4. Log in:  ssh <user>@{gw}" + ("" if flat else f"   (only from {c['ADMIN_IPS'] or 'OOB'})"),
        "5. Check:   ip -br a show " + c["WAN_IF"] + "      has an address from " +
        ("the WiFi network" if c["WAN_TYPE"] == "wifi" else "the ISP gateway"),
        "            sudo fwall-fw status       says: boot state: ok",
        "   and browse from the computer. No luck? At the console:  journalctl -u fwall-wifi -b",
        "When the real cards are in, follow 'From the WiFi test to the real cards' in docs/runbook.md.")


def main():
    if not sys.stdin.isatty():
        raise SystemExit("setup asks questions, so it needs a terminal. Without one: edit config.env by hand.")
    say("fwall setup", "Press Enter to accept the value in [brackets]. Ctrl-C leaves without changes.")
    c, fresh = start()
    if fresh:
        for i in range(len(SECTIONS)):
            section(c, i, True)
    else:
        say("Found config.env. Choose what to change below.")
    while True:
        summary(c)
        problem = verdict(c)
        cards = {n[1] for n in nics()}
        lost = [k for k in ("WAN_MAC", "LAN_MAC", "MGMT_MAC") if c[k] and c[k].lower() not in cards]
        if lost:
            problem = problem or f"{', '.join(lost)}: no such network card in this machine (section 1)"
        if c["WAN_TYPE"] == "wifi" and not JOIN and not wifi.CRED.exists():
            problem = problem or "no WiFi network chosen (section 1)"
        if problem:
            say("", f"NOT READY: {problem}")
        a = input("\nNumber to change a section" + ("" if problem else ", Enter to save") + ", q to quit: ").strip()
        if a.lower() == "q":
            say("Nothing was changed.")
            return
        if a.isdecimal() and 1 <= int(a) <= len(SECTIONS):
            section(c, int(a) - 1, False)
        elif not a and not problem:
            break
    say("", "--- SSH access " + "-" * 52)
    user, keys = ssh_key()
    say()
    write(c)
    if JOIN:
        wifi.store(JOIN["text"])
        say("  WiFi password stored, encrypted for this machine: /etc/fwall/wifi.cred")
    elif c["WAN_TYPE"] != "wifi" and wifi.CRED.exists():
        wifi.CRED.unlink()
        say("  Removed the stored WiFi password.")
    if keys:
        add_keys(user, keys)
    say("", "--- Check " + "-" * 57)
    if not install("check"):
        say("", "Fix the problems above, then run:  sudo ./install.sh setup")
        sys.exit(1)
    say("", "--- Install " + "-" * 55)
    if INSTALLED.exists():
        say("This machine already runs fwall. `deploy` applies the new settings now.",
            "Network changes revert after 120 s unless you confirm them from a new login.")
        if yes("Deploy now?", False):
            good = install("deploy")
            if good and not c["LAN_MAC"]:
                say("", "The ports change their roles at the next reboot, and until then the old LAN port still hands out",
                    "addresses. Keep its cable out of your network. At the monitor, run now:",
                    "    sudo fwall-net confirm; sudo fwall-fw apply && sudo fwall-fw confirm; sudo reboot",
                    "After the reboot the management port is safe to plug in.")
            if good and JOIN:
                subprocess.run(["systemctl", "restart", "fwall-wifi"])
            sys.exit(0 if good else 1)
        say("Later:  sudo ./install.sh deploy")
        return
    say("Test the key first. In a NEW terminal on your computer:",
        f"    ssh -o PreferredAuthentications=publickey {user}@{my_address()}",
        "The install turns password logins off. The network does not change until you reboot.")
    if not yes("Did that login work, and shall I install now?", False):
        say("Later:  sudo ./install.sh install")
        return
    if not install("install"):
        say("", "The install stopped, see above. After fixing it, run:  sudo ./install.sh install")
        sys.exit(1)
    next_steps(c)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")
