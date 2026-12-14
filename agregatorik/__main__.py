"""Run the same conversations over a terminal or Telegram Bot API long polling."""

import argparse
import json
import os
import re
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from urllib import error, request

from .chat import GUIDED_QUESTIONS, Chat, Reply
from .config import telegram_token
from .miniapp import https_origin, miniapp_server, public_url_file
from .miniapp_menu import MiniAppMenu, WebAppLink
from .storage import Lists
from .stores import StoreError
from .widget import ACTION, CAPTION, PAGE_SIZE, STALE, WidgetMessage, incoming, template, widget_data


def answer(chat, body, callback=False, prompt_id=None):
    try:
        return chat.click(body) if callback else chat.message(body, prompt_id=prompt_id)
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
    def button(name, target):
        if isinstance(target, WebAppLink):
            return {"text": name, "web_app": {"url": target.url}}
        return {"text": name, "url" if target.startswith("https://") else "callback_data": target}

    return {
        "inline_keyboard": [[button(name, target) for name, target in row] for row in reply.keys]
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
        if reply.prompt:
            print(reply.prompt)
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
        self.widgets = {}
        self.widget_mode = set()
        self.miniapp_menu = None

    def api(self, method, **args):
        try:
            req = request.Request(
                self.base + method, json.dumps(args).encode(), {"Content-Type": "application/json"}
            )
            short = method in ("answerWidgetQuery", "editMessageWidgetData", "setChatMenuButton")
            with request.urlopen(req, timeout=6 if short else 45) as response:
                obj = json.load(response)
            if not obj["ok"]:
                raise TelegramError(obj.get("error_code", 0))
            return obj["result"]
        except (OSError, ValueError, KeyError) as exc:
            raise TelegramError(exc.code if isinstance(exc, error.HTTPError) else 0) from None

    def set_miniapp_menu(self, owner, url):
        button = {"type": "web_app", "text": "Открыть Agregatorik", "web_app": {"url": url}}
        try:
            self.api("setChatMenuButton", chat_id=owner, menu_button=button if url else {"type": "default"})
        except TelegramError:
            raise OSError("Не удалось обновить меню Telegram.") from None

    def publish_widget(self, owner, chat, reply, *, message_id=None, page=0):
        version = secrets.token_hex(4)
        try:
            data = widget_data(chat, reply, version, page)
            if message_id is not None:
                # The client may render the new token before the edit response reaches us.
                self.widgets[owner] = WidgetMessage(message_id, version, chat.version, reply.screen)
                try:
                    self.api("editMessageWidgetData", chat_id=owner, message_id=message_id, chat_data=data)
                except TelegramError:
                    message_id = None
            if message_id is None:
                result = self.api(
                    "sendWidget", chat_id=owner, html=template(), chat_data=data,
                    allow_queries=True, caption=CAPTION,
                )
                message_id = result["message_id"]
        except (TelegramError, OSError, KeyError, TypeError, ValueError):
            self.widgets.pop(owner, None)
            self.widget_mode.discard(owner)
            return False
        self.widgets[owner] = WidgetMessage(message_id, version, chat.version, reply.screen)
        return True

    def close_widget(self, owner, message_id):
        state = json.dumps({
            "v": "", "title": "Корзины", "rows": [], "actions": [],
            "hint": "Продолжите в новом сообщении.", "notice": "",
        }, ensure_ascii=False)
        try:
            self.api("editMessageWidgetData", chat_id=owner, message_id=message_id, chat_data=state)
        except TelegramError:
            pass

    def send_reply(self, owner, chat, reply, *, message_id=None, page=0):
        previous = self.widgets.get(owner)
        if reply.screen:
            if owner in self.widget_mode and self.publish_widget(
                owner, chat, reply, message_id=message_id, page=page
            ):
                if previous and previous.id != self.widgets[owner].id:
                    self.close_widget(owner, previous.id)
                return
            reply.keys.append([("Открыть виджет", "widget")])
        self.api(
            "sendMessage", chat_id=owner, text=reply.text, reply_markup=keyboard(reply),
            link_preview_options={"is_disabled": True},
        )
        if reply.prompt and chat.input:
            prompt = self.api(
                "sendMessage", chat_id=owner, text=reply.prompt, reply_markup={"force_reply": True},
            )
            chat.input.message_id = prompt["message_id"]
        if message_id is not None:
            self.widgets.pop(owner, None)
            self.close_widget(owner, message_id)

    def open_widget(self, owner, chat):
        self.widget_mode.add(owner)
        if chat.baskets:
            return answer(chat, chat.version + ":back", True) if not chat.review else chat.line(chat.review[0])
        draft = chat.draft
        if draft is None:
            drafts = self.lists.drafts(owner)
            draft = drafts[0] if drafts else None
        if draft is None:
            return Reply("Пришлите список покупок. После подбора откроется виджет сравнения.")
        return chat.open_draft(draft.id)

    def widget_action(self, owner, query):
        message = self.widgets.get(owner)
        session = self.chats.get(owner)
        data = query.get("data")
        command = ACTION.fullmatch(data) if isinstance(data, str) else None
        if (
            command and message and session
            and query["message_id"] == message.id
            and command[1] == message.version
            and session[1].version == message.chat_version
        ):
            return message, session[1], command[2]
        return None

    def acknowledge_widget(self, query):
        owner = incoming(query)
        if owner is None or (self.allowed is not None and owner not in self.allowed):
            return False
        valid = self.widget_action(owner, query)
        try:
            if valid is None:
                self.api("answerWidgetQuery", widget_query_id=query["id"], data=STALE)
                return False
            self.api("answerWidgetQuery", widget_query_id=query["id"])
        except (TelegramError, KeyError):
            return False
        return True

    def handle_widget(self, query, acknowledgement=None):
        if not (self.acknowledge_widget(query) if acknowledgement is None else acknowledgement.result()):
            return
        owner = incoming(query)
        current = self.widget_action(owner, query)
        if current is None:
            self.api("sendMessage", chat_id=owner, text=STALE)
            return
        message, chat, action = current
        self.chats[owner] = (time.monotonic(), chat)
        if chat.draft:
            try:
                latest = self.lists.draft(owner, chat.draft.id)
                if latest.revision != chat.draft.revision:
                    self.send_reply(owner, chat, chat.open_draft(latest.id), message_id=message.id)
                    return
            except (sqlite3.Error, ValueError):
                reply = Reply(
                    "Не удалось открыть черновик. Откройте список покупок и повторите действие.",
                    [[("Черновики", "drafts:0")]],
                )
                self.send_reply(owner, chat, reply, message_id=message.id)
                return
        page = 0
        if action == "buttons":
            self.widget_mode.discard(owner)
            self.widgets.pop(owner, None)
            action = message.screen
        elif action.startswith("page:"):
            page = int(action.split(":")[1])
            if not message.screen.startswith("view:") or page * PAGE_SIZE >= len(chat.baskets[0].needs):
                self.api("sendMessage", chat_id=owner, text=STALE)
                return
            action = message.screen
        commands = {"fees": "fees", "addresses": "addresses:0"}
        reply = answer(chat, commands.get(action, f"{chat.version}:{action}"), True)
        self.send_reply(owner, chat, reply, message_id=message.id, page=page)

    def handle(self, update, acknowledgement=None):
        if query := update.get("widget_query"):
            self.handle_widget(query, acknowledgement)
            return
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
        if (cb and text == "widget") or (not cb and text.strip() == "/widget"):
            reply = self.open_widget(owner, chat)
        elif not cb and text.strip() == "/buttons":
            self.widget_mode.discard(owner)
            active = self.widgets.pop(owner, None)
            if chat.baskets and chat.review:
                reply = chat.line(chat.review[0])
            elif chat.baskets:
                screen = active.screen if active and active.chat_version == chat.version else "back"
                reply = answer(chat, f"{chat.version}:{screen}", True)
            else:
                reply = Reply("Включены обычные кнопки. Откройте покупку через /drafts.")
            if active:
                self.send_reply(owner, chat, reply, message_id=active.id)
                return
        elif text:
            parent = msg.get("reply_to_message") or {}
            prompt_id = (
                parent.get("message_id")
                if not cb and parent.get("text") in GUIDED_QUESTIONS and (parent.get("from") or {}).get("is_bot")
                else None
            )
            reply = answer(chat, text, bool(cb), prompt_id)
        else:
            reply = Reply("Пришлите список текстом. Подсказки в /help.")
        if not cb and text.strip() == "/start" and self.miniapp_menu and (url := self.miniapp_menu.public):
            reply.keys.insert(0, [("Открыть Agregatorik", WebAppLink(url))])
            if len(reply.keys) > 1 and reply.keys[1][0][1].startswith("draft:"):
                name, target = reply.keys[1][0]
                reply.keys[1][0] = (name.replace("Продолжить", "Продолжить в чате", 1), target)
        self.send_reply(owner, chat, reply)

    def process(self, update, acknowledgement=None):
        try:
            self.handle(update, acknowledgement)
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
        if self.miniapp_menu:
            self.miniapp_menu.start()
        offset = 0
        # FIFO within a private chat, concurrent work for different users.
        workers = [ThreadPoolExecutor(1) for _ in range(4)]
        answers = ThreadPoolExecutor(4)
        try:
            while True:
                try:
                    updates = self.api(
                        "getUpdates",
                        offset=offset,
                        timeout=25,
                        allowed_updates=["message", "callback_query", "widget_query"],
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
                        self.widgets.pop(key, None)
                        self.widget_mode.discard(key)
                for update in updates:
                    if query := update.get("widget_query"):
                        if owner := incoming(query):
                            acknowledgement = answers.submit(self.acknowledge_widget, query)
                            workers[owner % len(workers)].submit(self.process, update, acknowledgement)
                    else:
                        msg = update.get("message") or update.get("callback_query", {}).get("message", {})
                        owner = msg.get("chat", {}).get("id", 0)
                        workers[owner % len(workers)].submit(self.process, update)
                    offset = update["update_id"] + 1
        finally:
            if self.miniapp_menu:
                self.miniapp_menu.stop()
            answers.shutdown(cancel_futures=True)
            for w in workers:
                w.shutdown(cancel_futures=True)


def main():
    parser = argparse.ArgumentParser(description="Agregatorik · Москва")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--console", action="store_true", help="интерактивная проверка без Telegram")
    mode.add_argument("--miniapp", action="store_true", help="бот и сервер Mini App на 127.0.0.1")
    args = parser.parse_args()
    if args.console:
        return console()
    token = telegram_token()
    if not re.fullmatch(r"[0-9]+:[\w-]{20,}", token):
        raise SystemExit("Задайте TELEGRAM_BOT_TOKEN, файл .local/telegram-token.txt или запустите python start.py.")
    allowed = None
    if source := os.environ.get("AGREGATORIK_ALLOWED_IDS", "").strip():
        ids = source.split(",")
        if not all(re.fullmatch(r"[1-9][0-9]{0,18}", x.strip()) for x in ids):
            raise SystemExit("AGREGATORIK_ALLOWED_IDS должен содержать числовые ID через запятую.")
        allowed = {int(x) for x in ids}
    lists = Lists()
    bot = Telegram(token, lists, allowed)
    if not args.miniapp:
        return bot.serve()
    try:
        port = int(os.getenv("AGREGATORIK_PORT", "8080"))
        if not 1 <= port <= 65535:
            raise ValueError("AGREGATORIK_PORT должен быть номером TCP-порта.")
        address = os.getenv("AGREGATORIK_PUBLIC_URL", "").strip()
        public = https_origin(address) if address else None
        url_file = public_url_file()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    try:
        with miniapp_server(port, None, token, allowed, lists) as server:
            print(f"Mini App слушает {server.local}.", flush=True)
            if allowed:
                def set_origin(origin):
                    server.public = origin

                bot.miniapp_menu = MiniAppMenu(
                    public, server.local, server.health, allowed, bot.set_miniapp_menu,
                    url_file=url_file, set_origin=set_origin,
                )
            bot.serve()
    except OSError:
        raise SystemExit(f"Не удалось запустить Mini App на 127.0.0.1:{port}.") from None


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
