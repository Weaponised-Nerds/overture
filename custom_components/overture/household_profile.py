"""
The household's tariff profile and persona, kept in Home Assistant (.storage/overture.household).

The Overture Assistant fills it from the household's answers (overture_set_tariff_profile);
the persona select entity can change the persona later. The rules live in tariff_plan.py;
this module stores the answers and hands them to the parts of Overture that use them:

- the coordinator, which filters Conductor's directives through the persona and tariff
  (re-checked every minute, so a soak stops at the 3 pm peak);
- daily rhythms, whose peak quiet follows the tariff's peak instead of 4 pm to 9 pm;
- solar soak, which reads the tariff kind, the cheap window and the export limit.

Nothing here leaves the house: Conductor never learns the tariff or the persona.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Callable

try:
    from .const import DOMAIN
    from .tariff_plan import describe, normalise_profile, peak_window
except ImportError:
    from custom_components.overture.const import DOMAIN
    from custom_components.overture.tariff_plan import describe, normalise_profile, peak_window

try:
    from homeassistant.core import callback
except ImportError:  # outside Home Assistant

    def callback(func: Any) -> Any:
        return func


_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.household"
STORAGE_VERSION = 1
# Solar soak's spare-solar reading counts for the flat-tariff soak rule while it's this fresh
SPARE_FRESH = timedelta(minutes=5)


class HouseholdProfile:
    """Stores the tariff profile and persona and keeps the rest of Overture in step with it."""

    def __init__(self, hass: Any) -> None:
        from homeassistant.helpers.storage import Store

        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.profile: dict[str, Any] | None = None
        self.updated: str | None = None
        self._unsub: Callable[[], None] | None = None
        self._listeners: list[Callable[[], None]] = []

    def _now(self) -> datetime:
        from homeassistant.util import dt as dt_util

        return dt_util.now()

    @property
    def _coordinator(self) -> Any:
        return self.hass.data.get(DOMAIN, {}).get("coordinator")

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        if data.get("profile"):
            self.profile = normalise_profile(data["profile"])
            self.updated = data.get("updated")

    def async_start(self) -> None:
        from homeassistant.helpers.event import async_track_time_change

        coordinator = self._coordinator
        if coordinator is not None:
            coordinator.spare_solar_hook = self._spare_solar_w
            coordinator.set_profile(self.profile)
        # On the minute, so a soak stops as the 3 pm peak starts, not up to a poll later
        self._unsub = async_track_time_change(self.hass, self._tick, second=0)

    def async_stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    def async_add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback) if callback in self._listeners else None

    @callback
    def _tick(self, _now: Any = None) -> None:
        coordinator = self._coordinator
        if coordinator is not None:
            coordinator.regate(now=_now if isinstance(_now, datetime) else None)

    def _spare_solar_w(self) -> float | None:
        engine = self.hass.data.get(DOMAIN, {}).get("solar_soak")
        at = getattr(engine, "last_step_at", None)
        if engine is None or at is None or self._now() - at > SPARE_FRESH:
            return None
        spare = (engine.last or {}).get("spare_w")
        return float(spare) if spare is not None else None

    def describe(self) -> dict[str, Any]:
        if self.profile is None:
            return {"set": False, "note": "The household hasn't answered the tariff questions yet; Conductor's signals are followed as before."}
        return {"set": True, "updated": self.updated, **describe(self.profile, self._now())}

    async def async_set(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Merge the household's answers into the profile, save it and apply it everywhere."""
        base = dict(self.profile or {})
        base.update({k: v for k, v in updates.items() if v is not None})
        self.profile = normalise_profile(base)
        self.updated = self._now().isoformat()
        await self._store.async_save({"profile": self.profile, "updated": self.updated})

        coordinator = self._coordinator
        if coordinator is not None:
            coordinator.set_profile(self.profile)
        await self._async_apply_peak_quiet()
        for callback in list(self._listeners):
            try:
                callback()
            except Exception as err:
                _LOGGER.error("Overture household profile listener failed: %s", err)
        return self.describe()

    async def _async_apply_peak_quiet(self) -> None:
        """Peak quiet follows a time-of-use peak (Midday Saver: 3 pm to 9 pm)."""
        window = peak_window(self.profile) if self.profile else None
        rhythms = self.hass.data.get(DOMAIN, {}).get("rhythms")
        if window is None or rhythms is None:
            return
        start, end = window
        if rhythms.settings.get("peak_start") == start and rhythms.settings.get("peak_end") == end:
            return
        try:
            await rhythms.async_set_settings(SimpleNamespace(data={"peak_start": start, "peak_end": end}))
        except Exception as err:  # peak quiet keeps its old window
            _LOGGER.warning("Overture peak quiet not moved to the tariff's peak: %s", err)


async def async_setup_household_profile(hass: Any) -> HouseholdProfile | None:
    """Load the household profile and start applying it, once per HA instance."""
    existing = hass.data.get(DOMAIN, {}).get("household_profile")
    if existing is not None:
        return existing
    manager = HouseholdProfile(hass)
    await manager.async_load()
    hass.data.setdefault(DOMAIN, {})["household_profile"] = manager
    manager.async_start()
    return manager


__all__ = ["HouseholdProfile", "async_setup_household_profile"]
