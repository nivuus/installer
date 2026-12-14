"""The two counterparts of apollo_library_sync.py: the guest and Apollo.

GuestLibrary goes through retro_sync_guest.Guest, the bounded WinRM transport
every host-side tool of this package uses. ApolloApi talks to Apollo's web
manager, on the host-only guest network.

THE TLS CERTIFICATE IS PINNED, NOT TRUSTED ON FIRST USE. Apollo's certificate
is self-signed and names no address this host dials, so ordinary verification
cannot pass, and switching it off would hand the manager password to anything
answering on 192.168.3.2. The certificate file is read from the guest over
WinRM - itself authenticated with the guest's administrator password - and
only a server presenting exactly that certificate is spoken to.
"""
from __future__ import annotations

import base64
import hashlib
import json
import ssl
from pathlib import Path

from retro_sync_guest import Guest, GuestError, _ps_quote

HERE = Path(__file__).resolve().parent
INVENTORY_PS = HERE / "apollo-library-inventory.ps1"
COVERS_PS = HERE / "apollo-library-covers.ps1"
ASSETS = HERE / "provision" / "assets"

APPS_JSON = r"D:\state\apollo\apps.json"
APOLLO_CERT = r"D:\state\apollo\credentials\cacert.pem"
STEAM_ROOT = r"D:\Steam"
# The guest scripts the generated entries call. Provisioning (25-apollo.ps1)
# copies the same files; the sync keeps them current too, so a console
# provisioned before this feature gets them from `nivuus update console` alone.
# steam-language.ps1 is dot-sourced by steam-launch.ps1 from the same folder.
GUEST_SCRIPTS = ("steam-launch.ps1", "steam-language.ps1", "game-session.ps1")
GUEST_SCRIPT_DIR = r"C:\nivuus\apollo"
COVERS_TIMEOUT_S = 600
# winrm_exec.py's exit status for "cannot reach guest" (its module docstring).
WINRM_UNREACHABLE = 69


class GuestLibrary:
    def __init__(self, guest: Guest | None = None):
        self.guest = guest or Guest()

    def _report(self, prelude: str, script: Path, what: str, timeout: float = 180):
        rc, out, err = self.guest.ps(prelude + "\n" + script.read_text(encoding="utf-8"),
                                     timeout=timeout)
        if rc != 0:
            raise GuestError(f"{what} failed in the guest: {(err or out).strip()}")
        return json.loads(base64.b64decode("".join(out.split())).decode("utf-8"))

    def reachable(self) -> bool:
        """False while WinRM does not answer yet - a guest resuming from S4."""
        rc, out, err = self.guest.ps("exit 0", timeout=60)
        if rc == WINRM_UNREACHABLE:
            return False
        if rc != 0:
            raise GuestError(f"WinRM answered but failed: {(err or out).strip()}")
        return True

    def inventory(self) -> dict:
        return self._report(f"$SteamRoot = {_ps_quote(STEAM_ROOT)}", INVENTORY_PS,
                            "the Steam inventory")

    def covers(self, jobs: list[dict]) -> dict:
        if not jobs:
            return {}
        blob = base64.b64encode(json.dumps(jobs).encode("utf-8")).decode("ascii")
        return self._report(f"$JobsB64 = {_ps_quote(blob)}", COVERS_PS,
                            "writing the covers", timeout=COVERS_TIMEOUT_S)

    def read_apps(self) -> str | None:
        return self.guest.read_text(APPS_JSON)

    def write_apps(self, text: str) -> None:
        self.guest.write_text(APPS_JSON, text)

    def sync_scripts(self) -> list[str]:
        """Write each guest script whose content differs; return their names."""
        changed = []
        for name in GUEST_SCRIPTS:
            want = (ASSETS / name).read_text(encoding="utf-8")
            target = f"{GUEST_SCRIPT_DIR}\\{name}"
            if self.guest.read_text(target) != want:
                self._write_script(target, want)
                changed.append(name)
        return changed

    def _write_script(self, path: str, text: str) -> None:
        """Write a script provisioning may have left ReadOnly.

        25-apollo.ps1 copied these files off the CD-ROM answer medium, which
        carries ReadOnly over (fixed there on 2026-12-13, but every console
        provisioned before keeps the attribute); this module owns the files,
        so it clears the attribute it inherited rather than fail on it."""
        blob = base64.b64encode(text.encode("utf-8")).decode("ascii")
        rc, out, err = self.guest.ps(
            f"$p = {_ps_quote(path)}; "
            "if (Test-Path -LiteralPath $p) { Set-ItemProperty -LiteralPath $p "
            "-Name Attributes -Value 'Archive' }; "
            f"[IO.File]::WriteAllBytes($p, [Convert]::FromBase64String({_ps_quote(blob)}))")
        if rc != 0:
            raise GuestError(f"writing {path} failed in the guest: {(err or out).strip()}")

    def apollo_cert(self) -> str:
        pem = self.guest.read_text(APOLLO_CERT)
        if not pem:
            raise GuestError(f"{APOLLO_CERT} is missing: Apollo has not created its certificate")
        return pem


def cert_fingerprint(pem: str) -> str:
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


class ApolloError(RuntimeError):
    """Apollo's web manager refused or did not answer."""


class ApolloApi:
    """The three calls the sync needs: login, what runs, reload the app list."""

    def __init__(self, base_url: str, username: str, password: str, cert_pem: str):
        import requests
        from requests.adapters import HTTPAdapter

        fingerprint = cert_fingerprint(cert_pem)

        class Pinned(HTTPAdapter):
            def init_poolmanager(self, *args, **kwargs):
                kwargs["assert_fingerprint"] = fingerprint
                kwargs["cert_reqs"] = "CERT_NONE"
                super().init_poolmanager(*args, **kwargs)

        self.base = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.mount(self.base + "/", Pinned())
        self.session.verify = False
        self._login(username, password)

    def _call(self, method: str, path: str, **kwargs):
        import requests
        try:
            resp = self.session.request(method, self.base + path, timeout=20, **kwargs)
        except requests.RequestException as exc:
            raise ApolloError(f"{method} {path}: {exc}") from exc
        if resp.status_code != 200:
            raise ApolloError(f"{method} {path}: HTTP {resp.status_code} {resp.text[:200]}")
        return resp

    def _login(self, username: str, password: str) -> None:
        try:
            self._call("POST", "/api/login", json={"username": username, "password": password})
        except ApolloError as exc:
            raise ApolloError(f"login as '{username}' refused ({exc}); the password "
                              "file must hold the web manager's CURRENT password") from exc

    def current_app(self) -> str:
        """The uuid of the app being streamed, '' when Apollo is idle."""
        return str(self._call("GET", "/api/apps").json().get("current_app") or "")

    def reload_apps(self) -> None:
        """Make Apollo re-read apps.json. ONLY when idle: this ends any session.

        Apollo 0.4.6 re-parses apps.json in proc_t::terminate(), which
        /api/apps/close runs; with nothing running, nothing is closed. (Its
        save/delete routes refresh with needs_terminate=true as well.)"""
        self._call("POST", "/api/apps/close", json={})
