#!/bin/bash
# A computer on the LAN: gets an address, a DNS answer and a web page.  lan_check.sh NAMESPACE
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/../.."
got=$(ip netns exec "$1" python3 -Bc 'import wifi; a = wifi.ask_dhcp("pc", 30); print(*a if a else ("no", "offer"))')
read -r addr gw <<<"$got"
[ "$addr" != no ] || { echo "no DHCP offer"; exit 1; }
ip -n "$1" addr flush dev pc; ip -n "$1" addr add "$addr" dev pc; ip -n "$1" route replace default via "$gw"
# The resolver by hand, because the name space shares /etc/resolv.conf.
ip netns exec "$1" python3 -B - "$gw" <<'P'
import socket, struct, sys, urllib.request
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(10)
q = struct.pack(">6H", 7, 0x100, 1, 0, 0, 0) + b"".join(bytes([len(x)]) + x for x in (b"example", b"com")) + b"\0\0\1\0\1"
s.sendto(q, (sys.argv[1], 53)); r = s.recv(1500)
assert r[3] & 15 == 0 and struct.unpack(">H", r[6:8])[0] > 0, "no DNS answer"
with socket.create_connection(("1.1.1.1", 80), 10) as c:
    c.sendall(b"GET / HTTP/1.0\r\nHost: 1.1.1.1\r\n\r\n"); assert c.recv(9).startswith(b"HTTP/1."), "no web page"
P
echo "address $addr, DNS and web work through the router"
