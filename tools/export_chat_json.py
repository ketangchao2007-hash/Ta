import hashlib
import json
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


def extract_text(row):
    raw = row["message_content"] if "message_content" in row.keys() else None
    if raw is None and "compress_content" in row.keys():
        raw = row["compress_content"]
    raw = decompress(raw)
    text = decode_text(raw).strip()
    return text


def fmt_time(ts):
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def main():
    if len(sys.argv) < 4:
        print("usage: export_chat_json.py <message_dir> <username> <output.json> [self_wxid]")
        raise SystemExit(2)

    message_dir = Path(sys.argv[1])
    username = sys.argv[2]
    output_path = Path(sys.argv[3])
    self_wxid = sys.argv[4] if len(sys.argv) > 4 else ""
    if not self_wxid:
        print("提示：未提供 self_wxid，将无法把你自己发的消息标记为“我”。")

    suffix = hashlib.md5(username.encode("utf-8")).hexdigest()
    table = f"Msg_{suffix}"
    messages = []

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

        self_rowid = None
        for row in conn.execute("select rowid, user_name from Name2Id"):
            if self_wxid and row["user_name"] == self_wxid:
                self_rowid = row["rowid"]
                break

        for row in conn.execute(f'select * from "{table}" order by create_time, local_id'):
            try:
                local_type = int(row["local_type"] or 0)
            except (TypeError, ValueError):
                local_type = 0
            if (local_type & 0xFFFF) != 1:
                continue

            text = extract_text(row)
            if not text:
                continue

            sender_id = row["real_sender_id"] if "real_sender_id" in row.keys() else None
            sender = "我" if sender_id == self_rowid else "她"
            ts = row["create_time"] if "create_time" in row.keys() else None
            messages.append(
                {
                    "sender": sender,
                    "content": text,
                    "timestamp": fmt_time(ts),
                }
            )
        conn.close()

    messages.sort(
        key=lambda m: (m["timestamp"], m["sender"])
    )

    result = {
        "meta": {
            "persona_name": "她",
            "my_name": "我",
            "source_username": username,
        },
        "messages": messages,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"EXPORTED {len(messages)} messages -> {output_path}")


if __name__ == "__main__":
    main()
