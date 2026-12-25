"""Mindestgewinn der Autooptimierung: darunter bleiben Abschlag und Aufschlag."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .auto import Auto, signal
from .bsfai import currency_code
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    add_entities([MinGain(entry.runtime_data.auto, entry, currency_code(hass))])


class MinGain(NumberEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "min_gain"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:cash-check"
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0
    _attr_native_max_value = 1000
    _attr_native_step = 0.01

    def __init__(self, auto: Auto, entry: ConfigEntry, currency: str) -> None:
        self._auto = auto
        self._attr_unique_id = f"{entry.entry_id}_min_gain"
        self._attr_native_unit_of_measurement = currency
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, signal(self._auto.entry_id), self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return self._auto.min_gain

    async def async_set_native_value(self, value: float) -> None:
        self._auto.set_min_gain(value)
