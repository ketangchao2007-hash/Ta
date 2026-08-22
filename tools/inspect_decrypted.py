import sqlite3
import sys
from pathlib import Path


def main():
    if len(sys.argv) < 2:
        print("usage: inspect_decrypted.py <db_path> [table] [limit]")
        raise SystemExit(2)

    db_path = Path(sys.argv[1])
    table = sys.argv[2] if len(sys.argv) > 2 else None
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 5

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    tables = [r[0] for r in conn.execute(
        "select name from sqlite_master where type='table' order by name"
    )]
    print("TABLES:", tables)

    if table:
        if table not in tables:
            print(f"TABLE {table} NOT FOUND")
            raise SystemExit(1)
        cols = conn.execute(f'pragma table_info("{table}")').fetchall()
        print("COLUMNS:", [(c[1], c[2]) for c in cols])
        count = conn.execute(f'select count(*) from "{table}"').fetchone()[0]
        print("COUNT:", count)
        print(f"FIRST {limit} ROWS:")
        for row in conn.execute(f'select * from "{table}" limit ?', (limit,)):
            print(tuple(row))


if __name__ == "__main__":
    main()
