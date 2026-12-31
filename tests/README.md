# Tests

`tests/static.sh` lints everything and validates the configs with the real daemons (CI runs it). It includes
`render_test.py` (bad settings are refused) and `configure_test.py` (the `setup` dialog, with scripted answers).

The **VM lab** boots the router image, made by the real `install.sh`, and a second VM that plays the
ISP gateway, the internet and a client in each VLAN:

```bash
sudo tests/vm/build.sh /srv/fwall-lab     # VECTOR_DEB=/path/to.deb installs Vector from a file
sudo tests/vm/run.sh   /srv/fwall-lab
sudo tests/vm/test.sh  /srv/fwall-lab
sudo tests/vm/run.sh   /srv/fwall-lab stop
```

`tests/vm/wifi.sh /srv/fwall-lab` tests WiFi as WAN with simulated radios, through the real `setup`
dialog. It reconfigures the router, so build fresh images before and after.

`tests/vm/mgmt.sh /srv/fwall-lab` does the same for a router without a LAN card whose management port is
plugged into a network with its own DHCP server, and proves that it hands out nothing there.

`sudo ansible/tests/vm.sh /var/tmp/fwall-vm` tests the Ansible role in one VM with real internet access: install, repeat,
change, bad changes, killed runs, taking over an existing router.

KVM is used when available. Without it, allow a few minutes for booting.

Not covered by the lab: real `ixgbe`/`igc` hardware, throughput, a real ISP gateway, recursion to the real
DNS root, the full rule set, and the OISF PPA (the lab uses Ubuntu's Suricata 8.0.3). The README has a
table of what has been tried on real hardware. Also not covered: going from the WiFi test back to cables.
