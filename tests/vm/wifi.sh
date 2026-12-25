#!/bin/bash
# WiFi as WAN, with the kernel's simulated radios. tests/vm/wifi.sh WORKDIR
# Run it on fresh images (build.sh, run.sh): it reconfigures the router.
set -uo pipefail
W=$(readlink -f "$1"); D=$(dirname "$(readlink -f "$0")")
O=(-i "$W/key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=30 -o ServerAliveInterval=15)
R() { ssh "${O[@]}" -p 2201 root@127.0.0.1 "$@"; }
C() { ssh "${O[@]}" -p 2202 root@127.0.0.1 "$@"; }
fail=0
# shellcheck disable=SC2053
is() { if [[ $2 == $3 ]]; then echo "ok    $1"; else echo "FAIL  $1: got '$2', want '$3'"; fail=1; fi; }
up() { for _ in $(seq 60); do s=$(R 'systemctl is-system-running' 2>/dev/null); [[ $s == running || $s == degraded ]] && break; sleep 8; done; }
up
R 'cat >/usr/local/sbin/fake-ap && chmod 755 /usr/local/sbin/fake-ap' <<'AP'
#!/bin/bash
# Radio 1 becomes an access point with "internet" behind it, in its own namespace.
modprobe mac80211_hwsim radios=2; sleep 2
ip netns add ap; ip -n ap link set lo up
phy=$(basename "$(readlink -f "/sys/class/net/$(grep -l 02:00:00:00:01:00 /sys/class/net/*/address | cut -d/ -f5)/phy80211")")
iw phy "$phy" set netns name ap; sleep 1
n() { ip netns exec ap "$@"; }
dev=$(n sh -c 'ls /sys/class/net' | grep -v lo; ); dev=$(n iw dev | awk '/Interface/{print $2; exit}')
n ip addr add 192.168.50.1/24 dev "$dev"
for a in 1.1.1.1 8.8.8.8 9.9.9.9; do n ip addr add $a/32 dev lo; done
printf 'interface=%s\ndriver=nl80211\nssid2="Home 🏠"\nutf8_ssid=1\nhw_mode=g\nchannel=6\nwpa=2\nwpa_key_mgmt=%s\nrsn_pairwise=CCMP\nieee80211w=1\nsae_require_mfp=1\nwpa_passphrase=correct horse "9"\n' "$dev" "${1:-WPA-PSK SAE}" >/run/ap.conf
mkdir -p /run/www; echo hello >/run/www/index.html
n dnsmasq --port=0 --interface="$dev" --bind-interfaces --dhcp-range=192.168.50.100,192.168.50.150,1h --dhcp-option=3,192.168.50.1 --dhcp-leasefile=/run/ap.leases --pid-file=/run/ap.pid
n python3 -m http.server -d /run/www 80 >/dev/null 2>&1 &
exec ip netns exec ap hostapd /run/ap.conf
AP
R 'printf "[Service]\nExecStart=/usr/local/sbin/fake-ap\n[Install]\nWantedBy=multi-user.target\n" >/etc/systemd/system/fake-ap.service; systemctl enable -q --now fake-ap; sleep 12; systemctl is-active fake-ap
	useradd -m -s /bin/bash alice; echo "alice ALL=(ALL) NOPASSWD: ALL" >/etc/sudoers.d/alice; cp -r /opt/fwall /home/alice/; chown -R alice: /home/alice/fwall'
(cd "$D/../.." && tar c install.sh configure.py wifi.py render.py config.env.example rootfs) | R 'mv /home/alice/fwall/config.env /root/old.env; tar x -C /home/alice/fwall; chown -R alice: /home/alice/fwall'
python3 "$D/wifi_dialog.py" "$W/key" | tr -d '\r' >"$W/wifi-dialog.log"
is "network name is listed" "$(grep -c 'Home 🏠 .*wpa2/wpa3' "$W/wifi-dialog.log")" "[1-9]*"
is "wrong password is caught" "$(grep -c -E 'refused the password' "$W/wifi-dialog.log")" "[1-9]*"
is "right password is proven" "$(grep -c 'The password works' "$W/wifi-dialog.log")" 1
is "the network's router is found" "$(grep -c "WiFi network.s router \[192.168.50.1\]" "$W/wifi-dialog.log")" 1
is "password is not echoed" "$(grep -c 'correct horse' "$W/wifi-dialog.log")" 0
is "deployed" "$(grep -c '==> deployed' "$W/wifi-dialog.log")" 1
is "password is nowhere on disk in clear" "$(R 'h=$(printf %s "correct horse \"9\"" | od -An -tx1 | tr -d " \n"); grep -rlE "correct horse|$h" /etc /home /root /opt /tmp /var/lib/fwall /var/backups /var/spool /var/log/*.log /boot 2>/dev/null | wc -l')" 0
is "password is not in the journal" "$(R 'journalctl --no-pager | grep -c "correct horse"')" 0
is "credential is private" "$(R 'stat -c "%a %U" /etc/fwall/wifi.cred')" "600 root"
R 'fwall-net confirm; fwall-fw apply; fwall-fw confirm --force' >/dev/null 2>&1
# QEMU boots with a copy of the initramfs, and the new card names are in the new one.
R 'cat /boot/initrd.img-*' >"$W/initrd.new" && cat "$W/initrd.new" >"$W/initrd"
R 'sync; systemctl poweroff' >/dev/null 2>&1; sleep 60
"$D/run.sh" "$W"; sleep 20; up
is "all units healthy" "$(R 'systemctl --failed --no-legend' | xargs)" ""
is "WAN is the WiFi card" "$(R 'test -e /sys/class/net/wan0/phy80211 && iw dev wan0 link | grep -c "Connected to"')" 1
is "WAN lease" "$(R 'ip -4 -br a show wan0')" "*192.168.50.1??/24*"
is "Main is on the port itself" "$(R 'ip -4 -br a show lan0; ls -d /sys/class/net/lan0.10 2>&1 | grep -c "No such"' | xargs)" "*10.10.10.1/24*1"
# An untagged client on the same wire as the tagged VLANs.
C 'ip netns add flat; ip link add flat0 link trunk type macvlan mode bridge; ip link set flat0 netns flat name eth0; ip -n flat link set eth0 up; ip -n flat link set lo up
printf "#!/bin/sh\n[ \"\$1\" = bound ] || exit 0\nip addr add \$ip/\$mask dev \$interface\nip route add default via \$router\n" >/run/dh; chmod 755 /run/dh'
is "untagged client gets a Main address" "$(C 'ip netns exec flat udhcpc -i eth0 -n -q -t 8 -T 3 -s /run/dh 2>&1 | grep -c "lease of 10.10.10.... obtained"')" 1
is "client reaches the internet over WiFi" "$(C 'ip netns exec flat curl -s -m 15 http://1.1.1.1/')" hello
is "client gets DNS" "$(C 'ip netns exec flat dig +short +time=5 @10.10.10.1 nvr.home.arpa')" 10.10.20.30
is "client can open SSH" "$(C "ip netns exec flat timeout 5 bash -c 'exec 3<>/dev/tcp/10.10.10.1/22; head -c4 <&3'")" "SSH-"
is "WiFi side cannot open SSH" "$(R "ip netns exec ap timeout 5 bash -c 'exec 3<>/dev/tcp/'\$(ip -4 -br a show wan0 | grep -o '192[^/]*')'/22' 2>/dev/null && echo open || echo blocked")" blocked
is "tagged IoT still blocked from the internet" "$(C 'ip netns exec iot curl -s -m 5 http://1.1.1.1/ || echo BLOCKED')" BLOCKED
echo "info  leases offered to a tagged IoT client: $(C 'ip netns exec iot udhcpc -i eth0 -n -q -t 5 -T 3 -s /bin/true 2>&1 | grep -o "lease of [0-9.]*" | xargs')"
R 'systemctl restart fake-ap; sleep 45' >/dev/null 2>&1 || true
R 'systemctl kill -s KILL fwall-wifi; sleep 25'
is "reconnects after wpa_supplicant dies" "$(C 'ip netns exec flat curl -s -m 20 http://1.1.1.1/')" hello
[ $fail = 0 ] && echo "ALL PASSED" || { echo "SOME TESTS FAILED"; exit 1; }
