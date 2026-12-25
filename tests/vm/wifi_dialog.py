#!/usr/bin/env python3
"""Answers `install.sh setup` over a real terminal, as a sudo user, for wifi.sh."""
import os
import pty
import re
import select
import sys
import time

cmd = "su - alice -c 'cd fwall && sudo ./install.sh setup'"
pid, fd = pty.fork()
if pid == 0:
    os.execvp("ssh", ["ssh", "-tt", "-i", sys.argv[1], "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                      "-o", "LogLevel=ERROR", "-p", "2201", "root@127.0.0.1", cmd])
passwords, buf, end = ["wrong password", 'correct horse "9"'], "", time.time() + 540


def row(text):
    """The number in front of the last listed line that holds this text."""
    return re.findall(rf"(?m)^ +(\d+)  .*{text}", buf)[-1]


def answer(q):
    if "Port to the internet" in q:
        return row("02:00:00:00:00:00")
    if "Port to your network" in q:
        return row("52:54:00:00:00:02")
    if "Emergency port" in q:
        return row("52:54:00:00:00:03")
    if "Which WiFi network" in q:
        return row("Home")
    if "Password for" in q:
        return passwords.pop(0)
    if "router" in q and "WiFi network's" in q:
        return "192.168.50.1"
    return {"Use it anyway": "n", "Deploy now": "y", "CPU cores": "0,1"}.get(next(
        (k for k in ("Use it anyway", "Deploy now", "CPU cores") if k in q), ""), "")


while time.time() < end:
    if select.select([fd], [], [], 5)[0]:
        try:
            data = os.read(fd, 4096).decode(errors="replace")
        except OSError:
            break
        if not data:
            break
        print(data, end="", flush=True)
        buf += data.replace("\r", "")
    q = buf.rsplit("\n", 1)[-1]
    if q.endswith(": ") and (q.startswith("  ") or q.startswith("Number to")):
        os.write(fd, (answer(q) + "\n").encode())
        buf += "\n"
