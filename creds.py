"""MacID credentials, from the macOS Keychain only (never files or arguments).

Stored once, by the owner, in Terminal (each prompts for the value, so it never
lands in shell history):
  security add-generic-password -a <macid> -s mcmaster-macid -w     # the password
  security add-generic-password -a <macid> -s mcmaster-totp -w      # the authenticator secret
                                                                    #   (the "Secret key" under "Can't scan image?")
  .venv/bin/python creds.py code                                     # a code, to confirm the method with Microsoft

Remove: security delete-generic-password -s mcmaster-totp   (and -s mcmaster-macid)
"""
import base64
import hashlib
import hmac
import re
import struct
import subprocess
import sys
import time


def _keychain(service, field):
    args = ["security", "find-generic-password", "-s", service] + ([field] if field else [])
    out = subprocess.run(args, capture_output=True, text=True)
    if out.returncode:
        raise SystemExit(f"nothing in the Keychain under '{service}': see the top of creds.py")
    return out.stdout


def account():
    """The MacID (the Keychain item's account name)."""
    m = re.search(r'"acct"<blob>="([^"]*)"', _keychain("mcmaster-macid", ""))
    return m.group(1)


def password():
    return _keychain("mcmaster-macid", "-w").rstrip("\n")


def totp(at=None, step=30, digits=6):
    """RFC 6238 (SHA-1, 30 s, 6 digits): what Microsoft's 'other authenticator app' expects."""
    secret = re.sub(r"[\s-]", "", _keychain("mcmaster-totp", "-w")).upper()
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
