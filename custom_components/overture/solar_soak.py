"""
Solar soak: the Home Assistant half (planning lives in `solar_soak_plan.py`).

The solar soak blueprint calls `overture.solar_soak_step` every minute with the home's
meters and flexible loads. The engine reads them, asks the planner which loads should run
on spare solar, and switches them, remembering what each load was doing before so it can
put it back. A load the household changes while Overture holds it is theirs again for the
rest of the day.

Solar soak works with or without Conductor. While Conductor is running an Energy Soak or
Load Shed event (and the home follows Conductor), solar soak steps aside and puts back
what it holds, so the two never fight over the same equipment.

`sensor.overture_solar_soak` says what it is doing and why; `switch.overture_solar_soak`
turns it off and on. Settings and holds live in `.storage/overture.solar_soak`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable

try:
    from .const import DOMAIN, SIGNAL_ENERGY_SOAK, SIGNAL_LOAD_SHED
    from .solar_soak_plan import (
        DEFAULT_SOAK_SETTINGS,
        LOAD_AIRCON,
        LOAD_EV,
        LOAD_HOT_WATER,
        LOAD_POOL_HEATING,
        LOADS,
        TARIFF_FLAT,
        TARIFF_TIME_OF_USE,
        TARIFF_VARIABLE,
        TARIFFS,
        LoadState,
        Memory,
        Meters,
        SoakPlan,
        Weather,
        describe_order,
        ev_amps,
        normalise_order,
        note_idle,
        plan_soak,
        to_watts,
    )
    from .tariff_plan import KIND_FLAT, KIND_TOU, KIND_VARIABLE, soak_grid_ok, tariff_kind
except ImportError:
    from custom_components.overture.const import DOMAIN, SIGNAL_ENERGY_SOAK, SIGNAL_LOAD_SHED
    from custom_components.overture.solar_soak_plan import (
        DEFAULT_SOAK_SETTINGS,
        LOAD_AIRCON,
        LOAD_EV,
        LOAD_HOT_WATER,
        LOAD_POOL_HEATING,
        LOADS,
        TARIFF_FLAT,
        TARIFF_TIME_OF_USE,
        TARIFF_VARIABLE,
        TARIFFS,
        LoadState,
        Memory,
        Meters,
        SoakPlan,
        Weather,
        describe_order,
        ev_amps,
        normalise_order,
        note_idle,
        plan_soak,
        to_watts,
    )
    from custom_components.overture.tariff_plan import KIND_FLAT, KIND_TOU, KIND_VARIABLE, soak_grid_ok, tariff_kind

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.solar_soak"
STORAGE_VERSION = 1
SERVICE_SOLAR_SOAK_STEP = "solar_soak_step"
SERVICE_SET_SOLAR_SOAK_SETTINGS = "set_solar_soak_settings"
UNAVAILABLE = ("unavailable", "unknown")
WEATHER_REFRESH = timedelta(minutes=30)

# Blueprint inputs that are settings rather than entities
SETTING_INPUTS = (
    "tariff", "load_order", "cheap_price", "export_limit_w", "battery_full_pct",
    "battery_charge_rate_w", "precool_forecast_c", "precool_start", "precool_end",
    "precool_max_hours", "cooling_outdoor_c",
)


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class SolarSoakEngine:
    """Runs the home's flexible loads on spare solar."""

    def __init__(self, hass: Any) -> None:
        from homeassistant.helpers.storage import Store

        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.settings: dict[str, Any] = {"enabled": True, "weather_entity": ""}
        # kind -> {"entities": {entity_id: before}, "set": {entity_id: what Overture set}}
        self.holds: dict[str, dict[str, Any]] = {}
        # kind -> ISO date the household took it back on
        self.overridden: dict[str, str] = {}
        self.memory = Memory()
        self.plan: SoakPlan | None = None
        self.status = "Starting"
        self.last: dict[str, Any] = {}
        self._weather: Weather = Weather()
        self._weather_at: datetime | None = None
        self._listeners: list[Callable[[], None]] = []
        # When `last` was worked out (the household profile reads spare solar from it)
        self.last_step_at: datetime | None = None

    # ---------------------------------------------------------------- state
    def _now(self) -> datetime:
        from homeassistant.util import dt as dt_util

        return dt_util.now()

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.settings.update(data.get("settings") or {})
        self.holds = data.get("holds") or {}
        self.overridden = data.get("overridden") or {}

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {"settings": self.settings, "holds": self.holds, "overridden": self.overridden}, 1
        )

    def async_add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback) if callback in self._listeners else None

    def _changed(self) -> None:
        self._save()
        for callback in list(self._listeners):
            try:
                callback()
            except Exception as err:
                _LOGGER.error("Overture solar soak listener failed: %s", err)

    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", True))

    async def async_set_enabled(self, on: bool) -> None:
        self.settings["enabled"] = on
        if not on:
            await self._async_release_all(None)
            self.status = "Off"
        self._changed()

    async def async_set_settings(self, call: Any) -> None:
        for key, value in call.data.items():
            if key in ("enabled", "weather_entity"):
                self.settings[key] = value
        if not self.enabled:
            await self._async_release_all(call)
        self._changed()

    def _conductor_event(self) -> str | None:
        coordinator = self.hass.data.get(DOMAIN, {}).get("coordinator")
        dispatch = getattr(getattr(coordinator, "data", None), "dispatch", None)
        if dispatch is None or dispatch.opted_out:
            return None
        if dispatch.control_signal in (SIGNAL_ENERGY_SOAK, SIGNAL_LOAD_SHED):
            # Only pause while some equipment actually follows the event: under Maximise
            # Self-Consumption (or outside the tranche) solar soak keeps running
            active = getattr(coordinator, "active_assets", None)
            if callable(active) and not active():
                return None
            return dispatch.control_signal
        return None

    def _apply_household_profile(self, settings: dict[str, Any], data: dict[str, Any], now: datetime) -> None:
        """The household's tariff answers win over the blueprint's own tariff inputs."""
        household = self.hass.data.get(DOMAIN, {}).get("household_profile")
        profile = getattr(household, "profile", None)
        if not profile:
            return
        kind = tariff_kind(profile)
        settings["tariff"] = {KIND_FLAT: TARIFF_FLAT, KIND_TOU: TARIFF_TIME_OF_USE, KIND_VARIABLE: TARIFF_VARIABLE}[kind]
        settings["grid_ok_now"] = soak_grid_ok(profile, now)
        if kind == KIND_VARIABLE:
            settings["cheap_price"] = profile.get("cheap_price", settings["cheap_price"])
            if not data.get("price_entity") and profile.get("price_entity"):
                data["price_entity"] = profile["price_entity"]
        if profile.get("export_limit_w") and not data.get("export_limit_w"):
            settings["export_limit_w"] = profile["export_limit_w"]

    # ---------------------------------------------------------------- reading the home
    def _power(self, entity_id: str | None, *, invert: bool = False) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in UNAVAILABLE:
            return None
        watts = to_watts(state.state, state.attributes.get("unit_of_measurement"))
        if watts is None:
            return None
        return -watts if invert else watts

    def _number(self, entity_id: str | None) -> float | None:
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in UNAVAILABLE:
            return None
        try:
            return float(state.state)
        except ValueError:
            return None

    def _price(self, entity_id: str | None) -> float | None:
        """c/kWh. Amber and most retailers report $/kWh: those are converted."""
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in UNAVAILABLE:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        unit = str(state.attributes.get("unit_of_measurement") or "").lower()
        if "$" in unit or unit.startswith("aud") or (not unit.startswith("c") and abs(value) < 3):
            return value * 100
        return value

    def _meters(self, data: dict[str, Any]) -> Meters | None:
        grid = self._power(data.get("grid_power"), invert=bool(data.get("grid_export_positive")))
        if grid is None:
            return None
        # Tesla and most inverters report battery power positive while discharging
        battery = self._power(data.get("battery_power"), invert=not data.get("battery_charging_positive", False))
        return Meters(
            grid_w=grid,
            battery_w=battery or 0.0,
            battery_soc=self._number(data.get("battery_soc")),
            solar_w=self._power(data.get("solar_power")),
            price=self._price(data.get("price_entity")),
        )

    def _is_on(self, entity_id: str | None) -> bool | None:
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in UNAVAILABLE:
            return None
        return state.state not in ("off", "idle", "closed")

    def _loads(self, data: dict[str, Any], today: str) -> dict[str, LoadState]:
        loads: dict[str, LoadState] = {}

        # EV: charger switch and/or charging current
        switch, current = data.get("ev_charger_switch"), data.get("ev_charger_current")
        if switch or current:
            phases = int(_f(data.get("ev_phases"), 1) or 1)
            volts = 230.0 * phases
            plugged = self._is_on(data.get("ev_plugged")) if data.get("ev_plugged") else True
            reachable = any(self.hass.states.get(e) is not None for e in (switch, current) if e)
            ev = LoadState(
                LOAD_EV,
                available=reachable,
                ours=LOAD_EV in self.holds,
                on_elsewhere=bool(switch and self._is_on(switch)),
                power_w=self._power(data.get("ev_power")),
                nominal_w=_f(data.get("ev_max_amps"), 32) * volts if current else _f(data.get("ev_w"), 7000),
                min_w=_f(data.get("ev_min_amps"), 6) * volts if current else None,
                blocked="" if plugged is not False else "car isn't plugged in",
            )
            if ev.ours and ev.power_w is None and (self.holds[LOAD_EV].get("amps")):
                ev.power_w = float(self.holds[LOAD_EV]["amps"]) * volts
            loads[LOAD_EV] = ev

        for kind, prefix, default_w in (
            (LOAD_HOT_WATER, "hot_water", 1000.0),
            (LOAD_POOL_HEATING, "pool", 2000.0),
        ):
            main = data.get(f"{prefix}_heater")
            if not main:
                continue
            state = self.hass.states.get(main)
            power_switch = data.get(f"{prefix}_power_switch")
            target = _f(data.get(f"{prefix}_target_c"))
            blocked = ""
            if state is not None and target:
                now_c = _f(state.attributes.get("current_temperature"), -100)
                if now_c >= target - 0.5:
                    blocked = f"already at {now_c:g} °C"
            switch_like = power_switch or (main.split(".", 1)[0] in ("switch", "input_boolean") and main)
            loads[kind] = LoadState(
                kind,
                available=state is not None and (state.state not in UNAVAILABLE or "temperature" in state.attributes),
                ours=kind in self.holds,
                on_elsewhere=bool(switch_like and self._is_on(switch_like)),
                power_w=self._power(data.get(f"{prefix}_power")),
                nominal_w=_f(data.get(f"{prefix}_w"), default_w) or default_w,
                blocked=blocked,
            )

        climates = [c for c in (data.get("aircon") or []) if self.hass.states.get(c) is not None]
        if climates:
            cooling = [c for c in climates if self.hass.states.get(c).state in ("cool", "heat_cool", "auto", "dry")]
            loads[LOAD_AIRCON] = LoadState(
                LOAD_AIRCON,
                available=any(self.hass.states.get(c).state not in UNAVAILABLE for c in climates),
                ours=LOAD_AIRCON in self.holds,
                on_elsewhere=bool(cooling),
                power_w=self._power(data.get("aircon_power")),
                nominal_w=_f(data.get("aircon_w"), 2500) or 2500,
            )

        for kind, load in loads.items():
            if self.overridden.get(kind) == today and not load.ours:
                load.blocked = load.blocked or "the household took it back today"
        return loads

    async def _async_weather(self, data: dict[str, Any]) -> Weather:
        from .weather_source import async_forecast_max, outdoor_temperature, pick_weather_entity

        now = self._now()
        entity_id = pick_weather_entity(self.hass, data.get("weather_entity") or self.settings.get("weather_entity") or "")
        if self._weather_at is None or now - self._weather_at > WEATHER_REFRESH or self._weather_at.date() != now.date():
            self._weather.forecast_max_c = await async_forecast_max(self.hass, entity_id, now.date())
            self._weather_at = now
        self._weather.outdoor_c = outdoor_temperature(self.hass, entity_id, data.get("outdoor_temperature") or "")
        from .occupancy import home_is_empty

        people = self.hass.states.async_entity_ids("person")
        self._weather.away = home_is_empty(self.hass) if people else None
        self._weather_entity = entity_id
        return self._weather

    # ---------------------------------------------------------------- the minute's step
    async def async_step(self, call: Any) -> dict[str, Any]:
        data = dict(call.data)
        now = self._now()
        today = now.date().isoformat()
        settings = {**DEFAULT_SOAK_SETTINGS}
        settings.update({k: data[k] for k in SETTING_INPUTS if k in data and data[k] not in (None, "")})
        if settings.get("tariff") not in TARIFFS:
            settings["tariff"] = DEFAULT_SOAK_SETTINGS["tariff"]
        self._apply_household_profile(settings, data, now)

        if not self.enabled:
            self.status = "Off"
            released = await self._async_release_all(call)
            self._changed()
            return {"status": self.status, "released": released}
        event = self._conductor_event()
        if event:
            released = await self._async_release_all(call)
            self.status = f"Paused while Conductor runs {event}"
            self._changed()
            return {"status": self.status, "released": released}

        meters = self._meters(data)
        if meters is None:
            self.status = "No grid power reading"
            self._changed()
            return {"status": self.status}

        self._check_household(data, today)
        loads = self._loads(data, today)
        weather = await self._async_weather(data)
        plan = plan_soak(now, meters=meters, loads=loads, weather=weather, settings=settings, memory=self.memory)
        self.plan = plan
        actions: dict[str, str] = {}

        for kind, decision in plan.decisions.items():
            load = loads[kind]
            if decision.action in ("keep",) and load.ours and note_idle(kind, load, now, settings, self.memory):
                decision.action, decision.reason = "stop", "finished: it stopped drawing power"
            if decision.action == "start":
                await self._async_start(kind, data, decision.share_w or load.need_w, call)
                self.memory.switched_at[kind] = now
                actions[kind] = "started"
            elif decision.action == "stop" and load.ours:
                await self._async_release(kind, call)
                self.memory.switched_at[kind] = now
                actions[kind] = "stopped"
            elif decision.action == "keep" and load.ours and kind == LOAD_EV:
                if await self._async_ev_amps(data, decision.share_w, call):
                    actions[kind] = "amps"

        self.status = plan.summary()
        self.last = {
            "spare_w": round(plan.spare_w),
            "battery_share_w": round(plan.battery_share_w),
            "grid_w": round(meters.grid_w),
            "battery_w": round(meters.battery_w),
            "battery_soc": meters.battery_soc,
            "solar_w": round(meters.solar_w) if meters.solar_w is not None else None,
            "price_c_kwh": meters.price,
            "tariff": settings["tariff"],
            "grid_ok_now": bool(settings.get("grid_ok_now")),
            "order": describe_order(plan.order),
            "curtailed": plan.curtailed,
            "forecast_max_c": weather.forecast_max_c,
            "outdoor_c": weather.outdoor_c,
            "weather_entity": getattr(self, "_weather_entity", None),
            "aircon": plan.aircon_wanted or "not needed",
            "loads": {
                LOADS[k]: {"action": d.action, "reason": d.reason, "share_w": round(d.share_w), "probe": d.probe}
                for k, d in plan.decisions.items()
            },
        }
        self.last_step_at = now
        if actions:
            _LOGGER.info("Overture solar soak: %s (%s)", actions, self.last)
        self._changed()
        return {"status": self.status, "actions": actions, **self.last}

    def _check_household(self, data: dict[str, Any], today: str) -> None:
        """A held load the household switched off (or changed) is theirs again today."""
        for kind in list(self.holds):
            for entity_id, was_set in (self.holds[kind].get("set") or {}).items():
                state = self.hass.states.get(entity_id)
                if state is None or state.state in UNAVAILABLE:
                    continue
                changed = False
                if "state" in was_set and state.state != was_set["state"]:
                    changed = True
                if "temperature" in was_set and _f(state.attributes.get("temperature"), was_set["temperature"]) != was_set["temperature"]:
                    changed = True
                if changed:
                    _LOGGER.info("Overture solar soak: the household changed %s, leaving %s alone today", entity_id, kind)
                    self.holds.pop(kind, None)
                    self.overridden[kind] = today
                    self.memory.probing.discard(kind)
                    break

    # ---------------------------------------------------------------- switching
    async def _async_start(self, kind: str, data: dict[str, Any], share_w: float, call: Any) -> None:
        hold: dict[str, Any] = {"entities": {}, "set": {}}
        if kind == LOAD_EV:
            switch, current = data.get("ev_charger_switch"), data.get("ev_charger_current")
            if current:
                hold["entities"][current] = {"value": self._number(current)}
                amps = self._amps_for(data, share_w)
                await self._async_call("number", "set_value", current, call, {"value": amps})
                hold["amps"] = amps
            if switch:
                hold["entities"][switch] = {"state": self.hass.states.get(switch).state}
                await self._async_call("homeassistant", "turn_on", switch, call)
                hold["set"][switch] = {"state": "on"}
        elif kind in (LOAD_HOT_WATER, LOAD_POOL_HEATING):
            prefix = "hot_water" if kind == LOAD_HOT_WATER else "pool"
            main, power_switch = data.get(f"{prefix}_heater"), data.get(f"{prefix}_power_switch")
            target = _f(data.get(f"{prefix}_target_c"))
            domain = main.split(".", 1)[0]
            state = self.hass.states.get(main)
            if power_switch:
                hold["entities"][power_switch] = {"state": self.hass.states.get(power_switch).state}
                await self._async_call("homeassistant", "turn_on", power_switch, call)
                hold["set"][power_switch] = {"state": "on"}
            if domain in ("water_heater", "climate"):
                before = {"state": state.state, "temperature": _f(state.attributes.get("temperature"), None)}  # type: ignore[arg-type]
                hold["entities"][main] = before
                if not power_switch and state.state == "off":
                    await self._async_call(domain, "turn_on", main, call)
                if target:
                    target = _clamp(target, state.attributes)
                    await self._async_call(domain, "set_temperature", main, call, {"temperature": target})
                    hold["set"][main] = {"temperature": target}
            elif not power_switch:
                hold["entities"][main] = {"state": state.state}
                await self._async_call("homeassistant", "turn_on", main, call)
                hold["set"][main] = {"state": "on"}
        elif kind == LOAD_AIRCON:
            setpoint = _f(data.get("precool_setpoint_c"), 23) or 23
            for climate in data.get("aircon") or []:
                state = self.hass.states.get(climate)
                if state is None or state.state != "off":
                    continue  # one already running keeps the household's own setpoint
                hold["entities"][climate] = {"state": state.state, "temperature": _f(state.attributes.get("temperature"), None)}  # type: ignore[arg-type]
                mode = "cool" if "cool" in (state.attributes.get("hvac_modes") or ["cool"]) else None
                if mode:
                    await self._async_call("climate", "set_hvac_mode", climate, call, {"hvac_mode": mode})
                target = _clamp(setpoint, state.attributes)
                await self._async_call("climate", "set_temperature", climate, call, {"temperature": target})
                hold["set"][climate] = {"temperature": target}
        self.holds[kind] = hold

    def _amps_for(self, data: dict[str, Any], share_w: float) -> int:
        return ev_amps(
            share_w,
            phases=int(_f(data.get("ev_phases"), 1) or 1),
            min_amps=_f(data.get("ev_min_amps"), 6),
            max_amps=_f(data.get("ev_max_amps"), 32),
        )

    async def _async_ev_amps(self, data: dict[str, Any], share_w: float, call: Any) -> bool:
        current = data.get("ev_charger_current")
        hold = self.holds.get(LOAD_EV)
        if not current or hold is None:
            return False
        amps = self._amps_for(data, share_w)
        if amps == hold.get("amps"):
            return False
        await self._async_call("number", "set_value", current, call, {"value": amps})
        hold["amps"] = amps
        return True

    async def _async_release(self, kind: str, call: Any) -> list[str]:
        hold = self.holds.pop(kind, None) or {}
        moved: list[str] = []
        for entity_id, before in (hold.get("entities") or {}).items():
            state = self.hass.states.get(entity_id)
            if state is None or state.state in UNAVAILABLE:
                continue
            domain = entity_id.split(".", 1)[0]
            try:
                if domain == "number":
                    if before.get("value") is not None:
                        await self._async_call("number", "set_value", entity_id, call, {"value": before["value"]})
                elif domain in ("water_heater", "climate"):
                    if before.get("temperature") is not None:
                        await self._async_call(domain, "set_temperature", entity_id, call, {"temperature": before["temperature"]})
                    if before.get("state") == "off" and state.state != "off":
                        if domain == "climate":
                            await self._async_call("climate", "set_hvac_mode", entity_id, call, {"hvac_mode": "off"})
                        else:
                            await self._async_call("water_heater", "turn_off", entity_id, call)
                elif before.get("state") == "off" and state.state == "on":
                    await self._async_call("homeassistant", "turn_off", entity_id, call)
                moved.append(entity_id)
            except Exception as err:
                _LOGGER.warning("Overture solar soak could not put back %s: %s", entity_id, err)
        self.memory.probing.discard(kind)
        return moved

    async def _async_release_all(self, call: Any) -> list[str]:
        moved: list[str] = []
        for kind in list(self.holds):
            moved += await self._async_release(kind, call)
        return moved

    async def _async_call(
        self, domain: str, service: str, entity_id: str, call: Any, extra: dict[str, Any] | None = None
    ) -> None:
        try:
            await self.hass.services.async_call(
                domain,
                service,
                {"entity_id": entity_id, **(extra or {})},
                blocking=True,
                context=getattr(call, "context", None),
            )
        except Exception as err:  # one charger failing mustn't stop the rest
            _LOGGER.warning("Overture solar soak could not %s.%s %s: %s", domain, service, entity_id, err)


def _clamp(temperature: float, attrs: dict[str, Any]) -> float:
    high, low = _f(attrs.get("max_temp"), 1000), _f(attrs.get("min_temp"), -1000)
    return max(low, min(high, temperature))


async def async_setup_solar_soak(hass: Any) -> SolarSoakEngine | None:
    """Start the solar soak engine and register its actions, once per HA instance."""
    existing = hass.data.get(DOMAIN, {}).get("solar_soak")
    if existing is not None:
        return existing
    services = getattr(hass, "services", None)
    if services is None or not hasattr(services, "async_register"):
        return None
    try:
        from .schema import vol
        from homeassistant.core import SupportsResponse
        from homeassistant.helpers import config_validation as cv
    except ImportError:
        return None

    engine = SolarSoakEngine(hass)
    await engine.async_load()
    hass.data.setdefault(DOMAIN, {})["solar_soak"] = engine

    entity = vol.Any(None, "", cv.entity_id)
    number = vol.Any(None, "", vol.Coerce(float))
    services.async_register(
        DOMAIN,
        SERVICE_SOLAR_SOAK_STEP,
        engine.async_step,
        schema=vol.Schema(
            {
                vol.Required("grid_power"): cv.entity_id,
                vol.Optional("grid_export_positive", default=False): cv.boolean,
                vol.Optional("solar_power"): entity,
                vol.Optional("battery_power"): entity,
                vol.Optional("battery_charging_positive", default=False): cv.boolean,
                vol.Optional("battery_soc"): entity,
                vol.Optional("price_entity"): entity,
                vol.Optional("weather_entity"): entity,
                vol.Optional("outdoor_temperature"): entity,
                vol.Optional("ev_charger_switch"): entity,
                vol.Optional("ev_charger_current"): entity,
                vol.Optional("ev_power"): entity,
                vol.Optional("ev_plugged"): entity,
                vol.Optional("ev_min_amps"): number,
                vol.Optional("ev_max_amps"): number,
                vol.Optional("ev_phases"): number,
                vol.Optional("ev_w"): number,
                vol.Optional("hot_water_heater"): entity,
                vol.Optional("hot_water_power_switch"): entity,
                vol.Optional("hot_water_power"): entity,
                vol.Optional("hot_water_target_c"): number,
                vol.Optional("hot_water_w"): number,
                vol.Optional("aircon", default=[]): vol.Any(None, cv.entity_ids),
                vol.Optional("aircon_power"): entity,
                vol.Optional("aircon_w"): number,
                vol.Optional("precool_setpoint_c"): number,
                vol.Optional("pool_heater"): entity,
                vol.Optional("pool_power_switch"): entity,
                vol.Optional("pool_power"): entity,
                vol.Optional("pool_target_c"): number,
                vol.Optional("pool_w"): number,
                vol.Optional("tariff"): vol.Any(None, "", vol.In(list(TARIFFS))),
                vol.Optional("load_order"): vol.Any(None, cv.string, [cv.string]),
                vol.Optional("cheap_price"): number,
                vol.Optional("export_limit_w"): number,
                vol.Optional("battery_full_pct"): number,
                vol.Optional("battery_charge_rate_w"): number,
                vol.Optional("precool_forecast_c"): number,
                vol.Optional("precool_start"): vol.Any(None, cv.string),
                vol.Optional("precool_end"): vol.Any(None, cv.string),
                vol.Optional("cooling_outdoor_c"): number,
                vol.Optional("precool_max_hours"): number,
            },
            extra=vol.ALLOW_EXTRA,
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    services.async_register(
        DOMAIN,
        SERVICE_SET_SOLAR_SOAK_SETTINGS,
        engine.async_set_settings,
        schema=vol.Schema(
            {vol.Optional("enabled"): cv.boolean, vol.Optional("weather_entity"): vol.Any("", cv.entity_id)}
        ),
    )
    return engine


__all__ = ["SolarSoakEngine", "async_setup_solar_soak", "normalise_order"]
