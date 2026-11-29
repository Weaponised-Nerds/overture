"""Solar soak's status sensor and on/off switch (added by sensor.py and switch.py)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import Entity

from .const import DOMAIN


class SolarSoakEntity(Entity):
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, engine: Any, key: str, entity_id: str) -> None:
        self.engine = engine
        self._attr_unique_id = f"{DOMAIN}_solar_soak_{key}"
        self.entity_id = entity_id

    @property
    def device_info(self) -> Any:
        return {"identifiers": {(DOMAIN, "overture_gateway")}, "name": "Overture Gateway"}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.engine.async_add_listener(self.async_write_ha_state))


class SolarSoakSensor(SolarSoakEntity, SensorEntity):
    """What solar soak is doing now, with the spare power and each load's reason."""

    def __init__(self, engine: Any) -> None:
        super().__init__(engine, "status", "sensor.overture_solar_soak")
        self._attr_name = "Overture solar soak"
        self._attr_icon = "mdi:solar-power-variant"

    @property
    def native_value(self) -> str:
        return self.engine.status[:255]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.engine.last)


class SolarSoakSwitch(SolarSoakEntity, SwitchEntity):
    """Turns solar soak on or off; off puts back everything it switched on."""

    def __init__(self, engine: Any) -> None:
        super().__init__(engine, "switch", "switch.overture_solar_soak")
        self._attr_name = "Overture solar soak"
        self._attr_icon = "mdi:solar-power-variant-outline"

    @property
    def is_on(self) -> bool:
        return self.engine.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.engine.async_set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.engine.async_set_enabled(False)
