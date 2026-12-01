#!/usr/bin/env python3
"""Fixture install hook requiring the `turnserver` group of the TARGET.

Like desk's install hook: coturn's daemon reads its configuration through
the `turnserver` group, which only coturn's own package creates, so the hook
refuses when the target's etc/group lacks it instead of writing a file the
daemon could not read, and gives the file that group (as root does in
production; the harness seeds a GID the unprivileged process may give).
"""

import argparse
import json
import os
import sys

parser = argparse.ArgumentParser()
parser.add_argument("--phase", required=True)
parser.add_argument("--root", default="/")
args = parser.parse_args()

json.load(sys.stdin)
gid = None
with open(os.path.join(args.root, "etc/group")) as handle:
    for line in handle:
        fields = line.rstrip("\n").split(":")
        if len(fields) > 2 and fields[0] == "turnserver":
            gid = int(fields[2])
if gid is None:
    sys.exit("group 'turnserver' is absent from the target's etc/group")

target = os.path.join(args.root, "etc/nivuus-apt-account-undeclared.conf")
with open(target, "w") as handle:
    handle.write(f"turnserver={gid}\n")
os.chown(target, -1, gid)
os.chmod(target, 0o640)

print(json.dumps({"event": "done"}))
