"""Rendering of the Apollo configuration, the guest-side secrets file, and
the retrogaming toggle (config/retro.psd1).

Apollo silently ignores a key it does not know, so a typo here costs a
streaming session with no HDR and no error anywhere. Every key rendered by
this module was read out of the Apollo 0.4.6 binary on 2026-08-22.

The Web-manager credentials are NOT rendered into sunshine.conf: Apollo hashes
them itself through `sunshine.exe --creds`, which is why this module ships them
separately in a PowerShell data file the guest steps read.

ENCODING CONTRACT: render_secrets() produces a string intended for a
PowerShell data file (.psd1). On Windows PowerShell 5.1 (the target guest OS),
Import-PowerShellDataFile reads a file without a UTF-8 BOM as ANSI (system
codepage), which would misdecode non-ASCII bytes. render_secrets() closes that
question at the source instead of pushing it onto the caller: it REFUSES any
secret value that is not pure ASCII. ASCII is byte-identical across UTF-8 and
every ANSI codepage, so the caller may write the result with a plain
`write_text()` - no BOM, no explicit encoding - and it is still read back
correctly. Do not reintroduce a BOM requirement here without first relaxing
the ASCII restriction below; the two are the same trade-off and must move
together.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from jinja2 import Environment, FileSystemLoader

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")

STEAM_DIR = "D:\\Steam"


class ApolloError(ValueError):
    """Raised when the Apollo configuration cannot be rendered safely."""


@dataclass(frozen=True)
class ApolloParams:
    # render_conf() takes no parameters (sunshine.conf carries no path and
    # no secret); render_apps() reads steam_dir. Web-manager credentials and
    # the D:\state\apollo path used to live here too, but nothing read them
    # - render_secrets() takes its own arguments and never touches this
    # object, and the state path is a literal in 25-apollo.ps1. Keep only
    # what a renderer actually reads.
    steam_dir: str = STEAM_DIR


def _env() -> Environment:
    # No autoescape: these are a conf file and a JSON document, not HTML.
    return Environment(loader=FileSystemLoader(TEMPLATES_DIR),
                       keep_trailing_newline=True)


def render_conf() -> str:
    # sunshine.conf carries no path and no secret: the config directory is a
    # junction to D:, so Apollo's own relative defaults already land there.
    return _env().get_template("sunshine.conf.j2").render()


def render_apps(params: ApolloParams, extra_apps=()) -> str:
    """apps.json: the two fixed entries, then `extra_apps` verbatim.

    extra_apps is what apollo_library_sync.py adds (one entry per game, plus
    the owner's own web-UI entries it keeps); the offline build passes none.
    """
    steam_exe = params.steam_dir.rstrip("\\") + "\\steam.exe"
    return _env().get_template("apps.json.j2").render(
        steam_exe=steam_exe.replace("\\", "\\\\"), extra_apps=list(extra_apps))


def render_secrets(admin_password: str, ui_username: str,
                   ui_password: str) -> str:
    """Render the .psd1 the guest steps read instead of taking arguments."""
    values = {"AdminPassword": admin_password,
              "ApolloUser": ui_username,
              "ApolloPassword": ui_password}
    for name, value in values.items():
        if not value:
            raise ApolloError(f"{name} must not be empty")
        # A single quote would close the PowerShell literal early: refuse it
        # rather than escape it, so no guest step can be made to run something
        # a secret smuggled in.
        if "'" in value or "\n" in value or "\r" in value:
            raise ApolloError(
                f"{name} must not contain a quote or a newline"
            )
        # Restrict to ASCII: the .psd1 is read by Windows PowerShell 5.1, which
        # uses the system codepage (not UTF-8) for BOM-less files. Non-ASCII
        # UTF-8 bytes would be misdecoded, silently corrupting the secret.
        if not value.isascii():
            raise ApolloError(
                f"{name} must contain only ASCII characters (Windows PowerShell "
                f"5.1 reads the .psd1 with the system codepage, not UTF-8)"
            )
        # ApolloPassword only: 25-apollo.ps1 passes it as a Start-Process
        # -ArgumentList element to `sunshine.exe --creds`. Windows PowerShell
        # 5.1 joins -ArgumentList array elements with a bare space and does
        # NOT quote an element that contains one, so a space would silently
        # split the password across two argv tokens with no error anywhere.
        # AdminPassword is deliberately exempt: it never reaches a command
        # line (the answer file carries it as XML, Set-ItemProperty writes it
        # directly), so restricting it here would only cost passphrase room.
        if name == "ApolloPassword" and any(c.isspace() or c == '"' for c in value):
            raise ApolloError(
                "ApolloPassword must not contain whitespace or a double quote: "
                "it is passed as a command-line argument to sunshine.exe "
                "--creds, and Windows PowerShell 5.1 does not quote "
                "-ArgumentList elements for you"
            )
    body = "\n".join(f"    {k} = '{v}'" for k, v in values.items())
    return "@{\n" + body + "\n}\n"


def render_retro(enabled: bool) -> str:
    """Render config/retro.psd1: the retrogaming toggle read by the guest.

    Retrogaming (RetroArch, via the `retro` package) is an OPTIONAL feature:
    this is rendered on every build, never only when enabled, precisely so
    the guest steps can tell "the operator did not want retro" apart from
    "this payload predates the retro option and never wrote the file at
    all". A file that says Enabled = $false cannot be confused with either.

    No path rides along here on purpose: Steam's directory is already
    defined twice (STEAM_DIR above, the literal in 30-steam.ps1) and a
    third copy in this file would just be one more place to keep in sync
    for a value nothing reads through retro.psd1 yet.
    """
    flag = "$true" if enabled else "$false"
    return "@{\n" f"    Enabled = {flag}\n" "}\n"


def render_agent(sha256: str | None, desk_version: str | None = None) -> str:
    """Render config/agent.psd1: is a desk agent part of this payload?

    Rendered on every build, like retro.psd1 and for the same reason: an
    absent file cannot be told apart from a payload that predates the toggle.
    `sha256` is None when the desk package is not installed on the build host
    - the guest then installs no agent, and 40-agent.ps1 says why. Otherwise
    it is the digest desk published for agent.exe: 40-agent.ps1 compares the
    file it copied onto C: with it, so the binary that runs is the one its
    owner published, end to end.
    """
    if sha256 is None:
        return "@{\n    Enabled = $false\n}\n"
    version = desk_version or ""
    for name, value in (("Sha256", sha256), ("DeskVersion", version)):
        if not value.isascii() or "'" in value or "\n" in value or "\r" in value:
            raise ApolloError(
                f"{name} must be ASCII without quote or line break to be "
                f"written into agent.psd1, got {value!r}")
    return ("@{\n    Enabled = $true\n"
            f"    Sha256 = '{sha256}'\n"
            f"    DeskVersion = '{version}'\n"
            "}\n")
