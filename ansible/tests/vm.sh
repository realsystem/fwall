#!/bin/bash
# Turns a fresh Ubuntu VM into a router with the Ansible role, over SSH, then tries to break it.
#   sudo ansible/tests/vm.sh WORKDIR
# Needs KVM (without it: hours), qemu-system-x86, qemu-utils, dosfstools, git, ansible-core and internet access.
# About 15 minutes, 4 GB of memory and 10 GB of disk. A network namespace plays a computer on the LAN.
set -euo pipefail
W=$(mkdir -p "$1" && readlink -f "$1"); D=$(dirname "$(readlink -f "$0")"); REPO=$(readlink -f "$D/../..")
FROM=https://cloud-images.ubuntu.com/releases/resolute/release
IMAGE=ubuntu-26.04-server-cloudimg-amd64.img
PORT=${PORT:-2222}
PC=fwall-pc TAP=fwall-tap
cpu=(-accel kvm -cpu host -smp 4)
# shellcheck disable=SC2217
if ! (: <>/dev/kvm) 2>/dev/null; then echo "no KVM here: very slow"; cpu=(-accel "tcg,thread=multi" -cpu max -smp 4); fi
stop() {
	if [ -s "$W/vm.pid" ]; then kill "$(cat "$W/vm.pid")" 2>/dev/null || true; fi
	ip addr del 8.8.8.8/32 dev lo 2>/dev/null || true
	rm -f "$W/vm.pid"; ip netns del $PC 2>/dev/null || true; sleep 1; ip link del $TAP 2>/dev/null || true
}
trap stop EXIT; stop

sum=$(curl -fsSL $FROM/SHA256SUMS | sed -n "s/ \*$IMAGE\$//p")
echo "$sum  $W/$IMAGE" | sha256sum -c --status 2>/dev/null || curl -fsSL -o "$W/$IMAGE" "$FROM/$IMAGE"
echo "$sum  $W/$IMAGE" | sha256sum -c
[ -f "$W/key" ] || ssh-keygen -q -t ed25519 -N '' -f "$W/key"
qemu-img create -q -f qcow2 -b "$W/$IMAGE" -F qcow2 "$W/disk.qcow2" 16G

rm -rf "$W/seed" "$W/known_hosts"; mkdir "$W/seed"
echo 'instance-id: fwall-test' >"$W/seed/meta-data"
cat >"$W/seed/user-data" <<U
#cloud-config
users:
  - name: tester
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    shell: /bin/bash
    ssh_authorized_keys: ["$(cat "$W/key.pub")"]
U
truncate -s 8M "$W/seed.img"; mkfs.vfat -n CIDATA "$W/seed.img" >/dev/null
mkdir -p "$W/mnt"; mount -o loop "$W/seed.img" "$W/mnt"; cp "$W"/seed/* "$W/mnt/"; umount "$W/mnt"

# The LAN card's cable ends in a tap device. The computer sits in VLAN 10.
ip tuntap add $TAP mode tap; ip link set $TAP up; ip netns add $PC
ip link add link $TAP name pc type vlan id 10; ip link set pc netns $PC
ip -n $PC link set lo up; ip -n $PC link set pc up

# The management port has 192.168.254.1 before the installation by DHCP, and afterwards as a fixed address.
# The WAN reaches the internet through QEMU, which needs this to pass on ping.
sysctl -qw net.ipv4.ping_group_range="0 2147483647"
# GitHub's runners let no ping out, and the router rightly wants an answer. There this computer answers for one of the addresses it tries.
if ! ping -c 2 -W 2 1.1.1.1 >/dev/null 2>&1; then echo "no ping to the internet here: 8.8.8.8 is played by this computer"; ip addr add 8.8.8.8/32 dev lo; fi
cat >"$W/power.sh" <<P
#!/bin/bash
# Off without a shutdown, then on.
if [ -s "$W/vm.pid" ]; then kill -9 "\$(cat "$W/vm.pid")"; sleep 2; fi
exec qemu-system-x86_64 -name fwall-test -machine q35 ${cpu[*]} -m 3500 -display none -daemonize \\
	-pidfile "$W/vm.pid" -serial "file:$W/vm.log" \\
	-drive "file=$W/disk.qcow2,if=virtio,cache=unsafe" -drive "file=$W/seed.img,if=virtio,format=raw" \\
	-netdev user,id=w -device e1000e,netdev=w,mac=52:54:00:00:00:01 \\
	-netdev tap,id=l,ifname=$TAP,script=no,downscript=no -device e1000e,netdev=l,mac=52:54:00:00:00:02 \\
	-netdev "user,id=m,net=192.168.254.0/24,host=192.168.254.2,dhcpstart=192.168.254.1,hostfwd=tcp:127.0.0.1:$PORT-192.168.254.1:22" \\
	-device e1000e,netdev=m,mac=52:54:00:00:00:03
P
chmod +x "$W/power.sh"; "$W/power.sh"

cat >"$W/inventory.yml" <<Y
all:
  hosts:
    router:
      ansible_host: 127.0.0.1
      ansible_port: $PORT
      ansible_user: tester
      ansible_ssh_private_key_file: $W/key
      ansible_ssh_common_args: "-o UserKnownHostsFile=$W/known_hosts -o StrictHostKeyChecking=accept-new"
  vars:
    fwall_repo_url: /srv/test/fwall.git
    fwall_wan_mac: "52:54:00:00:00:01"
    fwall_lan_mac: "52:54:00:00:00:02"
    fwall_mgmt_mac: "52:54:00:00:00:03"
    fwall_isp_gw_ip: 10.0.2.2
    fwall_admin_ips: [10.10.10.20]
    fwall_nvr_ip: 10.10.20.31
    fwall_siem_server_ip: 10.10.20.40
    fwall_prometheus_ip: 10.10.20.42
    fwall_accept_example_values: [siem_server_ip]
    fwall_webhook_url: "http://hook.example.net/TOPSECRET"
Y
LAN_CHECK="$D/lan_check.sh $PC" POWER_CUT="$W/power.sh" "$D/cases.sh" "$W/inventory.yml" "$W/cases" "$REPO"
