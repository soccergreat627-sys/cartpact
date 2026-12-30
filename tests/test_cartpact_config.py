import os
import unittest
from unittest.mock import patch

from core.cartpact_config import setting_key


class CartPactConfigTests(unittest.TestCase):
    @patch.dict(os.environ, {"ORDERWEAVE_V10": "1"}, clear=True)
    def test_fallback_and_explicit_disable(self):
        self.assertEqual(os.getenv(setting_key("V10")), "1")
        os.environ["CARTPACT_V10"] = "0"
        self.assertEqual(os.getenv(setting_key("V10")), "0")

    @patch.dict(os.environ, {"ORDERWEAVE_SKILLS_DIR": "old", "CARTPACT_SKILLS_DIR": ""}, clear=True)
    def test_empty_is_explicit(self):
        self.assertEqual(os.getenv(setting_key("SKILLS_DIR")), "")

    @patch.dict(os.environ, {}, clear=True)
    def test_unconfigured_defaults_are_unchanged(self):
        self.assertEqual(os.getenv(setting_key("V10"), "0"), "0")
        self.assertFalse(os.environ)
