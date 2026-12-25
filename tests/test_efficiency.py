"""Wirkungsgrad mit Akkuinhalt und Ladepreis der aktuellen Akkufuellung.

Aufruf: python tests/test_efficiency.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))

from custom_components.smartflow_preisampel import bsfai

COUNTERS = ("grid_to_battery", "pv_to_battery", "battery_to_home", "battery_to_grid")


def hass(values):
    states = {key: SimpleNamespace(state=str(value)) for key, value in values.items()}
    return SimpleNamespace(states=SimpleNamespace(get=states.get))


def efficiency(counters, battery):
    entities = {f"economics_total_{key}_kwh": key for key in COUNTERS}
    notes = []
    return bsfai._efficiency(hass(dict(zip(COUNTERS, counters))), entities, notes, battery), notes


def test_without_content_is_plain_ratio():
    assert abs(bsfai.roundtrip_efficiency(100.0, 85.0) - 0.85) < 1e-9


def test_full_battery_is_not_a_loss():
    # 100 kWh geladen, 10 kWh stecken noch drin: 0,9 je Richtung -> 81 %
    one_way = 0.9
    charged, stored = 100.0, 10.0
    discharged = (charged * one_way - stored) * one_way
    assert abs(bsfai.roundtrip_efficiency(charged, discharged, stored) - 0.81) < 1e-9
    assert discharged / charged < 0.73


def test_reads_content_from_battery():
    battery = {"capacity_kwh": 10.0, "soc": 90.0, "soc_min": 10.0}
    full, _ = efficiency((150.0, 10.0, 120.0, 0.0), battery)
    empty, _ = efficiency((150.0, 10.0, 120.0, 0.0), {**battery, "soc": 10.0})
    assert abs(empty - 0.75) < 1e-9
    assert 0.79 < full < 0.81


def test_unknown_content_falls_back_with_note():
    value, notes = efficiency((150.0, 10.0, 120.0, 0.0), None)
    assert abs(value - 0.75) < 1e-9
    assert any("Akkuinhalt unbekannt" in note for note in notes)


def test_too_little_data_and_implausible():
    assert efficiency((10.0, 0.0, 9.0, 0.0), None)[0] is None
    battery = {"capacity_kwh": 20.0, "soc": 100.0, "soc_min": 0.0}
    value, notes = efficiency((25.0, 0.0, 20.0, 0.0), battery)
    assert value is None and any("unplausibel" in note for note in notes)


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
