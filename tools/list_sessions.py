import sqlite3
import sys
from datetime import datetime
from pathlib import Path


def main():
    if len(sys.argv) < 3:
        print("usage: list_sessions.py <session.db> <contact.db> [limit]")
        raise SystemExit(2)

    sys.stdout.reconfigure(encoding="utf-8")
    session_path = Path(sys.argv[1])
    contact_path = Path(sys.argv[2])
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else 100

    session = sqlite3.connect(session_path)
    session.row_factory = sqlite3.Row
    contact = sqlite3.connect(contact_path)
    contact.row_factory = sqlite3.Row

    contacts = {}
    for row in contact.execute(
        "select username, local_type, alias, remark, nick_name from contact"
    ):
        contacts[row["username"]] = row

    def fmt_time(ts):
        try:
            return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return str(ts)

    rows = session.execute(
        "select * from SessionTable order by sort_timestamp desc limit ?",
        (limit,),
    ).fetchall()

    print(f"TOTAL SESSIONS SHOWN: {len(rows)}\n")
    for r in rows:
        username = r["username"]
        c = contacts.get(username)
        remark = c["remark"] if c else ""
        nick = c["nick_name"] if c else ""
        local_type = c["local_type"] if c else None
        display = r["last_sender_display_name"]
        summary = r["summary"]
        print(
            f"username={username!r} type={r['type']} local_type={local_type} "
            f"remark={remark!r} nick={nick!r} last_sender={display!r} "
            f"time={fmt_time(r['last_timestamp'])} sort={r['sort_timestamp']}"
        )
        print(f"  summary={summary!r}")


if __name__ == "__main__":
    main()
