"""Local SQLite storage for Ta chat messages and user-managed memories."""

import json
import hashlib
import sqlite3
import re
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class TaDatabase:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self):
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sender TEXT NOT NULL,
                    content TEXT NOT NULL,
                    timestamp TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_messages_timestamp
                    ON messages(timestamp, id);
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '其他',
                    importance INTEGER NOT NULL DEFAULT 3,
                    source TEXT NOT NULL DEFAULT 'manual',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    last_used_at TEXT,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_importance
                    ON memories(importance DESC, updated_at DESC);
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_conversation_created
                    ON conversation_messages(created_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS knowledge_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    slug TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    path TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'upload',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_knowledge_updated
                    ON knowledge_notes(updated_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS knowledge_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    from_slug TEXT NOT NULL,
                    to_slug TEXT NOT NULL,
                    relation TEXT NOT NULL DEFAULT 'mentions',
                    UNIQUE(from_slug, to_slug, relation)
                );
                CREATE INDEX IF NOT EXISTS idx_knowledge_links_from
                    ON knowledge_links(from_slug);
                CREATE TABLE IF NOT EXISTS calendar_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '其他',
                    start_at TEXT NOT NULL,
                    end_at TEXT,
                    completed INTEGER NOT NULL DEFAULT 0,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_calendar_events_start
                    ON calendar_events(start_at, id);
                CREATE TABLE IF NOT EXISTS todos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    due_date TEXT,
                    priority INTEGER NOT NULL DEFAULT 2,
                    completed INTEGER NOT NULL DEFAULT 0,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_todos_status_due
                    ON todos(completed, due_date, priority DESC, id DESC);
                CREATE TABLE IF NOT EXISTS daily_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_date TEXT NOT NULL UNIQUE,
                    content TEXT NOT NULL,
                    mood TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memory_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '其他',
                    importance INTEGER NOT NULL DEFAULT 3,
                    confidence REAL NOT NULL DEFAULT 0.8,
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memory_candidates_status
                    ON memory_candidates(status, created_at DESC);
                CREATE TABLE IF NOT EXISTS personal_inbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL DEFAULT 'manual',
                    kind TEXT NOT NULL DEFAULT 'note',
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '其他',
                    importance INTEGER NOT NULL DEFAULT 3,
                    sensitivity TEXT NOT NULL DEFAULT 'normal',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    memory_id INTEGER,
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_personal_inbox_status
                    ON personal_inbox(status, created_at DESC);
                CREATE TABLE IF NOT EXISTS proactive_notification_log (
                    notice_key TEXT PRIMARY KEY,
                    sent_at TEXT NOT NULL
                );
                """
            )
            memory_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(memories)")
            }
            migrations = {
                "source": "TEXT NOT NULL DEFAULT 'manual'",
                "confidence": "REAL NOT NULL DEFAULT 1.0",
                "last_used_at": "TEXT",
                "use_count": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, definition in migrations.items():
                if name not in memory_columns:
                    connection.execute(
                        f"ALTER TABLE memories ADD COLUMN {name} {definition}"
                    )

    @staticmethod
    def _local_now():
        return datetime.now().astimezone().isoformat(timespec="seconds")

    @staticmethod
    def _validate_date(value, label="日期"):
        text = str(value or "").strip()
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"{label}格式应为 YYYY-MM-DD") from exc
        return text

    @staticmethod
    def _validate_datetime(value, label="时间"):
        text = str(value or "").strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{label}格式无效") from exc
        if len(text) not in {16, 19}:
            raise ValueError(f"{label}格式应为 YYYY-MM-DDTHH:MM")
        return parsed, text

    @staticmethod
    def _clean_title(value, label="标题"):
        title = str(value or "").strip()
        if not title:
            raise ValueError(f"{label}不能为空")
        return title[:160]

    def message_count(self):
        with closing(self._connect()) as connection, connection:
            return int(connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0])

    def replace_messages(self, messages, meta):
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM messages")
            connection.executemany(
                "INSERT INTO messages(sender, content, timestamp) VALUES (?, ?, ?)",
                [
                    (
                        str(message.get("sender") or ""),
                        str(message.get("content") or ""),
                        str(message.get("timestamp") or ""),
                    )
                    for message in messages
                    if message.get("sender") and message.get("content")
                ],
            )
            connection.execute("DELETE FROM meta")
            for key in ("persona_name", "my_name"):
                value = str(meta.get(key) or "")
                if value:
                    connection.execute(
                        "INSERT INTO meta(key, value) VALUES (?, ?)",
                        (key, value),
                    )

    def load_chat_log(self):
        with closing(self._connect()) as connection, connection:
            meta = {
                row["key"]: row["value"]
                for row in connection.execute("SELECT key, value FROM meta")
            }
            messages = [
                {
                    "sender": row["sender"],
                    "content": row["content"],
                    "timestamp": row["timestamp"],
                }
                for row in connection.execute(
                    "SELECT sender, content, timestamp FROM messages ORDER BY timestamp, id"
                )
            ]
        return {"meta": meta, "messages": messages}

    def add_memory(
        self,
        content,
        category="其他",
        importance=3,
        source="manual",
        confidence=1.0,
    ):
        text = str(content or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空")
        category = str(category or "其他").strip()[:30] or "其他"
        source = str(source or "manual").strip()[:30] or "manual"
        try:
            importance = max(1, min(5, int(importance)))
        except (TypeError, ValueError):
            importance = 3
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence = 1.0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO memories(
                    content, category, importance, source, confidence, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (text, category, importance, source, confidence, now, now),
            )
            memory_id = int(cursor.lastrowid)
        return self.get_memory(memory_id)

    def get_memory(self, memory_id):
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT id, content, category, importance, source, confidence,
                       last_used_at, use_count, created_at, updated_at
                FROM memories WHERE id = ?
                """,
                (int(memory_id),),
            ).fetchone()
        return dict(row) if row else None

    def update_memory(self, memory_id, content, category="其他", importance=3):
        text = str(content or "").strip()
        if not text:
            raise ValueError("记忆内容不能为空")
        category = str(category or "其他").strip()[:30] or "其他"
        try:
            importance = max(1, min(5, int(importance)))
        except (TypeError, ValueError):
            importance = 3
        now = self._local_now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE memories
                SET content = ?, category = ?, importance = ?, updated_at = ?
                WHERE id = ?
                """,
                (text, category, importance, now, int(memory_id)),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_memory(memory_id)

    def list_memories(self, limit=50):
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, content, category, importance, source, confidence,
                       last_used_at, use_count, created_at, updated_at
                FROM memories
                ORDER BY importance DESC, confidence DESC, updated_at DESC, id DESC
                LIMIT ?
                """,
                (max(1, min(500, int(limit))),),
            )
            return [dict(row) for row in rows]

    def retrieve_memories(self, query="", limit=20):
        memories = self.list_memories(500)
        if not memories:
            return []
        text = str(query or "").strip().lower()
        terms = self._search_terms(text)
        for chunk in re.findall(r"[\u4e00-\u9fff]{2,}", text):
            for index in range(len(chunk) - 1):
                term = chunk[index:index + 2]
                if term not in terms:
                    terms.append(term)
        terms = terms[:24]
        if not terms:
            return memories[: max(1, min(50, int(limit)))]

        scored = []
        for memory in memories:
            haystack = f"{memory['content']} {memory['category']}".lower()
            matches = sum(1 for term in terms if term and term in haystack)
            if matches == 0:
                continue
            score = matches * 8 + int(memory["importance"]) * 2
            score += float(memory["confidence"] or 0)
            scored.append((score, memory))
        scored.sort(key=lambda item: (item[0], item[1]["updated_at"]), reverse=True)
        selected = [memory for _, memory in scored[: max(1, min(50, int(limit)))]]
        if selected:
            now = self._local_now()
            ids = [int(memory["id"]) for memory in selected]
            placeholders = ",".join("?" for _ in ids)
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    f"""
                    UPDATE memories
                    SET last_used_at = ?, use_count = use_count + 1
                    WHERE id IN ({placeholders})
                    """,
                    [now, *ids],
                )
        return selected

    def delete_memory(self, memory_id):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "DELETE FROM memories WHERE id = ?",
                (int(memory_id),),
            )
            return cursor.rowcount > 0

    def recent_conversation(self, limit=40):
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT role, content, created_at
                FROM conversation_messages
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (max(1, min(100, int(limit))),),
            )
            return [dict(row) for row in reversed(rows.fetchall())]

    def replace_memory_candidates(self, candidates):
        now = self._local_now()
        known = {
            str(memory["content"]).strip().casefold()
            for memory in self.list_memories(500)
        }
        batch = set()
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM memory_candidates WHERE status = 'pending'")
            for candidate in candidates[:12]:
                content = str(candidate.get("content") or "").strip()[:1000]
                if not content:
                    continue
                normalized = content.casefold()
                if normalized in known or normalized in batch:
                    continue
                batch.add(normalized)
                category = str(candidate.get("category") or "其他").strip()[:30] or "其他"
                try:
                    importance = max(1, min(5, int(candidate.get("importance") or 3)))
                except (TypeError, ValueError):
                    importance = 3
                try:
                    confidence = max(
                        0.0,
                        min(1.0, float(candidate.get("confidence") or 0.8)),
                    )
                except (TypeError, ValueError):
                    confidence = 0.8
                reason = str(candidate.get("reason") or "").strip()[:500]
                connection.execute(
                    """
                    INSERT INTO memory_candidates(
                        content, category, importance, confidence, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (content, category, importance, confidence, reason, now),
                )
        return self.list_memory_candidates()

    def list_memory_candidates(self, limit=20):
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, content, category, importance, confidence, reason, created_at
                FROM memory_candidates
                WHERE status = 'pending'
                ORDER BY importance DESC, confidence DESC, id ASC
                LIMIT ?
                """,
                (max(1, min(50, int(limit))),),
            )
            return [dict(row) for row in rows]

    def accept_memory_candidate(self, candidate_id):
        candidate_id = int(candidate_id)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT content, category, importance, confidence
                FROM memory_candidates
                WHERE id = ? AND status = 'pending'
                """,
                (candidate_id,),
            ).fetchone()
        if not row:
            return None
        normalized = str(row["content"]).strip().casefold()
        existing = next(
            (
                memory
                for memory in self.list_memories(500)
                if str(memory["content"]).strip().casefold() == normalized
            ),
            None,
        )
        if existing:
            with closing(self._connect()) as connection, connection:
                connection.execute(
                    "DELETE FROM memory_candidates WHERE id = ?",
                    (candidate_id,),
                )
            return existing
        memory = self.add_memory(
            row["content"],
            row["category"],
            row["importance"],
            source="ai_review",
            confidence=row["confidence"],
        )
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "DELETE FROM memory_candidates WHERE id = ?",
                (candidate_id,),
            )
        return memory

    def reject_memory_candidate(self, candidate_id):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "DELETE FROM memory_candidates WHERE id = ?",
                (int(candidate_id),),
            )
            return cursor.rowcount > 0

    def add_personal_inbox(
        self,
        content,
        source="manual",
        kind="note",
        title="",
        category="其他",
        importance=3,
        sensitivity="normal",
        metadata=None,
    ):
        text = str(content or "").replace("\x00", "").strip()[:20000]
        if not text:
            raise ValueError("个人信息内容不能为空")
        source = str(source or "manual").strip()[:40] or "manual"
        kind = str(kind or "note").strip()[:40] or "note"
        title = str(title or "").strip()[:160]
        category = str(category or "其他").strip()[:30] or "其他"
        sensitivity = str(sensitivity or "normal").strip()[:20] or "normal"
        try:
            importance = max(1, min(5, int(importance)))
        except (TypeError, ValueError):
            importance = 3
        metadata_json = json.dumps(metadata or {}, ensure_ascii=False)[:8000]
        now = self._local_now()
        with closing(self._connect()) as connection, connection:
            existing = connection.execute(
                """
                SELECT id FROM personal_inbox
                WHERE status = 'pending' AND source = ? AND content = ?
                ORDER BY id DESC LIMIT 1
                """,
                (source, text),
            ).fetchone()
            if existing:
                return self.get_personal_inbox_item(existing["id"])
            cursor = connection.execute(
                """
                INSERT INTO personal_inbox(
                    source, kind, title, content, category, importance,
                    sensitivity, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    kind,
                    title,
                    text,
                    category,
                    importance,
                    sensitivity,
                    metadata_json,
                    now,
                ),
            )
            item_id = int(cursor.lastrowid)
        return self.get_personal_inbox_item(item_id)

    def get_personal_inbox_item(self, item_id):
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT id, source, kind, title, content, category, importance,
                       sensitivity, metadata_json, status, memory_id,
                       created_at, reviewed_at
                FROM personal_inbox WHERE id = ?
                """,
                (int(item_id),),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
        except json.JSONDecodeError:
            item["metadata"] = {}
        return item

    def list_personal_inbox(self, status="pending", limit=100):
        status = str(status or "pending").strip()[:20]
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, source, kind, title, content, category, importance,
                       sensitivity, metadata_json, status, memory_id,
                       created_at, reviewed_at
                FROM personal_inbox
                WHERE status = ?
                ORDER BY importance DESC, created_at DESC, id DESC
                LIMIT ?
                """,
                (status, max(1, min(300, int(limit)))),
            )
            items = []
            for row in rows:
                item = dict(row)
                try:
                    item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
                except json.JSONDecodeError:
                    item["metadata"] = {}
                items.append(item)
            return items

    def accept_personal_inbox_item(self, item_id, category=None, importance=None):
        item = self.get_personal_inbox_item(item_id)
        if not item or item["status"] != "pending":
            return None
        selected_category = str(category or item["category"] or "其他").strip()[:30] or "其他"
        try:
            selected_importance = max(
                1,
                min(5, int(importance if importance is not None else item["importance"])),
            )
        except (TypeError, ValueError):
            selected_importance = int(item["importance"])
        normalized = str(item["content"]).strip().casefold()
        existing = next(
            (
                memory
                for memory in self.list_memories(500)
                if str(memory["content"]).strip().casefold() == normalized
            ),
            None,
        )
        memory = existing or self.add_memory(
            item["content"],
            selected_category,
            selected_importance,
            source=f"inbox:{item['source']}"[:30],
            confidence=0.85 if item["sensitivity"] == "normal" else 0.7,
        )
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                UPDATE personal_inbox
                SET status = 'accepted', category = ?, importance = ?,
                    memory_id = ?, reviewed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (
                    selected_category,
                    selected_importance,
                    int(memory["id"]),
                    self._local_now(),
                    int(item_id),
                ),
            )
        return memory

    def reject_personal_inbox_item(self, item_id):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE personal_inbox
                SET status = 'rejected', reviewed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (self._local_now(), int(item_id)),
            )
            return cursor.rowcount > 0

    def personal_profile(self):
        memories = self.list_memories(500)
        category_counts = {}
        source_counts = {}
        for memory in memories:
            category = str(memory["category"] or "其他")
            source = str(memory["source"] or "manual")
            category_counts[category] = category_counts.get(category, 0) + 1
            source_counts[source] = source_counts.get(source, 0) + 1
        top_categories = sorted(
            category_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:8]
        profile_basis = "\n".join(
            f"{memory['id']}:{memory['updated_at']}:{memory['content']}"
            for memory in sorted(memories, key=lambda item: int(item["id"]))
        )
        version = hashlib.sha256(profile_basis.encode("utf-8")).hexdigest()[:12]
        latest = max(
            (str(memory["updated_at"] or "") for memory in memories),
            default="",
        )
        category_text = "、".join(f"{name} {count}" for name, count in top_categories)
        summary = (
            f"当前个人画像由 {len(memories)} 条已确认长期记忆构成。"
            + (f" 主要覆盖：{category_text}。" if category_text else "")
            + " 该画像是可审阅的规则快照，不会自动修改模型权重。"
        )
        return {
            "version": version,
            "memory_count": len(memories),
            "last_updated": latest,
            "categories": [
                {"name": name, "count": count} for name, count in top_categories
            ],
            "sources": [
                {"name": name, "count": count}
                for name, count in sorted(
                    source_counts.items(),
                    key=lambda item: (-item[1], item[0]),
                )
            ],
            "summary": summary,
        }

    @staticmethod
    def _search_terms(query):
        terms = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", str(query or "").lower())
        unique = []
        for term in terms:
            if term not in unique:
                unique.append(term)
        return unique[:8]

    def store_conversation_turn(self, user_content, assistant_content):
        now = self._local_now()
        rows = [
            ("user", str(user_content or "").strip(), now),
            ("assistant", str(assistant_content or "").strip(), now),
        ]
        rows = [row for row in rows if row[1]]
        if not rows:
            return
        with closing(self._connect()) as connection, connection:
            connection.executemany(
                "INSERT INTO conversation_messages(role, content, created_at) VALUES (?, ?, ?)",
                rows,
            )

    def search_conversation(self, query, limit=8):
        terms = self._search_terms(query)
        if not terms:
            return []
        where = " OR ".join("lower(content) LIKE ?" for _ in terms)
        values = [f"%{term}%" for term in terms]
        values.append(max(1, min(50, int(limit))))
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"""
                SELECT role, content, created_at
                FROM conversation_messages
                WHERE {where}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                values,
            )
            return [dict(row) for row in rows]

    def conversation_for_date(self, date_value, max_chars=12000):
        date_value = self._validate_date(date_value)
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT role, content, created_at
                FROM conversation_messages
                WHERE substr(created_at, 1, 10) = ?
                ORDER BY created_at ASC, id ASC
                """,
                (date_value,),
            )
            messages = []
            used_chars = 0
            for row in rows:
                content = str(row["content"] or "").strip()
                if not content:
                    continue
                remaining = max_chars - used_chars
                if remaining <= 0:
                    break
                if len(content) > remaining:
                    content = content[:remaining] + "…"
                messages.append(
                    {
                        "role": row["role"],
                        "content": content,
                        "created_at": row["created_at"],
                    }
                )
                used_chars += len(content)
            return messages

    def upsert_note(self, slug, title, path, content, tags="", source="upload"):
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tags = str(tags or "").strip()
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO knowledge_notes(slug, title, path, content, tags, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    title = excluded.title,
                    path = excluded.path,
                    content = excluded.content,
                    tags = excluded.tags,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (slug, title, path, content, tags, source, now, now),
            )

    def replace_note_links(self, from_slug, to_slugs):
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "DELETE FROM knowledge_links WHERE from_slug = ?",
                (from_slug,),
            )
            connection.executemany(
                """
                INSERT OR IGNORE INTO knowledge_links(from_slug, to_slug, relation)
                VALUES (?, ?, 'wikilink')
                """,
                [(from_slug, target) for target in set(to_slugs) if target and target != from_slug],
            )

    def list_notes(self, limit=200):
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, slug, title, path, content, tags, source, created_at, updated_at
                FROM knowledge_notes
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (max(1, min(2000, int(limit))),),
            )
            return [dict(row) for row in rows]

    def delete_note(self, slug):
        with closing(self._connect()) as connection, connection:
            connection.execute("DELETE FROM knowledge_links WHERE from_slug = ? OR to_slug = ?", (slug, slug))
            cursor = connection.execute("DELETE FROM knowledge_notes WHERE slug = ?", (slug,))
            return cursor.rowcount > 0

    def search_notes(self, query, limit=6):
        terms = self._search_terms(query)
        if not terms:
            return []
        where = " OR ".join("(lower(title) LIKE ? OR lower(content) LIKE ?)" for _ in terms)
        values = []
        for term in terms:
            values.extend([f"%{term}%", f"%{term}%"])
        values.append(max(1, min(30, int(limit))))
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                f"""
                SELECT slug, title, content, tags, updated_at
                FROM knowledge_notes
                WHERE {where}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                values,
            )
            return [dict(row) for row in rows]

    def save_event(self, data):
        title = self._clean_title(data.get("title"), "日程标题")
        notes = str(data.get("notes") or "").strip()[:4000]
        category = str(data.get("category") or "其他").strip()[:30] or "其他"
        start_at = str(data.get("start_at") or "").strip()
        start_dt, start_at = self._validate_datetime(start_at, "开始时间")
        end_at = str(data.get("end_at") or "").strip() or None
        if end_at:
            end_dt, end_at = self._validate_datetime(end_at, "结束时间")
            if end_dt < start_dt:
                raise ValueError("结束时间不能早于开始时间")
        now = self._local_now()
        event_id = data.get("id")
        with closing(self._connect()) as connection, connection:
            if event_id:
                cursor = connection.execute(
                    """
                    UPDATE calendar_events
                    SET title = ?, notes = ?, category = ?, start_at = ?, end_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (title, notes, category, start_at, end_at, now, int(event_id)),
                )
                if cursor.rowcount == 0:
                    raise ValueError("日程不存在")
                event_id = int(event_id)
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO calendar_events(
                        title, notes, category, start_at, end_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (title, notes, category, start_at, end_at, now, now),
                )
                event_id = int(cursor.lastrowid)
        return self.get_event(event_id)

    def get_event(self, event_id):
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT id, title, notes, category, start_at, end_at,
                       completed, completed_at, created_at, updated_at
                FROM calendar_events WHERE id = ?
                """,
                (int(event_id),),
            ).fetchone()
        return dict(row) if row else None

    def list_events_for_date(self, date_value):
        date_value = self._validate_date(date_value)
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, title, notes, category, start_at, end_at,
                       completed, completed_at, created_at, updated_at
                FROM calendar_events
                WHERE substr(start_at, 1, 10) = ?
                ORDER BY start_at ASC, id ASC
                """,
                (date_value,),
            )
            return [dict(row) for row in rows]

    def toggle_event(self, event_id, completed):
        now = self._local_now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE calendar_events
                SET completed = ?, completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if completed else 0, now if completed else None, now, int(event_id)),
            )
            return cursor.rowcount > 0

    def delete_event(self, event_id):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "DELETE FROM calendar_events WHERE id = ?",
                (int(event_id),),
            )
            return cursor.rowcount > 0

    def save_todo(self, data):
        title = self._clean_title(data.get("title"), "待办标题")
        notes = str(data.get("notes") or "").strip()[:4000]
        due_date = str(data.get("due_date") or "").strip() or None
        if due_date:
            due_date = self._validate_date(due_date, "截止日期")
        try:
            priority = max(1, min(3, int(data.get("priority") or 2)))
        except (TypeError, ValueError):
            priority = 2
        now = self._local_now()
        todo_id = data.get("id")
        with closing(self._connect()) as connection, connection:
            if todo_id:
                cursor = connection.execute(
                    """
                    UPDATE todos
                    SET title = ?, notes = ?, due_date = ?, priority = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (title, notes, due_date, priority, now, int(todo_id)),
                )
                if cursor.rowcount == 0:
                    raise ValueError("待办不存在")
                todo_id = int(todo_id)
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO todos(
                        title, notes, due_date, priority, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (title, notes, due_date, priority, now, now),
                )
                todo_id = int(cursor.lastrowid)
        return self.get_todo(todo_id)

    def get_todo(self, todo_id):
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT id, title, notes, due_date, priority, completed,
                       completed_at, created_at, updated_at
                FROM todos WHERE id = ?
                """,
                (int(todo_id),),
            ).fetchone()
        return dict(row) if row else None

    def list_todos(self, limit=500):
        with closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT id, title, notes, due_date, priority, completed,
                       completed_at, created_at, updated_at
                FROM todos
                ORDER BY completed ASC,
                         CASE WHEN due_date IS NULL THEN 1 ELSE 0 END,
                         due_date ASC,
                         priority DESC,
                         id DESC
                LIMIT ?
                """,
                (max(1, min(1000, int(limit))),),
            )
            return [dict(row) for row in rows]

    def toggle_todo(self, todo_id, completed):
        now = self._local_now()
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                UPDATE todos
                SET completed = ?, completed_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if completed else 0, now if completed else None, now, int(todo_id)),
            )
            return cursor.rowcount > 0

    def delete_todo(self, todo_id):
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "DELETE FROM todos WHERE id = ?",
                (int(todo_id),),
            )
            return cursor.rowcount > 0

    def save_daily_report(self, date_value, content, mood=""):
        date_value = self._validate_date(date_value)
        content = str(content or "").strip()
        if len(content) > 50000:
            raise ValueError("日报内容过长")
        mood = str(mood or "").strip()[:30]
        now = self._local_now()
        with closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO daily_reports(report_date, content, mood, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(report_date) DO UPDATE SET
                    content = excluded.content,
                    mood = excluded.mood,
                    updated_at = excluded.updated_at
                """,
                (date_value, content, mood, now, now),
            )
        return self.get_daily_report(date_value)

    def get_daily_report(self, date_value):
        date_value = self._validate_date(date_value)
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                """
                SELECT id, report_date, content, mood, created_at, updated_at
                FROM daily_reports WHERE report_date = ?
                """,
                (date_value,),
            ).fetchone()
        return dict(row) if row else None

    def planner_snapshot(self, date_value):
        date_value = self._validate_date(date_value)
        events = self.list_events_for_date(date_value)
        todos = self.list_todos()
        completed_today = [
            todo
            for todo in todos
            if todo["completed"] and str(todo["completed_at"] or "").startswith(date_value)
        ]
        pending = [todo for todo in todos if not todo["completed"]]
        with closing(self._connect()) as connection, connection:
            conversation_turns = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM conversation_messages
                    WHERE role = 'user' AND substr(created_at, 1, 10) = ?
                    """,
                    (date_value,),
                ).fetchone()[0]
            )
        return {
            "date": date_value,
            "events": events,
            "todos": todos,
            "report": self.get_daily_report(date_value),
            "summary": {
                "event_count": len(events),
                "event_completed": sum(1 for event in events if event["completed"]),
                "todo_pending": len(pending),
                "todo_completed_today": len(completed_today),
                "conversation_turns": conversation_turns,
            },
        }

    def daily_report_draft(self, date_value):
        snapshot = self.planner_snapshot(date_value)
        date_value = snapshot["date"]
        events = snapshot["events"]
        todos = snapshot["todos"]
        completed_today = [
            todo
            for todo in todos
            if todo["completed"] and str(todo["completed_at"] or "").startswith(date_value)
        ]
        due_today = [
            todo
            for todo in todos
            if not todo["completed"] and todo["due_date"] == date_value
        ]
        lines = [f"日期：{date_value}", "", "【今日日程】"]
        if events:
            for event in events:
                clock = str(event["start_at"])[11:16]
                status = "已完成" if event["completed"] else "待进行"
                lines.append(f"- {clock} {event['title']}（{status}）")
        else:
            lines.append("- 今天没有安排日程")
        lines.extend(["", "【已完成待办】"])
        if completed_today:
            lines.extend(f"- {todo['title']}" for todo in completed_today)
        else:
            lines.append("- 今天还没有完成待办")
        lines.extend(["", "【今日待处理】"])
        if due_today:
            lines.extend(f"- {todo['title']}" for todo in due_today)
        else:
            lines.append("- 没有今天到期但未完成的待办")
        lines.extend(
            [
                "",
                "【对话】",
                f"- 与 Ta 进行了 {snapshot['summary']['conversation_turns']} 轮对话",
                "",
                "【今日小结】",
                "- 在这里补充今天的感受、收获或明天要做的事。",
            ]
        )
        return "\n".join(lines)

    def claim_notification(self, notice_key):
        key = str(notice_key or "").strip()[:200]
        if not key:
            return False
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO proactive_notification_log(notice_key, sent_at)
                VALUES (?, ?)
                """,
                (key, self._local_now()),
            )
            return cursor.rowcount > 0

    def graph_data(self):
        notes = self.list_notes(2000)
        memories = self.list_memories(500)
        nodes = [{"id": "hub:knowledge", "label": "知识库", "type": "hub", "size": 22}]
        links = []
        note_slugs = {note["slug"] for note in notes}
        for note in notes:
            node_id = f"note:{note['slug']}"
            nodes.append(
                {
                    "id": node_id,
                    "label": note["title"],
                    "type": "note",
                    "slug": note["slug"],
                    "size": 10 + min(10, len(note["content"]) // 500),
                }
            )
            links.append({"source": "hub:knowledge", "target": node_id, "relation": "contains"})
        for memory in memories:
            node_id = f"memory:{memory['id']}"
            nodes.append(
                {
                    "id": node_id,
                    "label": str(memory["content"])[:48],
                    "type": "memory",
                    "memory_id": memory["id"],
                    "size": 8 + int(memory["importance"]),
                }
            )
            category_id = f"category:{memory['category']}"
            if not any(node["id"] == category_id for node in nodes):
                nodes.append(
                    {
                        "id": category_id,
                        "label": memory["category"],
                        "type": "category",
                        "size": 13,
                    }
                )
                links.append({"source": "hub:knowledge", "target": category_id, "relation": "contains"})
            links.append({"source": category_id, "target": node_id, "relation": "contains"})
        with closing(self._connect()) as connection, connection:
            for link in connection.execute(
                "SELECT from_slug, to_slug, relation FROM knowledge_links"
            ):
                if link["from_slug"] in note_slugs and link["to_slug"] in note_slugs:
                    links.append(
                        {
                            "source": f"note:{link['from_slug']}",
                            "target": f"note:{link['to_slug']}",
                            "relation": link["relation"],
                        }
                    )
        return {"nodes": nodes, "links": links}

    def stats(self):
        with closing(self._connect()) as connection, connection:
            message_count = int(
                connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            )
            memory_count = int(
                connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            )
            note_count = int(
                connection.execute("SELECT COUNT(*) FROM knowledge_notes").fetchone()[0]
            )
            conversation_count = int(
                connection.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0]
            )
            inbox_pending = int(
                connection.execute(
                    "SELECT COUNT(*) FROM personal_inbox WHERE status = 'pending'"
                ).fetchone()[0]
            )
        size = self.path.stat().st_size if self.path.exists() else 0
        return {
            "path": str(self.path),
            "message_count": message_count,
            "memory_count": memory_count,
            "note_count": note_count,
            "conversation_count": conversation_count,
            "inbox_pending": inbox_pending,
            "size": size,
        }
