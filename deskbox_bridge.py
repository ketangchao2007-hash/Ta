"""Small JSON-RPC client for DeskBox's official stdio MCP server."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path


class DeskBoxError(RuntimeError):
    pass


def _registry_candidates():
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    keys = [
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
        r"\{5E052824-3456-427E-9759-3BCAE078A1D3}_is1",
    ]
    roots = [winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE]
    candidates = []
    for root in roots:
        for key in keys:
            try:
                with winreg.OpenKey(root, key) as handle:
                    location = str(winreg.QueryValueEx(handle, "InstallLocation")[0] or "")
                    if location:
                        candidates.append(Path(location) / "DeskBox.exe")
                    icon = str(winreg.QueryValueEx(handle, "DisplayIcon")[0] or "")
                    if icon:
                        candidates.append(Path(icon.strip('"')))
            except OSError:
                continue
    return candidates


def discover_executable(settings=None):
    settings = settings or {}
    candidates = []
    configured = str(settings.get("deskbox_exe") or "").strip().strip('"')
    if configured:
        candidates.append(Path(os.path.expandvars(os.path.expanduser(configured))))
    command = shutil.which("deskbox.exe")
    if command:
        candidates.append(Path(command))
    candidates.extend(_registry_candidates())
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.extend(
            [
                Path(local_appdata) / "Programs" / "DeskBox" / "DeskBox.exe",
                Path(local_appdata) / "DeskBox" / "DeskBox.exe",
            ]
        )
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    return None


class DeskBoxMCPClient:
    def __init__(self, executable, timeout=20):
        self.executable = str(Path(executable))
        self.timeout = timeout
        self.process = None
        self._queue = queue.Queue()
        self._next_id = 1
        self._reader = None

    def __enter__(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self.process = subprocess.Popen(
            [self.executable, "--mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=flags,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "Ta", "version": "1.1.0"},
            },
        )
        self._notify("notifications/initialized", {})
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def _read_stdout(self):
        try:
            for line in self.process.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._queue.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
        finally:
            self._queue.put(None)

    def _send(self, value):
        if not self.process or self.process.poll() is not None:
            stderr = ""
            if self.process and self.process.stderr:
                stderr = self.process.stderr.read()[:500]
            raise DeskBoxError(f"DeskBox MCP 进程不可用。{stderr}".strip())
        self.process.stdin.write(json.dumps(value, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def _notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _request(self, method, params=None):
        request_id = self._next_id
        self._next_id += 1
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeskBoxError("DeskBox MCP 请求超时")
            try:
                message = self._queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise DeskBoxError("DeskBox MCP 请求超时") from exc
            if message is None:
                raise DeskBoxError("DeskBox MCP 进程意外退出")
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                raise DeskBoxError(str(error.get("message") or error))
            return message.get("result") or {}

    def list_tools(self):
        result = self._request("tools/list")
        return result.get("tools") or []

    def call_tool(self, name, arguments=None):
        result = self._request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )
        if result.get("isError"):
            raise DeskBoxError(_tool_text(result) or f"{name} 调用失败")
        return result

    def close(self):
        if not self.process:
            return
        try:
            if self.process.stdin:
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.terminate()
            self.process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self.process.kill()
            except OSError:
                pass
        self.process = None


def _tool_text(result):
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("type") == "text":
            return str(item.get("text") or "")
    return ""


def probe(executable):
    with DeskBoxMCPClient(executable) as client:
        tools = client.list_tools()
        catalog = client.call_tool(
            "deskbox_get_widget_spec",
            {"detail": "compact"},
        )
    return {
        "ok": True,
        "tool_count": len(tools),
        "tools": [tool.get("name") for tool in tools],
        "catalog_excerpt": _tool_text(catalog)[:500],
    }


def push_status(executable, state, event=None):
    with DeskBoxMCPClient(executable) as client:
        result = client.call_tool(
            "deskbox_push_widget_data",
            {
                "widgetId": "agent-hud",
                "state": state,
                "collection": "events",
                "mode": "prepend",
                "items": [event] if event else [],
            },
        )
    message = _tool_text(result)
    widget_id = ""
    try:
        payload = json.loads(message)
        widget_id = str(payload.get("widgetId") or "")
    except (TypeError, json.JSONDecodeError):
        payload = {}
    return {
        "ok": True,
        "message": message[:1000],
        "widget_id": widget_id,
        "data": payload,
    }


def list_widgets(executable):
    with DeskBoxMCPClient(executable) as client:
        result = client.call_tool("deskbox_list_widgets", {})
    return _tool_text(result)
