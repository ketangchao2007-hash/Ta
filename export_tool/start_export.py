"""Reliable launcher for the local WeChat export web app.

The launcher keeps the server in the current console so errors remain visible.
It reuses the same project's running instance, otherwise it selects the first
free localhost port. This prevents a different copy of WeChatExportTool.exe from
blocking port 8001 and making the browser open the wrong data directory.
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
INSTANCE_FILE = DATA_DIR / "server_instance.json"
DEFAULT_PORT = 8001
MAX_PORT_ATTEMPTS = 50
APP_ID = "ta-wechat-export"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    process_query_limited_information = 0x1000
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == still_active
    finally:
        kernel32.CloseHandle(handle)


def _get_json(port: int, path: str, timeout: float = 0.8):
    try:
        with urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
            return json.load(response)
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return None


def _health_matches(port: int, instance_id: str | None = None) -> bool:
    health = _get_json(port, "/api/health")
    if not isinstance(health, dict) or not health.get("ok"):
        return False
    if health.get("app") != APP_ID:
        return False
    try:
        same_directory = Path(health.get("base_dir", "")).resolve() == BASE_DIR
    except (OSError, TypeError, ValueError):
        return False
    if not same_directory:
        return False
    return instance_id is None or health.get("instance_id") == instance_id


def _read_instance() -> dict:
    try:
        value = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_instance(port: int, instance_id: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temp_file = INSTANCE_FILE.with_suffix(".tmp")
    value = {
        "app": APP_ID,
        "base_dir": str(BASE_DIR),
        "port": port,
        "pid": os.getpid(),
        "instance_id": instance_id,
        "started_at": time.time(),
    }
    temp_file.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp_file, INSTANCE_FILE)


def _remove_instance(instance_id: str) -> None:
    if _read_instance().get("instance_id") == instance_id:
        try:
            INSTANCE_FILE.unlink()
        except FileNotFoundError:
            pass


def _existing_port() -> int | None:
    instance = _read_instance()
    try:
        port = int(instance.get("port", 0))
        pid = int(instance.get("pid", 0))
    except (TypeError, ValueError):
        return None
    instance_id = str(instance.get("instance_id") or "")
    if instance_id and _pid_alive(pid) and _health_matches(port, instance_id):
        return port
    return None


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _select_port() -> int:
    requested = os.environ.get("TA_EXPORT_PORT", str(DEFAULT_PORT))
    try:
        start_port = int(requested)
    except ValueError:
        start_port = DEFAULT_PORT
    if not 1 <= start_port <= 65535:
        start_port = DEFAULT_PORT

    for port in range(start_port, min(65536, start_port + MAX_PORT_ATTEMPTS)):
        if _port_available(port):
            return port
    raise RuntimeError("没有找到可用的本地端口，请关闭占用端口的程序后重试。")


def _open_browser_when_ready(port: int, instance_id: str) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _health_matches(port, instance_id):
            url = f"http://127.0.0.1:{port}"
            if os.environ.get("TA_EXPORT_NO_BROWSER") != "1":
                webbrowser.open(url)
            return
        time.sleep(0.25)
    print(f"浏览器未自动打开，请手动访问 http://127.0.0.1:{port}")


def _is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    existing_port = _existing_port()
    if existing_port is not None:
        url = f"http://127.0.0.1:{existing_port}"
        print(f"微信聊天导出工具已在运行：{url}")
        if os.environ.get("TA_EXPORT_NO_BROWSER") != "1":
            webbrowser.open(url)
        return 0

    try:
        port = _select_port()
    except RuntimeError as exc:
        print(f"启动失败：{exc}")
        return 1

    instance_id = uuid.uuid4().hex
    os.environ["TA_EXPORT_PORT"] = str(port)
    os.environ["TA_EXPORT_INSTANCE_ID"] = instance_id
    _write_instance(port, instance_id)

    if not _is_admin():
        print("提示：当前不是管理员权限，已有密钥可以继续使用；首次提取密钥请右键批处理并选择“以管理员身份运行”。")
    print(f"正在启动微信聊天导出工具：http://127.0.0.1:{port}")
    print("关闭此窗口或按 Ctrl+C 即可停止服务。")

    threading.Thread(
        target=_open_browser_when_ready,
        args=(port, instance_id),
        daemon=True,
    ).start()

    try:
        import app  # Imported after environment setup so TA_EXPORT_PORT is honoured.

        app.PORT = port
        app.main()
    except ModuleNotFoundError as exc:
        print(f"启动失败：缺少 Python 依赖 {exc.name}。")
        print("请在本目录运行：python -m pip install -r requirements.txt")
        return 1
    finally:
        _remove_instance(instance_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
