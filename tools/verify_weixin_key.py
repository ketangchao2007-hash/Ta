import hashlib
import hmac
import struct
import sys
from pathlib import Path

from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives import hashes

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
HMAC_SIZE = 64
IV_SIZE = 16
KDF_ITER = 256000


def derive_keys_from_enc_key(enc_key: bytes, salt: bytes):
    xored = bytes(b ^ 0x3A for b in salt)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA512(),
        length=KEY_SIZE,
        salt=xored,
        iterations=2,
    )
    mac_key = kdf.derive(enc_key)
    return enc_key, mac_key


def derive_keys_from_password(password: bytes, salt: bytes):
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA512(),
        length=KEY_SIZE,
        salt=salt,
        iterations=KDF_ITER,
    )
    enc_key = kdf.derive(password)
    return derive_keys_from_enc_key(enc_key, salt)


def verify(db_path: str, candidate_hex: str):
    page1 = Path(db_path).read_bytes()[:PAGE_SIZE]
    salt = page1[:SALT_SIZE]
    content = page1[SALT_SIZE : PAGE_SIZE - IV_SIZE - HMAC_SIZE]
    iv = page1[PAGE_SIZE - IV_SIZE - HMAC_SIZE : PAGE_SIZE - HMAC_SIZE]
    stored_hmac = page1[PAGE_SIZE - HMAC_SIZE : PAGE_SIZE]
    hmac_input = content + iv + struct.pack("<I", 1)

    candidate = bytes.fromhex(candidate_hex)

    for mode, key_func in (
        ("enc_key", derive_keys_from_enc_key),
        ("password", derive_keys_from_password),
    ):
        enc_key, mac_key = key_func(candidate, salt)
        calc_hmac = hmac.new(mac_key, hmac_input, hashlib.sha512).digest()
        if hmac.compare_digest(calc_hmac, stored_hmac):
            return mode, enc_key, mac_key

    return None, None, None


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: verify_weixin_key.py <db> <candidate_hex>")
        raise SystemExit(2)

    mode, enc_key, mac_key = verify(sys.argv[1], sys.argv[2])
    if mode:
        print(f"MATCH mode={mode}")
        print(f"enc_key={enc_key.hex()}")
        print(f"mac_key={mac_key.hex()}")
    else:
        print("NO_MATCH")
        raise SystemExit(1)
