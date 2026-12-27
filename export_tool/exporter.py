import hashlib
import json
import re
import shutil
import sqlite3
import sys
import threading
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import zstandard

import image_decoder
import wcdb_key_tool_windows as wt


if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
KEYS_FILE = DATA_DIR / "all_keys.json"
DECRYPTED_DIR = DATA_DIR / "decrypted"
EXPORT_DIR = DATA_DIR / "exports"
SYNC_FILE = DATA_DIR / "sync_state.json"
IMAGE_KEY_FILE = DATA_DIR / "image_keys.json"
DATA_LOCK = threading.RLock()


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def detect_db_dir():
    return wt.auto_detect_db_dir()


def _inspect_key_coverage(db_dir):
    """Compare saved salts with the current encrypted database headers."""
    root = Path(db_dir)
    database_paths = list(root.rglob("*.db"))
    try:
        keys = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except Exception:
        keys = {}
    missing = []
    mismatched = []
    critical_missing = []
    critical_mismatched = []

    def is_core(relative_path):
        normalized = relative_path.replace("\\", "/")
        return normalized == "contact/contact.db" or (
            normalized.startswith("message/message_")
            and normalized.endswith(".db")
            and normalized.split("message_", 1)[1][:-3].isdigit()
        )

    for path in database_paths:
        rel = path.relative_to(root).as_posix()
        info = wt._get_key_info(keys, rel)
        if not info or not info.get("salt"):
            missing.append(rel)
            if is_core(rel):
                critical_missing.append(rel)
            continue
        try:
            with path.open("rb") as handle:
                current_salt = handle.read(16).hex()
        except OSError:
            continue
        if current_salt != info["salt"]:
            mismatched.append(rel)
            if is_core(rel):
                critical_mismatched.append(rel)
    return {
        "database_count": len(database_paths),
        "missing_key_count": len(missing),
        "salt_mismatch_count": len(mismatched),
        "missing_key_databases": missing,
        "salt_mismatch_databases": mismatched,
        "critical_missing_key_count": len(critical_missing),
        "critical_salt_mismatch_count": len(critical_mismatched),
        "critical_issue": bool(critical_missing or critical_mismatched),
        "needs_refresh": bool(critical_missing or mismatched),
    }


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
    sync_state = {}
    if SYNC_FILE.exists():
        try:
            sync_state = json.loads(SYNC_FILE.read_text(encoding="utf-8"))
        except Exception:
            sync_state = {}
    source_mtime = 0.0
    if db_dir:
        root = Path(db_dir)
        for pattern in ("*.db", "*-wal"):
            for path in root.rglob(pattern):
                try:
                    source_mtime = max(source_mtime, path.stat().st_mtime)
                except OSError:
                    continue
    key_coverage = _inspect_key_coverage(db_dir) if db_dir and keys_exist else {}
    decrypted_mtime = 0.0
    if DECRYPTED_DIR.exists():
        for path in DECRYPTED_DIR.rglob("*"):
            if path.is_file():
                try:
                    decrypted_mtime = max(decrypted_mtime, path.stat().st_mtime)
                except OSError:
                    continue
    return {
        "db_dir": db_dir,
        "keys_exist": keys_exist,
        "key_count": key_count,
        "decrypted_exist": decrypted_exist,
        "last_sync": sync_state.get("synced_at"),
        "source_mtime": source_mtime,
        "decrypted_mtime": decrypted_mtime,
        "keys_match_source": bool(
            keys_exist and not key_coverage.get("needs_refresh", True)
        ),
        "missing_key_count": key_coverage.get("missing_key_count", 0),
        "salt_mismatch_count": key_coverage.get("salt_mismatch_count", 0),
        "critical_key_issue": bool(key_coverage.get("critical_issue")),
        "needs_sync": bool(
            db_dir
            and (
                not sync_state.get("synced_at")
                or source_mtime > float(sync_state.get("source_mtime") or 0)
                or key_coverage.get("critical_issue")
            )
        ),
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


def sync_latest(db_dir=None):
    """Re-decrypt the current WeChat databases, including new WAL frames."""
    ensure_dirs()
    db_dir = db_dir or detect_db_dir()
    if not db_dir:
        raise RuntimeError("没有自动检测到微信数据目录，请确认微信已登录并运行。")
    key_coverage = _inspect_key_coverage(db_dir)
    key_result = {
        "reused": bool(KEYS_FILE.exists()),
        "refresh_attempted": False,
        "refreshed": False,
        "stale_before_sync": key_coverage["needs_refresh"],
        "missing_key_count": key_coverage["missing_key_count"],
        "salt_mismatch_count": key_coverage["salt_mismatch_count"],
    }
    if not KEYS_FILE.exists() or key_coverage["needs_refresh"]:
        key_result["refresh_attempted"] = True
        try:
            extracted = extract_keys(db_dir)
            key_result.update(extracted)
            key_result["refreshed"] = True
        except Exception as exc:
            key_result["refresh_error"] = str(exc)
            if not KEYS_FILE.exists():
                raise
    decrypt = decrypt_databases(db_dir=db_dir, force=True)
    chats = list_chats()
    source_mtime = 0.0
    root = Path(db_dir)
    for pattern in ("*.db", "*-wal"):
        for path in root.rglob(pattern):
            try:
                source_mtime = max(source_mtime, path.stat().st_mtime)
            except OSError:
                continue
    total_messages = sum(int(chat.get("count") or 0) for chat in chats)
    latest_message_time = max(
        (str(chat.get("last_time")) for chat in chats if chat.get("last_time")),
        default="",
    )
    sync_state = {
        "synced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_mtime": source_mtime,
        "db_dir": db_dir,
        "decrypt": decrypt["result"],
        "chat_count": len(chats),
        "total_messages": total_messages,
        "latest_message_time": latest_message_time,
        "key_result": key_result,
    }
    SYNC_FILE.write_text(
        json.dumps(sync_state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"sync": sync_state, "chats": chats}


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


def _media_account_root():
    db_dir = None
    try:
        db_dir = json.loads(SYNC_FILE.read_text(encoding="utf-8")).get("db_dir")
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    db_dir = db_dir or detect_db_dir()
    if not db_dir:
        return None
    path = Path(db_dir)
    return path.parent if path.name.lower() == "db_storage" else path


def _find_image_file(account_root, username, local_md5, month):
    if account_root is None or not local_md5 or not month:
        return None
    chat_hash = hashlib.md5(username.encode("utf-8")).hexdigest()
    image_dir = Path(account_root) / "msg" / "attach" / chat_hash / month / "Img"
    for suffix in ("_h.dat", ".dat", "_t.dat"):
        candidate = image_dir / f"{local_md5}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _image_metadata_from_row(row, columns, account_root, username, timestamp):
    packed = row["packed_info_data"] if "packed_info_data" in columns else None
    if isinstance(packed, (bytes, bytearray)):
        packed = _decompress(bytes(packed))
        local_match = re.search(rb"(?i)([0-9a-f]{32})", packed)
        local_md5 = local_match.group(1).decode("ascii").lower() if local_match else ""
    else:
        local_match = re.search(r"(?i)([0-9a-f]{32})", str(packed or ""))
        local_md5 = local_match.group(1).lower() if local_match else ""

    xml_text = ""
    raw = row["message_content"] if "message_content" in columns else None
    if raw is None and "compress_content" in columns:
        raw = row["compress_content"]
    if isinstance(raw, (bytes, bytearray)):
        xml_text = _decode_text(_decompress(bytes(raw)))
    elif raw is not None:
        xml_text = str(raw)

    original_match = re.search(r'\bmd5="([0-9a-fA-F]{32})"', xml_text)
    original_md5 = original_match.group(1).lower() if original_match else ""
    media = {
        "kind": "image",
        "local_md5": local_md5,
        "original_md5": original_md5,
        "cached": False,
        "file": "",
    }
    for attr, key, cast in (
        ("cdnthumbwidth", "thumb_width", int),
        ("cdnthumbheight", "thumb_height", int),
        ("length", "original_size", int),
    ):
        match = re.search(rf'\b{attr}="([0-9]+)"', xml_text)
        if match:
            try:
                media[key] = cast(match.group(1))
            except ValueError:
                pass
    image_path = _find_image_file(
        account_root,
        username,
        local_md5 or original_md5,
        str(timestamp or "")[:7],
    )
    if image_path is not None:
        media["local_md5"] = media["local_md5"] or original_md5
        media["cached"] = True
        media["variant"] = "high" if image_path.name.endswith("_h.dat") else (
            "thumbnail" if image_path.name.endswith("_t.dat") else "original"
        )
    return media


def _prepare_exported_image(username, message, account_root, relative_dir):
    media = message.get("media")
    if not isinstance(media, dict) or media.get("kind") != "image":
        return None
    local_md5 = str(media.get("local_md5") or media.get("original_md5") or "")
    image_path = _find_image_file(
        account_root,
        username,
        local_md5,
        str(message.get("timestamp") or "")[:7],
    )
    if image_path is None:
        media["cached"] = False
        return None
    try:
        data, extension = image_decoder.decode_dat(
            image_path,
            account_root,
            IMAGE_KEY_FILE,
        )
    except image_decoder.ImageDecodeError as exc:
        media["error"] = str(exc)
        return None
    stamp = re.sub(r"[^0-9]", "", str(message.get("timestamp") or ""))[:14] or "image"
    file_name = f"img_{stamp}_{local_md5[:8]}{extension}"
    media.update(
        {
            "cached": True,
            "file": f"{relative_dir}/{file_name}" if relative_dir else file_name,
            "format": extension.lstrip("."),
            "size_bytes": len(data),
        }
    )
    media.pop("error", None)
    return file_name, data


def _write_zip_image(archive, archive_name, data):
    info = zipfile.ZipInfo(archive_name)
    info.date_time = datetime.now().timetuple()[:6]
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = 0o600 << 16
    archive.writestr(info, data)


MESSAGE_TYPES = {
    1: ("text", "文本", ""),
    3: ("image", "图片", "[图片]"),
    34: ("voice", "语音", "[语音]"),
    42: ("card", "名片", "[名片]"),
    43: ("video", "视频", "[视频]"),
    47: ("emoji", "表情", "[表情]"),
    48: ("location", "位置", "[位置]"),
    49: ("app", "应用消息", "[链接/文件/应用消息]"),
    50: ("call", "音视频通话", "[音视频通话]"),
    10000: ("system", "系统消息", "[系统消息]"),
    10002: ("system", "系统消息", "[系统消息]"),
}


def _message_type_info(local_type):
    base_type = local_type & 0xFFFF
    return base_type, MESSAGE_TYPES.get(
        base_type,
        ("other", "其他消息", f"[其他消息:{base_type}]"),
    )


def _build_chat_export(username, contacts=None, account_root=None):
    if not (DECRYPTED_DIR / "message").exists():
        raise RuntimeError("还没有解密消息数据库，请先点击“解密数据库”。")

    contacts = contacts if contacts is not None else _read_contacts(
        DECRYPTED_DIR / "contact" / "contact.db"
    )
    contact = contacts.get(username, {"username": username})
    is_chatroom = username.endswith("@chatroom") or str(contact.get("local_type")) == "2"
    persona_name = _display_name(contact)
    table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
    account_root = account_root if account_root is not None else _media_account_root()
    messages = []
    type_counts = defaultdict(int)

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

            base_type, (message_type, type_label, placeholder) = _message_type_info(
                local_type
            )
            if base_type == 1:
                raw = row["message_content"] if "message_content" in columns else None
                if raw is None and "compress_content" in columns:
                    raw = row["compress_content"]
                content = _decode_text(_decompress(raw)).strip()
                if not content:
                    continue
            else:
                content = placeholder

            timestamp = _fmt_time(row["create_time"])
            image_media = None
            if base_type == 3:
                image_media = _image_metadata_from_row(
                    row,
                    columns,
                    account_root,
                    username,
                    timestamp,
                )

            sender_id = row["real_sender_id"] if "real_sender_id" in columns else None
            sender_username = rowid_to_name.get(sender_id, "")
            is_self = sender_id == self_rowid

            prefix_match = re.match(r"^([^\s:]+):\n", content) if base_type == 1 else None
            if (
                is_chatroom
                and prefix_match
                and prefix_match.group(1).startswith("wxid_")
            ):
                sender_username = prefix_match.group(1)
                content = content[prefix_match.end():]

            if message_type == "system":
                sender = "系统"
                is_self = False
            elif is_self:
                sender = "我"
            elif is_chatroom:
                member = contacts.get(sender_username)
                sender = _display_name(member) if member else (sender_username or "群成员")
            else:
                sender = persona_name or "对方"

            entry = {
                "sender": sender,
                "sender_username": sender_username or "",
                "is_self": is_self,
                "type": message_type,
                "type_label": type_label,
                "content": content,
                "timestamp": timestamp,
            }
            if image_media is not None:
                entry["media"] = image_media
            messages.append(entry)
            type_counts[message_type] += 1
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
            "message_type_counts": dict(type_counts),
            "last_message_time": messages[-1]["timestamp"] if messages else "",
            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        "messages": messages,
    }
    return result, contact, is_chatroom


def export_chat(username):
    ensure_dirs()
    result, contact, is_chatroom = _build_chat_export(username)
    output_path = EXPORT_DIR / f"{_safe_filename(username)}.json"
    image_dir = EXPORT_DIR / f"{output_path.stem}_images"
    if image_dir.exists():
        shutil.rmtree(image_dir)
    account_root = _media_account_root()
    image_count = 0
    for message in result["messages"]:
        prepared = _prepare_exported_image(
            username,
            message,
            account_root,
            image_dir.name,
        )
        if not prepared:
            continue
        file_name, data = prepared
        image_dir.mkdir(parents=True, exist_ok=True)
        (image_dir / file_name).write_bytes(data)
        image_count += 1
    if image_count == 0 and image_dir.exists():
        shutil.rmtree(image_dir)
    output_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "path": str(output_path),
        "username": username,
        "display_name": _display_name(contact),
        "is_chatroom": is_chatroom,
        "message_count": result["meta"]["message_count"],
        "last_time": result["meta"]["last_message_time"],
        "file_name": output_path.name,
        "image_count": image_count,
        "image_dir": str(image_dir) if image_count else "",
    }


def load_chat(username):
    """Return one conversation's normalized messages without writing a file."""
    result, _contact, _is_chatroom = _build_chat_export(username)
    return result


def load_image(username, message, account_root=None):
    """Decode one image message into its original image bytes and extension."""
    media = message.get("media") if isinstance(message, dict) else None
    if not isinstance(media, dict) or media.get("kind") != "image":
        raise RuntimeError("这条消息不是图片")
    local_md5 = str(media.get("local_md5") or media.get("original_md5") or "")
    account_root = account_root if account_root is not None else _media_account_root()
    image_path = _find_image_file(
        account_root,
        username,
        local_md5,
        str(message.get("timestamp") or "")[:7],
    )
    if image_path is None:
        raise FileNotFoundError("本机没有这张图片的缓存文件")
    return image_decoder.decode_dat(image_path, account_root, IMAGE_KEY_FILE)


def export_all_chats():
    """Export every conversation into one ZIP, one JSON per chat."""
    if not (DECRYPTED_DIR / "message").exists():
        raise RuntimeError("还没有解密消息数据库，请先点击“解密数据库”。")

    ensure_dirs()
    chats = list_chats(limit=1_000_000)
    contacts = _read_contacts(DECRYPTED_DIR / "contact" / "contact.db")
    account_root = _media_account_root()
    exported_at = datetime.now().astimezone().isoformat(timespec="seconds")
    filename_time = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_path = EXPORT_DIR / f"Ta_全部聊天记录_{filename_time}.zip"
    temp_path = final_path.with_suffix(".zip.part")
    index_entries = []
    failures = []
    total_messages = 0
    total_images = 0
    chatroom_count = 0
    single_count = 0
    latest_time = ""
    type_totals = defaultdict(int)

    if temp_path.exists():
        temp_path.unlink()

    try:
        with zipfile.ZipFile(
            temp_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
            allowZip64=True,
        ) as archive:
            for summary in chats:
                username = summary["username"]
                try:
                    result, contact, is_chatroom = _build_chat_export(
                        username, contacts=contacts
                    )
                except Exception as exc:  # noqa: BLE001
                    failures.append({"username": username, "error": str(exc)})
                    continue

                display_name = _display_name(contact) or username
                folder = "群聊" if is_chatroom else "单聊"
                stem = (
                    f"{_safe_filename(display_name)}__"
                    f"{_safe_filename(username)}"
                )
                archive_name = f"{folder}/{stem}.json"
                relative_image_dir = f"{stem}_images"
                image_count = 0
                for message in result["messages"]:
                    prepared = _prepare_exported_image(
                        username,
                        message,
                        account_root,
                        relative_image_dir,
                    )
                    if not prepared:
                        continue
                    file_name, data = prepared
                    archive_image_name = f"{folder}/{relative_image_dir}/{file_name}"
                    _write_zip_image(archive, archive_image_name, data)
                    image_count += 1
                archive.writestr(
                    archive_name,
                    json.dumps(result, ensure_ascii=False, indent=2),
                )

                count = int(result["meta"]["message_count"])
                last_time = str(result["meta"]["last_message_time"] or "")
                total_messages += count
                total_images += image_count
                for message_type, type_count in result["meta"][
                    "message_type_counts"
                ].items():
                    type_totals[message_type] += int(type_count)
                chatroom_count += int(is_chatroom)
                single_count += int(not is_chatroom)
                if last_time > latest_time:
                    latest_time = last_time
                index_entries.append(
                    {
                        "file": archive_name,
                        "username": username,
                        "display_name": display_name,
                        "is_chatroom": is_chatroom,
                        "message_count": count,
                        "image_count": image_count,
                        "last_message_time": last_time,
                    }
                )

            index = {
                "meta": {
                    "format_version": 1,
                    "exported_at": exported_at,
                    "chat_count": len(index_entries),
                    "chatroom_count": chatroom_count,
                    "single_chat_count": single_count,
                    "message_count": total_messages,
                    "image_count": total_images,
                    "message_type_counts": dict(type_totals),
                    "latest_message_time": latest_time,
                    "failed_chat_count": len(failures),
                    "text_messages_only": False,
                },
                "failures": failures,
                "chats": index_entries,
            }
            archive.writestr(
                "索引.json",
                json.dumps(index, ensure_ascii=False, indent=2),
            )
        temp_path.replace(final_path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise

    return {
        "path": str(final_path),
        "file_name": final_path.name,
        "chat_count": len(index_entries),
        "chatroom_count": chatroom_count,
        "single_chat_count": single_count,
        "message_count": total_messages,
        "image_count": total_images,
        "latest_message_time": latest_time,
        "failed_chat_count": len(failures),
        "size_bytes": final_path.stat().st_size,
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
    elif command == "export-all":
        print(json.dumps(export_all_chats(), ensure_ascii=False, indent=2))
    else:
        print("unknown command")
        raise SystemExit(2)
