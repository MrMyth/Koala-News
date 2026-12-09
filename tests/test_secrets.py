import sys
import unittest
from unittest.mock import Mock, patch

from app.core.secrets import SecretError, protect_secret, unprotect_secret


class SecretTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_dpapi_roundtrip_does_not_store_plaintext(self):
        protected = protect_secret("пароль с юникодом")
        self.assertTrue(protected.startswith("dpapi:"))
        self.assertNotIn("пароль", protected)
        self.assertEqual(unprotect_secret(protected), "пароль с юникодом")
        self.assertEqual(protect_secret(""), "")
        self.assertEqual(unprotect_secret(""), "")

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_invalid_protected_value_is_rejected(self):
        for value in ("dpapi:not-base64", "dpapi:", "dpapi:YWJj"):
            with self.subTest(value=value), self.assertRaises(SecretError):
                unprotect_secret(value)

    def test_dpapi_protection_failure_is_wrapped(self):
        library = Mock()
        library.CryptProtectData.return_value = 0
        with patch("app.core.secrets.sys.platform", "win32"), \
                patch("app.core.secrets._crypt32", return_value=library):
            with self.assertRaisesRegex(SecretError, "credential protection failed"):
                protect_secret("test-only-secret")
        library.CryptProtectData.assert_called_once()
        self.assertEqual(library.CryptProtectData.call_args.args[5], 1)

    def test_dpapi_unprotection_failure_is_wrapped(self):
        library = Mock()
        library.CryptUnprotectData.return_value = 0
        with patch("app.core.secrets.sys.platform", "win32"), \
                patch("app.core.secrets._crypt32", return_value=library):
            with self.assertRaisesRegex(SecretError, "credential unprotection failed"):
                unprotect_secret("dpapi:YWJj")
        library.CryptUnprotectData.assert_called_once()
        self.assertEqual(library.CryptUnprotectData.call_args.args[5], 1)

    def test_invalid_base64_and_empty_payload_are_rejected_before_dpapi(self):
        with patch("app.core.secrets.sys.platform", "win32"), \
                patch("app.core.secrets._crypt32") as crypt32:
            for value in ("dpapi:not-base64", "dpapi:", "dpapi:====", "dpapi:YW Jj"):
                with self.subTest(value=value), self.assertRaises(SecretError):
                    unprotect_secret(value)
        crypt32.assert_not_called()

    def test_non_windows_rejects_plaintext_and_protection_without_dpapi(self):
        value = "test-only-plaintext"
        with patch("app.core.secrets.sys.platform", "linux"), \
                patch("app.core.secrets._crypt32") as crypt32:
            with self.assertRaises(SecretError):
                protect_secret(value)
            with self.assertRaises(SecretError):
                unprotect_secret(value)
            self.assertEqual(protect_secret(""), "")
            self.assertEqual(unprotect_secret(""), "")
        crypt32.assert_not_called()

    def test_non_windows_rejects_protected_payload_without_calling_dpapi(self):
        with patch("app.core.secrets.sys.platform", "linux"), \
                patch("app.core.secrets._crypt32") as crypt32:
            with self.assertRaisesRegex(SecretError, "require Windows"):
                unprotect_secret("dpapi:YWJj")
        crypt32.assert_not_called()


if __name__ == "__main__":
    unittest.main()
