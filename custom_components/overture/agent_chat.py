"""
Overture setup assistant: a Claude agent that runs inside Home Assistant.

The homeowner chats with it in the Overture drawer (on every HA page, including the
Companion app) or the "Overture Assistant" sidebar panel. Nothing else needs installing: the
agent loop runs here, calls the Overture Setup tools (`setup_tools.py`) in-process, and
sends the conversation to Conductor's relay, which holds the API key and the per-box limits.

Conversations live in memory only, per HA user, and are never stored on disk or by Conductor.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Callable
import uuid

import aiohttp

from homeassistant.components import websocket_api
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .schema import to_openapi, vol
from .equipment_check import equipment_summary
from .setup_tools import SETUP_API_ID, SETUP_PROMPT, SOLAR_SOAK_PROMPT, TARIFF_PROMPT, detect_home_equipment

_LOGGER = logging.getLogger(__name__)

RELAY_URL = "https://conductor.deezlepower.com/api/orchestra/agent/messages"
# Premium status and this month's Assistant allowance for the box (Conductor src/premium.js).
PREMIUM_URL = "https://conductor.deezlepower.com/api/overture/premium/status"
PREMIUM_CACHE_SECONDS = 600
BOX_STORE_KEY = f"{DOMAIN}.agent"
MAX_TOOL_ROUNDS = 30
MAX_IMAGES = 4
RELAY_TIMEOUT = aiohttp.ClientTimeout(total=300)

SYSTEM_PROMPT = (
    SETUP_PROMPT
    + TARIFF_PROMPT
    + SOLAR_SOAK_PROMPT
    + " You are the Overture setup assistant, shown in a chat drawer inside Home Assistant. "
    "Keep replies short: a few sentences, plain words, no tables. The person can attach "
    "photos from their phone camera. When there is nothing left to do, say so. "
    "The drawer opens from an 'Overture Assistant' tab on the right edge of every page. Once "
    "setup is done the person can hide that tab for the whole home (handy on wall tablets and "
    "kiosk screens) with the 'Hide tab' button in the chat header, or ask you to: use "
    "overture_set_assistant_tab. The chat itself is still there: 'Overture Assistant' in Home "
    "Assistant's left-hand menu (on a phone, open the menu with the button at the top left), or "
    "the address /overture-setup. 'Show tab' at the top of that page, or asking you, brings the tab back. "
    "For remote access (using Home Assistant away from home), offer Overture's own first: it is part of "
    "Overture Premium, free for trial homes, with a private https address like "
    "https://quiet-river-fern.overture-remote.link, no router changes and no extra account. Check it with "
    "overture_get_remote_access and, once the person says yes, turn it on with overture_set_remote_access. "
    "It also has a 'Remote access' link under the chat header with a QR code for their phone. Help page: "
    "https://overture.support/users/remote-access/. Mention Home Assistant Cloud or Tailscale only if they "
    "ask for something else. "
    "Premium homes also get a microphone button next to Send for talking instead of typing; it shows only on "
    "https (their overture-remote.link address), never on http://overture.local, and puts the words in the "
    "chat box for them to check. You only ever receive the text. "
    "Overture keeps notes for agents on overture.support, shared by every Overture home. When a device, "
    "integration or Overture feature gives trouble, or before you suggest a workaround, search them with "
    "overture_search_support and read the best match with overture_read_support_note. Prefer what a note "
    "says over general knowledge, and follow its 'Do not' list. You can't browse other websites."
)

TAB_HIDDEN_NOTE = (
    "Done: the Overture Assistant tab is now hidden on every screen in this home. I'm still here "
    "whenever you need me: open **Overture Assistant** in Home Assistant's left-hand menu (the robot "
    "icon; on a phone, tap the menu button at the top left first), or go to **/overture-setup**. "
    "To bring the tab back, tap **Show tab** at the top of that page, or just ask me."
)
TAB_SHOWN_NOTE = "The Overture Assistant tab is back on the right edge of every page."


class OrchestraChatAgent:
    """Runs one conversation per Home Assistant user."""

    def __init__(self, hass: HomeAssistant, box_id: str, store: Store | None = None, data: dict[str, Any] | None = None) -> None:
        self.hass = hass
        self.box_id = box_id
        self._store = store
        self._data = data if data is not None else {"box_id": box_id}
        self._conversations: dict[str, list[dict[str, Any]]] = {}
        self._transcripts: dict[str, list[dict[str, Any]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._premium: dict[str, Any] | None = None
        self._premium_at = 0.0

    @classmethod
    async def async_load(cls, hass: HomeAssistant) -> OrchestraChatAgent:
        store: Store = Store(hass, 1, BOX_STORE_KEY)
        data = await store.async_load() or {}
        if not data.get("box_id"):
            data["box_id"] = uuid.uuid4().hex
            await store.async_save(data)
        return cls(hass, data["box_id"], store, data)

    @property
    def tab_hidden(self) -> bool:
        """Whether the right-edge tab is hidden. One setting for the whole box, so a wall
        tablet signed in as someone else hides it too."""
        return bool(self._data.get("tab_hidden"))

    async def async_set_tab_hidden(self, hidden: bool, user_id: str | None = None) -> None:
        self._data["tab_hidden"] = bool(hidden)
        if self._store is not None:
            await self._store.async_save(self._data)
        if user_id is not None:  # the how-to-find-me-again note, written without a model call
            self._transcripts.setdefault(user_id, []).append(
                {"role": "assistant", "text": TAB_HIDDEN_NOTE if hidden else TAB_SHOWN_NOTE}
            )

    def transcript(self, user_id: str) -> list[dict[str, Any]]:
        return self._transcripts.get(user_id, [])

    def reset(self, user_id: str) -> None:
        self._conversations.pop(user_id, None)
        self._transcripts.pop(user_id, None)

    async def async_send(
        self,
        user_id: str,
        text: str,
        images: list[dict[str, str]],
        on_event: Callable[[dict[str, Any]], None],
    ) -> None:
        """Add the person's message, then run the agent until it answers."""
        lock = self._locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            messages = self._conversations.setdefault(user_id, [])
            transcript = self._transcripts.setdefault(user_id, [])
            content: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}}
                for i in images[:MAX_IMAGES]
            ]
            content.append({"type": "text", "text": text or "(photo attached)"})
            messages.append({"role": "user", "content": content})
            transcript.append({"role": "user", "text": text, "photos": len(images[:MAX_IMAGES])})

            llm_context = llm.LLMContext(
                platform=DOMAIN,
                context=Context(user_id=user_id),
                language=self.hass.config.language,
                assistant=None,
                device_id=None,
            )
            api = await llm.async_get_api(self.hass, SETUP_API_ID, llm_context)
            tools = {tool.name: tool for tool in api.tools}
            tool_defs = [
                {"name": t.name, "description": t.description or "", "input_schema": to_openapi(t.parameters)}
                for t in api.tools
            ]

            for _ in range(MAX_TOOL_ROUNDS):
                try:
                    reply = await self._async_call_relay(messages, tool_defs)
                except RelayError as err:
                    messages.pop()  # let the person try the same message again
                    transcript.pop()
                    event = {"type": "error", "text": str(err)}
                    transcript.append({"role": "error", "text": str(err)})
                    on_event(event)
                    return

                messages.append({"role": "assistant", "content": reply.get("content", [])})
                for block in reply.get("content", []):
                    if block.get("type") == "text" and block.get("text", "").strip():
                        transcript.append({"role": "assistant", "text": block["text"]})
                        on_event({"type": "text", "text": block["text"]})

                if reply.get("stop_reason") != "tool_use":
                    if reply.get("stop_reason") == "refusal":
                        on_event({"type": "error", "text": "The assistant couldn't help with that one."})
                    return

                results = []
                for block in reply.get("content", []):
                    if block.get("type") != "tool_use":
                        continue
                    on_event({"type": "tool", "name": block["name"]})
                    results.append(await self._async_run_tool(tools, block, llm_context))
                messages.append({"role": "user", "content": results})

            on_event({"type": "error", "text": "That took too many steps. Try asking again in smaller pieces."})

    async def _async_run_tool(
        self, tools: dict[str, llm.Tool], block: dict[str, Any], llm_context: llm.LLMContext
    ) -> dict[str, Any]:
        tool = tools.get(block["name"])
        result: Any
        is_error = False
        if tool is None:
            result, is_error = {"error": f"Unknown tool {block['name']}"}, True
        else:
            try:
                args = tool.parameters(block.get("input") or {})
                result = await tool.async_call(
                    self.hass, llm.ToolInput(tool_name=tool.name, tool_args=args), llm_context
                )
                if hasattr(result, "data"):  # a ToolResult (Home Assistant 2026.10)
                    result, is_error = result.data, bool(result.error)
            except vol.Invalid as err:
                result, is_error = {"error": f"Invalid arguments: {err}"}, True
            except Exception as err:  # a tool must never end the conversation
                _LOGGER.exception("Overture setup tool %s failed", block["name"])
                result, is_error = {"error": str(err)}, True
        return {
            "type": "tool_result",
            "tool_use_id": block["id"],
            "content": json.dumps(result, ensure_ascii=False, default=str),
            "is_error": is_error,
        }

    async def _async_call_relay(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                RELAY_URL,
                json={"system": SYSTEM_PROMPT, "tools": tools, "messages": messages},
                headers={"X-Overture-Box": self.box_id},
                timeout=RELAY_TIMEOUT,
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200:
                    detail = body.get("error") if isinstance(body, dict) else None
                    if isinstance(detail, dict):
                        detail = detail.get("message")
                    raise RelayError(detail or f"The assistant is unavailable right now ({resp.status}).")
                return body
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise RelayError("Couldn't reach the Overture assistant. Check the internet connection and try again.") from err


    async def async_premium(self, refresh: bool = False) -> dict[str, Any]:
        """Premium status and allowance from Conductor, kept for ten minutes. Never raises."""
        if not refresh and self._premium is not None and time.monotonic() - self._premium_at < PREMIUM_CACHE_SECONDS:
            return self._premium
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                PREMIUM_URL, headers={"X-Overture-Box": self.box_id}, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(body, dict):
                    return self._premium or {"known": False}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return self._premium or {"known": False}
        keep = ("premium", "status", "ends_at", "first_month", "allowance_usd", "remaining_usd", "conversations_left", "resets_on")
        self._premium = {"known": True, **{k: body.get(k) for k in keep}}
        self._premium_at = time.monotonic()
        return self._premium


class RelayError(Exception):
    """The relay or the model could not answer."""


# ---------------------------------------------------------------------- websocket API


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_status)
    websocket_api.async_register_command(hass, ws_history)
    websocket_api.async_register_command(hass, ws_reset)
    websocket_api.async_register_command(hass, ws_send)
    websocket_api.async_register_command(hass, ws_claim)
    websocket_api.async_register_command(hass, ws_tab)
    websocket_api.async_register_command(hass, ws_premium)


def _agent(hass: HomeAssistant) -> OrchestraChatAgent | None:
    return hass.data.get(DOMAIN, {}).get("chat_agent")


@websocket_api.websocket_command({vol.Required("type"): "overture/agent/status"})
@websocket_api.require_admin
@callback
def ws_status(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    setup_agent = hass.data.get(DOMAIN, {}).get("setup_agent")
    open_items = len(setup_agent.open_items) if setup_agent is not None else 0
    waiting = len(hass.config_entries.flow.async_progress())
    try:
        equipment = equipment_summary(detect_home_equipment(hass))
    except Exception:  # the scan only shapes the greeting; never fail the status for it
        _LOGGER.exception("Overture equipment scan failed")
        equipment = []
    connection.send_result(
        msg["id"],
        {
            "available": _agent(hass) is not None,
            "tab_hidden": bool(_agent(hass) and _agent(hass).tab_hidden),
            "open_items": open_items,
            "waiting_devices": waiting,
            "claim_needed": bool(setup_agent and setup_agent.claim_needed),
            "equipment": equipment,
            "tariff_set": bool(getattr(hass.data.get(DOMAIN, {}).get("household_profile"), "profile", None)),
        },
    )


@websocket_api.websocket_command({vol.Required("type"): "overture/agent/premium", vol.Optional("refresh", default=False): bool})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_premium(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    agent = _agent(hass)
    result = await agent.async_premium(msg["refresh"]) if agent is not None else {"known": False}
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): "overture/agent/history"})
@websocket_api.require_admin
@callback
def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    agent = _agent(hass)
    connection.send_result(msg["id"], {"messages": agent.transcript(connection.user.id) if agent else []})


@websocket_api.websocket_command({vol.Required("type"): "overture/agent/tab", vol.Required("hidden"): bool})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_tab(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Hide or show the right-edge tab for the whole box; the reply carries the note to show."""
    agent = _agent(hass)
    if agent is None:
        connection.send_error(msg["id"], "not_ready", "The Overture assistant is not running.")
        return
    await agent.async_set_tab_hidden(msg["hidden"], connection.user.id)
    connection.send_result(
        msg["id"], {"tab_hidden": agent.tab_hidden, "note": TAB_HIDDEN_NOTE if agent.tab_hidden else TAB_SHOWN_NOTE}
    )


@websocket_api.websocket_command({vol.Required("type"): "overture/agent/reset"})
@websocket_api.require_admin
@callback
def ws_reset(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    agent = _agent(hass)
    if agent:
        agent.reset(connection.user.id)
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "overture/agent/send",
        vol.Optional("text", default=""): str,
        vol.Optional("images", default=[]): [
            {
                vol.Required("media_type"): vol.In(["image/jpeg", "image/png", "image/webp", "image/gif"]),
                vol.Required("data"): str,
            }
        ],
    }
)
@websocket_api.require_admin
@callback
def ws_send(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """A subscription: each step of the agent's answer arrives as an event, then `done`."""
    agent = _agent(hass)
    if agent is None:
        connection.send_error(msg["id"], "not_ready", "The Overture assistant is not running.")
        return
    msg_id = msg["id"]

    @callback
    def _send(event: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, event))

    async def _run() -> None:
        try:
            await agent.async_send(connection.user.id, msg["text"], msg["images"], _send)
        finally:
            _send({"type": "done"})

    # Closing the drawer only stops the events: the agent finishes its turn, so the
    # conversation never ends on a tool call without its result
    connection.subscriptions[msg_id] = lambda: None
    connection.send_result(msg_id)
    hass.async_create_background_task(_run(), "overture_agent_chat")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "overture/agent/claim",
        vol.Required("name"): str,
        vol.Required("username"): str,
        vol.Required("password"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_claim(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """'Make this home yours': handled here, never by the assistant, so the password stays out of the chat."""
    from .setup_agent import ClaimError

    setup_agent = hass.data.get(DOMAIN, {}).get("setup_agent")
    if setup_agent is None:
        connection.send_error(msg["id"], "not_ready", "This box has no Overture setup to finish.")
        return
    try:
        username = await setup_agent.async_claim(msg["name"], msg["username"], msg["password"])
    except ClaimError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], {"username": username})
