"""
The agent notes on overture.support, for the Overture Assistant.

overture.support keeps a hidden set of Markdown notes for agents (hardware workarounds, what
not to do, which human article to send the person to), listed in /agents/index.json. The
assistant searches that list and reads a note when a device or task gets stuck, so every box
benefits from what was learned on the others.

Privacy: the box downloads the whole index and searches it locally, so nothing about the home
(the search words, its devices) is sent anywhere. Reading a note fetches that note's public
file by its id. Only overture.support is ever contacted, and only the /agents/ paths.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

BASE = "https://overture.support/agents/"
INDEX_URL = BASE + "index.json"
RULES_URL = BASE + "rules.md"
CACHE_SECONDS = 3600
TIMEOUT = aiohttp.ClientTimeout(total=15)
MAX_NOTE_CHARS = 20000
NOTE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")
SEARCH_FIELDS = ("title", "summary", "brands", "models", "ha_domains", "applies_when", "category", "id")
DATA_KEY = "overture_support_notes"


class SupportNotesError(Exception):
    """overture.support couldn't be read."""


def _cache(hass: HomeAssistant) -> dict[str, Any]:
    return hass.data.setdefault(DATA_KEY, {})


async def _async_get(hass: HomeAssistant, url: str, as_json: bool) -> Any:
    cache = _cache(hass)
    hit = cache.get(url)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    session = async_get_clientsession(hass)
    try:
        async with session.get(url, timeout=TIMEOUT) as resp:
            if resp.status == 404:
                return None
            if resp.status != 200:
                raise SupportNotesError(f"overture.support answered {resp.status}.")
            body = await resp.json(content_type=None) if as_json else await resp.text()
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
        if hit:  # stale beats nothing
            return hit[1]
        raise SupportNotesError("Couldn't reach overture.support.") from err
    cache[url] = (time.monotonic(), body)
    return body


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 1 or w.isdigit()]


def _text(note: dict[str, Any], fields: tuple[str, ...]) -> str:
    parts: list[str] = []
    for field in fields:
        value = note.get(field)
        if isinstance(value, list):
            parts.extend(str(v) for v in value)
        elif value:
            parts.append(str(value))
    return " ".join(parts).lower()


def search(index: dict[str, Any], query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Notes ranked by how many query words they mention; brand, model and domain hits count double."""
    words = _words(query)
    ranked: list[tuple[int, dict[str, Any]]] = []
    for note in index.get("notes", []):
        if not isinstance(note, dict):
            continue
        hay = _text(note, SEARCH_FIELDS)
        strong = _text(note, ("brands", "models", "ha_domains", "id"))
        tokens, strong_tokens = set(_words(hay)), set(_words(strong))

        def hit(word: str, text: str, toks: set[str]) -> bool:
            # Short words (model numbers like "5") must match a whole word
            return word in toks if len(word) < 3 else word in text

        score = sum(2 if hit(w, strong, strong_tokens) else 1 for w in words if hit(w, hay, tokens))
        if score:
            ranked.append((score, note))
    ranked.sort(key=lambda item: -item[0])
    keep = ("id", "title", "summary", "status", "category", "applies_when")
    return [{k: note.get(k) for k in keep} for _, note in ranked[:limit]]


async def async_search(hass: HomeAssistant, query: str) -> dict[str, Any]:
    index = await _async_get(hass, INDEX_URL, as_json=True)
    if not isinstance(index, dict):
        raise SupportNotesError("overture.support has no agent notes right now.")
    matches = search(index, query)
    result: dict[str, Any] = {"matches": matches}
    if not matches:
        result["all_notes"] = [{"id": n.get("id"), "title": n.get("title")} for n in index.get("notes", []) if isinstance(n, dict)]
    return result


async def async_read(hass: HomeAssistant, note_id: str) -> dict[str, Any]:
    note_id = note_id.strip().lower()
    if note_id == "rules":
        url = RULES_URL
    elif NOTE_ID.match(note_id):
        url = f"{BASE}{note_id}.md"
    else:
        return {"error": "That isn't a note id. Search first and use an id from the results."}
    text = await _async_get(hass, url, as_json=False)
    if text is None:
        return {"error": f"There's no note called {note_id}."}
    return {"id": note_id, "url": url, "markdown": text[:MAX_NOTE_CHARS]}
