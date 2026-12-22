#!/bin/bash
# Boot both VMs and leave them running.  tests/vm/run.sh WORKDIR [start|stop]
set -euo pipefail
W=$(readlink -f "$1")
stop_vms() { for m in router world; do
	[ -s "$W/$m.pid" ] && kill "$(cat "$W/$m.pid")" 2>/dev/null; : >"$W/$m.pid"; done; }
stop_vms || true
[ "${2:-start}" = stop ] && exit
sleep 1
acc=tcg,thread=multi; cpu=max; [ -w /dev/kvm ] && { acc=kvm; cpu=host; }
vm() { # name mem cmdline nics...
	local n=$1 mem=$2 extra=$3; shift 3
	qemu-system-x86_64 -name "$n" -machine q35 -accel $acc -cpu $cpu -smp 2 -m "$mem" -display none -daemonize \
		-pidfile "$W/$n.pid" -serial "file:$W/$n.log" -kernel "$W/vmlinuz" -initrd "$W/initrd" \
		-append "root=/dev/vda rw console=ttyS0 $extra" \
		-drive "file=$W/$n.img,if=virtio,format=raw,cache=unsafe" "$@"
}
vm world 1200 "init=/world.sh net.ifnames=0" \
	-netdev socket,id=w,listen=127.0.0.1:4001 -device virtio-net-pci,netdev=w,mac=52:54:00:00:01:01 \
	-netdev socket,id=l,listen=127.0.0.1:4002 -device virtio-net-pci,netdev=l,mac=52:54:00:00:01:02 \
	-netdev user,id=c,hostfwd=tcp:127.0.0.1:2202-:22 -device virtio-net-pci,netdev=c,mac=52:54:00:00:01:03
# e1000e, so that offloads and permanent MAC addresses behave like an Intel NIC.
# The third NIC is the emergency port: the test harness logs in through mgmt0.
vm router 3500 "" \
	-netdev socket,id=w,connect=127.0.0.1:4001 -device e1000e,netdev=w,mac=52:54:00:00:00:01 \
	-netdev socket,id=l,connect=127.0.0.1:4002 -device e1000e,netdev=l,mac=52:54:00:00:00:02 \
	-netdev user,id=c,net=192.168.254.0/24,host=192.168.254.2,hostfwd=tcp:127.0.0.1:2201-192.168.254.1:22 \
	-device e1000e,netdev=c,mac=52:54:00:00:00:03
echo "booting ($acc); logs: $W/router.log $W/world.log"
