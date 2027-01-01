#!/usr/bin/env python3
"""The program that bans addresses by itself, and the role's check of the management port. Needs no root and no router."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "rootfs/usr/local/lib/fwall"))
sys.dont_write_bytecode = True


def load(path):
    loader = importlib.machinery.SourceFileLoader(pathlib.Path(path).stem.replace("-", "_"), str(ROOT / path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def check(good, what):
    print("ok  " if good else "FAIL", what)
    if not good:
        sys.exit(1)


def alert(src="8.8.4.4", dst="10.1.2.3", severity=1, confidence="High", action="allowed", sid=1):
    return json.dumps({"event_type": "alert", "src_ip": src, "dest_ip": dst, "dest_port": 22, "alert": {
        "signature": "made up", "signature_id": sid, "severity": severity, "action": action,
        "metadata": {"confidence": [confidence]}}}, separators=(",", ":")) + "\n"


banned_after = [0.0]


def respond(lines, ips=True, allow="", nft=0, pause=0.0):
    """Feed lines to the responder. Returns what it banned and what it reported."""
    r = load("rootfs/usr/local/sbin/fwall-responder")
    banned, told = [], []
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
        f.write(allow)
        f.flush()
        r.ALLOW = f.name
        os.environ["INTERNAL_NETS"] = "10.1.0.0/16"

        def run(*cmd, **_):
            if cmd[0] == "nft":
                banned.append(cmd[-1])
                banned_after[0] = time.time()
                return subprocess.CompletedProcess(cmd, nft, "", "no")
            out = json.dumps([{"addr_info": [{"local": "203.0.113.5"}]}]) if "-j" in cmd else "default via 9.9.9.1 dev wan0"
            return subprocess.CompletedProcess(cmd, 0, out, "")
        r.run, r.follow, r.ips_mode = run, lambda path: iter(lines), lambda: ips
        r.notify, r.log = lambda *a: (time.sleep(pause), told.append(a)), lambda *a: None
        r.main()
    return banned, told


banned, told = respond([alert()])
check(banned == ["{ 8.8.4.4 timeout 1h }"] and "banned 8.8.4.4" in told[0][2], "bans the outside address of a serious, certain alert")
check(respond([alert(src="10.1.2.3", dst="8.8.4.4")])[0] == ["{ 8.8.4.4 timeout 1h }"], "also when the inside started it")
check(respond([alert(src="2a00:1450::5")])[0] == ["{ 2a00:1450::5 timeout 1h }"], "IPv6 too")
for what, line in {"uncertain": alert(confidence="Medium"), "minor": alert(severity=2, action="blocked"), "inside only": alert(src="10.1.1.1"),
                   "the ISP's gateway": alert(src="9.9.9.1"), "no address": alert(src="x", dst="y"),
                   "broken line": '{"event_type":"alert"', "no details": '{"event_type":"alert"}'}.items():
    check(respond([line])[0] == [], f"never bans: {what}")
check(respond([alert()], allow="# ours\nnonsense/99\n8.8.4.0/24  # resolver\n")[0] == [], "never bans an address of ban-allow.txt, also after a typo in it")
banned, told = respond([alert()], ips=False)
check(banned == [] and "would ban 8.8.4.4" in told[0][2], "only reports in IDS mode")
banned, told = respond([alert(src=f"8.8.{n // 250}.{n % 250 + 1}", sid=n) for n in range(90)])
check(len(banned) == 60 and sum(t[1] == "Ban limit reached" for t in told) == 1, "stops at 60 bans an hour and says so once")
check(len(respond([alert()] * 50)[1]) == 1, "reports the same alert once")
check("banned" not in respond([alert()], nft=1)[1][0][2], "a failed ban is not reported as done")
start = time.time()
respond([alert(src="10.1.1.1", dst=f"10.1.{n >> 8}.{n & 255}", action="blocked", sid=n) for n in range(20000)])
check(time.time() - start < 20, "a flood of different alerts does not slow it down")

start = time.time()
banned, _ = respond([alert(src=f"8.8.1.{n}", sid=n) for n in range(1, 21)], pause=0.1)
check(len(banned) == 20 and banned_after[0] - start < 1, "a slow or dead webhook does not delay the bans")

with contextlib.redirect_stdout(io.StringIO()):       # Ansible sends it its input; without any it reports that and ends
    sys.stdin = io.StringIO("")
    i = load("ansible/collection/roles/router/files/inspect_router.py")
i.os.path.isdir = lambda path: False
c = {"MGMT_DHCP": "yes", "MGMT_MAC": "m", "WAN_MAC": "w"} | {f"{z}_NET": f"10.20.{n}.0/24" for n, z in enumerate(("MAIN", "LAB", "IOT", "OOB"))}


def clash(mgmt, wan):
    def link(name, nets):
        return {"ifname": name, "addr_info": [{"local": n.split("/")[0], "prefixlen": int(n.split("/")[1]), "scope": "global"} for n in nets]}
    i.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps([link("mgmt0", mgmt), link("wan0", wan)]), "")
    return i.mgmt_clash(c, {"mgmt0": "m", "wan0": "w"})


check(clash(["10.9.0.2/24"], ["192.0.2.5/24"]) is None, "management port in a network of its own")
check("LAB_GW_CIDR" in clash(["10.20.1.9/24"], []), "management port in the lab's network")
check("WAN" in clash(["192.0.2.9/24"], ["192.0.2.5/24", "198.51.100.5/24"]), "management port in the first of two WAN networks")
