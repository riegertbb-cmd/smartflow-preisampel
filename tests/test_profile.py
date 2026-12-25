"""Verbrauchsprofil. Aufruf: python tests/test_profile.py"""

import importlib.util
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "profile_mod", Path(__file__).parents[1] / "custom_components" / "smartflow_preisampel" / "profile.py")
profile = importlib.util.module_from_spec(spec)
sys.modules["profile_mod"] = profile
spec.loader.exec_module(profile)

START = datetime(2026, 12, 1)  # Dienstag


def samples(days, value):
    return [(START + timedelta(days=d, hours=h), value(START + timedelta(days=d, hours=h)))
            for d in range(days) for h in range(24)]


def test_median_per_hour_and_daytype():
    data = samples(28, lambda t: (900 if t.weekday() >= 5 else 400) + (300 if 18 <= t.hour < 22 else 0))
    data.append((START + timedelta(hours=19), 9000.0))  # ein Ausreisser kippt den Median nicht
    p = profile.build(data)
    assert p.days == 28
    assert p.load(datetime(2026, 12, 29, 19)) == 700  # Dienstagabend
    assert p.load(datetime(2026, 12, 26, 10)) == 900  # Samstag
    assert p.base_load() == 400


def test_too_little_data():
    p = profile.build(samples(2, lambda t: 400))
    assert p.load(datetime(2026, 12, 2, 10)) is None
    assert p.base_load() is None


def test_weekend_falls_back_to_workday():
    data = [s for s in samples(5, lambda t: 500) if s[0].weekday() < 5]
    p = profile.build(data)
    assert p.load(datetime(2026, 12, 5, 10)) == 500


def test_absent_days_are_separate():
    away = {date(2026, 12, 10) + timedelta(days=d) for d in range(5)}
    data = samples(28, lambda t: 150 if t.date() in away else (250 if t.hour < 6 else 600))
    p = profile.build(data, away)
    assert p.days == 23 and p.absent_days == 5
    assert p.load(datetime(2026, 12, 29, 12)) == 600
    assert p.load(datetime(2026, 12, 29, 12), absent=True) == 150
    assert p.base_load(absent=True) == 150


def test_absent_without_history_uses_night():
    p = profile.build(samples(14, lambda t: 220 if t.hour < 6 else 600))
    assert p.load(datetime(2026, 12, 29, 12), absent=True) == 220
    assert p.base_load(absent=True) == 220


def test_weekday_profile_grows_with_data():
    # freitags ab 13 Uhr mehr Verbrauch (kurzer Arbeitstag)
    def value(t):
        return 900 if t.weekday() == 4 and t.hour >= 13 else 400
    two = profile.build(samples(14, value))          # 2 Freitage: ein Drittel Wochentag
    assert round(two.load(datetime(2026, 12, 18, 15))) == round(900 / 3 + 400 * 2 / 3)
    six = profile.build(samples(42, value))          # 6 Freitage: ganz Wochentag
    assert six.load(datetime(2026, 12, 18, 15)) == 900
    assert six.load(datetime(2026, 12, 17, 15)) == 400


def test_holidays_count_as_sundays():
    xmas = {date(2026, 12, 24), date(2026, 12, 25)}  # Donnerstag, Freitag
    def value(t):
        return 1000 if t.weekday() == 6 or t.date() in xmas else 400
    p = profile.build(samples(42, value), holidays=xmas)
    assert p.load(datetime(2026, 12, 17, 12)) == 400                 # Donnerstage bleiben sauber
    assert p.load(datetime(2027, 1, 1, 12), holiday=True) == 1000    # Neujahr wie Sonntag
    assert p.load(datetime(2027, 1, 1, 12)) == 400
    assert p.weekday_days[6][12] == 8                                # 6 Sonntage + 2 Feiertage


def test_car_without_wallbox_meter():
    # Auto meldet 6,6 kW, 12 % Verlust -> 7,5 kW aus dem Netz
    assert round(profile.house_watts(8100, 6600, 12)) == 600
    # Die Hausmessung zeigt die Ladung nicht: das Auto laedt woanders
    assert profile.house_watts(700, 6600, 12) == 700
    # Kein Laden
    assert profile.house_watts(700, 0, 12) == 700 and profile.house_watts(700, 30, 12) == 700


def test_small_steps_within_limits():
    assert profile.step_towards(390, 620) == 430   # hoechstens 10 %
    assert profile.step_towards(390, 400) == 400
    assert profile.step_towards(60, 10) == 50      # untere Grenze
    assert profile.step_towards(100, 104) == 100   # auf 10 W gerundet


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
