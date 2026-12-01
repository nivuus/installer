"""The account databases every real install target already has.

An install hook never runs on an empty directory: the install engine runs it
on the root `debootstrap` has just built (install-engine/steps/debootstrap.py,
trixie, `--include=systemd-sysv,locales,ca-certificates,apt-utils`), and the
updater replays it on `/`. Both carry etc/group and etc/passwd. A hook may
therefore resolve a group from the target - media-manager does, for the GIDs
that reach /dev/dri - and must not have to guess one because the idempotence
harness handed it an empty scratch root.

The content below is etc/group and etc/passwd exactly as that debootstrap
left them, measured on 2026-11-30 (Debian trixie, base-passwd 3.6.7,
systemd/udev 257.13-1~deb13u1). Where each entry comes from:

* Every entry down to `nogroup` / `nobody` is base-passwd's fixed
  /usr/share/base-passwd/group.master and passwd.master, copied verbatim
  by its preinst - `video` is 44 on every Debian.
* The entries after them are dynamic, allocated while packages configure,
  mostly by systemd-sysusers: `render` and `kvm` come from
  /usr/lib/sysusers.d/debian-udev.conf (`g render -`, `g kvm -`), the
  other systemd groups from systemd's own sysusers.d files, and the rest
  (`crontab`, `netdev`, `dhcpcd`) from other packages debootstrap pulls in.
  These IDs depend on configure order, so `render` is 992 here and has
  been 104, 105, 106 and 993 elsewhere: that is precisely why a hook must
  read it from the target instead of assuming it.

Deliberately absent: the operator account (uid 1000) the install engine
creates later with the name the wizard asked for, and etc/shadow/gshadow,
which no hook reads. Add them here, with their measured source, the day a
hook needs them.

The packages a manifest declares under `apt:` add accounts of their own, and
the engine installs them BEFORE any install hook runs (install-engine/steps/
packages.py::_install_declared_apt; the updater does the same,
packages/requirements.py). A hook may therefore require such an account -
desk refuses to write coturn's configuration unless coturn's `turnserver`
group exists, rather than leave a file coturn's daemon cannot read.
APT_ACCOUNTS holds, per Debian package, the lines its maintainer scripts
append, measured by installing it on a trixie root seeded with exactly the
databases above. A declared package missing from the table adds nothing:
measure it and add it here the day a hook needs one of its accounts.
"""

from __future__ import annotations

import os

GROUP = """\
root:x:0:
daemon:x:1:
bin:x:2:
sys:x:3:
adm:x:4:
tty:x:5:
disk:x:6:
lp:x:7:
mail:x:8:
news:x:9:
uucp:x:10:
man:x:12:
proxy:x:13:
kmem:x:15:
dialout:x:20:
fax:x:21:
voice:x:22:
cdrom:x:24:
floppy:x:25:
tape:x:26:
sudo:x:27:
audio:x:29:
dip:x:30:
www-data:x:33:
backup:x:34:
operator:x:37:
list:x:38:
irc:x:39:
src:x:40:
shadow:x:42:
utmp:x:43:
video:x:44:
sasl:x:45:
plugdev:x:46:
staff:x:50:
games:x:60:
users:x:100:
nogroup:x:65534:
systemd-journal:x:999:
systemd-network:x:998:
crontab:x:997:
input:x:996:
sgx:x:995:
clock:x:994:
kvm:x:993:
render:x:992:
netdev:x:101:
"""

# etc/passwd. Named USERS, not after the file: it holds account names and
# the "x" placeholder only - no secret lives in etc/passwd on Debian.
USERS = """\
root:x:0:0:root:/root:/bin/bash
daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin
bin:x:2:2:bin:/bin:/usr/sbin/nologin
sys:x:3:3:sys:/dev:/usr/sbin/nologin
sync:x:4:65534:sync:/bin:/bin/sync
games:x:5:60:games:/usr/games:/usr/sbin/nologin
man:x:6:12:man:/var/cache/man:/usr/sbin/nologin
lp:x:7:7:lp:/var/spool/lpd:/usr/sbin/nologin
mail:x:8:8:mail:/var/mail:/usr/sbin/nologin
news:x:9:9:news:/var/spool/news:/usr/sbin/nologin
uucp:x:10:10:uucp:/var/spool/uucp:/usr/sbin/nologin
proxy:x:13:13:proxy:/bin:/usr/sbin/nologin
www-data:x:33:33:www-data:/var/www:/usr/sbin/nologin
backup:x:34:34:backup:/var/backups:/usr/sbin/nologin
list:x:38:38:Mailing List Manager:/var/list:/usr/sbin/nologin
irc:x:39:39:ircd:/run/ircd:/usr/sbin/nologin
_apt:x:42:65534::/nonexistent:/usr/sbin/nologin
nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin
systemd-network:x:998:998:systemd Network Management:/:/usr/sbin/nologin
dhcpcd:x:100:65534:DHCP Client Daemon:/usr/lib/dhcpcd:/bin/false
"""

FILES = {"etc/group": GROUP, "etc/passwd": USERS}

# Lines appended per declared apt package. coturn 4.6.1-2: its postinst runs
# `addgroup --system turnserver` then `adduser --system --ingroup turnserver
# turnserver`; installed on a debian:trixie container whose etc/group and
# etc/passwd were replaced by GROUP and USERS (2026-12-01, adduser 3.152,
# passwd 1:4.17.4-2), it took GID 102 and UID 101 - the first free system
# IDs, 100 and 101 being taken in GROUP by `users` and `netdev`.
APT_ACCOUNTS = {
    "coturn": {
        "etc/group": "turnserver:x:102:\n",
        "etc/passwd": "turnserver:x:101:102:turnserver daemon:/:/bin/false\n",
    },
}


def apt_accounts(apt, group_gid=None) -> dict:
    """{rel path: lines to append} for the declared packages `apt`.

    `group_gid`, when given, replaces the measured GID of every group these
    packages create (and the primary-group field of their users): see
    seed_target_base for why an unprivileged harness needs it.
    """
    added = {rel: "" for rel in FILES}
    for package in sorted(set(apt)):
        for rel in FILES:
            added[rel] += APT_ACCOUNTS.get(package, {}).get(rel, "")
    if group_gid is None:
        return added
    measured = {line.split(":")[2] for line in added["etc/group"].splitlines()}
    group_lines = []
    for line in added["etc/group"].splitlines():
        fields = line.split(":")
        fields[2] = str(group_gid)
        group_lines.append(":".join(fields) + "\n")
    user_lines = []
    for line in added["etc/passwd"].splitlines():
        fields = line.split(":")
        if fields[3] in measured:
            fields[3] = str(group_gid)
        user_lines.append(":".join(fields) + "\n")
    return {"etc/group": "".join(group_lines), "etc/passwd": "".join(user_lines)}


def seed_target_base(root: str, apt=(), group_gid=None) -> None:
    """Write the account databases under `root`, mode 0644 like Debian's.

    `apt`: the packages the manifests being installed declare. The accounts
    APT_ACCOUNTS knows for them are appended, in sorted package order, as
    the engine's apt installation would have left them before any hook.

    `group_gid`: a hook may give a file one of those groups (desk hands
    turnserver.conf to `turnserver`), which only root can do with a group it
    is not a member of. Real hooks run as root; the harness runs
    unprivileged on CI, so it passes its own GID here and the group is
    resolved by NAME exactly as on a target, with an ID the process may
    actually give. The base groups above keep their measured IDs.

    Never chowned: the harness runs unprivileged on CI, and ownership is not
    what a hook reads from these files.
    """
    added = apt_accounts(apt, group_gid)
    for rel, text in FILES.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text + added[rel])
        os.chmod(path, 0o644)
