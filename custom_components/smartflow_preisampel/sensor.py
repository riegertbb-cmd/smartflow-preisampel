"""Ein Sensor: aktuelle Preisstufe, die ganze Leiter haengt als Attribut dran."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from homeassistant.util import dt as dt_util

from .auto import signal
from .const import CLASSES
from .coordinator import PreisampelCoordinator
from .entity import device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, add_entities: AddEntitiesCallback
) -> None:
    add_entities([PreisampelSensor(entry.runtime_data, entry), AutoSensor(entry.runtime_data, entry)])


class PreisampelSensor(CoordinatorEntity[PreisampelCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "preisstufe"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(CLASSES)
    _attr_icon = "mdi:traffic-light"
    # Die Leiter ist gross (192 Slots x 5 Reihen) und aendert sich laufend. Im
    # Recorder waere sie nutzlos und wuerde ab 16 KB ohnehin still verworfen.
    _unrecorded_attributes = frozenset({"ladder", "entities", "selftest", "bsfai_version", "bsfai_entry_id", "auto"})

    def __init__(self, coordinator: PreisampelCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_preisstufe"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data or {}
        result = data.get("ladder") or {}
        index = result.get("now_index")
        if index is None:
            return None
        return result["cls"][index]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        return {
            "ladder": data.get("ladder"),
            "entities": data.get("entities"),
            "selftest": data.get("selftest"),
            "bsfai_version": data.get("bsfai_version"),
            # Fuer die Karte: wartet beim Uebernehmen, bis BSFAI fertig neu geladen hat
            "bsfai_entry_id": data.get("bsfai_entry_id"),
            # Fuer die Karte: letzter Vorschlag der Autooptimierung
            "auto": self.coordinator.auto.summary(dt_util.now()),
        }


AUTO_STATES = ["waiting", "missing", "flat", "error", "suggesting", "collecting", "active"]


class AutoSensor(CoordinatorEntity[PreisampelCoordinator], SensorEntity):
    """Stand der Autooptimierung; Vorschlag, Profil und Protokoll als Attribute."""

    _attr_has_entity_name = True
    _attr_translation_key = "autooptimierung"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = AUTO_STATES
    _attr_icon = "mdi:auto-fix"
    _unrecorded_attributes = frozenset({"profile", "log", "suggestion", "thermal"})

    def __init__(self, coordinator: PreisampelCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_autooptimierung"
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(
            self.hass, signal(self.coordinator.auto.entry_id), self._refresh))

    @callback
    def _refresh(self) -> None:
        self.async_write_ha_state()

    @property
    def native_value(self) -> str:
        return self.coordinator.auto.state(dt_util.now())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.coordinator.auto.attributes(dt_util.now())
