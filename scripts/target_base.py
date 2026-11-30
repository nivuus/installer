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


def seed_target_base(root: str) -> None:
    """Write the base account databases under `root`, mode 0644 like Debian's.

    Never chowned: the harness runs unprivileged on CI, and ownership is not
    what a hook reads from these files.
    """
    for rel, text in FILES.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        os.chmod(path, 0o644)
