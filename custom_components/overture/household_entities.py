"""The household's persona select and tariff sensor (added by select.py and sensor.py)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .tariff_plan import PERSONAS


class HouseholdEntity(Entity):
    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, manager: Any, key: str, entity_id: str) -> None:
        self.manager = manager
        self._attr_unique_id = f"{DOMAIN}_household_{key}"
        self.entity_id = entity_id

    @property
    def device_info(self) -> Any:
        return {"identifiers": {(DOMAIN, "overture_gateway")}, "name": "Overture Gateway"}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.manager.async_add_listener(self.async_write_ha_state))
        coordinator = self.hass.data.get(DOMAIN, {}).get("coordinator")
        if coordinator is not None:
            # The coordinator updates when the tariff moves into another period
            self.async_on_remove(coordinator.async_add_listener(self.async_write_ha_state))


class PersonaSelect(HouseholdEntity, SelectEntity):
    """Maximise Self-Consumption or Grid Optimisation / VPP Participant."""

    def __init__(self, manager: Any) -> None:
        super().__init__(manager, "persona", "select.overture_persona")
        self._attr_name = "Overture energy goal"
        self._attr_icon = "mdi:home-lightning-bolt"
        self._attr_options = list(PERSONAS.values())

    @property
    def current_option(self) -> str | None:
        profile = self.manager.profile
        return PERSONAS[profile["persona"]] if profile else None

    async def async_select_option(self, option: str) -> None:
        persona = next((k for k, v in PERSONAS.items() if v == option), None)
        if persona:
            await self.manager.async_set({"persona": persona})


class TariffSensor(HouseholdEntity, SensorEntity):
    """The tariff period in force now, with the profile and what Overture isn't following."""

    def __init__(self, manager: Any) -> None:
        super().__init__(manager, "tariff", "sensor.overture_tariff_period")
        self._attr_name = "Overture tariff period"
        self._attr_icon = "mdi:cash-clock"

    @property
    def native_value(self) -> str:
        info = self.manager.describe()
        return info.get("period_now", "Not set") if info.get("set") else "Not set"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.manager.describe()
        coordinator = self.hass.data.get(DOMAIN, {}).get("coordinator") if self.hass else None
        dispatch = getattr(getattr(coordinator, "data", None), "dispatch", None)
        keep = (
            "persona", "persona_label", "plan_label", "tariff_kind", "period_role", "import_c_kwh_now",
            "export_c_kwh_now", "peak", "vpp_label", "export_limit_w", "recommended_persona", "prices_as_of",
        )
        attrs = {k: info[k] for k in keep if k in info}
        attrs["not_following"] = dict(getattr(dispatch, "gated_assets", {}) or {})
        return attrs
