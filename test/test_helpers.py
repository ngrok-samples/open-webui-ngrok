"""Unit tests for the function's pure helpers. Run inside the Open WebUI image, which has pydantic:

docker run --rm --entrypoint python3 -v "$PWD:/src" -w /src ghcr.io/open-webui/open-webui:v0.14.0 \
  -m unittest discover -s test -p 'test_helpers.py'
"""

import importlib.util
import os
import pathlib
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "ngrok_remote_access", pathlib.Path(__file__).resolve().parent.parent / "ngrok_remote_access.py"
)
fn = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fn)

URL = "https://example-name.ngrok-free.dev"


class ReplaceableWebuiUrl(unittest.TestCase):
    def test_empty_or_same(self):
        self.assertTrue(fn._is_replaceable_webui_url("", URL))
        self.assertTrue(fn._is_replaceable_webui_url(URL + "/", URL))

    def test_custom_domain_this_function_set(self):
        # Switching between custom domains replaces the one this function set, not one set by hand.
        self.assertTrue(fn._is_replaceable_webui_url("https://chat.example.com", "https://ai.example.com", "https://chat.example.com/"))
        self.assertFalse(fn._is_replaceable_webui_url("https://chat.example.com", "https://ai.example.com", "https://other.example.com"))
        self.assertFalse(fn._is_replaceable_webui_url("https://chat.example.com", "https://ai.example.com", ""))

    def test_localhost(self):
        for current in ("http://localhost:3000", "http://127.0.0.1:8080", "http://0.0.0.0:8080"):
            self.assertTrue(fn._is_replaceable_webui_url(current, URL), current)

    def test_other_ngrok_domains(self):
        for current in ("https://old.ngrok-free.app", "https://team.ngrok.app", "https://x.ngrok.io"):
            self.assertTrue(fn._is_replaceable_webui_url(current, URL), current)

    def test_admin_set_domains_are_kept(self):
        for current in ("https://chat.example.com", "https://ngrok-free.dev.evil.com", "https://notngrok.app"):
            self.assertFalse(fn._is_replaceable_webui_url(current, URL), current)


class BareDomain(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(fn._bare_domain(" Chat.Example.com "), "chat.example.com")
        self.assertEqual(fn._bare_domain("https://chat.example.com/"), "chat.example.com")
        self.assertEqual(fn._bare_domain(""), "")


class Fingerprint(unittest.TestCase):
    def valves(self, **kw):
        return fn.Event.Valves(NGROK_AUTHTOKEN="t", **kw)

    def test_stable_for_equivalent_settings(self):
        a = fn._fingerprint(self.valves(NGROK_DOMAIN="chat.example.com"))
        b = fn._fingerprint(self.valves(NGROK_DOMAIN="https://Chat.example.com/"))
        self.assertEqual(a, b)

    def test_changes_with_policy_or_domain(self):
        base = fn._fingerprint(self.valves())
        self.assertNotEqual(base, fn._fingerprint(self.valves(TRAFFIC_POLICY="on_http_request: []")))
        self.assertNotEqual(base, fn._fingerprint(self.valves(NGROK_DOMAIN="a.example.com")))

    def test_ignores_set_webui_url(self):
        self.assertEqual(fn._fingerprint(self.valves()), fn._fingerprint(self.valves(SET_WEBUI_URL=False)))


class ConfigProblem(unittest.TestCase):
    def test_needs_authtoken(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIn("no authtoken", fn._config_problem(fn.Event.Valves()))

    def test_env_authtoken_is_enough(self):
        with mock.patch.dict(os.environ, {"NGROK_AUTHTOKEN": "t"}, clear=True), mock.patch.object(
            fn, "_webui_auth_enabled", return_value=True
        ):
            self.assertEqual(fn._config_problem(fn.Event.Valves()), "")

    def test_no_login_needs_a_policy(self):
        with mock.patch.object(fn, "_webui_auth_enabled", return_value=False):
            self.assertIn("WEBUI_AUTH=False", fn._config_problem(fn.Event.Valves(NGROK_AUTHTOKEN="t")))
            self.assertEqual(
                fn._config_problem(fn.Event.Valves(NGROK_AUTHTOKEN="t", TRAFFIC_POLICY="on_http_request: []")), ""
            )


class OfflineProbe(unittest.TestCase):
    """_ngrok_says_offline must only report ngrok's "endpoint offline" error, never a policy's answer."""

    @classmethod
    def setUpClass(cls):
        import http.server
        import threading

        responses = {
            "/offline/health": (404, b"<html>ERR_NGROK_3200 The endpoint is offline.</html>"),
            "/app-404/health": (404, b"Not Found"),
            "/denied/health": (403, b"denied by traffic policy"),
            "/up/health": (200, b"{}"),
            "/oauth/health": (302, b""),
        }
        cls.redirects = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = responses.get(self.path, (500, b"followed a redirect"))
                if self.path not in responses:
                    Handler.followed = True
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/elsewhere")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_only_ngrok_offline_counts(self):
        self.assertTrue(fn._ngrok_says_offline(f"{self.base}/offline"))
        for path in ("/app-404", "/denied", "/up", "/oauth"):
            self.assertFalse(fn._ngrok_says_offline(f"{self.base}{path}"), path)

    def test_does_not_follow_redirects(self):
        fn._ngrok_says_offline(f"{self.base}/oauth")
        self.assertFalse(getattr(self.server.RequestHandlerClass, "followed", False))

    def test_network_errors_are_not_offline(self):
        self.assertFalse(fn._ngrok_says_offline("http://127.0.0.1:9"))


if __name__ == "__main__":
    unittest.main()
