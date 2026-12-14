import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml
from cryptography.exceptions import InvalidTag

from morning.portable import AAD, decrypt_bundle, encrypt_bundle, import_bundle, unprotect
from morning.runtime import read_login_credentials, read_google_credentials, read_gemini_key


class PortableTests(unittest.TestCase):
    def payload(self):
        return {
            "settings": {"google": {}, "browser": {"bomnal": {"channel": "chromium"}}},
            "google": {"type": "authorized_user", "refresh_token": "synthetic-refresh"},
            "gemini": "synthetic-ai-key",
            "accounts": {"bomnal": {"username": "synthetic-user", "password": "synthetic-password"}},
            "sessions": {"bomnal": {"cookies": [], "origins": [], "sessionStorage": {}}},
        }

    def test_encrypted_bundle_and_wrong_password(self):
        payload = self.payload()
        encrypted = encrypt_bundle(payload, "a-strong-synthetic-transfer-password")
        self.assertNotIn(b"synthetic-password", encrypted)
        self.assertNotIn(b"a-strong-synthetic-transfer-password", encrypted)
        self.assertEqual(decrypt_bundle(encrypted, "a-strong-synthetic-transfer-password"), payload)
        with self.assertRaises(InvalidTag):
            decrypt_bundle(encrypted, "incorrect-password")

    def test_tampering_is_rejected(self):
        data = json.loads(encrypt_bundle(self.payload(), "synthetic-password"))
        import base64
        ciphertext = bytearray(base64.b64decode(data["ciphertext"]))
        ciphertext[0] ^= 1
        data["ciphertext"] = base64.b64encode(ciphertext).decode()
        with self.assertRaises(InvalidTag):
            decrypt_bundle(json.dumps(data).encode(), "synthetic-password")

    def test_new_computer_import_reprotects_and_preserves_existing_settings(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"MORNING_ROUTINE_HOME": folder}):
            root = Path(folder)
            import_bundle(self.payload())
            self.assertEqual(read_login_credentials("bomnal")["password"], "synthetic-password")
            self.assertIsNone(read_login_credentials("mitchu"))
            self.assertEqual(read_gemini_key(), "synthetic-ai-key")
            config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(read_google_credentials(config["google"]["credentials_path"])["refresh_token"],
                             "synthetic-refresh")
            session = root / "auth/bomnal.dpapi"
            self.assertEqual(json.loads(unprotect(session.read_bytes(), b"MorningRoutineAutomation:bomnal"))["cookies"], [])
            self.assertNotIn("synthetic-password", (root / "config.yaml").read_text(encoding="utf-8"))
            self.assertNotIn(b"synthetic-password", (root / "auth/bomnal-login.dpapi").read_bytes())
            with self.assertRaises(ValueError):
                import_bundle(self.payload())


if __name__ == "__main__":
    unittest.main()
