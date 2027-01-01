#!/bin/bash
# Lint and validate every config with the real daemons. Needs Ubuntu 26.04 with the
# packages installed, root, and a kernel with nft_queue for the queue rules.
set -euo pipefail
cd "$(dirname "$0")/.."
# The Ansible role has its own copies as real files: a link that leaves the collection is lost when it is installed from git.
for f in render.py config.env.example; do
	c=ansible/collection/roles/router/files/$f
	{ [ ! -L $c ] && cmp $f $c; } || { echo "copy the new $f: cp --remove-destination $f $c"; exit 1; }
done
python3 tests/render_test.py
python3 tests/configure_test.py
python3 tests/daemons_test.py
# shellcheck disable=SC2046
shellcheck -S warning -e SC1091 install.sh tests/*.sh tests/vm/*.sh ansible/tests/*.sh ansible/collection/roles/router/files/fwall-transaction $(grep -rl '^#!/bin/bash' rootfs/usr/local/sbin)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
for f in render.py configure.py wifi.py $(grep -rl 'python3$' rootfs/usr/local/sbin) rootfs/usr/local/lib/fwall/*.py; do
	python3 -c 'import ast,sys; ast.parse(open(sys.argv[1]).read())' "$f"; done
for variant in "" "s/^SIEM_TYPE=.*/SIEM_TYPE=opensearch/;s/^TAILSCALE_ENABLE=.*/TAILSCALE_ENABLE=yes/;s/^IPS_EAST_WEST=.*/IPS_EAST_WEST=yes/;s/^WG_ENABLE=.*/WG_ENABLE=no/;s/^WAN_TYPE=.*/WAN_TYPE=wifi/;s/^MGMT_MAC=.*/MGMT_MAC=02:00:00:00:00:03/;s/^MGMT_DHCP=.*/MGMT_DHCP=yes/;s/^LAN_UNTAGGED_MAIN=.*/LAN_UNTAGGED_MAIN=yes/"; do
	sed "$variant" config.env.example >"$T/c.env"
	./render.py "$T/c.env" "$T/b"
	B=$T/b/rootfs/etc
	{ grep -v '^include' $B/nftables.conf; cat $B/nftables.d/*.nft; } >"$T/all.nft"
	modprobe nft_queue 2>/dev/null || sed -i 's/queue flags bypass to .*/counter/' "$T/all.nft"
	unshare -n nft -c -f "$T/all.nft"; unshare -n nft -c -f $B/fwall/emergency.nft
	unbound-checkconf $B/unbound/unbound.conf.d/fwall.conf
	mkdir -p "$T/log"; suricata -T -c $B/suricata/suricata.yaml -S $B/suricata/rules/fwall-local.rules -l "$T/log"
	if command -v vector >/dev/null; then vector validate --no-environment $B/vector/vector.yaml; fi
	# Kea insists that interfaces exist, so check the rest.
	install -d -m 0750 /run/kea /run/lock/kea
	sed 's/"interfaces": \[.*/"interfaces": [ ],/' $B/kea/kea-dhcp4.conf >"$T/kea.conf"; kea-dhcp4 -t "$T/kea.conf"
done
echo "static checks passed"
