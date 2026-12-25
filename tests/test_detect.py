"""Wallbox-Erkennung. Aufruf: python tests/test_detect.py"""

import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "detect_mod", Path(__file__).parents[1] / "custom_components" / "smartflow_preisampel" / "detect.py")
detect = importlib.util.module_from_spec(spec)
sys.modules["detect_mod"] = detect
spec.loader.exec_module(detect)


def s(entity_id, name, platform="goecharger_mqtt", device="goe", unit="W", state_class="measurement"):
    return {"entity_id": entity_id, "name": name, "platform": platform, "device_id": device,
            "unit": unit, "state_class": state_class}


GOE = [
    s("sensor.go_echarger_209294_nrg_8", "Leistung L1"),
    s("sensor.go_echarger_209294_nrg_9", "Leistung L2"),
    s("sensor.go_echarger_209294_nrg_10", "Leistung L3"),
    s("sensor.go_echarger_209294_nrg_11", "Leistung N"),
    s("sensor.go_echarger_209294_nrg_12", "Gesamtleistung"),
    s("sensor.go_echarger_209294_power_total", "Power Total", state_class=None),
    s("sensor.go_echarger_209294_tpa", "Total power average"),
    s("sensor.go_echarger_209294_spl3", "Three phase switch level"),
    s("sensor.go_echarger_209294_pgrid", "Power from grid"),
    s("sensor.go_echarger_209294_ppv", "Power from PV"),
    s("sensor.go_echarger_209294_pakku", "Power from battery"),
]


def test_goe_total_only():
    assert detect.wallbox_power_sensors(GOE) == ["sensor.go_echarger_209294_nrg_12"]


def test_single_power_sensor():
    assert detect.wallbox_power_sensors([s("sensor.easee_power", "Power", "easee", "e1", "kW")]) == ["sensor.easee_power"]


def test_ambiguous_stays_empty():
    two = [s("sensor.box_a", "Leistung A-Seite", "keba", "k"), s("sensor.box_b", "Leistung B-Seite", "keba", "k")]
    assert detect.wallbox_power_sensors(two) == []


def test_other_integrations_and_units_ignored():
    assert detect.wallbox_power_sensors([
        s("sensor.shelly_power", "Power", "shelly", "x"),
        s("sensor.easee_energy", "Energy total", "easee", "e1", "kWh"),
    ]) == []


def test_two_wallboxes():
    both = [s("sensor.one_total", "Total power", "wallbox", "a"), s("sensor.two_power", "Charging power", "zaptec", "b")]
    assert detect.wallbox_power_sensors(both) == ["sensor.one_total", "sensor.two_power"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
