import json
import os
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import exporter


BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"
PORT = int(os.environ.get("TA_EXPORT_PORT", "8001"))


class Handler(BaseHTTPRequestHandler):
    server_version = "WechatExport/1.0"

    def _send_json(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _error(self, exc):
        self._send_json({"ok": False, "error": str(exc)}, 400)

    def _with_download_url(self, result):
        file_name = result.get("file_name") or Path(result["path"]).name
        result["file_name"] = file_name
        result["download_url"] = "/api/download?name=" + quote(file_name)
        return result

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/":
                self._serve_index()
            elif path == "/api/health":
                self._send_json(
                    {
                        "ok": True,
                        "app": "ta-wechat-export",
                        "base_dir": str(BASE_DIR),
                        "pid": os.getpid(),
                        "instance_id": os.environ.get("TA_EXPORT_INSTANCE_ID", ""),
                    }
                )
            elif path == "/api/state":
                with exporter.DATA_LOCK:
                    state = exporter.collect_db_dir_state()
                self._send_json({"ok": True, "state": state})
            elif path == "/api/chats":
                with exporter.DATA_LOCK:
                    chats = exporter.list_chats()
                self._send_json({"ok": True, "chats": chats})
            elif path == "/api/download":
                self._serve_download(parsed.query)
            else:
                self._send_json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(exc)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/extract":
                with exporter.DATA_LOCK:
                    result = exporter.extract_keys()
                self._send_json({"ok": True, "result": result})
            elif path == "/api/decrypt":
                body = self._read_body()
                with exporter.DATA_LOCK:
                    result = exporter.decrypt_databases(
                        db_dir=body.get("db_dir") or None,
                        force=bool(body.get("force")),
                    )
                self._send_json({"ok": True, "result": result})
            elif path == "/api/sync":
                body = self._read_body()
                with exporter.DATA_LOCK:
                    result = exporter.sync_latest(db_dir=body.get("db_dir") or None)
                self._send_json({"ok": True, "result": result})
            elif path == "/api/export":
                body = self._read_body()
                username = str(body.get("username") or "").strip()
                if not username:
                    raise ValueError("缺少 username")
                with exporter.DATA_LOCK:
                    result = exporter.export_chat(username)
                self._send_json({"ok": True, "result": self._with_download_url(result)})
            elif path == "/api/export-all":
                with exporter.DATA_LOCK:
                    result = exporter.export_all_chats()
                self._send_json({"ok": True, "result": self._with_download_url(result)})
            else:
                self._send_json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(exc)

    def _serve_index(self):
        data = INDEX_FILE.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_download(self, query):
        values = parse_qs(query).get("name", [])
        name = values[0] if values else ""
        if not name or Path(name).name != name:
            raise ValueError("下载文件名无效")
        export_root = exporter.EXPORT_DIR.resolve()
        target = (export_root / name).resolve()
        if target.parent != export_root or not target.is_file():
            raise FileNotFoundError("导出文件不存在")
        content_type = (
            "application/zip"
            if target.suffix.lower() == ".zip"
            else "application/json; charset=utf-8"
        )
        fallback = "Ta_export.zip" if target.suffix.lower() == ".zip" else "Ta_export.json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(target.stat().st_size))
        self.send_header(
            "Content-Disposition",
            f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}",
        )
        self.end_headers()
        with target.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                self.wfile.write(chunk)

    def log_message(self, format, *args):  # noqa: A002
        print(f"[{self.address_string()}] {format % args}")


def main():
    exporter.ensure_dirs()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"微信聊天导出工具已启动：http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
