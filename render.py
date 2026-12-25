#!/usr/bin/env python3
"""Render rootfs/ templates into build/ using config.env. Standard library only.

  <TOKEN>                 replaced by a config or derived value
  #@if KEY / #@if KEY=v   keep the block when KEY is set and not "no" / equals v
  #@if !KEY               negation;  #@endif closes. Blocks do not nest.

A file that renders to nothing but whitespace is not written, so whole files can
be made optional. Any unknown token is a hard error.
"""
import ipaddress as ip
import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent
# Settings that came later. A config.env without them keeps its old meaning.
DEFAULTS = {"WAN_TYPE": "ethernet", "LAN_UNTAGGED_MAIN": "no", "MGMT_DHCP": "no"}
# Old name: new name. Old config files keep working.
RENAMED = {"ATT_GW_IP": "ISP_GW_IP"}
ZONES = ("MAIN", "LAB", "IOT", "OOB")
OPTIONAL = {"LAN_MAC", "MGMT_MAC", "WEBHOOK_URL", "ADMIN_IPS", "WG_ADMIN_IPS"}
MAC = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def die(msg):
    sys.exit(f"render: {msg}")


def load(path):
    cfg = {}
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            die(f"{path.name}:{n}: expected KEY=value")
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if re.search(r"[\"'`\\\n<>]", v):
            die(f"{path.name}:{n}: {k.strip()} contains a forbidden character")
        cfg[k.strip()] = v
    return cfg


def derive(c, example):
    for old, new in RENAMED.items():
        if old in c:
            c.setdefault(new, c.pop(old))
    for k, v in DEFAULTS.items():
        c.setdefault(k, v)
    missing = [k for k in example if k not in c]
    if missing:
        die("missing keys: " + ", ".join(missing))
    unknown = [k for k in c if k not in example]
    if unknown:
        die("unknown keys (typo?): " + ", ".join(unknown))
    empty = [k for k, v in c.items() if not v and k not in OPTIONAL]
    if empty:
        die("empty values: " + ", ".join(empty))

    for k in ("WAN_MAC", "LAN_MAC", "MGMT_MAC"):
        c[k] = c[k].lower()
        if c[k] and not MAC.match(c[k]):
            die(f"{k} is not a MAC address")
    macs = [c[k] for k in ("WAN_MAC", "LAN_MAC", "MGMT_MAC") if c[k]]
    if c["MGMT_DHCP"] == "yes" and not c["MGMT_MAC"]:
        die("MGMT_DHCP=yes needs a MGMT_MAC")
    if not c["LAN_MAC"] and not c["MGMT_MAC"]:
        die("without a LAN card, set MGMT_MAC: otherwise nobody can log in")
    if len(set(macs)) != len(macs):
        die("two interfaces share a MAC address")
    for k in ("WAN_IF", "LAN_SFP_IF"):
        if not re.match(r"^[a-z][a-z0-9]{1,9}$", c[k]):
            die(f"{k}: use a short lower-case name")
    for k in ("WG_ENABLE", "TAILSCALE_ENABLE", "IPS_EAST_WEST", "LAN_UNTAGGED_MAIN", "MGMT_DHCP"):
        if c[k] not in ("yes", "no"):
            die(f"{k} must be yes or no")
    for k, pat in (("HOSTNAME", r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"), ("DOMAIN", r"[a-z0-9-]+(\.[a-z0-9-]+)*"),
                   ("VECTOR_VERSION", r"\d+\.\d+\.\d+"), ("TIMEZONE", r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*")):
        if not re.fullmatch(pat, c[k]):
            die(f"{k} is malformed")
    if pathlib.Path("/usr/share/zoneinfo/UTC").exists() and not pathlib.Path("/usr/share/zoneinfo", c["TIMEZONE"]).is_file():
        die("TIMEZONE: no such zone, see: timedatectl list-timezones")
    for k in ("WG_PORT", "SIEM_PORT"):
        if not re.fullmatch(r"[0-9]{1,5}", c[k]) or not 1 <= int(c[k]) <= 65535:
            die(f"{k} is not a port number")
    if c["WAN_TYPE"] not in ("ethernet", "wifi"):
        die("WAN_TYPE must be ethernet or wifi")
    if c["SIEM_TYPE"] not in ("loki", "opensearch"):
        die("SIEM_TYPE must be loki or opensearch")
    if c["SURICATA_SOURCE"] not in ("ppa", "archive"):
        die("SURICATA_SOURCE must be ppa or archive")

    nets = {}
    try:
        for z in ZONES + ("WG",):
            i = ip.IPv4Interface(c[f"{z}_GW_CIDR"])
            nets[z] = i.network
            c[f"{z}_NET"], c[f"{z}_GW"] = str(i.network), str(i.ip)
            if i.ip in (i.network.network_address, i.network.broadcast_address):
                die(f"{z}_GW_CIDR must be a host address, for example 10.10.10.1/24")
        for z in ZONES:
            a, b = (ip.IPv4Address(x.strip()) for x in c[f"{z}_POOL"].split("-"))
            if not (a in nets[z] and b in nets[z] and a <= b):
                die(f"{z}_POOL is not inside {nets[z]}")
            if a <= ip.IPv4Address(c[f"{z}_GW"]) <= b:
                die(f"{z}_POOL contains the router address")
            c[f"{z}_POOL"] = f"{a} - {b}"
            if not 2 <= int(c[f"{z}_VLAN"]) <= 4094:
                die(f"{z}_VLAN out of range")
            c[f"{z}_IF"] = f"{c['LAN_SFP_IF']}.{c[f'{z}_VLAN']}"
        if c["LAN_UNTAGGED_MAIN"] == "yes":
            c["MAIN_IF"] = c["LAN_SFP_IF"]
        isp = ip.IPv4Address(c["ISP_GW_IP"])
        hosts = {k: ip.IPv4Address(c[k]) for k in ("NVR_IP", "SIEM_SERVER_IP", "PROMETHEUS_IP")}
        for key, zone in (("ADMIN_IPS", "MAIN"), ("WG_ADMIN_IPS", "WG")):
            for a in filter(None, c[key].split(",")):
                if ip.IPv4Address(a.strip()) not in nets[zone]:
                    die(f"{key}: {a} is not inside {nets[zone]}")
                if key == "ADMIN_IPS":
                    hosts[f"ADMIN_IPS {a.strip()}"] = ip.IPv4Address(a.strip())
        # Rights are tied to these addresses, so DHCP must never lease them to a stranger.
        for k, h in hosts.items():
            for z in ZONES:
                a, b = (ip.IPv4Address(x) for x in c[f"{z}_POOL"].split(" - "))
                if a <= h <= b:
                    die(f"{k} is inside {z}_POOL: DHCP could give it to any device")
    except ValueError as e:
        die(str(e))
    if len({c[f"{z}_VLAN"] for z in ZONES}) != len(ZONES):
        die("VLAN IDs must be unique")
    everything = list(nets.items()) + [("emergency port", ip.IPv4Network("192.168.254.0/24")),
                                       ("ISP gateway", ip.IPv4Network(f"{isp}/24", strict=False))]
    for n, (za, a) in enumerate(everything):
        if za in nets and not a.is_private:
            die(f"{za} network {a} is not private")
        for zb, b in everything[n + 1:]:
            if a.overlaps(b):
                die(f"{za} network {a} overlaps {zb} network {b}")
    for k, h in hosts.items():
        if k not in c:
            continue
        if not any(h in nets[z] for z in ZONES):
            die(f"{k} is not in any VLAN")
        c[k.replace("_IP", "_IF") if k != "NVR_IP" else "NVR_IF"] = next(
            c[f"{z}_IF"] for z in ZONES if h in nets[z])

    admins = [a.strip() for a in c["ADMIN_IPS"].split(",") if a.strip()]
    if not admins and not c["MGMT_MAC"]:
        print("render: warning: no ADMIN_IPS and no MGMT_MAC; SSH works only from OOB",
              file=sys.stderr)
    # nft rejects an empty anonymous set, so fall back to an address that never matches.
    c["ADMIN_SET"] = ", ".join(admins) or "192.0.2.255"
    c["WG_ADMIN_SET"] = ", ".join(
        a.strip() for a in c["WG_ADMIN_IPS"].split(",") if a.strip()) or "192.0.2.255"

    home = [str(nets[z]) for z in ZONES]
    if c["WG_ENABLE"] == "yes":
        home.append(str(nets["WG"]))
    if c["TAILSCALE_ENABLE"] == "yes":
        home.append("100.64.0.0/10")
    c["HOME_NETS"] = ", ".join(home)
    c["HOME_NETS_YAML"] = ",".join(home)
    try:
        cpus = [int(x) for x in c["SURICATA_CPUS"].split(",")]
    except ValueError:
        die("SURICATA_CPUS must be a comma-separated list of core numbers")
    if min(cpus) < 0:
        die("SURICATA_CPUS: core numbers start at 0")
    if len(set(cpus)) != len(cpus):
        die("SURICATA_CPUS has duplicates")
    last = len(cpus) - 1
    c["SURICATA_CPU_LIST"] = ", ".join(map(str, cpus))
    c["NFT_QUEUES"] = f"0-{last}" if last else "0"
    c["SURICATA_QUEUES"] = f"0:{last}" if last else "0"
    if not c["DNS_BLOCKLIST_URL"].startswith("https://"):
        die("DNS_BLOCKLIST_URL must be https")
    if c["WEBHOOK_URL"] and not c["WEBHOOK_URL"].startswith(("http://", "https://")):
        die("WEBHOOK_URL must be http(s)")
    if not re.fullmatch(r"[0-9a-f]{64}", c["VECTOR_SHA256"]):
        die("VECTOR_SHA256 must be 64 hex digits")
    return c


def cond(expr, c):
    neg = expr.startswith("!")
    k, _, v = expr.lstrip("!").partition("=")
    if k not in c:
        die(f"unknown key in #@if: {k}")
    return ((c[k] == v) if v else c[k] not in ("", "no")) != neg


def render(text, c, name):
    out, keep, inside = [], True, False
    for line in text.splitlines(keepends=True):
        s = line.strip()
        if s.startswith("#@if "):
            if inside:
                die(f"{name}: nested #@if")
            inside, keep = True, cond(s[5:].strip(), c)
        elif s == "#@endif":
            inside, keep = False, True
        elif keep:
            out.append(line)
    if inside:
        die(f"{name}: unclosed #@if")

    def sub(m):
        if m[1] not in c:
            die(f"{name}: unresolved placeholder {m[0]}")
        return c[m[1]]
    return re.sub(r"<([A-Z][A-Z0-9_]+)>", sub, "".join(out))


def main():
    src = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "config.env"
    dst = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "build"
    if not src.exists():
        die(f"{src} not found; copy config.env.example to config.env first")
    c = derive(load(src), load(ROOT / "config.env.example"))
    if dst.exists():
        if any(dst.iterdir()) and not (dst / ".fwall-build").exists():
            die(f"{dst} is not empty and was not made by render.py")
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    (dst / ".fwall-build").touch()
    count = 0
    for p in sorted((ROOT / "rootfs").rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        rel = p.relative_to(ROOT / "rootfs")
        text = render(p.read_text(), c, str(rel))
        if not text.strip():
            continue
        t = dst / "rootfs" / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(text)
        t.chmod(p.stat().st_mode & 0o755)
        count += 1
    print(f"rendered {count} files into {dst}")


if __name__ == "__main__":
    main()
