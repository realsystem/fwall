"""Look at a router and compare it with the wanted settings. Changes nothing.

Reads a JSON question from standard input, because settings can hold a secret and
a command line is visible to every user. Prints a JSON answer without secrets.
"""
import glob
import hashlib
import ipaddress as ip
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

SECRET = {"WEBHOOK_URL"}
LIB = "/var/lib/fwall"
TRANSACTION = "/var/lib/realsystem/fwall.transaction"


def run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", "not installed")


def read(path, default=""):
    try:
        return pathlib.Path(path).read_text().strip()
    except OSError:
        return default


def nics():
    """Physical cards: name -> permanent MAC address, read like install.sh does."""
    found = {}
    for path in glob.glob("/sys/class/net/*/device"):
        name = path.split("/")[4]
        words = run("ethtool", "-P", name).stdout.lower().split()
        mac = words[2] if len(words) > 2 and words[2].count(":") == 5 else read(f"/sys/class/net/{name}/address")
        found[name] = mac
    return found


def ssh_connection():
    """sudo drops SSH_CONNECTION on a machine that is not a router yet, so ask the parents."""
    pid = os.getpid()
    while pid > 1:
        try:
            for item in pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                if item.startswith(b"SSH_CONNECTION="):
                    return item.split(b"=", 1)[1].decode()
            pid = int(re.search(r"^PPid:\s*(\d+)", read(f"/proc/{pid}/status"), re.M)[1])
        except (OSError, TypeError):
            break
    return ""


def login_nic(connection):
    parts = connection.split()
    if len(parts) != 4:
        return ""
    for link in json.loads(run("ip", "-j", "addr").stdout or "[]"):
        if any(a.get("local") == parts[2] for a in link.get("addr_info", [])):
            return link["ifname"]
    return ""


def mgmt_clash(c, cards):
    """The management port loses its way back if its network is also behind another port."""
    if c["MGMT_DHCP"] != "yes" or os.path.isdir("/etc/systemd/network/20-mgmt.network.d"):
        return None    # with a drop-in, someone has arranged the routes by hand
    nets = {}
    for link in json.loads(run("ip", "-j", "-4", "addr").stdout or "[]"):
        nets.setdefault(cards.get(link["ifname"]), []).extend(
            ip.IPv4Interface(f"{a['local']}/{a['prefixlen']}").network for a in link["addr_info"] if a["scope"] == "global")
    others = {f"{z}_GW_CIDR": ip.IPv4Network(c[f"{z}_NET"]) for z in ("MAIN", "LAB", "IOT", "OOB")}
    others.update({"the WAN card": n for n in nets.get(c["WAN_MAC"], [])})
    for n in nets.get(c["MGMT_MAC"], []):
        for name, o in others.items():
            if n.overlaps(o) and str(n) != "192.168.254.0/24":
                return f"the management port is in {n}, and so is {name}"
    return None


def pending():
    """Unfinished changes that end by themselves: confirmed, or rolled back."""
    out = []
    if os.path.exists(f"{LIB}/net-pending"):
        out.append("a network change waits for: fwall-net confirm")
    if os.path.exists(f"{LIB}/nft/pending"):
        out.append("a firewall change waits for: fwall-fw confirm")
    if run("systemctl", "is-active", "-q", "fwall-transaction.service", "fwall-transaction-boot.service").returncode == 0:
        out.append("another run of this role is still working, or is undoing its change")
    return out


def checkout(path):
    if not os.path.isdir(path + "/.git"):
        return {"exists": os.path.exists(path) and bool(os.listdir(path)), "head": "", "changes": []}
    return {"exists": True, "head": run("git", "-C", path, "rev-parse", "HEAD").stdout.strip(),
            "changes": run("git", "-C", path, "status", "--porcelain").stdout.splitlines()}


def state(path, config):
    """missing, ok or unreadable, and whether it was written for exactly these settings."""
    if not os.path.exists(path):
        return {"status": "missing", "version": "", "settings_match": False}
    try:
        s = json.loads(pathlib.Path(path).read_text())
        digest = hashlib.sha256((s["salt"] + config).encode()).hexdigest()
        return {"status": "ok", "version": str(s["version"]), "settings_match": s["settings_sha256"] == digest}
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "unreadable", "version": "", "settings_match": False}


def renderer(text, where):
    """render.py as a module, without needing a checkout."""
    space = {"__name__": "render", "__file__": where}
    exec(compile(text, where, "exec"), space)
    return space


def check_config(r, config, example):
    with tempfile.TemporaryDirectory() as d:
        wanted, ex = pathlib.Path(d, "settings"), pathlib.Path(d, "config.env.example")
        wanted.write_text(config)
        ex.write_text(example)
        try:
            return r["derive"](r["load"](wanted), r["load"](ex)), None
        except SystemExit as e:
            return None, str(e).removeprefix("render: ")


def differences(r, path, config):
    """[{setting, current, wanted}] between an existing config.env and the variables."""
    if not os.path.isfile(path):
        return None
    with tempfile.TemporaryDirectory() as d:
        t = pathlib.Path(d, "wanted")
        t.write_text(config)
        new = r["load"](t)
    try:
        old = r["load"](pathlib.Path(path))
    except SystemExit as e:
        return [{"setting": path, "current": str(e), "wanted": "a readable file"}]
    for a, b in r["RENAMED"].items():
        if a in old:
            old.setdefault(b, old.pop(a))
    for k, v in r["DEFAULTS"].items():
        old.setdefault(k, v)

    def plain(k, v):
        v = ",".join(x.strip() for x in v.split(","))
        return v.lower() if k.endswith("_MAC") else v
    out = []
    for k in sorted(old.keys() | new.keys()):
        a, b = (None if k not in x else plain(k, x[k]) for x in (old, new))
        if a != b:
            hide = k in SECRET
            out.append({"setting": k, "current": ("(set)" if a else "(empty)") if hide else a,
                        "wanted": ("(set, different)" if b and a else "(set)" if b else "(empty)") if hide else b})
    return out


def refused(entry, c, cards):
    """Why fwall does not already allow this connection to the router, or None."""
    try:
        who = ip.IPv4Network(str(entry["address"]))
        port, proto = int(entry["port"]), str(entry.get("proto", "tcp"))
    except (KeyError, ValueError, TypeError) as e:
        return f"malformed entry: {e}"

    def inside(*nets):
        return any(who.subnet_of(ip.IPv4Network(n)) for n in nets if n)
    zones = [c[f"{z}_NET"] for z in ("MAIN", "LAB", "IOT", "OOB")]
    if c["WG_ENABLE"] == "yes":
        zones.append(c["WG_NET"])
    if c["TAILSCALE_ENABLE"] == "yes":
        zones.append("100.64.0.0/10")
    if proto == "udp" and port == int(c["WG_PORT"]) and c["WG_ENABLE"] == "yes":
        return None
    if (port, proto) in ((53, "udp"), (53, "tcp"), (123, "udp")):
        return None if inside(*zones) else "DNS and NTP are only for the internal networks"
    if (port, proto) == (9100, "tcp"):
        return None if inside(c["PROMETHEUS_IP"]) else "metrics are only for fwall_prometheus_ip"
    if (port, proto) == (22, "tcp"):
        ok = [a.strip() for a in c["ADMIN_IPS"].split(",")] + [c["OOB_NET"]]
        if c["WG_ENABLE"] == "yes":
            ok += [a.strip() for a in c["WG_ADMIN_IPS"].split(",")]
        if c["TAILSCALE_ENABLE"] == "yes":
            ok.append("100.64.0.0/10")
        if c["LAN_UNTAGGED_MAIN"] == "yes":
            ok.append(c["MAIN_NET"])
        if c["MGMT_MAC"]:
            ok.append("192.168.254.0/24")
            # That port may sit on any network: take what the card has now.
            names = [n for n, m in cards.items() if m == c["MGMT_MAC"]]
            for link in json.loads(run("ip", "-j", "-4", "addr").stdout or "[]"):
                if link["ifname"] in names:
                    ok += [str(ip.IPv4Interface(f"{a['local']}/{a['prefixlen']}").network) for a in link["addr_info"]]
        return None if inside(*ok) else "SSH is only for fwall_admin_ips, fwall_wg_admin_ips, OOB and the management port"
    return "the router offers nothing on this port"


def plan(path, config):
    """What a deploy would change: the files that this version renders, against the live ones."""
    with tempfile.TemporaryDirectory() as d:
        os.chmod(d, 0o700)
        pathlib.Path(d, "settings").write_text(config)
        r = run(sys.executable, "-B", path + "/render.py", d + "/settings", d + "/build")
        if r.returncode:
            return {"error": (r.stderr or r.stdout).strip()}
        top = pathlib.Path(d, "build/rootfs")
        want = {str(p.relative_to(top)): p.read_bytes() for p in top.rglob("*") if p.is_file()}
    changed = [f for f, data in want.items()
               if not os.path.isfile("/" + f) or pathlib.Path("/" + f).read_bytes() != data]
    old = set(read(LIB + "/manifest").splitlines()) - want.keys()
    removed = [f for f in old if os.path.exists("/" + f)]
    # fwall-fw saves nftables files itself, and removes the ones that are gone.
    files = sorted(changed + removed)
    return {"files": files,
            "firewall": any(re.match(r"etc/nftables\.(conf|d/)", f) for f in files),
            "network": any(re.match(r"etc/systemd/network/.*\.(network|netdev)$", f) for f in files)}


def reboot_reasons(c, cards, installed, booted):
    if not installed:
        return []
    if not booted:
        return ["fwall is installed, and becomes active at the next boot"]
    out = []
    for name, mac in ((c["WAN_IF"], c["WAN_MAC"]), (c["LAN_SFP_IF"], c["LAN_MAC"]), ("mgmt0", c["MGMT_MAC"])):
        if cards.get(name, "") != mac:
            out.append(f"{name} is now {cards.get(name) or 'no real card'}, the settings say {mac or 'none'}")
    return out


def main():
    q = json.load(sys.stdin)
    config, path = q.get("config", ""), q["checkout"]
    cards, conn = nics(), ssh_connection()
    os_release = dict(re.findall(r'^(\w+)="?([^"\n]*)', read("/etc/os-release"), re.M))
    installed = os.path.exists(LIB + "/manifest")
    booted = os.path.exists("/run/fwall-fw.state")
    git = checkout(path)
    a = {
        "os": f"{os_release.get('ID')} {os_release.get('VERSION_ID')}",
        "arch": os.uname().machine,
        "installed": installed, "booted": booted,
        "managed": os.path.isfile(path + "/config.env"),
        "pending": pending(),
        "leftover": os.path.isdir(TRANSACTION),
        "nics": cards, "over_ssh": bool(conn), "login_nic": login_nic(conn),
        "missing_tools": [t for t in ("git", "ethtool") if not shutil.which(t)],
        "ppa": bool(glob.glob("/etc/apt/sources.list.d/*oisf*suricata*")),
        "ssh_key": any(os.path.getsize(f) for f in glob.glob("/home/*/.ssh/authorized_keys")
                       + glob.glob("/root/.ssh/authorized_keys")),
        "vector": run("dpkg-query", "-W", "-f", "${Version}", "vector").stdout.split("-")[0],
        "wifi_password": os.path.exists("/etc/fwall/wifi.cred"),
        "cpus": os.cpu_count(), "var_free_gb": shutil.disk_usage("/var").free // 2**30,
        "checkout": git, "state": state(q["state_file"], config),
        "config_error": None, "allow_errors": [], "differences": None, "plan": None, "reboot": [],
    }
    r = renderer(q["render"], path + "/render.py")
    c, a["config_error"] = check_config(r, config, q["example"])
    if c:
        a["differences"] = differences(r, q.get("compare_with") or path + "/config.env", config)
        a["mgmt_clash"] = mgmt_clash(c, cards)
        a["reboot"] = reboot_reasons(c, cards, installed, booted)
        for e in q.get("allow", []):
            why = refused(e, c, cards)
            if why:
                a["allow_errors"].append(f"{e}: {why}")
        if q.get("version") and git["head"] == q["version"]:
            a["plan"] = plan(path, config)
    print(json.dumps(a))


try:
    main()
except Exception as e:  # The text of an exception could quote a setting, so show only its place.
    print(json.dumps({"crash": f"{type(e).__name__} in line {e.__traceback__.tb_next.tb_lineno}"}))
