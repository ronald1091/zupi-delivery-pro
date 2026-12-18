import unittest
from email.message import Message
from http.cookies import SimpleCookie

from preview_security import (
    is_allowed_host_header,
    is_allowed_origin_header,
    is_render_preview_origin,
    preview_cookie_attributes,
)


ORIGIN = "https://zupi-teste.onrender.com"
HOST = "zupi-teste.onrender.com"


class PreviewOriginTests(unittest.TestCase):
    def test_valid_canonical_render_origins(self):
        for origin in (ORIGIN, "https://a.onrender.com", "https://9.onrender.com:443", "https://" + "a" * 63 + ".onrender.com"):
            with self.subTest(origin=origin):
                self.assertTrue(is_render_preview_origin(origin))

    def test_reject_noncanonical_or_unsafe_origin_forms(self):
        bad = [
            None, True, 42, b"https://a.onrender.com", "", "null", "*",
            "http://a.onrender.com", "HTTPS://a.onrender.com", "https://A.onrender.com",
            "https://a.ONRENDER.com", "https://onrender.com", "https://.onrender.com",
            "https://*.onrender.com", "https://a.*.onrender.com", "https://a.b.onrender.com",
            "https://a.onrender.com.evil.example", "https://evil.example", "https://localhost",
            "https://127.0.0.1", "https://[::1]", "https://-a.onrender.com",
            "https://a-.onrender.com", "https://a_b.onrender.com", "https://" + "a" * 64 + ".onrender.com",
            "https://á.onrender.com", "https://ａ.onrender.com", "https://a.onrender.com.",
            "https://user@a.onrender.com", "https://user:pass@a.onrender.com",
            "https://a.onrender.com/", "https://a.onrender.com/path", "https://a.onrender.com?",
            "https://a.onrender.com?q=1", "https://a.onrender.com#", "https://a.onrender.com#x",
            "https://a.onrender.com:80", "https://a.onrender.com:444", "https://a.onrender.com:",
            "https://a.onrender.com:0443", "https://a.onrender.com:443:443",
            "https://a.onrender.com\\@evil.example", "https://a.onrender.com%2f",
            " https://a.onrender.com", "https://a.onrender.com ", "https://a.onrender.com\n",
            "https://a.onrender.com\r\nX-Test: x", "https://a.onrender.com\x00",
            "https://a.onrender.com https://a.onrender.com",
        ]
        for origin in bad:
            with self.subTest(origin=origin):
                self.assertFalse(is_render_preview_origin(origin))

    def test_origin_exact_and_fail_closed(self):
        self.assertTrue(is_allowed_origin_header([ORIGIN], ORIGIN))
        self.assertTrue(is_allowed_origin_header((ORIGIN,), ORIGIN))
        for value in (None, [], [None], ["null"], ["*"], [ORIGIN, ORIGIN],
                      [ORIGIN + " " + ORIGIN], [ORIGIN + "/"],
                      ["https://other.onrender.com"], ORIGIN):
            with self.subTest(value=value):
                self.assertFalse(is_allowed_origin_header(value, ORIGIN))
        for configured in (None, "*", "http://zupi-teste.onrender.com", ORIGIN + "/", "https://other.example"):
            with self.subTest(configured=configured):
                self.assertFalse(is_allowed_origin_header([ORIGIN], configured))

    def test_explicit_default_port_must_match_exactly(self):
        port_origin = ORIGIN + ":443"
        self.assertTrue(is_allowed_origin_header([port_origin], port_origin))
        self.assertFalse(is_allowed_origin_header([ORIGIN], port_origin))
        self.assertFalse(is_allowed_origin_header([port_origin], ORIGIN))


class PreviewHostTests(unittest.TestCase):
    def test_host_exact_and_fail_closed(self):
        self.assertTrue(is_allowed_host_header([HOST], ORIGIN))
        self.assertTrue(is_allowed_host_header((HOST,), ORIGIN))
        for value in (None, [], [None], HOST, [HOST, HOST], [HOST + ", " + HOST],
                      [HOST + "."], [HOST.upper()], [HOST + ":443"], [HOST + ":80"],
                      ["other.onrender.com"], [HOST + ".evil.example"], ["user@" + HOST],
                      [HOST + "/"], [HOST + "\r\nX-Forwarded-Host: " + HOST]):
            with self.subTest(value=value):
                self.assertFalse(is_allowed_host_header(value, ORIGIN))
        for configured in (None, "*", ORIGIN + "/", "https://evil.example"):
            with self.subTest(configured=configured):
                self.assertFalse(is_allowed_host_header([HOST], configured))

    def test_port_spelling_and_missing_or_duplicate_fields(self):
        self.assertTrue(is_allowed_host_header([HOST + ":443"], ORIGIN + ":443"))
        self.assertFalse(is_allowed_host_header([HOST], ORIGIN + ":443"))
        headers = Message()
        self.assertFalse(is_allowed_host_header(headers.get_all("Host"), ORIGIN))
        headers.add_header("Host", HOST)
        self.assertTrue(is_allowed_host_header(headers.get_all("Host"), ORIGIN))
        headers.add_header("Host", HOST)
        self.assertFalse(is_allowed_host_header(headers.get_all("Host"), ORIGIN))

    def test_duplicate_origin_fields_are_rejected(self):
        headers = Message()
        self.assertFalse(is_allowed_origin_header(headers.get_all("Origin"), ORIGIN))
        headers.add_header("Origin", ORIGIN)
        self.assertTrue(is_allowed_origin_header(headers.get_all("Origin"), ORIGIN))
        headers.add_header("Origin", ORIGIN)
        self.assertFalse(is_allowed_origin_header(headers.get_all("Origin"), ORIGIN))


class PreviewCookieTests(unittest.TestCase):
    def test_cookie_is_secure_http_only_host_only_and_strict(self):
        cookie = SimpleCookie()
        cookie.load("session=abc" + preview_cookie_attributes(ORIGIN))
        morsel = cookie["session"]
        self.assertTrue(morsel["secure"])
        self.assertTrue(morsel["httponly"])
        self.assertEqual(morsel["samesite"], "Strict")
        self.assertEqual(morsel["path"], "/")
        self.assertEqual(morsel["domain"], "")
        self.assertEqual(preview_cookie_attributes(ORIGIN), preview_cookie_attributes(ORIGIN + ":443"))

    def test_invalid_configuration_never_returns_cookie_attributes(self):
        for bad in (None, "", "*", "http://zupi-teste.onrender.com", ORIGIN + "/", "https://attacker.example"):
            with self.subTest(origin=bad):
                with self.assertRaises(ValueError):
                    preview_cookie_attributes(bad)


if __name__ == "__main__":
    unittest.main()
