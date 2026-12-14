import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agregatorik.config import telegram_token


class TokenConfigurationTests(unittest.TestCase):
    def test_file_fallback_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'token.txt'
            with patch('agregatorik.config.TOKEN_FILE', path), patch.dict(os.environ, {}, clear=True):
                self.assertEqual(telegram_token(), '')
                path.write_text('file-token\n', encoding='utf-8')
                self.assertEqual(telegram_token(), 'file-token')
                with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'env-token'}):
                    self.assertEqual(telegram_token(), 'env-token')
                path.write_text('replacement\n', encoding='utf-8')
                self.assertEqual(telegram_token(), 'replacement')
