"""Bremsen der Autooptimierung: Mindestgewinn und groesster Schritt je Lauf."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .auto import Auto, signal
from .bsfai import currency_code
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    auto = entry.runtime_data.auto
    add_entities([
        AutoNumber(auto, entry, "min_gain", "mdi:cash-check", currency_code(hass), 1000, 0.01),
        AutoNumber(auto, entry, "max_step", "mdi:stairs", PERCENTAGE, 100, 1),
    ])


class AutoNumber(NumberEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0

    def __init__(self, auto: Auto, entry: ConfigEntry, key: str, icon: str, unit: str,
                 maximum: float, step: float) -> None:
        self._auto = auto
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit
        self._attr_native_max_value = maximum
        self._attr_native_step = step
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, signal(self._auto.entry_id), self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return getattr(self._auto, self._key)

    async def async_set_native_value(self, value: float) -> None:
        getattr(self._auto, f"set_{self._key}")(value)
