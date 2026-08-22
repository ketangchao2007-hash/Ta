import json
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import exporter


BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"
PORT = 8001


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

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/":
                self._serve_index()
            elif path == "/api/state":
                self._send_json({"ok": True, "state": exporter.collect_db_dir_state()})
            elif path == "/api/chats":
                self._send_json({"ok": True, "chats": exporter.list_chats()})
            else:
                self._send_json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(exc)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/extract":
                result = exporter.extract_keys()
                self._send_json({"ok": True, "result": result})
            elif path == "/api/decrypt":
                body = self._read_body()
                result = exporter.decrypt_databases(
                    db_dir=body.get("db_dir") or None,
                    force=bool(body.get("force")),
                )
                self._send_json({"ok": True, "result": result})
            elif path == "/api/export":
                body = self._read_body()
                username = str(body.get("username") or "").strip()
                if not username:
                    raise ValueError("缺少 username")
                result = exporter.export_chat(username)
                self._send_json({"ok": True, "result": result})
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
