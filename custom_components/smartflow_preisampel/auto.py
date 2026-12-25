"""Autooptimierung: Vorschlaege rechnen und - wenn eingeschaltet - uebernehmen.

Ausgeloest wird sie durch neue Preise (die Vorschau reicht weiter als beim
letzten Lauf), nicht nach der Uhr: bei einem festen Preis passiert nichts, bei
einem dynamischen Tarif einmal am Tag. Je Wert gibt es einen Schalter; ohne
Schalter bleibt es beim Vorschlag. Uebernommen wird erst, wenn genug Tage
beobachtet sind, nur innerhalb fester Grenzen, und alles steht im Protokoll.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import optimizer, profile as load_profile, thermal
from .const import (
    AUTO_KEYS,
    AUTO_LIMITS,
    CONF_CAR_CHARGE,
    CONF_CAR_LOSS,
    CONF_HOLIDAY_COUNTRY,
    CONF_HOLIDAY_SUBDIV,
    CONF_HOUSE_LOAD,
    CONF_LOAD_EXCLUDE,
    CONF_OUTDOOR_TEMP,
    CONF_PRESENCE,
    CONF_THERMAL,
    CONF_WEATHER,
    DEFAULT_CAR_LOSS,
    DEFAULT_MAX_STEP,
    DEFAULT_MIN_GAIN,
    DOMAIN,
    EXTRA_HOLIDAYS,
    MIN_DAYS,
    PAUSE_DAYS,
    PROFILE_DAYS,
)

_LOGGER = logging.getLogger(__name__)

# Regler in BSFAI: Schluessel hier -> Schluessel in coordinator.data["entities"]
NUMBERS = {
    "discount": "valley_factor",
    "markup": "peak_factor",
    "margin": "profit_margin_pct",
    "base_load": "forecast_base_load",
}
# Schalter -> Wert, den er freigibt
# Der Tag der Grundlast wechselt nachts - nicht um Mitternacht, wenn Preise und Zaehler wechseln
BASE_DAY_STARTS_AT = 3
# Ohne Sonnenstand gelten diese Stunden als Tag
DEFAULT_DAY_HOURS = tuple(range(8, 17))

SWITCH_FOR = {"discount": "auto_valley", "markup": "auto_peak", "margin": "auto_margin", "base_load": "auto_base_load"}
PRESENT_STATES = ("home", "on")
AWAY_AFTER = timedelta(hours=24)
PROFILE_REFRESH = timedelta(hours=6)
# Mit Waermepumpe/Klimaanlage oefter, damit die Temperaturvorhersage frisch bleibt
THERMAL_REFRESH = timedelta(hours=1)
LOG_LENGTH = 50
SIGNAL = f"{DOMAIN}_auto"


def as_list(value: Any) -> list[str]:
    """Ein Feld, das frueher ein einzelner Sensor war und jetzt mehrere haelt."""
    if not value:
        return []
    return [value] if isinstance(value, str) else list(value)


def holiday_dates(country: str | None, subdivision: str | None, years: list[int]) -> set[date]:
    """Feiertage der Jahre; Heiligabend und Silvester zaehlen dazu. Ohne Land
    oder ohne das Paket `holidays` nur diese beiden."""
    days = {date(year, month, day) for year in years for month, day in EXTRA_HOLIDAYS}
    if country:
        import holidays  # noqa: PLC0415 - gross, nur hier gebraucht

        days |= set(holidays.country_holidays(country, subdiv=subdivision or None, years=years).keys())
    return days


def signal(entry_id: str) -> str:
    return f"{SIGNAL}_{entry_id}"


class Auto:
    def __init__(self, hass: HomeAssistant, entry_id: str, coordinator: Any) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.coordinator = coordinator
        self.flags: dict[str, bool] = {key: False for key in AUTO_KEYS}
        self.min_gain = DEFAULT_MIN_GAIN
        self.max_step = DEFAULT_MAX_STEP
        self.profile = load_profile.Profile()
        self.suggestion: dict[str, Any] | None = None
        self.status = "waiting"
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry_id}.auto")
        self._data: dict[str, Any] = {}
        self._profile_at: datetime | None = None
        self._holidays: set[date] = set()
        self._base_tried: str | None = None
        # Gelerntes Temperaturverhalten von Waermepumpe/Klimaanlage und die Vorhersage dazu
        self.thermal: thermal.Model | None = None
        self._forecast: dict[datetime, float] = {}
        self._outdoor: str | None = None
        self._running = False
        # Gerade eingeschaltete Werte: bekommen sofort einen eigenen Lauf
        self._pending: set[str] = set()
        # Stand des letzten Abrufs (Leiter, Entities)
        self.data: dict[str, Any] = {}

    # ---------- gespeicherter Zustand ----------
    async def async_load(self) -> None:
        self._data = await self._store.async_load() or {}
        for key, default in (("days", []), ("log", []), ("absent_days", []), ("last_seen", {}),
                             ("last_written", {}), ("pause_until", {})):
            self._data.setdefault(key, default)
        self.suggestion = self._data.get("suggestion")
        self.status = self._data.get("status", self.status)
        self.flags.update({key: bool(value) for key, value in (self._data.get("flags") or {}).items() if key in self.flags})
        self.min_gain = float(self._data.get("min_gain", DEFAULT_MIN_GAIN))
        self.max_step = float(self._data.get("max_step", DEFAULT_MAX_STEP))

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._data, 5)

    @property
    def log(self) -> list[dict[str, Any]]:
        return self._data.get("log", [])

    @property
    def days(self) -> int:
        """Tage, an denen ein Vorschlag gerechnet wurde."""
        return len(self._data.get("days", []))

    def _note(self, now: datetime, key: str, old: Any, new: Any, reason: str, gain: float | None = None) -> None:
        entry = {"time": now.isoformat(timespec="seconds"), "value": key, "old": old, "new": new, "reason": reason}
        if gain is not None:
            entry["gain"] = round(gain, 3)
        self._data["log"] = [*self.log, entry][-LOG_LENGTH:]
        self.coordinator.note(logging.INFO, f"Autooptimierung: {key} {old} -> {new} ({reason})")
        self._save()

    def set_flag(self, key: str, value: bool) -> None:
        changed = self.flags.get(key) != value
        self.flags[key] = value
        self._data["flags"] = dict(self.flags)
        self._save()
        async_dispatcher_send(self.hass, signal(self.entry_id))
        # Einschalten wirkt sofort: ein Lauf nur fuer diesen Wert. "Abwesend"
        # wechselt das Profil, also die Grundlast - in beide Richtungen.
        wanted = [name for name, flag in SWITCH_FOR.items() if flag == key and value]
        if key == "away" and changed:
            wanted = ["base_load"]
        if wanted:
            self._pending.update(wanted)
            self.hass.async_create_task(self.coordinator.async_request_refresh(), f"{DOMAIN} autooptimierung sofort")

    def set_min_gain(self, value: float) -> None:
        self.min_gain = value
        self._data["min_gain"] = value
        self._save()
        async_dispatcher_send(self.hass, signal(self.entry_id))

    def set_max_step(self, value: float) -> None:
        self.max_step = value
        self._data["max_step"] = value
        self._save()
        async_dispatcher_send(self.hass, signal(self.entry_id))

    def _limited(self, key: str, current: float, target: float) -> float:
        """Abschlag und Aufschlag je Lauf nur ein Stueck in Richtung Vorschlag,
        auf die Schrittweite des Reglers gerundet."""
        if key not in ("discount", "markup") or self.max_step <= 0 or abs(target - current) <= self.max_step:
            return target
        step = (self._range(key) or (0, 0, 1))[2] or 1
        moved = current + (self.max_step if target > current else -self.max_step)
        return optimizer._round3(round(moved / step) * step)

    # ---------- Anwesenheit ----------
    def _track_presence(self, config: dict[str, Any], now: datetime) -> None:
        entities = config.get(CONF_PRESENCE) or []
        states = [self.hass.states.get(entity_id) for entity_id in entities]
        # Unbekannt zaehlt als anwesend - lieber das normale Profil als ein falsches "leeres Haus"
        everyone_away = bool(states) and all(
            state is not None and state.state not in (*PRESENT_STATES, "unknown", "unavailable") for state in states)
        if not everyone_away:
            self._data.pop("away_since", None)
        elif "away_since" not in self._data:
            self._data["away_since"] = now.isoformat()
            self._save()
        if self.absent(now):
            today = dt_util.as_local(now).date().isoformat()
            if today not in self._data["absent_days"]:
                self._data["absent_days"] = [*self._data["absent_days"], today][-90:]
                self._save()

    def absent(self, now: datetime) -> bool:
        if self.flags.get("away"):
            return True
        since = dt_util.parse_datetime(self._data.get("away_since") or "")
        return since is not None and now - since >= AWAY_AFTER

    # ---------- Grundlast je Tag ----------
    def _base_date(self, now: datetime) -> date:
        """Der Tag, fuer den die Grundlast gilt; er beginnt um 3 Uhr."""
        return (dt_util.as_local(now) - timedelta(hours=BASE_DAY_STARTS_AT)).date()

    def _day_hours(self, day: date) -> list[int]:
        """Stunden mit Tageslicht: BSFAI zieht die Grundlast nur von der
        PV-Vorhersage ab, nachts spielt sie keine Rolle."""
        try:
            from homeassistant.helpers.sun import get_astral_event_date  # noqa: PLC0415
            rise = dt_util.as_local(get_astral_event_date(self.hass, "sunrise", day))
            down = dt_util.as_local(get_astral_event_date(self.hass, "sunset", day))
            hours = list(range(rise.hour, down.hour + 1))
        except Exception:  # noqa: BLE001
            hours = []
        return hours if len(hours) >= 4 else list(DEFAULT_DAY_HOURS)

    def _base_day(self, now: datetime) -> dict[str, Any]:
        day = self._base_date(now)
        holiday = day in self._holidays
        absent = self.absent(now)
        hours = self._day_hours(day)
        index = load_profile.day_index(day, holiday)
        return {"date": day.isoformat(), "weekday": day.weekday(), "profile": index, "holiday": holiday,
                "absent": absent, "from": hours[0], "to": hours[-1] + 1,
                "kind": "absent" if absent else str(index)}

    def _base_step(self, s: dict[str, Any]) -> float | None:
        """Zielwert der Grundlast fuer BSFAI. Der Wechsel zwischen den Tagen
        (Werktag, Wochenende, Feiertag) gilt sofort; gebremst wird nur, wie
        schnell sich der Wert EINES Tagesprofils aendern darf."""
        target = s.get("base_load")
        if target is None:
            return None
        kind = (s.get("base_day") or {}).get("kind")
        before = self._data.get("base_kind", {}).get(kind)
        return load_profile.step_towards(target if before is None else before, target)

    def _base_due(self, now: datetime) -> bool:
        """Ist ein neuer Tag der Grundlast angebrochen? Einmal je Tag, und
        nicht waehrend einer teuren Phase: das Schreiben laedt BSFAI neu."""
        day = self._base_date(now).isoformat()
        if self._base_tried == day or ((self.suggestion or {}).get("base_day") or {}).get("date") == day:
            return False
        ladder = self.data.get("ladder") or {}
        prices, index, limit = ladder.get("p") or [], ladder.get("now_index"), ladder.get("expensive_threshold")
        if self.may_apply("base_load", now) and limit and index is not None and 0 <= index < len(prices) and prices[index] >= limit:
            return False
        self._base_tried = day
        return True

    # ---------- Verbrauchsprofil ----------
    def loads(self, slots: list[tuple[datetime, float]], now: datetime) -> list[float | None] | None:
        """Erwarteter Hausverbrauch je Slot - None, solange es kein Profil gibt."""
        absent = self.absent(now)
        local = [dt_util.as_local(start) for start, _ in slots]
        values = [self.profile.load(when, absent, when.date() in self._holidays) for when in local]
        if all(value is None for value in values):
            return None
        if self.thermal is not None:
            # Das Profil enthaelt die Geraete nicht - sie kommen je nach Temperatur dazu
            values = [None if value is None else value + self.thermal.predict(self._temperature(when))
                      for value, when in zip(values, local)]
        return [None if value is None else round(value, 1) for value in values]

    def _temperature(self, when: datetime) -> float | None:
        """Vorhergesagte Aussentemperatur der Stunde, ohne Vorhersage die aktuelle Messung."""
        hour = dt_util.as_utc(when).replace(minute=0, second=0, microsecond=0)
        if hour in self._forecast:
            return self._forecast[hour]
        if self._forecast:
            # Jenseits der Vorhersage ihr letzter Wert, davor (laufende Stunde) ihr erster
            earlier = [stamp for stamp in self._forecast if stamp <= hour]
            return self._forecast[max(earlier) if earlier else min(self._forecast)]
        state = self.hass.states.get(self._outdoor) if self._outdoor else None
        try:
            return float(state.state) if state else None
        except ValueError:
            return None

    async def _refresh_forecast(self, config: dict[str, Any]) -> None:
        weather = config.get(CONF_WEATHER)
        if not weather:
            self._forecast = {}
            return
        try:
            response = await self.hass.services.async_call(
                "weather", "get_forecasts", {"entity_id": weather, "type": "hourly"},
                blocking=True, return_response=True)
            forecast = {}
            for item in ((response or {}).get(weather) or {}).get("forecast") or []:
                stamp = dt_util.parse_datetime(str(item.get("datetime") or ""))
                if stamp is not None and item.get("temperature") is not None:
                    forecast[dt_util.as_utc(stamp).replace(minute=0, second=0, microsecond=0)] = float(item["temperature"])
            self._forecast = forecast
        except Exception as err:  # noqa: BLE001
            self.coordinator.note(logging.WARNING, f"Temperaturvorhersage nicht lesbar ({type(err).__name__}: {err})")

    async def _refresh_profile(self, config: dict[str, Any], now: datetime) -> None:
        devices = as_list(config.get(CONF_THERMAL))
        outdoor = config.get(CONF_OUTDOOR_TEMP)
        self._outdoor = outdoor
        interval = THERMAL_REFRESH if devices and outdoor else PROFILE_REFRESH
        if self._profile_at is not None and now - self._profile_at < interval:
            return
        add = as_list(config.get(CONF_HOUSE_LOAD))
        if not add:
            return
        self._profile_at = now
        minus = as_list(config.get(CONF_LOAD_EXCLUDE))
        cars = as_list(config.get(CONF_CAR_CHARGE))
        loss = float(config.get(CONF_CAR_LOSS) or DEFAULT_CAR_LOSS)
        years = [now.year - 1, now.year, now.year + 1]
        try:
            self._holidays = await self.hass.async_add_executor_job(
                holiday_dates, config.get(CONF_HOLIDAY_COUNTRY), config.get(CONF_HOLIDAY_SUBDIV), years)
        except Exception as err:  # noqa: BLE001
            self._holidays = holiday_dates(None, None, years)
            self.coordinator.note(logging.WARNING, f"Feiertage nicht bestimmbar ({type(err).__name__}: {err})")
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period

            start = dt_util.as_utc(dt_util.start_of_local_day(now) - timedelta(days=PROFILE_DAYS))
            rows = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, start, None,
                {*add, *minus, *cars, *devices, *([outdoor] if devices and outdoor else [])}, "hour", None, {"mean"})
        except Exception as err:  # noqa: BLE001
            self.coordinator.note(logging.WARNING, f"Verbrauchsprofil: Statistik nicht lesbar ({type(err).__name__}: {err})")
            return

        def series(entity_id: str) -> dict[float, float]:
            state = self.hass.states.get(entity_id)
            unit = str(state.attributes.get("unit_of_measurement") or "") if state else ""
            factor = 1000.0 if unit.lower() == "kw" else 1.0
            return {row["start"]: row["mean"] * factor for row in rows.get(entity_id, []) if row.get("mean") is not None}

        plus = [series(entity_id) for entity_id in add]
        less = [series(entity_id) for entity_id in minus]
        # Der erste Sensor ist die Hauptmessung (meist der Netzzaehler): ohne
        # ihn zaehlt die Stunde nicht. Fehlt ein anderer - etwa ein Akku, den es
        # damals noch nicht gab -, zaehlt er als 0.
        charging = [series(entity_id) for entity_id in cars]
        # Waermepumpe/Klimaanlage: gegen die Aussentemperatur lernen. Nur wenn
        # das gelingt, kommen sie aus dem Profil heraus und je nach Vorhersage
        # wieder dazu - sonst bleibt das Profil, wie es ohne diese Angabe waere.
        heating = [series(entity_id) for entity_id in devices] if devices and outdoor else []
        self.thermal = None
        if heating:
            temperatures = {row["start"]: row["mean"] for row in rows.get(outdoor, []) if row.get("mean") is not None}
            self.thermal = thermal.learn(
                (temperatures[stamp], sum(other.get(stamp, 0.0) for other in heating))
                for stamp in plus[0] if stamp in temperatures and any(stamp in other for other in heating))
            await self._refresh_forecast(config)
        learned = heating if self.thermal is not None else []
        samples = [
            (dt_util.as_local(dt_util.utc_from_timestamp(stamp)),
             load_profile.house_watts(
                 sum(other.get(stamp, 0.0) for other in plus) - sum(other.get(stamp, 0.0) for other in less),
                 sum(other.get(stamp, 0.0) for other in charging), loss)
             - sum(other.get(stamp, 0.0) for other in learned))
            for stamp in plus[0]
        ]
        away = [date.fromisoformat(day) for day in self._data["absent_days"]]
        self.profile = load_profile.build(samples, away, self._holidays)

    # ---------- Auswertung bei jedem Abruf ----------
    @callback
    def on_update(self, data: dict[str, Any], config: dict[str, Any], now: datetime) -> None:
        """Vom Coordinator nach jeder Berechnung: Anwesenheit, Handaenderungen,
        und ein neuer Lauf, wenn die Preisvorschau weiter reicht als zuletzt."""
        self.data = data
        result = data["ladder"]
        self._track_presence(config, now)
        self._track_manual(now)
        if self._running or not result.get("n"):
            return
        end = dt_util.parse_datetime(result["start"]) + timedelta(minutes=15 * result["n"])
        last_end = dt_util.parse_datetime(self._data.get("horizon") or "")
        last_run = dt_util.parse_datetime(self._data.get("run_at") or "")
        new_prices = last_end is None or end - last_end >= timedelta(hours=12)
        stale = last_run is None or now - last_run >= timedelta(hours=24)
        optimize = new_prices or (stale and end > now)
        only: set[str] | None = None
        if not optimize and self._base_due(now):
            self._pending.add("base_load")
        if self._pending and not optimize:
            # Sofortlauf nach dem Einschalten; ein planmaessiger Lauf erledigt die Werte ohnehin mit
            only = set(self._pending)
        self._pending.clear()
        # Das Profil auch ohne neuen Lauf frisch halten - die Karte rechnet damit
        interval = THERMAL_REFRESH if config.get(CONF_THERMAL) and config.get(CONF_OUTDOOR_TEMP) else PROFILE_REFRESH
        profile_due = bool(as_list(config.get(CONF_HOUSE_LOAD))) and (
            self._profile_at is None or now - self._profile_at >= interval)
        if optimize or profile_due or only:
            self._running = True
            self.hass.async_create_task(self._run(config, end, now, optimize, only), f"{DOMAIN} autooptimierung")

    def _current(self, key: str) -> float | None:
        entity_id = self.data.get("entities", {}).get(NUMBERS[key])
        state = self.hass.states.get(entity_id) if entity_id else None
        try:
            return float(state.state) if state else None
        except ValueError:
            return None

    def _track_manual(self, now: datetime) -> None:
        """Hat jemand einen Regler von Hand veraendert? Dann pausiert die
        Automatik fuer diesen Wert; bei der Marge gilt der neue Wert als
        Untergrenze des Nutzers."""
        for key in NUMBERS:
            current = self._current(key)
            if current is None:
                continue
            seen = self._data["last_seen"].get(key)
            written = self._data["last_written"].get(key)
            if key == "margin" and "margin_user" not in self._data:
                self._data["margin_user"] = current
            if seen is not None and abs(current - seen) > 1e-6 and (written is None or abs(current - written) > 1e-6):
                suggested = (self.suggestion or {}).get(key)
                if suggested is not None and abs(current - suggested) < 0.051:
                    # Genau den Vorschlag uebernommen (Karte: "In Simulation uebernehmen"):
                    # kein abweichender Eingriff, also keine Pause und keine neue Untergrenze
                    self._note(now, key, seen, current, "adopted")
                elif key == "margin":
                    self._data["margin_user"] = current
                    self._note(now, key, seen, current, "manual_minimum")
                else:
                    self._data["pause_until"][key] = (now + timedelta(days=PAUSE_DAYS)).isoformat()
                    self._note(now, key, seen, current, "manual_pause")
            if seen is None or abs(current - seen) > 1e-6:
                self._data["last_seen"][key] = current
                self._save()

    def paused(self, key: str, now: datetime) -> bool:
        until = dt_util.parse_datetime(self._data["pause_until"].get(key) or "")
        return until is not None and now < until

    def may_apply(self, key: str, now: datetime) -> bool:
        if not self.flags.get(SWITCH_FOR[key]) or self.paused(key, now):
            return False
        return (self.profile.days if key == "base_load" else self.days) >= MIN_DAYS

    def _range(self, key: str) -> tuple[float, float, float] | None:
        entity_id = self.data.get("entities", {}).get(NUMBERS[key])
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        try:
            return (float(state.attributes["min"]), float(state.attributes["max"]), float(state.attributes.get("step") or 1))
        except (KeyError, TypeError, ValueError):
            return None

    # ---------- ein Lauf ----------
    async def _run(self, config: dict[str, Any], end: datetime, now: datetime, optimize: bool = True,
                   only: set[str] | None = None) -> None:
        """`only`: Sofortlauf nach dem Einschalten eines Schalters - rechnet den
        Vorschlag neu und uebernimmt nur diese Werte. Er verschiebt den
        planmaessigen Lauf nicht (Horizont und Laufzeit bleiben stehen)."""
        try:
            await self._refresh_profile(config, now)
            if optimize:
                await self._suggest(end, now)
                await self._apply(now, end)
            elif only:
                planned = (self._data.get("horizon"), self._data.get("run_at"))
                await self._suggest(end, now)
                if planned[0] is not None:
                    self._data["horizon"], self._data["run_at"] = planned
                await self._apply(now, end, only)
        except Exception as err:  # noqa: BLE001
            self.status = "error"
            self.coordinator.note(logging.ERROR, f"Autooptimierung: {type(err).__name__}: {err}")
        finally:
            self._running = False
            self._data["status"] = self.status
            self._save()
            async_dispatcher_send(self.hass, signal(self.entry_id))
            if self._pending:
                # Waehrend des Laufs wurde ein weiterer Schalter eingeschaltet
                self.hass.async_create_task(self.coordinator.async_request_refresh(), f"{DOMAIN} autooptimierung sofort")

    async def _suggest(self, end: datetime, now: datetime) -> None:
        ladder = self.data.get("ladder") or {}
        battery = ladder.get("battery") or {}
        current = {key: self._current(key) for key in NUMBERS}
        absent = self.absent(now)
        base_day = self._base_day(now)
        day_hours = range(base_day["from"], base_day["to"])
        base_target = self.profile.day_load(base_day["profile"], day_hours, absent)
        if base_target is not None and self.thermal is not None:
            # Die Grundlast in BSFAI ist ein einziger Wert: die Geraete mit dem
            # Mittel der Tagstunden dazurechnen
            start = dt_util.start_of_local_day(self._base_date(now))
            hours = [start + timedelta(hours=hour) for hour in day_hours]
            base_target += sum(self.thermal.predict(self._temperature(hour)) for hour in hours) / len(hours)
        suggestion: dict[str, Any] = {
            "time": now.isoformat(timespec="seconds"), "until": dt_util.as_local(end).isoformat(timespec="minutes"),
            "absent": absent, "base_load": None if base_target is None else round(base_target),
            "base_day": base_day,
        }
        self._data["horizon"] = end.isoformat()
        self._data["run_at"] = now.isoformat()
        cost = ladder.get("cost_charge_price")
        index = ladder.get("now_index")
        ranges = {key: self._range(key) for key in ("discount", "markup", "margin")}
        missing = (cost is None or index is None or any(battery.get(key) is None for key in optimizer.Battery.__dataclass_fields__)
                   or any(current[key] is None or ranges[key] is None for key in ranges))
        if missing:
            self.status = "missing"
            self.suggestion = self._data["suggestion"] = suggestion
            return
        prices = ladder["p"]
        # Das Profil kann in diesem Lauf erst entstanden sein - nicht den Stand der Leiter nehmen
        first = dt_util.parse_datetime(ladder["start"])
        load_w = self.loads([(first + timedelta(minutes=15 * i), 0.0) for i in range(len(prices))], now)
        rest = prices[max(0, index):]
        if max(rest) - min(rest) < 0.001:
            # Fester Preis: nichts zu optimieren
            self.status = "flat"
            self.suggestion = self._data["suggestion"] = suggestion
            return

        efficiency = ladder.get("efficiency")
        mode = ladder.get("ai_mode")
        floor = optimizer.margin_floor(efficiency, mode, *ranges["margin"])
        margin = current["margin"]
        if floor is not None:
            # Nie unter den Wert, den der Nutzer selbst gesetzt hat
            margin = max(floor, self._data.get("margin_user", margin))
        market = optimizer.Market(
            # Mit der vorgeschlagenen Marge rechnen, wenn sie auch uebernommen wird
            prices=prices, now_index=index, margin_pct=margin if self.may_apply("margin", now) else current["margin"],
            very_cheap=ladder.get("very_cheap") or 0.0, very_expensive=ladder.get("very_expensive") or 0.0,
            expensive_threshold=ladder.get("expensive_threshold") or 0.0,
            avg_charge_price=ladder.get("avg_charge_price"), feed_in=ladder.get("feed_in"),
            efficiency=efficiency, cost_out=cost / (efficiency or 1), mode=mode, load_w=load_w)
        pack = optimizer.Battery(**{key: battery[key] for key in optimizer.Battery.__dataclass_fields__})

        def values(key: str) -> list[float]:
            # Ein Wert ohne Schalter bleibt fest, sobald der andere automatisch laeuft
            other = "markup" if key == "discount" else "discount"
            if self.flags.get(SWITCH_FOR[other]) and not self.flags.get(SWITCH_FOR[key]):
                return [current[key]]
            low, high, step = ranges[key]
            limit_low, limit_high = AUTO_LIMITS[key]
            return [value for value in optimizer.steps(low, high, step) if limit_low <= value <= limit_high] or [current[key]]

        result = await self.hass.async_add_executor_job(
            optimizer.optimize, market, pack, (current["discount"], current["markup"]), values("discount"), values("markup"))
        suggestion.update({
            "discount": result.discount, "markup": result.markup, "margin": margin,
            "gain": round(result.save - result.before, 3), "save": round(result.save, 3),
            "margin_floor": floor, "efficiency": efficiency, "mode": mode,
        })
        self.status = "ok"
        self.suggestion = self._data["suggestion"] = suggestion
        today = dt_util.as_local(now).date().isoformat()
        if today not in self._data["days"]:
            self._data["days"] = [*self._data["days"], today][-60:]

    async def _apply(self, now: datetime, end: datetime, only: set[str] | None = None) -> None:
        """Vorschlag uebernehmen. Je Wert und Preisstand hoechstens ein Schritt
        aus einem Sofortlauf - sonst liesse sich die Schrittgrenze durch Aus-
        und Einschalten aushebeln."""
        s = self.suggestion or {}
        stepped = self._data.setdefault("stepped", {})
        stamp = end.isoformat()
        if self.status != "ok":
            targets: dict[str, float] = {}
        else:
            targets = {"margin": s["margin"]}
            # Abschlag und Aufschlag nur, wenn es spuerbar mehr bringt
            if s["gain"] >= self.min_gain:
                targets.update({"discount": s["discount"], "markup": s["markup"]})
        base = self._base_step(s)
        base_day = s.get("base_day") or {}
        # Grundlast: hoechstens einmal je Tag und Tagesprofil, auch im planmaessigen Lauf
        base_stamp = f"{base_day.get('date')}|{base_day.get('kind')}"
        if base is not None and self._data.get("base_done") != base_stamp:
            targets["base_load"] = base
        for key, target in targets.items():
            current = self._current(key)
            if current is None or not self.may_apply(key, now):
                continue
            if only is not None and (key not in only or (key != "base_load" and stepped.get(key) == stamp)):
                continue
            target = self._limited(key, current, target)
            done = abs(current - target) < 1e-6
            if not done and await self._write(key, target):
                done = True
                stepped[key] = stamp
                reason = "absent_profile" if key == "base_load" and s.get("absent") else "auto"
                self._note(now, key, current, target, reason, s.get("gain") if key in ("discount", "markup") else None)
            if done and key == "base_load":
                self._data.setdefault("base_kind", {})[base_day.get("kind")] = target
                self._data["base_done"] = base_stamp

    async def _write(self, key: str, value: float) -> bool:
        """Einen Regler in BSFAI setzen. BSFAI laedt danach neu - abwarten,
        bevor der naechste Wert kommt."""
        data = self.data
        entity_id = data.get("entities", {}).get(NUMBERS[key])
        if not entity_id:
            return False
        self._data["last_written"][key] = value
        await self.hass.services.async_call("number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True)
        for _ in range(45):
            await asyncio.sleep(2)
            entry = self.hass.config_entries.async_get_entry(data.get("bsfai_entry_id") or "")
            current = self._current(key)
            if entry is not None and entry.state is ConfigEntryState.LOADED and current is not None and abs(current - value) < 1e-6:
                self._data["last_seen"][key] = value
                return True
        self.coordinator.note(logging.WARNING, f"Autooptimierung: {key} = {value} wurde von BSFAI nicht bestaetigt")
        return False

    # ---------- fuer die Sensoren ----------
    def state(self, now: datetime) -> str:
        if self.status in ("missing", "flat", "error", "waiting"):
            return self.status
        active = [key for key in NUMBERS if self.flags.get(SWITCH_FOR[key])]
        if not active:
            return "suggesting"
        return "active" if any(self.may_apply(key, now) for key in active) else "collecting"

    def why(self, key: str, now: datetime) -> str:
        """Warum ein Wert gerade (nicht) automatisch geaendert wird - fuer die Karte."""
        if not self.flags.get(SWITCH_FOR[key]):
            return "off"
        if self.paused(key, now):
            return "paused"
        if (self.profile.days if key == "base_load" else self.days) < MIN_DAYS:
            return "collecting"
        s = self.suggestion or {}
        if key == "base_load":
            target = s.get("base_load")
            if target is None:
                return "no_profile"
        else:
            if self.status != "ok":
                return self.status
            if key != "margin" and s.get("gain", 0.0) < self.min_gain:
                return "no_gain"
            target = s.get(key)
        current = self._current(key)
        if current is None or target is None:
            return "missing"
        if key == "base_load":
            day = s.get("base_day") or {}
            if self._data.get("base_done") == f"{day.get('date')}|{day.get('kind')}":
                return "same"
            target = self._base_step(s)
        return "same" if abs(current - target) < 1e-6 else "active"

    def ready(self, now: datetime) -> dict[str, str]:
        """Ab wann ein eingeschalteter Wert uebernommen werden kann (ein Tag je Tag)."""
        out = {}
        for key in NUMBERS:
            missing = MIN_DAYS - (self.profile.days if key == "base_load" else self.days)
            if missing > 0:
                out[key] = (dt_util.as_local(now).date() + timedelta(days=missing)).isoformat()
        return out

    def summary(self, now: datetime) -> dict[str, Any]:
        return {"state": self.state(now), "suggestion": self.suggestion, "days": self.days, "days_needed": MIN_DAYS}

    def attributes(self, now: datetime) -> dict[str, Any]:
        return {
            "suggestion": self.suggestion,
            "days": self.days, "days_needed": MIN_DAYS,
            "profile_days": self.profile.days, "absent": self.absent(now),
            "why": {key: self.why(key, now) for key in NUMBERS},
            "ready": self.ready(now),
            "paused_until": {key: until for key, until in self._data.get("pause_until", {}).items() if self.paused(key, now)},
            "margin_minimum": self._data.get("margin_user"),
            "min_gain": self.min_gain,
            "max_step": self.max_step,
            "profile": self.profile.as_dict(),
            "thermal": None if self.thermal is None else self.thermal.as_dict(),
            "log": self.log[-20:],
        }
