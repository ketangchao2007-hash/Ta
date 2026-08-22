import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import zstandard

import wcdb_key_tool_windows as wt


if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
KEYS_FILE = DATA_DIR / "all_keys.json"
DECRYPTED_DIR = DATA_DIR / "decrypted"
EXPORT_DIR = DATA_DIR / "exports"


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def detect_db_dir():
    return wt.auto_detect_db_dir()


def collect_db_dir_state():
    db_dir = detect_db_dir()
    keys_exist = KEYS_FILE.exists()
    decrypted_exist = (DECRYPTED_DIR / "message" / "message_0.db").exists()
    key_count = 0
    if keys_exist:
        try:
            raw = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
            key_count = len(
                {k: v for k, v in raw.items() if not k.startswith("_")}
            )
        except Exception:
            key_count = 0
    return {
        "db_dir": db_dir,
        "keys_exist": keys_exist,
        "key_count": key_count,
        "decrypted_exist": decrypted_exist,
    }


def extract_keys(db_dir=None):
    ensure_dirs()
    db_dir = db_dir or detect_db_dir()
    if not db_dir:
        raise RuntimeError("没有自动检测到微信数据目录，请确认微信已登录并运行。")
    key_map = wt._scan_memory_raw_key(db_dir, str(KEYS_FILE))
    return {
        "db_dir": db_dir,
        "matched": len(key_map),
        "keys_file": str(KEYS_FILE),
    }


def decrypt_databases(db_dir=None, force=False):
    ensure_dirs()
    db_dir = db_dir or detect_db_dir()
    if not db_dir:
        raise RuntimeError("没有自动检测到微信数据目录。")
    if not KEYS_FILE.exists():
        raise RuntimeError("还没有提取密钥，请先点击“提取密钥”。")

    if force or not (DECRYPTED_DIR / "message" / "message_0.db").exists():
        result = wt.decrypt_all(str(db_dir), str(DECRYPTED_DIR), str(KEYS_FILE))
    else:
        result = {
            "success": "skipped",
            "failed": 0,
            "total": "skipped",
            "total_bytes": 0,
        }
    return {"db_dir": db_dir, "decrypted_dir": str(DECRYPTED_DIR), "result": result}


def _read_contacts(contact_db):
    if not contact_db.exists():
        return {}
    conn = sqlite3.connect(contact_db)
    conn.row_factory = sqlite3.Row
    contacts = {}
    for row in conn.execute(
        "select username, local_type, alias, remark, nick_name from contact"
    ):
        contacts[row["username"]] = {
            "username": row["username"],
            "local_type": row["local_type"],
            "alias": row["alias"] or "",
            "remark": row["remark"] or "",
            "nick_name": row["nick_name"] or "",
        }
    conn.close()
    return contacts


def _display_name(contact):
    return contact.get("remark") or contact.get("nick_name") or contact.get("username", "")


def _fmt_time(ts):
    if ts is None:
        return ""
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def _message_tables(conn):
    return [
        r[0]
        for r in conn.execute(
            "select name from sqlite_master where type='table' and name like 'Msg\\_%' escape '\\'"
        )
    ]


def list_chats(limit=500):
    if not (DECRYPTED_DIR / "message").exists():
        raise RuntimeError("还没有解密消息数据库，请先点击“解密数据库”。")

    contacts = _read_contacts(DECRYPTED_DIR / "contact" / "contact.db")

    all_names = set(contacts)
    name_to_hash = {
        name: hashlib.md5(name.encode("utf-8")).hexdigest()
        for name in all_names
    }
    hash_to_name = {h: n for n, h in name_to_hash.items()}

    stats = defaultdict(
        lambda: {
            "count": 0,
            "min_time": None,
            "max_time": None,
            "dbs": set(),
        }
    )

    for db_path in sorted((DECRYPTED_DIR / "message").glob("message_[0-9].db")):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row

        for row in conn.execute("select user_name from Name2Id"):
            name = row["user_name"]
            if name not in name_to_hash:
                name_to_hash[name] = hashlib.md5(name.encode("utf-8")).hexdigest()
                hash_to_name[name_to_hash[name]] = name

        for table in _message_tables(conn):
            suffix = table[4:]
            name = hash_to_name.get(suffix)
            if not name:
                continue
            try:
                count, min_time, max_time = conn.execute(
                    f'select count(*), min(create_time), max(create_time) from "{table}"'
                ).fetchone()
            except Exception:
                continue
            if not count:
                continue
            s = stats[name]
            s["count"] += count
            s["dbs"].add(db_path.name)
            if min_time is not None:
                s["min_time"] = (
                    min(s["min_time"], min_time)
                    if s["min_time"] is not None
                    else min_time
                )
            if max_time is not None:
                s["max_time"] = (
                    max(s["max_time"], max_time)
                    if s["max_time"] is not None
                    else max_time
                )
        conn.close()

    rows = []
    for name, s in stats.items():
        c = contacts.get(name, {"username": name})
        is_chatroom = name.endswith("@chatroom") or str(c.get("local_type")) == "2"
        rows.append(
            {
                "username": name,
                "display_name": _display_name(c),
                "remark": c.get("remark", ""),
                "nick_name": c.get("nick_name", ""),
                "local_type": c.get("local_type"),
                "is_chatroom": is_chatroom,
                "count": s["count"],
                "first_time": _fmt_time(s["min_time"]),
                "last_time": _fmt_time(s["max_time"]),
                "dbs": sorted(s["dbs"]),
            }
        )

    rows.sort(key=lambda x: (x["is_chatroom"], -x["count"]))
    return rows[:limit]


def _decompress(data):
    if isinstance(data, bytes) and data[:4] == b"\x28\xb5\x2f\xfd":
        try:
            dctx = zstandard.ZstdDecompressor()
            return dctx.decompress(data, max_output_size=100 * 1024 * 1024)
        except Exception:
            return data
    return data


def _decode_text(data):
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


def _safe_filename(name):
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    return name.strip("._ ") or "chat"


def export_chat(username):
    if not (DECRYPTED_DIR / "message").exists():
        raise RuntimeError("还没有解密消息数据库，请先点击“解密数据库”。")

    contacts = _read_contacts(DECRYPTED_DIR / "contact" / "contact.db")
    contact = contacts.get(username, {"username": username})
    is_chatroom = username.endswith("@chatroom") or str(contact.get("local_type")) == "2"
    persona_name = _display_name(contact) if not is_chatroom else _display_name(contact)
    table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
    messages = []

    for db_path in sorted((DECRYPTED_DIR / "message").glob("message_[0-9].db")):
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        if table not in _message_tables(conn):
            conn.close()
            continue

        rowid_to_name = {}
        self_rowid = None
        for row in conn.execute("select rowid, user_name, is_session from Name2Id"):
            rowid_to_name[row["rowid"]] = row["user_name"]
            if row["is_session"] == 0:
                self_rowid = row["rowid"]

        columns = [r[1] for r in conn.execute(f'pragma table_info("{table}")')]
        for row in conn.execute(f'select * from "{table}" order by create_time, local_id'):
            try:
                local_type = int(row["local_type"] or 0)
            except (TypeError, ValueError):
                local_type = 0
            if (local_type & 0xFFFF) != 1:
                continue

            raw = row["message_content"] if "message_content" in columns else None
            if raw is None and "compress_content" in columns:
                raw = row["compress_content"]
            content = _decode_text(_decompress(raw)).strip()
            if not content:
                continue

            sender_id = row["real_sender_id"] if "real_sender_id" in columns else None
            sender_username = rowid_to_name.get(sender_id, "")
            is_self = sender_id == self_rowid

            if is_chatroom:
                sender = sender_username
                prefix_match = re.match(r"^([^\s:]+):\n", content)
                if prefix_match and prefix_match.group(1).startswith("wxid_"):
                    sender_username = prefix_match.group(1)
                    content = content[prefix_match.end():]
                if not sender:
                    sender = sender_username or "群成员"
            else:
                sender = "我" if is_self else (persona_name or "对方")

            messages.append(
                {
                    "sender": sender,
                    "sender_username": sender_username or "",
                    "is_self": is_self,
                    "content": content,
                    "timestamp": _fmt_time(row["create_time"]),
                }
            )
        conn.close()

    messages.sort(key=lambda m: (m["timestamp"], m["sender"]))
    result = {
        "meta": {
            "source_username": username,
            "source_display_name": _display_name(contact),
            "is_chatroom": is_chatroom,
            "my_name": "我",
            "persona_name": persona_name if not is_chatroom else "",
            "message_count": len(messages),
        },
        "messages": messages,
    }

    output_path = EXPORT_DIR / f"{_safe_filename(username)}.json"
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "path": str(output_path),
        "username": username,
        "display_name": _display_name(contact),
        "is_chatroom": is_chatroom,
        "message_count": len(messages),
    }


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "state"
    if command == "state":
        print(json.dumps(collect_db_dir_state(), ensure_ascii=False, indent=2))
    elif command == "extract":
        print(json.dumps(extract_keys(), ensure_ascii=False, indent=2))
    elif command == "decrypt":
        print(json.dumps(decrypt_databases(), ensure_ascii=False, indent=2))
    elif command == "chats":
        print(json.dumps(list_chats(), ensure_ascii=False, indent=2))
    elif command == "export" and len(sys.argv) > 2:
        print(json.dumps(export_chat(sys.argv[2]), ensure_ascii=False, indent=2))
    else:
        print("unknown command")
        raise SystemExit(2)
