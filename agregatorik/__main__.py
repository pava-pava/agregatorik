"""Run the same conversations over a terminal or Telegram Bot API long polling."""

import argparse
import json
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from urllib import error, request

from .chat import Chat, Reply
from .storage import Lists
from .stores import StoreError


def answer(chat, body, callback=False):
    try:
        return chat.click(body) if callback else chat.message(body)
    except (ValueError, StoreError) as exc:
        return Reply(
            str(exc)
            if not callback or isinstance(exc, StoreError) or ":" not in str(exc)
            else "Проверьте список или обновите подбор."
        )
    except (KeyError, IndexError, TypeError):
        return Reply("Данные изменились. Пришлите список заново.")
    except sqlite3.Error:
        return Reply("Не удалось открыть хранилище покупок. Повторите действие.")


def keyboard(reply):
    return {
        "inline_keyboard": [
            [
                {"text": name, "url" if target.startswith("https://") else "callback_data": target}
                for name, target in row
            ]
            for row in reply.keys
        ]
    }


def console():
    chat = Chat(0, Lists())
    reply = chat.message("/start")
    while True:
        print("\n" + reply.text)
        opts = []
        for row in reply.keys:
            for name, cmd in row:
                opts.append(cmd)
                print(f"[{len(opts)}] {name}", end="  ")
            print()
        try:
            line = input("\nСписок, команда или номер кнопки (Enter — выход) > ").strip()
        except EOFError:
            return
        if not line:
            return
        if line.isdigit() and 0 < int(line) <= len(opts):
            cmd = opts[int(line) - 1]
            if cmd.startswith("https://"):
                print(cmd)
                continue
            reply = answer(chat, cmd, True)
        else:
            reply = answer(chat, line)


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, token, lists, allowed=None):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.lists = lists
        self.allowed = allowed
        self.chats = {}

    def api(self, method, **args):
        try:
            req = request.Request(
                self.base + method, json.dumps(args).encode(), {"Content-Type": "application/json"}
            )
            with request.urlopen(req, timeout=45) as response:
                obj = json.load(response)
            if not obj["ok"]:
                raise TelegramError(obj.get("error_code", 0))
            return obj["result"]
        except (OSError, ValueError, KeyError) as exc:
            raise TelegramError(exc.code if isinstance(exc, error.HTTPError) else 0) from None

    def handle(self, update):
        cb = update.get("callback_query")
        msg = cb.get("message", {}) if cb else update.get("message", {})
        if msg.get("chat", {}).get("type") != "private":
            return
        owner = msg["chat"]["id"]
        text = cb.get("data", "") if cb else msg.get("text", "")
        if cb and cb["from"]["id"] != owner:
            return
        if not cb and text.strip() == "/id":
            self.api("sendMessage", chat_id=owner, text=f"Ваш Telegram ID — {owner}")
            return
        if self.allowed is not None and owner not in self.allowed:
            return
        try:
            if cb:
                self.api("answerCallbackQuery", callback_query_id=cb["id"])
            elif text and (not text.startswith("/") or text.startswith(("/address", "/edit"))):
                self.api("sendChatAction", chat_id=owner, action="typing")
        except TelegramError:
            pass
        now = time.monotonic()
        old, chat = self.chats.get(owner, (0, None))
        if chat is None or now - old > 1800:
            chat = Chat(owner, self.lists)
        self.chats[owner] = (now, chat)
        reply = (
            answer(chat, text, bool(cb))
            if text
            else Reply("Пришлите список текстом. Подсказки в /help.")
        )
        self.api(
            "sendMessage",
            chat_id=owner,
            text=reply.text,
            reply_markup=keyboard(reply),
            link_preview_options={"is_disabled": True},
        )

    def process(self, update):
        try:
            self.handle(update)
        except (TelegramError, sqlite3.Error, OSError, ArithmeticError, AttributeError) as exc:
            # Never include the API URL, user input, or chat ID in diagnostics.
            print("Не удалось обработать сообщение:", type(exc).__name__, flush=True)

    def serve(self):
        try:
            bot = self.api("getMe")
            if self.api("getWebhookInfo").get("url"):
                raise SystemExit(
                    "Для этого бота активен webhook. Используйте отдельного тестового бота."
                )
        except TelegramError as exc:
            raise SystemExit(f"Telegram недоступен. Проверьте сеть и токен. Код {exc}") from None
        print(f"@{bot['username']} запущен. Ctrl+C для остановки.", flush=True)
        offset = 0
        # FIFO within a private chat, concurrent work for different users.
        workers = [ThreadPoolExecutor(1) for _ in range(4)]
        try:
            while True:
                try:
                    updates = self.api(
                        "getUpdates",
                        offset=offset,
                        timeout=25,
                        allowed_updates=["message", "callback_query"],
                    )
                except TelegramError as exc:
                    if exc.args[0] in (401, 404, 409):
                        raise SystemExit(f"Проверьте токен и второй экземпляр бота. Код {exc}") from None
                    time.sleep(4)
                    continue
                now = time.monotonic()
                for key, (stamp, _) in self.chats.copy().items():
                    if now - stamp > 1800:
                        self.chats.pop(key, None)
                for update in updates:
                    msg = update.get("message") or update.get("callback_query", {}).get("message", {})
                    owner = msg.get("chat", {}).get("id", 0)
                    workers[owner % len(workers)].submit(self.process, update)
                    offset = update["update_id"] + 1
        finally:
            for w in workers:
                w.shutdown(cancel_futures=True)


def main():
    parser = argparse.ArgumentParser(description="Agregatorik · Москва")
    parser.add_argument("--console", action="store_true", help="интерактивная проверка без Telegram")
    args = parser.parse_args()
    if args.console:
        return console()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not re.fullmatch(r"[0-9]+:[\w-]{20,}", token):
        raise SystemExit("Задайте TELEGRAM_BOT_TOKEN или запустите python -m agregatorik --console")
    allowed = None
    if "AGREGATORIK_ALLOWED_IDS" in os.environ:
        ids = os.environ["AGREGATORIK_ALLOWED_IDS"].split(",")
        if not all(re.fullmatch(r"[1-9][0-9]{0,18}", x.strip()) for x in ids):
            raise SystemExit("AGREGATORIK_ALLOWED_IDS должен содержать числовые ID через запятую.")
        allowed = {int(x) for x in ids}
    Telegram(token, Lists(), allowed).serve()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
