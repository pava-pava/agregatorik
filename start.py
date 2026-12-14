"""Local launcher with optional hidden token input."""

import getpass
import os

from agregatorik.__main__ import main
from agregatorik.config import telegram_token

if __name__ == "__main__":
    if not telegram_token():
        os.environ["TELEGRAM_BOT_TOKEN"] = getpass.getpass("Токен Telegram от @BotFather (ввод скрыт): ")
    try:
        main()
    except KeyboardInterrupt:
        pass
