#!/usr/bin/env python3
"""Fixture install hook that resolves groups from the TARGET's etc/group.

Like media-manager's install hook, it refuses to guess: a root without an
etc/group, or one lacking `video` or `render`, fails the install. Only a
scratch root that looks like a real Debian target lets it through.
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
gids = {}
with open(os.path.join(args.root, "etc/group")) as handle:
    for line in handle:
        fields = line.rstrip("\n").split(":")
        if len(fields) > 2:
            gids[fields[0]] = int(fields[2])
for name in ("video", "render"):
    if name not in gids:
        sys.exit(f"group {name!r} not found in the target's etc/group")

target = os.path.join(args.root, "etc/nivuus-group-reader.conf")
with open(target, "w") as handle:
    handle.write(f"video={gids['video']}\nrender={gids['render']}\n")

print(json.dumps({"event": "done"}))
