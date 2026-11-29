"""
Is anyone home? Pre-cooling and pre-heating only switch on an A/C in an empty home.

Going by Home Assistant's person entities (companion app or router presence). A home
with no tracked people counts as unknown, which is treated as occupied: Overture never
switches on an A/C, or lowers its setpoint, while someone might be there and comfortable.
"""

from __future__ import annotations

from typing import Any


def home_is_empty(hass: Any) -> bool:
    people = [hass.states.get(e) for e in hass.states.async_entity_ids("person")]
    people = [p for p in people if p is not None and p.state not in ("unknown", "unavailable")]
    return bool(people) and all(p.state != "home" for p in people)
