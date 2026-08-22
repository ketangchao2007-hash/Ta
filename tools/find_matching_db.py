import hashlib
import hmac
import struct
import sys
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
HMAC_SIZE = 64
IV_SIZE = 16


def mac_key_for_enc_key(enc_key: bytes, salt: bytes) -> bytes:
    xored = bytes(b ^ 0x3A for b in salt)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA512(),
        length=KEY_SIZE,
        salt=xored,
        iterations=2,
    )
    return kdf.derive(enc_key)


def page1_hmac_input(page1: bytes) -> bytes:
    content = page1[SALT_SIZE : PAGE_SIZE - IV_SIZE - HMAC_SIZE]
    iv = page1[PAGE_SIZE - IV_SIZE - HMAC_SIZE : PAGE_SIZE - HMAC_SIZE]
    return content + iv + struct.pack("<I", 1)


def verify(db_path: Path, enc_key: bytes) -> bool:
    with db_path.open("rb") as f:
        page1 = f.read(PAGE_SIZE)
    if len(page1) != PAGE_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    stored = page1[-HMAC_SIZE:]
    mac_key = mac_key_for_enc_key(enc_key, salt)
    calc = hmac.new(mac_key, page1_hmac_input(page1), hashlib.sha512).digest()
    return hmac.compare_digest(calc, stored)


def main():
    if len(sys.argv) != 3:
        print("usage: find_matching_db.py <candidates_file> <db_dir>")
        raise SystemExit(2)

    candidates = []
    for line in Path(sys.argv[1]).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        key_hex, salt_hex = line.split("|")
        candidates.append((key_hex, salt_hex))

    db_dir = Path(sys.argv[2])
    db_paths = sorted(db_dir.rglob("*.db"))

    for key_hex, salt_hex in candidates:
        enc_key = bytes.fromhex(key_hex)
        matches = []
        for db_path in db_paths:
            if verify(db_path, enc_key):
                matches.append(str(db_path))
        if matches:
            print(f"MATCH key={key_hex} salt={salt_hex}")
            for m in matches:
                print(f"  {m}")
        else:
            print(f"NO_MATCH key={key_hex} salt={salt_hex}")


if __name__ == "__main__":
    main()
