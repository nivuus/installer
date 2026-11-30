"""Enroll Microsoft's current Secure Boot keys into a fresh edk2 varstore.

Why. Debian's OVMF_VARS_4M.ms.fd (ovmf 2025.02-8+deb13u1) enrolls only the
2011 generation: KEK "Microsoft Corporation KEK CA 2011", db "Microsoft
Windows Production PCA 2011" + "Microsoft Corporation UEFI CA 2011". Those
CAs expire in 2026 and Microsoft moved to the 2023 generation. Windows
Update had added the 2023 db certificates to the production varstore
(measured on its backup: db = the two 2011 CAs + "Windows UEFI CA 2023",
"Microsoft UEFI CA 2023", "Microsoft Option ROM UEFI CA 2023"; KEK still
2011 only, because a KEK update must be signed by the PK, and the PK here
is Debian's) and then switched the boot manager on the ESP to its
2023-signed build. A REBUILD keeps that ESP. Measured 2026-11-30 on the C7
rebuild: a fresh varstore copied from the Debian template refused both
\\EFI\\Microsoft\\Boot\\bootmgfw.efi and \\EFI\\Boot\\bootx64.efi, silently,
and the console could not boot its own disk after Setup's first reboot.

What. The 2011 keys of the template stay (the LTSC 2024 medium's boot
manager is signed by Windows Production PCA 2011). Added next to them:
  KEK  Microsoft Corporation KEK 2K CA 2023 - signs Microsoft's db/dbx
       updates from now on, so Windows can keep this varstore current;
  db   Windows UEFI CA 2023 - Windows boot managers;
       Microsoft UEFI CA 2023 - third-party loaders and drivers;
       Microsoft Option ROM UEFI CA 2023 - third-party option ROMs (the
       passed-through GPU's among them), what Windows itself enrolled;
  dbx  Microsoft's current x64 revocation list, replacing the template's
       single placeholder hash. Its 291 hashes are exactly the ones Windows
       Update had applied to the production varstore (the only difference
       is that placeholder), and none of them matches an EFI image of the
       LTSC 2024 medium (bootx64.efi, bootmgr.efi, cdboot*.efi, the
       noprompt El Torito image's loader, boot.wim's bootmgfw/winload).

Source. github.com/microsoft/secureboot_objects at commit
3d762aecbaecd12402efd21ba89c8c7bd40da4bd (2026-11-04):
PreSignedObjects/KEK/Certificates/*.der, PreSignedObjects/DB/Certificates/
*.der and PostSignedObjects/SignedByKEK2023/dbx_x64.efiauth2, vendored under
guest/secureboot/ next to that repository's License.txt (BSD-2-Clause-Patent)
and pinned below by sha256. A certificate's sha256 is also
its fingerprint, so the same pin checks the file and, afterwards, the
written varstore. The three 2023 certificates python3-virt-firmware 24.11
bundles are byte-identical to Microsoft's; they are not used because that
version has no Option ROM CA, its only shortcut that adds a KEK replaces the
PK too, and 26.x renamed them.

How. Only python3-virt-firmware's own primitives, present unchanged in
Debian's 24.11-2 (trixie) and in 26.10 (the suite passes on both): VarList.add_cert() is what `virt-fw-vars --add-kek/--add-db` runs,
and EfiVar(authdata=...) is what `virt-fw-vars --set-dbx` runs. Offline
edits of a varstore that no firmware is running are not authenticated
writes; that is how virt-fw-vars enrolls keys too.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "secureboot"
# guids.MicrosoftVendor: the owner Microsoft's own updates write.
MICROSOFT_OWNER = "77fa9abd-0359-4d32-bd60-28f4e78f784b"
X509 = "a5c059a1-94e4-4aa7-87b5-ab155c2bf072"   # guids.EfiCertX509

# (variable, file under guest/secureboot/, sha256 = certificate fingerprint)
ADDED_CERTS = (
    ("KEK", "microsoft_corporation_kek_2k_ca_2023.der",
     "3cd3f0309edae228767a976dd40d9f4affc4fbd5218f2e8cc3c9dd97e8ac6f9d"),
    ("db", "windows_uefi_ca_2023.der",
     "076f1fea90ac29155ebf77c17682f75f1fdd1be196da302dc8461e350a9ae330"),
    ("db", "microsoft_uefi_ca_2023.der",
     "f6124e34125bee3fe6d79a574eaa7b91c0e7bd9d929c1a321178efd611dad901"),
    ("db", "microsoft_option_rom_uefi_ca_2023.der",
     "e5be3e64c6e66a281457ecdece0d6d0787577aad2a3a0144262c10c14ba8d8f1"),
)
DBX_UPDATE = ("dbx_x64.efiauth2",
              "524c796ade42db0048b656f6cf3863832174ae7f58cad6986d1ccae1e3d3ecd1")
DBX_HASHES = 291

# What the template must already carry, by fingerprint: a Debian ovmf that
# stopped enrolling them would otherwise go unnoticed until a boot failed.
TEMPLATE_CERTS = (
    ("KEK", "Microsoft Corporation KEK CA 2011",
     "a1117f516a32cefcba3f2d1ace10a87972fd6bbe8fe0d0b996e09e65d802a503"),
    ("db", "Microsoft Windows Production PCA 2011",
     "e8e95f0733a55e8bad7be0a1413ee23c51fcea64b3c8fa6a786935fddcc71961"),
    ("db", "Microsoft Corporation UEFI CA 2011",
     "48e99b991f57fc52f76149599bff0a58c47154229b9f8d603ac40d3500248507"),
)


class SecureBootKeysError(RuntimeError):
    """A vendored object or the resulting varstore is not what is pinned."""


def _pinned(name: str, sha256: str, assets: Path) -> Path:
    path = assets / name
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise SecureBootKeysError(
            f"cannot read {path}: {exc.strerror or exc}") from None
    if digest != sha256:
        raise SecureBootKeysError(
            f"{path} has sha256 {digest}, pinned {sha256}")
    return path


def x509_fingerprints(varlist, name: str) -> set[str]:
    """sha256 of every X.509 certificate in the signature database `name`."""
    var = varlist.get(name)
    if var is None or var.sigdb is None:
        return set()
    return {hashlib.sha256(bytes(sig["data"])).hexdigest()
            for siglist in var.sigdb if str(siglist.guid) == X509
            for sig in siglist}


def sha256_hashes(varlist, name: str) -> set[bytes]:
    var = varlist.get(name)
    if var is None or var.sigdb is None:
        return set()
    return {bytes(sig["data"]) for siglist in var.sigdb
            if str(siglist.guid) != X509 for sig in siglist}


def enroll_current_keys(varlist, assets: Path = ASSETS) -> None:
    """Add the 2023 KEK/db certificates and the current dbx to `varlist`,
    then prove the result: every pinned certificate, the template's 2011
    ones included, is in place, and dbx carries the update's hashes."""
    from virt.firmware.efi import efivar, ucs16  # noqa: PLC0415

    missing = [what for var, what, fp in TEMPLATE_CERTS
               if fp not in x509_fingerprints(varlist, var)]
    if missing:
        raise SecureBootKeysError(
            "the varstore template lacks " + ", ".join(missing))
    for var, name, sha256 in ADDED_CERTS:
        varlist.add_cert(var, MICROSOFT_OWNER,
                         str(_pinned(name, sha256, assets)))
    dbx = _pinned(*DBX_UPDATE, assets).read_bytes()
    varlist["dbx"] = efivar.EfiVar(ucs16.from_string("dbx"), authdata=dbx)

    for var, name, sha256 in ADDED_CERTS:
        if sha256 not in x509_fingerprints(varlist, var):
            raise SecureBootKeysError(f"{name} did not reach {var}")
    if len(sha256_hashes(varlist, "dbx")) != DBX_HASHES:
        raise SecureBootKeysError(
            f"dbx holds {len(sha256_hashes(varlist, 'dbx'))} hashes after "
            f"the update, expected {DBX_HASHES}")
