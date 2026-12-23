"""Shared helpers for the fwall daemons. Standard library only."""
import json
import os
import pathlib
import socket
import subprocess
import syslog
import time
import urllib.error
import urllib.request

SPOOL = pathlib.Path("/var/spool/fwall")
SPOOL_MAX = 500


def log(tag, msg, err=False):
    syslog.openlog(tag)
    syslog.syslog(syslog.LOG_ERR if err else syslog.LOG_NOTICE, msg)


def run(*cmd, timeout=15, stdin=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin)
    except (subprocess.TimeoutExpired, OSError) as e:
        return subprocess.CompletedProcess(cmd, 255, "", str(e))


def notify(severity, title, body=""):
    """Queue an alert on disk and try to send it. Never raises."""
    log("fwall-notify", f"[{severity}] {title} {body}".strip(), severity == "critical")
    if not os.environ.get("WEBHOOK_URL"):
        return
    text = f"[{severity.upper()}] {socket.gethostname()}: {title}\n{body}".strip()
    # "text" suits Slack and Mattermost, "content" suits Discord; the rest is for
    # anything that reads structured JSON.
    event = {"text": text, "content": text[:1900], "severity": severity, "title": title,
             "body": body, "host": socket.gethostname(), "time": int(time.time())}
    try:
        SPOOL.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = SPOOL / f".{time.time_ns()}"
        tmp.write_text(json.dumps(event))
        tmp.rename(SPOOL / f"{time.time_ns()}.json")
        for old in sorted(SPOOL.glob("*.json"))[:-SPOOL_MAX]:
            old.unlink(missing_ok=True)
    except OSError as e:  # full disk: one direct attempt
        log("fwall-notify", f"cannot spool: {e}", True)
        post(event)
        return
    flush()


def post(event):
    req = urllib.request.Request(os.environ["WEBHOOK_URL"], json.dumps(event).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "fwall"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status < 300
    except urllib.error.HTTPError as e:
        # The server refuses this message for good. Kept, it would block every later one.
        if e.code in (400, 413, 422):
            log("fwall-notify", f"webhook rejected an alert with HTTP {e.code}: {event.get('title')}", True)
            return True
        return False
    except Exception:  # noqa: BLE001 - any failure means "retry later"
        return False


def flush():
    """Send queued alerts, oldest first. Stop at the first failure and keep the rest."""
    if not os.environ.get("WEBHOOK_URL"):
        return
    for f in sorted(SPOOL.glob("*.json")):
        try:
            event = json.loads(f.read_text())
        except (OSError, ValueError):
            f.unlink(missing_ok=True)
            continue
        if not post(event):
            return
        f.unlink(missing_ok=True)
