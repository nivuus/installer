"""Step 6: base configuration inside the chroot.

Locale, timezone, hostname/hosts, apt sources, the primary user account
(password + sudo + SSH key), sshd hardening from the wizard answers, and the
memory guard every host gets whatever the wizard selected.
"""
from __future__ import annotations

import os

from common import regional
from common.debian import DEFAULT_SUITE

from .util import StepError, chroot_run, chroot_stream, write_file

# Core packages installed via apt in the chroot (NOT via debootstrap --include),
# so their dbus/logind/polkit dependency chains configure in the right order.
CORE_PACKAGES = [
    "network-manager", "openssh-server", "sudo", "dbus", "polkitd",
    "ifupdown", "iproute2", "iputils-ping", "earlyoom",
    # The keyboard layout the wizard asked for: keyboard-configuration owns
    # /etc/default/keyboard (and pulls xkb-data, the list it is checked
    # against), console-setup applies it to the text console at boot.
    "keyboard-configuration", "console-setup",
]

# earlyoom options. On 2026-09-27 orphaned test workers took ~28 GB with swap
# already full, and the kernel thrashed its page cache for 45 minutes without
# ever invoking the OOM killer. earlyoom kills the single biggest process
# instead (systemd-oomd kills a whole cgroup, i.e. every SSH session sharing it).
#   -m 10,5  SIGTERM under 10 % available memory, SIGKILL under 5 %
#   -s 100,100  ignore swap for both signals; without ",100" the SIGKILL limit
#               defaults to half, i.e. it would wait for 50 % free swap
# No --prefer: its +300 would pick a small innocent process over the runaway.
# --avoid takes 300 off the infrastructure below. Names are matched against
# /proc/pid/comm, which the kernel truncates to 15 bytes.
EARLYOOM_AVOID = [
    "qemu-system-x86", "virtiofsd", "libvirtd", "virtqemud",
    "dockerd", "containerd", "containerd-shim",
    "sshd", "systemd", "systemd-journal", "systemd-logind", "dbus-daemon",
    "pppd", "NetworkManager", "hostapd", "dnsmasq", "mosquitto", "firewalld",
]
EARLYOOM_ARGS = ("-r 3600 -m 10,5 -s 100,100 "
                 f"--avoid '^({'|'.join(EARLYOOM_AVOID)})$'")


def configure_base(config: dict, target: str, emit) -> None:
    _apt_sources(config, target)
    _install_core_packages(target, emit)
    _locale_and_time(config, target, emit)
    _hostname(config, target)
    _user(config, target, emit)
    _sshd(config, target, emit)
    _memory_guard(target, emit)


def _install_core_packages(target: str, emit) -> None:
    emit.info("base", 61, "Installing core packages (NetworkManager, SSH, dbus)…")
    chroot_run(target, ["apt-get", "update"])
    code = chroot_stream(
        target,
        ["apt-get", "install", "-y", "--no-install-recommends", *CORE_PACKAGES],
        on_line=lambda line: emit.info("base", 61, line[:120]),
    )
    if code != 0:
        raise StepError("failed to install core packages in the chroot")


def _apt_sources(config: dict, target: str) -> None:
    suite = config.get("suite", DEFAULT_SUITE)
    mirror = config.get("mirror", "http://deb.debian.org/debian")
    sources = "\n".join([
        f"deb {mirror} {suite} main contrib non-free non-free-firmware",
        f"deb {mirror} {suite}-updates main contrib non-free non-free-firmware",
        f"deb http://security.debian.org/debian-security {suite}-security "
        "main contrib non-free non-free-firmware",
    ]) + "\n"
    write_file(os.path.join(target, "etc/apt/sources.list"), sources)


def _locale_and_time(config: dict, target: str, emit) -> None:
    """Locale, keyboard and time zone, each checked against the target.

    The values come from the wizard, which offers what the live medium
    ships; the target's own lists are the authority, so a value it cannot
    apply stops the install here instead of booting a host with no locale,
    a QWERTY console for an AZERTY owner, or a dangling /etc/localtime.
    """
    locale = config.get("locale", "en_US.UTF-8")
    timezone = config.get("timezone", "Etc/UTC")
    keyboard = config.get("keyboard") or {}
    layout = keyboard.get("layout", "us")
    variant = keyboard.get("variant", "")
    emit.info("base", 62, f"Configuring locale {locale}, keyboard {layout}"
              f"{'/' + variant if variant else ''} and timezone {timezone}…")

    supported = regional.locales_of(target)
    if supported is None:
        raise StepError(f"the target has no /{regional.SUPPORTED} (package locales)")
    if locale not in supported:
        raise StepError(f"locale {locale!r} is not a UTF-8 locale this Debian supports")
    write_file(os.path.join(target, "etc/locale.gen"), f"{locale} {supported[locale]}\n")
    write_file(os.path.join(target, "etc/default/locale"), f"LANG={locale}\n")
    chroot_run(target, ["locale-gen"])

    _keyboard(target, layout, variant)

    if not regional.timezone_exists(target, timezone):
        raise StepError(f"time zone {timezone!r} is not in the target's /{regional.ZONEINFO}")
    localtime = os.path.join(target, "etc/localtime")
    if os.path.lexists(localtime):
        os.remove(localtime)
    os.symlink(f"/usr/share/zoneinfo/{timezone}", localtime)
    write_file(os.path.join(target, "etc/timezone"), f"{timezone}\n")


def _keyboard(target: str, layout: str, variant: str) -> None:
    """/etc/default/keyboard, read by console-setup and systemd-localed."""
    layouts = regional.layouts_of(target)
    if layouts is None:
        raise StepError(f"the target has no /{regional.XKB_BASE_LST} (package xkb-data)")
    if layout not in layouts:
        raise StepError(f"keyboard layout {layout!r} is not an XKB layout")
    if variant and variant not in layouts[layout]["variants"]:
        raise StepError(f"keyboard variant {variant!r} does not belong to layout {layout!r}")
    write_file(os.path.join(target, "etc/default/keyboard"),
               "# Managed by the Nivuus installer (keyboard(5))\n"
               'XKBMODEL="pc105"\n'
               f'XKBLAYOUT="{layout}"\n'
               f'XKBVARIANT="{variant}"\n'
               'XKBOPTIONS=""\n'
               'BACKSPACE="guess"\n')


def _hostname(config: dict, target: str) -> None:
    hostname = config.get("hostname", "nivuus")
    domain = config.get("domain", "").strip()
    fqdn = f"{hostname}.{domain}" if domain else hostname
    write_file(os.path.join(target, "etc/hostname"), f"{hostname}\n")
    hosts = (
        "127.0.0.1\tlocalhost\n"
        f"127.0.1.1\t{fqdn} {hostname}\n"
        "::1\tlocalhost ip6-localhost ip6-loopback\n"
        "ff02::1\tip6-allnodes\nff02::2\tip6-allrouters\n"
    )
    write_file(os.path.join(target, "etc/hosts"), hosts)


def _refuse_line_breaks(value: str, field: str) -> None:
    """chpasswd reads one `user:password` per line: a CR, LF or NUL in the
    value would end the line early and could name a second account."""
    if any(c in value for c in "\r\n\x00"):
        raise StepError(f"config.user.{field} contains a line break or NUL, "
                        "which chpasswd cannot take")


def _user(config: dict, target: str, emit) -> None:
    user = config.get("user", {})
    username = user.get("username")
    if not username:
        raise StepError("config.user.username is required")
    emit.info("base", 66, f"Creating user account '{username}'…")

    chroot_run(target, ["useradd", "-m", "-s", "/bin/bash",
                        "-G", "sudo", username], check=False)

    # Both forms go to chpasswd on stdin, never on argv: argv is
    # world-readable in /proc while the command runs, and a failing command's
    # argv is copied into the StepError that the portal streams to
    # /ws/progress unauthenticated. A pre-computed hash is passed as such; a
    # clear password is hashed by the TARGET (chpasswd through PAM, with the
    # method its pam_unix line names - yescrypt on Debian), so the engine
    # needs no hashing module (crypt left the stdlib in Python 3.13).
    pw_hash = user.get("password_hash")
    password = user.get("password")
    if pw_hash:
        _refuse_line_breaks(pw_hash, "password_hash")
        chroot_run(target, ["chpasswd", "--encrypted"],
                   input_text=f"{username}:{pw_hash}\n")
    elif password:
        _refuse_line_breaks(password, "password")
        chroot_run(target, ["chpasswd"], input_text=f"{username}:{password}\n")
    # Lock root login by default (sudo via the user instead).
    chroot_run(target, ["passwd", "-l", "root"], check=False)

    ssh_key = (user.get("ssh_key") or "").strip()
    if ssh_key:
        ssh_dir = os.path.join(target, "home", username, ".ssh")
        os.makedirs(ssh_dir, exist_ok=True)
        write_file(os.path.join(ssh_dir, "authorized_keys"), ssh_key + "\n",
                   mode=0o600)
        # chown to the user's uid:gid (resolved inside the chroot).
        chroot_run(target, ["chown", "-R", f"{username}:{username}",
                            f"/home/{username}/.ssh"], check=False)
        os.chmod(ssh_dir, 0o700)


def _sshd(config: dict, target: str, emit) -> None:
    user = config.get("user", {})
    port = int(user.get("ssh_port", 22))
    # A provided key turns password authentication off, whatever the wizard
    # box says: the key is the way in, and a password left enabled next to it
    # is only something to brute-force. Without a key, the box decides.
    has_key = bool((user.get("ssh_key") or "").strip())
    password_auth = bool(user.get("password_auth", True)) and not has_key
    emit.info("base", 68, f"Configuring SSH (port {port})…")

    conf = (
        "# Managed by the Nivuus installer\n"
        f"Port {port}\n"
        "PermitRootLogin no\n"
        f"PasswordAuthentication {'yes' if password_auth else 'no'}\n"
        "PubkeyAuthentication yes\n"
        "X11Forwarding no\n"
    )
    write_file(os.path.join(target, "etc/ssh/sshd_config.d/10-nivuus.conf"), conf)
    # Fatal on failure: a host installed without a running sshd or network
    # has no screen to be reached from.
    chroot_run(target, ["systemctl", "enable", "ssh"])
    chroot_run(target, ["systemctl", "enable", "NetworkManager"])


def _memory_guard(target: str, emit) -> None:
    emit.info("base", 69, "Configuring the memory guard (earlyoom)…")
    write_file(os.path.join(target, "etc/default/earlyoom"),
               "# Managed by the Nivuus installer (see chroot_base.py)\n"
               f'EARLYOOM_ARGS="{EARLYOOM_ARGS}"\n')
    chroot_run(target, ["systemctl", "enable", "earlyoom"])
