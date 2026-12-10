"""Obsidian-compatible Markdown vault and knowledge graph indexing."""

import json
import re
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path


class KnowledgeBase:
    def __init__(self, vault_dir, database):
        self.vault_dir = Path(vault_dir)
        self.database = database
        self.materials_dir = self.vault_dir / "资料"
        self.memories_dir = self.vault_dir / "记忆"
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.materials_dir.mkdir(parents=True, exist_ok=True)
        self.memories_dir.mkdir(parents=True, exist_ok=True)
        self._indexed_signatures = {}
        self._write_welcome_note()
        self._prune_missing_notes()
        self.sync_existing_memories()
        self.refresh_index()

    @staticmethod
    def _safe_name(value, fallback="note"):
        name = re.sub(r'[\\/:*?"<>|#^\[\]]+', "-", str(value or "")).strip(" .-")
        return name[:80] or fallback

    @staticmethod
    def _slug_from_name(name):
        normalized = re.sub(r"\s+", "-", str(name or "").strip().lower())
        normalized = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", normalized, flags=re.UNICODE)
        return normalized.strip("-")[:100] or "note"

    @staticmethod
    def _title_from_content(name, content):
        for line in str(content or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                return stripped[2:].strip()[:120] or Path(name).stem
        return Path(name).stem[:120] or "未命名资料"

    @staticmethod
    def strip_frontmatter(markdown):
        text = str(markdown or "")
        if not text.startswith("---\n"):
            return text
        end = text.find("\n---\n", 4)
        return text[end + 5 :] if end >= 0 else text

    def _write_welcome_note(self):
        path = self.vault_dir / "首页.md"
        if path.exists():
            return
        path.write_text(
            "# Ta 知识库\n\n"
            "这是一个可以直接用 Obsidian 打开的 Markdown 知识库。\n\n"
            "- 上传的资料会放在 `资料/`。\n"
            "- 长期记忆会放在 `记忆/`。\n"
            "- 使用 `[[笔记名称]]` 可以建立双向链接。\n"
            "- Ta 会在聊天时检索与当前话题相关的资料和记忆。\n",
            encoding="utf-8",
        )

    def _frontmatter(self, title, tags, source):
        tag_text = ", ".join(str(tag) for tag in tags if tag)
        return (
            "---\n"
            f"title: {json.dumps(title, ensure_ascii=False)}\n"
            f"tags: [{tag_text}]\n"
            f"source: {json.dumps(source, ensure_ascii=False)}\n"
            "---\n\n"
        )

    def import_text(self, name, content, source="upload"):
        content = str(content or "").replace("\x00", "").strip()
        if not content:
            raise ValueError("资料内容不能为空")
        title = self._title_from_content(name, content)
        slug = self._slug_from_name(Path(name).stem or title)
        path = self.materials_dir / f"{self._safe_name(Path(name).stem, slug)}.md"
        existing = next(
            (note for note in self.database.list_notes(2000) if note["slug"] == slug),
            None,
        )
        if existing and Path(existing["path"]).resolve() != path.resolve():
            old_path = Path(existing["path"])
            if old_path.is_file() and self.vault_dir in old_path.resolve().parents:
                old_path.unlink()
        markdown = (
            self._frontmatter(title, ["资料", Path(name).suffix.lstrip(".") or "text"], source)
            + content
            + "\n"
        )
        path.write_text(markdown, encoding="utf-8")
        self.database.upsert_note(
            slug=slug,
            title=title,
            path=str(path),
            content=content,
            tags=f"资料,{Path(name).suffix.lstrip('.') or 'text'}",
            source=source,
        )
        self.rebuild_links()
        return {
            "slug": slug,
            "title": title,
            "path": str(path),
            "content": content,
        }

    def sync_memory(self, memory):
        memory_id = int(memory["id"])
        slug = f"memory-{memory_id}"
        title = f"记忆 {memory_id}"
        path = self.memories_dir / f"{slug}.md"
        if path.exists():
            try:
                memory_updated = datetime.fromisoformat(
                    str(memory["updated_at"]).replace("Z", "+00:00")
                ).timestamp()
            except (TypeError, ValueError):
                memory_updated = 0
            # An externally edited Obsidian memory note wins until Ta updates
            # the corresponding database record.
            if path.stat().st_mtime > memory_updated + 1:
                return
        content = (
            f"# {title}\n\n"
            f"{memory['content']}\n\n"
            f"- 类别：{memory['category']}\n"
            f"- 重要度：{memory['importance']}\n"
            f"- 更新时间：{memory['updated_at']}\n"
        )
        path.write_text(
            self._frontmatter(
                title,
                ["长期记忆", memory["category"]],
                "conversation-memory",
            )
            + content,
            encoding="utf-8",
        )
        self.database.upsert_note(
            slug=slug,
            title=title,
            path=str(path),
            content=content,
            tags=f"长期记忆,{memory['category']}",
            source="memory",
        )

    def sync_existing_memories(self):
        for memory in self.database.list_memories(500):
            self.sync_memory(memory)

    def _prune_missing_notes(self):
        """Drop DB records that no longer belong to the active vault."""
        root = self.vault_dir.resolve()
        for note in self.database.list_notes(2000):
            path = Path(note["path"])
            try:
                resolved = path.resolve()
            except OSError:
                self.database.delete_note(note["slug"])
                continue
            if not resolved.is_file() or root not in resolved.parents:
                self.database.delete_note(note["slug"])

    def delete_memory_note(self, memory_id):
        slug = f"memory-{int(memory_id)}"
        self.database.delete_note(slug)
        path = self.memories_dir / f"{slug}.md"
        if path.exists():
            path.unlink()

    def delete_note(self, slug):
        note = next(
            (item for item in self.database.list_notes(2000) if item["slug"] == slug),
            None,
        )
        if note is None:
            return False
        path = Path(note["path"])
        if path.is_file() and self.vault_dir in path.resolve().parents:
            path.unlink()
        self.database.delete_note(slug)
        self.rebuild_links()
        return True

    def refresh_index(self):
        indexed = 0
        active_paths = set()
        for path in self.vault_dir.rglob("*.md"):
            relative = path.relative_to(self.vault_dir)
            if any(part.startswith(".") for part in relative.parts[:-1]):
                continue
            resolved = path.resolve()
            try:
                signature = (path.stat().st_mtime_ns, path.stat().st_size)
            except OSError:
                continue
            resolved_key = str(resolved)
            active_paths.add(resolved_key)
            if self._indexed_signatures.get(resolved_key) == signature:
                continue
            try:
                markdown = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            title = self._title_from_content(path.name, markdown)
            slug = self._slug_from_name(path.stem)
            source = "memory" if path.parent == self.memories_dir else "vault"
            self.database.upsert_note(
                slug=slug,
                title=title,
                path=str(path),
                content=markdown,
                tags="Obsidian",
                source=source,
            )
            self._indexed_signatures[resolved_key] = signature
            indexed += 1
            if indexed >= 5000:
                break
        for note in self.database.list_notes(2000):
            try:
                note_path = str(Path(note["path"]).resolve())
            except OSError:
                note_path = ""
            if note_path not in active_paths:
                self.database.delete_note(note["slug"])
        self.rebuild_links()
        return indexed

    def rebuild_links(self):
        notes = self.database.list_notes(2000)
        by_title = {note["title"]: note["slug"] for note in notes}
        by_slug = {note["slug"]: note["slug"] for note in notes}
        for note in notes:
            targets = []
            for match in re.findall(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]", note["content"]):
                target = match.strip()
                slug = by_title.get(target) or by_slug.get(self._slug_from_name(target))
                if slug:
                    targets.append(slug)
            self.database.replace_note_links(note["slug"], targets)

    def search_context(self, query, limit=5):
        return self.database.search_notes(query, limit)

    def graph(self):
        return self.database.graph_data()

    def export_zip(self):
        buffer = BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in self.vault_dir.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(self.vault_dir))
            graph = self.graph()
            archive.writestr(
                "knowledge_graph.json",
                json.dumps(graph, ensure_ascii=False, indent=2),
            )
            archive.writestr(
                "README-知识库.txt",
                "把本 ZIP 解压后，在 Obsidian 中选择“打开本地仓库”，指向解压目录即可查看双链和图谱。\n",
            )
        return buffer.getvalue()

    def stats(self):
        notes = self.database.list_notes(2000)
        return {
            "vault_dir": str(self.vault_dir),
            "note_count": len(notes),
            "memory_note_count": sum(1 for note in notes if note["source"] == "memory"),
        }
