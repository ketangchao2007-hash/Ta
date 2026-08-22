import hashlib
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def main():
    if len(sys.argv) < 3:
        print("usage: list_chat_stats.py <message_dir> <contact.db> [min_count]")
        raise SystemExit(2)

    sys.stdout.reconfigure(encoding="utf-8")
    message_dir = Path(sys.argv[1])
    contact_path = Path(sys.argv[2])
    min_count = int(sys.argv[3]) if len(sys.argv) > 3 else 1

    contact = sqlite3.connect(contact_path)
    contact.row_factory = sqlite3.Row
    users = {}
    for row in contact.execute(
        "select username, local_type, alias, remark, nick_name from contact"
    ):
        users[row["username"]] = dict(row)

    # Also include every username that appears in message Name2Id tables.
    all_names = set(users)
    for db_path in sorted(message_dir.glob("message_*.db")):
        try:
            conn = sqlite3.connect(db_path)
            for (name,) in conn.execute("select user_name from Name2Id"):
                all_names.add(name)
            conn.close()
        except Exception:
            pass

    name_to_hash = {
        name: hashlib.md5(name.encode("utf-8")).hexdigest()
        for name in all_names
    }
    hash_to_name = {h: n for n, h in name_to_hash.items()}

    stats = defaultdict(lambda: {"count": 0, "min_time": None, "max_time": None, "dbs": set()})

    for db_path in sorted(message_dir.glob("message_*.db")):
        conn = sqlite3.connect(db_path)
        tables = [
            r[0]
            for r in conn.execute(
                "select name from sqlite_master where type='table' and name like 'Msg\\_%' escape '\\'"
            )
        ]
        for table in tables:
            suffix = table[4:]
            name = hash_to_name.get(suffix)
            if name is None:
                continue
            try:
                row = conn.execute(
                    f'select count(*), min(create_time), max(create_time) from "{table}"'
                ).fetchone()
            except Exception as e:
                print(f"ERROR {db_path.name}:{table}: {e}")
                continue
            count, min_time, max_time = row
            if not count:
                continue
            s = stats[name]
            s["count"] += count
            s["dbs"].add(db_path.name)
            if min_time is not None:
                s["min_time"] = min(s["min_time"], min_time) if s["min_time"] is not None else min_time
            if max_time is not None:
                s["max_time"] = max(s["max_time"], max_time) if s["max_time"] is not None else max_time
        conn.close()

    def fmt_ts(ts):
        if ts is None:
            return ""
        try:
            return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(ts)

    rows = []
    for name, s in stats.items():
        c = users.get(name, {})
        if c.get("local_type") not in (None, 0, 1, 2, 5):
            continue
        if name.startswith("gh_") or name in ("brandsessionholder", "filehelper"):
            continue
        if s["count"] < min_count:
            continue
        rows.append((s["count"], name, c.get("remark"), c.get("nick_name"), c.get("local_type"), s["min_time"], s["max_time"], sorted(s["dbs"])))

    rows.sort(reverse=True)
    print(f"CHAT STATS (>= {min_count} messages)\n")
    for count, name, remark, nick, local_type, min_time, max_time, dbs in rows:
        print(
            f"count={count} username={name!r} remark={remark!r} nick={nick!r} "
            f"local_type={local_type} from={fmt_ts(min_time)} to={fmt_ts(max_time)} dbs={dbs}"
        )


if __name__ == "__main__":
    main()
