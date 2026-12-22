#!/bin/bash
# PID 1 of the second VM: the AT&T gateway, "the internet" and clients in all
# four VLANs, each in its own network namespace.
mount -t proc p /proc; mount -t sysfs s /sys; mount -t devtmpfs d /dev 2>/dev/null
mkdir -p /dev/pts; mount -t devpts x /dev/pts; mount -t tmpfs t /run; mkdir -p /run/sshd /run/netns
mount -t tmpfs t /tmp; mount -o remount,rw /
modprobe -a 8021q wireguard e1000e virtio_net; sleep 2
nic() { for n in /sys/class/net/*; do [ "$(cat "$n/address")" = "$1" ] && basename "$n"; done | head -1; }
ip link set lo up
C=$(nic 52:54:00:00:01:03); ip addr add 10.0.2.15/24 dev "$C"; ip link set "$C" up

# --- AT&T side: 1.1.1.1 and friends are fake servers inside this VM ---
ip netns add isp; ip link set "$(nic 52:54:00:00:01:01)" netns isp name wan
I="ip netns exec isp"; $I sysctl -qw net.ipv6.conf.all.forwarding=1 net.ipv4.ip_forward=1
$I ip link set lo up; $I ip link set wan up
for a in 99.100.0.1/24 192.168.1.254/24 2600:1700:1:f0::1/64; do $I ip addr add $a dev wan; done
for a in 1.1.1.1 8.8.8.8 9.9.9.9 45.45.45.45 46.46.46.46; do $I ip addr add $a/32 dev lo; done
$I ip addr add 2600:9999::1/128 dev lo
$I dnsmasq --port=0 --ra-param=wan,60,1800 --interface=wan --bind-interfaces --dhcp-authoritative --dhcp-range=99.100.0.50,99.100.0.50,10m \
	--dhcp-option=3,99.100.0.1 --enable-ra --dhcp-range=2600:1700:1:f0::,ra-only --leasefile-ro
mkdir -p /run/kea /run/lock/kea /var/lib/kea; chmod 750 /run/kea
cat >/etc/kea/k6.conf <<'K'
{"Dhcp6":{"interfaces-config":{"interfaces":["wan"]},"lease-database":{"type":"memfile","persist":false},
"subnet6":[{"id":1,"subnet":"2600:1700:1:f0::/64","interface":"wan","pools":[{"pool":"2600:1700:1:f0::100-2600:1700:1:f0::1ff"}],
"pd-pools":[{"prefix":"2600:1700:1:f8::","prefix-len":61,"delegated-len":64}]}]}}
K
(sleep 3; KEA_LOCKFILE_DIR=/run/lock/kea $I kea-dhcp6 -c /etc/kea/k6.conf >/run/kea6.log 2>&1) &
mkdir -p /srv/www; echo hello >/srv/www/index.html; echo selftest >/srv/www/fwall-ips-selftest
echo c2 >/srv/www/evil-c2-beacon; dd if=/dev/urandom of=/srv/www/big bs=1M count=60 status=none
(cd /srv/www || exit; $I python3 -m http.server --bind :: 80 >/run/web.log 2>&1) &

# --- LAN side ---
T=$(nic 52:54:00:00:01:02); ip link set "$T" name trunk; ip link set trunk up
zone() { # name vlan addresses...
	ip netns add "$1"; ip link add link trunk name "v$2" type vlan id "$2"; ip link set "v$2" netns "$1" name eth0
	local n=$1 v=$2; shift 2
	ip -n "$n" link set lo up; ip -n "$n" link set eth0 address "52:54:00:00:02:$v"; ip -n "$n" link set eth0 up
	for a in "$@"; do ip -n "$n" addr add "$a/24" dev eth0; done
	ip -n "$n" route add default via "${1%.*}.1"
}
ip link set trunk promisc on
zone main 10 10.10.10.10 10.10.10.50
zone lab 20 10.10.20.50 10.10.20.30 10.10.20.40 10.10.20.41
zone iot 30 10.10.30.50
zone oob 99 10.10.99.50
for z in main lab iot oob; do for p in 22 80 443 554 8554 9100; do
	(cd /srv/www || exit; ip netns exec $z python3 -m http.server $p >/dev/null 2>&1) & done; done
# Webhook receiver and Loki stand-in on the SIEM address.
cat >/run/sink.py <<'P'
import http.server, sys, gzip
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(s):
        d = s.rfile.read(int(s.headers.get("Content-Length", 0)))
        if d[:2] == b"\x1f\x8b": d = gzip.decompress(d)
        open(sys.argv[2], "ab").write(d + b"\n"); s.send_response(204); s.end_headers()
    def do_GET(s): s.send_response(200); s.end_headers()
    def log_message(s, *a): pass
http.server.ThreadingHTTPServer(("10.10.20.40", int(sys.argv[1])), H).serve_forever()
P
ip netns exec lab python3 /run/sink.py 9999 /run/hook.log &
ip netns exec lab python3 /run/sink.py 3100 /run/loki.log &
ssh-keygen -A >/dev/null; /usr/sbin/sshd
echo "WORLD READY"
while :; do wait -n 2>/dev/null || sleep 1; done
