"""Autooptimierung mit einem nachgestellten Home Assistant.
Aufruf: python tests/test_auto.py"""

import asyncio
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))

from homeassistant.config_entries import ConfigEntryState  # noqa: E402

from custom_components.smartflow_preisampel import auto as auto_mod  # noqa: E402
from custom_components.smartflow_preisampel.const import MIN_DAYS  # noqa: E402

NOW = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)
IDS = {"valley_factor": "number.discount", "peak_factor": "number.markup",
       "profit_margin_pct": "number.margin", "forecast_base_load": "number.base_load"}


class FakeStore:
    def __init__(self, *args):
        self.saved = None

    async def async_load(self):
        return None

    def async_delay_save(self, func, delay):
        self.saved = func()


class FakeStates(dict):
    def set(self, entity_id, value, **attributes):
        self[entity_id] = SimpleNamespace(state=str(value), attributes=attributes)


class FakeHass:
    def __init__(self):
        self.states = FakeStates()
        self.calls = []
        self.services = SimpleNamespace(async_call=self._call)
        self.config_entries = SimpleNamespace(
            async_get_entry=lambda entry_id: SimpleNamespace(state=ConfigEntryState.LOADED))
        self.tasks = []

    async def _call(self, domain, service, data, blocking=False):
        self.calls.append((data["entity_id"], data["value"]))
        old = self.states[data["entity_id"]]
        self.states.set(data["entity_id"], data["value"], **old.attributes)

    async def async_add_executor_job(self, func, *args):
        return func(*args)

    def async_create_task(self, coro, name=None):
        self.tasks.append(coro)


def make(prices=None, efficiency=0.857, mode="automatic", margin=15.0):
    hass = FakeHass()
    hass.states.set(IDS["valley_factor"], 15, min=0, max=50, step=1)
    hass.states.set(IDS["peak_factor"], 35, min=0, max=100, step=1)
    hass.states.set(IDS["profit_margin_pct"], margin, min=0, max=100, step=1)
    hass.states.set(IDS["forecast_base_load"], 390, min=0, max=5000, step=10)
    notes = []
    async def refresh():
        return None
    coordinator = SimpleNamespace(note=lambda level, message: notes.append(message), async_request_refresh=refresh)
    a = auto_mod.Auto(hass, "entry", coordinator)
    if prices is None:
        # zwei Tage mit Nachttal und Abendspitze
        prices = [0.30 + 0.12 * math.sin((i % 96) / 96 * 2 * math.pi - 2.2) for i in range(192)]
    data = {
        "bsfai_entry_id": "bsfai",
        "entities": dict(IDS),
        "ladder": {
            "n": len(prices), "start": NOW.replace(hour=0).isoformat(), "p": prices, "now_index": 56,
            "very_cheap": 0.0, "very_expensive": 0.0, "expensive_threshold": 0.35,
            "avg_charge_price": 0.40, "cost_charge_price": 0.243, "feed_in": 0.0,
            "efficiency": efficiency, "ai_mode": mode, "load_w": None,
            "battery": {"capacity_kwh": 13.92, "soc": 40.0, "soc_min": 10.0, "soc_max": 85.0,
                        "max_charge_w": 2400.0, "max_discharge_w": 2400.0, "base_load_w": 390.0},
        },
    }
    return hass, a, data, notes


async def cycle(hass, a, data, now=NOW):
    a.on_update(data, {}, now)
    while hass.tasks:
        await hass.tasks.pop(0)


async def setup(**kwargs):
    hass, a, data, notes = make(**kwargs)
    await a.async_load()
    return hass, a, data, notes


async def test_suggestion_only_while_switches_off():
    hass, a, data, _ = await setup()
    await cycle(hass, a, data)
    assert a.status == "ok" and a.suggestion["margin"] == 17 and a.suggestion["margin_floor"] == 17
    assert a.state(NOW) == "suggesting" and hass.calls == []


async def test_runs_once_per_new_prices():
    hass, a, data, _ = await setup()
    await cycle(hass, a, data)
    a.on_update(data, {}, NOW + timedelta(minutes=15))
    assert hass.tasks == []  # dieselbe Vorschau: kein neuer Lauf
    a.on_update(data, {"house_load": "sensor.house"}, NOW + timedelta(minutes=15))
    assert len(hass.tasks) == 1  # nur das Verbrauchsprofil auffrischen
    await hass.tasks.pop()
    assert a._data["run_at"] == NOW.isoformat()
    data["ladder"]["start"] = (NOW.replace(hour=0) + timedelta(days=1)).isoformat()
    a.on_update(data, {}, NOW + timedelta(days=1))
    assert len(hass.tasks) == 1
    hass.tasks.pop().close()


async def test_flat_price_does_nothing():
    hass, a, data, _ = await setup(prices=[0.30] * 192)
    a.flags.update(auto_valley=True, auto_peak=True, auto_margin=True)
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    assert a.status == "flat" and hass.calls == []


async def test_collects_before_applying():
    hass, a, data, _ = await setup()
    a.flags.update(auto_margin=True)
    await cycle(hass, a, data)
    assert a.state(NOW) == "collecting" and hass.calls == []


async def test_applies_after_enough_days():
    hass, a, data, _ = await setup()
    a.flags.update(auto_valley=True, auto_peak=True, auto_margin=True)
    a.min_gain = 0.0
    a.max_step = 0.0  # ohne Begrenzung
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    written = dict(hass.calls)
    assert written[IDS["profit_margin_pct"]] == 17
    for entity_id, value in hass.calls:
        if entity_id == IDS["valley_factor"]:
            assert 5 <= value <= 40
        if entity_id == IDS["peak_factor"]:
            assert 10 <= value <= 80
    assert a.state(NOW) == "active"
    assert a.log[0]["value"] == "margin" and a.log[0]["old"] == 15 and a.log[0]["new"] == 17
    # Eigene Aenderungen sind keine Handaenderungen
    a.on_update(data, {}, NOW + timedelta(minutes=15))
    assert not a.paused("discount", NOW + timedelta(minutes=15)) and a._data["margin_user"] == 15


async def test_step_limit_per_run():
    hass, a, data, _ = await setup()
    a.flags.update(auto_valley=True, auto_peak=True)
    a.min_gain = 0.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    written = dict(hass.calls)
    for key, start in (("valley_factor", 15), ("peak_factor", 35)):
        target = a.suggestion["discount" if key == "valley_factor" else "markup"]
        if IDS[key] in written:
            assert abs(written[IDS[key]] - start) <= 5
            assert abs(written[IDS[key]] - start) == min(5, abs(target - start))
    assert hass.calls and any(abs(a.suggestion[k] - s) > 5 for k, s in (("discount", 15), ("markup", 35)))


async def test_min_gain_blocks_small_improvements():
    hass, a, data, _ = await setup()
    a.flags.update(auto_valley=True, auto_peak=True)
    a.min_gain = 1000.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    assert hass.calls == []


async def test_only_one_switch_keeps_the_other_fixed():
    hass, a, data, _ = await setup()
    a.flags.update(auto_valley=True)
    a.min_gain = 0.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    assert a.suggestion["markup"] == 35
    assert all(entity_id != IDS["peak_factor"] for entity_id, _ in hass.calls)


async def test_manual_change_pauses():
    hass, a, data, _ = await setup()
    a.flags.update(auto_valley=True, auto_peak=True)
    a.min_gain = 0.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    a.on_update(data, {}, NOW)
    hass.tasks.pop().close()
    a._running = False
    hass.states.set(IDS["valley_factor"], 22, min=0, max=50, step=1)
    later = NOW + timedelta(minutes=15)
    a.on_update(data, {}, later)
    assert a.paused("discount", later) and not a.paused("markup", later)
    assert a.log[-1]["reason"] == "manual_pause"
    assert not a.may_apply("discount", later) and a.may_apply("markup", later)
    assert not a.paused("discount", later + timedelta(days=8))


async def test_margin_never_below_users_value():
    hass, a, data, _ = await setup(margin=25.0)
    a.flags.update(auto_margin=True)
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    assert a.suggestion["margin"] == 25 and hass.calls == []


async def test_margin_follows_efficiency_down_to_users_value():
    hass, a, data, _ = await setup()
    a.flags.update(auto_margin=True)
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)                       # 15 -> 17
    data["ladder"]["efficiency"] = 0.90              # Verlustausgleich jetzt 12 %
    data["ladder"]["start"] = (NOW.replace(hour=0) + timedelta(days=1)).isoformat()
    await cycle(hass, a, data, NOW + timedelta(days=1))
    assert hass.calls[-1] == (IDS["profit_margin_pct"], 15)  # zurueck, aber nicht unter 15


async def test_economic_mode_leaves_margin():
    hass, a, data, _ = await setup(mode="economic")
    a.flags.update(auto_margin=True)
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    assert a.suggestion["margin_floor"] is None and hass.calls == []


async def test_base_load_in_small_steps():
    hass, a, data, _ = await setup()
    a.flags.update(auto_base_load=True)
    a.profile = auto_mod.load_profile.Profile(normal=[[620.0] * 24, [620.0] * 24], days=20)
    await cycle(hass, a, data)
    assert a.suggestion["base_load"] == 620
    # Das erste Mal gilt der Wert des Tagesprofils sofort
    assert hass.calls == [(IDS["forecast_base_load"], 620)]
    assert a.why("base_load", NOW) == "same"


async def test_base_load_follows_the_day_and_learns_slowly():
    hass, a, data, _ = await setup()
    a.flags.update(auto_base_load=True)
    data["ladder"]["expensive_threshold"] = 9.0
    workday, weekend = [700.0] * 24, [1100.0] * 24
    a.profile = auto_mod.load_profile.Profile(normal=[workday, weekend], days=20)
    await cycle(hass, a, data)
    first = a.suggestion["base_day"]
    kind = first["profile"]
    assert hass.calls[-1][1] == (1100 if kind >= 5 else 700)
    # Am selben Tag kein zweites Schreiben, auch wenn sich das Profil bewegt
    a.profile = auto_mod.load_profile.Profile(normal=[[900.0] * 24, [1400.0] * 24], days=20)
    count = len(hass.calls)
    a._pending.add("base_load")
    await cycle(hass, a, data, NOW + timedelta(minutes=15))
    assert len(hass.calls) == count
    # Der Tag der Grundlast wechselt um 3 Uhr, ohne neue Preise; die Bremse gilt je Tagesprofil
    a.profile = auto_mod.load_profile.Profile(normal=[[700.0] * 24, [1100.0] * 24], days=20)
    for offset in range(1, 8):
        await cycle(hass, a, data, NOW.replace(hour=4) + timedelta(days=offset))
        day = a.suggestion["base_day"]
        assert hass.calls[-1][1] == (1100 if day["profile"] >= 5 else 700), (offset, hass.calls[-1])
    a.profile = auto_mod.load_profile.Profile(normal=[[900.0] * 24, [1400.0] * 24], days=20)
    await cycle(hass, a, data, NOW.replace(hour=4) + timedelta(days=8))
    day = a.suggestion["base_day"]
    assert hass.calls[-1][1] == (1210 if day["profile"] >= 5 else 770), hass.calls[-1]


async def test_base_load_waits_while_expensive():
    hass, a, data, _ = await setup()
    a.flags.update(auto_base_load=True)
    a.profile = auto_mod.load_profile.Profile(normal=[[700.0] * 24, [1100.0] * 24], days=20)
    await cycle(hass, a, data)
    count = len(hass.calls)
    data["ladder"]["expensive_threshold"] = 0.01
    await cycle(hass, a, data, NOW.replace(hour=4) + timedelta(days=1))
    assert len(hass.calls) == count
    data["ladder"]["expensive_threshold"] = 9.0
    await cycle(hass, a, data, NOW.replace(hour=4) + timedelta(days=1, minutes=15))
    assert len(hass.calls) == count + 1


async def test_absent_after_24_hours():
    hass, a, data, _ = await setup()
    hass.states.set("person.a", "not_home")
    hass.states.set("person.b", "not_home")
    config = {"presence": ["person.a", "person.b"]}
    a.on_update(data, config, NOW)
    hass.tasks.pop().close()
    assert not a.absent(NOW + timedelta(hours=23))
    assert a.absent(NOW + timedelta(hours=25))
    hass.states.set("person.b", "home")
    a.on_update(data, config, NOW + timedelta(hours=26))
    assert not a.absent(NOW + timedelta(hours=26))
    a.set_flag("away", True)
    assert a.absent(NOW)


async def test_holiday_dates():
    days = auto_mod.holiday_dates(None, None, [2026])
    assert days == {auto_mod.date(2026, 12, 24), auto_mod.date(2026, 12, 31)}
    try:
        import holidays  # noqa: F401
    except ImportError:
        return
    bw = auto_mod.holiday_dates("DE", "BW", [2026, 2027])
    assert auto_mod.date(2027, 1, 6) in bw and auto_mod.date(2026, 12, 25) in bw and auto_mod.date(2026, 12, 24) in bw
    assert auto_mod.date(2027, 1, 6) not in auto_mod.holiday_dates("DE", "NW", [2027])


def fake_recorder(rows):
    """Recorder-Statistik nachstellen: rows = {entity_id: [{start, mean}]}."""
    import types
    recorder = types.ModuleType("homeassistant.components.recorder")

    class Instance:
        async def async_add_executor_job(self, func, *args):
            return func(*args)

    recorder.get_instance = lambda hass: Instance()
    stats = types.ModuleType("homeassistant.components.recorder.statistics")
    stats.statistics_during_period = lambda hass, start, end, ids, period, units, types_: {
        entity_id: rows[entity_id] for entity_id in ids if entity_id in rows}
    sys.modules["homeassistant.components.recorder"] = recorder
    sys.modules["homeassistant.components.recorder.statistics"] = stats


def heat_pump_history(days):
    """Haus 400 W, dazu eine Waermepumpe: 100 W je Grad unter 15 Grad."""
    first = NOW - timedelta(days=days)
    house, pump, temp = [], [], []
    for hour in range(days * 24):
        stamp = (first + timedelta(hours=hour)).timestamp()
        outside = 4 + 8 * math.sin(hour / 24 * 2 * math.pi) + 6 * math.sin(hour / 240 * 2 * math.pi)
        watts = 100 * max(0, 15 - outside)
        house.append({"start": stamp, "mean": 400 + watts})
        pump.append({"start": stamp, "mean": watts})
        temp.append({"start": stamp, "mean": outside})
    return {"sensor.house": house, "sensor.pump": pump, "sensor.outside": temp}


SLOTS = [(NOW + timedelta(minutes=15 * i), 0.0) for i in range(8)]


async def test_without_device_nothing_changes():
    fake_recorder(heat_pump_history(30))
    hass, a, data, _ = await setup()
    await a._refresh_profile({"house_load": ["sensor.house"]}, NOW)
    plain = a.loads(SLOTS, NOW)
    assert a.thermal is None and plain[0] > 900      # die Waermepumpe steckt im Profil
    # Angabe der Aussentemperatur allein aendert nichts
    hass2, b, _, _ = await setup()
    await b._refresh_profile({"house_load": ["sensor.house"], "outdoor_temperature": "sensor.outside"}, NOW)
    assert b.thermal is None and b.loads(SLOTS, NOW) == plain


async def test_heat_pump_follows_forecast():
    fake_recorder(heat_pump_history(30))
    hass, a, data, _ = await setup()
    config = {"house_load": ["sensor.house"], "thermal_power": ["sensor.pump"],
              "outdoor_temperature": "sensor.outside", "weather": "weather.home"}

    async def call(domain, service, payload, blocking=False, return_response=False):
        assert (domain, service) == ("weather", "get_forecasts")
        return {"weather.home": {"forecast": [
            {"datetime": (NOW + timedelta(hours=offset)).isoformat(), "temperature": -3.0 if offset > 1 else 9.0}
            for offset in range(1, 4)]}}  # wie echte Wetterdienste: beginnt mit der naechsten Stunde
    hass.services.async_call = call
    await a._refresh_profile(config, NOW)
    assert a.thermal is not None
    loads = a.loads(SLOTS, NOW)
    assert abs(loads[0] - (400 + 600)) < 80          # 9 Grad -> 600 W
    assert abs(loads[4] - (400 + 600)) < 80
    late = a.loads([(NOW + timedelta(hours=2), 0.0), (NOW + timedelta(hours=30), 0.0)], NOW)
    assert abs(late[0] - (400 + 1800)) < 150 and late[1] == late[0]   # -3 Grad -> 1800 W, danach letzter Wert
    assert a.profile.load(NOW) is not None and abs(a.profile.load(NOW) - 400) < 1


async def test_heat_pump_with_too_little_data_stays_in_profile():
    fake_recorder(heat_pump_history(2))
    hass, a, data, _ = await setup()
    await a._refresh_profile({"house_load": ["sensor.house"], "thermal_power": ["sensor.pump"],
                              "outdoor_temperature": "sensor.outside"}, NOW)
    assert a.thermal is None


async def test_switching_on_runs_at_once_for_that_value_only():
    hass, a, data, _ = await setup()
    a.min_gain = 0.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    a.flags.update(auto_peak=True)
    await cycle(hass, a, data)                       # planmaessiger Lauf: Aufschlag macht seinen Schritt
    first = [call for call in hass.calls if call[0] == IDS["peak_factor"]]
    assert len(first) == 1
    planned = (a._data["horizon"], a._data["run_at"])
    hass.calls.clear()
    later = NOW + timedelta(minutes=15)
    a.set_flag("auto_valley", True)
    await cycle(hass, a, data, later)                # Sofortlauf
    assert hass.calls and all(entity_id == IDS["valley_factor"] for entity_id, _ in hass.calls)
    assert (a._data["horizon"], a._data["run_at"]) == planned   # der planmaessige Lauf verschiebt sich nicht
    # Aus- und Einschalten bringt keinen zweiten Schritt beim selben Preisstand
    hass.calls.clear()
    a.set_flag("auto_valley", False)
    a.set_flag("auto_valley", True)
    await cycle(hass, a, data, later + timedelta(minutes=15))
    assert hass.calls == []


async def test_second_switch_during_a_run_is_not_lost():
    hass, a, data, _ = await setup()
    a.min_gain = 0.0
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    await cycle(hass, a, data)
    a.set_flag("auto_valley", True)
    a.on_update(data, {}, NOW)                       # Lauf fuer den Abschlag beginnt
    a.set_flag("auto_margin", True)                  # waehrenddessen der zweite Schalter
    a.on_update(data, {}, NOW)                       # laeuft noch: nichts verschlucken
    assert a._pending == {"margin"}
    while hass.tasks:
        await hass.tasks.pop(0)
    await cycle(hass, a, data)
    assert any(entity_id == IDS["profit_margin_pct"] for entity_id, _ in hass.calls)


async def test_why_names_the_reason():
    hass, a, data, _ = await setup()
    await cycle(hass, a, data)
    assert a.why("discount", NOW) == "off"
    a.flags.update(auto_valley=True, auto_base_load=True)
    assert a.why("discount", NOW) == "collecting" and a.ready(NOW)["discount"] > NOW.date().isoformat()
    a._data["days"] = [f"d{i}" for i in range(MIN_DAYS)]
    a.min_gain = 1000.0
    assert a.why("discount", NOW) == "no_gain"
    a.min_gain = 0.0
    assert a.why("discount", NOW) in ("active", "same")
    assert a.why("base_load", NOW) == "collecting"


async def test_adopting_the_suggestion_is_not_a_manual_change():
    hass, a, data, _ = await setup()
    await cycle(hass, a, data)
    s = a.suggestion
    assert s["discount"] != 15 and s["margin"] > 15
    hass.states.set(IDS["valley_factor"], s["discount"], min=0, max=50, step=1)
    hass.states.set(IDS["profit_margin_pct"], s["margin"], min=0, max=100, step=1)
    later = NOW + timedelta(minutes=15)
    a.on_update(data, {}, later)
    assert not a.paused("discount", later)
    assert a._data["margin_user"] == 15
    assert [e["reason"] for e in a.log[-2:]] == ["adopted", "adopted"]


async def main():
    async def no_sleep(_seconds):
        return None
    auto_mod.Store = FakeStore
    auto_mod.async_dispatcher_send = lambda *args: None
    auto_mod.asyncio = SimpleNamespace(sleep=no_sleep)
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            await test()
            print("ok", name)


if __name__ == "__main__":
    asyncio.run(main())
