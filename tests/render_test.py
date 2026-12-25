#!/usr/bin/env python3
"""render.py must accept the example and reject dangerous values."""
import pathlib
import subprocess
import sys
import tempfile

root = pathlib.Path(__file__).resolve().parent.parent
base = (root / "config.env.example").read_text()


def run(**kw):
    text = base
    for k, v in kw.items():
        text = "\n".join(f"{k}={v}" if x.startswith(k + "=") else x for x in text.splitlines())
    with tempfile.TemporaryDirectory() as d:
        c = pathlib.Path(d) / "c.env"
        c.write_text(text)
        r = subprocess.run([sys.executable, root / "render.py", c, d + "/out"], capture_output=True, text=True)
        rendered = {str(p.relative_to(d + "/out/rootfs")): p.read_text()
                    for p in pathlib.Path(d).glob("out/rootfs/**/*") if p.is_file()}
        return r.returncode, r.stderr.strip(), rendered


bad = 0


def check(name, ok, info=""):
    global bad
    bad += not ok
    print("ok  " if ok else "FAIL", name, "" if ok else info)


rc, err, files = run()
check("example renders", rc == 0, err)
check("no mgmt port by default", "etc/systemd/network/10-mgmt.link" not in files)
check("single queue has no range", "to 0\n" in run(SURICATA_CPUS="2")[2]["etc/nftables.d/50-ips.nft"])
off = run(WG_ENABLE="no")[2]
check("WireGuard off closes its port", "51820" not in off["etc/nftables.d/30-input.nft"])
check("WireGuard off drops wg0 files", not any("wg0" in f for f in off))
hook = "https://h.example/x?a=1&b=$HOME;c"
env = pathlib.Path(tempfile.mkdtemp()) / "e"
env.write_text(run(WEBHOOK_URL=hook)[2]["etc/fwall/fwall.env"])
got = subprocess.run(["bash", "-c", f'. {env}; printf %s "$WEBHOOK_URL"'], capture_output=True, text=True).stdout
check("webhook URL survives the shell", got == hook, got)
flat = run(LAN_UNTAGGED_MAIN="yes", WAN_TYPE="wifi")[2]
check("untagged Main sits on the port itself", 'define MAIN = "lan0"' in flat["etc/nftables.d/00-defines.nft"]
      and "Address=10.10.10.1/24" in flat["etc/systemd/network/20-lan.network"]
      and "etc/systemd/network/25-vlan-main.netdev" not in flat and "etc/systemd/system/fwall-wifi.service" in flat)
check("the default has no WiFi and only tagged VLANs", "etc/systemd/system/fwall-wifi.service" not in files
      and "Address=" not in files["etc/systemd/network/20-lan.network"])
base_now, base = base, "\n".join(x for x in base.splitlines() if not x.startswith(("WAN_TYPE", "LAN_UNTAGGED")))
check("an older config.env still works", run()[0] == 0, run()[1])
base = base_now
base = base.replace("ISP_GW_IP=192.168.1.254", "ATT_GW_IP=192.168.7.254")
check("the old name of ISP_GW_IP still works", "define ISP_GW     = 192.168.7.254" in
      run()[2].get("etc/nftables.d/00-defines.nft", ""), run()[1])
base = base_now
alone = run(LAN_MAC="", MGMT_MAC="02:00:00:00:00:03", MGMT_DHCP="yes")[2]
check("no LAN card: a placeholder takes its name", "Kind=dummy" in alone["etc/systemd/network/15-lan-placeholder.netdev"]
      and "etc/systemd/network/10-lan.link" not in alone and "etc/systemd/network/15-lan-placeholder.netdev" not in files)
check("management port takes no routes from DHCP", "UseGateway=no" in alone["etc/systemd/network/20-mgmt.network"])
for name, kw in {
    "no way in at all": {"LAN_MAC": "", "MGMT_MAC": ""},
    "DHCP on a missing management port": {"MGMT_DHCP": "yes"},
    "overlapping VLANs": {"LAB_GW_CIDR": "10.10.10.1/24", "LAB_POOL": "10.10.10.100-10.10.10.200"},
    "VLAN on the ISP gateway's subnet": {"MAIN_GW_CIDR": "192.168.1.1/24", "MAIN_POOL": "192.168.1.100-192.168.1.200"},
    "pool outside subnet": {"IOT_POOL": "10.10.31.100-10.10.31.200"},
    "pool containing the router": {"IOT_POOL": "10.10.30.1-10.10.30.200"},
    "admin outside Main": {"ADMIN_IPS": "10.10.20.5"},
    "same MAC twice": {"LAN_MAC": "02:00:00:00:00:01"},
    "public VLAN": {"MAIN_GW_CIDR": "8.8.8.1/24", "MAIN_POOL": "8.8.8.100-8.8.8.200"},
    "duplicate VLAN id": {"LAB_VLAN": "10"},
    "shell characters": {"WEBHOOK_URL": "http://x/`id`"},
    "empty value": {"NVR_IP": ""},
    "admin inside a DHCP pool": {"ADMIN_IPS": "10.10.10.150"},
    "NVR inside a DHCP pool": {"NVR_IP": "10.10.20.150"},
    "port out of range": {"WG_PORT": "70000"},
    "bad host name": {"HOSTNAME": "my router"},
    "bad time zone": {"TIMEZONE": "../etc/passwd"},
}.items():
    rc, err, _ = run(**kw)
    check("rejects " + name, rc != 0 and "Traceback" not in err, err or "accepted")
sys.exit(bad > 0)
