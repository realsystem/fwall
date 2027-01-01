#!/usr/bin/env python3
"""The role must offer every key of config.env.example, with the same default, and explain every option."""
import pathlib
import re
import sys

import yaml

root = pathlib.Path(__file__).resolve().parents[2]
role = root / "ansible/collection/roles/router"
example = dict(re.findall(r"^([A-Z0-9_]+)=(.*)$", (root / "config.env.example").read_text(), re.M))
defaults = yaml.safe_load((role / "defaults/main.yml").read_text())
settings = yaml.safe_load((role / "vars/main.yml").read_text())["fwall__settings"]
specs = yaml.safe_load((role / "meta/argument_specs.yml").read_text())["argument_specs"]
options = specs["main"]["options"]
# Not taken from the example on purpose: cards that do not exist, and rights tied to addresses.
OTHER = {"WAN_MAC", "LAN_MAC", "WG_ADMIN_IPS"}
bad = []
if list(settings) != list(example):
    bad.append(f"vars/main.yml and config.env.example differ: {set(settings) ^ set(example) or 'order'}")
for key, value in example.items():
    name = "fwall_" + key.lower()
    if name not in options:
        bad.append(f"{name} has no argument spec")
        continue
    if key in OTHER or options[name].get("required"):
        continue
    d = defaults.get(name)
    text = {True: "yes", False: "no"}[d] if isinstance(d, bool) else ",".join(map(str, d)) if isinstance(d, list) else str(d)
    if text != value:
        bad.append(f"default of {name} is {text}, the example says {value}")
for name, o in options.items():
    if not o.get("required") and o.get("default") != defaults.get(name, "missing"):
        bad.append(f"{name}: argument spec and defaults/main.yml differ")
    if o.get("required") and name in defaults:
        bad.append(f"{name} is required and has a default")
if set(defaults) - set(options):
    bad.append(f"defaults without a spec: {set(defaults) - set(options)}")
if not options["fwall_webhook_url"].get("no_log"):
    bad.append("the webhook must be no_log")
if specs["validate"]["options"] != options:
    bad.append("validate must take the same options as main")
probe = (role / "files/probe.py").read_text()
asked = set(re.findall(r'"([\w.-]+)"', re.search(r"^CORE = .*?^q = ", probe, re.M | re.S)[0])) - {"nftables"}
units = set(yaml.safe_load((role / "vars/main.yml").read_text())["fwall__units"])
if asked != units:
    bad.append(f"probe.py and fwall__units differ: {asked ^ units}")
print("\n".join(bad) or "the role covers every setting")
sys.exit(bool(bad))
