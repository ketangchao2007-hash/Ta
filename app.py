import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
    RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
else:
    BASE_DIR = Path(__file__).resolve().parent
    RESOURCE_DIR = BASE_DIR

DATA_DIR = BASE_DIR / "data"
SETTINGS_FILE = BASE_DIR / "settings.json"
DATA_FILE = DATA_DIR / "chat_log.json"

DEFAULT_SETTINGS = {
    "api_base": "https://api.openai.com/v1",
    "api_key": "",
    "model": "",
    "temperature": 0.8,
    "persona_name": "她",
    "my_name": "我",
    "max_examples": 20,
    "persona_description": "",
}


def read_json(path, default):
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    settings.update(read_json(SETTINGS_FILE, {}))
    return settings


def save_settings(settings):
    write_json(SETTINGS_FILE, settings)


def load_chat_log():
    value = read_json(DATA_FILE, {})
    if not isinstance(value, dict):
        value = {}
    value.setdefault("meta", {})
    value.setdefault("messages", [])
    return value


def normalize_chat_log(value):
    if not isinstance(value, dict):
        raise ValueError("聊天记录必须是 JSON 对象")

    raw_messages = value.get("messages")
    if not isinstance(raw_messages, list):
        raise ValueError("缺少 messages 数组")

    meta = value.get("meta", {})
    if not isinstance(meta, dict):
        meta = {}

    messages = []
    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        sender = str(item.get("sender") or item.get("speaker") or "").strip()
        content = str(item.get("content") or item.get("text") or "").strip()
        if not sender or not content:
            continue
        messages.append(
            {
                "sender": sender,
                "content": content,
                "timestamp": item.get("timestamp") or item.get("time") or None,
            }
        )

    messages.sort(key=lambda m: str(m.get("timestamp") or ""))
    return {"meta": meta, "messages": messages}


def clamp_text(text, limit):
    text = str(text or "").strip().replace("\r", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def build_exchange_examples(messages, persona_name, my_name, limit):
    examples = []
    previous_by_me = None
    for message in messages:
        sender = message.get("sender", "")
        content = clamp_text(message.get("content", ""), 240)
        if sender == persona_name:
            if previous_by_me is not None:
                examples.append(f"{my_name}：{previous_by_me}\n{persona_name}：{content}")
            else:
                examples.append(f"{persona_name}：{content}")
            previous_by_me = None
            if len(examples) >= limit:
                break
        elif sender == my_name:
            previous_by_me = content
    return examples[-limit:] if limit > 0 else []


def build_style_summary(messages, persona_name, limit=30):
    hers = [
        clamp_text(m.get("content", ""), 120)
        for m in messages
        if m.get("sender") == persona_name
    ]
    return hers[-limit:]


def build_system_prompt(chat_log, settings):
    meta = chat_log.get("meta", {})
    persona_name = str(
        settings.get("persona_name") or meta.get("persona_name") or "她"
    ).strip()
    my_name = str(settings.get("my_name") or meta.get("my_name") or "我").strip()
    description = str(settings.get("persona_description") or "").strip()
    max_examples = int(settings.get("max_examples") or 20)

    messages = chat_log.get("messages", [])
    examples = build_exchange_examples(messages, persona_name, my_name, max_examples)
    style_summary = build_style_summary(messages, persona_name, 30)

    parts = [
        f"你正在扮演「{persona_name}」。你的任务是模仿她说话的口吻，而不是复述历史聊天记录。",
        "请学习下面素材中的语气、用词、口头禅、标点、句长、表情习惯和回应节奏。",
        "回答要自然、简短，像真人微信聊天；不要写成书面文章，不要频繁长篇大论。",
        "不要泄露聊天记录中的具体隐私，也不要声称自己是她本人。",
    ]

    if description:
        parts.append(f"关于她的补充设定：\n{description}")

    if examples:
        parts.append("以下是用于模仿风格的真实对话片段：\n" + "\n\n".join(examples))
    elif style_summary:
        parts.append("以下是她的说话片段：\n" + "\n".join(f"- {x}" for x in style_summary))
    else:
        parts.append("目前还没有导入聊天记录，所以先用通用中文口语风格回应。")

    return "\n\n".join(parts)


def call_chat_completion(settings, history):
    base = str(settings.get("api_base") or "").rstrip("/")
    api_key = str(settings.get("api_key") or "").strip()
    model = str(settings.get("model") or "").strip()
    if not base:
        return None, "请先填写 API 接口地址。"
    if not api_key:
        return None, "请先填写 API Key。"
    if not model:
        return None, "请先填写模型名称。"

    chat_log = load_chat_log()
    system_prompt = build_system_prompt(chat_log, settings)
    payload_messages = [{"role": "system", "content": system_prompt}]
    for item in history:
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and content:
            payload_messages.append({"role": role, "content": content})

    url = base + "/chat/completions"
    body = {
        "model": model,
        "temperature": float(settings.get("temperature") or 0.8),
        "messages": payload_messages,
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            result = json.loads(response.read().decode("utf-8"))
        content = (
            result.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        if not content:
            return None, "接口返回为空，请检查模型名称和接口地址。"
        return content, None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        return None, f"接口返回错误（{exc.code}）：{detail[:300]}"
    except Exception as exc:  # noqa: BLE001
        return None, f"请求失败：{exc}"


class Handler(BaseHTTPRequestHandler):
    server_version = "HerStyle/1.0"

    def _send_json(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self._serve_file("index.html", "text/html; charset=utf-8")
        elif path == "/api/state":
            settings = load_settings()
            chat_log = load_chat_log()
            messages = chat_log.get("messages", [])
            persona_name = settings.get("persona_name") or chat_log.get("meta", {}).get(
                "persona_name"
            ) or "她"
            her_count = sum(1 for m in messages if m.get("sender") == persona_name)
            timestamps = [str(m.get("timestamp") or "") for m in messages if m.get("timestamp")]
            self._send_json(
                {
                    "settings": self._public_settings(settings),
                    "stats": {
                        "messages": len(messages),
                        "her_messages": her_count,
                        "has_data": bool(messages),
                        "first_time": min(timestamps) if timestamps else None,
                        "last_time": max(timestamps) if timestamps else None,
                    },
                }
            )
        elif path == "/api/settings":
            self._send_json(self._public_settings(load_settings()))
        elif path == "/api/export":
            chat_log = load_chat_log()
            self._send_json(chat_log)
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/import":
                raw = json.loads(self._read_body().decode("utf-8"))
                normalized = normalize_chat_log(raw)
                write_json(DATA_FILE, normalized)
                self._send_json(
                    {
                        "ok": True,
                        "message_count": len(normalized["messages"]),
                        "meta": normalized["meta"],
                    }
                )
            elif path == "/api/settings":
                raw = json.loads(self._read_body().decode("utf-8"))
                current = load_settings()
                for key in DEFAULT_SETTINGS:
                    if key in raw:
                        current[key] = raw[key]
                if not raw.get("api_key"):
                    current["api_key"] = load_settings().get("api_key", "")
                save_settings(current)
                self._send_json(self._public_settings(current))
            elif path == "/api/chat":
                raw = json.loads(self._read_body().decode("utf-8"))
                history = raw.get("messages") or []
                if not isinstance(history, list):
                    raise ValueError("messages 必须是数组")
                content, error = call_chat_completion(load_settings(), history[-40:])
                if error:
                    self._send_json({"ok": False, "error": error}, 400)
                else:
                    self._send_json({"ok": True, "content": content})
            else:
                self._send_json({"error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": str(exc)}, 400)

    def _public_settings(self, settings):
        public = {
            k: settings.get(k, DEFAULT_SETTINGS.get(k, ""))
            for k in DEFAULT_SETTINGS
            if k != "api_key"
        }
        public["has_api_key"] = bool(settings.get("api_key"))
        return public

    def _serve_file(self, filename, content_type):
        path = RESOURCE_DIR / filename
        if not path.exists():
            self._send_json({"error": "file not found"}, 404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):  # noqa: A002
        print(f"[{self.address_string()}] {format % args}")


def _open_browser_later(port):
    time.sleep(1.2)
    try:
        webbrowser.open(f"http://127.0.0.1:{port}")
    except Exception:
        pass


def main():
    DATA_DIR.mkdir(exist_ok=True)
    if not DATA_FILE.exists():
        write_json(DATA_FILE, {"meta": {"persona_name": "她", "my_name": "我"}, "messages": []})
    port = 8000
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=_open_browser_later, args=(port,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
