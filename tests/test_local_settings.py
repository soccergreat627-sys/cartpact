import os
import unittest
from unittest.mock import patch

from core.redis_settings import redis_connection_url


class RedisSettingsTests(unittest.TestCase):
    @patch.dict(os.environ, {}, clear=True)
    def test_defaults_do_not_embed_credentials(self):
        self.assertEqual(redis_connection_url(), "redis://127.0.0.1:6380/0")

    @patch.dict(os.environ, {"REDIS_PASSWORD": "a:/@ b", "REDIS_PORT": "6410"}, clear=True)
    def test_local_password_is_url_encoded(self):
        self.assertEqual(redis_connection_url(), "redis://:a%3A%2F%40%20b@127.0.0.1:6410/0")

    @patch.dict(os.environ, {"REDIS_URL": "rediss://cache.example.org/1", "REDIS_PASSWORD": "unused"})
    def test_full_url_takes_precedence(self):
        self.assertEqual(redis_connection_url(), "rediss://cache.example.org/1")
