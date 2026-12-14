"""Verify Telegram initData once and maintain short, in-memory bearer sessions."""

import hashlib
import hmac
import json
import re
import secrets
import time
from collections import defaultdict, deque
from threading import Lock
from urllib.parse import parse_qsl

LOGIN_AGE = 300
SESSION_AGE = 1200


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def verify_init_data(raw, secret, now):
    try:
        if not isinstance(raw, str) or not 1 <= len(raw) <= 8192:
            raise ValueError
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=32, errors="strict")
        fields = dict(pairs)
        if len(fields) != len(pairs) or any(
            not re.fullmatch(r"[a-z_]{1,48}", name) or "\n" in value or "\r" in value
            for name, value in pairs
        ):
            raise ValueError
        digest = fields.pop("hash")
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError
        signed = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        expected = hmac.new(secret, signed.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(digest, expected):
            raise ValueError
        date = fields["auth_date"]
        if not re.fullmatch(r"[0-9]{1,12}", date):
            raise ValueError
        opened = int(date)
        owner = json.loads(fields["user"])["id"]
        if type(owner) is not int or not 0 < owner < 2**52 or not 0 <= now - opened <= LOGIN_AGE:
            raise ValueError
        return owner, digest, opened
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise APIError(401, "Откройте Mini App заново из Telegram.") from None


class MiniAppAuth:
    def __init__(self, token, allowed, lists):
        self.secret = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
        self.allowed = frozenset(allowed or ())
        self.lists = lists
        self.sessions = {}
        self.requests = defaultdict(deque)
        self.lock = Lock()

    def rate_limit(self, key, limit):
        now = time.monotonic()
        with self.lock:
            times = self.requests[key]
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= limit:
                raise APIError(429, "Слишком много запросов. Повторите через минуту.")
            times.append(now)

    def login(self, raw):
        self.rate_limit("login", 60)
        if not self.allowed:
            raise APIError(403, "Веб-доступ к покупкам пока закрыт.")
        now = int(time.time())
        owner, digest, opened = verify_init_data(raw, self.secret, now)
        if owner not in self.allowed:
            raise APIError(403, "Этот аккаунт не участвует в закрытом пилоте.")
        if not self.lists.claim_miniapp_login(digest, opened + LOGIN_AGE, now):
            raise APIError(401, "Откройте Mini App заново из Telegram.")
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {key: pair for key, pair in self.sessions.items() if pair[1] > now}
            self.sessions[token] = (owner, now + SESSION_AGE)
        return token

    def owner(self, header):
        scheme, _, token = header.partition(" ")
        if scheme == "Bearer" and re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            with self.lock:
                pair = self.sessions.get(token)
            if pair and pair[1] > time.time():
                return pair[0]
        raise APIError(401, "Сеанс завершён. Откройте Mini App заново из Telegram.")
