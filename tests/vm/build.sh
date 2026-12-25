#!/bin/bash
# Build the router and "world" disk images for tests/vm/run.sh.
#   sudo tests/vm/build.sh WORKDIR
# Needs: debootstrap qemu-system-x86 e2fsprogs openssh-client, about 15 GB of disk.
# Every run makes a new image tree under WORKDIR/run-<time>; delete old ones by hand.
set -euo pipefail
W=$(mkdir -p "$1" && readlink -f "$1"); REPO=$(readlink -f "$(dirname "$0")/../..")
MIRROR=${MIRROR:-http://archive.ubuntu.com/ubuntu}
R=$W/base
if [ ! -e "$R/.ready" ]; then
	s=/usr/share/debootstrap/scripts; [ -e $s/resolute ] || ln -s gutsy $s/resolute
	[ -e "$R/bin" ] || debootstrap --variant=minbase --components=main,universe \
		--include=systemd,systemd-sysv,dbus,udev,iproute2,ca-certificates resolute "$R" "$MIRROR"
	printf "deb $MIRROR %s main universe\n" resolute resolute-updates resolute-security >"$R/etc/apt/sources.list"
	cp -L /etc/resolv.conf "$R/etc/resolv.conf"
	printf '#!/bin/sh\nexit 101\n' >"$R/usr/sbin/policy-rc.d"; chmod +x "$R/usr/sbin/policy-rc.d"
	chroot "$R" apt-get update -q
	DEBIAN_FRONTEND=noninteractive chroot "$R" apt-get install -y -q --no-install-recommends \
		linux-image-virtual initramfs-tools kmod nftables suricata suricata-update unbound unbound-anchor \
		dns-root-data kea-dhcp4-server kea-dhcp6-server chrony wireguard-tools prometheus-node-exporter ethtool conntrack \
		tcpdump curl jq python3 iputils-ping bind9-dnsutils logrotate openssh-server unattended-upgrades \
		intel-microcode sudo wpasupplicant iw rfkill wireless-regdb hostapd dnsmasq-base udhcpc netcat-openbsd iperf3 systemd-resolved apparmor
	touch "$R/.ready"
fi
[ -f "$W/key" ] || ssh-keygen -q -t ed25519 -N '' -f "$W/key"
cp "$R"/boot/vmlinuz-* "$W/vmlinuz"
T=$W/run-$(date +%s); mkdir "$T"
cp -a "$R" "$T/router"; cp -a "$R" "$T/world"
for m in router world; do
	install -D -m 0600 "$W/key.pub" "$T/$m/root/.ssh/authorized_keys"
	: >"$T/$m/etc/machine-id"
	echo '/dev/vda / ext4 defaults 0 1' >"$T/$m/etc/fstab"
done
# Router: the real installer, run inside the image.
mkdir -p "$T/router/opt/fwall"; cp -r "$REPO"/{rootfs,render.py,install.sh,config.env.example} "$T/router/opt/fwall/"
cp "$REPO/tests/vm/config.env" "$T/router/opt/fwall/config.env"
[ -n "${VECTOR_DEB:-}" ] && { cp "$VECTOR_DEB" "$T/router/opt/v.deb"; chroot "$T/router" dpkg -i /opt/v.deb; }
for d in proc sys dev; do mount --bind /$d "$T/router/$d"; done
trap 'for d in proc sys dev; do umount "$T/router/$d"; done' EXIT
SYSTEMD_OFFLINE=1 SKIP_HW_CHECK=1 chroot "$T/router" /opt/fwall/install.sh install
for d in proc sys dev; do umount "$T/router/$d"; done; trap - EXIT
cp "$T"/router/boot/initrd.img-* "$W/initrd"
install -m 0755 "$REPO/tests/vm/world.sh" "$T/world/world.sh"
for m in router world; do
	: >"$W/$m.img"; truncate -s 16G "$W/$m.img"; mkfs.ext4 -q -F -d "$T/$m" "$W/$m.img"
done
echo "images ready in $W (scratch tree: $T)"
