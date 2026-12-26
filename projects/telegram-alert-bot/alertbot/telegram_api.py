"""Minimal Telegram Bot API client (stdlib urllib, long polling).

The transport is injectable, so tests run offline with a fake transport and
no real token ever touches the test suite.
"""
from __future__ import annotations

import json
import urllib.request
import uuid
from typing import Callable

Transport = Callable[[str, bytes, str], dict]  # (url, body, content_type) -> JSON dict


def _urllib_transport(url: str, body: bytes, content_type: str) -> dict:
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": content_type})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return json.loads(resp.read().decode("utf-8"))


class TelegramAPI:
    def __init__(self, token: str, transport: Transport = _urllib_transport):
        if not token:
            raise ValueError("BOT_TOKEN is empty — set it in .env (see .env.example)")
        self._base = f"https://api.telegram.org/bot{token}"
        self._transport = transport

    def _call(self, method: str, params: dict) -> dict:
        result = self._transport(f"{self._base}/{method}",
                                 json.dumps(params).encode(), "application/json")
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API {method} failed: {result.get('description')}")
        return result["result"]

    def get_updates(self, offset: int, timeout: int = 30) -> list[dict]:
        return self._call("getUpdates", {"offset": offset, "timeout": timeout,
                                         "allowed_updates": ["message"]})

    def send_message(self, chat_id: int, text: str) -> dict:
        return self._call("sendMessage", {"chat_id": chat_id, "text": text})

    def send_document(self, chat_id: int, filename: str, content: bytes,
                      caption: str = "") -> dict:
        boundary = uuid.uuid4().hex
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n",
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; "
            f"filename=\"{filename}\"\r\nContent-Type: text/csv\r\n\r\n",
        ]
        body = ("".join(parts).encode() + content
                + f"\r\n--{boundary}--\r\n".encode())
        result = self._transport(f"{self._base}/sendDocument", body,
                                 f"multipart/form-data; boundary={boundary}")
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API sendDocument failed: {result.get('description')}")
        return result["result"]
