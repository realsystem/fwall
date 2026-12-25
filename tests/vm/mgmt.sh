#!/bin/bash
# No LAN card, and the management port plugged into a network that has its own router.
# tests/vm/mgmt.sh WORKDIR [check]. Run it on fresh images: it reconfigures the router.
# "check" repeats only the checks, on VMs that are already set up and freshly booted.
set -uo pipefail
W=$(readlink -f "$1"); D=$(dirname "$(readlink -f "$0")")
O=(-i "$W/key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=30 -o ServerAliveInterval=15)
C() { ssh "${O[@]}" -p 2202 root@127.0.0.1 "$@"; }
O1() { ssh "${O[@]}" -p 2201 root@127.0.0.1 "$@"; }          # before: the harness port
R() { ssh "${O[@]}" -o ProxyCommand="ssh ${O[*]} -p 2202 root@127.0.0.1 ip netns exec home nc 10.0.0.57 22" root@router "$@"; }
fail=0
# shellcheck disable=SC2053
is() { if [[ $2 == $3 ]]; then echo "ok    $1"; else echo "FAIL  $1: got '$2', want '$3'"; fail=1; fi; }
up() { for _ in $(seq 40); do s=$($1 'systemctl is-system-running' 2>/dev/null); [[ $s == running || $s == degraded ]] && break; sleep 8; done; }
if [ "${2:-}" != check ]; then
up O1
(cd "$D/../.." && tar c install.sh configure.py wifi.py render.py config.env.example rootfs) | O1 'tar x -C /opt/fwall'
# The former LAN port becomes the management port.
O1 'cd /opt/fwall; sed -i "s/^LAN_MAC=.*/LAN_MAC=/; s/^MGMT_MAC=.*/MGMT_MAC=52:54:00:00:00:02/" config.env; echo MGMT_DHCP=yes >>config.env
	./install.sh deploy && fwall-net confirm && fwall-fw apply && fwall-fw confirm --force' >"$W/mgmt-deploy.log" 2>&1
is "deployed and confirmed" "$(grep -c -E 'network change confirmed|confirmed and saved' "$W/mgmt-deploy.log")" 2
O1 'cat /boot/initrd.img-*' >"$W/initrd.new" && cat "$W/initrd.new" >"$W/initrd"
O1 'sync; systemctl poweroff' >/dev/null 2>&1; sleep 60
"$D/run.sh" "$W"
fi
for _ in $(seq 40); do C true 2>/dev/null && break; sleep 8; done
# The existing home network, on the same wire: a router with DHCP, and a client.
C 'n() { ip netns add $1; ip link add m$1 link trunk type macvlan mode bridge; ip link set m$1 netns $1 name eth0; ip -n $1 link set lo up; ip -n $1 link set eth0 up; }
	n home; n guest; ip -n home addr add 10.0.0.1/24 dev eth0; ip -n guest addr add 10.0.0.9/24 dev eth0
	ip netns exec home dnsmasq --port=0 --interface=eth0 --bind-interfaces --dhcp-range=10.0.0.50,10.0.0.90,1h --dhcp-option=3,10.0.0.1 \
		--dhcp-host=52:54:00:00:00:02,10.0.0.57 --dhcp-leasefile=/run/home.leases --pid-file=/run/home.pid'
up R
is "SSH from the home network" "$(R hostname)" fwall
# Without a connection every "blocked" below would pass for the wrong reason.
[ $fail = 0 ] || { echo "SOME TESTS FAILED"; exit 1; }
is "all units healthy, without a LAN card" "$(R 'systemctl --failed --no-legend' | xargs)" ""
is "management port has both addresses" "$(R 'ip -4 -br a show mgmt0')" "*192.168.254.1/24*10.0.0.57/24*"
is "it brings no default route" "$(R 'ip route show default | grep -c mgmt0; ip route show default | grep -c wan0' | xargs)" "0 1"
is "the router is online through the WAN" "$(R 'curl -s -m 10 http://1.1.1.1/')" hello
is "the home network may ping it" "$(C 'ip netns exec guest ping -c1 -W3 10.0.0.57 >/dev/null && echo yes')" yes
is "no DNS for the home network" "$(C 'ip netns exec guest dig +short +time=2 +tries=1 @10.0.0.57 nvr.home.arpa 2>&1 | grep -c "10.10.20.30"')" 0
is "no way through to the internet" "$(C 'ip -n guest route add default via 10.0.0.57; ip netns exec guest curl -s -m 5 http://1.1.1.1/ || echo BLOCKED')" BLOCKED
is "no way through to the VLANs" "$(C "ip netns exec guest timeout 4 bash -c 'exec 3<>/dev/tcp/10.10.10.1/53' 2>/dev/null && echo open || echo blocked")" blocked
# The question that matters: with the real DHCP server gone, does the router answer?
C 'kill "$(cat /run/home.pid)"; ip -n guest addr flush dev eth0; ip netns exec guest timeout 40 tcpdump -lni eth0 "udp port 67 or icmp6" >/run/cap 2>/dev/null &
	sleep 2; ip netns exec guest udhcpc -i eth0 -n -q -t 8 -T 3 -s /bin/true >/run/lease 2>&1; sleep 14; true'
is "hands out NO addresses" "$(C 'grep -c obtained /run/lease; grep -c "BOOTP/DHCP, Request" /run/cap' | xargs)" "0 [1-9]*"
is "sends NO DHCP replies or IPv6 router adverts" "$(C 'grep -c -E "BOOTP/DHCP, Reply|router advertisement" /run/cap')" 0
is "stays reachable" "$(R 'fwall-fw status | head -1')" "boot state: ok"
[ $fail = 0 ] && echo "ALL PASSED" || { echo "SOME TESTS FAILED"; exit 1; }
