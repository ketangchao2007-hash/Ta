import hashlib
import html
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


def _account_username_candidates(account_root):
    if account_root is None:
        return []
    name = Path(account_root).name
    candidates = [name]
    match = re.match(r"^(wxid_[A-Za-z0-9]+)_[0-9a-fA-F]{4,8}$", name)
    if match:
        candidates.insert(0, match.group(1))
    return list(dict.fromkeys(candidates))


def _find_image_file(account_root, username, local_md5, month, suffixes=None):
    if account_root is None or not local_md5 or not month:
        return None
    chat_hash = hashlib.md5(username.encode("utf-8")).hexdigest()
    image_dir = Path(account_root) / "msg" / "attach" / chat_hash / month / "Img"
    for suffix in (suffixes or ("_h.dat", ".dat", "_t.dat")):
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
    try:
        data, extension, image_meta = load_image(
            username,
            message,
            account_root=account_root,
            with_meta=True,
        )
    except (FileNotFoundError, image_decoder.ImageDecodeError) as exc:
        if isinstance(exc, FileNotFoundError):
            media["cached"] = False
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
            **image_meta,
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


def _strip_cdata(value):
    return re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", value or "", flags=re.S)


def _unescape_xml(value):
    return html.unescape(_strip_cdata(value)).strip()


def _tag_value(xml_text, tag):
    match = re.search(
        rf"<{re.escape(tag)}(?:\s[^>]*)?>(.*?)</{re.escape(tag)}>",
        xml_text or "",
        flags=re.S | re.I,
    )
    return _unescape_xml(match.group(1)) if match else ""


def _attr_value(text, name):
    match = re.search(rf'\b{re.escape(name)}="([^"]*)"', text or "", flags=re.I)
    return _unescape_xml(match.group(1)) if match else ""


def _xml_payload(text):
    start = (text or "").find("<")
    return text[start:] if start >= 0 else text or ""


def _compact_plain(value, limit=500):
    plain = re.sub(r"<[^>]+>", " ", value or "")
    plain = re.sub(r"\s+", " ", html.unescape(_strip_cdata(plain))).strip()
    return plain[:limit] + ("…" if len(plain) > limit else "")


def _summarize_refer_content(refer_type, raw_content):
    content = raw_content or ""
    text_type = str(refer_type or "0")
    if text_type == "1":
        return _compact_plain(content, 500) or "[文本]"
    if text_type == "3":
        return "[图片]"
    if text_type == "34":
        length_match = re.search(r'\bvoicelength="(\d+)"', content)
        seconds = max(1, round(int(length_match.group(1)) / 1000)) if length_match else 0
        return f"[语音] {seconds}秒" if seconds else "[语音]"
    if text_type == "43":
        return "[视频]"
    if text_type == "47":
        return "[表情]"
    if text_type == "48":
        label = _attr_value(content, "label") or _attr_value(content, "poiname")
        return f"[位置] {label}".strip()
    if text_type == "42":
        name = _attr_value(content, "nickname")
        return f"[名片] {name}".strip()
    if text_type == "49":
        return _summarize_appmsg(content)
    return {
        "0": "[消息]",
        "2": "[应用消息]",
        "5": "[链接]",
        "6": "[文件]",
        "8": "[表情]",
        "33": "[小程序]",
        "53": "[小程序]",
        "62": "[视频号]",
    }.get(text_type, _compact_plain(content, 300) or f"[消息类型:{text_type}]")


def _parse_app_message(xml_text):
    xml_text = _xml_payload(xml_text)
    app_block = _tag_value(xml_text, "appmsg") or xml_text
    subtype = _tag_value(app_block, "type") or ""
    title = _tag_value(app_block, "title")
    description = _tag_value(app_block, "des") or _tag_value(app_block, "desc")

    refer_block = _tag_value(app_block, "refermsg")
    if subtype == "57" or refer_block:
        refer_type = _tag_value(refer_block, "type") or "0"
        refer_sender = _tag_value(refer_block, "displayname") or _tag_value(refer_block, "chatusr")
        refer_raw = _tag_value(refer_block, "content")
        refer_summary = _summarize_refer_content(refer_type, refer_raw)
        reply = title or description or "[回复]"
        quote = {
            "sender": refer_sender or "未知",
            "username": _tag_value(refer_block, "chatusr"),
            "type": refer_type,
            "content": refer_summary if refer_type != "1" else refer_raw,
            "summary": refer_summary,
            "reply": reply,
            "timestamp": _fmt_time(_tag_value(refer_block, "createtime"))
            if _tag_value(refer_block, "createtime").isdigit()
            else _tag_value(refer_block, "createtime"),
        }
        return {
            "kind": "quote",
            "subtype": subtype or "57",
            "title": title,
            "reply": reply,
            "quote": quote,
            "summary": f"回复 {quote['sender']}：{quote['summary']}\n{reply}",
        }

    record_block = _tag_value(app_block, "recorditem")
    if subtype == "19" or record_block:
        record = _parse_recordinfo(record_block)
        record_title = record.get("title") or title or "聊天记录"
        record["title"] = record_title
        if not record.get("desc"):
            record["desc"] = description
        return {
            "kind": "forward",
            "subtype": subtype or "19",
            "title": record_title,
            "desc": record.get("desc") or description,
            "count": len(record.get("messages") or []),
            "messages": record.get("messages") or [],
            "summary": f"[聊天记录] {record_title}（{len(record.get('messages') or [])}条）",
        }

    label_map = {
        "5": ("链接", "[链接]"),
        "6": ("文件", "[文件]"),
        "33": ("小程序", "[小程序]"),
        "53": ("小程序", "[小程序]"),
        "62": ("视频号", "[视频号]"),
        "3": ("音乐", "[音乐]"),
        "4": ("视频", "[视频]"),
    }
    label, prefix = label_map.get(subtype, ("应用消息", "[应用消息]"))
    summary = f"{prefix} {title}".strip() if title else prefix
    if description and not title:
        summary += f" {_compact_plain(description, 160)}"
    return {
        "kind": "app",
        "subtype": subtype,
        "title": title,
        "desc": description,
        "type_label": label,
        "summary": summary,
    }


def _summarize_appmsg(xml_text):
    try:
        parsed = _parse_app_message(xml_text)
    except Exception:  # noqa: BLE001
        return _compact_plain(xml_text, 300) or "[应用消息]"
    return parsed.get("summary") or f"[{parsed.get('type_label') or '应用消息'}]"


def _parse_record_item(datatype, attrs, body, depth):
    sender = _tag_value(body, "sourcename") or "未知"
    message_time = _tag_value(body, "sourcetime")
    data_id = _attr_value(attrs, "dataid")
    data_desc = _tag_value(body, "datadesc") or _tag_value(body, "desc")
    data_title = _tag_value(body, "datatitle")
    data_fmt = _tag_value(body, "datafmt")
    data_size = _tag_value(body, "datasize") or _tag_value(body, "filesize")
    full_md5 = _tag_value(body, "fullmd5")

    type_name = "other"
    type_label = "其他"
    content = data_desc or data_title
    nested_record = None

    if datatype == "1":
        type_name, type_label = "text", "文本"
        content = data_desc
    elif datatype == "2":
        type_name, type_label = "image", "图片"
        content = data_desc or "[图片]"
    elif datatype == "3":
        type_name, type_label = "voice", "语音"
        duration = _tag_value(body, "duration")
        seconds = max(1, round(int(duration) / 1000)) if duration.isdigit() else 0
        content = f"[语音] {seconds}秒" if seconds else "[语音]"
    elif datatype == "4":
        type_name, type_label = "video", "视频"
        content = data_desc or "[视频]"
    elif datatype == "5":
        type_name, type_label = "link", "链接"
        link = _tag_value(body, "link")
        content = " · ".join(part for part in (data_title or "[链接]", data_desc, link) if part)
    elif datatype == "8":
        type_name, type_label = "file", "文件"
        size_note = f"（{int(data_size):,} 字节）" if data_size.isdigit() else ""
        format_note = f" · {data_fmt}" if data_fmt else ""
        content = f"[文件] {data_title or '未命名文件'}{size_note}{format_note}"
    elif datatype in ("17", "21"):
        type_name, type_label = "record", "聊天记录"
        nested_xml = _tag_value(body, "recordxml") or body
        nested_record = _parse_recordinfo(nested_xml, depth + 1)
        nested_title = nested_record.get("title") or data_title or "聊天记录"
        nested_messages = nested_record.get("messages") or []
        if nested_messages:
            content = f"[聊天记录] {nested_title}（{len(nested_messages)}条）"
        else:
            nested_summary = nested_record.get("desc") or data_desc
            content = f"[聊天记录] {nested_title}"
            if nested_summary:
                content += f"：{nested_summary}"
    elif datatype == "19":
        type_name, type_label = "miniapp", "小程序"
        content = f"[小程序] {data_title or data_desc or '小程序'}"
    elif datatype == "22":
        type_name, type_label = "channels", "视频号"
        content = f"[视频号] {data_title or ''} {data_desc or ''}".strip()
    elif datatype in ("29", "32"):
        type_name, type_label = "music", "音乐"
        content = f"[音乐] {data_title or ''} - {data_desc or ''}".strip(" -")
    elif datatype == "37":
        type_name, type_label = "emoji", "表情"
        emoji_md5 = _tag_value(body, "md5")
        content = f"[表情]{' ' + emoji_md5 if emoji_md5 else ''}"
    else:
        content = data_desc or data_title or f"[消息类型:{datatype}]"

    item = {
        "sender": sender,
        "timestamp": message_time,
        "type": type_name,
        "type_label": type_label,
        "content": _compact_plain(content, 1200),
        "data_id": data_id,
    }
    if full_md5:
        item["md5"] = full_md5
    if nested_record is not None:
        item["record"] = nested_record
    return item


def _parse_recordinfo(text, depth=0):
    root = _unescape_xml(text)
    start = root.lower().find("<recordinfo")
    if start >= 0:
        root = root[start:]
    title = _tag_value(root, "title")
    desc = _tag_value(root, "desc") or _tag_value(root, "info")
    messages = []
    if depth < 4:
        for match in re.finditer(r"<dataitem\b([^>]*)>(.*?)</dataitem>", root, flags=re.S | re.I):
            attrs, body = match.groups()
            datatype = _attr_value(attrs, "datatype") or "0"
            try:
                messages.append(_parse_record_item(datatype, attrs, body, depth))
            except Exception:  # noqa: BLE001
                fallback = _compact_plain(body, 500) or f"[消息类型:{datatype}]"
                messages.append(
                    {
                        "sender": _tag_value(body, "sourcename") or "未知",
                        "timestamp": _tag_value(body, "sourcetime"),
                        "type": "other",
                        "type_label": "其他",
                        "content": fallback,
                        "data_id": _attr_value(attrs, "dataid"),
                    }
                )
    return {"title": title, "desc": desc, "messages": messages}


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
    self_username_candidates = set(_account_username_candidates(account_root))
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
            if self_rowid is None and row["user_name"] in self_username_candidates:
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
            app_info = None
            if base_type == 3:
                image_media = _image_metadata_from_row(
                    row,
                    columns,
                    account_root,
                    username,
                    timestamp,
                )
            elif base_type == 49:
                raw = row["message_content"] if "message_content" in columns else None
                if raw is None and "compress_content" in columns:
                    raw = row["compress_content"]
                app_xml = _decode_text(_decompress(raw)) if raw is not None else ""
                try:
                    app_info = _parse_app_message(app_xml)
                except Exception:  # noqa: BLE001
                    app_info = None
                if app_info is not None:
                    app_kind = app_info.get("kind")
                    if app_kind == "quote":
                        message_type = "quote"
                        type_label = "引用消息"
                        content = app_info.get("summary") or "[引用消息]"
                    elif app_kind == "forward":
                        message_type = "forward"
                        type_label = "聊天记录"
                        content = app_info.get("summary") or "[聊天记录]"
                    else:
                        message_type = "app"
                        type_label = app_info.get("type_label") or "应用消息"
                        content = app_info.get("summary") or placeholder

            sender_id = row["real_sender_id"] if "real_sender_id" in columns else None
            sender_username = rowid_to_name.get(sender_id, "")
            is_self = sender_id == self_rowid

            prefix_match = re.match(r"^([^\s:]+):\n", content) if base_type == 1 else None
            if is_chatroom and prefix_match:
                prefix_username = prefix_match.group(1)
                if (
                    prefix_username.startswith("wxid_")
                    or prefix_username == sender_username
                    or prefix_username in rowid_to_name.values()
                ):
                    sender_username = prefix_username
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
            if app_info is not None:
                entry["app_subtype"] = str(app_info.get("subtype") or "")
                if app_info.get("kind") == "quote":
                    entry["quote"] = app_info.get("quote") or {}
                elif app_info.get("kind") == "forward":
                    entry["forward"] = {
                        "title": app_info.get("title") or "聊天记录",
                        "desc": app_info.get("desc") or "",
                        "count": int(app_info.get("count") or 0),
                        "messages": app_info.get("messages") or [],
                    }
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


_VIEWABLE_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def load_image(username, message, account_root=None, with_meta=False):
    """Decode one image message, falling back to its JPEG thumbnail when needed."""
    media = message.get("media") if isinstance(message, dict) else None
    if not isinstance(media, dict) or media.get("kind") != "image":
        raise RuntimeError("这条消息不是图片")
    local_md5 = str(media.get("local_md5") or media.get("original_md5") or "")
    account_root = account_root if account_root is not None else _media_account_root()
    month = str(message.get("timestamp") or "")[:7]
    image_path = _find_image_file(
        account_root,
        username,
        local_md5,
        month,
    )
    if image_path is None:
        raise FileNotFoundError("本机没有这张图片的缓存文件")
    primary_data = None
    primary_extension = ""
    primary_error = None
    primary_original_extension = ""
    converted_from_wxgf = False
    wxgf_error = None
    if image_path is not None:
        try:
            primary_data, primary_extension = image_decoder.decode_dat(
                image_path,
                account_root,
                IMAGE_KEY_FILE,
            )
            primary_original_extension = primary_extension
        except image_decoder.ImageDecodeError as exc:
            primary_error = exc
    if primary_data is not None and primary_extension.lower() == ".wxgf":
        try:
            primary_data, primary_extension = image_decoder.decode_wxgf(primary_data)
            converted_from_wxgf = True
        except image_decoder.ImageDecodeError as exc:
            wxgf_error = exc
    if primary_data is not None and primary_extension.lower() in _VIEWABLE_IMAGE_EXTENSIONS:
        if with_meta:
            return primary_data, primary_extension, {
                "variant": "thumbnail" if image_path.name.endswith("_t.dat") else "original",
                "original_format": "wxgf" if converted_from_wxgf else primary_extension.lstrip("."),
                "decoded_from_wxgf": converted_from_wxgf,
            }
        return primary_data, primary_extension

    thumbnail_path = _find_image_file(
        account_root,
        username,
        local_md5,
        month,
        suffixes=("_t.dat",),
    )
    if thumbnail_path is not None and thumbnail_path != image_path:
        try:
            thumb_data, thumb_extension = image_decoder.decode_dat(
                thumbnail_path,
                account_root,
                IMAGE_KEY_FILE,
            )
        except image_decoder.ImageDecodeError:
            thumb_data, thumb_extension = None, ""
        if thumb_data is not None and thumb_extension.lower() in _VIEWABLE_IMAGE_EXTENSIONS:
            if with_meta:
                meta = {
                    "variant": "thumbnail",
                    "original_format": (primary_original_extension or primary_extension or ".bin").lstrip("."),
                    "fallback": True,
                }
                if wxgf_error is not None:
                    meta["fallback_reason"] = str(wxgf_error)
                return thumb_data, thumb_extension, meta
            return thumb_data, thumb_extension

    if primary_data is not None:
        if with_meta:
            return primary_data, primary_extension, {
                "variant": "thumbnail" if image_path.name.endswith("_t.dat") else "original",
                "original_format": (primary_original_extension or primary_extension).lstrip("."),
                "decoded_from_wxgf": converted_from_wxgf,
            }
        return primary_data, primary_extension
    if primary_error is not None:
        raise primary_error
    raise image_decoder.ImageDecodeError("无法解码该图片")


def export_all_chats(progress=None, include_images=True):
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
            total_chats = len(chats)
            for chat_index, summary in enumerate(chats, start=1):
                username = summary["username"]
                if progress is not None:
                    try:
                        progress(
                            f"正在导出 {chat_index}/{total_chats}："
                            f"{summary.get('display_name') or username}  "
                            f"已导出 {len(index_entries)} 个会话、{total_images} 张图片"
                        )
                    except Exception:  # noqa: BLE001
                        pass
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
                if include_images:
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

    if progress is not None:
        try:
            progress(
                f"全部导出完成：{len(index_entries)} 个会话、"
                f"{total_images} 张图片、{total_messages:,} 条消息"
            )
        except Exception:  # noqa: BLE001
            pass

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
