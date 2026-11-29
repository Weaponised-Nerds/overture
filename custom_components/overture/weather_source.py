"""
Which weather Overture goes by, and today's forecast high and outdoor temperature.

The Bureau of Meteorology integration (`bureau_of_meteorology`, shipped in Overture images
and set up by `bom_setup.py`) is preferred: its forecasts are the ones Australians know,
and its weather entity's temperature is the nearest BOM station's latest observation.
Otherwise the household's chosen entity, then Home Assistant's own forecast (Met.no,
`weather.forecast_home`), then any weather entity.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

_LOGGER = logging.getLogger(__name__)

BOM_DOMAIN = "bureau_of_meteorology"


def pick_weather_entity(hass: Any, preferred: str = "") -> str | None:
    """The weather entity to plan from."""
    if preferred and hass.states.get(preferred) is not None:
        return preferred
    ids = sorted(hass.states.async_entity_ids("weather"))
    if not ids:
        return None
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        bom = [
            e for e in ids
            if (entry := registry.async_get(e)) is not None and entry.platform == BOM_DOMAIN
        ]
    except Exception:  # outside Home Assistant, or an old registry
        bom = []
    # BOM makes a daily and an "_hourly" weather entity: the daily one has the forecast high
    bom.sort(key=lambda e: (e.endswith("_hourly"), e))
    if bom:
        return bom[0]
    if "weather.forecast_home" in ids:
        return "weather.forecast_home"
    return ids[0]


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def async_forecast_max(hass: Any, entity_id: str | None, today: date) -> float | None:
    """Today's forecast high from a weather entity's daily forecast."""
    if not entity_id:
        return None
    try:
        response = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": entity_id, "type": "daily"},
            blocking=True,
            return_response=True,
        )
    except Exception as err:
        _LOGGER.debug("No daily forecast from %s: %s", entity_id, err)
        return None
    forecast = ((response or {}).get(entity_id) or {}).get("forecast") or []
    from homeassistant.util import dt as dt_util

    for entry in forecast:
        when = dt_util.parse_datetime(str(entry.get("datetime", "")))
        if when is not None and dt_util.as_local(when).date() == today:
            return _as_float(entry.get("temperature"))
    return _as_float(forecast[0].get("temperature")) if forecast else None


def outdoor_temperature(hass: Any, entity_id: str | None, sensor: str = "") -> float | None:
    """The outdoor temperature: a chosen sensor, else the weather entity's current reading."""
    if sensor:
        state = hass.states.get(sensor)
        value = _as_float(state.state) if state else None
        if value is not None:
            return value
    if entity_id:
        state = hass.states.get(entity_id)
        if state is not None:
            return _as_float(state.attributes.get("temperature"))
    return None
