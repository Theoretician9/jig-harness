"""Подставной Bot API для проб слова владельца: HTTP-сервер на свободном порту 127.0.0.1.

Слово, открывающее выпуск, годно, только если Telegram подтвердил его пересылкой (forwardMessage
из чата владельца в служебный чат, спека поезда §5.2 «F8»). Стенд пробы не ходит в настоящий
Telegram: его носитель получает адрес этого сервера (поле `bot_api`), а сообщения, которые
«есть в Telegram», стенд кладёт сюда сам (`put`). Чего стенд не положил — того в Telegram нет:
это и есть подложная строка журнала входящих.

Сервер живёт в процессе пробы, поэтому его видят и дочерние процессы стенда (поезд, замок 2).
"""
from __future__ import annotations

import dataclasses
import http.server
import json
import threading
import time
import urllib.parse
from pathlib import Path

TOKEN = "777000:stand-token"  # не-секрет: токен подставного Bot API стенда


def bot_api_field(carrier_cls, url: str | None) -> dict:
    """{"bot_api": url}, если у носителя есть поле адреса Bot API, иначе {}.

    До механизма F8 поля нет: проба на текущем коде краснеет своими случаями, а не падением
    конструктора носителя на каждом стенде."""
    names = {field.name for field in dataclasses.fields(carrier_cls)}
    return {"bot_api": url} if "bot_api" in names else {}


def write_token(folder: Path, token: str = TOKEN) -> Path:
    """Файл токена стенда (TG_TOKEN_FILE паспорта)."""
    path = folder / "tg_bot_token"
    path.write_text(token + "\n", encoding="utf-8")
    return path


class BotApi:
    """Сообщения по (чат, id), журнал запросов, режим «ответ не 200» (status)."""

    def __init__(self, token: str = TOKEN) -> None:
        self.token = token
        self.messages: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.status = 200
        self.next_id = 9000
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:
                self._answer(urllib.parse.urlsplit(self.path).query)

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if "json" in (self.headers.get("Content-Type") or ""):
                    self._answer(json.loads(body or "{}"))
                else:
                    self._answer(body)

            def _answer(self, params) -> None:
                if isinstance(params, str):
                    params = {k: v[-1] for k, v in urllib.parse.parse_qs(params).items()}
                params = {k: str(v) for k, v in params.items()}
                path = urllib.parse.urlsplit(self.path).path
                prefix = f"/bot{stub.token}/"
                method = path[len(prefix):] if path.startswith(prefix) else ""
                stub.calls.append((method or path, params))
                code, reply = stub.reply(method, params)
                data = json.dumps(reply, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def put(self, chat: str, mid: str, text: str, date: float, *, author: int | None = None,
            is_bot: bool = False, hidden: bool = False) -> None:
        """Сообщение «есть в Telegram». Автор по умолчанию — хозяин лички chat (id лички = id человека)."""
        self.messages[(chat, mid)] = {"text": text, "date": int(date),
                                      "author": int(chat) if author is None else author,
                                      "is_bot": is_bot, "hidden": hidden}

    def reply(self, method: str, params: dict) -> tuple[int, dict]:
        if not method:
            return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        if self.status != 200:
            return self.status, {"ok": False, "error_code": self.status, "description": "Internal"}
        if method == "deleteMessage":
            return 200, {"ok": True, "result": True}
        if method != "forwardMessage":
            return 400, {"ok": False, "error_code": 400, "description": f"нет метода {method} у стенда"}
        found = self.messages.get((params.get("from_chat_id", ""), params.get("message_id", "")))
        if found is None:
            return 400, {"ok": False, "error_code": 400,
                         "description": "Bad Request: message to forward not found"}
        if found["hidden"]:
            origin = {"type": "hidden_user", "sender_user_name": "Владелец", "date": found["date"]}
        else:
            origin = {"type": "user", "date": found["date"],
                      "sender_user": {"id": found["author"], "is_bot": found["is_bot"], "first_name": "x"}}
        self.next_id += 1
        return 200, {"ok": True, "result": {
            "message_id": self.next_id, "date": int(time.time()), "text": found["text"],
            "chat": {"id": int(params.get("chat_id", "0")), "type": "channel"},
            "forward_origin": origin}}

    def forwards(self) -> list[dict]:
        return [p for m, p in self.calls if m == "forwardMessage"]

    def deletes(self) -> list[dict]:
        return [p for m, p in self.calls if m == "deleteMessage"]
