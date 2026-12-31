"""Does the router do its job? Asks the running services. Changes nothing.

Input: JSON on standard input. gate=true asks only what must work before a change
is kept, and leaves out what needs minutes to settle.
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

GOOD = ("internetsociety.org", "debian.org", "cloudflare.com")   # signed
BROKEN = ("dnssec-failed.org", "rhybar.cz")                      # signed wrongly, on purpose
CORE = ["systemd-networkd", "nftables", "unbound", "kea-dhcp4-server", "ssh", "chrony"]
REST = ["suricata", "vector", "prometheus-node-exporter", "fwall-responder", "fwall-nfq-watchdog",
        "fwall-health.timer", "fwall-metrics.timer", "fwall-logrotate.timer", "fwall-blocklist.timer", "fwall-rules.timer"]
q = json.load(sys.stdin)
problems, warnings = [], []


def run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 1, "", str(e))


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def addresses(nic):
    links = json.loads(run("ip", "-j", "-4", "addr", "show", "dev", nic).stdout or "[]")
    return [a["local"] for x in links for a in x.get("addr_info", [])]


def dig(name, *extra):
    text = run("dig", "+dnssec", "+time=4", "+tries=1", *extra, "@127.0.0.1", name, "A").stdout
    status = re.search(r"status: (\w+)", text)
    flags = re.search(r"flags: ([a-z ]*);", text)
    return status[1] if status else "no answer", " ad" in f" {flags[1]}" if flags else False


env = dict(re.findall(r"^(\w+)='?([^'\n]*)", read("/etc/fwall/fwall.env"), re.M))
if not env:
    print(json.dumps({"problems": ["fwall is not installed here: no /etc/fwall/fwall.env"], "warnings": []}))
    sys.exit()
wan, lan = env["WAN_IF"], env["LAN_IF"]
need_wan = problems if q["require_wan"] else warnings

for unit in CORE + ([] if q["gate"] else REST):
    s = run("systemctl", "is-active", unit).stdout.strip()
    if s != "active":
        problems.append(f"{unit} is {s or 'unknown'} (journalctl -u {unit})")

fw = read("/run/fwall-fw.state").strip()
if fw != "ok":
    problems.append(f"firewall state is '{fw or 'unknown'}', not 'ok' (fwall-fw status)")
for chain in ("input", "forward"):
    if "policy drop" not in run("nft", "list", "chain", "inet", "fwall", chain).stdout:
        problems.append(f"the firewall chain '{chain}' is not loaded with policy drop (nft list ruleset)")
if read("/proc/sys/net/ipv4/ip_forward").strip() != "1":
    problems.append("the kernel does not forward packets (sysctl net.ipv4.ip_forward)")

if not addresses(wan):
    need_wan.append(f"{wan} has no address (networkctl status {wan})")
if not any(run("ping", "-n", "-c1", "-W2", "-I", wan, t).returncode == 0 for t in ("1.1.1.1", "8.8.8.8", "9.9.9.9")):
    need_wan.append(f"no reply from the internet through {wan} (networkctl status {wan})")

local = re.search(r'local-data: "(\S+) IN A ([\d.]+)"', read("/etc/unbound/unbound.conf.d/fwall.conf"))
if local:
    got = run("dig", "+short", "+time=3", "+tries=1", "@" + env["MAIN_GW"], local[1], "A").stdout.split()
    if got != [local[2]]:
        problems.append(f"the resolver on {env['MAIN_GW']} does not answer {local[1]} (journalctl -u unbound)")
if ("NOERROR", True) not in (dig(n) for n in GOOD):
    need_wan.append("the resolver gives no validated (DNSSEC) answer (journalctl -u unbound)")
else:
    tested = False
    for n in BROKEN:
        # The name must exist when validation is off. Otherwise SERVFAIL proves nothing.
        if dig(n, "+cd")[0] != "NOERROR":
            continue
        status = dig(n)[0]
        if status == "NOERROR":
            problems.append(f"the resolver accepted the bad signature of {n}: DNSSEC validation is off")
        tested = tested or status == "SERVFAIL"
    if not tested:
        warnings.append("rejecting a bad DNSSEC signature could not be tested: no test domain answered")

if read(f"/sys/class/net/{lan}/carrier").strip() != "1":
    warnings.append(f"{lan} has no link: DHCP on the LAN was not checked")
else:
    names = re.search(r'"interfaces": \[(.*?)\]', read("/etc/kea/kea-dhcp4.conf"))
    listening = run("ss", "-Hlunp", "sport = :67").stdout
    for nic in re.findall(r'"([^"]+)"', names[1]) if names else []:
        have = addresses(nic)
        if not have:
            problems.append(f"{nic} has no address (networkctl status {nic})")
        elif not any(re.search(rf"\s{re.escape(a)}(%\S+)?:67\s.*kea", listening) for a in have):
            problems.append(f"no DHCP service on {nic} (journalctl -u kea-dhcp4-server)")

if not q["gate"]:
    for f, what in (("/var/lib/fwall/net-pending", "network"), ("/var/lib/fwall/nft/pending", "firewall")):
        if os.path.exists(f):
            problems.append(f"a {what} change is not confirmed (fwall-net status, fwall-fw status)")
    r = run("fwall-fw", "check", "/etc")
    if r.returncode:
        problems.append("the saved firewall is not valid (fwall-fw check /etc)")
    # A deploy by hand that was never applied: harmless now, surprising later.
    staged = "/var/lib/fwall/staged/nftables.d/"
    if any(read(f) != read("/etc/nftables.d/" + os.path.basename(f)) for f in glob.glob(staged + "*.nft")):
        warnings.append("a different firewall is staged but not applied (fwall-fw apply)")
    if q.get("vector_version"):
        v = run("dpkg-query", "-W", "-f", "${Version}", "vector").stdout.split("-")[0]
        if v != q["vector_version"]:
            problems.append(f"Vector is {v or 'missing'}, the settings say {q['vector_version']}")
    health = "/run/fwall-health.json"
    try:
        age = time.time() - os.path.getmtime(health)
        with open(health) as f:
            h = json.load(f)
        if age > 180:
            problems.append(f"the last health check was {age:.0f} s ago (systemctl status fwall-health.timer)")
        h["down"].pop("unconfirmed", None)    # checked above, and this one is up to a minute old
        for name in h["down"]:
            soft = name in q["ignore"] or name == "lan-link" or (name == "wan" and not q["require_wan"]) \
                or (name == "siem" and not q["siem"])
            (warnings if soft else problems).append(f"fwall-health reports {name} down (journalctl -t fwall-notify)")
        for name, n in h.get("fails", {}).items():
            if n and name not in h["down"] and name != "unconfirmed":
                warnings.append(f"fwall-health: {name} failed the last {n} check(s)")
    except (OSError, ValueError):
        problems.append(f"no usable {health} (systemctl status fwall-health.timer)")

print(json.dumps({"problems": problems, "warnings": warnings}))
