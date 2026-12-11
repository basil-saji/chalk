import sys
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4


@skipUnless(sys.platform == "win32", "requires Windows Credential Manager")
class Credentials(TestCase):
    def test_gemini_key_storage_is_independent(self):
        import win32cred
        from chalk import windows

        suffix = str(uuid4())
        subq = f"Chalk/Test/SubQ/{suffix}"
        gemini = f"Chalk/Test/Gemini/{suffix}"
        stores = {"subq": (subq, "SUBQ_API_KEY"), "gemini": (gemini, "GEMINI_API_KEY")}
        with (patch.object(windows, "KEY_STORES", stores),
              patch.dict("os.environ", {"SUBQ_API_KEY": "", "GEMINI_API_KEY": "fixture-env"})):
            try:
                windows.save_key("fixture-subq", "subq")
                windows.save_key("fixture-gemini", "gemini")
                self.assertEqual(windows.read_key("gemini"), "fixture-gemini")
                self.assertEqual(windows.read_key(), "fixture-subq")
                windows.save_key("", "gemini")
                self.assertEqual(windows.read_key("gemini"), "fixture-env")
                self.assertEqual(windows.read_key("subq"), "fixture-subq")
            finally:
                for target in (subq, gemini):
                    try:
                        win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC)
                    except Exception as exc:
                        if getattr(exc, "winerror", None) != 1168:
                            raise

    def test_key_roundtrip_and_removal(self):
        import win32cred
        from chalk import windows

        target = f"Chalk/Test/{uuid4()}"
        credential_type = win32cred.CRED_TYPE_GENERIC
        save = win32cred.CredWrite
        read = win32cred.CredRead
        delete = win32cred.CredDelete

        def save_fixture(entry):
            save({**entry, "TargetName": target})

        key = "subq-fixture-key_1234"
        with (patch.object(win32cred, "CredWrite", side_effect=save_fixture),
              patch.object(win32cred, "CredRead", side_effect=lambda *_: read(target, credential_type)),
              patch.object(win32cred, "CredDelete", side_effect=lambda *_: delete(target, credential_type)),
              patch.dict("os.environ", {"SUBQ_API_KEY": "environment-fixture"})):
            try:
                windows.save_key(key)
                self.assertEqual(windows.read_key(), key)
                windows.save_key("")
                self.assertEqual(windows.read_key(), "environment-fixture")
            finally:
                windows.save_key("")
