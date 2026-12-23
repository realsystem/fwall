#!/bin/bash
# End-to-end regression test against the two running VMs.  tests/vm/test.sh WORKDIR
# Allow about 10 minutes without KVM.
set -uo pipefail
W=$(readlink -f "$1"); D=$(dirname "$(readlink -f "$0")")
O=(-i "$W/key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=30 -o ServerAliveInterval=15)
R() { ssh "${O[@]}" -p 2201 root@127.0.0.1 "$@"; }
C() { ssh "${O[@]}" -p 2202 root@127.0.0.1 "$@"; }
fail=0
# The third argument is a glob pattern.
# shellcheck disable=SC2053
is() { if [[ $2 == $3 ]]; then echo "ok    $1"; else echo "FAIL  $1: got '$2', want '$3'"; fail=1; fi; }
main() { C "ip netns exec main curl -s -m 10 http://$1 || echo BLOCKED"; }

echo "waiting for boot"
for _ in $(seq 40); do s=$(R 'systemctl is-system-running' 2>/dev/null); [[ $s == running || $s == degraded ]] && break; sleep 10; done
is "all units healthy" "$(R 'systemctl --failed --no-legend | wc -l')" 0
is "hostname" "$(R hostname)" fwall
is "ruleset loaded from /etc" "$(R 'cat /run/fwall-fw.state')" ok
is "WAN lease" "$(R 'ip -4 -br a show wan0')" "*99.100.0.50/24*"
is "delegated IPv6 prefix on Main" "$(R 'ip -6 -br a show lan0.10 scope global')" "*2600:1700:1:f*::1/64*"
for f in generic-receive-offload generic-segmentation-offload tcp-segmentation-offload; do
	is "$f off" "$(R "ethtool -k wan0 | grep ^$f")" "*: off*"; done
is "suricata holds both queues" "$(R 'wc -l </proc/net/netfilter/nfnetlink_queue')" 2

C 'cat >/tmp/matrix.py' <"$D/matrix.py"; C 'python3 /tmp/matrix.py' || fail=1

is "DHCP on IoT" "$(C 'ip netns exec iot udhcpc -i eth0 -n -q -t 5 -T 3 -s /bin/true 2>&1 | grep -c "lease of 10.10.30.1.. obtained"')" 1
is "DNS on IoT" "$(C 'ip netns exec iot dig +short +time=5 @10.10.30.1 nvr.home.arpa')" 10.10.20.30
# A real gateway routes the prefix it delegated; the fake one must be told.
C "ip -n isp route replace $(R "ip -6 route show dev lan0.10 proto kernel | grep ^2600" | cut -d' ' -f1) via $(R "ip -6 -br a show wan0 | grep -o '2600[^/]*/128'" | cut -d/ -f1)"
is "IPv6 from Main" "$(main '[2600:9999::1]/')" hello

is "IDS mode: self-test passes" "$(main 1.1.1.1/fwall-ips-selftest)" selftest
sleep 3
is "IDS mode: alert recorded" "$(R 'grep -c "FWALL self-test" /var/log/suricata/eve.json')" "[1-9]*"
is "report 1 lists it" "$(R 'fwall-ips report 1 | grep -c "FWALL self-test"')" 1
R 'fwall-ips mode ips' >/dev/null 2>&1; sleep 10
is "IPS mode: self-test blocked" "$(main 1.1.1.1/fwall-ips-selftest)" BLOCKED
is "IPS mode: other traffic flows" "$(main 1.1.1.1/)" hello
sleep 5
is "webhook delivered" "$(C 'grep -c "FWALL self-test" /run/hook.log')" "[1-9]*"

R 'systemctl stop suricata'
is "fail-open 1: suricata stopped" "$(main 1.1.1.1/)" hello
R 'systemctl start suricata; pkill -STOP -f ^/usr/bin/suricata'
is "fail-open 3: suricata frozen" "$(C 'ip netns exec main curl -s -m 30 http://1.1.1.1/')" hello
is "watchdog killed it" "$(R 'journalctl -b -t fwall-notify | grep -c "Suricata hung"')" "[1-9]*"

R 'S=/var/lib/fwall/staged; mkdir -p $S; cp -r /etc/nftables.conf /etc/nftables.d $S/
	sed -i "s/iifname { .MGMT, .OOB } tcp dport 22 accept/iifname \"nope\" tcp dport 22 accept/" $S/nftables.d/30-input.nft'
is "ruleset without the SSH rule is refused" "$(R 'fwall-fw apply 2>&1 | grep -c "ANTI-LOCKOUT rule is missing"')" 1
R 'S=/var/lib/fwall/staged; cp /etc/nftables.d/30-input.nft $S/nftables.d/
	sed -i "s/type filter hook input priority filter; policy drop;/&\n\t\tiifname \\\$OOB tcp dport 22 drop/" $S/nftables.d/30-input.nft
	fwall-fw apply -t 20' >/dev/null
P="ip netns exec oob timeout 3 bash -c 'exec 3<>/dev/tcp/10.10.99.1/22' 2>/dev/null && echo open || echo blocked"
is "bad ruleset locks out SSH" "$(C "$P")" blocked
sleep 25
is "dead-man's switch restores SSH" "$(C "$P")" open
R 'echo "}}}" >>/etc/nftables.d/40-forward.nft; systemctl restart nftables'
is "broken file: last good ruleset" "$(R 'cat /run/fwall-fw.state')" fallback
is "broken file: internet works" "$(main 1.1.1.1/)" hello
R 'sed -i "\$d" /etc/nftables.d/40-forward.nft; systemctl restart nftables; fwall-ips mode ids' >/dev/null 2>&1
is "repaired" "$(R 'cat /run/fwall-fw.state')" ok
R 'S=/var/lib/fwall/staged; cp /etc/nftables.d/*.nft $S/nftables.d/; echo "# v2" >>$S/nftables.d/40-forward.nft
	fwall-fw apply -t 60; echo "# newer, never applied" >>$S/nftables.d/40-forward.nft; fwall-fw confirm --force' >/dev/null
is "confirm saves what was applied" "$(R 'tail -1 /etc/nftables.d/40-forward.nft')" "# v2"

# The installer on a live router. Its hardware check needs the real NICs, which exist here.
dep() { R "cd /opt/fwall && $1 && ./install.sh deploy 2>&1"; }
R 'sed -i "\$d" /etc/nftables.d/40-forward.nft'
dep true >/dev/null
is "deploy without changes" "$(dep true | grep -c "firewall unchanged")" 1
is "turning WireGuard off" "$(dep 'sed -i s/^WG_ENABLE=.*/WG_ENABLE=no/ config.env' | grep -c "fwall-net confirm")" 1
is "wg0 is gone" "$(R 'ls /etc/systemd/network | grep -c "wg0.net[dw]"; ls /sys/class/net | grep -c wg0' | xargs)" "[01] 0"
sleep 130
is "unconfirmed: wg0 is back" "$(R 'ls /sys/class/net | grep -c wg0; ls /etc/systemd/network | grep -c "wg0.net[dw]"' | xargs)" "1 [23]"
is "no pending change left" "$(R 'fwall-net status')" "no pending*"
dep true >/dev/null; R 'fwall-net confirm' >/dev/null
is "confirmed: wg0 stays off" "$(R 'ls /sys/class/net | grep -c wg0')" 0
dep 'sed -i s/^IOT_GW_CIDR=.*/IOT_GW_CIDR=10.10.30.2\\/24/ config.env' >/dev/null
is "new IoT address is live" "$(R 'ip -4 -br a show lan0.30')" "*10.10.30.2/24*"
R 'sync; reboot -f' >/dev/null 2>&1; sleep 60
for _ in $(seq 40); do R true 2>/dev/null && break; sleep 10; done; sleep 20
is "power cycle undoes an unconfirmed change" "$(R 'ip -4 -br a show lan0.30')" "*10.10.30.1/24*"
[ $fail = 0 ] && echo "ALL PASSED" || { echo "SOME TESTS FAILED"; exit 1; }
