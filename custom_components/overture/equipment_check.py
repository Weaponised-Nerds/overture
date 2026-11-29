"""
Which key energy equipment a home has in Home Assistant, and what to ask about the rest.

The Overture Assistant uses this to ask the homeowner about equipment the scan didn't find
(solar and batteries, an EV charger, air conditioning, a heat pump for hot water or the
pool), and the chat drawer uses it to offer the matching preset prompts. For each kind of
equipment it lists the common brands in Australian homes and how Home Assistant connects
to them: a built-in integration the assistant can start adding, a Marketplace download
the person installs, or a smart switch on the circuit when there is no integration.

Kept free of Home Assistant imports so the rules can be tested on their own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

try:
    from .setup_planner import EntityInfo
except ImportError:  # loaded on its own by the tests
    from custom_components.overture.setup_planner import EntityInfo

BUILT_IN = "built_in"  # ships with Home Assistant: overture_start_adding_integration can add it
MARKETPLACE = "marketplace"  # a community integration from Settings > Marketplace
SMART_SWITCH = "smart_switch"  # no integration: an electrician fits a smart switch on its circuit
COMING_SOON = "coming_soon"  # Overture's own integration for it isn't ready yet

SKIP_PLATFORMS = ("mobile_app", "forecast_solar", "solcast_solar", "sun", "met", "bom")
POWER_UNITS = ("W", "kW", "MW")
ENERGY_UNITS = ("Wh", "kWh", "MWh")

SOLAR_PLATFORMS = (
    "enphase_envoy", "fronius", "solaredge", "solaredge_modbus", "sma", "goodwe", "growatt_server",
    "solax", "sungrow", "huawei_solar", "sigen", "sigenergy", "solarman", "foxess", "alphaess",
    "apsystems", "victron", "foxess_modbus", "sigenergy_local_modbus",
)
BATTERY_PLATFORMS = ("powerwall", "tesla_fleet", "teslemetry", "sigen", "sigenergy", "alphaess")
EV_PLATFORMS = (
    "tesla_wall_connector", "wallbox", "easee", "ohme", "zaptec", "myenergi", "evnex", "ocpp",
    "fronius_wattpilot", "wattpilot", "go_echarger", "openevse", "peblar", "alfen_wallbox", "v2c",
)
EV_WORDS = ("ev_charger", "evse", "wallbox", "wall_connector", "wattpilot", "evnex", "zappi", "ocpp")
SOLAR_WORDS = ("solar", "_pv", "pv_", "photovoltaic")
BATTERY_WORDS = ("powerwall", "home_battery", "battery_power", "battery_charge_power", "storage_power")
HOT_WATER_WORDS = ("hot_water", "heat_pump", "heatpump", "hpwh", "water_heater")
POOL_WORDS = ("pool", "_spa", ".spa", "spa_")


@dataclass(frozen=True)
class Brand:
    name: str
    source: str
    integration: str | None = None  # the Home Assistant domain, once the integration is there
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"brand": self.name, "how": self.source}
        if self.integration:
            out["integration"] = self.integration
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    preset: str  # the preset prompt the drawer offers, and the person sends
    question: str  # what the assistant asks when the scan found none
    brands: tuple[Brand, ...]


CATEGORIES: tuple[Category, ...] = (
    Category(
        key="solar_battery",
        label="solar or a home battery",
        preset="Setup Solar / Battery",
        question="Do you have solar panels or a home battery? If so, what brand is the inverter, and the battery?",
        brands=(
            # The trial homes' brands come first
            Brand("Sigenergy", MARKETPLACE, "sigen", "Search 'Sigenergy ESS' in Settings > Marketplace; local, through the inverter's Modbus."),
            Brand("Fronius", BUILT_IN, "fronius", "Local; Solar API must be switched on in the inverter."),
            Brand("FoxESS", MARKETPLACE, "foxess_modbus", "Search 'FoxESS - Modbus' in Settings > Marketplace; local, needs the inverter's IP or a Modbus adaptor."),
            Brand("Huawei (including iStore solar and batteries)", MARKETPLACE, "huawei_solar", "Search 'Huawei Solar' in Settings > Marketplace; local, through the inverter's Wi-Fi dongle."),
            Brand("Growatt", BUILT_IN, "growatt_server", "Cloud; signs in with the Growatt app account."),
            Brand("GoodWe", BUILT_IN, "goodwe", "Local; the inverter's IP address."),
            Brand("Tesla Powerwall", BUILT_IN, "powerwall", "Local gateway; needs the gateway password from its sticker."),
            Brand("Tesla Powerwall (Tesla account)", BUILT_IN, "tesla_fleet", "Cloud; signs in with the Tesla account."),
            Brand("Enphase", BUILT_IN, "enphase_envoy", "Local, through the Envoy gateway on the home network."),
            Brand("SolarEdge", BUILT_IN, "solaredge", "Cloud; needs a site ID and API key from the monitoring portal."),
            Brand("SMA", BUILT_IN, "sma"),
            Brand("SolaX", BUILT_IN, "solax"),
            Brand("Sungrow", MARKETPLACE, note="Search 'Sungrow' in Settings > Marketplace (Modbus, local)."),
            Brand("Alpha ESS", MARKETPLACE, note="Search 'Alpha ESS' in Settings > Marketplace."),
        ),
    ),
    Category(
        key="ev_charger",
        label="an EV charger",
        preset="Setup EV charger",
        question="Do you have an electric car? If so, what brand is the charger it plugs into at home?",
        brands=(
            Brand(
                "Tesla car (Tesla Fleet)",
                BUILT_IN,
                "tesla_fleet",
                "Cloud; controls charging through the car. Needs a Tesla developer app and sign-in, which is fiddly: go one step at a time.",
            ),
            Brand(
                "EVCM (EV Charging Manager)",
                MARKETPLACE,
                "evcm",
                "Search 'EVCM' in Settings > Marketplace. Not a charger integration: it runs a charger that is already "
                "set up (needs its power, status, cable, enable switch, lock and current entities) on spare solar.",
            ),
            Brand("Tesla Wall Connector", BUILT_IN, "tesla_wall_connector", "Local; reads the charger, the car does the controlling."),
            Brand("Tesla car (Teslemetry)", BUILT_IN, "teslemetry", "Paid service that makes the Tesla sign-in simpler."),
            Brand("Wallbox", BUILT_IN, "wallbox", "Cloud; signs in with the Wallbox app account."),
            Brand("Easee", BUILT_IN, "easee"),
            Brand("Ohme", BUILT_IN, "ohme"),
            Brand("Zappi (myenergi)", MARKETPLACE, note="Search 'myenergi' in Settings > Marketplace."),
            Brand("Evnex", MARKETPLACE, note="Search 'Evnex' in Settings > Marketplace."),
            Brand("Zaptec", MARKETPLACE, note="Search 'Zaptec' in Settings > Marketplace."),
            Brand("Fronius Wattpilot", MARKETPLACE, note="Search 'Wattpilot' in Settings > Marketplace."),
            Brand("Any OCPP charger", MARKETPLACE, note="Search 'OCPP' in Settings > Marketplace, then point the charger's OCPP server setting at Home Assistant."),
        ),
    ),
    Category(
        key="air_conditioning",
        label="air conditioning",
        preset="Setup air conditioning",
        question="Do you have air conditioning that isn't showing here? What brand is it, or what controller is on the wall?",
        brands=(
            Brand("iZone", BUILT_IN, "izone", "Local; Home Assistant usually finds it by itself, so check the setup list first."),
            Brand(
                "AirTouch 4 or 5",
                MARKETPLACE,
                "airtouch",
                "Search 'Polyaire AirTouch' in Settings > Marketplace; local, the AirTouch wall tablet on the home "
                "network. Use it rather than Home Assistant's built-in AirTouch 4 and 5 integrations.",
            ),
            Brand(
                "AirTouch 2 or 3",
                COMING_SOON,
                "airtouch_legacy",
                "Overture's own AirTouch 2 & 3 integration is still being built. Tell the person it's coming and leave "
                "their aircon for now.",
            ),
            Brand("Advantage Air (MyAir, e-zone)", BUILT_IN, "advantage_air", "Local; the wall tablet's IP address."),
            Brand("Daikin", BUILT_IN, "daikin", "Local; the unit's Wi-Fi adaptor IP address."),
            Brand("Mitsubishi Electric", BUILT_IN, "melcloud", "Cloud; signs in with the MELCloud app account."),
            Brand("Fujitsu", BUILT_IN, "fujitsu_fglair", "Cloud; signs in with the FGLair app account."),
            Brand("LG", BUILT_IN, "lg_thinq", "Cloud; needs a personal access token from LG ThinQ."),
            Brand("Samsung", BUILT_IN, "smartthings", "Cloud; signs in with the SmartThings account."),
            Brand("Sensibo", BUILT_IN, "sensibo", "For any remote-controlled split system with a Sensibo on the wall."),
            Brand("ActronAir", MARKETPLACE, note="Search 'ActronAir' in Settings > Marketplace."),
            Brand("Panasonic", MARKETPLACE, note="Search 'Panasonic Comfort Cloud' in Settings > Marketplace."),
        ),
    ),
    Category(
        key="heat_pump",
        label="a heat pump for hot water or the pool",
        preset="Setup heat pump",
        question="Do you have a heat pump? Is it for hot water storage or for heating the pool?",
        brands=(
            Brand("Stiebel Eltron", BUILT_IN, "stiebel_eltron", "Needs the Stiebel Eltron ISG gateway."),
            Brand("Rheem (EcoNet)", BUILT_IN, "econet", "Only models with the EcoNet Wi-Fi module."),
            Brand("Smart Life / Tuya units (iStore, Madimack and many pool heat pumps)", BUILT_IN, "tuya", "Cloud; scans a QR code in the Smart Life app."),
            Brand("Tuya units, locally", MARKETPLACE, note="Search 'Local Tuya' in Settings > Marketplace."),
            Brand(
                "Any other heat pump (Sanden, Reclaim, Apricus, most pool heaters)",
                SMART_SWITCH,
                note="No integration: an electrician fits a smart switch or relay on its circuit, and Overture runs it through that.",
            ),
        ),
    ),
)
CATEGORY_KEYS = tuple(c.key for c in CATEGORIES)


@dataclass
class Found:
    """What the scan saw for one kind of equipment."""

    parts: dict[str, list[str]] = field(default_factory=dict)  # part -> names of the entities that show it

    @property
    def any(self) -> bool:
        return any(self.parts.values())


def _dc(info: EntityInfo) -> str | None:
    return info.attributes.get("device_class")


def _is_power_or_energy(info: EntityInfo) -> bool:
    return info.domain == "sensor" and (
        _dc(info) in ("power", "energy") or (info.unit or "") in POWER_UNITS + ENERGY_UNITS
    )


def _has(info: EntityInfo, words: Iterable[str]) -> bool:
    return any(w in info.text for w in words)


def _label(info: EntityInfo) -> str:
    return info.name or info.device_name or info.entity_id


def detect_equipment(entities: Iterable[EntityInfo], integrations: Iterable[str] = ()) -> dict[str, Found]:
    """
    Sort what Home Assistant has into the four kinds of equipment Overture drives.

    `integrations` are the domains of the integrations that are set up, so equipment
    counts as found even while its integration hasn't made any entities yet.
    """
    domains = set(integrations)
    found = {key: Found() for key in CATEGORY_KEYS}
    solar_battery, ev, ac, heat = (found[k] for k in CATEGORY_KEYS)
    for part, platforms in (("solar", SOLAR_PLATFORMS), ("battery", BATTERY_PLATFORMS)):
        for domain in sorted(domains & set(platforms)):
            solar_battery.parts.setdefault(part, []).append(f"{domain} integration")
    for domain in sorted(domains & set(EV_PLATFORMS)):
        ev.parts.setdefault("charger", []).append(f"{domain} integration")

    def add(target: Found, part: str, info: EntityInfo) -> None:
        names = target.parts.setdefault(part, [])
        if len(names) < 5 and _label(info) not in names:
            names.append(_label(info))

    for info in entities:
        if info.platform in SKIP_PLATFORMS or _has(info, ("forecast", "estimate")):
            continue
        pool = _has(info, POOL_WORDS)
        if _is_power_or_energy(info):
            if _has(info, SOLAR_WORDS) or info.platform in SOLAR_PLATFORMS:
                add(solar_battery, "solar", info)
            if _has(info, BATTERY_WORDS) or (info.platform in BATTERY_PLATFORMS and _has(info, ("battery",))):
                add(solar_battery, "battery", info)
        if info.domain == "sensor" and _has(info, ("powerwall",)):
            add(solar_battery, "battery", info)
        if info.domain in ("sensor", "number", "switch", "select", "binary_sensor") and (
            info.platform in EV_PLATFORMS or _has(info, EV_WORDS)
        ):
            add(ev, "charger", info)
        if info.domain == "climate":
            add(heat if pool else ac, "pool" if pool else "units", info)
        elif info.domain == "water_heater":
            add(heat, "pool" if pool else "hot_water", info)
        elif info.domain in ("switch", "sensor") and pool and _has(info, ("heat",)):
            add(heat, "pool", info)
        elif info.domain in ("switch", "sensor") and _has(info, HOT_WATER_WORDS):
            add(heat, "hot_water", info)
    return found


def equipment_summary(found: dict[str, Found]) -> list[dict[str, Any]]:
    """For the chat drawer: each kind of equipment, its preset prompt, and whether it was found."""
    return [
        {"key": c.key, "label": c.label, "preset": c.preset, "found": found[c.key].any} for c in CATEGORIES
    ]


def equipment_report(found: dict[str, Found]) -> dict[str, Any]:
    """For the assistant: what was found, what to ask about the rest, and the brands to offer."""
    report = []
    for c in CATEGORIES:
        f = found[c.key]
        entry: dict[str, Any] = {"key": c.key, "label": c.label, "found": f.any}
        if f.any:
            entry["seen"] = {part: names for part, names in f.parts.items() if names}
        if c.key == "solar_battery":
            entry["missing_parts"] = [p for p in ("solar", "battery") if not f.parts.get(p)]
        if c.key == "heat_pump":
            entry["missing_parts"] = [p for p in ("hot_water", "pool") if not f.parts.get(p)]
        if not f.any or entry.get("missing_parts"):
            entry["ask"] = c.question
        entry["brands"] = [b.as_dict() for b in c.brands]
        report.append(entry)
    return {"equipment": report}
