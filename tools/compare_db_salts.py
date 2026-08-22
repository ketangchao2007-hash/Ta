import sys
from pathlib import Path

PAGE_SIZE = 4096
SALT_SIZE = 16


def main():
    if len(sys.argv) != 3:
        print("usage: compare_db_salts.py <candidates_file> <db_dir>")
        raise SystemExit(2)

    candidates = []
    for line in Path(sys.argv[1]).read_text().splitlines():
        line = line.strip()
        if line:
            parts = line.split("|")
            key_hex, salt_hex = parts[0], parts[1]
            candidates.append((key_hex, salt_hex.lower()))

    db_dir = Path(sys.argv[2])
    db_paths = sorted(db_dir.rglob("*.db"))

    db_salts = {}
    for db_path in db_paths:
        with db_path.open("rb") as f:
            page1 = f.read(PAGE_SIZE)
        if len(page1) >= SALT_SIZE:
            db_salts[str(db_path)] = page1[:SALT_SIZE].hex()

    for key_hex, salt_hex in candidates:
        print(f"candidate key={key_hex}")
        print(f"candidate salt={salt_hex}")
        matched = [p for p, s in db_salts.items() if s == salt_hex]
        if matched:
            for p in matched:
                print(f"  SALT_MATCH {p}")
        else:
            print("  SALT_NO_MATCH")


if __name__ == "__main__":
    main()
