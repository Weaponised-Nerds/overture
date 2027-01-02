"""The box's own identity key for Conductor (Overture Premium).

The box makes an ECDSA P-384 key pair once and keeps the private key in Home Assistant's
storage (`.storage/overture.identity`), so a Home Assistant backup brings it back. Only
the public key goes to Conductor. Every Premium request (remote access now, Tesla key
hosting later) is signed with it, so nobody else can act as this box.

The signed text matches Conductor's src/box_identity.js:
    "overture-v1\\n<METHOD>\\n<path>\\n<unix time>\\n<hex sha256 of the body>"
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import time
from typing import Any

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CONDUCTOR_BASE = "https://conductor.weaponisednerds.dev"
REGISTER_PATH = "/api/overture/identity/register"
IDENTITY_STORE_KEY = f"{DOMAIN}.identity"


# P-384 (NIST, CNSA suite) rather than Ed25519: both Python and Cloudflare Workers' WebCrypto support it natively.
CURVE = ec.SECP384R1()
COORD_BYTES = 48


def signed_text(method: str, path: str, timestamp: str, body: bytes) -> str:
    return f"overture-v1\n{method.upper()}\n{path}\n{timestamp}\n{hashlib.sha256(body).hexdigest()}"


class BoxIdentity:
    """Holds the key and signs requests to Conductor."""

    def __init__(self, hass: HomeAssistant, box_id: str, private_key: ec.EllipticCurvePrivateKey, store: Store | None = None,
                 data: dict[str, Any] | None = None) -> None:
        self.hass = hass
        self.box_id = box_id
        self._key = private_key
        self._store = store
        self._data = data or {}
        self.registered = bool(self._data.get("registered"))
        self.last_error: str | None = None

    @classmethod
    async def async_load(cls, hass: HomeAssistant, box_id: str) -> BoxIdentity:
        store: Store = Store(hass, 1, IDENTITY_STORE_KEY, private=True)
        data = await store.async_load() or {}
        if data.get("private_key_pem"):
            key = serialization.load_pem_private_key(data["private_key_pem"].encode(), password=None)
        else:
            key = ec.generate_private_key(CURVE)
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            data = {"private_key_pem": pem.decode(), "registered": False}
            await store.async_save(data)
        return cls(hass, box_id, key, store, data)

    @property
    def public_key(self) -> str:
        """Base64 of the uncompressed point (97 bytes), as WebCrypto's "raw" import takes it."""
        raw = self._key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return base64.b64encode(raw).decode()

    def headers(self, method: str, path: str, body: bytes = b"", now: float | None = None) -> dict[str, str]:
        timestamp = str(int(now if now is not None else time.time()))
        der = self._key.sign(signed_text(method, path, timestamp, body).encode(), ec.ECDSA(hashes.SHA384()))
        r, s = decode_dss_signature(der)
        # WebCrypto verifies the fixed-length r || s form, not DER
        signature = r.to_bytes(COORD_BYTES, "big") + s.to_bytes(COORD_BYTES, "big")
        return {
            "X-Overture-Box": self.box_id,
            "X-Overture-Time": timestamp,
            "X-Overture-Signature": base64.b64encode(signature).decode(),
        }

    async def async_request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        """A signed JSON request to Conductor. Returns (status, body); status 0 when unreachable."""
        body = b"" if payload is None else __import__("json").dumps(payload).encode()
        headers = self.headers(method, path, body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        session = async_get_clientsession(self.hass)
        try:
            async with session.request(method, CONDUCTOR_BASE + path, data=body or None, headers=headers,
                                       timeout=aiohttp.ClientTimeout(total=20)) as resp:
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = {}
                return resp.status, data if isinstance(data, dict) else {}
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            return 0, {"error": f"Couldn't reach Conductor: {err}"}

    async def async_register(self) -> bool:
        """Tell Conductor this box's public key (safe to repeat)."""
        status, data = await self.async_request("POST", REGISTER_PATH, {"public_key": self.public_key})
        if status in (200, 201):
            self.last_error = None
            if not self.registered:
                self.registered = True
                self._data["registered"] = True
                if self._store is not None:
                    await self._store.async_save(self._data)
            return True
        self.last_error = data.get("error") or f"Conductor answered {status}."
        if status == 409:
            _LOGGER.warning("Overture box identity: %s", self.last_error)
        return False
