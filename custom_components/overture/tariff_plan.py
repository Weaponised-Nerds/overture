"""
Household tariff profile and persona: the pure half (no Home Assistant imports, unit tested).

The Overture Assistant asks a household about its electricity plan, how it is paid for
exports, whether its battery is in a retailer's Virtual Power Plant, and then which of two
personas it wants:

- Maximise Self-Consumption (`self_consumption`): every decision is local and aims at the
  household's own bill. Conductor's shed and soak signals are not followed.
- Grid Optimisation / VPP Participant (`grid_optimisation`): the same local baseline, plus
  Conductor's signals, filtered by the tariff so they never cost the household money.

The tariff guardrails apply to both personas:
- R1: on a time-of-use plan, extra load (EV, hot water, pre-cool, battery grid charging)
  never runs from the grid in the peak.
- R4: a battery in a retailer VPP (such as Synergy Battery Rewards) belongs to that VPP:
  Overture never changes its mode, reserve or grid charging.
- On a flat plan a soak only runs when it's paid at least the import price, or when spare
  solar covers it.

Conductor keeps broadcasting one signal to every home; this module decides, in the home,
which parts of it to act on. Conductor never learns the tariff.

Prices are WA (Synergy, SWIS) from 1 July 2026, GST inclusive. EV Add On's overnight rate
is the 2025 figure plus the 2.75% July 2026 rise (Synergy had not published it when this
was written). They change every 1 July: `PRICES_AS_OF` lets the assistant re-ask.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Any

PRICES_AS_OF = "2026-07-01"

PERSONA_SELF = "self_consumption"
PERSONA_GRID = "grid_optimisation"
PERSONAS: dict[str, str] = {
    PERSONA_SELF: "Maximise Self-Consumption",
    PERSONA_GRID: "Grid Optimisation / VPP Participant",
}

KIND_FLAT = "flat"
KIND_TOU = "time_of_use"
KIND_VARIABLE = "variable"

ROLE_FLAT = "flat"
ROLE_PEAK = "peak"
ROLE_SHOULDER = "shoulder"
ROLE_CHEAP = "cheap"  # super off-peak: the cheapest daytime window
ROLE_OVERNIGHT = "overnight"
ROLE_VARIABLE = "variable"

ASSET_EV = "ev"
ASSET_HEAT_PUMP = "heat_pump"
ASSET_HVAC = "hvac"
ASSET_HOME_BATTERY = "home_battery"
ASSETS = (ASSET_EV, ASSET_HEAT_PUMP, ASSET_HVAC, ASSET_HOME_BATTERY)

# What a Conductor directive asks of an asset
INTENT_NORMAL = "normal"
INTENT_ADD = "add"  # more load: charge now, boost, pre-cool/pre-heat
INTENT_SHED = "shed"  # less load: pause, coast, drift
INTENT_GRID_CHARGE = "grid_charge"  # battery charging from the grid
INTENT_HOLD = "hold"  # battery holding its reserve (storm watch, peak hold)


def _p(name: str, start: str, end: str, c_kwh: float, role: str) -> dict[str, Any]:
    return {"name": name, "start": start, "end": end, "c_kwh": c_kwh, "role": role}


PLANS: dict[str, dict[str, Any]] = {
    "synergy_a1": {
        "label": "Synergy Home Plan A1",
        "kind": KIND_FLAT,
        "supply_c_day": 119.24,
        "periods": [_p("Any time", "00:00", "00:00", 33.26, ROLE_FLAT)],
    },
    "synergy_midday_saver": {
        "label": "Synergy Midday Saver",
        "kind": KIND_TOU,
        "supply_c_day": 132.78,
        "periods": [
            _p("Super off-peak", "09:00", "15:00", 8.85, ROLE_CHEAP),
            _p("Peak", "15:00", "21:00", 55.33, ROLE_PEAK),
            _p("Off-peak", "21:00", "09:00", 24.34, ROLE_SHOULDER),
        ],
    },
    "synergy_ev_add_on": {
        "label": "Synergy with EV Add On",
        "kind": KIND_TOU,
        "supply_c_day": 132.78,
        "periods": [
            _p("Super off-peak", "09:00", "15:00", 8.85, ROLE_CHEAP),
            _p("Peak", "15:00", "21:00", 55.33, ROLE_PEAK),
            _p("Off-peak", "21:00", "23:00", 24.34, ROLE_SHOULDER),
            _p("Overnight", "23:00", "06:00", 19.92, ROLE_OVERNIGHT),
            _p("Off-peak", "06:00", "09:00", 24.34, ROLE_SHOULDER),
        ],
    },
    "custom_flat": {"label": "Another flat-rate plan", "kind": KIND_FLAT, "periods": []},
    "custom_time_of_use": {"label": "Another time-of-use plan", "kind": KIND_TOU, "periods": []},
    "variable": {"label": "A price that changes every half hour", "kind": KIND_VARIABLE, "periods": []},
}

EXPORTS: dict[str, dict[str, Any]] = {
    "debs": {
        "label": "DEBS (10 c 3pm-9pm, 2 c other times)",
        "periods": [_p("Peak export", "15:00", "21:00", 10.0, ROLE_PEAK), _p("Export", "21:00", "15:00", 2.0, ROLE_SHOULDER)],
    },
    "rebs": {"label": "REBS (older flat buyback)", "periods": [_p("Export", "00:00", "00:00", 7.135, ROLE_FLAT)]},
    "none": {"label": "Nothing, or zero export", "periods": []},
    "custom": {"label": "Another feed-in rate", "periods": []},
}

VPP_NONE = "none"
VPP_SYNERGY = "synergy_battery_rewards"
VPP_OTHER = "other_retailer"
VPP_CONDUCTOR = "conductor"
VPPS: dict[str, str] = {
    VPP_NONE: "Not in a VPP",
    VPP_SYNERGY: "Synergy Battery Rewards",
    VPP_OTHER: "Another retailer's VPP",
    VPP_CONDUCTOR: "Conductor (Overture's own program)",
}
# VPPs that run the battery themselves, so Overture keeps its hands off it
RETAILER_VPPS = (VPP_SYNERGY, VPP_OTHER)

DEFAULT_PROFILE: dict[str, Any] = {
    "persona": PERSONA_SELF,
    "plan": "synergy_a1",
    "periods": [],  # custom_time_of_use: [{name, start, end, c_kwh, role?}]
    "flat_c_kwh": None,  # custom_flat
    "export": "debs",
    "export_periods": [],  # custom export
    "export_limit_w": 0.0,
    "vpp": VPP_NONE,
    "vpp_name": "",  # other_retailer: which one
    "cheap_price": 8.0,  # variable: c/kWh at or below which extra load may run from the grid
    "price_entity": "",  # variable: the live price sensor
    "trial_house": False,
    "prices_as_of": PRICES_AS_OF,
}


def parse_hhmm(value: Any, fallback: str = "00:00") -> time:
    for text in (value, fallback):
        try:
            hours, minutes = str(text).split(":")[:2]
            return time(int(hours) % 24, int(minutes))
        except (ValueError, TypeError):
            continue
    return time(0, 0)


def _minutes(value: Any) -> int:
    t = parse_hhmm(value)
    return t.hour * 60 + t.minute


def _in_window(start: Any, end: Any, at: time) -> bool:
    """True when `at` is inside [start, end). start == end means all day; windows may wrap midnight."""
    s, e, m = _minutes(start), _minutes(end), at.hour * 60 + at.minute
    if s == e:
        return True
    if s < e:
        return s <= m < e
    return m >= s or m < e


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clean_periods(raw: Any) -> list[dict[str, Any]]:
    """Validate household-entered periods and give each a role by price, when it has none."""
    periods: list[dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        price = _f(item.get("c_kwh"))
        if price is None:
            continue
        periods.append(
            {
                "name": str(item.get("name") or "Period"),
                "start": parse_hhmm(item.get("start")).strftime("%H:%M"),
                "end": parse_hhmm(item.get("end")).strftime("%H:%M"),
                "c_kwh": price,
                "role": item.get("role") if item.get("role") in (ROLE_PEAK, ROLE_SHOULDER, ROLE_CHEAP, ROLE_OVERNIGHT) else None,
            }
        )
    prices = sorted({p["c_kwh"] for p in periods})
    for p in periods:
        if p["role"]:
            continue
        if len(prices) < 2:
            p["role"] = ROLE_SHOULDER
        elif p["c_kwh"] == prices[-1]:
            p["role"] = ROLE_PEAK
        elif p["c_kwh"] == prices[0]:
            p["role"] = ROLE_CHEAP
        else:
            p["role"] = ROLE_SHOULDER
    return periods


def normalise_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    """A complete profile from whatever was saved or sent, with safe defaults."""
    profile = {**DEFAULT_PROFILE, **{k: v for k, v in (raw or {}).items() if k in DEFAULT_PROFILE}}
    if profile["persona"] not in PERSONAS:
        profile["persona"] = DEFAULT_PROFILE["persona"]
    if profile["plan"] not in PLANS:
        profile["plan"] = DEFAULT_PROFILE["plan"]
    if profile["export"] not in EXPORTS:
        profile["export"] = DEFAULT_PROFILE["export"]
    if profile["vpp"] not in VPPS:
        profile["vpp"] = DEFAULT_PROFILE["vpp"]
    profile["periods"] = _clean_periods(profile.get("periods"))
    profile["export_periods"] = _clean_periods(profile.get("export_periods"))
    profile["flat_c_kwh"] = _f(profile.get("flat_c_kwh"))
    profile["export_limit_w"] = max(0.0, _f(profile.get("export_limit_w"), 0.0) or 0.0)
    profile["cheap_price"] = _f(profile.get("cheap_price"), 8.0)
    profile["trial_house"] = bool(profile.get("trial_house"))
    profile["price_entity"] = str(profile.get("price_entity") or "")
    profile["vpp_name"] = str(profile.get("vpp_name") or "")
    return profile


def tariff_kind(profile: dict[str, Any]) -> str:
    return PLANS[profile["plan"]]["kind"]


def import_periods(profile: dict[str, Any]) -> list[dict[str, Any]]:
    plan = PLANS[profile["plan"]]
    if profile["plan"] == "custom_time_of_use":
        return list(profile["periods"])
    if profile["plan"] == "custom_flat":
        price = profile.get("flat_c_kwh")
        return [_p("Any time", "00:00", "00:00", price, ROLE_FLAT)] if price is not None else []
    return [dict(p) for p in plan["periods"]]


def export_periods(profile: dict[str, Any]) -> list[dict[str, Any]]:
    if profile["export"] == "custom":
        return list(profile["export_periods"])
    return [dict(p) for p in EXPORTS[profile["export"]]["periods"]]


def _period_at(periods: list[dict[str, Any]], at: time) -> dict[str, Any] | None:
    for period in periods:
        if _in_window(period["start"], period["end"], at):
            return period
    return None


def period_at(profile: dict[str, Any], now: datetime | time) -> dict[str, Any]:
    """The import period in force now: its name, price (c/kWh, None when unknown) and role."""
    at = now.timetz().replace(tzinfo=None) if isinstance(now, datetime) else now
    kind = tariff_kind(profile)
    if kind == KIND_VARIABLE:
        return {"name": "Live price", "c_kwh": None, "role": ROLE_VARIABLE, "start": None, "end": None}
    period = _period_at(import_periods(profile), at)
    if period is None:
        role = ROLE_FLAT if kind == KIND_FLAT else ROLE_SHOULDER
        return {"name": "Unknown", "c_kwh": None, "role": role, "start": None, "end": None}
    return period


def export_price_at(profile: dict[str, Any], now: datetime | time) -> float | None:
    at = now.timetz().replace(tzinfo=None) if isinstance(now, datetime) else now
    period = _period_at(export_periods(profile), at)
    return period["c_kwh"] if period else (0.0 if profile["export"] == "none" else None)


def peak_window(profile: dict[str, Any]) -> tuple[str, str] | None:
    """The time-of-use peak as ('HH:MM', 'HH:MM'), or None on flat and variable plans."""
    if tariff_kind(profile) != KIND_TOU:
        return None
    peaks = [p for p in import_periods(profile) if p["role"] == ROLE_PEAK]
    if not peaks:
        return None
    return peaks[0]["start"], peaks[0]["end"]


def retailer_vpp(profile: dict[str, Any]) -> bool:
    return profile["vpp"] in RETAILER_VPPS


def vpp_label(profile: dict[str, Any]) -> str:
    if profile["vpp"] == VPP_OTHER and profile.get("vpp_name"):
        return profile["vpp_name"]
    return VPPS[profile["vpp"]]


def soak_grid_ok(profile: dict[str, Any], now: datetime | time) -> bool:
    """Solar soak may top a load up from the grid now: time of use, in the cheap daytime window."""
    return tariff_kind(profile) == KIND_TOU and period_at(profile, now)["role"] == ROLE_CHEAP


def recommend_persona(profile: dict[str, Any]) -> tuple[str, str]:
    """The persona the assistant recommends for these answers, and why, in one sentence."""
    kind = tariff_kind(profile)
    if profile.get("trial_house"):
        return PERSONA_GRID, "You're in the Overture trial, so your home helps test Conductor's grid signals."
    if kind == KIND_VARIABLE:
        return PERSONA_GRID, "Your price changes through the day, so following Conductor's cheap and dear signals saves money."
    if profile["vpp"] == VPP_CONDUCTOR:
        return PERSONA_GRID, "You've joined Conductor's program, so your home answers its grid signals."
    if retailer_vpp(profile):
        return PERSONA_SELF, (
            f"{vpp_label(profile)} already runs your battery for the grid, so Overture leaves the battery "
            "to it and uses your solar for everything else."
        )
    if kind == KIND_TOU:
        return PERSONA_SELF, (
            "On time of use, keeping extra load out of the 3pm to 9pm peak and onto midday power saves the most, "
            "and Overture does that on its own."
        )
    return PERSONA_SELF, "On a flat rate, using your own solar instead of exporting it is worth about 31 c for every kWh."


def gate_intents(
    profile: dict[str, Any] | None,
    intents: dict[str, str],
    now: datetime | time,
    *,
    incentive_c_kwh: float | None = None,
    spare_solar_w: float | None = None,
    min_spare_w: float = 1500.0,
) -> dict[str, str]:
    """
    Which of Conductor's asset directives this home should not follow, and why.

    `intents` maps an asset (ev, heat_pump, hvac, home_battery) to what the directive asks
    (normal, add, shed, grid_charge, hold). Returns {asset: reason} for the assets that
    should run their normal schedule instead. With no profile (the household hasn't answered
    yet) nothing is gated, so homes keep behaving as they did before personas.
    """
    if profile is None:
        return {}
    gated: dict[str, str] = {}
    persona = profile["persona"]
    kind = tariff_kind(profile)
    period = period_at(profile, now)

    for asset, intent in intents.items():
        if intent == INTENT_NORMAL:
            continue
        if asset == ASSET_HOME_BATTERY and retailer_vpp(profile):
            gated[asset] = f"Your battery is run by {vpp_label(profile)}, so Overture leaves it alone"
            continue
        if persona == PERSONA_SELF:
            gated[asset] = "Maximise Self-Consumption: Overture runs your home on its own, without Conductor's signals"
            continue
        if intent == INTENT_SHED or intent == INTENT_HOLD:
            continue  # less load never costs the household money
        if intent == INTENT_GRID_CHARGE:
            if kind != KIND_VARIABLE:
                gated[asset] = "Charging the battery from the grid only pays on a price that changes through the day"
            continue
        # INTENT_ADD: extra load
        if kind == KIND_VARIABLE:
            continue
        if kind == KIND_TOU:
            if period["role"] == ROLE_PEAK:
                gated[asset] = f"It's the {period['name'].lower()} on your plan, so no extra load from the grid"
            elif period["role"] not in (ROLE_CHEAP, ROLE_OVERNIGHT):
                gated[asset] = f"Grid power costs {period['c_kwh']:g} c now on your plan; extra load waits for the cheap window"
            continue
        # Flat: only when it's paid at least the import price, or spare solar covers it
        price = period.get("c_kwh")
        paid = incentive_c_kwh is not None and price is not None and incentive_c_kwh >= price
        solar = spare_solar_w is not None and spare_solar_w >= min_spare_w
        if not (paid or solar):
            gated[asset] = "On a flat rate extra load only runs when spare solar covers it or the payment beats the import price"
    return gated


def describe(profile: dict[str, Any], now: datetime | time | None = None) -> dict[str, Any]:
    """A readable summary for the assistant, the dashboard and the persona sensor."""
    out: dict[str, Any] = {
        "persona": profile["persona"],
        "persona_label": PERSONAS[profile["persona"]],
        "plan": profile["plan"],
        "plan_label": PLANS[profile["plan"]]["label"],
        "tariff_kind": tariff_kind(profile),
        "import_periods": import_periods(profile),
        "export": profile["export"],
        "export_label": EXPORTS[profile["export"]]["label"],
        "export_periods": export_periods(profile),
        "export_limit_w": profile["export_limit_w"],
        "vpp": profile["vpp"],
        "vpp_label": vpp_label(profile),
        "peak": peak_window(profile),
        "prices_as_of": profile.get("prices_as_of") or PRICES_AS_OF,
    }
    recommended, why = recommend_persona(profile)
    out["recommended_persona"] = recommended
    out["recommended_reason"] = why
    if now is not None:
        period = period_at(profile, now)
        out["period_now"] = period["name"]
        out["period_role"] = period["role"]
        out["import_c_kwh_now"] = period["c_kwh"]
        out["export_c_kwh_now"] = export_price_at(profile, now)
    return out


def presets() -> dict[str, Any]:
    """The choices the assistant offers, with labels (for the tool's help)."""
    return {
        "personas": PERSONAS,
        "plans": {k: v["label"] for k, v in PLANS.items()},
        "exports": {k: v["label"] for k, v in EXPORTS.items()},
        "vpps": VPPS,
        "prices_as_of": PRICES_AS_OF,
    }
