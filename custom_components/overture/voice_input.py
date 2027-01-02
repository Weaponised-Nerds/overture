"""Overture Premium voice input: the mic button in the Overture Assistant.

The browser records a short clip (only on https, because browsers allow the microphone
nowhere else: the home's overture-remote.link address works, http://overture.local doesn't).
It hands the clip to this box over Home Assistant's websocket; the box signs it with its own
key and sends it to Conductor, which turns it into words with Workers AI Whisper (zero data
retention) and keeps nothing but a daily count. The words go into the chat box, where the
person can check or change them before pressing Send. Nothing is stored on the box either.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from typing import Any

import aiohttp

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .box_identity import CONDUCTOR_BASE, BoxIdentity
from .const import DOMAIN
from .schema import vol

_LOGGER = logging.getLogger(__name__)

TRANSCRIBE_PATH = "/api/overture/voice/transcribe"
# Conductor refuses more than 1 MB; the drawer stops recording at 60 seconds, well under it
MAX_AUDIO_BYTES = 1_000_000
AUDIO_TYPES = ("audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav", "audio/x-wav", "audio/aac")


class VoiceError(Exception):
    """Something the person should read, in plain words."""


async def async_transcribe(hass: HomeAssistant, identity: BoxIdentity, audio: bytes, mime: str) -> str:
    """The words in a recording, via Conductor. Raises VoiceError with a message for the person."""
    if not audio:
        raise VoiceError("That recording was empty.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise VoiceError("That recording is too long. Keep it under a minute.")
    if not identity.registered and not await identity.async_register():
        raise VoiceError("This box couldn't sign in to Overture's voice service. Check the internet connection and try again.")
    content_type = mime.split(";")[0].strip().lower()
    headers = identity.headers("POST", TRANSCRIBE_PATH, audio)
    headers["Content-Type"] = content_type if content_type in AUDIO_TYPES else "application/octet-stream"
    session = async_get_clientsession(hass)
    try:
        async with session.post(CONDUCTOR_BASE + TRANSCRIBE_PATH, data=audio, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=45)) as resp:
            try:
                data = await resp.json(content_type=None)
            except ValueError:
                data = {}
            data = data if isinstance(data, dict) else {}
            if resp.status == 200:
                return str(data.get("text") or "").strip()
            raise VoiceError(data.get("error") or f"Voice input isn't available right now ({resp.status}). Typing still works.")
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        _LOGGER.warning("Overture voice input couldn't reach Conductor: %s", err)
        raise VoiceError("Couldn't reach Overture's voice service. Check the internet connection, or type instead.") from err


@callback
def async_register_voice_commands(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_transcribe)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "overture/agent/transcribe",
        vol.Required("audio"): str,
        vol.Optional("mime", default="audio/webm"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_transcribe(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    identity: BoxIdentity | None = hass.data.get(DOMAIN, {}).get("box_identity")
    if identity is None:
        connection.send_error(msg["id"], "unavailable", "Voice input isn't available on this box.")
        return
    try:
        audio = base64.b64decode(msg["audio"], validate=True)
    except (binascii.Error, ValueError):
        connection.send_error(msg["id"], "invalid_format", "That recording couldn't be read.")
        return
    try:
        text = await async_transcribe(hass, identity, audio, msg["mime"])
    except VoiceError as err:
        connection.send_error(msg["id"], "voice_failed", str(err))
        return
    connection.send_result(msg["id"], {"text": text})
