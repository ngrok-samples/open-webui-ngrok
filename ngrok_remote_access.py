"""
title: ngrok Remote Access
author: ngrok
author_url: https://github.com/ngrok-samples/open-webui-ngrok
version: 0.1.2
license: MIT
description: Give this Open WebUI a stable public HTTPS URL through ngrok. Opens only while an admin account exists.
requirements: ngrok>=1.8.0
required_open_webui_version: 0.13.0
"""

# How it works
# - On startup, or when an admin enables this function, each Open WebUI worker that receives the
#   event starts a small reconcile loop. Every few seconds the loop compares what should be running
#   (function enabled, an admin exists, current Valves) with what is running, and opens, restarts or
#   closes the ngrok endpoint to match. That way a disable or a Valves change handled by one worker
#   reaches every worker, and the URL closes if the instance loses its admin.
# - Endpoints are pooled, so several workers or replicas share one URL.
# - The public URL is written to WEBUI_URL (so OAuth redirects use it) unless an admin has set a
#   different public URL, and every admin gets an inbox notification with the URL.
#
# Open WebUI internals used here (checked against v0.13.0-v0.14.0): Users.has_users, Functions,
# Config.get/upsert, OAUTH_PROVIDERS, WEBUI_AUTH, and the notifications helpers.

import asyncio
import hashlib
import logging
import os
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from pydantic import BaseModel, Field

VERSION = "0.1.2"
RECONCILE_SECONDS = 5
OVERRIDE_SECONDS = 10  # how long an enable/disable toggle overrides the saved state
CONNECT_TIMEOUT = 30  # seconds for connecting to ngrok or starting an endpoint
CLOSE_TIMEOUT = 5  # seconds for closing one; a dead connection must not hang a toggle
PROBE_SECONDS = 30  # how often to check that ngrok still serves the URL
# Lifecycle event names: Open WebUI 0.14 renamed the 0.13 ones.
ENABLING_EVENTS = ("function.enabling", "function.enable_started")
DISABLING_EVENTS = ("function.disabling", "function.disable_started")
STATE_ATTR = "ngrok_remote_access"
WEBUI_URL_SET_KEY = "ngrok_remote_access.webui_url"  # the WEBUI_URL this function last set
NGROK_DOMAIN_SUFFIXES = (
    ".ngrok-free.app",
    ".ngrok-free.dev",
    ".ngrok.app",
    ".ngrok.dev",
    ".ngrok.io",
    ".ngrok.pizza",
)

log = logging.getLogger("ngrok_remote_access")
log.setLevel(logging.INFO)


class Event:
    class Valves(BaseModel):
        NGROK_AUTHTOKEN: str = Field(
            default="",
            description="Your ngrok authtoken (dashboard.ngrok.com). Leave blank to use the NGROK_AUTHTOKEN environment variable.",
        )
        NGROK_DOMAIN: str = Field(
            default="",
            description="Leave blank to use your account's free dev domain, which never changes. Custom domains need a paid plan.",
        )
        TRAFFIC_POLICY: str = Field(
            default="",
            description="Optional ngrok traffic policy in YAML, for example OAuth or an IP allowlist in front of Open WebUI.",
        )
        SET_WEBUI_URL: bool = Field(
            default=True,
            description="Point WEBUI_URL at the public URL so sign-in redirects and links use it. A non-ngrok WEBUI_URL you set yourself is kept.",
        )

    def __init__(self):
        self.valves = self.Valves()

    async def event(
        self,
        event: dict,
        __event_name__: str = None,
        __id__: str = None,
        __app__=None,
        **kwargs,
    ):
        if __app__ is None or not __id__:
            return
        about_me = (event.get("subject") or {}).get("id") == __id__
        state = _state(__app__)

        if __event_name__ == "system.startup.completed":
            state.ensure_loop(__id__)
        elif __event_name__ in ENABLING_EVENTS + DISABLING_EVENTS and about_me:
            # Both fire before the change is saved, and the toggle waits for this handler. Hold the
            # new state briefly as an override until the database agrees, and work in the background.
            enabling = __event_name__ in ENABLING_EVENTS
            state.set_override(enabling)
            if enabling:
                state.stopped_fingerprint = ""  # turning it on again overrides a dashboard stop
            elif state.lock.locked():
                state.poke()  # an open or close is in progress; the loop closes the URL right after it
            else:
                await state.stop_listener("function disabled")
            state.ensure_loop(__id__)
        elif __event_name__ == "function.valves_updated" and about_me:
            state.ensure_loop(__id__)
        elif __event_name__ == "system.shutdown.started":
            await state.shutdown()


# -- per-process state ----------------------------------------------------------------------


def _state(app) -> "_State":
    state = getattr(app.state, STATE_ATTR, None)
    if state is None:
        state = _State()
        setattr(app.state, STATE_ATTR, state)
    return state


class _State:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.session = None  # kept across reopens: free accounts get 3 agent sessions, released slowly
        self.session_key = ""  # hash of the authtoken the session was opened with
        self.listener = None
        self.url = ""
        self.fingerprint = ""
        self.function_id = ""
        self.override = None  # True/False while an enable/disable toggle is being saved
        self.override_until = 0.0
        self.loop_task = None
        self.wake = asyncio.Event()
        self.reported = set()  # problems already logged, so the loop doesn't repeat them
        # Set from ngrok's own threads, where logging into Open WebUI isn't safe; the loop reports them.
        self.disconnect_error = ""
        self.stop_requested = False
        self.stopped_fingerprint = ""  # settings the dashboard stopped; reopen only when they change
        self.next_probe = 0.0

    def ensure_loop(self, function_id: str):
        self.function_id = function_id
        if self.loop_task is None or self.loop_task.done():
            self.loop_task = asyncio.create_task(self._loop())
            self.loop_task.add_done_callback(_log_task_error)
        else:
            self.poke()

    def set_override(self, active: bool):
        self.override = active
        self.override_until = asyncio.get_running_loop().time() + OVERRIDE_SECONDS

    def poke(self):
        self.wake.set()

    async def shutdown(self):
        if self.loop_task is not None:
            self.loop_task.cancel()
            self.loop_task = None
        await self.stop_listener("server shutting down", end_session=True)

    async def _loop(self):
        while True:
            try:
                keep_going = await self.reconcile()
            except Exception as e:  # keep the loop alive through transient errors
                self._report_once(f"loop-error:{e}", f"ngrok: {e}", level=logging.ERROR)
                keep_going = True
            if not keep_going:
                return
            self.wake.clear()
            try:
                # Re-check quickly while a toggle is being saved, so the override clears fast.
                timeout = 1 if self.override is not None else RECONCILE_SECONDS
                await asyncio.wait_for(self.wake.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass

    async def reconcile(self) -> bool:
        """Make the running endpoint match the desired state. Returns False when the loop should end."""
        from open_webui.models.functions import Functions

        function = await Functions.get_function_by_id(self.function_id)
        if function is None:
            await self.stop_listener("function deleted", end_session=True)
            return False
        active = function.is_active
        if self.override is not None:
            # Expire it so a later toggle handled by another worker isn't masked by this one.
            expired = asyncio.get_running_loop().time() > self.override_until
            if active == self.override or expired:
                self.override = None
            else:
                active = self.override
        if not active:
            await self.stop_listener("function disabled")
            return False

        valves = Event.Valves(**(await Functions.get_function_valves_by_id(self.function_id) or {}))

        if not await _has_admin():
            await self.stop_listener("no admin account")
            self._report_once(
                "no-admin",
                "ngrok: no admin account. Create one on this machine (localhost); the public URL stays closed until then.",
            )
            return True
        self.reported.discard("no-admin")

        problem = _config_problem(valves)
        if problem:
            await self.stop_listener("configuration problem", end_session=True)
            self._report_once(problem, f"ngrok: {problem}", level=logging.ERROR)
            return True

        fingerprint = _fingerprint(valves)
        if self.disconnect_error:
            error, self.disconnect_error = self.disconnect_error, ""
            log.warning("ngrok: lost the connection to ngrok (%s); reconnecting", error)
        if self.stop_requested:
            self.stop_requested = False
            self.stopped_fingerprint = fingerprint
            await self.stop_listener("stopped from the ngrok dashboard", end_session=True)
        if fingerprint == self.stopped_fingerprint:
            self._report_once(
                "stopped",
                "ngrok: this agent was stopped from the ngrok dashboard, so the URL stays closed. Turn the "
                "function off and on, or change its settings, to reopen it.",
            )
            return True
        self.reported.discard("stopped")

        fresh_session = False
        if self.listener is not None and fingerprint == self.fingerprint:
            if not await self._endpoint_offline():
                return True
            log.warning("ngrok: %s went offline; reconnecting", self.url)
            fresh_session = True

        async with self.lock:
            await self._close()
            if fresh_session:
                await self._end_session()
            await self._open(valves, fingerprint)
        return True

    async def _endpoint_offline(self) -> bool:
        """Ask ngrok whether it still serves our URL, at most every PROBE_SECONDS. Only ngrok's
        "endpoint offline" error counts; anything else, such as a policy denying the check, doesn't."""
        now = time.monotonic()
        if now < self.next_probe or not self.url:
            return False
        self.next_probe = now + PROBE_SECONDS
        return await asyncio.to_thread(_ngrok_says_offline, self.url)

    async def _open(self, valves: "Event.Valves", fingerprint: str):
        try:
            import ngrok
        except ImportError:
            self._report_once(
                "no-ngrok",
                "ngrok: the ngrok Python package isn't installed. Open WebUI skips plugin requirements when "
                "OFFLINE_MODE is on or ENABLE_PIP_INSTALL_FRONTMATTER_REQUIREMENTS is false; run "
                "`pip install ngrok` in Open WebUI's environment, then restart.",
                level=logging.ERROR,
            )
            return

        _route_ngrok_core_logs()
        authtoken = valves.NGROK_AUTHTOKEN or os.environ.get("NGROK_AUTHTOKEN", "")
        upstream = f"http://127.0.0.1:{int(os.environ.get('PORT', '8080'))}"

        session_key = hashlib.sha256(authtoken.encode()).hexdigest()
        if self.session is not None and self.session_key != session_key:
            await self._end_session()
        if self.session is None:
            builder = (
                ngrok.SessionBuilder()
                .authtoken(authtoken)
                .client_info("open-webui-ngrok", VERSION)
                .handle_disconnection(self._on_disconnect)
                .handle_stop_command(self._on_stop)
            )
            self.session = await _with_timeout(builder.connect(), CONNECT_TIMEOUT, "connecting to ngrok")
            self.session_key = session_key
        session = self.session
        try:
            builder = session.http_endpoint().pooling_enabled(True).metadata("open-webui")
            if valves.NGROK_DOMAIN.strip():
                builder = builder.domain(_bare_domain(valves.NGROK_DOMAIN))
            if valves.TRAFFIC_POLICY.strip():
                builder = builder.traffic_policy(valves.TRAFFIC_POLICY)
            listener = await _with_timeout(
                builder.listen_and_forward(upstream), CONNECT_TIMEOUT, "starting the endpoint"
            )
        except Exception as e:
            # ngrok refused the endpoint (a policy error, say): the session is fine, keep it.
            # Anything else, a timeout included, may mean a broken session, so start a fresh one next time.
            if not (e.args and e.args[0] == "failed to start listener"):
                await self._end_session()
            raise

        self.listener, self.url, self.fingerprint = listener, listener.url(), fingerprint
        self.next_probe = time.monotonic() + PROBE_SECONDS
        self.reported.clear()
        log.info("ngrok: Open WebUI is reachable at %s (pid %s)", self.url, os.getpid())

        notes = await _apply_webui_url(self.url, valves.SET_WEBUI_URL)
        notes += await _security_notes(self.url, valves)
        for note in notes:
            log.warning("ngrok: %s", note)
        await _notify_admins(self.url, notes, fingerprint)

    async def stop_listener(self, reason: str, end_session: bool = False):
        async with self.lock:
            await self._close(reason)
            if end_session:
                await self._end_session()

    async def _close(self, reason: str = ""):
        """Close the endpoint. The session stays open for the next one."""
        listener = self.listener
        self.listener = None
        self.url = self.fingerprint = ""
        if listener is not None:
            try:
                await _with_timeout(listener.close(), CLOSE_TIMEOUT, "closing the endpoint")
            except Exception:
                pass  # a dead connection can't close cleanly; ngrok drops the endpoint with it
            if reason:
                log.info("ngrok: public URL closed (%s)", reason)

    async def _end_session(self):
        session = self.session
        self.session, self.session_key = None, ""
        if session is not None:
            try:
                await _with_timeout(session.close(), CLOSE_TIMEOUT, "closing the ngrok session")
            except Exception:
                pass

    # ngrok calls these from its own threads: record what happened, and let the loop act on it.
    def _on_disconnect(self, addr, error):
        self.disconnect_error = str(error) or "unknown error"

    def _on_stop(self):
        self.stop_requested = True
        loop = self.loop_task.get_loop() if self.loop_task is not None else None
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self.poke)

    def _report_once(self, key: str, message: str, level: int = logging.WARNING):
        if key not in self.reported:
            self.reported.add(key)
            log.log(level, message)


# -- checks ---------------------------------------------------------------------------------


def _config_problem(valves: "Event.Valves") -> str:
    if not (valves.NGROK_AUTHTOKEN or os.environ.get("NGROK_AUTHTOKEN")):
        return "no authtoken. Paste it into this function's Valves, or set NGROK_AUTHTOKEN."
    if not _webui_auth_enabled() and not valves.TRAFFIC_POLICY.strip():
        return (
            "Open WebUI's login is turned off (WEBUI_AUTH=False), so a public URL would give anyone full "
            "access. Turn login on, or add a TRAFFIC_POLICY that authenticates visitors."
        )
    return ""


def _fingerprint(valves: "Event.Valves") -> str:
    material = "\0".join(
        [
            valves.NGROK_AUTHTOKEN or os.environ.get("NGROK_AUTHTOKEN", ""),
            _bare_domain(valves.NGROK_DOMAIN),
            valves.TRAFFIC_POLICY.strip(),
        ]
    )
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def _bare_domain(value: str) -> str:
    value = value.strip()
    if "://" in value:
        value = urlparse(value).hostname or ""
    return value.strip("/").lower()


def _is_replaceable_webui_url(current: str, new_url: str, last_set: str = "") -> bool:
    """WEBUI_URL values we may overwrite: empty, a URL this function set (so switching between custom
    domains follows along), an ngrok URL, or a localhost URL. Anything else was set by hand."""
    if not current or current.rstrip("/") in (new_url.rstrip("/"), last_set.rstrip("/") or None):
        return True
    host = (urlparse(current).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return True
    return host.endswith(NGROK_DOMAIN_SUFFIXES)


# -- Open WebUI internals --------------------------------------------------------------------


async def _has_admin() -> bool:
    from open_webui.models.users import Users

    return await Users.has_users()


def _webui_auth_enabled() -> bool:
    try:
        from open_webui.env import WEBUI_AUTH
    except ImportError:
        return True
    return bool(WEBUI_AUTH)


async def _apply_webui_url(url: str, enabled: bool) -> list:
    if not enabled:
        return [f"WEBUI_URL was left unchanged. Set it to {url} if you sign in with OAuth/SSO."]
    from open_webui.models.config import Config

    current = (await Config.get("webui.url", "")) or ""
    last_set = (await Config.get(WEBUI_URL_SET_KEY, "")) or ""
    if not _is_replaceable_webui_url(current, url, last_set):
        return [
            f"WEBUI_URL is set to {current}, so it was kept. Sign-in redirects and links will use that "
            f"address. To use {url} instead, change it in Admin Settings > General."
        ]
    if current.rstrip("/") != url.rstrip("/"):
        await Config.upsert({"webui.url": url, WEBUI_URL_SET_KEY: url})
        log.info("ngrok: WEBUI_URL set to %s", url)
    elif last_set.rstrip("/") != url.rstrip("/"):
        await Config.upsert({WEBUI_URL_SET_KEY: url})
    return []


async def _security_notes(url: str, valves: "Event.Valves") -> list:
    notes = []
    try:
        from open_webui.models.config import Config

        if await Config.get("ui.enable_signup", False):
            notes.append(
                "Sign-up is open, so anyone with the URL can request an account (new accounts wait for "
                "admin approval by default). Turn it off in Admin Settings > General if you don't need it."
            )
    except Exception:
        pass
    try:
        from open_webui.config import OAUTH_PROVIDERS

        for provider in OAUTH_PROVIDERS:
            notes.append(
                f"Add {url}/oauth/{provider}/login/callback as an allowed redirect URL in your {provider} "
                "OAuth app, or sign-in through the public URL will fail."
            )
    except Exception:
        pass
    if not valves.TRAFFIC_POLICY.strip():
        notes.append(
            "Anyone can reach the login page. For extra protection, add a TRAFFIC_POLICY with OAuth or an IP allowlist."
        )
    return notes


async def _notify_admins(url: str, notes: list, fingerprint: str) -> None:
    """One inbox entry per admin per configuration. The key dedupes across workers and restarts."""
    try:
        from open_webui.internal.db import get_async_db
        from open_webui.models.notifications import emit_changes, insert_notifications
        from open_webui.models.users import Users
    except ImportError:
        return  # inbox not available in this version; the URL is in the logs
    message = f"Open WebUI is reachable at {url}"
    if notes:
        message += "\n\n" + "\n\n".join(f"- {note}" for note in notes)
    try:
        admins = (await Users.get_users(filter={"roles": ["admin"]}))["users"]
        async with get_async_db() as db:
            notified = await insert_notifications(
                recipients={admin.id: "system.announcement" for admin in admins},
                event_key=f"ngrok-remote-access:{url}:{fingerprint}",
                data={"message": message[:2000]},
                db=db,
            )
            await db.commit()
        await emit_changes(notified)
    except Exception as e:
        log.warning("ngrok: couldn't post the admin notification (%s); the URL is %s", e, url)


async def _with_timeout(awaitable, seconds: float, what: str):
    try:
        return await asyncio.wait_for(awaitable, timeout=seconds)
    except asyncio.TimeoutError:
        raise TimeoutError(f"timed out {what} after {seconds:g}s") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Stop at a redirect (an OAuth policy's sign-in page, say) instead of following it."""

    def redirect_request(self, *args, **kwargs):
        return None


def _ngrok_says_offline(url: str) -> bool:
    """True only when ngrok answers that no endpoint serves `url` (ERR_NGROK_3200). Any other answer,
    including a Traffic Policy denying or redirecting the request, or a network error, is not "offline"."""
    request = urllib.request.Request(
        f"{url}/health", headers={"ngrok-skip-browser-warning": "1", "User-Agent": f"open-webui-ngrok/{VERSION}"}
    )
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(request, timeout=10):
            return False
    except urllib.error.HTTPError as e:
        return e.code == 404 and b"ERR_NGROK_3200" in e.read(8192)
    except Exception:
        return False


def _route_ngrok_core_logs() -> None:
    """ngrok's Rust core logs into Python from native threads with a shallow call stack. Open WebUI's
    root log handler calls sys._getframe(6) and raises on those records, so give the `ngrok` logger its
    own handler, warnings and above only."""
    core = logging.getLogger("ngrok")
    if getattr(core, "_owui_routed", False):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | ngrok core - %(message)s"))
    core.handlers = [handler]
    core.setLevel(logging.WARNING)
    core.propagate = False
    core._owui_routed = True


def _log_task_error(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.error("ngrok: %s", task.exception())
