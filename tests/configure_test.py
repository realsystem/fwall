#!/usr/bin/env python3
"""Drive configure.py with scripted answers. Touches only a temporary directory."""
import builtins
import contextlib
import io
import pathlib
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
import configure as w  # noqa: E402
import render  # noqa: E402

CARDS = [("eno1", "02:aa:00:00:00:01", "igc", "link up", True), ("enp1s0", "02:aa:00:00:00:02", "ixgbe", "no link", False),
         ("eno2", "02:aa:00:00:00:03", "igc", "no link", False)]
SCAN = b"""BSS 02:00:00:00:01:00(on wlan0)
\tfreq: 5180.0
\tsignal: -48.00 dBm
\tSSID: Home \\xf0\\x9f\\x8f\\xa0
\tRSN:\t * Version: 1
\t\t * Authentication suites: PSK
\tBSS Load:
BSS 02:00:00:00:02:00(on wlan0)
\tfreq: 2412.0
\tsignal: -70.00 dBm
\tcapability: ESS Privacy ShortSlotTime (0x0411)
\tSSID: evil\\x1b[2J
\tRSN:\t * Version: 1
\t\t * Authentication suites: IEEE 802.1X
BSS 02:00:00:00:03:00(on wlan0)
\tfreq: 2437.0
\tsignal: -80.00 dBm
\tcapability: ESS (0x0401)
\tSSID: Cafe
"""
LEASE = ("192.168.77.23/24", "192.168.77.1")
bad = 0


def check(name, ok, info=""):
    global bad
    bad += not ok
    print("ok  " if ok else "FAIL", name, "" if ok else info)


def drive(answers, conf=None, cards=CARDS, installed=False, keys=None):
    """Returns (config or None, install.sh calls, output, unused answers)."""
    d = pathlib.Path(tempfile.mkdtemp())
    w.CONF, w.INSTALLED = d / "config.env", d / "manifest"
    if conf:
        w.CONF.write_text(conf)
    if installed:
        w.INSTALLED.touch()
    left, calls, buf = list(answers), [], io.StringIO()

    def fake_input(prompt=""):
        buf.write(prompt + "\n")
        if not left:
            raise EOFError
        return left.pop(0)
    w.nics = lambda: cards
    w.router_now = lambda mac: ""
    w.JOIN.clear()
    w.wifi.CRED = d / "wifi.cred"
    w.wifi.TOOLS = {}
    w.wifi.is_wifi = lambda dev: dev.startswith("wl")
    w.wifi.scan = lambda dev: (w.wifi.parse(SCAN), "")
    w.wifi.try_join = lambda dev, text: (None, LEASE) if w.wifi.conf(b"Home \xf0\x9f\x8f\xa0", "wpa2", "correct horse", "US") == text else ("refused", None)
    w.wifi.store = lambda text: w.wifi.CRED.write_text("encrypted")
    w.getpass.getpass = fake_input
    w.cores = lambda: "0"
    # keys: what each successive look for installed keys finds
    looks = list(keys or [])
    w.key_files = lambda: [pathlib.Path("/home/alice/.ssh/authorized_keys")] if not looks or looks.pop(0) else []
    w.install = lambda *a: calls.append(a[0]) or True
    builtins.input, real, tty = fake_input, builtins.input, sys.stdin
    sys.stdin = type("T", (), {"isatty": lambda s: True})()
    try:
        with contextlib.redirect_stdout(buf):
            w.main()
    except (SystemExit, EOFError) as e:
        buf.write(f"\nEXIT {e!r}")
    finally:
        builtins.input, sys.stdin = real, tty
    return (render.load(w.CONF) if w.CONF.exists() else None), calls, buf.getvalue(), left


NICS, NAMES, GW, VLANS = ["1", "2", "", "3", ""], ["", "", "Etc/UTC"], [""], [""]
HOSTS, VPN, ALERTS, IPS = [""] * 6, ["", "", "", "", ""], [""], ["", ""]
END = ["", "", "y"]   # save, no extra key, install
plain = NICS + NAMES + GW + VLANS + HOSTS + VPN + ALERTS + IPS + END

c, calls, text, left = drive(plain)
check("all defaults: installs", c is not None and calls == ["check", "install"] and not left, text[-600:])
check("cards by number", c and [c["WAN_MAC"], c["LAN_MAC"], c["MGMT_MAC"]] == [x[1] for x in CARDS])
check("result satisfies render.py", c and w.verdict(c) is None)
check("next steps name the WAN MAC", "for MAC 02:aa:00:00:00:01" in text)
check("config.env is private", w.CONF.stat().st_mode & 0o777 == 0o600)

c, calls, text, _ = drive(NICS + NAMES + GW + ["n", "40", "10.40.0.1/24", "", "", "", "", "", "", "", "", "", ""]
                          + HOSTS + VPN + ALERTS + IPS + END)
check("new subnet moves pool and admins", c and c["MAIN_POOL"] == "10.40.0.100-10.40.0.239"
      and c["ADMIN_IPS"] == "10.40.0.10,10.40.0.11" and c["MAIN_VLAN"] == "40", text[-600:])

c, _, text, _ = drive(NICS + NAMES + GW + ["n", "", "10.40.0.1/26", "", "", "", "", "", "", "", "", "", ""]
                      + HOSTS + VPN + ALERTS + IPS + END)
check("a smaller subnet gets a pool that fits", c and c["MAIN_POOL"] == "10.40.0.32-10.40.0.62", text[-600:])

c, _, text, _ = drive(["9", "1", "1", "2", "", "none"] + ["Bad Name", "gw"] + ["", "No/Where", "Etc/UTC"] + ["1.2.3", ""]
                      + VLANS + ["10.10.10.150", "", "", "", "", "", "y", "10.10.10.12"] + [""] * 5
                      + VPN + ALERTS + IPS + END)
check("bad answers are asked again", c and c["HOSTNAME"] == "gw" and c["ADMIN_IPS"] == "10.10.10.12"
      and c["MGMT_MAC"] == "" and "already WAN" in text and "inside MAIN_POOL" in text, text[-900:])

c, calls, text, _ = drive(plain[:-1] + ["n"])
check("no to install: saved, not installed", c and calls == ["check"])
c, calls, text, left = drive(plain[:-2] + ["", "", "y"], keys=[0, 0, 1])
check("Enter cannot skip a missing key, but accepts ssh-copy-id", c and calls == ["check", "install"] and not left
      and text.count("still no key") == 1, text[-900:])
check("leaving without a key writes nothing", drive(plain[:-2] + [""], keys=[0, 0, 0])[0] is None)
check("Ctrl-D writes nothing", drive(NICS + NAMES)[0] is None)
check("one card is refused", "A router needs two" in drive([], cards=CARDS[:1])[2])

old = w.EXAMPLE.read_text().replace("WAN_MAC=02:00:00:00:00:01", "WAN_MAC=02:aa:00:00:00:01").replace(
    "LAN_MAC=02:00:00:00:00:02", "LAN_MAC=02:aa:00:00:00:02")
c, calls, text, _ = drive(["2", "newname", "", "", "", "", "y"], conf=old, installed=True)
check("second run edits one section and deploys", c and c["HOSTNAME"] == "newname" and calls == ["check", "deploy"], text[-600:])
check("the old file is kept", len(list(w.CONF.parent.glob("*.bak"))) == 1)
c, _, text, _ = drive(["", "q"], conf=w.EXAMPLE.read_text())
check("a card that is not here cannot be saved", "no such network card" in text and "Nothing was changed" in text)
_, _, text, _ = drive(["7", "https://h.example/secret", "n", "q"], conf=old)
check("the webhook secret is not shown", "h.example/..." in text and "secret" not in text.split("=== Summary")[-1])

WIFI = [("wlp2s0", "02:aa:00:00:00:09", "iwlwifi", "no link", False), ("eno1", "02:aa:00:00:00:01", "e1000e", "link up", True)]
rows = w.wifi.parse(SCAN)
check("scan is understood", [(r[2], r[3]) for r in rows] == [("5", "wpa2"), ("2.4", "unsupported"), ("2.4", "open")], rows)
check("hostile network name is defused", w.wifi.show(rows[1][0]) == "evil?[2J")
rest = NAMES + GW + VLANS + HOSTS + VPN + ALERTS + IPS
c, calls, text, left = drive(["1", "2", "1", "short", "1", "wrong password", "n", "1", "correct horse", "2", ""] + rest + END, cards=WIFI)
check("WiFi as WAN, Ethernet as plain LAN", c and c["WAN_TYPE"] == "wifi" and c["LAN_UNTAGGED_MAIN"] == "yes"
      and c["LAN_MAC"] == "02:aa:00:00:00:01" and c["MGMT_MAC"] == "" and not left and w.wifi.CRED.exists(), text[-900:])
at_lan = text.split("Port to your network")[0].split("Port to the internet")[-1]
check("the LAN question shows the ports again, WAN marked", "wlp2s0" in at_lan and "chosen as WAN" in at_lan
      and "eno1" in at_lan, at_lan)
check("the WiFi network's own router is found and used", c and c["ISP_GW_IP"] == "192.168.77.1"
      and "Address of the WiFi network's router [192.168.77.1]" in text)
LEASE = None
_, _, text2, _ = drive(["1", "2", "1", "correct horse", "2", ""] + NAMES + ["192.168.78.1"] + VLANS + HOSTS + VPN + ALERTS + IPS + END, cards=WIFI)
check("no wrong guess when the router is unknown", "Address of the WiFi network's router:" in text2)
xid = b"abcd"
req = w.wifi.discover(b"\x02" * 6, xid)
check("DHCP request has valid checksums", w.wifi.csum(req[:20]) == 0
      and w.wifi.csum(req[12:20] + b"\0\x11" + req[24:26] + req[20:]) == 0)
rep = bytearray(req[:268]) + b"\x35\x01\x02\x01\x04\xff\xff\xff\0\x03\x04\xc0\xa8\x32\x01\xff"
rep[20:24], rep[28], rep[44:48] = b"\0\x43\0\x44", 2, bytes([192, 168, 50, 9])
check("DHCP offer is read", w.wifi.offer(bytes(rep), xid) == ("192.168.50.9/24", "192.168.50.1"), w.wifi.offer(bytes(rep), xid))
check("someone else's or a broken offer is ignored", w.wifi.offer(bytes(rep), b"zzzz") is None
      and all(w.wifi.offer(bytes(rep[:n]), xid) is None for n in range(270)))
check("wrong passwords are caught", "8 to 63" in text and "refused" in text and "Company logins" in text)
check("password is nowhere in the output or config.env", "correct horse" not in text + w.CONF.read_text())
check("next steps fit the test setup", "Unplug the LAN port" in text and "bridge mode" not in text)
conf = w.wifi.conf(b'a"\n}', "wpa2/wpa3", 'p"}\\wd12', "US")
check("name and password cannot break the config", conf.count("}") == 1 and conf.count('"') == 0)
check("WPA2 key matches the standard's test vector", "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"
      in w.wifi.conf(b"IEEE", "wpa2", "password", "US"))
c, calls, text, left = drive(["1", "1", "correct horse", "none", "2", ""] + NAMES + ["192.168.78.1"] + VLANS + HOSTS + VPN + ALERTS + IPS + END, cards=WIFI)
check("WiFi as WAN, the only Ethernet port for management", c and c["LAN_MAC"] == "" and c["MGMT_MAC"] == "02:aa:00:00:00:01"
      and c["MGMT_DHCP"] == "yes" and not left and "can stay in your network" in text, text[-1500:])
pci = pathlib.Path(tempfile.mkdtemp())
for slot, cls, net in (("0000:01:00.0", "0x020000", True), ("0000:01:00.1", "0x020000", False), ("0000:00:02.0", "0x030000", False)):
    (pci / slot / ("net" if net else "x")).mkdir(parents=True)
    (pci / slot / "class").write_text(cls + "\n")
check("a card without a working driver is reported", w.dead_cards(pci) == [("0000:01:00.1", "")], w.dead_cards(pci))
sys.exit(bad > 0)
