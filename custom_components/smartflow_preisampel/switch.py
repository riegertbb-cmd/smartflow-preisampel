"""Schalter der Autooptimierung: je Wert einer, dazu "Abwesend".

Alle sind anfangs aus. Aus heisst: die Preisampel schlaegt nur vor. An heisst:
sie uebernimmt den Wert selbst, sobald genug Tage beobachtet sind.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .auto import Auto, signal
from .const import AUTO_KEYS
from .entity import device_info

ICONS = {
    "auto_valley": "mdi:arrow-down-bold-circle-outline",
    "auto_peak": "mdi:arrow-up-bold-circle-outline",
    "auto_margin": "mdi:percent-circle-outline",
    "auto_base_load": "mdi:home-lightning-bolt-outline",
    "away": "mdi:bag-suitcase-outline",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    add_entities([AutoSwitch(entry.runtime_data.auto, entry, key) for key in AUTO_KEYS])


class AutoSwitch(SwitchEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, auto: Auto, entry: ConfigEntry, key: str) -> None:
        self._auto = auto
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_icon = ICONS[key]
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, signal(self._auto.entry_id), self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return bool(self._auto.flags.get(self._key))

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._auto.set_flag(self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._auto.set_flag(self._key, False)
