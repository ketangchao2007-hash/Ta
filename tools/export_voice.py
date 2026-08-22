import hashlib
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def main():
    if len(sys.argv) < 4:
        print("usage: export_voice.py <decrypted_message_dir> <username> <output_dir>")
        raise SystemExit(2)

    message_dir = Path(sys.argv[1])
    username = sys.argv[2]
    output_dir = Path(sys.argv[3])

    media_db = message_dir / "media_0.db"
    if not media_db.exists():
        raise RuntimeError(f"找不到媒体数据库：{media_db}")

    voice_dir = output_dir / "语音文件"
    voice_dir.mkdir(parents=True, exist_ok=True)

    table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()

    # 先收集每个消息库里该会话的语音消息：local_id -> sender
    voice_sender = {}
    for db_path in sorted(message_dir.glob("message_[0-9].db")):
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

        rowid_to_name = {}
        self_rowid = None
        for row in conn.execute("select rowid, user_name, is_session from Name2Id"):
            rowid_to_name[row["rowid"]] = row["user_name"]
            if row["is_session"] == 0:
                self_rowid = row["rowid"]

        for row in conn.execute(
            f'select local_id, create_time, real_sender_id from "{table}" where (local_type & 65535) = 34'
        ):
            sender_id = row["real_sender_id"]
            if sender_id == self_rowid:
                sender = "我"
            else:
                sender = rowid_to_name.get(sender_id, "对方")
            voice_sender[(row["local_id"], row["create_time"])] = sender
        conn.close()

    media = sqlite3.connect(media_db)
    media.row_factory = sqlite3.Row

    chat_name_id = None
    for row in media.execute("select rowid, user_name from Name2Id"):
        if row["user_name"] == username:
            chat_name_id = row["rowid"]
            break
    if chat_name_id is None:
        raise RuntimeError(f"在语音数据库中找不到会话：{username}")

    rows = media.execute(
        "select local_id, create_time, svr_id, voice_data from VoiceInfo "
        "where chat_name_id = ? order by create_time, local_id",
        (chat_name_id,),
    ).fetchall()

    exported = []
    for row in rows:
        data = row["voice_data"]
        if not data:
            continue
        try:
            ts = int(row["create_time"])
            stamp = datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")
        except Exception:
            stamp = "unknown"
        sender = voice_sender.get((row["local_id"], row["create_time"]), "未知")
        safe_sender = sender.replace("wxid_", "").replace("@chatroom", "")
        filename = f"{stamp}_{row['local_id']}_{row['svr_id']}_{safe_sender}.silk"
        path = voice_dir / filename
        path.write_bytes(data)
        exported.append(
            {
                "filename": filename,
                "local_id": row["local_id"],
                "svr_id": row["svr_id"],
                "create_time": row["create_time"],
                "sender": sender,
                "size": len(data),
                "path": str(path),
            }
        )

    index_path = output_dir / "语音索引.json"
    index_path.write_text(
        json.dumps(
            {
                "username": username,
                "total": len(exported),
                "files": exported,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print(json.dumps({"exported": len(exported), "index": str(index_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
