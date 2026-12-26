"""Background launcher for the local WeChat export web app.

The default mode starts a detached server process, waits for it to become
healthy, opens the correct local address, and then exits. The detached server
keeps running even when the launcher window is closed. Use ``--stop`` to stop
the server started from this directory.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "export_server.log"
INSTANCE_FILE = DATA_DIR / "server_instance.json"
DEFAULT_PORT = 8001
MAX_PORT_ATTEMPTS = 50
MAX_SPAWN_ATTEMPTS = 3
APP_ID = "ta-wechat-export"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--instance-id")
    return parser.parse_args()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    process_query_limited_information = 0x1000
    still_active = 259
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


def _terminate_pid(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.TerminateProcess.restype = ctypes.c_bool
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    process_terminate = 0x0001
    handle = kernel32.OpenProcess(process_terminate, False, pid)
    if not handle:
        return False
    try:
        return bool(kernel32.TerminateProcess(handle, 1))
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


def _is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _rotate_log_if_needed() -> None:
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
            old_log = LOG_FILE.with_name("export_server.old.log")
            os.replace(LOG_FILE, old_log)
    except OSError:
        pass


def _tail_log(max_chars: int = 1500) -> str:
    try:
        with LOG_FILE.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_chars * 4))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text[-max_chars:].strip()


def _spawn_server(port: int, instance_id: str) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _rotate_log_if_needed()
    env = os.environ.copy()
    env["TA_EXPORT_PORT"] = str(port)
    env["TA_EXPORT_INSTANCE_ID"] = instance_id
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--serve",
        "--port",
        str(port),
        "--instance-id",
        instance_id,
    ]
    with LOG_FILE.open("ab", buffering=0) as log_handle:
        return subprocess.Popen(
            command,
            cwd=str(BASE_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=creationflags,
        )


def _wait_until_ready(port: int, instance_id: str, process: subprocess.Popen) -> bool:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _health_matches(port, instance_id):
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.2)
    return False


def _open_browser(port: int) -> None:
    if os.environ.get("TA_EXPORT_NO_BROWSER") == "1":
        return
    try:
        webbrowser.open(f"http://127.0.0.1:{port}")
    except Exception:  # noqa: BLE001
        pass


def _serve(port: int, instance_id: str) -> int:
    os.environ["TA_EXPORT_PORT"] = str(port)
    os.environ["TA_EXPORT_INSTANCE_ID"] = instance_id
    _write_instance(port, instance_id)
    print(f"服务启动：http://127.0.0.1:{port}", flush=True)
    try:
        import app  # Imported after environment setup so TA_EXPORT_PORT is honoured.

        app.PORT = port
        app.main()
    except ModuleNotFoundError as exc:
        print(f"启动失败：缺少 Python 依赖 {exc.name}。", flush=True)
        print("请在本目录运行：python -m pip install -r requirements.txt", flush=True)
        return 1
    except OSError as exc:
        print(f"启动失败：{exc}", flush=True)
        return 1
    finally:
        _remove_instance(instance_id)
    return 0


def _stop_server() -> int:
    instance = _read_instance()
    try:
        port = int(instance.get("port", 0))
        pid = int(instance.get("pid", 0))
    except (TypeError, ValueError):
        port = 0
        pid = 0
    instance_id = str(instance.get("instance_id") or "")

    if not instance_id or pid <= 0:
        print("当前目录没有记录到正在运行的微信聊天导出服务。")
        return 0
    if not _pid_alive(pid):
        _remove_instance(instance_id)
        print("微信聊天导出服务已经停止。")
        return 0
    if not _health_matches(port, instance_id):
        print("实例记录已失效，未终止任何进程。")
        _remove_instance(instance_id)
        return 1

    if not _terminate_pid(pid):
        print(f"停止失败：无法终止服务进程 {pid}。")
        return 1
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not _pid_alive(pid) or not _health_matches(port, instance_id):
            break
        time.sleep(0.2)
    _remove_instance(instance_id)
    print("微信聊天导出服务已停止。")
    return 0


def main() -> int:
    args = _parse_args()
    if args.stop:
        return _stop_server()
    if args.serve:
        if not args.port or not args.instance_id:
            print("后台服务参数不完整。")
            return 1
        return _serve(args.port, args.instance_id)

    existing_port = _existing_port()
    if existing_port is not None:
        print(f"微信聊天导出工具已在后台运行：http://127.0.0.1:{existing_port}")
        _open_browser(existing_port)
        return 0

    if not _is_admin():
        print("提示：首次提取密钥请右键批处理并选择“以管理员身份运行”。")

    last_error = ""
    for _ in range(MAX_SPAWN_ATTEMPTS):
        try:
            port = _select_port()
        except RuntimeError as exc:
            print(f"启动失败：{exc}")
            return 1
        instance_id = uuid.uuid4().hex
        try:
            process = _spawn_server(port, instance_id)
        except OSError as exc:
            print(f"启动失败：{exc}")
            return 1
        if _wait_until_ready(port, instance_id, process):
            print(f"微信聊天导出工具已在后台启动：http://127.0.0.1:{port}")
            print("启动窗口可以关闭；需要停止时双击 stop_export.bat。")
            _open_browser(port)
            return 0
        last_error = _tail_log()
        _remove_instance(instance_id)

    print("启动失败：后台服务没有成功监听端口。")
    if last_error:
        print("最近的服务日志：")
        print(last_error)
    return 1


if __name__ == "__main__":
    sys.exit(main())
