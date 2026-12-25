"""WiFi as WAN: scan, test and store the credentials. Used by configure.py.

The password never appears on a command line, in config.env, in the repo or in a
backup. It is handed to systemd-creds on standard input, which encrypts it with a
key that belongs to this machine. fwall-wifi.service decrypts it into memory.
"""
import hashlib
import os
import pathlib
import re
import subprocess
import tempfile
import time

CRED = pathlib.Path("/etc/fwall/wifi.cred")
TOOLS = {"wpa_supplicant": "wpasupplicant", "iw": "iw", "rfkill": "rfkill"}


def run(*cmd, stdin=None, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, input=stdin, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(cmd, 255, b"", str(e).encode())


def is_wifi(dev):
    return pathlib.Path("/sys/class/net", dev, "phy80211").exists()


def country(tz):
    """The country of a time zone, for the legal channels."""
    try:
        for line in open("/usr/share/zoneinfo/zone.tab"):
            p = line.split("\t")
            if len(p) > 2 and p[2].strip() == tz:
                return p[0]
    except OSError:
        pass
    return "US"


def unescape(s):
    """iw prints every byte outside printable ASCII, and the backslash, as \\xNN."""
    return re.sub(rb"\\x([0-9a-f]{2})", lambda m: bytes([int(m[1], 16)]), s)


def show(ssid):
    """Printable form. A network name comes from strangers and may hold escape codes."""
    return "".join(ch if ch.isprintable() else "?" for ch in ssid.decode("utf-8", "replace"))


def parse(raw):
    """iw scan output -> [(ssid, signal in dBm, band, security)], strongest first."""
    best = {}
    for block in re.split(rb"(?m)^BSS (?=[0-9a-f]{2}:)", raw)[1:]:
        m = re.search(rb"(?m)^\tSSID: (.*)$", block)
        ssid = unescape(m[1]) if m else b""
        if not ssid.strip(b"\0"):
            continue
        sig = re.search(rb"signal: (-?\d+)", block)
        freq = re.search(rb"freq: (\d+)", block)
        rsn = re.search(rb"(?ms)^\tRSN:(.*?)(?=^\t\S|\Z)", block)
        auth = re.search(rb"Authentication suites: (.*)", rsn[1]) if rsn else None
        words = auth[1].split() if auth else []
        psk, sae = any(w.startswith(b"PSK") for w in words), b"SAE" in words
        sec = "wpa2/wpa3" if psk and sae else "wpa3" if sae else "wpa2" if psk else \
            "unsupported" if rsn or b"\tWPA:" in block or b"Privacy" in block else "open"
        f = int(freq[1]) if freq else 0
        row = (ssid, int(sig[1]) if sig else -100, "2.4" if f < 3000 else "5" if f < 5925 else "6", sec)
        if ssid not in best or row[1] > best[ssid][1]:
            best[ssid] = row
    return sorted(best.values(), key=lambda r: -r[1])


def scan(dev):
    run("rfkill", "unblock", "wifi")
    run("ip", "link", "set", dev, "up")
    r = None
    for _ in range(4):   # "busy" is normal right after the card comes up
        r = run("iw", "dev", dev, "scan")
        if r.returncode == 0:
            return parse(r.stdout), ""
        time.sleep(2)
    return [], r.stderr.decode(errors="replace").strip()


def check_password(sec, pw):
    n = len(pw.encode())
    if sec == "open":
        return None
    if re.search(r"[\x00-\x1f\x7f]", pw):
        return "The password contains a control character."
    if sec != "wpa3" and not 8 <= n <= 63:
        return "A WiFi password has 8 to 63 characters."
    return None if 1 <= n <= 128 else "The password is empty or too long."


def conf(ssid, sec, pw, cc):
    """wpa_supplicant configuration. Values are hex, so nothing in them can break out."""
    if not re.fullmatch(r"[A-Z]{2}", cc):
        raise ValueError("country")
    out = [f"country={cc}", "network={", f"\tssid={ssid.hex()}", "\tscan_ssid=1"]
    if sec == "open":
        out.append("\tkey_mgmt=NONE")
    else:
        out.append("\tkey_mgmt=" + {"wpa2": "WPA-PSK WPA-PSK-SHA256", "wpa3": "SAE"}.get(sec, "WPA-PSK WPA-PSK-SHA256 SAE"))
        out.append("\tieee80211w=" + ("2" if sec == "wpa3" else "1"))
        if sec != "wpa3":
            # WPA2 needs only this derived key, not the password.
            out.append("\tpsk=" + hashlib.pbkdf2_hmac("sha1", pw.encode(), ssid, 4096, 32).hex())
        if sec != "wpa2":
            out.append("\tsae_password=" + pw.encode().hex())
    return "\n".join(out + ["}", ""])


def try_join(dev, text, seconds=40):
    """Connect for a moment. Returns None, or what went wrong."""
    with tempfile.TemporaryDirectory(dir="/run", prefix="fwall-wifi-") as d:   # memory, mode 0700
        f = pathlib.Path(d) / "c"
        with open(os.open(f, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as h:
            h.write(text)
        p = subprocess.Popen(["wpa_supplicant", "-Dnl80211", f"-i{dev}", f"-c{f}"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        os.set_blocking(p.stdout.fileno(), False)
        log, end = b"", time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                log += p.stdout.read() or b""
                if b"CTRL-EVENT-CONNECTED" in log:
                    return None
                # WPA2 reports the first two, WPA3 the third (15 = challenge failure).
                if b"reason=WRONG_KEY" in log or b"pre-shared key may be incorrect" in log or \
                        re.search(rb"AUTH-REJECT \S+ auth_type=3 auth_transaction=2 status_code=15", log):
                    return "The network refused the password."
                if p.poll() is not None:
                    return "wpa_supplicant stopped: " + show(log[-300:])
                time.sleep(0.3)
        finally:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        return "No connection. Is the network in range?" if b"Trying to a" not in log else \
            "The network did not accept the connection. Wrong password, or a weak signal."


def store(text):
    CRED.parent.mkdir(mode=0o755, exist_ok=True)
    r = run("systemd-creds", "encrypt", "--with-key=host", "--name=wifi.conf", "-", "-", stdin=text.encode())
    if r.returncode or not r.stdout:
        raise SystemExit("systemd-creds: " + r.stderr.decode(errors="replace"))
    tmp = CRED.with_name(".wifi.cred.new")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(r.stdout)
    tmp.rename(CRED)
