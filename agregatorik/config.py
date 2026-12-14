"""Local configuration for the Telegram bot."""

import os
from pathlib import Path

TOKEN_FILE = Path('.local/telegram-token.txt')


def telegram_token():
    token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    if token:
        return token
    try:
        return TOKEN_FILE.read_text(encoding='utf-8-sig').strip()
    except FileNotFoundError:
        return ''
    except (OSError, UnicodeError):
        raise SystemExit('Не удалось прочитать .local/telegram-token.txt.') from None
