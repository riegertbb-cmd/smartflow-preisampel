"""Temperaturabhaengiger Verbrauch mit kuenstlichen Daten. Aufruf: python tests/test_thermal.py"""

import importlib.util
import random
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "thermal_mod", Path(__file__).parents[1] / "custom_components" / "smartflow_preisampel" / "thermal.py")
thermal = importlib.util.module_from_spec(spec)
sys.modules["thermal_mod"] = thermal
spec.loader.exec_module(thermal)


def device(t):
    """Waermepumpe heizt unter 15 Grad, Klimaanlage kuehlt ueber 24 Grad, 50 W Bereitschaft."""
    return 50 + 150 * max(0, 15 - t) + 200 * max(0, t - 24)


def year(lo=-8, hi=34, n=2000, seed=1):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        t = rng.uniform(lo, hi)
        out.append((t, device(t) * rng.uniform(0.85, 1.15)))
    return out


def test_learns_heating_and_cooling():
    m = thermal.learn(year())
    for t in (-5, 0, 5, 10, 28, 32):
        assert abs(m.predict(t) - device(t)) < 0.12 * device(t) + 40, (t, m.predict(t), device(t))
    assert m.predict(19) < 120   # zwischen Heiz- und Kuehlgrenze nur Bereitschaft


def test_winter_only():
    m = thermal.learn(year(lo=-5, hi=12, n=600))
    assert abs(m.predict(3) - device(3)) < 250
    # waermer als je gemessen: nicht ins Negative, nicht hoeher als am Rand
    assert 0 <= m.predict(25) <= m.predict(11)
    # kaelter als je gemessen: steigt weiter, aber begrenzt
    assert m.predict(-5) < m.predict(-15) <= thermal.EXTRAPOLATION_CAP * max(w for _, w in m.bins)


def test_too_little_data():
    assert thermal.learn(year(n=40)) is None
    assert thermal.learn([(10.0, 500.0)] * 200) is None   # nur eine Temperaturstufe


def test_unknown_temperature_uses_typical():
    m = thermal.learn(year())
    assert m.predict(None) == m.typical


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
