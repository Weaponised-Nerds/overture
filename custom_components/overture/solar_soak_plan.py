"""
Solar soak: the pure planning half (no Home Assistant imports, so it is unit tested).

Solar soak runs the home's flexible loads on spare solar, without Conductor. Each minute
the solar soak blueprint calls `overture.solar_soak_step`; `solar_soak.py` reads the
home's meters and loads and asks `plan_soak` which loads should run.

How spare solar is worked out
  spare = export to the grid + what the home battery is charging at
          + what the loads Overture switched on are drawing now
That is the power left once the rest of the house is fed: power that would otherwise
go to the grid or into the battery. It is handed out down the household's load order
(EV > home battery > hot water > air conditioning > pool heating by default). The home
battery can't be switched, but its place in the order matters: loads after it only get
what is left once the battery has taken up to its charge rate, so they wait until the
battery is nearly full or the sun is strong enough for both.

Tariffs
- Flat and time-of-use tariffs: self-consumption only. A load Overture starts never
  pulls from the grid or drains the home battery: when spare solar runs short, the last
  load in the order is stopped first. One exception: on a time-of-use plan with a cheap
  daytime window (Synergy Midday Saver's 9 am to 3 pm super off-peak), the household
  profile sets `grid_ok_now` and loads may top up from the grid then, because that power
  is cheaper than anything later in the day. Never in the peak.
- Variable (wholesale) tariffs, such as Amber: as above, plus every eligible load may run
  from the grid while the price is at or below the household's cheap price.

Curtailed solar
Homes with an export limit (often 1.5 kW in WA) can't see how much more the panels could
make: once export sits at the limit and the battery is full, the inverter throttles the
panels. Then Overture tries the next load anyway (a probe); if the panels ramp up to
feed it, it keeps running, and if the home starts importing it stops and waits
`probe_backoff_min` before trying again.

Pre-cooling
Air conditioning only soaks up solar to pre-cool an empty home (by Home Assistant's
people; with nobody tracked it never does), for at most `precool_max_hours` before the
evening peak (`precool_end`), on a day forecast at or above `precool_forecast_c` or once
it is `cooling_outdoor_c` outside. Then it goes to the front of the order, because the
cool has to be banked before the peak, and the household comes home to a comfortable
house instead of switching the A/C on in the peak. An A/C that is already running is
never touched: it is presumably set the way the household likes it. Other days, its
share goes to the EV, hot water or pool.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

LOAD_EV = "ev"
LOAD_HOME_BATTERY = "home_battery"
LOAD_HOT_WATER = "hot_water"
LOAD_AIRCON = "aircon"
LOAD_POOL_HEATING = "pool_heating"

LOADS: dict[str, str] = {
    LOAD_EV: "EV",
    LOAD_HOME_BATTERY: "Home battery",
    LOAD_HOT_WATER: "Hot water",
    LOAD_AIRCON: "Air conditioning",
    LOAD_POOL_HEATING: "Pool heating",
}
DEFAULT_LOAD_ORDER: list[str] = [LOAD_EV, LOAD_HOME_BATTERY, LOAD_HOT_WATER, LOAD_AIRCON, LOAD_POOL_HEATING]

TARIFF_FLAT = "flat"
TARIFF_TIME_OF_USE = "time_of_use"
TARIFF_VARIABLE = "variable"
TARIFFS = (TARIFF_FLAT, TARIFF_TIME_OF_USE, TARIFF_VARIABLE)

DEFAULT_SOAK_SETTINGS: dict[str, Any] = {
    "enabled": True,
    # flat / time_of_use: solar only. variable: may also run from the grid when it's cheap
    "tariff": TARIFF_FLAT,
    "load_order": list(DEFAULT_LOAD_ORDER),
    # c/kWh. On a variable tariff, every eligible load may run from the grid at or below it
    "cheap_price": 8.0,
    # Loads after the home battery wait for it to reach this, or for spare beyond its charge rate
    "battery_full_pct": 95.0,
    "battery_charge_rate_w": 5000.0,
    # How much import (W) is ignored, for meter lag and the fridge kicking in
    "import_tolerance_w": 250.0,
    # A load only starts (or stops) after spare solar has said so for this long
    "start_delay_min": 3.0,
    "stop_delay_min": 3.0,
    # Compressors (heat pumps, A/C) mustn't short-cycle
    "min_run_min": 10.0,
    "min_off_min": 10.0,
    # 0 = no export limit known. Set it to probe for curtailed solar
    "export_limit_w": 0.0,
    "probe_backoff_min": 30.0,
    # Air conditioning: pre-cool on hot days, otherwise only when it's hot outside
    "precool_forecast_c": 32.0,
    "precool_start": "11:00",
    "precool_end": "16:00",
    "precool_max_hours": 3.0,
    "cooling_outdoor_c": 30.0,
    "hot_day_precool_first": True,
    # A load drawing less than this (W) for `satisfied_min` is finished (car full, tank hot)
    "idle_w": 150.0,
    "satisfied_min": 10.0,
    "satisfied_hours": 3.0,
}

# A load that is soaking but whose share would go this far below what it needs keeps
# running while the shortfall is within the import tolerance
EV_VOLTS = 230.0


def parse_hhmm(value: Any, fallback: str = "00:00") -> time:
    for text in (value, fallback):
        try:
            hours, minutes = str(text).split(":")[:2]
            return time(int(hours), int(minutes))
        except (ValueError, TypeError):
            continue
    return time(0, 0)


def normalise_order(order: Any) -> list[str]:
    """
    The household's load order, from a list or text such as "ev > hot water > battery".
    Unknown names are dropped and loads left out are added at the end, in default order.
    """
    if isinstance(order, str):
        parts = [p for chunk in order.replace(">", ",").split(",") for p in [chunk.strip()]]
    else:
        parts = [str(p).strip() for p in (order or [])]
    aliases = {
        "ev": LOAD_EV, "car": LOAD_EV, "ev charger": LOAD_EV, "ev charging": LOAD_EV,
        "battery": LOAD_HOME_BATTERY, "home battery": LOAD_HOME_BATTERY, "home_battery": LOAD_HOME_BATTERY,
        "hot water": LOAD_HOT_WATER, "hot_water": LOAD_HOT_WATER, "hot water storage": LOAD_HOT_WATER,
        "aircon": LOAD_AIRCON, "air conditioning": LOAD_AIRCON, "ac": LOAD_AIRCON, "a/c": LOAD_AIRCON,
        "pre-cool": LOAD_AIRCON, "precool": LOAD_AIRCON,
        "pool": LOAD_POOL_HEATING, "pool heating": LOAD_POOL_HEATING, "pool_heating": LOAD_POOL_HEATING,
        "pool heater": LOAD_POOL_HEATING,
    }
    out: list[str] = []
    for part in parts:
        kind = aliases.get(part.lower().replace("-", " ").strip()) or aliases.get(part.lower())
        if kind and kind not in out:
            out.append(kind)
    return out + [k for k in DEFAULT_LOAD_ORDER if k not in out]


def describe_order(order: list[str]) -> str:
    return " > ".join(LOADS[k] for k in order)


@dataclass
class LoadState:
    """One flexible load, as the engine sees it this minute."""

    kind: str
    # Assigned and reachable
    available: bool = True
    # Overture switched it on and still holds it
    ours: bool = False
    # Switched on by someone else (the household, a schedule): left alone
    on_elsewhere: bool = False
    # What it draws now (W), when it has a power sensor; None = use nominal_w
    power_w: float | None = None
    # What it draws when running, and the least it can run on (EV: 6 A)
    nominal_w: float = 1000.0
    min_w: float | None = None
    # Why it may not soak today (car not plugged in, tank hot), or "" when it may
    blocked: str = ""

    @property
    def need_w(self) -> float:
        return self.min_w if self.min_w is not None else self.nominal_w

    @property
    def drawing_w(self) -> float:
        if self.power_w is not None:
            return max(0.0, self.power_w)
        return self.nominal_w if self.ours else 0.0


@dataclass
class Meters:
    """The home's meters, in watts: grid import positive, battery charging positive."""

    grid_w: float
    battery_w: float = 0.0
    battery_soc: float | None = None
    solar_w: float | None = None
    price: float | None = None  # c/kWh, variable tariffs only


@dataclass
class Weather:
    forecast_max_c: float | None = None
    outdoor_c: float | None = None
    # Nobody home (True), someone home (False), or nobody tracked (None)
    away: bool | None = None


@dataclass
class Memory:
    """What the engine remembers between minutes, per load."""

    # kind -> (want_on, since)
    pending: dict[str, tuple[bool, datetime]] = field(default_factory=dict)
    # kind -> when it was last switched by Overture
    switched_at: dict[str, datetime] = field(default_factory=dict)
    # kind -> no probe before this
    probe_backoff: dict[str, datetime] = field(default_factory=dict)
    # kind -> started as a probe (curtailed solar)
    probing: set[str] = field(default_factory=set)
    # kind -> idle since (drawing nothing while held on)
    idle_since: dict[str, datetime] = field(default_factory=dict)
    # kind -> finished until (car full, tank hot)
    satisfied_until: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Decision:
    kind: str
    action: str  # "start", "stop", "keep", "idle" (off, stays off), "set" (EV amps change)
    reason: str
    share_w: float = 0.0
    probe: bool = False


@dataclass
class SoakPlan:
    spare_w: float
    order: list[str]
    grid_ok: bool
    curtailed: bool
    aircon_wanted: str
    decisions: dict[str, Decision]
    battery_share_w: float = 0.0

    def summary(self) -> str:
        running = [d for d in self.decisions.values() if d.action in ("start", "keep", "set")]
        if running:
            names = ", ".join(LOADS[d.kind] if d.kind == LOAD_EV else LOADS[d.kind].lower() for d in running)
            source = "cheap grid power" if self.grid_ok else "spare solar"
            text = f"Running {names} on {source}"
            return text[0].upper() + text[1:]
        if self.grid_ok:
            return "Cheap power, nothing to run"
        if self.spare_w > 100:
            return f"{self.spare_w / 1000:.1f} kW spare, nothing ready to soak it up"
        return "Waiting for spare solar"


def aircon_wanted(now: datetime, weather: Weather, settings: dict[str, Any]) -> tuple[str, str]:
    """
    ("precool", why) while the A/C may pre-cool on spare solar, or ("", why not), when its
    share should go to other loads. Occupancy is checked separately (`plan_soak`), so a
    pre-cool that has started keeps going when the household comes home.
    """
    s = {**DEFAULT_SOAK_SETTINGS, **(settings or {})}
    end = parse_hhmm(s.get("precool_end"), DEFAULT_SOAK_SETTINGS["precool_end"])
    start = parse_hhmm(s.get("precool_start"), DEFAULT_SOAK_SETTINGS["precool_start"])
    hours = float(s.get("precool_max_hours") or 0)
    if hours > 0:
        earliest = (datetime.combine(now.date(), end) - timedelta(hours=hours)).time()
        start = max(start, earliest)
    hot_day = float(s["precool_forecast_c"])
    hot_out = float(s["cooling_outdoor_c"])
    clock = now.time()
    if not start <= clock < end:
        return "", f"pre-cooling only runs {start.strftime('%H:%M')} to {end.strftime('%H:%M')}"
    if weather.forecast_max_c is not None and weather.forecast_max_c >= hot_day:
        return "precool", f"forecast {weather.forecast_max_c:g} °C: pre-cooling before the evening peak"
    if weather.outdoor_c is not None and weather.outdoor_c >= hot_out:
        return "precool", f"{weather.outdoor_c:g} °C outside: pre-cooling before the evening peak"
    if weather.forecast_max_c is None and weather.outdoor_c is None:
        return "", "no weather to go by, so the A/C is left alone"
    return "", "not hot enough to pre-cool, so its share goes to the other loads"


def plan_soak(
    now: datetime,
    *,
    meters: Meters,
    loads: dict[str, LoadState],
    weather: Weather,
    settings: dict[str, Any],
    memory: Memory,
) -> SoakPlan:
    """Decide which loads run this minute. Updates `memory` (timers, probes)."""
    s = {**DEFAULT_SOAK_SETTINGS, **(settings or {})}
    order = normalise_order(s.get("load_order"))
    tolerance = float(s["import_tolerance_w"])

    ac_mode, ac_reason = aircon_wanted(now, weather, s)
    if ac_mode == "precool" and s.get("hot_day_precool_first", True):
        order = [LOAD_AIRCON] + [k for k in order if k != LOAD_AIRCON]

    ours_w = sum(load.drawing_w for load in loads.values() if load.ours)
    spare = -meters.grid_w + meters.battery_w + ours_w

    grid_ok = bool(s.get("grid_ok_now")) or (
        s.get("tariff") == TARIFF_VARIABLE
        and meters.price is not None
        and meters.price <= float(s["cheap_price"])
    )
    export_limit = float(s.get("export_limit_w") or 0)
    battery_full = meters.battery_soc is None or meters.battery_soc >= float(s["battery_full_pct"])
    curtailed = export_limit > 0 and -meters.grid_w >= export_limit - 300 and battery_full

    pool = math.inf if grid_ok else spare
    decisions: dict[str, Decision] = {}
    battery_share = 0.0
    probe_used = any(k in memory.probing for k, load in loads.items() if load.ours)

    for kind in order:
        if kind == LOAD_HOME_BATTERY:
            if meters.battery_soc is not None and not battery_full and not grid_ok:
                battery_share = max(0.0, min(pool, float(s["battery_charge_rate_w"])))
                pool -= battery_share
            continue
        load = loads.get(kind)
        if load is None or not load.available:
            continue

        blocked = load.blocked
        until = memory.satisfied_until.get(kind)
        if not blocked and until is not None and now < until:
            blocked = "finished for now"
        if not blocked and kind == LOAD_AIRCON and not ac_mode:
            blocked = ac_reason
        if not blocked and kind == LOAD_AIRCON and not load.ours and weather.away is not True:
            blocked = (
                "someone is home, so it isn't switched on" if weather.away is False
                else "no one's phone is tracked, so Overture can't tell the home is empty"
            )
        if not blocked and load.on_elsewhere and not load.ours:
            blocked = "switched on by the household, left alone"

        probe = False
        if blocked:
            want = False
            share = 0.0
            reason = blocked
        elif load.ours:
            # Running: keep it while its share covers what it draws, give or take the tolerance
            draw = load.drawing_w if load.power_w is not None else load.nominal_w
            floor = min(load.need_w, draw) if draw > 0 else load.need_w
            share = max(0.0, min(pool, max(load.nominal_w, draw)))
            want = pool + tolerance >= floor
            reason = ("cheap power" if grid_ok else "spare solar covers it") if want else "not enough spare solar"
            if want and kind in memory.probing and pool >= floor:
                memory.probing.discard(kind)  # the panels ramped up to feed it
        else:
            share = max(0.0, min(pool, load.nominal_w))
            want = pool >= load.need_w
            reason = ("cheap power" if grid_ok else "enough spare solar") if want else (
                f"needs {load.need_w / 1000:.1f} kW, {max(pool, 0) / 1000:.1f} kW spare"
            )
            if not want and curtailed and not probe_used and now >= memory.probe_backoff.get(kind, now):
                want = probe = probe_used = True
                share = 0.0
                reason = "export is at its limit, so the panels are probably being held back: trying it"
        if kind == LOAD_AIRCON and not blocked:
            reason = f"{reason}; {ac_reason}"
        if want:
            pool -= share

        action = _settle(kind, want, bool(blocked), load, now, s, memory)
        if action == "start" and probe:
            memory.probing.add(kind)
        elif action == "stop" and kind in memory.probing:
            memory.probing.discard(kind)
            memory.probe_backoff[kind] = now + timedelta(minutes=float(s["probe_backoff_min"]))
        decisions[kind] = Decision(kind, action, reason, share_w=share if want else 0.0, probe=probe)

    return SoakPlan(
        spare_w=spare,
        order=order,
        grid_ok=grid_ok,
        curtailed=curtailed,
        aircon_wanted=ac_mode,
        decisions=decisions,
        battery_share_w=battery_share,
    )


def _settle(
    kind: str,
    want: bool,
    blocked: bool,
    load: LoadState,
    now: datetime,
    s: dict[str, Any],
    memory: Memory,
) -> str:
    """Turn this minute's want into an action, with start/stop delays and minimum run/off times."""
    running = load.ours
    if want == running:
        memory.pending.pop(kind, None)
        return "keep" if running else "idle"

    pending = memory.pending.get(kind)
    if pending is None or pending[0] != want:
        memory.pending[kind] = (want, now)
        pending = memory.pending[kind]
    delay = float(s["start_delay_min"] if want else s["stop_delay_min"])
    if blocked and not want:
        delay = 0.0  # car unplugged, household took over: stop at once
    if now - pending[1] < timedelta(minutes=delay):
        return "keep" if running else "idle"

    last = memory.switched_at.get(kind)
    compressor = kind in (LOAD_AIRCON, LOAD_HOT_WATER, LOAD_POOL_HEATING)
    if compressor and last is not None and not blocked:
        hold = float(s["min_run_min"] if running else s["min_off_min"])
        if now - last < timedelta(minutes=hold):
            return "keep" if running else "idle"

    memory.pending.pop(kind, None)
    return "start" if want else "stop"


def ev_amps(share_w: float, *, phases: int = 1, min_amps: float = 6, max_amps: float = 32) -> int:
    """Charging current for a share of spare solar, never below the charger's minimum."""
    amps = math.floor(share_w / (EV_VOLTS * max(1, phases)))
    return int(max(min_amps, min(max_amps, amps)))


def note_idle(
    kind: str, load: LoadState, now: datetime, settings: dict[str, Any], memory: Memory
) -> bool:
    """
    Track a held-on load that draws nothing (car full, tank at temperature). Returns True
    once it has idled for `satisfied_min`: it is then finished for `satisfied_hours`.
    """
    s = {**DEFAULT_SOAK_SETTINGS, **(settings or {})}
    if not load.ours or load.power_w is None or load.power_w >= float(s["idle_w"]):
        memory.idle_since.pop(kind, None)
        return False
    since = memory.idle_since.setdefault(kind, now)
    if now - since >= timedelta(minutes=float(s["satisfied_min"])):
        memory.idle_since.pop(kind, None)
        memory.satisfied_until[kind] = now + timedelta(hours=float(s["satisfied_hours"]))
        return True
    return False


def to_watts(value: Any, unit: Any) -> float | None:
    """A power reading in W, from W or kW (MW too, for completeness)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    unit = str(unit or "W").strip()
    if unit.lower() == "kw":
        return number * 1000
    if unit.lower() == "mw" and unit != "mW":
        return number * 1_000_000
    return number
