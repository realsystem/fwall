#!/bin/bash
# fwall installer for Ubuntu Server 26.04 LTS.
#   ./install.sh setup      asks for every setting, writes config.env, then installs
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

# Problems are collected, so one run shows everything there is to fix.
problems=0
problem() { # MESSAGE [HELP LINE]...
	problems=$((problems + 1)); echo >&2; echo "ERROR: $1" >&2; shift
	local l; for l in "$@"; do echo "    $l" >&2; done
}

nic_mac() { ethtool -P "$1" 2>/dev/null | awk '{print tolower($3)}'; }

list_nics() {
	local n d
	echo "Network cards in this machine:"
	for n in /sys/class/net/*; do
		[ -e "$n/device" ] || continue
		d=$(basename "$n")
		printf '  %-12s %s  %-8s %s\n' "$d" "$(nic_mac "$d")" \
			"$(basename "$(readlink -f "$n/device/driver" 2>/dev/null)")" "link $(cat "$n/operstate")"
	done
}

check_nics() {
	local k want n found bad=() lines
	for k in WAN_MAC LAN_MAC MGMT_MAC; do
		want=$(get $k); [ -n "$want" ] || continue
		found=
		for n in /sys/class/net/*; do
			[ -e "$n/device" ] || continue
			if [ "$(nic_mac "$(basename "$n")")" = "${want,,}" ]; then found=$(basename "$n"); fi
		done
		if [ -n "$found" ]; then echo "    $k -> $found"; continue; fi
		bad+=("$k=$want")
	done
	[ ${#bad[@]} -gt 0 ] || return 0
	mapfile -t lines < <(list_nics)
	problem "no network card has this address: ${bad[*]}" "${lines[@]}" \
		"Blink a port's LED to find it:   sudo ethtool --identify <name> 10" \
		"Then copy the addresses:         nano config.env"
}

check_ssh_key() {
	[ -z "$(find /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys -size +0 2>/dev/null || true)" ] || return 0
	local u=${SUDO_USER:-$(id -un)} addr
	addr=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
	problem "no SSH key found. The install turns password logins off, so without a key you would be locked out." \
		"On your own computer (Linux, macOS), not on this machine:" \
		"  ssh-keygen -t ed25519                  # only if you have no key yet" \
		"  ssh-copy-id $u@${addr:-<this-machine>}" \
		"On Windows, in PowerShell:" \
		"  type \$env:USERPROFILE\\.ssh\\id_ed25519.pub | ssh $u@${addr:-<this-machine>} \"mkdir -p -m 700 .ssh; cat >> .ssh/authorized_keys\"" \
		"Or, if your key is on GitHub, on this machine, WITHOUT sudo:" \
		"  mkdir -p -m 700 ~/.ssh && curl -fsS https://github.com/<github-user>.keys >> ~/.ssh/authorized_keys" \
		"Then prove that the key works, from your computer:" \
		"  ssh -o PreferredAuthentications=publickey $u@${addr:-<this-machine>}"
}

preflight() {
	. /etc/os-release
	[ "$ID $VERSION_ID" = "ubuntu 26.04" ] || die "needs Ubuntu Server 26.04, found $PRETTY_NAME"
	[ -f config.env ] || die "no config.env yet. Run:  sudo ./install.sh setup   (or: cp config.env.example config.env && nano config.env)"
	command -v ethtool >/dev/null || die "ethtool is missing. Run:  sudo apt install -y ethtool"
	./render.py || die "config.env has a problem (see the line above). Run:  nano config.env"
	# SKIP_HW_CHECK=1 is for preparing a disk image on another machine.
	if [ -z "${SKIP_HW_CHECK:-}" ]; then
		check_nics
		if [ "$(get WAN_TYPE)" = wifi ] && ! systemd-creds decrypt --name=wifi.conf /etc/fwall/wifi.cred - >/dev/null 2>&1; then
			problem "WAN_TYPE=wifi, but this machine has no usable WiFi password stored" \
				"Choose the network and enter it:   sudo ./install.sh setup"
		fi
		local c cpus; cpus=$(nproc --all)
		for c in $(get SURICATA_CPUS | tr , ' '); do
			[ "$c" -lt "$cpus" ] || problem "SURICATA_CPUS: there is no core $c, this CPU has 0 to $((cpus - 1))" \
				"See which are physical cores:   lscpu -e=CPU,CORE" \
				"Then set SURICATA_CPUS:         nano config.env"
		done
	fi
	check_ssh_key
	local free; free=$(df --output=avail -BG /var | tail -1 | tr -dc 0-9)
	if [ "${1:-}" != deploy ] && [ "$free" -lt 10 ]; then
		local dev; dev=$(findmnt -no SOURCE -T /var)
		local help=("See what uses the space:   sudo du -xhd1 /var | sort -h")
		case $dev in /dev/mapper/*) help+=("Ubuntu's installer often leaves half of the disk unassigned. Check, then grow:"
			"  sudo vgs" "  sudo lvextend -r -l +100%FREE $dev") ;; esac
		problem "/var needs at least 10 GB free, it has $free GB" "${help[@]}"
	fi
	if [ $problems -gt 0 ]; then echo >&2; die "$problems problem(s) to fix. Nothing was installed. Then run:  sudo ./install.sh ${cmd:-check}"; fi
	say "preflight passed"
}

vector_outdated() { [ "$(dpkg-query -W -f '${Version}' vector 2>/dev/null | cut -d- -f1)" != "$(get VECTOR_VERSION)" ]; }
vector_package() {
	vector_outdated || return 0
	local v deb; v=$(get VECTOR_VERSION)
	say "installing Vector $v (pinned by checksum)"
	deb=$(mktemp --suffix=.deb)
	curl -fsSL -o "$deb" "https://github.com/vectordotdev/vector/releases/download/v$v/vector_$v-1_amd64.deb"
	echo "$(get VECTOR_SHA256)  $deb" | sha256sum -c - || die "Vector checksum mismatch"
	DEBIAN_FRONTEND=noninteractive apt-get install -y -q --allow-downgrades "$deb"; rm -f "$deb"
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
	if [ "$(get WAN_TYPE)" = wifi ]; then list+=(wpasupplicant iw rfkill wireless-regdb); fi
	apt-get install -y -q --no-install-recommends "${list[@]}"
	# The PPA package already contains suricata-update; Ubuntu's does not.
	command -v suricata-update >/dev/null || apt-get install -y -q --no-install-recommends suricata-update
	vector_package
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
	# An interface that this config is about to create does not exist yet, and Kea insists.
	local d missing=
	for d in $(sed -n 's/^ *"interfaces": \[\(.*\)\].*/\1/p' $B/etc/kea/kea-dhcp4.conf | tr -d '",'); do
		[ -e "/sys/class/net/$d" ] || missing=1
	done
	[ -z "$missing" ] ||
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

# Save every file that will change, before the first one does. Two steps with a sync in between:
# a power cut must never leave both a new file and its backup half written.
backup_files() {
	local skip=$1 f
	# 0700 and cp -a: the old files can hold secrets, and must keep their modes.
	install -d -m 0700 $BACKUPS
	bk=$BACKUPS/$(date +%Y%m%d-%H%M%S); mkdir -p "$bk/files"; : >"$bk/new"; : >"$bk/changed"
	[ ! -f $MANIFEST ] || cp $MANIFEST "$bk/manifest"
	(cd $B && find . -type f | sed 's|^\./||' | sort) >"$bk/manifest.new"
	while IFS= read -r f; do
		[[ -n $skip && $f =~ $skip ]] && continue
		cmp -s "$B/$f" "/$f" && continue
		if [ -e "/$f" ]; then mkdir -p "$bk/files/$(dirname "$f")"; cp -a "/$f" "$bk/files/$f"; else echo "$f" >>"$bk/new"; fi
		echo "$f" >>"$bk/changed"
	done <"$bk/manifest.new"
	# Files from an earlier deploy that this config no longer has, for example wg0
	# after WG_ENABLE=no. Left in place they would stay active.
	if [ -f $MANIFEST ]; then
		while IFS= read -r f; do
			[[ -n $skip && $f =~ $skip ]] && continue
			[ -e "/$f" ] || continue
			mkdir -p "$bk/files/$(dirname "$f")"; cp -a "/$f" "$bk/files/$f"
			echo "$f" >>"$bk/changed"
		done < <(comm -23 $MANIFEST "$bk/manifest.new")
	fi
	# An empty deploy must not replace the backup that "restore" would use.
	if [ -s "$bk/changed" ]; then ln -sfn "$bk" $BACKUPS/last; fi
	sync
}

write_files() {
	local f
	while IFS= read -r f; do
		if [ -e "$B/$f" ]; then install -D -m "$(mode_for "$f")" "$B/$f" "/$f"; else rm -f "/$f"; fi
	done <"$bk/changed"
	install -D -m 0644 "$bk/manifest.new" $MANIFEST
	sync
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
	if [ "$(get WAN_TYPE)" = wifi ]; then systemctl enable fwall-wifi; fi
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

cmd=${1:-}
case $cmd in
setup)
	. /etc/os-release
	[ "$ID $VERSION_ID" = "ubuntu 26.04" ] || die "needs Ubuntu Server 26.04, found $PRETTY_NAME"
	command -v ethtool >/dev/null || { say "installing ethtool, needed to read the network cards"; apt-get update -q; apt-get install -y -q ethtool; }
	exec python3 ./configure.py
	;;

check)
	preflight
	if command -v suricata >/dev/null && command -v vector >/dev/null; then validate
	else say "packages are not installed yet, so \"install\" does the rest of the validation"; fi
	say "ok"
	;;

install)
	preflight; packages; validate
	say "installing files"
	backup_files ""; write_files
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
	preflight deploy
	vector=; if vector_outdated; then vector=1; vector_package; fi
	validate
	say "staging the firewall"
	rm -rf $STAGED; mkdir -p $STAGED; cp -r $B/etc/nftables.conf $B/etc/nftables.d $STAGED/
	backup_files '^etc/nftables\.(conf|d/)'
	net=; if grep -qE '^etc/systemd/network/.*\.(network|netdev)$' "$bk/changed"; then net=1; echo "$bk" >"$NETPENDING"; sync; fi
	write_files
	finish_files
	identity; hostname "$(get HOSTNAME)"
	enable_units 2>/dev/null
	say "changed files:"; sed 's/^/    /' "$bk/changed"
	if grep -q '\.link$' "$bk/changed"; then update-initramfs -u
		echo "    Network cards changed: takes effect after a reboot. If a network change is also"
		echo "    pending, confirm it first: an unconfirmed one is undone at boot."; fi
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
	# The package does not restart it.
	[ -z "$vector" ] || systemctl restart vector
	say "deployed"
	;;

restore)
	bk=$(readlink -e $BACKUPS/last) || die "no backup"
	# Run the copy in this repo: the installed one may be what is being undone.
	bash rootfs/usr/local/sbin/fwall-net restore "$bk"
	;;
*) sed -n '2,8p' "$0"; exit 2 ;;
esac
