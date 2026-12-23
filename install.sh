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
MANIFEST=/var/lib/fwall/manifest
NETPENDING=/var/lib/fwall/net-pending
bk=
export LC_ALL=C
say() { echo "==> $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run with sudo"
# Same reading as render.py: spaces around the value and one pair of quotes go.
get() { sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" config.env | tail -1 | sed "s/[[:space:]]*\$//; s/^[\"']//; s/[\"']\$//"; }

preflight() {
	. /etc/os-release
	[ "$ID $VERSION_ID" = "ubuntu 26.04" ] || die "needs Ubuntu 26.04, found $PRETTY_NAME"
	[ -f config.env ] || die "cp config.env.example config.env, then edit it"
	command -v ethtool >/dev/null || die "ethtool is missing: sudo apt install ethtool"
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
		iputils-ping bind9-dnsutils ca-certificates logrotate tzdata openssh-server unattended-upgrades intel-microcode sudo)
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
	# A broken sshd config is a lockout. -G parses without needing host keys.
	sshd -G -f $B/etc/ssh/sshd_config.d/10-fwall.conf >/dev/null || die "sshd"
	visudo -cqf $B/etc/sudoers.d/fwall || die "sudoers"
	rm -rf "$t"
}

mode_for() { case $1 in
	etc/sudoers.d/*) echo 0440 ;; etc/fwall/fwall.env) echo 0600 ;;
	usr/local/sbin/*) echo 0755 ;; *) echo 0644 ;; esac; }

# Copy changed files, keeping the old ones. Prints the changed paths.
copy_files() {
	local skip=$1 f
	# 0700 and cp -a: the old files can hold secrets, and must keep their modes.
	install -d -m 0700 $BACKUPS
	bk=$BACKUPS/$(date +%Y%m%d-%H%M%S); mkdir -p "$bk/files"; : >"$bk/new"; : >"$bk/changed"
	[ ! -f $MANIFEST ] || cp $MANIFEST "$bk/manifest"
	while IFS= read -r f; do
		[[ -n $skip && $f =~ $skip ]] && continue
		cmp -s "$B/$f" "/$f" && continue
		if [ -e "/$f" ]; then mkdir -p "$bk/files/$(dirname "$f")"; cp -a "/$f" "$bk/files/$f"; else echo "$f" >>"$bk/new"; fi
		install -D -m "$(mode_for "$f")" "$B/$f" "/$f"
		echo "$f" >>"$bk/changed"
	done < <(cd $B && find . -type f | sed 's|^\./||' | sort)
	# Files from an earlier deploy that this config no longer has, for example wg0
	# after WG_ENABLE=no. Left in place they would stay active.
	(cd $B && find . -type f | sed 's|^\./||' | sort) >"$bk/manifest.new"
	if [ -f $MANIFEST ]; then
		while IFS= read -r f; do
			[[ -n $skip && $f =~ $skip ]] && continue
			[ -e "/$f" ] || continue
			mkdir -p "$bk/files/$(dirname "$f")"; mv "/$f" "$bk/files/$f"
			echo "$f" >>"$bk/changed"
		done < <(comm -23 $MANIFEST "$bk/manifest.new")
	fi
	install -D -m 0644 "$bk/manifest.new" $MANIFEST
	# An empty deploy must not replace the backup that "restore" would use.
	if [ -s "$bk/changed" ]; then ln -sfn "$bk" $BACKUPS/last; fi
}

identity() {
	get HOSTNAME >/etc/hostname
	grep -q "127.0.1.1 .*$(get HOSTNAME)" /etc/hosts || echo "127.0.1.1 $(get HOSTNAME).$(get DOMAIN) $(get HOSTNAME)" >>/etc/hosts
	ln -sfn "/usr/share/zoneinfo/$(get TIMEZONE)" /etc/localtime
}

enable_units() {
	systemctl enable systemd-networkd nftables suricata unbound kea-dhcp4-server chrony ssh vector \
		prometheus-node-exporter fwall-responder fwall-nfq-watchdog fwall-netpending \
		fwall-{health,metrics,logrotate,blocklist,rules}.timer \
		"fwall-offload@$(get WAN_IF)" "fwall-offload@$(get LAN_SFP_IF)" serial-getty@ttyS0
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
check)
	preflight
	if command -v suricata >/dev/null && command -v vector >/dev/null; then validate
	else say "packages are not installed yet, so \"install\" does the rest of the validation"; fi
	say "ok"
	;;

install)
	preflight; packages; validate
	say "installing files"
	copy_files ""
	finish_files
	# netplan and cloud-init would fight our networkd files.
	mkdir -p $BACKUPS/netplan
	if compgen -G '/etc/netplan/*.yaml' >/dev/null; then mv /etc/netplan/*.yaml $BACKUPS/netplan/; fi
	if [ -d /etc/cloud/cloud.cfg.d ]; then echo 'network: {config: disabled}' >/etc/cloud/cloud.cfg.d/99-fwall.cfg; fi
	identity
	# The router resolves through its own Unbound, with public fallbacks for when
	# Unbound is broken and you need apt.
	systemctl disable systemd-resolved 2>/dev/null || true
	rm -f /etc/resolv.conf
	printf 'nameserver 127.0.0.1\nnameserver 1.1.1.1\nnameserver 9.9.9.9\noptions timeout:2 attempts:2\n' >/etc/resolv.conf
	enable_units
	say "building the initial rule set (alert-only)"
	/usr/local/sbin/fwall-ips update ||
		echo "    No usable download now: starting with local rules, the nightly timer retries."
	# .link files must be in the initramfs: the NICs get their names there.
	update-initramfs -u; if command -v update-grub >/dev/null; then update-grub; fi
	say "done. Nothing on the live network changed yet. Reboot to become the router:"
	echo "    Read docs/runbook.md first. Have a keyboard or serial console at hand."
	;;

deploy)
	[ ! -e "$NETPENDING" ] || die "a network change is not confirmed yet: sudo fwall-net confirm, or rollback"
	preflight deploy; validate
	say "staging the firewall"
	rm -rf $STAGED; mkdir -p $STAGED; cp -r $B/etc/nftables.conf $B/etc/nftables.d $STAGED/
	copy_files '^etc/nftables\.(conf|d/)'
	net=; if grep -qE '^etc/systemd/network/.*\.(network|netdev)$' "$bk/changed"; then net=1; echo "$bk" >"$NETPENDING"; fi
	finish_files
	identity; hostname "$(get HOSTNAME)"
	enable_units 2>/dev/null
	say "changed files:"; sed 's/^/    /' "$bk/changed"
	if grep -q '\.link$' "$bk/changed"; then update-initramfs -u; echo "    .link files changed: takes effect after a reboot"; fi
	if diff -rq /etc/nftables.d $STAGED/nftables.d >/dev/null && cmp -s /etc/nftables.conf $STAGED/nftables.conf; then
		say "firewall unchanged"
	else
		say "firewall staged, not active. Next:  sudo fwall-fw apply   then, from a new login,  sudo fwall-fw confirm"
	fi
	if [ -n "$net" ]; then
		say "NETWORK CHANGES NOW. It reverts in 120 s unless you log in again and run:"
		echo "        sudo fwall-net confirm"
	fi
	# systemd runs this part, so it finishes even if the change cuts this login off.
	if [ -s "$bk/changed" ]; then
		systemd-run --quiet --collect --wait --pipe --unit=fwall-activate /usr/local/sbin/fwall-net activate "$bk" ||
			die "activation had errors, see: journalctl -u fwall-activate"
	fi
	say "deployed"
	;;

restore)
	bk=$(readlink -e $BACKUPS/last) || die "no backup"
	# Run the copy in this repo: the installed one may be what is being undone.
	bash rootfs/usr/local/sbin/fwall-net restore "$bk"
	;;
*) sed -n '2,7p' "$0"; exit 2 ;;
esac
