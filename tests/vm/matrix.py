#!/usr/bin/env python3
"""Runs inside the world VM. Opens real connections and compares with the policy."""
import subprocess
import sys

# source namespace, source address, destination, port, may connect, description
T = [
    # --- internet edge
    ("main", "10.10.10.50", "1.1.1.1", 80, 1, "Main -> internet"),
    ("lab", "10.10.20.50", "1.1.1.1", 80, 1, "Lab -> internet"),
    ("iot", "10.10.30.50", "1.1.1.1", 80, 0, "IoT -> internet"),
    ("oob", "10.10.99.50", "1.1.1.1", 80, 0, "OOB -> internet"),
    ("main", "10.10.10.50", "192.168.1.254", 80, 1, "Main -> ISP gateway page"),
    ("lab", "10.10.20.50", "192.168.1.254", 80, 0, "Lab -> ISP gateway page"),
    # --- Main
    ("main", "10.10.10.50", "10.10.20.50", 22, 1, "Main -> Lab"),
    ("main", "10.10.10.50", "10.10.30.50", 80, 1, "Main -> IoT"),
    ("main", "10.10.10.50", "10.10.99.50", 22, 0, "Main non-admin -> OOB"),
    ("main", "10.10.10.10", "10.10.99.50", 22, 1, "Main admin -> OOB ssh"),
    ("main", "10.10.10.10", "10.10.99.50", 443, 1, "Main admin -> OOB https"),
    ("main", "10.10.10.10", "10.10.99.50", 8554, 0, "Main admin -> OOB unlisted port"),
    # --- Lab
    ("lab", "10.10.20.50", "10.10.10.10", 22, 0, "Lab -> Main"),
    ("lab", "10.10.20.50", "10.10.30.50", 554, 0, "Lab host -> camera"),
    ("lab", "10.10.20.30", "10.10.30.50", 554, 1, "NVR -> camera RTSP"),
    ("lab", "10.10.20.30", "10.10.30.50", 22, 0, "NVR -> camera ssh"),
    ("lab", "10.10.20.50", "10.10.99.50", 9100, 0, "Lab host -> OOB"),
    ("lab", "10.10.20.41", "10.10.99.50", 9100, 1, "Prometheus -> OOB exporter"),
    ("lab", "10.10.20.41", "10.10.99.50", 22, 0, "Prometheus -> OOB ssh"),
    # --- IoT
    ("iot", "10.10.30.50", "10.10.20.30", 554, 1, "camera -> NVR RTSP"),
    ("iot", "10.10.30.50", "10.10.20.30", 22, 0, "camera -> NVR ssh"),
    ("iot", "10.10.30.50", "10.10.20.50", 80, 0, "IoT -> Lab"),
    ("iot", "10.10.30.50", "10.10.10.10", 80, 0, "IoT -> Main"),
    ("iot", "10.10.30.50", "10.10.99.50", 22, 0, "IoT -> OOB"),
    # --- OOB
    ("oob", "10.10.99.50", "10.10.10.10", 22, 0, "OOB -> Main"),
    ("oob", "10.10.99.50", "10.10.20.50", 22, 0, "OOB -> Lab"),
    # --- the router itself
    ("main", "10.10.10.10", "10.10.10.1", 22, 1, "admin -> router ssh"),
    ("main", "10.10.10.50", "10.10.10.1", 22, 0, "Main non-admin -> router ssh"),
    ("oob", "10.10.99.50", "10.10.99.1", 22, 1, "OOB -> router ssh (anti-lockout)"),
    ("lab", "10.10.20.50", "10.10.20.1", 22, 0, "Lab -> router ssh"),
    ("iot", "10.10.30.50", "10.10.30.1", 22, 0, "IoT -> router ssh"),
    ("iot", "10.10.30.50", "10.10.99.1", 22, 0, "IoT -> router ssh through its OOB address"),
    ("iot", "10.10.30.50", "10.10.30.1", 53, 1, "IoT -> router DNS over TCP"),
    ("lab", "10.10.20.41", "10.10.20.1", 9100, 1, "Prometheus -> node_exporter"),
    ("main", "10.10.10.10", "10.10.10.1", 9100, 0, "Main -> node_exporter"),
    # --- from the internet
    ("isp", "99.100.0.1", "99.100.0.50", 22, 0, "internet -> router ssh"),
    ("isp", "99.100.0.1", "99.100.0.50", 53, 0, "internet -> router DNS"),
    ("isp", "99.100.0.1", "99.100.0.50", 9100, 0, "internet -> node_exporter"),
    ("isp", "99.100.0.1", "10.10.10.10", 22, 0, "internet -> Main by private address"),
]
PROBE = """
import socket, sys
s = socket.socket(); s.settimeout(6); s.bind((sys.argv[1], 0))
# connect() can report success when a refusal (ICMP) arrives at just the wrong moment.
# getpeername() fails unless there really is a connection.
try: s.connect((sys.argv[2], int(sys.argv[3]))); s.getpeername(); print("open")
except Exception as e: print(type(e).__name__)
"""
subprocess.run("ip -n isp route replace 10.10.0.0/16 via 99.100.0.50", shell=True)
bad = 0
for i in range(0, len(T), 6):
    batch = [(t, subprocess.Popen(["ip", "netns", "exec", t[0], "python3", "-c", PROBE, t[1], t[2], str(t[3])],
                                  stdout=subprocess.PIPE, text=True)) for t in T[i:i + 6]]
    for t, p in batch:
        got = p.communicate()[0].strip()
        ok = (got == "open") == bool(t[4])
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {t[5]:45} want {'open' if t[4] else 'blocked':8} got {got}")
subprocess.run("ip -n isp route del 10.10.0.0/16", shell=True)
print(f"{len(T) - bad}/{len(T)} passed")
sys.exit(bad > 0)
