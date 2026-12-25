# Tests

`tests/static.sh` lints everything and validates the configs with the real daemons (CI runs it).

The **VM lab** boots the router image, made by the real `install.sh`, and a second VM that plays the
AT&T gateway, the internet and a client in each VLAN:

```bash
sudo tests/vm/build.sh /srv/fwall-lab     # VECTOR_DEB=/path/to.deb installs Vector from a file
sudo tests/vm/run.sh   /srv/fwall-lab
sudo tests/vm/test.sh  /srv/fwall-lab
sudo tests/vm/run.sh   /srv/fwall-lab stop
```

`tests/vm/wifi.sh /srv/fwall-lab` tests WiFi as WAN with simulated radios, through the real `setup`
dialog. It reconfigures the router, so build fresh images before and after.

KVM is used when available. Without it, allow a few minutes for booting.

Not covered: real `ixgbe`/`igc` hardware, throughput, a real AT&T gateway, recursion to the real DNS
root, and the OISF PPA (the lab uses Ubuntu's Suricata 8.0.3).
