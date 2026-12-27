"""Native desktop reader for local WeChat chat databases.

This module keeps all reads inside the local Python process and never starts an
HTTP server or browser tab. It is intentionally built on Tkinter so a packaged
copy does not need a browser runtime or a separate frontend toolchain.
"""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

import exporter


APP_TITLE = "微信聊天记录 · 本地读取器"
PREVIEW_LIMIT = 400
PREVIEW_IMAGE_LIMIT = 8

BG = "#0b1118"
SIDEBAR = "#101820"
PANEL = "#121c26"
PANEL_SOFT = "#17232e"
PANEL_HOVER = "#1b2935"
LINE = "#243340"
TEXT = "#e8eef2"
MUTED = "#8396a3"
DIM = "#5f7381"
ACCENT = "#4fd1b5"
ACCENT_HOVER = "#68dfc7"
ACCENT_INK = "#09271f"
ACCENT_SOFT = "#153a33"
BLUE = "#8fc7ff"
WARN = "#f2c66d"
DANGER = "#ff8e86"


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def _is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _safe_file_name(value: str, fallback: str = "chat") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", value or "")
    return cleaned.strip("._ ")[:80] or fallback


def _short_path(value: str, limit: int = 48) -> str:
    if len(value) <= limit:
        return value
    return value[: max(8, limit // 3)] + "…" + value[-max(12, limit // 2) :]


class WeChatDesktopApp:
    def __init__(self, root: tk.Tk, auto_start: bool = True) -> None:
        self.root = root
        self.chats: list[dict] = []
        self.filtered_chats: list[dict] = []
        self.state: dict = {}
        self.current_username: str | None = None
        self.filter_mode = "all"
        self.job_running = False
        self._job_callback = None
        self._job_error_title = "操作失败"
        self._job_popup_error = True
        self._populating_tree = False
        self._job_queue: queue.Queue = queue.Queue()
        self._preview_queue: queue.Queue = queue.Queue()
        self._preview_sequence = 0
        self._photo_refs: list[ImageTk.PhotoImage] = []

        self.root.title(APP_TITLE)
        self.root.geometry("1280x820")
        self.root.minsize(1040, 660)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.root.destroy)

        self._configure_style()
        self._build_ui()
        self.root.bind("<F5>", lambda _event: self.refresh_state(show_error=False))
        self.root.bind("<Control-f>", lambda _event: self.search_entry.focus_set())
        self.root.after(80, self._poll_job)
        self.root.after(80, self._poll_preview)
        if auto_start:
            self.root.after(160, lambda: self.refresh_state(show_error=False))

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TFrame", background=BG)
        style.configure("Sidebar.TFrame", background=SIDEBAR)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure(
            "TButton",
            font=("Microsoft YaHei UI", 9),
            padding=(12, 8),
            borderwidth=0,
            background=PANEL_SOFT,
            foreground=TEXT,
            focuscolor=ACCENT,
        )
        style.map(
            "TButton",
            background=[("active", PANEL_HOVER), ("disabled", "#13202a")],
            foreground=[("disabled", DIM)],
        )
        style.configure(
            "Accent.TButton",
            background=ACCENT,
            foreground=ACCENT_INK,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("active", ACCENT_HOVER), ("disabled", "#29423e")],
            foreground=[("disabled", "#71817e")],
        )
        style.configure(
            "Ghost.TButton",
            background=SIDEBAR,
            foreground=MUTED,
            borderwidth=0,
        )
        style.map(
            "Ghost.TButton",
            background=[("active", PANEL_SOFT)],
            foreground=[("active", TEXT), ("disabled", DIM)],
        )
        style.configure(
            "Dark.TEntry",
            fieldbackground=PANEL,
            foreground=TEXT,
            insertcolor=TEXT,
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
            padding=(10, 9),
        )
        style.map("Dark.TEntry", bordercolor=[("focus", ACCENT)])
        style.configure(
            "Dark.Treeview",
            background=SIDEBAR,
            fieldbackground=SIDEBAR,
            foreground=TEXT,
            borderwidth=0,
            rowheight=36,
            font=("Microsoft YaHei UI", 9),
        )
        style.layout("Dark.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.map(
            "Dark.Treeview",
            background=[("selected", ACCENT_SOFT)],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=SIDEBAR,
            foreground=MUTED,
            relief="flat",
            borderwidth=0,
            font=("Microsoft YaHei UI", 8),
            padding=(6, 6),
        )
        style.map("Dark.Treeview.Heading", background=[("active", PANEL_SOFT)])
        style.configure(
            "Dark.Vertical.TScrollbar",
            background=PANEL_SOFT,
            troughcolor=BG,
            bordercolor=BG,
            arrowcolor=MUTED,
            darkcolor=PANEL_SOFT,
            lightcolor=PANEL_SOFT,
        )
        style.configure(
            "Reader.Horizontal.TProgressbar",
            troughcolor=PANEL,
            background=ACCENT,
            bordercolor=PANEL,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
        )

    def _build_ui(self) -> None:
        shell = tk.Frame(self.root, bg=BG)
        shell.pack(fill="both", expand=True)

        sidebar = tk.Frame(shell, bg=SIDEBAR, width=366)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self._build_sidebar(sidebar)

        main = tk.Frame(shell, bg=BG)
        main.pack(side="left", fill="both", expand=True)
        self._build_main(main)

    def _build_sidebar(self, parent: tk.Frame) -> None:
        brand = tk.Frame(parent, bg=SIDEBAR)
        brand.pack(fill="x", padx=20, pady=(20, 14))
        logo = tk.Canvas(brand, width=42, height=42, bg=SIDEBAR, highlightthickness=0)
        logo.pack(side="left")
        logo.create_polygon(
            10, 2, 32, 2, 40, 10, 40, 32, 32, 40, 10, 40, 2, 32, 2, 10,
            smooth=True,
            fill=ACCENT,
            outline="",
        )
        logo.create_text(21, 21, text="Ta", fill=ACCENT_INK, font=("Segoe UI", 13, "bold"))
        brand_text = tk.Frame(brand, bg=SIDEBAR)
        brand_text.pack(side="left", padx=(12, 0))
        tk.Label(
            brand_text,
            text="微信聊天记录",
            bg=SIDEBAR,
            fg=TEXT,
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            brand_text,
            text="本地读取器 · 只读",
            bg=SIDEBAR,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(1, 0))

        self.status_card = tk.Frame(
            parent,
            bg=PANEL,
            highlightbackground=LINE,
            highlightthickness=1,
        )
        self.status_card.pack(fill="x", padx=16, pady=(0, 12))
        status_top = tk.Frame(self.status_card, bg=PANEL)
        status_top.pack(fill="x", padx=12, pady=(11, 3))
        self.state_dot = tk.Label(status_top, text="●", bg=PANEL, fg=WARN, font=("Segoe UI", 10))
        self.state_dot.pack(side="left")
        self.state_title_var = tk.StringVar(value="正在检查本地数据")
        tk.Label(
            status_top,
            textvariable=self.state_title_var,
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left", padx=(7, 0))
        self.state_detail_var = tk.StringVar(value="读取密钥与数据库状态…")
        tk.Label(
            self.status_card,
            textvariable=self.state_detail_var,
            bg=PANEL,
            fg=MUTED,
            justify="left",
            anchor="w",
            wraplength=310,
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", padx=12, pady=(0, 11))

        actions = tk.Frame(parent, bg=SIDEBAR)
        actions.pack(fill="x", padx=16, pady=(0, 12))
        for col in range(3):
            actions.columnconfigure(col, weight=1, uniform="actions")
        self.extract_btn = ttk.Button(
            actions,
            text="提取密钥",
            command=self.extract_keys,
        )
        self.extract_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.sync_btn = ttk.Button(
            actions,
            text="同步最新",
            style="Accent.TButton",
            command=self.sync_latest,
        )
        self.sync_btn.grid(row=0, column=1, sticky="ew", padx=4)
        self.decrypt_btn = ttk.Button(
            actions,
            text="重新解密",
            command=self.decrypt_databases,
        )
        self.decrypt_btn.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        search_box = tk.Frame(parent, bg=SIDEBAR)
        search_box.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(
            search_box,
            text="搜索备注、昵称或微信号",
            bg=SIDEBAR,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(0, 5))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(
            search_box,
            textvariable=self.search_var,
            style="Dark.TEntry",
        )
        self.search_entry.pack(fill="x")
        self.search_var.trace_add("write", lambda *_args: self._populate_chat_tree())

        filters = tk.Frame(parent, bg=SIDEBAR)
        filters.pack(fill="x", padx=16, pady=(0, 8))
        self.filter_buttons: dict[str, tk.Button] = {}
        for mode, label in (("all", "全部"), ("single", "单聊"), ("group", "群聊")):
            button = tk.Button(
                filters,
                text=label,
                command=lambda value=mode: self._set_filter(value),
                relief="flat",
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                padx=14,
                pady=6,
                font=("Microsoft YaHei UI", 8),
            )
            button.pack(side="left", padx=(0, 6))
            self.filter_buttons[mode] = button
        self._refresh_filter_buttons()

        list_header = tk.Frame(parent, bg=SIDEBAR)
        list_header.pack(fill="x", padx=16, pady=(0, 4))
        self.chat_count_var = tk.StringVar(value="0 个会话")
        tk.Label(
            list_header,
            textvariable=self.chat_count_var,
            bg=SIDEBAR,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(side="right")

        footer_slot = tk.Frame(parent, bg=SIDEBAR, height=112)
        footer_slot.pack(side="bottom", fill="x")
        footer_slot.pack_propagate(False)

        tree_wrap = tk.Frame(parent, bg=SIDEBAR)
        tree_wrap.pack(fill="both", expand=True, padx=(10, 8), pady=(0, 8))
        self.chat_tree = ttk.Treeview(
            tree_wrap,
            columns=("name", "kind", "count"),
            show="headings",
            selectmode="browse",
            style="Dark.Treeview",
        )
        self.chat_tree.heading("name", text="会话")
        self.chat_tree.heading("kind", text="类型")
        self.chat_tree.heading("count", text="消息")
        self.chat_tree.column("name", width=200, minwidth=120, stretch=True, anchor="w")
        self.chat_tree.column("kind", width=52, minwidth=48, stretch=False, anchor="center")
        self.chat_tree.column("count", width=68, minwidth=58, stretch=False, anchor="e")
        tree_scroll = ttk.Scrollbar(
            tree_wrap,
            orient="vertical",
            command=self.chat_tree.yview,
            style="Dark.Vertical.TScrollbar",
        )
        self.chat_tree.configure(yscrollcommand=tree_scroll.set)
        self.chat_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        self.chat_tree.bind("<<TreeviewSelect>>", self._on_chat_selected)

        footer = tk.Frame(footer_slot, bg=SIDEBAR)
        footer.pack(fill="both", expand=True, padx=16, pady=(3, 8))
        self.export_all_btn = ttk.Button(
            footer,
            text="导出全部聊天记录",
            style="Accent.TButton",
            command=self.export_all,
        )
        self.export_all_btn.pack(fill="x", pady=(0, 7))
        footer_row = tk.Frame(footer, bg=SIDEBAR)
        footer_row.pack(fill="x")
        self.refresh_btn = ttk.Button(
            footer_row,
            text="刷新列表",
            style="Ghost.TButton",
            command=lambda: self.refresh_state(show_error=True),
        )
        self.refresh_btn.pack(side="left", fill="x", expand=True)
        ttk.Button(
            footer_row,
            text="打开导出目录",
            style="Ghost.TButton",
            command=self.open_export_folder,
        ).pack(side="left", fill="x", expand=True, padx=(6, 0))

    def _build_main(self, parent: tk.Frame) -> None:
        header = tk.Frame(parent, bg=BG)
        header.pack(fill="x", padx=26, pady=(22, 10))
        title_box = tk.Frame(header, bg=BG)
        title_box.pack(side="left", fill="x", expand=True)
        self.chat_title_var = tk.StringVar(value="选择一个会话")
        tk.Label(
            title_box,
            textvariable=self.chat_title_var,
            bg=BG,
            fg=TEXT,
            font=("Microsoft YaHei UI", 18, "bold"),
        ).pack(anchor="w")
        self.chat_subtitle_var = tk.StringVar(value="消息只保存在本机，不会上传到网络")
        tk.Label(
            title_box,
            textvariable=self.chat_subtitle_var,
            bg=BG,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(3, 0))

        self.export_current_btn = ttk.Button(
            header,
            text="导出当前会话 JSON",
            style="Accent.TButton",
            command=self.export_current,
            state="disabled",
        )
        self.export_current_btn.pack(side="right", padx=(10, 0))

        banner = tk.Frame(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        banner.pack(fill="x", padx=26, pady=(0, 12))
        self.banner_var = tk.StringVar(value="等待读取微信本地数据库…")
        tk.Label(
            banner,
            textvariable=self.banner_var,
            bg=PANEL,
            fg=MUTED,
            anchor="w",
            justify="left",
            font=("Microsoft YaHei UI", 9),
        ).pack(fill="x", padx=14, pady=11)

        preview_card = tk.Frame(
            parent,
            bg=PANEL,
            highlightbackground=LINE,
            highlightthickness=1,
        )
        preview_card.pack(fill="both", expand=True, padx=26, pady=(0, 12))
        preview_header = tk.Frame(preview_card, bg=PANEL)
        preview_header.pack(fill="x", padx=16, pady=(11, 8))
        tk.Label(
            preview_header,
            text="消息预览",
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        self.preview_count_var = tk.StringVar(value="")
        tk.Label(
            preview_header,
            textvariable=self.preview_count_var,
            bg=PANEL,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(side="right")

        text_wrap = tk.Frame(preview_card, bg=PANEL)
        text_wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.message_text = tk.Text(
            text_wrap,
            bg=PANEL,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground=ACCENT_SOFT,
            selectforeground=TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            wrap="word",
            padx=12,
            pady=8,
            spacing1=2,
            spacing3=2,
            font=("Microsoft YaHei UI", 10),
            state="disabled",
        )
        message_scroll = ttk.Scrollbar(
            text_wrap,
            orient="vertical",
            command=self.message_text.yview,
            style="Dark.Vertical.TScrollbar",
        )
        self.message_text.configure(yscrollcommand=message_scroll.set)
        self.message_text.pack(side="left", fill="both", expand=True)
        message_scroll.pack(side="right", fill="y")
        self._configure_text_tags()
        self._set_preview_placeholder(
            "微信聊天记录读取器\n\n左侧选择会话后，这里会直接读取并显示最近的聊天内容。\n"
            "程序不启动网页服务，也不会打开浏览器。"
        )

        status_bar = tk.Frame(parent, bg=BG)
        status_bar.pack(fill="x", padx=26, pady=(0, 16))
        self.status_var = tk.StringVar(value="就绪")
        tk.Label(
            status_bar,
            textvariable=self.status_var,
            bg=BG,
            fg=MUTED,
            anchor="w",
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(
            status_bar,
            mode="indeterminate",
            length=140,
            style="Reader.Horizontal.TProgressbar",
        )
        self.progress.pack(side="right")

    def _configure_text_tags(self) -> None:
        self.message_text.tag_configure("self_header", foreground=ACCENT, font=("Microsoft YaHei UI", 9, "bold"))
        self.message_text.tag_configure("other_header", foreground=BLUE, font=("Microsoft YaHei UI", 9, "bold"))
        self.message_text.tag_configure("system_header", foreground=WARN, font=("Microsoft YaHei UI", 9, "bold"))
        self.message_text.tag_configure("time", foreground=DIM, font=("Microsoft YaHei UI", 8))
        self.message_text.tag_configure("content", foreground=TEXT, font=("Microsoft YaHei UI", 10))
        self.message_text.tag_configure(
            "placeholder",
            foreground=MUTED,
            font=("Microsoft YaHei UI", 10, "italic"),
        )
        self.message_text.tag_configure("notice", foreground=WARN, font=("Microsoft YaHei UI", 9))
        self.message_text.tag_configure(
            "quote_header",
            foreground=BLUE,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.message_text.tag_configure(
            "quote_body",
            foreground=MUTED,
            font=("Microsoft YaHei UI", 9),
        )
        self.message_text.tag_configure(
            "forward_title",
            foreground=ACCENT,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.message_text.tag_configure(
            "forward_header",
            foreground=BLUE,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.message_text.tag_configure(
            "forward_body",
            foreground=TEXT,
            font=("Microsoft YaHei UI", 9),
        )
        self.message_text.tag_configure(
            "forward_notice",
            foreground=WARN,
            font=("Microsoft YaHei UI", 8),
        )
        self.message_text.tag_configure(
            "image_link",
            foreground=ACCENT,
            font=("Microsoft YaHei UI", 8, "underline"),
        )
        self.message_text.tag_configure("center", justify="center", foreground=MUTED)

    def _set_preview_placeholder(self, text: str) -> None:
        self.message_text.configure(state="normal")
        self.message_text.delete("1.0", "end")
        self._photo_refs.clear()
        self.message_text.insert("end", text, "center")
        self.message_text.configure(state="disabled")

    def _refresh_filter_buttons(self) -> None:
        for mode, button in self.filter_buttons.items():
            active = mode == self.filter_mode
            button.configure(
                bg=ACCENT_SOFT if active else SIDEBAR,
                fg=ACCENT if active else MUTED,
                activebackground=ACCENT_SOFT if active else PANEL_SOFT,
                activeforeground=ACCENT if active else TEXT,
            )

    def _set_filter(self, mode: str) -> None:
        self.filter_mode = mode
        self._refresh_filter_buttons()
        self._populate_chat_tree()

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for button in (
            self.extract_btn,
            self.sync_btn,
            self.decrypt_btn,
            self.export_all_btn,
            self.refresh_btn,
        ):
            button.configure(state=state)
        if busy:
            self.export_current_btn.configure(state="disabled")
        elif self.current_username:
            self.export_current_btn.configure(state="normal")
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _run_job(
        self,
        label: str,
        function,
        callback,
        *,
        error_title: str = "操作失败",
        popup_error: bool = True,
        use_data_lock: bool = True,
    ) -> bool:
        if self.job_running:
            self.status_var.set("当前有任务正在运行，请等待完成")
            return False
        self.job_running = True
        self._job_callback = callback
        self._job_error_title = error_title
        self._job_popup_error = popup_error
        self.status_var.set(label)
        self._set_busy(True)

        def worker() -> None:
            try:
                if use_data_lock:
                    with exporter.DATA_LOCK:
                        result = function()
                else:
                    result = function()
            except Exception as exc:  # noqa: BLE001
                self._job_queue.put(("error", exc, traceback.format_exc()))
            else:
                self._job_queue.put(("ok", result))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _poll_job(self) -> None:
        try:
            message = self._job_queue.get_nowait()
        except queue.Empty:
            self.root.after(80, self._poll_job)
            return

        if message[0] == "progress":
            self.status_var.set(str(message[1]))
            self.root.after(50, self._poll_job)
            return

        self.job_running = False
        self._set_busy(False)
        self.status_var.set("就绪")
        callback = self._job_callback
        self._job_callback = None
        if message[0] == "ok":
            if callback:
                callback(message[1])
        else:
            error = message[1]
            details = message[2]
            self.status_var.set(f"失败：{error}")
            if self._job_popup_error:
                messagebox.showerror(self._job_error_title, f"{error}\n\n{details}", parent=self.root)
        self.root.after(80, self._poll_job)

    def refresh_state(self, *, show_error: bool = True) -> None:
        self._run_job(
            "正在检查密钥和数据库状态…",
            exporter.collect_db_dir_state,
            self._apply_state,
            error_title="检查数据失败",
            popup_error=show_error,
        )

    def _apply_state(self, state: dict) -> None:
        self.state = state
        key_count = int(state.get("key_count") or 0)
        missing = int(state.get("missing_key_count") or 0)
        salt_mismatch = int(state.get("salt_mismatch_count") or 0)
        critical = bool(state.get("critical_key_issue"))
        decrypted = bool(state.get("decrypted_exist"))
        db_dir = str(state.get("db_dir") or "未检测到微信目录")

        if critical or salt_mismatch:
            self.state_dot.configure(fg=DANGER)
            self.state_title_var.set("核心数据库密钥异常")
            self.state_detail_var.set("请保持微信登录运行，然后重新提取密钥并同步。")
        elif not state.get("keys_exist"):
            self.state_dot.configure(fg=WARN)
            self.state_title_var.set("尚未提取微信密钥")
            self.state_detail_var.set("以管理员身份运行后，点击“提取密钥”。")
        else:
            self.state_dot.configure(fg=ACCENT)
            self.state_title_var.set(f"数据库密钥可用 · {key_count} 个")
            auxiliary = f"；{missing} 个辅助库无密钥，不影响聊天导出" if missing else ""
            if decrypted:
                self.state_detail_var.set(f"已解密副本可用{auxiliary}。")
            else:
                self.state_detail_var.set(f"已读取密钥{auxiliary}，请点击“同步最新”解密。")

        last_sync = str(state.get("last_sync") or "尚未同步")
        self.banner_var.set(
            f"微信目录：{_short_path(db_dir, 88)}    ·    上次同步：{last_sync}"
            + ("    ·    数据有更新，建议点击“同步最新”" if state.get("needs_sync") else "    ·    当前已是最新")
        )
        self._set_busy(False)
        if decrypted:
            self.refresh_chats()
        else:
            self._apply_chats([])

    def refresh_chats(self) -> None:
        self._run_job(
            "正在读取本地会话列表…",
            lambda: exporter.list_chats(limit=1_000_000),
            self._apply_chats,
            error_title="读取会话失败",
            popup_error=False,
        )

    def _apply_chats(self, chats: list[dict]) -> None:
        old_selection = self.current_username
        self.chats = list(chats or [])
        self._populate_chat_tree(preferred=old_selection)
        single = sum(1 for chat in self.chats if not chat.get("is_chatroom"))
        group = len(self.chats) - single
        total = sum(int(chat.get("count") or 0) for chat in self.chats)
        self.banner_var.set(
            f"当前本地副本：{len(self.chats)} 个会话（单聊 {single} · 群聊 {group}） · {total:,} 条消息 · 只读，不会上传"
        )
        if not self.chats:
            self._clear_selected_chat()

    def _populate_chat_tree(self, preferred: str | None = None) -> None:
        query = self.search_var.get().strip().lower()
        selected = preferred or self.current_username
        filtered = []
        for chat in self.chats:
            is_group = bool(chat.get("is_chatroom"))
            if self.filter_mode == "single" and is_group:
                continue
            if self.filter_mode == "group" and not is_group:
                continue
            haystack = " ".join(
                str(chat.get(key) or "")
                for key in ("display_name", "remark", "nick_name", "username")
            ).lower()
            if query and query not in haystack:
                continue
            filtered.append(chat)
        self.filtered_chats = filtered
        self.chat_count_var.set(f"显示 {len(filtered)} / {len(self.chats)}")

        self._populating_tree = True
        self.chat_tree.delete(*self.chat_tree.get_children())
        target = None
        try:
            for chat in filtered:
                username = str(chat.get("username") or "")
                kind = "群聊" if chat.get("is_chatroom") else "单聊"
                self.chat_tree.insert(
                    "",
                    "end",
                    iid=username,
                    values=(chat.get("display_name") or username, kind, f"{int(chat.get('count') or 0):,}"),
                )
                if username == selected:
                    target = username
            if not target and filtered:
                target = str(filtered[0].get("username") or "")
            if target:
                self.chat_tree.selection_set(target)
                self.chat_tree.focus(target)
                self.chat_tree.see(target)
            elif self.current_username is not None:
                self._clear_selected_chat(clear_chats_message=bool(self.chats))
        finally:
            self._populating_tree = False
        if target and target != self.current_username:
            self._show_chat(target)

    def _on_chat_selected(self, _event=None) -> None:
        if self._populating_tree:
            return
        selection = self.chat_tree.selection()
        if selection:
            self._show_chat(selection[0])

    def _find_chat(self, username: str) -> dict:
        for chat in self.chats:
            if str(chat.get("username") or "") == username:
                return chat
        return {"username": username, "display_name": username}

    def _show_chat(self, username: str) -> None:
        chat = self._find_chat(username)
        display_name = str(chat.get("display_name") or username)
        kind = "群聊" if chat.get("is_chatroom") else "单聊"
        count = int(chat.get("count") or 0)
        first = chat.get("first_time") or "未知"
        last = chat.get("last_time") or "未知"
        self.current_username = username
        self.chat_title_var.set(display_name)
        self.chat_subtitle_var.set(f"{kind} · {username} · {count:,} 条消息")
        self.banner_var.set(f"当前会话时间范围：{first}  →  {last}")
        self.export_current_btn.configure(state="normal" if not self.job_running else "disabled")
        self.preview_count_var.set("正在读取…")
        self._set_preview_placeholder("正在从本地数据库读取该会话…")

        self._preview_sequence += 1
        sequence = self._preview_sequence

        def worker() -> None:
            try:
                with exporter.DATA_LOCK:
                    result = exporter.load_chat(username)
                    remaining = PREVIEW_IMAGE_LIMIT
                    for message in reversed(result.get("messages", [])[-PREVIEW_LIMIT:]):
                        if remaining <= 0:
                            break
                        media = message.get("media")
                        if not isinstance(media, dict) or media.get("kind") != "image":
                            continue
                        if not media.get("cached"):
                            continue
                        try:
                            data, extension = exporter.load_image(username, message)
                        except Exception as exc:  # noqa: BLE001
                            media["preview_error"] = str(exc)
                            continue
                        message["_preview_image_bytes"] = data
                        message["_preview_image_ext"] = extension
                        remaining -= 1
            except Exception as exc:  # noqa: BLE001
                self._preview_queue.put((sequence, False, str(exc)))
            else:
                self._preview_queue.put((sequence, True, result))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_preview(self) -> None:
        while True:
            try:
                sequence, ok, payload = self._preview_queue.get_nowait()
            except queue.Empty:
                break
            if sequence != self._preview_sequence:
                continue
            if ok:
                self._render_chat(payload)
            else:
                self.preview_count_var.set("读取失败")
                self._set_preview_placeholder(f"读取失败：{payload}")
        self.root.after(80, self._poll_preview)

    def _render_chat(self, result: dict) -> None:
        messages = result.get("messages") or result
        meta = result.get("meta") or {}
        total = len(messages)
        shown = messages[-PREVIEW_LIMIT:]
        self.preview_count_var.set(
            f"共 {total:,} 条 · 预览最近 {len(shown):,} 条" if total > len(shown) else f"共 {total:,} 条"
        )
        self.message_text.configure(state="normal")
        self.message_text.delete("1.0", "end")
        if total > len(shown):
            self.message_text.insert(
                "end",
                f"为避免界面卡顿，仅显示最近 {len(shown):,} 条；导出 JSON 包含全部 {total:,} 条。\n\n",
                "notice",
            )
        if not messages:
            self.message_text.insert("end", "这个会话没有可显示的消息。", "center")
        for message in shown:
            message_type = str(message.get("type") or "other")
            sender = str(message.get("sender") or "未知")
            if message_type == "system":
                header_tag = "system_header"
            elif message.get("is_self"):
                header_tag = "self_header"
            else:
                header_tag = "other_header"
            self.message_text.insert("end", sender, header_tag)
            self.message_text.insert(
                "end",
                f"  {message.get('timestamp') or ''}  ·  {message.get('type_label') or message_type}\n",
                "time",
            )
            content = str(message.get("content") or "")
            if message_type == "quote":
                self._insert_quote_message(message, content)
                continue
            if message_type == "forward":
                self._insert_forward_message(message)
                continue
            image_bytes = message.get("_preview_image_bytes")
            if message_type == "image" and image_bytes:
                extension = str(message.get("_preview_image_ext") or ".jpg")
                try:
                    image = Image.open(io.BytesIO(image_bytes))
                    image.thumbnail((360, 280), Image.Resampling.LANCZOS)
                    if image.mode not in ("RGB", "RGBA"):
                        image = image.convert("RGB")
                    photo = ImageTk.PhotoImage(image)
                    self._photo_refs.append(photo)
                    tag_name = f"open_image_{len(self._photo_refs)}"
                    self.message_text.image_create("end", image=photo, padx=2, pady=2)
                    self.message_text.insert("end", "  查看原图\n\n", ("image_link", tag_name))
                    self.message_text.tag_bind(
                        tag_name,
                        "<Button-1>",
                        lambda _event, payload=image_bytes, suffix=extension: self._open_image_payload(
                            payload, suffix
                        ),
                    )
                    self.message_text.tag_bind(
                        tag_name,
                        "<Enter>",
                        lambda _event: self.message_text.configure(cursor="hand2"),
                    )
                    self.message_text.tag_bind(
                        tag_name,
                        "<Leave>",
                        lambda _event: self.message_text.configure(cursor=""),
                    )
                    continue
                except Exception as exc:  # noqa: BLE001
                    self.message_text.insert(
                        "end",
                        f"[图片：当前格式无法预览（{exc}）]\n\n",
                        "placeholder",
                    )
                    continue
            if message_type == "image":
                media = message.get("media") if isinstance(message.get("media"), dict) else {}
                if media.get("preview_error"):
                    content = f"[图片：{media['preview_error']}]"
                elif not media.get("cached"):
                    content = "[图片：本机尚未缓存原图]"
                elif content == "[图片]":
                    content = "[图片：已缓存，可在导出中查看原图]"
            content_tag = "content" if message_type == "text" else "placeholder"
            self.message_text.insert("end", content + "\n\n", content_tag)
        self.message_text.configure(state="disabled")
        self.message_text.see("end")
        _ = meta

    def _insert_quote_message(self, message: dict, fallback_content: str) -> None:
        quote = message.get("quote") if isinstance(message.get("quote"), dict) else {}
        reply = str(quote.get("reply") or fallback_content or "[回复]")
        sender = str(quote.get("sender") or "未知")
        quote_time = str(quote.get("timestamp") or "")
        summary = str(quote.get("summary") or quote.get("content") or "[消息]")
        self.message_text.insert("end", reply + "\n", "content")
        meta = f"引用 {sender}"
        if quote_time:
            meta += f"  {quote_time}"
        self.message_text.insert("end", f"│ {meta}：", "quote_header")
        self.message_text.insert("end", summary + "\n\n", "quote_body")

    def _insert_forward_message(self, message: dict) -> None:
        forward = message.get("forward") if isinstance(message.get("forward"), dict) else {}
        title = str(forward.get("title") or "聊天记录")
        nested = forward.get("messages") if isinstance(forward.get("messages"), list) else []
        description = str(forward.get("desc") or "")
        self.message_text.insert(
            "end",
            f"聊天记录：{title}  ·  {len(nested)} 条\n",
            "forward_title",
        )
        if nested:
            self._insert_forward_items(nested, level=0)
        elif description:
            self.message_text.insert("end", f"  {description}\n", "forward_body")
        else:
            self.message_text.insert("end", "  没有可展开的消息内容。\n", "forward_notice")
        self.message_text.insert("end", "\n", "forward_body")

    def _insert_forward_items(self, items: list[dict], level: int) -> None:
        max_items = 200
        indent = "    " * (level + 1)
        for index, item in enumerate(items[:max_items], start=1):
            sender = str(item.get("sender") or "未知")
            item_time = str(item.get("timestamp") or "")
            label = str(item.get("type_label") or "消息")
            header = f"{indent}{index}. {sender}"
            if item_time:
                header += f"  {item_time}"
            header += f"  ·  {label}\n"
            self.message_text.insert("end", header, "forward_header")
            content = str(item.get("content") or "").replace("\n", "\n" + indent + "   ")
            self.message_text.insert("end", f"{indent}   {content}\n", "forward_body")
            nested = item.get("record") if isinstance(item.get("record"), dict) else None
            if nested and isinstance(nested.get("messages"), list) and nested["messages"]:
                self.message_text.insert(
                    "end",
                    f"{indent}   ↳ 展开嵌套聊天记录：{nested.get('title') or '聊天记录'}\n",
                    "forward_title",
                )
                if level < 1:
                    self._insert_forward_items(nested["messages"], level + 1)
        if len(items) > max_items:
            self.message_text.insert(
                "end",
                f"{indent}……其余 {len(items) - max_items} 条已保留在导出文件中\n",
                "forward_notice",
            )

    def _open_image_payload(self, payload: bytes, extension: str) -> None:
        digest = hashlib.blake2b(payload, digest_size=12).hexdigest()
        target_dir = exporter.DATA_DIR / "cache" / "preview_images"
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_extension = extension if re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", extension) else ".jpg"
        target = target_dir / f"{digest}{safe_extension}"
        try:
            if not target.exists():
                target.write_bytes(payload)
            os.startfile(str(target))
        except OSError as exc:
            messagebox.showerror("无法打开图片", str(exc), parent=self.root)

    def _clear_selected_chat(self, *, clear_chats_message: bool = False) -> None:
        self.current_username = None
        self._preview_sequence += 1
        self.chat_title_var.set("选择一个会话")
        self.chat_subtitle_var.set("消息只保存在本机，不会上传到网络")
        self.export_current_btn.configure(state="disabled")
        self.preview_count_var.set("")
        if clear_chats_message:
            self._set_preview_placeholder("没有符合当前搜索或筛选条件的会话。")
        else:
            self._set_preview_placeholder("尚未读取到会话。\n\n请确认微信已登录运行，然后点击“同步最新”。")

    def extract_keys(self) -> None:
        if not _is_admin():
            messagebox.showwarning(
                "需要管理员权限",
                "提取密钥需要读取微信进程内存。请关闭程序后，右键桌面程序并选择“以管理员身份运行”。",
                parent=self.root,
            )
            return
        self._run_job(
            "正在读取微信进程并提取数据库密钥…",
            exporter.extract_keys,
            self._after_extract,
            error_title="提取密钥失败",
        )

    def _after_extract(self, result: dict) -> None:
        matched = int(result.get("matched") or 0)
        self.status_var.set(f"密钥提取完成：匹配 {matched} 个数据库")
        messagebox.showinfo(
            "密钥提取完成",
            f"已匹配 {matched} 个数据库密钥。\n接下来点击“同步最新”，程序会重新解密并刷新会话列表。",
            parent=self.root,
        )
        self.refresh_state(show_error=False)

    def decrypt_databases(self) -> None:
        self._run_job(
            "正在重新解密微信数据库…",
            lambda: exporter.decrypt_databases(force=True),
            self._after_decrypt,
            error_title="重新解密失败",
        )

    def _after_decrypt(self, result: dict) -> None:
        detail = result.get("result") or {}
        success = detail.get("success")
        failed = int(detail.get("failed") or 0)
        messagebox.showinfo(
            "解密完成",
            f"解密成功：{success}\n失败：{failed}\n\n部分全文搜索辅助库失败不影响聊天读取和导出。",
            parent=self.root,
        )
        self.refresh_state(show_error=False)

    def sync_latest(self) -> None:
        self._run_job(
            "正在读取微信最新 WAL 数据并刷新会话…",
            exporter.sync_latest,
            self._after_sync,
            error_title="同步最新聊天失败",
        )

    def _after_sync(self, result: dict) -> None:
        chats = list(result.get("chats") or [])
        self._apply_chats(chats)
        sync = result.get("sync") or {}
        self.status_var.set(
            f"同步完成：{sync.get('chat_count', len(chats))} 个会话，"
            f"{int(sync.get('total_messages') or 0):,} 条消息"
        )
        messagebox.showinfo(
            "同步完成",
            f"已读取 {sync.get('chat_count', len(chats))} 个会话，"
            f"共 {int(sync.get('total_messages') or 0):,} 条消息。\n"
            f"最新消息时间：{sync.get('latest_message_time') or '未知'}",
            parent=self.root,
        )
        self.refresh_state(show_error=False)

    def export_current(self) -> None:
        if not self.current_username:
            messagebox.showinfo("没有选中会话", "请先在左侧选择一个会话。", parent=self.root)
            return
        username = self.current_username
        chat = self._find_chat(username)
        display_name = str(chat.get("display_name") or username)
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出当前会话",
            initialfile=f"{_safe_file_name(display_name)}.json",
            defaultextension=".json",
            filetypes=[("JSON 聊天记录", "*.json")],
        )
        if not target:
            return

        def task() -> dict:
            result = exporter.export_chat(username)
            source = Path(result["path"])
            destination = Path(target)
            if source.resolve() != destination.resolve():
                shutil.copy2(source, destination)
            result["saved_to"] = str(destination)
            source_images = result.get("image_dir")
            if source_images:
                source_image_dir = Path(source_images)
                if source_image_dir.is_dir():
                    destination_images = destination.parent / source_image_dir.name
                    if source_image_dir.resolve() != destination_images.resolve():
                        if destination_images.exists():
                            shutil.rmtree(destination_images)
                        shutil.copytree(source_image_dir, destination_images)
                    result["saved_image_dir"] = str(destination_images)
            return result

        self._run_job(
            "正在导出当前会话…",
            task,
            self._after_single_export,
            error_title="导出失败",
            use_data_lock=False,
        )

    def _after_single_export(self, result: dict) -> None:
        saved = result.get("saved_to") or result.get("path")
        self.status_var.set(f"导出完成：{saved}")
        image_count = int(result.get("image_count") or 0)
        image_note = (
            f"\n图片：{image_count} 张，保存在 {result.get('saved_image_dir') or result.get('image_dir')}"
            if image_count
            else ""
        )
        messagebox.showinfo(
            "导出完成",
            f"已导出 {int(result.get('message_count') or 0):,} 条消息。{image_note}\n\n{saved}",
            parent=self.root,
        )

    def export_all(self) -> None:
        if not self.chats:
            messagebox.showinfo("没有可导出的会话", "请先同步最新聊天数据。", parent=self.root)
            return
        export_choice = messagebox.askyesnocancel(
            "导出全部聊天记录",
            f"将导出 {len(self.chats)} 个会话。请选择导出方式：\n\n"
            "是：包含本机已缓存的高清图片，文件可能达到数 GB，耗时较长。\n"
            "否：仅导出文字、引用、合并转发等结构化记录，速度快、体积小。\n"
            "取消：不导出。",
            parent=self.root,
        )
        if export_choice is None:
            return
        include_images = bool(export_choice)
        target = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出全部聊天记录",
            initialfile=f"Ta_全部聊天记录_{datetime.now():%Y%m%d_%H%M%S}.zip",
            defaultextension=".zip",
            filetypes=[("全部聊天记录 ZIP", "*.zip")],
        )
        if not target:
            return

        def task() -> dict:
            result = exporter.export_all_chats(
                progress=lambda message: self._job_queue.put(("progress", message)),
                include_images=include_images,
            )
            source = Path(result["path"])
            destination = Path(target)
            if source.resolve() != destination.resolve():
                shutil.copy2(source, destination)
            result["saved_to"] = str(destination)
            return result

        self._run_job(
            "正在准备全部导出…",
            task,
            self._after_all_export,
            error_title="全部导出失败",
            use_data_lock=False,
        )

    def _after_all_export(self, result: dict) -> None:
        saved = result.get("saved_to") or result.get("path")
        self.status_var.set(f"全部导出完成：{saved}")
        size = int(result.get("size_bytes") or 0)
        size_text = f"{size / (1024 ** 3):.2f} GB" if size >= 1024 ** 3 else f"{size / (1024 ** 2):.1f} MB"
        messagebox.showinfo(
            "全部导出完成",
            f"会话：{int(result.get('chat_count') or 0)} 个\n"
            f"消息：{int(result.get('message_count') or 0):,} 条\n"
            f"图片：{int(result.get('image_count') or 0):,} 张\n"
            f"大小：{size_text}\n"
            f"失败会话：{int(result.get('failed_chat_count') or 0)} 个\n\n{saved}",
            parent=self.root,
        )

    def open_export_folder(self) -> None:
        exporter.ensure_dirs()
        try:
            os.startfile(str(exporter.EXPORT_DIR))
        except OSError as exc:
            messagebox.showerror("无法打开目录", str(exc), parent=self.root)


def _run_smoke_test() -> int:
    root = tk.Tk()
    root.withdraw()
    try:
        app = WeChatDesktopApp(root, auto_start=False)
        state = exporter.collect_db_dir_state()
        app._apply_state(state)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and (app.job_running or app.preview_count_var.get() == "正在读取…"):
            root.update()
            time.sleep(0.03)
        root.update_idletasks()
        root.update()
        print(
            "SMOKE_OK "
            f"keys={state.get('key_count', 0)} decrypted={state.get('decrypted_exist', False)} "
            f"chats={len(app.chats)} preview_images={len(app._photo_refs)}"
        )
        return 0
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


def main() -> int:
    _enable_dpi_awareness()
    if "--smoke-test" in sys.argv:
        return _run_smoke_test()
    root = tk.Tk()
    WeChatDesktopApp(root, auto_start=True)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
