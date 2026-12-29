"""Wallboxen erkennen, um sie bei der Einrichtung als Grossverbraucher vorzuschlagen.

Reine Auswahllogik ohne Home-Assistant-Abhaengigkeit. Vorgeschlagen wird je
Wallbox genau ein Leistungssensor - der Gesamtwert, nie die Phasen. Ist das
nicht eindeutig, lieber nichts vorschlagen als doppelt abziehen.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

# Integrationen, deren Geraete Wallboxen sind
WALLBOX_PLATFORMS = frozenset({
    "goecharger_mqtt", "goecharger", "goecharger_api2", "go_e", "easee", "wallbox", "openwb", "openwbmqtt",
    "openwb2mqtt", "evcc", "evcc_intg", "keba", "ocpp", "zaptec", "tesla_wall_connector", "ohme", "alfen_wallbox",
    "heidelberg_energy_control", "myenergi", "warp", "wattpilot", "peblar", "v2c", "blue_current",
    "chargepoint", "evse_wifi", "webasto_next", "abl_emh1", "pod_point",
})

_PHASE = re.compile(r"(^|[^a-z0-9])(l[123]|phase[ _]?[abc123]|[abc123][ _]?phase|n)([^a-z0-9]|$)")
_NOT_LOAD = re.compile(r"average|durchschnitt|avg|limit|max|min|grid|netz|pv|solar|akku|batter|surplus|ueberschuss|überschuss|available|verfügbar")
_TOTAL = re.compile(r"total|gesamt|sum|charging[ _]?power|charge[ _]?power|ladeleistung")


def _text(entry: Mapping[str, Any]) -> str:
    return f"{entry.get('entity_id', '').split('.', 1)[-1]} {entry.get('name') or ''}".lower()


def wallbox_power_sensors(entries: Iterable[Mapping[str, Any]]) -> list[str]:
    """entries: je Sensor entity_id, name, platform, device_id, unit, state_class.

    Je Geraet der eine Sensor mit der Gesamtleistung; Geraete, bei denen das
    nicht eindeutig ist, bleiben aussen vor."""
    by_device: dict[str, list[Mapping[str, Any]]] = {}
    for entry in entries:
        if entry.get("platform") not in WALLBOX_PLATFORMS or str(entry.get("unit") or "").lower() not in ("w", "kw"):
            continue
        # Ohne Langzeitstatistik nuetzt der Sensor dem Verbrauchsprofil nichts
        if entry.get("state_class") != "measurement":
            continue
        text = _text(entry)
        if _PHASE.search(text) or _NOT_LOAD.search(text):
            continue
        by_device.setdefault(entry.get("device_id") or entry["entity_id"], []).append(entry)
    found = []
    for candidates in by_device.values():
        totals = [entry for entry in candidates if _TOTAL.search(_text(entry))]
        pick = totals if totals else candidates
        if len(pick) == 1:
            found.append(pick[0]["entity_id"])
    return sorted(found)
