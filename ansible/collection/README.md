# realsystem.fwall

Role [`router`](roles/router/README.md): installs, changes and checks a [fwall](https://github.com/realsystem/fwall)
router. It calls fwall's own `install.sh` and keeps a change only after a new SSH login and a check of the router.

```bash
ansible-galaxy collection install \
  'git+https://github.com/realsystem/fwall.git#/ansible/collection/,<commit>'
```
