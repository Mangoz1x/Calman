"""MacID credentials, from the computer's own password store only (never files
or arguments): the macOS Keychain on a Mac, Windows Credential Manager on Windows.

Two items, saved by setup (setup.command / setup.bat):
  mcmaster-macid   account = your McMaster email, secret = the password
  mcmaster-totp    account = your McMaster email, secret = the authenticator
                   secret (the "Secret key" under "Can't scan image?")

  python creds.py code      # a 6-digit code, to confirm the method with Microsoft

Remove on a Mac:   security delete-generic-password -s mcmaster-totp   (and -s mcmaster-macid)
Remove on Windows: cmdkey /delete:mcmaster-totp                        (and /delete:mcmaster-macid)
"""
import base64
import hashlib
import hmac
import re
import struct
import subprocess
import sys
import time

WINDOWS = sys.platform == "win32"
STORE = "Windows Credential Manager" if WINDOWS else "macOS Keychain"
KEY_PASSWORD, KEY_TOTP = "mcmaster-macid", "mcmaster-totp"


# --- Windows Credential Manager (generic credentials, through advapi32) -------

def _win():
    import ctypes
    from ctypes import wintypes as w

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                    ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME),
                    ("CredentialBlobSize", w.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                    ("Persist", w.DWORD), ("AttributeCount", w.DWORD), ("Attributes", ctypes.c_void_p),
                    ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    adv.CredReadW.restype = w.BOOL
    adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), w.DWORD]
    adv.CredWriteW.restype = w.BOOL
    adv.CredDeleteW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD]
    adv.CredDeleteW.restype = w.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    return ctypes, CREDENTIAL, adv


def _win_read(service):
    """(account, secret), or None if there is no such item."""
    ctypes, CREDENTIAL, adv = _win()
    p = ctypes.POINTER(CREDENTIAL)()
    if not adv.CredReadW(service, 1, 0, ctypes.byref(p)):  # 1 = CRED_TYPE_GENERIC
        return None
    try:
        c = p.contents
        return c.UserName or "", ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
    finally:
        adv.CredFree(p)


def _win_write(service, account, secret):
    ctypes, CREDENTIAL, adv = _win()
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    c = CREDENTIAL(Type=1, TargetName=service, UserName=account, Persist=2,  # 2 = this computer, this user
                   Comment="Calman (McMaster tools for Claude)",
                   CredentialBlobSize=len(blob), CredentialBlob=ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    if not adv.CredWriteW(ctypes.byref(c), 0):
        raise OSError(f"Windows Credential Manager refused to save it (error {ctypes.get_last_error()})")


# --- the same four operations on either system --------------------------------

def _security(*args):
    return subprocess.run(["security", *args], capture_output=True, text=True)


def has(service):
    if WINDOWS:
        return _win_read(service) is not None
    return _security("find-generic-password", "-s", service).returncode == 0


def saved_account():
    """The MacID the password is saved under, or None if nothing is saved yet."""
    if WINDOWS:
        item = _win_read(KEY_PASSWORD)
        return item[0] if item else None
    out = _security("find-generic-password", "-s", KEY_PASSWORD)
    m = re.search(r'"acct"<blob>="([^"]*)"', out.stdout)
    return m.group(1) if out.returncode == 0 and m else None


def save(service, account, secret):
    """Windows only. On a Mac, setup lets macOS's own `security` tool ask for the
    value, so it goes from the keyboard into the Keychain without passing through here."""
    if not WINDOWS:
        raise NotImplementedError("on a Mac: security add-generic-password -a <macid> -s <service> -w")
    _win_write(service, account, secret)


def delete(service):
    if WINDOWS:
        _, _, adv = _win()
        adv.CredDeleteW(service, 1, 0)
    else:
        _security("delete-generic-password", "-s", service)


def _secret(service):
    if WINDOWS:
        item = _win_read(service)
        if item is None:
            raise SystemExit(f"nothing in {STORE} under '{service}': run setup again")
        return item[1]
    out = _security("find-generic-password", "-s", service, "-w")
    if out.returncode:
        raise SystemExit(f"nothing in the {STORE} under '{service}': run setup again")
    return out.stdout.rstrip("\n")


def account():
    """The MacID (the saved item's account name)."""
    a = saved_account()
    if not a:
        raise SystemExit(f"no MacID saved in {STORE}: run setup again")
    return a


def password():
    return _secret(KEY_PASSWORD)


def totp(at=None, step=30, digits=6):
    """RFC 6238 (SHA-1, 30 s, 6 digits): what Microsoft's 'other authenticator app' expects."""
    secret = re.sub(r"[\s-]", "", _secret(KEY_TOTP)).upper()
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o : o + 4])[0] & 0x7FFFFFFF) % 10**digits).zfill(digits)


def fresh_code():
    """A code with at least 5 s left, so it is still valid when submitted."""
    if 30 - time.time() % 30 < 5:
        time.sleep(30 - time.time() % 30 + 0.2)
    return totp()


if __name__ == "__main__":
    if sys.argv[1:] == ["code"]:
        print(fresh_code())
    else:
        print(__doc__)
