#!/bin/bash
# Runs the role against a fresh machine of an inventory with one host, and checks what it does there.
#   cases.sh INVENTORY WORKDIR REPO      LAN_CHECK=command, optional, must succeed whenever the router is good
#   POWER_CUT=command, optional, switches the machine off and on again without a shutdown
#   CASES="1 2 8" runs only these groups. All but 1 and 2 need a router that 2 installed
# It installs a router, breaks its firewall, network, login and DNS on purpose, and kills runs in the middle.
set -uo pipefail
INV=$(readlink -f "$1") W=$(mkdir -p "$2" && readlink -f "$2") REPO=$(readlink -f "$3")
CASES=" ${CASES:-1 2 3 4 5 6 7 8} "
cd "$W" || exit
export ANSIBLE_COLLECTIONS_PATH=$W/collections ANSIBLE_FORCE_COLOR=0 ANSIBLE_PIPELINING=1 ANSIBLE_CALLBACK_RESULT_FORMAT=yaml
fail=0 last=$W/last.log
# shellcheck disable=SC2053
is() { if [[ $2 == $3 ]]; then echo "ok    $1"; else echo "FAIL  $1: got '$2', want '$3'"; fail=1; why; fi; }
# The reason Ansible gave in the last run, once: a run that is cut off keeps no log
why() { if [ -f "$last" ] && [ "$(md5sum <"$last")" != "${told:-}" ]; then told=$(md5sum <"$last"); grep -aE -A9 "^fatal|^failed" "$last" | cut -c1-600 | sed 's/^/        /' | tail -12; fi; }
R() { ansible all -i "$INV" -b -m ansible.builtin.shell -a "$1; true" -o </dev/null 2>/dev/null | sed 's/.*(stdout) //; s/\\n/ /g'; }
# P VERSION [ARGS]...: run the role, print the counters
P() {
	local v=$1; shift
	ansible-playbook -i "$INV" site.yml -e "fwall_version=$v" "$@" >"$last" 2>&1 </dev/null
	cp "$last" "$W/run-$(date +%H%M%S).log"
	sed -n 's/^[^ ]* *: ok=[0-9]* *//p' "$last" | tr -s ' '
}
said() { tr -s '\n ' ' ' <"$last" | grep -c "$1"; }
good="*unreachable=0 failed=0*" same="changed=0 unreachable=0 failed=0*" bad="*failed=1*"
# Everything a rejected change must leave alone.
state() { R 'cat '"${1:-/opt/realsystem/fwall/config.env}"' /etc/hostname; nft -s list table inet fwall | grep -v "counter packets"; ip -br -4 a | cut -d" " -f1 | sort;
	find /etc/systemd/network /etc/nftables.d /etc/unbound /etc/kea /etc/ssh/sshd_config.d /etc/fwall /etc/suricata/update -type f | sort | xargs tail -n +1' | tee "$W/state.$(date +%H%M%S)" | md5sum; }
clean() { is "$1: nothing pending" "$(R 'ls -d /var/lib/fwall/net-pending /var/lib/fwall/nft/pending /var/lib/realsystem/fwall.transaction 2>/dev/null | wc -l')" 0
	is "$1: no other firewall is staged" "$(R 'diff -rq /etc/nftables.d /var/lib/fwall/staged/nftables.d 2>/dev/null | wc -l')" 0; }
lan() { [ -z "${LAN_CHECK:-}" ] || is "$1: a computer on the LAN is served" "$($LAN_CHECK 2>&1 | tail -1)" "*work through the router"; }
group() { [[ $CASES == *" $1 "* ]] && echo "--- $2"; }

rm -rf collections src ./run-*.log ./state.*; mkdir collections
ansible-galaxy collection build "$REPO/ansible/collection" --output-path . --force >/dev/null 2>&1
ansible-galaxy collection install ./realsystem-fwall-*.tar.gz -p collections --force >/dev/null 2>&1
cat >site.yml <<'Y'
- hosts: all
  become: true
  gather_facts: false
  tasks:
    - ansible.builtin.include_role:
        name: realsystem.fwall.router
        tasks_from: "{{ entry | default('main') }}"
Y

# Versions that are wrong in one way each, on top of the current commit.
git clone -q "$REPO" src && cd src || exit
git checkout -q --detach "$(git -C "$REPO" rev-parse HEAD)"
git config user.name test; git config user.email test@example.net
GOOD=$(git rev-parse HEAD)
mk() { git commit -qam "$1"; git branch -f "t-$1"; git rev-parse HEAD; git checkout -q --detach "$GOOD"; }
IN=rootfs/etc/nftables.d/30-input.nft NET=rootfs/etc/systemd/network
sed -i 's/^\t\t# ANTI-LOCKOUT/\t\tiifname $MGMT tcp dport 22 drop\n&/' $IN; FWLOCK=$(mk fwlock)
sed -i 's/^RequiredForOnline=no/&\nActivationPolicy=always-down/' $NET/20-mgmt.network; NETLOCK=$(mk netlock)
sed -i 's/^DHCP=yes/DHCP=no/' $NET/20-wan.network; WANBREAK=$(mk wanbreak)
echo "DenyUsers *" >>rootfs/etc/ssh/sshd_config.d/10-fwall.conf; SSHLOCK=$(mk sshlock)
sed -i 's/"respip validator iterator"/"respip iterator"/' rootfs/etc/unbound/unbound.conf.d/fwall.conf; NODNSSEC=$(mk nodnssec)
echo "}}}" >>$IN; BADNFT=$(mk badnft)
echo "test" >>README.md; DOCS=$(mk docs)
echo "# test" >>$IN; NEWFW=$(mk newfw)
git branch -f t-good "$GOOD"; git bundle create -q ../versions.bundle --branches='t-*'; cd .. || exit

# A new VM needs a moment.
for _ in $(seq 60); do [ "$(R 'echo up')" = up ] && break; sleep 5; done
R 'cloud-init status --wait >/dev/null 2>&1; command -v git >/dev/null || { apt-get update -q; apt-get install -y -q git; }' >/dev/null
ansible all -i "$INV" -b -m ansible.builtin.copy -a "src=versions.bundle dest=/srv/versions.bundle mode=0644" >/dev/null 2>&1
R 'mkdir -p /srv/test; cd /srv/test; [ -d fwall.git ] || git init -q --bare fwall.git; git -C fwall.git fetch -q -f /srv/versions.bundle "refs/heads/*:refs/heads/*"' >/dev/null
[ "$(R "git -C /srv/test/fwall.git cat-file -t $GOOD")" = commit ] || { echo "the machine did not get this repository (a shallow clone? it needs the full history)"; exit 1; }

if group 1 "a machine that is not a router"; then
	is "first installation needs a yes" "$(P "$GOOD")" "changed=0 $bad"
	is "and says so" "$(said fwall_allow_first_install)" "[1-9]*"
	is "a card that is not there" "$(P "$GOOD" -e entry=validate -e fwall_allow_first_install=true -e fwall_lan_mac=02:00:00:00:00:02)" "changed=0 $bad"
	is "an example address" "$(P "$GOOD" -e entry=validate -e fwall_allow_first_install=true -e fwall_nvr_ip=10.10.20.30)" "changed=0 $bad"
	is "a pool outside its network" "$(P "$GOOD" -e entry=validate -e fwall_allow_first_install=true -e fwall_iot_pool=10.10.31.5-10.10.31.9)" "changed=0 $bad"
	is "a branch name as version" "$(P main -e entry=validate -e fwall_allow_first_install=true)" "changed=0 $bad"
	is "good input" "$(P "$GOOD" -e entry=validate -e fwall_allow_first_install=true)" "$same"
	is "check mode" "$(P "$GOOD" --check --diff -e fwall_allow_first_install=true)" "$good"
	is "check mode did nothing" "$(R 'ls -d /opt/realsystem /var/lib/realsystem /var/lib/fwall 2>/dev/null | wc -l')" 0
fi
if group 2 "first installation"; then
	is "installs" "$(P "$GOOD" -e fwall_allow_first_install=true)" "$good"
	is "asks for a reboot" "$(said 'REBOOT NEEDED')" "[1-9]*"
	is "does not call it good yet" "$(R 'ls /var/lib/realsystem/fwall.json 2>/dev/null | wc -l')" 0
	is "again without reboot: no change" "$(P "$GOOD")" "$same"
	is "reboots when allowed, and works" "$(P "$GOOD" -e fwall_allow_reboot=true)" "$good"
	is "other users can read what they need" "$(R 'for f in /etc/resolv.conf /etc/hosts /etc/localtime /etc/systemd/network/20-wan.network /etc/unbound/unbound.conf.d/fwall.conf; do setpriv --reuid=65534 --clear-groups test -r $f || echo $f; done')" ""
	is "the settings are private" "$(R 'stat -c %a /opt/realsystem/fwall/config.env /var/lib/realsystem/fwall.last /var/lib/realsystem/fwall.json')" "600 700 600"
	is "records it" "$(R 'grep -c '"$GOOD"' /var/lib/realsystem/fwall.json')" 1
	lan "installed"
fi
if group 3 "nothing to do"; then
	before=$(state; R 'systemctl show -P ActiveEnterTimestampMonotonic suricata unbound kea-dhcp4-server vector ssh nftables')
	is "second run" "$(P "$GOOD")" "$same"
	is "touches and restarts nothing" "$(state; R 'systemctl show -P ActiveEnterTimestampMonotonic suricata unbound kea-dhcp4-server vector ssh nftables')" "$before"
	R 'nft delete table inet fwall; nft add element inet fwall_dyn ban4 "{ 198.51.100.7 timeout 1h }"; systemctl stop unbound kea-dhcp4-server fwall-health.timer' >/dev/null
	is "lost rules, stopped services: check mode names them" "$(P "$GOOD" --check | grep -c failed=; said 'would load or start again: nftables, unbound, kea-dhcp4-server, fwall-health.timer')" "1*[1-9]"
	is "check mode leaves them" "$(R 'nft list tables | grep -c "inet fwall$"')" 0
	is "the next run repairs them" "$(P "$GOOD")" "$good"
	is "all is back" "$(state)" "${before%%$'\n'*}"
	is "the bans stay" "$(R 'nft list set inet fwall_dyn ban4 | grep -c 198.51.100.7')" 1
	R 'nft insert rule inet fwall input tcp dport 9999 accept' >/dev/null
	is "a rule added by hand" "$(P "$GOOD")" "$good"
	is "is gone" "$(state)" "${before%%$'\n'*}"
	is "then nothing" "$(P "$GOOD")" "$same"
	is "a new commit without new files" "$(P "$DOCS")" "$good"
	is "the secret is in no log" "$(cat ./run-*.log | grep -c TOPSECRET)" 0
fi
if group 4 "good changes"; then
	R 'fwall-ips mode ips; fwall-wg add phone 10.10.200.20 vpn.example.net; echo 192.0.2.99 >/var/lib/fwall/test-marker' >/dev/null
	is "check mode shows a change" "$(P "$GOOD" --check -e fwall_iot_gw_cidr=10.10.30.2/24)" "$good"
	is "check mode names it" "$(said 'IOT_GW_CIDR')" "[1-9]*"
	is "network and firewall together" "$(P "$GOOD" -e fwall_iot_gw_cidr=10.10.30.2/24 -e '{"fwall_admin_ips": ["10.10.10.21"]}')" "$good"
	is "new address is live" "$(R 'ip -4 -br a show lan0.30')" "*10.10.30.2/24*"
	is "new admin is live" "$(R 'nft list chain inet fwall in_main | grep -c 10.10.10.21')" 1
	clean "after it"
	is "IPS mode survives" "$(R 'fwall-ips status | head -1')" "*ips"
	is "VPN peer survives" "$(R 'ls /etc/systemd/network/50-wg0.netdev.d')" phone.conf
	is "and back" "$(P "$GOOD")" "$good"
	is "a new firewall version" "$(P "$NEWFW")" "$good"
	is "and back" "$(P "$GOOD")" "$good"
	is "second run" "$(P "$GOOD")" "$same"
	lan "changed"
fi
if group 5 "bad changes, each must end where it began"; then
	before=$(state)
	for t in "a firewall without login:$FWLOCK:fwall rolled it back" "a network without login:$NETLOCK:fwall rolled it back" \
		"an SSH setup without login:$SSHLOCK:nobody confirmed" "a WAN without address:$WANBREAK:wan0 has no address" \
		"a resolver without DNSSEC:$NODNSSEC:DNSSEC" "a firewall with a syntax error:$BADNFT:install.sh deploy failed"; do
		IFS=: read -r what v why <<<"$t"
		is "$what: refused" "$(P "$v")" "$bad"
		is "$what: says why" "$(said "$why")" "[1-9]*"
		is "$what: all is back" "$(state)" "$before"
		clean "$what"
	done
	is "the good version afterwards" "$(P "$GOOD")" "$good"
	is "and nothing after that" "$(P "$GOOD")" "$same"
	lan "after the bad changes"
fi
if group 6 "interrupted runs, and changes of others"; then
	before=$(state)
	ansible-playbook -i "$INV" site.yml -e "fwall_version=$NEWFW" -e fwall_iot_gw_cidr=10.10.30.3/24 >killed.log 2>&1 </dev/null & pid=$!
	for _ in $(seq 2000); do grep -q "Ask whether the router works" killed.log && break; sleep 0.1; done
	kill -9 $pid; wait $pid 2>/dev/null
	is "a change is left over" "$(R 'cat /var/lib/realsystem/fwall.transaction/phase')" waiting
	is "the next run waits, and does not confirm it" "$(P "$GOOD")" "$good"
	is "the router is as before" "$(state)" "$before"
	is "the leftover was undone, not confirmed" "$(R 'journalctl -t fwall-net -t fwall-fw -b --since -6min -o cat | grep -c -E "confirmed and saved|change confirmed"')" 0
	R 'S=/var/lib/fwall/staged; echo "# someone else" >>$S/nftables.d/40-forward.nft; fwall-fw apply -t 900' >/dev/null
	is "someone else's change: refused" "$(P "$GOOD" -e fwall_domain=other.arpa)" "changed=0 $bad"
	is "someone else's change: still theirs" "$(R 'fwall-fw status | grep -c "PENDING change"')" 1
	R 'fwall-fw rollback; cp /etc/nftables.d/*.nft /var/lib/fwall/staged/nftables.d/' >/dev/null
	R 'echo "{broken" >/var/lib/realsystem/fwall.json' >/dev/null
	is "a broken state file" "$(P "$GOOD")" "$good"
	is "is kept" "$(R 'ls /var/lib/realsystem | grep -c unreadable')" 1
	R 'touch /opt/realsystem/fwall/x' >/dev/null
	is "a checkout changed by hand" "$(P "$GOOD")" "changed=0 $bad"
	R 'rm /opt/realsystem/fwall/x' >/dev/null
	clean "at the end"
fi
if group 7 "taking over a router that was installed by hand"; then
	R 'rm -rf /home/me; mkdir /home/me; mv /opt/realsystem/fwall /home/me/fwall; rm -rf /var/lib/realsystem' >/dev/null
	before=$(state /dev/null)
	is "compare" "$(P "$GOOD" -e entry=compare -e fwall_compare_config=/home/me/fwall/config.env)" "$same"
	is "finds no difference" "$(said 'No differences')" "[1-9]*"
	P "$GOOD" -e entry=compare -e fwall_compare_config=/home/me/fwall/config.env -e fwall_lab_vlan=21 -e fwall_webhook_url=https://h.example.net/TOPSECRET2 >/dev/null
	is "finds one, hides the secret" "$(said LAB_VLAN) $(said WEBHOOK_URL) $(said TOPSECRET)" "1 1 0"
	is "different settings are refused" "$(P "$GOOD" -e fwall_lab_vlan=21)" "$bad"
	is "nothing changed" "$(R 'ls /var/lib/fwall/net-pending /opt/realsystem/fwall/config.env 2>/dev/null | wc -l')" 0
	is "equal settings are taken over" "$(P "$GOOD")" "$good"
	is "no network or firewall change" "$(R 'grep -c -E "NETWORK CHANGES|firewall staged" /var/lib/realsystem/fwall.last/log; grep -c "firewall unchanged" /var/lib/realsystem/fwall.last/log')" "0 1"
	is "all is as before" "$(state /dev/null)" "$before"
	is "second run" "$(P "$GOOD")" "$same"
	lan "taken over"
fi
if [ -n "${POWER_CUT:-}" ] && group 8 "power cuts"; then
	# The change itself is good. What counts is that nothing is lost, and nothing kept that nobody confirmed.
	for t in "network and SSH:$SSHLOCK:-e fwall_iot_gw_cidr=10.10.30.4/24" "only SSH:$SSHLOCK:-e fwall_domain=home.arpa"; do
		IFS=: read -r what v args <<<"$t"
		before=$(state)
		# shellcheck disable=SC2086
		ansible-playbook -i "$INV" site.yml -e "fwall_version=$v" $args >killed.log 2>&1 </dev/null & pid=$!
		for _ in $(seq 2000); do grep -q "Drop the old connection" killed.log && break; sleep 0.1; done
		kill -9 $pid; wait $pid 2>/dev/null
		$POWER_CUT; sleep 20
		for _ in $(seq 60); do [ "$(R 'echo up')" = up ] && break; sleep 5; done
		is "$what: no file is empty" "$(R 'cd /; grep -v staged /var/lib/fwall/manifest | xargs ls -s | grep -c "^ *0 "; wc -l </var/lib/fwall/manifest')" "0 [1-9]*"
		is "$what: the next run undoes and goes on" "$(P "$GOOD")" "$good"
		is "$what: all is back" "$(state)" "$before"
		clean "$what"
	done
	lan "after a power cut"
fi
[ $fail = 0 ] && echo "ALL PASSED" || { echo "SOME TESTS FAILED, logs in $W"; exit 1; }
