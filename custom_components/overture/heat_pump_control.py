"""
Heat pump control held by the Overture integration (`overture.apply_heat_pump`).

The heat pump blueprint calls this only when the heat pump's phase changes (Boost,
Coast or Normal, the `phase` attribute of the target sensor) and when the automation is
saved. After a restart Overture re-applies the current phase itself once Conductor has
reported, so an event that ended while Home Assistant was down is still put back,
without the automation firing. Energy
Soak switches the heat pump on (and, for a water heater, sets the soak target), Load
Shed switches it off, and back on Normal it returns to exactly what it was doing
before: on or off, and its previous temperature and operation mode. Conductor only sends
Boost, Coast or Normal; every temperature is set here, per heat pump. Overture
remembers that starting state, so repeated calls during one event never overwrite it.

Works with water heaters, climate entities and plain switches (e.g. a pool heat pump).
Fixed Boost, Coast and Normal temperatures (and operation modes) can be set per heat
pump. With no Boost setpoint the heat pump is just switched on at its own setpoint. Coast is set as Load Shed starts, and
Normal replaces the remembered temperature/mode when the event ends.

When the heat pump has a separate power switch, give it as `power_switch`: the switch
is turned on and off, and the water heater or climate only has its setpoint set and
restored.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

try:
    from .const import DOMAIN, SIGNAL_ENERGY_SOAK, SIGNAL_LOAD_SHED
    from .hvac_drift import _as_float
except ImportError:
    from custom_components.overture.const import DOMAIN, SIGNAL_ENERGY_SOAK, SIGNAL_LOAD_SHED
    from custom_components.overture.hvac_drift import _as_float

_LOGGER = logging.getLogger(__name__)

SERVICE_APPLY_HEAT_PUMP = "apply_heat_pump"
STORAGE_KEY = f"{DOMAIN}.heat_pump"
STORAGE_VERSION = 1
DEFAULT_TARGET_SENSOR = "sensor.overture_heat_pump_target_temp"
UNAVAILABLE_STATES = ("unavailable", "unknown")
# After a restart, give Conductor a moment to send its first frame before re-applying
STARTUP_DELAY = timedelta(minutes=2)


# How each phase reads on the target sensor's `phase` attribute
HEAT_PUMP_PHASES = {"soak": "Boost", "shed": "Coast", "normal": "Normal"}


def directive_phase(attrs: dict[str, Any]) -> str:
    """'soak', 'shed' or 'normal', from the heat pump target sensor's attributes."""
    if attrs.get("opted_out") or attrs.get("targeted") is False:
        return "normal"
    if attrs.get("run_now") or attrs.get("control_signal") == SIGNAL_ENERGY_SOAK:
        return "soak"
    if attrs.get("control_signal") == SIGNAL_LOAD_SHED:
        return "shed"
    return "normal"


def clamp_temperature(temperature: float | None, attrs: dict[str, Any]) -> float | None:
    """Keep a target inside the unit's own range (a pool heat pump tops out near 30 °C)."""
    if temperature is None:
        return None
    low, high = _as_float(attrs.get("min_temp")), _as_float(attrs.get("max_temp"))
    if high is not None:
        temperature = min(temperature, high)
    if low is not None:
        temperature = max(temperature, low)
    return temperature


def match_operation_mode(mode: str | None, attrs: dict[str, Any]) -> str | None:
    """The unit's own spelling of `mode` ("Boost" -> "boost"), or None if it has no such mode."""
    if not mode:
        return None
    modes = attrs.get("operation_list")
    if not modes:
        return mode
    return next((m for m in modes if str(m).lower() == mode.lower()), None)


def preset_temperature(opts: dict[str, Any], key: str) -> float | None:
    """A fixed temperature from the automation; 0 or empty means not set."""
    value = _as_float(opts.get(key))
    return value if value else None


def snapshot(domain: str, state: str, attrs: dict[str, Any]) -> dict[str, Any]:
    """What the heat pump is doing now, enough to put it back later."""
    held: dict[str, Any] = {"on": state not in ("off", "idle") if domain != "switch" else state == "on"}
    if domain == "water_heater":
        held["temperature"] = _as_float(attrs.get("temperature"))
        # localtuya leaves operation_mode empty and the state unknown; there is no mode to keep
        held["operation_mode"] = attrs.get("operation_mode") or (
            state if state not in ("off", *UNAVAILABLE_STATES) else None
        )
    elif domain == "climate":
        held["hvac_mode"] = state
        held["temperature"] = _as_float(attrs.get("temperature"))
    return held


def plan_heat_pump(
    held: dict[str, Any] | None, *, phase: str, now: dict[str, Any], setpoint_only: bool = False
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """
    Work out the state to put the heat pump in (None = leave it), what to remember
    next (None = nothing held), and a short reason.
    """
    if phase == "normal":
        if held is None:
            return None, None, "normal; nothing to restore"
        return held, None, "normal; restoring what it was doing before"
    if held is None:
        held = now
    want_on = phase == "soak"
    if phase == "shed" and (setpoint_only or not now["on"]):
        return None, held, "load shed; left to the power switch" if setpoint_only else "load shed; already off"
    return {"on": want_on}, held, "energy soak; switching on" if want_on else "load shed; switching off"


class HeatPumpController:
    """Persists each heat pump's pre-event state and applies `overture.apply_heat_pump`."""

    def __init__(self, hass: Any) -> None:
        from homeassistant.helpers.storage import Store

        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._held: dict[str, dict[str, Any]] = {}
        # Each automation's last call, by automation entity, to re-apply after a restart
        self._calls: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        if "held" in stored and "calls" in stored:
            self._held, self._calls = stored["held"], stored["calls"]
        else:  # saved before calls were remembered
            self._held = stored

    def _save(self) -> None:
        self._store.async_delay_save(lambda: {"held": self._held, "calls": self._calls}, 1)

    async def async_handle_call(self, call: Any) -> dict[str, Any]:
        """The service: an automation run, i.e. the phase changed or it was saved."""
        opts = dict(call.data)
        automation = opts.pop("automation", None)
        result = await self.async_apply(opts, call.context)
        if automation:
            self._calls[automation] = {
                k: list(v) if isinstance(v, (list, tuple)) else v for k, v in opts.items()
            }
            self._save()
        return result

    def async_resume(self) -> None:
        """After a restart, re-apply each automation's current phase once Conductor has reported."""
        from homeassistant.helpers.event import async_call_later

        async def _resume(_now: Any) -> None:
            for automation, opts in list(self._calls.items()):
                state = self.hass.states.get(automation)
                if state is None:  # automation deleted: it no longer drives this heat pump
                    self._calls.pop(automation, None)
                    self._save()
                    continue
                if state.state != "on":
                    continue
                try:
                    await self.async_apply(opts, None)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Overture heat pump resume for %s failed: %s", automation, err)

        if self._calls:
            async_call_later(self.hass, STARTUP_DELAY, _resume)

    async def async_apply(self, opts: dict[str, Any], context: Any) -> dict[str, Any]:
        sensor = opts.get("target_sensor", DEFAULT_TARGET_SENSOR)
        target_state = self.hass.states.get(sensor)
        if target_state is None or target_state.state in UNAVAILABLE_STATES:
            return {"skipped": f"{sensor} is {target_state.state if target_state else 'missing'}"}
        phase = directive_phase(target_state.attributes)
        # Conductor only says Boost, Coast or Normal: the temperatures are this heat pump's
        # own (a pool heat pump and a hot water tank want very different ones). No Boost
        # setpoint set means switch on and leave its setpoint alone
        soak_temperature = preset_temperature(opts, "boost_temperature")

        switches = opts.get("power_switch", [])
        results: dict[str, Any] = {}
        async with self._lock:
            for entity_id in opts.get("entity_id", []):
                results[entity_id] = await self._async_apply_one(
                    entity_id, phase, soak_temperature, opts, context, setpoint_only=bool(switches)
                )
            for entity_id in switches:
                results[entity_id] = await self._async_apply_one(
                    entity_id, phase, None, opts, context, power_only=True
                )
            self._save()
        return results

    async def _async_apply_one(
        self,
        entity_id: str,
        phase: str,
        soak_temperature: float | None,
        opts: dict[str, Any],
        context: Any,
        *,
        setpoint_only: bool = False,
        power_only: bool = False,
    ) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        # A power switch is only ever switched, whatever its domain
        domain = "switch" if power_only else entity_id.split(".", 1)[0]
        # A water heater whose integration never reports a mode (localtuya) shows as
        # unknown but still takes temperatures; only skip one that's really not there
        usable_unknown = (
            state is not None and state.state == "unknown" and domain in ("water_heater", "climate")
            and "temperature" in state.attributes
        )
        if state is None or (state.state in UNAVAILABLE_STATES and not usable_unknown):
            return {"reason": f"{entity_id} is {state.state if state else 'missing'}"}
        now = snapshot(domain, state.state, state.attributes)
        apply, held, reason = plan_heat_pump(
            self._held.get(entity_id), phase=phase, now=now, setpoint_only=setpoint_only
        )
        if held is None:
            self._held.pop(entity_id, None)
        else:
            self._held[entity_id] = held
        result: dict[str, Any] = {"phase": phase, "was_on": now["on"], "reason": reason}
        if phase == "shed" and domain in ("water_heater", "climate"):
            # Coast setpoint first, so it is what the unit holds while switched off
            try:
                result.update(await self._async_coast(entity_id, domain, opts, context))
            except Exception as err:  # noqa: BLE001
                result["error"] = str(err)
        if apply is None:
            return result
        if phase == "soak" and domain in ("water_heater", "climate"):
            result["temperature"] = clamp_temperature(soak_temperature, state.attributes)
        _LOGGER.info("Overture heat pump %s: %s", entity_id, result)
        try:
            if phase == "soak":
                result.update(await self._async_soak(entity_id, domain, soak_temperature, opts, context, setpoint_only))
            elif phase == "shed":
                await self._async_call(domain if domain != "switch" else "homeassistant", "turn_off", entity_id, {}, context)
            else:
                await self._async_restore(entity_id, domain, apply, opts, context, setpoint_only)
        except Exception as err:  # noqa: BLE001 - one unit failing mustn't stop the rest
            _LOGGER.warning("Overture heat pump %s: %s failed: %s", entity_id, reason, err)
            result["error"] = str(err)
        return result

    async def _async_soak(
        self, entity_id: str, domain: str, temperature: float | None, opts: dict[str, Any], context: Any, setpoint_only: bool
    ) -> dict[str, Any]:
        """Switch on and set the soak target; returns notes for the trace."""
        notes: dict[str, Any] = {}
        state = self.hass.states.get(entity_id)
        temperature = clamp_temperature(temperature, state.attributes)
        if domain == "water_heater":
            data: dict[str, Any] = {}
            if temperature is not None:
                data["temperature"] = temperature
            boost = opts.get("boost_operation_mode")
            mode = match_operation_mode(boost, state.attributes)
            if mode:
                data["operation_mode"] = mode
            elif boost:
                notes["operation_mode"] = f"{boost} isn't one of {state.attributes.get('operation_list')}"
            if not mode and not setpoint_only and state.state == "off":
                await self._async_call("water_heater", "turn_on", entity_id, {}, context)
            if "temperature" in data:
                await self._async_call("water_heater", "set_temperature", entity_id, data, context)
            elif data:
                await self._async_call("water_heater", "set_operation_mode", entity_id, data, context)
        elif domain == "climate":
            if not setpoint_only and state.state == "off":
                await self._async_call("climate", "turn_on", entity_id, {}, context)
            if temperature is not None:
                await self._async_call("climate", "set_temperature", entity_id, {"temperature": temperature}, context)
        else:
            await self._async_call("homeassistant", "turn_on", entity_id, {}, context)
        return notes

    async def _async_coast(self, entity_id: str, domain: str, opts: dict[str, Any], context: Any) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        temperature = clamp_temperature(preset_temperature(opts, "coast_temperature"), state.attributes)
        data: dict[str, Any] = {}
        if temperature is not None:
            data["temperature"] = temperature
        coast = opts.get("coast_operation_mode")
        mode = match_operation_mode(coast, state.attributes) if domain == "water_heater" else None
        if mode:
            data["operation_mode"] = mode
        if not data:
            return {}
        if "temperature" in data:
            await self._async_call(domain, "set_temperature", entity_id, data, context)
        else:
            await self._async_call(domain, "set_operation_mode", entity_id, data, context)
        return {"coast": data}

    async def _async_restore(
        self, entity_id: str, domain: str, held: dict[str, Any], opts: dict[str, Any], context: Any, setpoint_only: bool
    ) -> None:
        if domain == "water_heater":
            data = {k: held[k] for k in ("temperature", "operation_mode") if held.get(k) is not None}
            # Fixed Normal presets win over what was remembered
            state = self.hass.states.get(entity_id)
            attrs = state.attributes if state else {}
            normal_temperature = clamp_temperature(preset_temperature(opts, "normal_temperature"), attrs)
            if normal_temperature is not None:
                data["temperature"] = normal_temperature
            mode = match_operation_mode(opts.get("normal_operation_mode"), attrs)
            if mode:
                data["operation_mode"] = mode
            if setpoint_only:
                if data:
                    service = "set_temperature" if "temperature" in data else "set_operation_mode"
                    await self._async_call("water_heater", service, entity_id, data, context)
            elif held["on"]:
                if data.get("operation_mode") is None and self.hass.states.get(entity_id).state == "off":
                    await self._async_call("water_heater", "turn_on", entity_id, {}, context)
                if "temperature" in data:
                    await self._async_call("water_heater", "set_temperature", entity_id, data, context)
                elif "operation_mode" in data:
                    await self._async_call("water_heater", "set_operation_mode", entity_id, data, context)
            else:
                if "temperature" in data:
                    await self._async_call(
                        "water_heater", "set_temperature", entity_id, {"temperature": data["temperature"]}, context
                    )
                await self._async_call("water_heater", "turn_off", entity_id, {}, context)
        elif domain == "climate":
            if not setpoint_only:
                await self._async_call("climate", "set_hvac_mode", entity_id, {"hvac_mode": held["hvac_mode"]}, context)
            state = self.hass.states.get(entity_id)
            temperature = clamp_temperature(
                preset_temperature(opts, "normal_temperature"), state.attributes if state else {}
            ) or held.get("temperature")
            if (held["on"] or setpoint_only) and temperature is not None:
                await self._async_call("climate", "set_temperature", entity_id, {"temperature": temperature}, context)
        else:
            await self._async_call("homeassistant", "turn_on" if held["on"] else "turn_off", entity_id, {}, context)

    async def _async_call(
        self, domain: str, service: str, entity_id: str, data: dict[str, Any], context: Any
    ) -> None:
        await self.hass.services.async_call(
            domain, service, {"entity_id": entity_id, **data}, blocking=True, context=context
        )


async def async_setup_heat_pump_control(hass: Any) -> None:
    """Register `overture.apply_heat_pump` once per HA instance."""
    services = getattr(hass, "services", None)
    if services is None or not hasattr(services, "has_service"):
        return
    if services.has_service(DOMAIN, SERVICE_APPLY_HEAT_PUMP):
        return
    try:
        from .schema import vol
        from homeassistant.core import SupportsResponse
        from homeassistant.helpers import config_validation as cv
    except ImportError:
        return

    controller = HeatPumpController(hass)
    await controller.async_load()
    services.async_register(
        DOMAIN,
        SERVICE_APPLY_HEAT_PUMP,
        controller.async_handle_call,
        schema=vol.Schema(
            {
                # The calling automation (`this.entity_id`), to re-apply after a restart
                vol.Optional("automation"): vol.Any(None, cv.string),
                vol.Optional("entity_id", default=[]): cv.entity_ids,
                vol.Optional("power_switch", default=[]): cv.entity_ids,
                vol.Optional("target_sensor", default=DEFAULT_TARGET_SENSOR): cv.entity_id,
                vol.Optional("boost_operation_mode", default=""): cv.string,
                vol.Optional("normal_operation_mode", default=""): cv.string,
                vol.Optional("coast_operation_mode", default=""): cv.string,
                vol.Optional("boost_temperature"): vol.Any(None, vol.Coerce(float)),
                vol.Optional("coast_temperature"): vol.Any(None, vol.Coerce(float)),
                vol.Optional("normal_temperature"): vol.Any(None, vol.Coerce(float)),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.data.setdefault(DOMAIN, {})["heat_pump"] = controller
    from homeassistant.core import callback
    from homeassistant.helpers.start import async_at_started

    @callback
    def _resume(_hass: Any) -> None:
        controller.async_resume()

    async_at_started(hass, _resume)
