"""Unit tests for the sidecar's decision logic. Run inside the sidecar image, which has ngrok installed:

docker build -t open-webui-ngrok-sidecar:test sidecar
docker run --rm --entrypoint python -v "$PWD:/src:ro" -w /src open-webui-ngrok-sidecar:test \
  -m unittest discover -s test -p 'test_sidecar.py'
"""

import importlib.util
import pathlib
import unittest

SPEC = importlib.util.spec_from_file_location(
    "open_webui_ngrok", pathlib.Path(__file__).resolve().parent.parent / "sidecar" / "open_webui_ngrok.py"
)
sidecar = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sidecar)


class DesiredState(unittest.TestCase):
    def test_unreachable_waits(self):
        self.assertEqual(sidecar.desired_state(None, False), (False, "waiting for Open WebUI"))

    def test_onboarding_stays_closed(self):
        config = {"onboarding": True, "features": {"auth": True}}
        self.assertEqual(sidecar.desired_state(config, False), (False, "no admin account yet"))
        self.assertEqual(sidecar.desired_state(config, True)[0], False)

    def test_admin_exists_opens(self):
        self.assertEqual(sidecar.desired_state({"features": {"auth": True}}, False), (True, ""))

    def test_no_login_needs_a_policy(self):
        config = {"features": {"auth": False}}
        is_open, reason = sidecar.desired_state(config, False)
        self.assertFalse(is_open)
        self.assertIn("WEBUI_AUTH=False", reason)
        self.assertEqual(sidecar.desired_state(config, True), (True, ""))


class Settings(unittest.TestCase):
    def test_defaults_and_domain_cleanup(self):
        s = sidecar.Settings({"NGROK_AUTHTOKEN": " t ", "NGROK_DOMAIN": "https://x.ngrok-free.dev/"})
        self.assertEqual(s.authtoken, "t")
        self.assertEqual(s.domain, "x.ngrok-free.dev")
        self.assertEqual(s.upstream, "http://open-webui:8080")
        self.assertEqual(s.interval, 5.0)
        self.assertEqual(s.policy, "")


if __name__ == "__main__":
    unittest.main()
