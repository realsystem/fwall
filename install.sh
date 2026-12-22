#!/bin/bash
# fwall installer for Ubuntu Server 26.04 LTS.
#   ./install.sh check      preflight and config validation, changes nothing
#   ./install.sh install    first install: packages, files, services. Then reboot.
#   ./install.sh deploy     push config changes to a running router
#   ./install.sh restore    undo the last install/deploy from its backup
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
B=build/rootfs
BACKUPS=/var/backups/fwall
STAGED=/var/lib/fwall/staged
say() { echo "==> $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run with sudo"
get() { sed -n "s/^$1=//p" config.env | tail -1 | sed "s/^[\"']//; s/[\"']\$//"; }

preflight() {
	. /etc/os-release
	[ "$ID $VERSION_ID" = "ubuntu 26.04" ] || die "needs Ubuntu 26.04, found $PRETTY_NAME"
	[ -f config.env ] || die "cp config.env.example config.env, then edit it"
	./render.py
	# SKIP_HW_CHECK=1 is for preparing a disk image on another machine.
	[ -z "${SKIP_HW_CHECK:-}" ] && for k in WAN_MAC LAN_MAC MGMT_MAC; do
		want=$(get $k); [ -n "$want" ] || continue
		found=
		for n in /sys/class/net/*; do
			[ -e "$n/device" ] || continue
			perm=$(ethtool -P "$(basename "$n")" 2>/dev/null | awk '{print tolower($3)}')
			[ "$perm" = "${want,,}" ] && found=$(basename "$n")
		done
		[ -n "$found" ] || die "$k=$want matches no network card. See: ip -br link"
		echo "    $k -> $found"
	done
	cpus=$(nproc --all)
	[ -z "${SKIP_HW_CHECK:-}" ] && for c in $(get SURICATA_CPUS | tr , ' '); do [ "$c" -lt "$cpus" ] || die "SURICATA_CPUS: there is no core $c"; done
	# Password logins get turned off. Without a key that is a lockout.
	[ -n "$(find /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys -size +0 2>/dev/null || true)" ] ||
		die "no SSH authorized_keys found for root or any user. Add your key first."
	[ "${1:-}" = deploy ] || [ "$(df --output=avail -BG /var | tail -1 | tr -dc 0-9)" -ge 10 ] || die "/var needs at least 10 GB free"
	say "preflight passed"
}

packages() {
	export DEBIAN_FRONTEND=noninteractive
	say "installing packages"
	# Do not let packages start with their default configs.
	printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d; chmod +x /usr/sbin/policy-rc.d
	trap 'rm -f /usr/sbin/policy-rc.d' EXIT
	apt-get update -q
	if [ "$(get SURICATA_SOURCE)" = ppa ]; then
		install -D -m 0644 $B/etc/apt/preferences.d/fwall-suricata /etc/apt/preferences.d/fwall-suricata
		apt-get install -y -q software-properties-common
		add-apt-repository -y ppa:oisf/suricata-stable
		apt-get update -q
	fi
	local list=(nftables suricata unbound unbound-anchor dns-root-data kea-dhcp4-server
		chrony wireguard-tools prometheus-node-exporter ethtool conntrack tcpdump curl jq python3
		iputils-ping bind9-dnsutils logrotate tzdata openssh-server unattended-upgrades intel-microcode sudo)
	apt-get install -y -q --no-install-recommends "${list[@]}"
	# The PPA package already contains suricata-update; Ubuntu's does not.
	command -v suricata-update >/dev/null || apt-get install -y -q --no-install-recommends suricata-update
	local v sum deb; v=$(get VECTOR_VERSION) sum=$(get VECTOR_SHA256)
	if [ "$(dpkg-query -W -f '${Version}' vector 2>/dev/null | cut -d- -f1)" != "$v" ]; then
		say "installing Vector $v (pinned by checksum)"
		deb=$(mktemp --suffix=.deb)
		curl -fsSL -o "$deb" "https://github.com/vectordotdev/vector/releases/download/v$v/vector_$v-1_amd64.deb"
		echo "$sum  $deb" | sha256sum -c - || die "Vector checksum mismatch"
		apt-get install -y -q "$deb"; rm -f "$deb"
	fi
	rm -f /usr/sbin/policy-rc.d; trap - EXIT
	# ufw loads its own tables at boot and would fight this ruleset.
	if dpkg -s ufw >/dev/null 2>&1; then apt-get purge -y -q ufw; fi
}

validate() {
	say "validating the rendered configuration"
	local t; t=$(mktemp -d)
	mkdir "$t/nft"; cp -r $B/etc/nftables.conf $B/etc/nftables.d "$t/nft/"
	# The kernel of an image-building host may lack nft_queue.
	[ -z "${SKIP_HW_CHECK:-}" ] || sed -i 's/queue flags bypass to .*/counter/' "$t"/nft/nftables.d/50-ips.nft
	bash $B/usr/local/sbin/fwall-fw check "$t/nft" || die "nftables"
	nft -c -f $B/etc/fwall/emergency.nft || die "emergency ruleset"
	# AppArmor lets Kea read only /etc/kea, and denies even root anything the _kea
	# user cannot do, so test as that user. Also, Kea checks its socket directory.
	install -d -m 0750 -o _kea -g _kea /run/kea /run/lock/kea
	install -m 0644 $B/etc/kea/kea-dhcp4.conf /etc/kea/.fwall-candidate.conf
	# Before the first boot the VLAN interfaces do not exist, and Kea insists.
	[ -e "/sys/class/net/$(get LAN_SFP_IF).$(get MAIN_VLAN)" ] ||
		sed -i 's/^\( *\)"interfaces": .*/\1"interfaces": [ ],/' /etc/kea/.fwall-candidate.conf
	setpriv --reuid=_kea --regid=_kea --clear-groups kea-dhcp4 -t /etc/kea/.fwall-candidate.conf >"$t/kea" 2>&1 || { cat "$t/kea"; rm -f /etc/kea/.fwall-candidate.conf; die "kea"; }
	rm -f /etc/kea/.fwall-candidate.conf
	unbound-checkconf $B/etc/unbound/unbound.conf.d/fwall.conf >"$t/unbound" 2>&1 || { cat "$t/unbound"; die "unbound"; }
	: >"$t/empty.rules"
	suricata -T -c $B/etc/suricata/suricata.yaml -S $B/etc/suricata/rules/fwall-local.rules -l "$t" >"$t/suricata" 2>&1 || { tail -20 "$t/suricata"; die "suricata"; }
	vector validate --no-environment $B/etc/vector/vector.yaml >"$t/vector" 2>&1 || { cat "$t/vector"; die "vector"; }
	visudo -cqf $B/etc/sudoers.d/fwall || die "sudoers"
	rm -rf "$t"
}

mode_for() { case $1 in
	etc/sudoers.d/*) echo 0440 ;; etc/fwall/fwall.env) echo 0600 ;;
	usr/local/sbin/*) echo 0755 ;; *) echo 0644 ;; esac; }

# Copy changed files, keeping the old ones. Prints the changed paths.
copy_files() {
	local skip=$1 bk f
	# 0700 and cp -a: the old files can hold secrets, and must keep their modes.
	install -d -m 0700 $BACKUPS
	bk=$BACKUPS/$(date +%Y%m%d-%H%M%S); mkdir -p "$bk/files"; : >"$bk/new"; : >"$bk/changed"
	while IFS= read -r f; do
		[[ -n $skip && $f =~ $skip ]] && continue
		cmp -s "$B/$f" "/$f" && continue
		if [ -e "/$f" ]; then mkdir -p "$bk/files/$(dirname "$f")"; cp -a "/$f" "$bk/files/$f"; else echo "$f" >>"$bk/new"; fi
		install -D -m "$(mode_for "$f")" "$B/$f" "/$f"
		echo "$f" >>"$bk/changed"
	done < <(cd $B && find . -type f | sed 's|^\./||' | sort)
	ln -sfn "$bk" $BACKUPS/last
}

finish_files() {
	systemd-sysusers; systemd-tmpfiles --create fwall.conf >/dev/null 2>&1 || true
	[ -L /etc/suricata/update/drop.conf ] || ln -s drop-ids.conf /etc/suricata/update/drop.conf
	if [ "$(get WG_ENABLE)" = yes ] && [ ! -f /etc/wireguard/wg0.key ]; then
		(umask 077; mkdir -p /etc/wireguard; wg genkey >/etc/wireguard/wg0.key)
		chgrp -R systemd-network /etc/wireguard; chmod 0750 /etc/wireguard; chmod 0640 /etc/wireguard/wg0.key
	fi
	if [ -d /run/systemd/system ]; then systemctl daemon-reload; fi
}

case ${1:-} in
check) preflight; command -v suricata >/dev/null && command -v vector >/dev/null && validate; say "ok" ;;

install)
	preflight; packages; validate
	say "installing files"
	copy_files ""
	finish_files
	# netplan and cloud-init would fight our networkd files.
	mkdir -p $BACKUPS/netplan
	compgen -G '/etc/netplan/*.yaml' >/dev/null && mv /etc/netplan/*.yaml $BACKUPS/netplan/
	if [ -d /etc/cloud/cloud.cfg.d ]; then echo 'network: {config: disabled}' >/etc/cloud/cloud.cfg.d/99-fwall.cfg; fi
	get HOSTNAME >/etc/hostname
	grep -q "127.0.1.1 .*$(get HOSTNAME)" /etc/hosts || echo "127.0.1.1 $(get HOSTNAME).$(get DOMAIN) $(get HOSTNAME)" >>/etc/hosts
	[ -e "/usr/share/zoneinfo/$(get TIMEZONE)" ] && ln -sfn "/usr/share/zoneinfo/$(get TIMEZONE)" /etc/localtime
	# The router resolves through its own Unbound, with public fallbacks for when
	# Unbound is broken and you need apt.
	systemctl disable systemd-resolved 2>/dev/null || true
	rm -f /etc/resolv.conf
	printf 'nameserver 127.0.0.1\nnameserver 1.1.1.1\nnameserver 9.9.9.9\noptions timeout:2 attempts:2\n' >/etc/resolv.conf
	systemctl enable systemd-networkd nftables suricata unbound kea-dhcp4-server chrony ssh vector \
		prometheus-node-exporter fwall-responder fwall-nfq-watchdog \
		fwall-{health,metrics,logrotate,blocklist,rules}.timer \
		"fwall-offload@$(get WAN_IF)" "fwall-offload@$(get LAN_SFP_IF)" serial-getty@ttyS0
	say "building the initial rule set (alert-only)"
	/usr/local/sbin/fwall-ips update ||
		{ echo "    No download possible now: starting with local rules, the nightly timer retries."
		  cp -n /etc/suricata/rules/fwall-local.rules /var/lib/suricata/rules/suricata.rules; }
	# .link files must be in the initramfs: the NICs get their names there.
	update-initramfs -u; if command -v update-grub >/dev/null; then update-grub; fi
	say "done. Nothing on the live network changed yet. Reboot to become the router:"
	echo "    Read docs/runbook.md first. Have a keyboard or serial console at hand."
	;;

deploy)
	preflight deploy; validate
	say "staging the firewall"
	rm -rf $STAGED; mkdir -p $STAGED; cp -r $B/etc/nftables.conf $B/etc/nftables.d $STAGED/
	copy_files '^etc/nftables\.(conf|d/)'
	finish_files
	ch=$BACKUPS/last/changed
	changed() { grep -qE "$1" $ch; }
	changed '^etc/sysctl' && sysctl -q --system
	changed '^etc/systemd/journald' && systemctl restart systemd-journald
	changed '^etc/unbound' && systemctl restart unbound
	changed '^etc/kea' && systemctl restart kea-dhcp4-server
	changed '^etc/chrony' && systemctl restart chrony
	changed '^etc/ssh/' && systemctl reload ssh
	changed '^etc/vector|vector.service' && systemctl restart vector
	changed '^etc/default/prometheus' && systemctl restart prometheus-node-exporter
	changed '^etc/suricata/suricata.yaml|suricata.service' && systemctl restart suricata
	changed '^etc/suricata/(update|rules)' && { fwall-ips update --offline || fwall-ips update; }
	changed '^etc/fwall|usr/local' && systemctl restart fwall-responder fwall-nfq-watchdog
	changed '\.link$' && { update-initramfs -u; echo "    .link files changed: takes effect after a reboot"; }
	say "changed files:"; sed 's/^/    /' $ch
	if changed '^etc/systemd/network/.*\.(network|netdev)$'; then
		# networkd has no dry run, so the same dead-man's switch protects it.
		systemctl stop fwall-netrollback.timer 2>/dev/null || true
		systemd-run --quiet --unit=fwall-netrollback --on-active=120s "$PWD/install.sh" restore
		networkctl reload
		echo "    NETWORK CHANGED. It reverts in 120 s unless you log in again and run:"
		echo "        sudo systemctl stop fwall-netrollback.timer"
	fi
	if diff -rq /etc/nftables.d $STAGED/nftables.d >/dev/null && cmp -s /etc/nftables.conf $STAGED/nftables.conf; then
		say "firewall unchanged"
	else
		say "firewall staged, not active. Next:  sudo fwall-fw apply   then, from a new login,  sudo fwall-fw confirm"
	fi
	;;

restore)
	bk=$(readlink -f $BACKUPS/last) && [ -d "$bk/files" ] || die "no backup"
	say "restoring $bk"
	# File by file: copying the tree would reset the modes of /etc itself.
	(cd "$bk/files" && find . -type f) | while IFS= read -r f; do cp -a "$bk/files/$f" "/$f"; done
	while IFS= read -r f; do rm -f "/$f"; done <"$bk/new"
	if [ -d $BACKUPS/netplan ] && [ ! -e /etc/systemd/network/20-wan.network ]; then
		mv $BACKUPS/netplan/*.yaml /etc/netplan/ 2>/dev/null || true
		rm -f /etc/cloud/cloud.cfg.d/99-fwall.cfg
	fi
	systemctl daemon-reload; networkctl reload || true
	say "files restored. Restart affected services, or reboot."
	;;
*) sed -n '2,7p' "$0"; exit 2 ;;
esac
