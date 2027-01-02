"""Overture Premium remote access: this home at https://<three-words>.overture-remote.link.

The box dials out to Conductor over one WebSocket (the tunnel) and answers visitors'
requests from its own Home Assistant, so nobody opens a port on their router. See
Conductor's src/remote_home_do.js for the frame format.

Safety rules, checked before remote access turns on and again on every reconnect:
- The box has been claimed (the image's home-network auto-login is gone) and no
  trusted-networks login is configured.
- Every person who can sign in from outside the home has two-step sign-in on.
  People set to "local only" in Home Assistant are left out: they can't sign in remotely.
- Home Assistant trusts this box (127.0.0.1) as its reverse proxy, so it sees each
  visitor's real address. Without that, every remote visitor would look like the box
  itself: "local only" would stop working and one failed login could ban everyone.
Remote access allows Australia only unless travel is switched on.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .box_identity import CONDUCTOR_BASE, BoxIdentity
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORE_KEY = f"{DOMAIN}.remote"
CONNECT_PATH = "/api/overture/remote/connect"
ENABLE_PATH = "/api/overture/remote/enable"
DISABLE_PATH = "/api/overture/remote/disable"
STATUS_PATH = "/api/overture/remote/status"
CHUNK = 256 * 1024
PING_SECONDS = 30
RECHECK_SECONDS = 3600
PAUSED_RETRY_SECONDS = 300
BACKOFF_START = 5
BACKOFF_MAX = 300

PROXY_BEGIN = "# >>> overture remote access"
PROXY_END = "# <<< overture remote access"
PROXY_BLOCK = f"""{PROXY_BEGIN} (lets Home Assistant see each remote visitor's real address)
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - 127.0.0.1
    - ::1
{PROXY_END}
"""

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "transfer-encoding", "upgrade", "host", "content-length",
}
RESPONSE_DROP = {"connection", "keep-alive", "transfer-encoding", "content-length", "upgrade"}


def add_proxy_block(config_yaml: str) -> str | None:
    """configuration.yaml with the trusted-proxy block added; None if it already has its own http: section."""
    if PROXY_BEGIN in config_yaml:
        return config_yaml
    if re.search(r"^http\s*:", config_yaml, re.MULTILINE):
        return None
    return config_yaml.rstrip("\n") + "\n\n" + PROXY_BLOCK


class RemoteAccess:
    """Turns remote access on and off and runs the tunnel."""

    def __init__(self, hass: HomeAssistant, identity: BoxIdentity, store: Store | None = None,
                 data: dict[str, Any] | None = None) -> None:
        self.hass = hass
        self.identity = identity
        self._store = store
        self.data: dict[str, Any] = data or {}
        self._task: asyncio.Task | None = None
        self._recheck: asyncio.Task | None = None
        self.connected = False
        self.last_error: str | None = None
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._send_lock = asyncio.Lock()
        self._jobs: dict[str, asyncio.Task] = {}
        self._bodies: dict[str, asyncio.Queue] = {}
        self._local_ws: dict[str, asyncio.Queue] = {}

    @classmethod
    async def async_load(cls, hass: HomeAssistant, identity: BoxIdentity) -> RemoteAccess:
        store: Store = Store(hass, 1, STORE_KEY)
        data = await store.async_load() or {}
        return cls(hass, identity, store, data)

    async def _async_save(self) -> None:
        if self._store is not None:
            await self._store.async_save(self.data)

    # ------------------------------------------------------------------ checks

    @property
    def local_base(self) -> str:
        """
        Where this Home Assistant listens, from the running config (hass.config.api).

        Overture images serve Home Assistant on port 80, not 8123. An earlier version read a
        port attribute the HTTP server doesn't have, fell back to 8123 and found nothing there,
        so the proxy check never passed and visitors could never have been forwarded.
        """
        api = getattr(self.hass.config, "api", None)
        port = getattr(api, "port", None) or 8123
        scheme = "https" if getattr(api, "use_ssl", False) else "http"
        return f"{scheme}://127.0.0.1:{port}"

    def _setup_account_retired(self) -> bool:
        """
        True once the claim replaced the image's shared setup password with a random one that
        nobody knows. From then on the setup account is a service account the integration uses
        by token: nobody can sign in with it, so it needs no two-step sign-in.
        """
        setup_agent = self.hass.data.get(DOMAIN, {}).get("setup_agent")
        state = getattr(setup_agent, "state", None) or {}
        return bool(state.get("users_done"))

    async def async_users_without_mfa(self) -> list[str]:
        from .setup_agent import AGENT_USERNAME  # noqa: PLC0415

        retired = self._setup_account_retired()
        missing = []
        for user in await self.hass.auth.async_get_users():
            if user.system_generated or not user.is_active or not user.credentials:
                continue
            is_setup_account = any(c.data.get("username") == AGENT_USERNAME for c in user.credentials)
            if getattr(user, "local_only", False) and not is_setup_account:
                continue
            if is_setup_account and retired:
                # Also keep it to the home network, so it can never be used through the
                # remote address, even if its token leaked
                if not getattr(user, "local_only", False):
                    await self.hass.auth.async_update_user(user, local_only=True)
                continue
            if is_setup_account:
                # Its shared password is still live: finishing setup fixes that, not MFA
                missing.append("__setup__")
                continue
            if not await self.hass.auth.async_get_enabled_mfa(user):
                missing.append(user.name or "A person")
        return missing

    def trusted_networks_on(self) -> bool:
        return any(getattr(p, "type", None) == "trusted_networks" for p in self.hass.auth.auth_providers)

    def claim_needed(self) -> bool:
        setup_agent = self.hass.data.get(DOMAIN, {}).get("setup_agent")
        return bool(setup_agent and getattr(setup_agent, "claim_needed", False))

    async def async_proxy_ready(self) -> bool:
        """Ask our own Home Assistant whether it accepts this box as its proxy (400 means it doesn't)."""
        session = await self._local_session()
        try:
            async with session.get(
                f"{self.local_base}/api/", headers={"X-Forwarded-For": "203.0.113.7"},
                timeout=aiohttp.ClientTimeout(total=10), ssl=False,
            ) as resp:
                return resp.status != 400
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False

    def proxy_block_written(self) -> bool:
        path = Path(self.hass.config.path("configuration.yaml"))
        try:
            return PROXY_BEGIN in path.read_text(encoding="utf-8")
        except OSError:
            return False

    async def async_problems(self) -> list[dict[str, Any]]:
        """What stops remote access, each with a plain message and, where we can fix it, an action."""
        problems: list[dict[str, Any]] = []
        if self.claim_needed() or self.trusted_networks_on():
            problems.append({"code": "claim", "text": "Finish making this home yours first (the box still signs in home-network visitors automatically)."})
        missing = await self.async_users_without_mfa()
        if "__setup__" in missing:
            missing = [m for m in missing if m != "__setup__"]
            if not any(p["code"] == "claim" for p in problems):
                problems.append({"code": "claim", "text": "Overture is still finishing setup on this box. Try again in a few minutes."})
        if missing:
            problems.append({
                "code": "mfa", "people": missing,
                "text": f"Turn on two-step sign-in for {', '.join(missing)}. In Home Assistant: your profile, then Multi-factor authentication modules.",
            })
        if not await self.async_proxy_ready():
            written = await self.hass.async_add_executor_job(self.proxy_block_written)
            problems.append({
                "code": "proxy",
                "text": "Home Assistant needs a restart to trust Overture's remote access." if written
                else "Home Assistant needs one setting so it sees each remote visitor's real address. Overture can add it and restart.",
                "action": "restart" if written else "setup_proxy",
            })
        if not self.identity.registered and not await self.identity.async_register():
            problems.append({"code": "identity", "text": self.identity.last_error or "This box couldn't register with Conductor."})
        return problems

    async def async_setup_proxy(self) -> str:
        """Write the trusted-proxy block to configuration.yaml. Returns "added", "present" or "manual"."""
        path = Path(self.hass.config.path("configuration.yaml"))

        def _write() -> str:
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            updated = add_proxy_block(text)
            if updated is None:
                return "manual"
            if updated == text:
                return "present"
            path.write_text(updated, encoding="utf-8")
            return "added"

        return await self.hass.async_add_executor_job(_write)

    # ------------------------------------------------------------------ on / off

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.data.get("enabled")),
            "name": self.data.get("name"),
            "url": self.data.get("url"),
            "travel": self.data.get("countries") == ["*"],
            "connected": self.connected,
            "error": self.last_error,
        }

    async def async_enable(self, travel: bool | None = None) -> dict[str, Any]:
        problems = await self.async_problems()
        if problems:
            return {**self.status(), "problems": problems}
        countries = ["*"] if (travel if travel is not None else self.data.get("countries") == ["*"]) else ["AU"]
        status, body = await self.identity.async_request("POST", ENABLE_PATH, {"countries": countries})
        if status != 200:
            self.last_error = body.get("error") or f"Conductor answered {status}."
            return {**self.status(), "problems": [{"code": "conductor", "text": self.last_error}]}
        self.data.update({"enabled": True, "name": body["name"], "url": body["url"], "countries": body["countries"]})
        self.last_error = None
        await self._async_save()
        await self._async_set_external_url(body["url"])
        self.async_start()
        return {**self.status(), "problems": []}

    async def async_disable(self) -> dict[str, Any]:
        self.data["enabled"] = False
        await self._async_save()
        await self.async_stop()
        status, body = await self.identity.async_request("POST", DISABLE_PATH, {})
        if status != 200:
            self.last_error = body.get("error") or "Conductor didn't confirm. Remote access is off on this box."
        if self.data.get("url") and self.hass.config.external_url == self.data.get("url"):
            await self.hass.config.async_update(external_url=None)
        return {**self.status(), "problems": []}

    async def _async_set_external_url(self, url: str) -> None:
        current = self.hass.config.external_url
        if not current or current == url or current.endswith(".overture-remote.link"):
            await self.hass.config.async_update(external_url=url)

    # ------------------------------------------------------------------ tunnel

    def async_start(self) -> None:
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(self._run(), "overture remote access tunnel")
        if self._recheck is None or self._recheck.done():
            self._recheck = self.hass.async_create_background_task(self._recheck_loop(), "overture remote access check")

    async def async_stop(self) -> None:
        for task in (self._task, self._recheck):
            if task and not task.done():
                task.cancel()
        self._task = self._recheck = None
        await self._close_tunnel()
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _local_session(self) -> aiohttp.ClientSession:
        # Our own session: compressed bodies pass through untouched, no cookies kept between visitors
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar(),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
            )
        return self._session

    async def _recheck_loop(self) -> None:
        while self.data.get("enabled"):
            await asyncio.sleep(RECHECK_SECONDS)
            problems = await self.async_problems()
            blocking = [p for p in problems if p["code"] in ("claim", "mfa", "proxy")]
            if blocking:
                self.last_error = blocking[0]["text"] + " Remote access is paused until then."
                await self._close_tunnel()

    async def _run(self) -> None:
        backoff = BACKOFF_START
        while self.data.get("enabled"):
            problems = [p for p in await self.async_problems() if p["code"] in ("claim", "mfa", "proxy")]
            if problems:
                self.last_error = problems[0]["text"] + " Remote access is paused until then."
                await asyncio.sleep(PAUSED_RETRY_SECONDS)
                continue
            started = time.monotonic()
            try:
                await self._connect_once()
            except asyncio.CancelledError:
                raise
            except _Refused as err:
                self.last_error = str(err)
                await asyncio.sleep(RECHECK_SECONDS)
                continue
            except Exception as err:  # noqa: BLE001 - the tunnel must keep trying
                _LOGGER.debug("Overture remote access tunnel dropped: %s", err)
                self.last_error = "Reconnecting to remote access."
            finally:
                self.connected = False
                await self._close_tunnel()
            if time.monotonic() - started > 60:
                backoff = BACKOFF_START
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _connect_once(self) -> None:
        session = await self._local_session()
        headers = self.identity.headers("GET", CONNECT_PATH)
        try:
            ws = await session.ws_connect(
                CONDUCTOR_BASE.replace("https://", "wss://") + CONNECT_PATH, headers=headers,
                heartbeat=None, max_msg_size=0, timeout=aiohttp.ClientWSTimeout(ws_close=10),
            )
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 402, 403, 409):
                raise _Refused(_refusal_text(err.status)) from err
            raise
        self._ws = ws
        self.connected = True
        self.last_error = None
        pinger = asyncio.create_task(self._ping(ws))
        try:
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT or msg.data == "pong":
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                        break
                    continue
                try:
                    frame = json.loads(msg.data)
                except ValueError:
                    continue
                self._dispatch(frame)
        finally:
            pinger.cancel()

    async def _ping(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        while not ws.closed:
            await asyncio.sleep(PING_SECONDS)
            await self._send_raw("ping")

    async def _close_tunnel(self) -> None:
        for job in list(self._jobs.values()):
            job.cancel()
        self._jobs.clear()
        self._bodies.clear()
        self._local_ws.clear()
        if self._ws is not None and not self._ws.closed:
            await self._ws.close()
        self._ws = None
        self.connected = False

    async def _send_raw(self, text: str) -> None:
        ws = self._ws
        if ws is None or ws.closed:
            return
        async with self._send_lock:
            await ws.send_str(text)

    async def _send(self, frame: dict[str, Any]) -> None:
        await self._send_raw(json.dumps(frame, separators=(",", ":")))

    def _dispatch(self, frame: dict[str, Any]) -> None:
        kind, fid = frame.get("t"), str(frame.get("id", ""))
        if "path" in frame and not str(frame["path"]).startswith("/"):
            return  # only ever a path on this Home Assistant
        if kind == "req":
            queue: asyncio.Queue = asyncio.Queue()
            if frame.get("body"):
                queue.put_nowait(base64.b64decode(frame["body"]))
            if not frame.get("more"):
                queue.put_nowait(None)
            self._bodies[fid] = queue
            self._jobs[fid] = asyncio.create_task(self._handle_request(fid, frame, queue))
        elif kind == "body":
            queue = self._bodies.get(fid)
            if queue is not None:
                queue.put_nowait(base64.b64decode(frame.get("data", "")))
                if not frame.get("more"):
                    queue.put_nowait(None)
        elif kind == "ws_open":
            inbox: asyncio.Queue = asyncio.Queue()
            self._local_ws[fid] = inbox
            self._jobs[fid] = asyncio.create_task(self._handle_websocket(fid, frame, inbox))
        elif kind in ("ws_msg", "ws_close"):
            inbox = self._local_ws.get(fid)
            if inbox is not None:
                inbox.put_nowait(frame)
        elif kind == "cancel":
            job = self._jobs.pop(fid, None)
            if job:
                job.cancel()

    async def _handle_request(self, fid: str, frame: dict[str, Any], body: asyncio.Queue) -> None:
        chunks = []
        while (part := await body.get()) is not None:
            chunks.append(part)
        self._bodies.pop(fid, None)
        headers = [(k, v) for k, v in frame.get("headers", []) if k.lower() not in HOP_BY_HOP]
        session = await self._local_session()
        try:
            async with session.request(
                frame.get("method", "GET"), self.local_base + frame.get("path", "/"), headers=headers,
                data=b"".join(chunks) or None, allow_redirects=False, ssl=False,
            ) as resp:
                out_headers = [
                    [k.decode("latin-1"), v.decode("latin-1")] for k, v in resp.raw_headers
                    if k.decode("latin-1").lower() not in RESPONSE_DROP
                ]
                await self._send({"t": "res", "id": fid, "status": resp.status, "headers": out_headers})
                async for data in resp.content.iter_chunked(CHUNK):
                    await self._send({"t": "data", "id": fid, "data": base64.b64encode(data).decode()})
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("Overture remote access: local request failed: %s", err)
            await self._send({"t": "res", "id": fid, "status": 502, "headers": [["Content-Type", "text/plain"]]})
            await self._send({"t": "data", "id": fid, "data": base64.b64encode(b"Home Assistant didn't answer.").decode()})
        finally:
            self._jobs.pop(fid, None)
        await self._send({"t": "end", "id": fid})

    async def _handle_websocket(self, fid: str, frame: dict[str, Any], inbox: asyncio.Queue) -> None:
        headers = [(k, v) for k, v in frame.get("headers", []) if k.lower() not in HOP_BY_HOP]
        session = await self._local_session()
        url = self.local_base.replace("http", "ws", 1) + frame.get("path", "/")
        try:
            local = await session.ws_connect(url, headers=headers, protocols=frame.get("protocols") or (),
                                             ssl=False, max_msg_size=0, autoping=True)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await self._send({"t": "ws_close", "id": fid, "code": 1011, "reason": "Home Assistant refused"})
            self._local_ws.pop(fid, None)
            self._jobs.pop(fid, None)
            return

        async def visitor_to_home() -> None:
            while True:
                item = await inbox.get()
                if item.get("t") == "ws_close":
                    await local.close()
                    return
                if item.get("b64"):
                    await local.send_bytes(base64.b64decode(item.get("data", "")))
                else:
                    await local.send_str(item.get("data", ""))

        pump = asyncio.create_task(visitor_to_home())
        try:
            async for msg in local:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    await self._send({"t": "ws_msg", "id": fid, "data": msg.data})
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    await self._send({"t": "ws_msg", "id": fid, "data": base64.b64encode(msg.data).decode(), "b64": True})
                else:
                    break
        finally:
            pump.cancel()
            if not local.closed:
                await local.close()
            self._local_ws.pop(fid, None)
            self._jobs.pop(fid, None)
            await self._send({"t": "ws_close", "id": fid, "code": local.close_code or 1000})


class _Refused(Exception):
    """Conductor won't open the tunnel; retrying soon won't help."""


def _refusal_text(status: int) -> str:
    return {
        401: "Conductor doesn't recognise this box's key.",
        402: "Remote access is part of Overture Premium.",
        403: "Remote access is switched off for this home.",
        409: "Remote access is switched off for this home.",
    }.get(status, "Conductor refused remote access.")


def qr_svg(text: str) -> str | None:
    """An SVG QR code for the phone app, or None if the QR library isn't available."""
    try:
        import segno  # noqa: PLC0415 - optional, installed from the manifest
    except ImportError:
        return None
    return segno.make(text, error="m").svg_inline(scale=4, dark="#0E2A33", light="#FFFFFF", border=2)


# ---------------------------------------------------------------------- websocket API (admins only)

def _remote(hass: HomeAssistant) -> RemoteAccess | None:
    return hass.data.get(DOMAIN, {}).get("remote_access")


async def _async_status_payload(remote: RemoteAccess, with_problems: bool = True) -> dict[str, Any]:
    status = remote.status()
    if status["url"]:
        status["qr_svg"] = await remote.hass.async_add_executor_job(qr_svg, status["url"])
    if with_problems and not status["enabled"]:
        status["problems"] = await remote.async_problems()
    return status


def async_register_remote_commands(hass: HomeAssistant) -> None:
    from homeassistant.components import websocket_api  # noqa: PLC0415

    from .schema import vol  # noqa: PLC0415

    @websocket_api.websocket_command({vol.Required("type"): "overture/remote/status"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remote_status(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        remote = _remote(hass)
        if remote is None:
            connection.send_result(msg["id"], {"available": False})
            return
        connection.send_result(msg["id"], {"available": True, **await _async_status_payload(remote)})

    @websocket_api.websocket_command({vol.Required("type"): "overture/remote/enable", vol.Optional("travel"): bool})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remote_enable(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        remote = _remote(hass)
        if remote is None:
            connection.send_error(msg["id"], "unavailable", "Remote access isn't available on this box.")
            return
        result = await remote.async_enable(msg.get("travel"))
        if result.get("url"):
            result["qr_svg"] = await hass.async_add_executor_job(qr_svg, result["url"])
        connection.send_result(msg["id"], result)

    @websocket_api.websocket_command({vol.Required("type"): "overture/remote/disable"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remote_disable(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        remote = _remote(hass)
        if remote is None:
            connection.send_error(msg["id"], "unavailable", "Remote access isn't available on this box.")
            return
        connection.send_result(msg["id"], await remote.async_disable())

    @websocket_api.websocket_command({vol.Required("type"): "overture/remote/setup_proxy"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_remote_setup_proxy(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
        remote = _remote(hass)
        if remote is None:
            connection.send_error(msg["id"], "unavailable", "Remote access isn't available on this box.")
            return
        outcome = await remote.async_setup_proxy()
        connection.send_result(msg["id"], {"outcome": outcome, "block": PROXY_BLOCK if outcome == "manual" else None})
        if outcome in ("added", "present"):
            # Home Assistant reads the http settings only at start
            hass.async_create_task(hass.services.async_call("homeassistant", "restart"))

    for command in (ws_remote_status, ws_remote_enable, ws_remote_disable, ws_remote_setup_proxy):
        websocket_api.async_register_command(hass, command)


async def async_setup_remote_access(hass: HomeAssistant, box_id: str) -> RemoteAccess:
    """Load the box identity and remote access, register the commands, and reconnect if it was on."""
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP  # noqa: PLC0415
    from homeassistant.core import CoreState  # noqa: PLC0415

    identity = await BoxIdentity.async_load(hass, box_id)
    remote = await RemoteAccess.async_load(hass, identity)
    hass.data.setdefault(DOMAIN, {})["box_identity"] = identity
    hass.data[DOMAIN]["remote_access"] = remote
    async_register_remote_commands(hass)

    async def _started(_event: Any = None) -> None:
        if not identity.registered:
            await identity.async_register()
        if remote.data.get("enabled"):
            remote.async_start()

    async def _stopping(_event: Any) -> None:
        await remote.async_stop()

    # Like the assistant, remote access lives for the whole Home Assistant run (it survives entry reloads)
    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stopping)
    if hass.state is CoreState.running:
        hass.async_create_background_task(_started(), "overture remote access start")
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _started)
    return remote
