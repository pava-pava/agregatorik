"""Local launcher. No Telegram credentials stored on disk."""

import getpass
import os

from agregatorik.__main__ import main

if __name__ == "__main__":
    if not os.getenv("TELEGRAM_BOT_TOKEN"):
        os.environ["TELEGRAM_BOT_TOKEN"] = getpass.getpass("Токен Telegram от @BotFather (ввод скрыт): ")
    try:
        main()
    except KeyboardInterrupt:
        pass
