import hashlib
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import zstandard


def decompress(data):
    if isinstance(data, bytes) and data[:4] == b"\x28\xb5\x2f\xfd":
        try:
            dctx = zstandard.ZstdDecompressor()
            return dctx.decompress(data, max_output_size=100 * 1024 * 1024)
        except Exception:
            return data
    return data


def decode_text(data):
    if isinstance(data, str):
        return data
    if not isinstance(data, bytes):
        return str(data)
    for enc in ("utf-8", "gbk"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.hex()


def fmt_time(ts):
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def main():
    if len(sys.argv) < 3:
        print("usage: sample_chat.py <message_dir> <username> [limit_each] [self_wxid]")
        raise SystemExit(2)

    sys.stdout.reconfigure(encoding="utf-8")
    message_dir = Path(sys.argv[1])
    username = sys.argv[2]
    limit_each = int(sys.argv[3]) if len(sys.argv) > 3 else 15
    self_wxid = sys.argv[4] if len(sys.argv) > 4 else ""
    if not self_wxid:
        print("提示：未提供 self_wxid，将无法把你自己发的消息标记为“我”。")

    suffix = hashlib.md5(username.encode("utf-8")).hexdigest()
    table = f"Msg_{suffix}"

    for db_path in sorted(message_dir.glob("message_*.db")):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        tables = [
            r[0]
            for r in conn.execute(
                "select name from sqlite_master where type='table' and name like 'Msg\\_%' escape '\\'"
            )
        ]
        if table not in tables:
            conn.close()
            continue

        name2id = {
            r["rowid"]: r["user_name"]
            for r in conn.execute("select rowid, user_name, is_session from Name2Id")
        }
        self_rowid = None
        for rid, name in name2id.items():
            if self_wxid and name == self_wxid:
                self_rowid = rid
                break

        cols = [r[1] for r in conn.execute(f'pragma table_info("{table}")')]
        if "create_time" not in cols or "local_type" not in cols:
            conn.close()
            continue

        rows = conn.execute(
            f'select * from "{table}" order by create_time, local_id'
        ).fetchall()
        conn.close()

        if not rows:
            continue

        text_rows = []
        for r in rows:
            local_type = r["local_type"]
            if (int(local_type or 0) & 0xFFFF) != 1:
                continue
            content_raw = r["message_content"] if "message_content" in r.keys() else None
            if content_raw is None and "compress_content" in r.keys():
                content_raw = r["compress_content"]
            content = decode_text(decompress(content_raw))
            sender_id = r["real_sender_id"] if "real_sender_id" in r.keys() else None
            sender = name2id.get(sender_id, str(sender_id))
            if sender_id == self_rowid:
                sender = "我"
            text_rows.append((r["create_time"], sender, content))

        if not text_rows:
            continue

        print(f"=== {db_path.name} table={table} text_count={len(text_rows)} ===")
        for ts, sender, content in text_rows[:limit_each]:
            print(f"{fmt_time(ts)} | {sender}: {content[:300]}")
        if len(text_rows) > limit_each:
            print("  ...")
            for ts, sender, content in text_rows[-limit_each:]:
                print(f"{fmt_time(ts)} | {sender}: {content[:300]}")


if __name__ == "__main__":
    main()
