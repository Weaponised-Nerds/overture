"""
Installs the bundled Overture automation blueprints into a Home Assistant config dir.

HACS only ships `custom_components/overture`, so the blueprints travel inside it and
are copied to `<config>/blueprints/automation/overture/` on setup. The commissioning
agent uses the same function before Home Assistant first boots.
"""

from __future__ import annotations

from pathlib import Path

BLUEPRINT_NAMESPACE = "overture"
BUNDLED_BLUEPRINT_DIR = Path(__file__).parent / "blueprints" / "automation"

BLUEPRINT_HVAC_SETPOINT_OFFSET = "overture_hvac_setpoint_offset.yaml"
BLUEPRINT_EV_CHARGE_RATE = "overture_ev_charge_rate.yaml"
BLUEPRINT_HEAT_PUMP_TARGET = "overture_heat_pump_target.yaml"
BLUEPRINT_HOME_BATTERY_RESERVE = "overture_home_battery_reserve.yaml"
# Daily rhythms (rhythms.py): they run with or without Conductor
BLUEPRINT_HEAT_SHIELD = "overture_heat_shield.yaml"
BLUEPRINT_MORNING_OPEN_UP = "overture_morning_open_up.yaml"
BLUEPRINT_PEAK_QUIET = "overture_peak_quiet.yaml"
# Solar soak (solar_soak.py): flexible loads on spare solar, with or without Conductor
BLUEPRINT_SOLAR_SOAK = "overture_solar_soak.yaml"
# Trials: Conductor runs one week and rests the next
BLUEPRINT_TRIAL_WEEKLY_OPT_OUT = "overture_trial_weekly_opt_out.yaml"


def blueprint_path(filename: str) -> str:
    """The `use_blueprint.path` an automation uses to reference a bundled blueprint."""
    return f"{BLUEPRINT_NAMESPACE}/{filename}"


def install_blueprints(config_dir: Path | str) -> list[Path]:
    """
    Copy bundled blueprints into the config dir, replacing outdated copies.
    Returns the files written. To customise a blueprint, copy it under another name.
    """
    target_dir = Path(config_dir) / "blueprints" / "automation" / BLUEPRINT_NAMESPACE
    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for source in sorted(BUNDLED_BLUEPRINT_DIR.glob("*.yaml")):
        target = target_dir / source.name
        content = source.read_text(encoding="utf-8")
        if not target.exists() or target.read_text(encoding="utf-8") != content:
            target.write_text(content, encoding="utf-8")
            written.append(target)
    return written
