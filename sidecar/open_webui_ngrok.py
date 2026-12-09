"""ngrok sidecar for Open WebUI.

Runs next to Open WebUI (for example in the same docker compose project) and gives it a stable public
URL. The URL opens only while Open WebUI has an admin account, so nobody can claim a new instance
through it; create the admin on localhost first. Uses only Open WebUI's public HTTP API
(GET /api/config), so it doesn't depend on Open WebUI's internals.

Environment:
  NGROK_AUTHTOKEN            required
  NGROK_DOMAIN               optional; blank uses your account's free dev domain
  NGROK_TRAFFIC_POLICY_FILE  optional path to a Traffic Policy YAML file
  UPSTREAM                   Open WebUI's address as this container sees it (default http://open-webui:8080)
  LOCAL_URL                  where you open Open WebUI on the host, for messages (default http://localhost:3000)
  CHECK_INTERVAL             seconds between checks (default 5)
"""

import asyncio
import json
import logging
import os
import signal
import sys
import urllib.error
import urllib.request

import ngrok

VERSION = "0.1.0"

log = logging.getLogger("open-webui-ngrok")


class Settings:
    def __init__(self, env=os.environ):
        self.authtoken = env.get("NGROK_AUTHTOKEN", "").strip()
        self.domain = env.get("NGROK_DOMAIN", "").strip().removeprefix("https://").strip("/")
        self.policy_file = env.get("NGROK_TRAFFIC_POLICY_FILE", "").strip()
        self.upstream = env.get("UPSTREAM", "http://open-webui:8080").rstrip("/")
        self.local_url = env.get("LOCAL_URL", "http://localhost:3000")
        self.interval = float(env.get("CHECK_INTERVAL", "5"))
        self.policy = ""
        if self.policy_file:
            with open(self.policy_file, encoding="utf-8") as f:
                self.policy = f.read()


def desired_state(config, has_policy: bool) -> tuple:
    """Decide from Open WebUI's /api/config whether the public URL should be open.

    Returns (open: bool, reason: str). `config` is None when Open WebUI isn't reachable.
    """
    if config is None:
        return False, "waiting for Open WebUI"
    if not (config.get("features") or {}).get("auth", True) and not has_policy:
        return False, (
            "Open WebUI's login is turned off (WEBUI_AUTH=False), so a public URL would give anyone full "
            "access. Turn login on, or set NGROK_TRAFFIC_POLICY_FILE to a policy that authenticates visitors."
        )
    if config.get("onboarding"):
        return False, "no admin account yet"
    return True, ""


def fetch_config(upstream: str):
    try:
        with urllib.request.urlopen(f"{upstream}/api/config", timeout=5) as resp:
            return json.load(resp)
    except (urllib.error.URLError, OSError, ValueError):
        return None


class Tunnel:
    def __init__(self, settings: Settings):
        self.s = settings
        self.session = None
        self.listener = None

    @property
    def is_open(self) -> bool:
        return self.listener is not None

    async def open(self):
        session = (
            await ngrok.SessionBuilder()
            .authtoken(self.s.authtoken)
            .client_info("open-webui-ngrok-sidecar", VERSION)
            .connect()
        )
        try:
            builder = session.http_endpoint().pooling_enabled(True).metadata("open-webui")
            if self.s.domain:
                builder = builder.domain(self.s.domain)
            if self.s.policy.strip():
                builder = builder.traffic_policy(self.s.policy)
            self.listener = await builder.listen_and_forward(self.s.upstream)
        except Exception:
            await session.close()
            raise
        self.session = session
        url = self.listener.url()
        log.info("Open WebUI is reachable at %s", url)
        expected = f"https://{self.s.domain}" if self.s.domain else ""
        if expected and url.rstrip("/") != expected:
            log.warning("ngrok gave %s, not %s; check NGROK_DOMAIN and WEBUI_URL", url, expected)

    async def close(self, reason: str):
        listener, session = self.listener, self.session
        self.listener = self.session = None
        for thing in (listener, session):
            if thing is not None:
                try:
                    await thing.close()
                except Exception:
                    pass
        if listener is not None:
            log.info("public URL closed (%s)", reason)


async def run(settings: Settings, stop: asyncio.Event):
    tunnel = Tunnel(settings)
    last_reason = None
    has_policy = bool(settings.policy.strip())
    while not stop.is_set():
        config = await asyncio.to_thread(fetch_config, settings.upstream)
        should_open, reason = desired_state(config, has_policy)
        if should_open and not tunnel.is_open:
            try:
                await tunnel.open()
                last_reason = None
            except Exception as e:
                log.error("couldn't open the ngrok endpoint: %s", e)
        elif not should_open:
            if tunnel.is_open and config is not None:
                await tunnel.close(reason)
            if reason != last_reason:
                if reason == "no admin account yet":
                    log.info("No admin account yet. Create one at %s; the public URL opens after that.", settings.local_url)
                else:
                    log.info(reason)
                last_reason = reason
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.interval)
        except asyncio.TimeoutError:
            pass
    await tunnel.close("stopping")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("ngrok").setLevel(logging.WARNING)
    try:
        settings = Settings()
    except OSError as e:
        log.error("can't read NGROK_TRAFFIC_POLICY_FILE: %s", e)
        return 2
    if not settings.authtoken:
        log.error("NGROK_AUTHTOKEN is not set. Get one at https://dashboard.ngrok.com/get-started/your-authtoken")
        return 2
    log.info("open-webui-ngrok sidecar %s, watching %s", VERSION, settings.upstream)

    async def _main():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(settings, stop)

    asyncio.run(_main())
    return 0


if __name__ == "__main__":
    sys.exit(main())
