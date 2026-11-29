"""
Sets up the Bureau of Meteorology integration for Australian homes, without a person.

Overture images ship the community `bureau_of_meteorology` integration (MIT licensed,
github.com/bremor/bureau_of_meteorology) in custom_components. Once Home Assistant has
started, if it is installed, the home is in Australia and it has never been set up here,
Overture walks its setup form with the home's own location: observations (for the
outdoor temperature) and daily forecasts (for the day's high), no warnings. Solar soak
and the daily rhythms then plan from it (see `weather_source.py`).

It runs once per home: if the household later removes the integration, it stays removed.
No key or account is needed, and nothing but the home's rounded location (BOM's own
geohash lookup, done by the integration) leaves the house.
"""

from __future__ import annotations

import logging
from typing import Any

try:
    from .const import DOMAIN
except ImportError:
    from custom_components.overture.const import DOMAIN

_LOGGER = logging.getLogger(__name__)

BOM_DOMAIN = "bureau_of_meteorology"
STORAGE_KEY = f"{DOMAIN}.bom_setup"
MAX_STEPS = 10

OBSERVATIONS = ["temp", "temp_feels_like", "humidity", "rain_since_9am", "wind_speed_kilometre"]
FORECASTS = ["temp_max", "temp_min", "rain_chance", "short_text", "uv_max_index"]


def in_australia(country: str | None, lat: float, lon: float) -> bool:
    if country:
        return country.upper() == "AU"
    return -44.5 <= lat <= -9.0 and 112.0 <= lon <= 154.5


def answers(lat: float, lon: float) -> dict[str, Any]:
    """Overture's answers to the BOM setup form, by field name."""
    return {
        "latitude": lat,
        "longitude": lon,
        "observations_create": True,
        "forecasts_create": True,
        "warnings_create": False,
        "observations_monitored": OBSERVATIONS,
        "forecasts_monitored": FORECASTS,
        "forecasts_days": 1,
    }


def fill_form(data_schema: Any, wanted: dict[str, Any]) -> dict[str, Any]:
    """
    Answer one step of a config flow: Overture's answer where it has one (only options
    the form offers, for multi-selects), otherwise the form's own default.
    """
    out: dict[str, Any] = {}
    schema = getattr(data_schema, "schema", None) or {}
    for key, validator in schema.items():
        name = str(getattr(key, "schema", key))
        options = getattr(validator, "options", None)
        if name in wanted:
            value = wanted[name]
            if isinstance(options, dict) and isinstance(value, list):
                value = [v for v in value if v in options] or list(options)[:1]
            out[name] = value
            continue
        default = getattr(key, "default", None)
        if callable(default):
            try:
                value = default()
            except Exception:
                value = None
            if value is not None and type(value).__name__ != "Undefined":
                out[name] = value
    return out


async def async_run_bom_flow(hass: Any) -> dict[str, Any]:
    """Walk the BOM setup form. Returns the last flow result."""
    lat, lon = float(hass.config.latitude), float(hass.config.longitude)
    wanted = answers(lat, lon)
    result = await hass.config_entries.flow.async_init(BOM_DOMAIN, context={"source": "user"})
    for _ in range(MAX_STEPS):
        if result.get("type") != "form":
            break
        if result.get("errors"):
            _LOGGER.info("Overture BOM setup stopped at %s: %s", result.get("step_id"), result["errors"])
            hass.config_entries.flow.async_abort(result["flow_id"])
            break
        user_input = fill_form(result.get("data_schema"), wanted)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    return result


async def async_setup_bom(hass: Any) -> str:
    """Set up BOM once per home. Returns what happened, for the log and tests."""
    from homeassistant.helpers.storage import Store
    from homeassistant.loader import IntegrationNotFound, async_get_integration

    store = Store(hass, 1, STORAGE_KEY)
    data = await store.async_load() or {}
    if data.get("done"):
        return "already done"
    if hass.config_entries.async_entries(BOM_DOMAIN):
        await store.async_save({"done": True, "how": "found"})
        return "already set up"
    if not in_australia(getattr(hass.config, "country", None), float(hass.config.latitude), float(hass.config.longitude)):
        return "not in Australia"
    try:
        await async_get_integration(hass, BOM_DOMAIN)
    except IntegrationNotFound:
        return "not installed"
    try:
        result = await async_run_bom_flow(hass)
    except Exception as err:  # BOM down or the form changed: try again on the next start
        _LOGGER.warning("Overture could not set up the Bureau of Meteorology: %s", err)
        return f"failed: {err}"
    if result.get("type") == "create_entry":
        await store.async_save({"done": True, "how": "created"})
        _LOGGER.info("Overture set up the Bureau of Meteorology for %s", result.get("title"))
        return "created"
    return f"not finished: {result.get('type')} {result.get('reason') or result.get('step_id') or ''}".strip()


def async_schedule_bom_setup(hass: Any) -> None:
    """Run BOM setup once Home Assistant has started (the integration needs the network)."""
    if not hasattr(hass, "config_entries") or not hasattr(hass, "bus"):
        return

    async def _run(_event: Any = None) -> None:
        try:
            outcome = await async_setup_bom(hass)
            _LOGGER.debug("Overture BOM setup: %s", outcome)
        except Exception as err:
            _LOGGER.warning("Overture BOM setup failed: %s", err)

    if getattr(hass, "is_running", False):
        hass.async_create_task(_run())
    else:
        from homeassistant.const import EVENT_HOMEASSISTANT_STARTED

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _run)
