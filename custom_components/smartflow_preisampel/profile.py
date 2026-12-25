"""Verbrauchsprofil des Hauses je Tageszeit aus Stundenmitteln.

Reine Rechenlogik ohne Home-Assistant-Abhaengigkeit. Je Stunde der Median
ueber die letzten Wochen: ein grobes Profil (Werktag, Wochenende) und eines je
Wochentag. Solange ein Wochentag erst wenige Messtage hat, gilt ueberwiegend
das grobe Profil; mit jedem weiteren Tag zaehlt der Wochentag mehr. Feiertage
zaehlen wie Sonntage und nicht zu ihrem Wochentag. Tage, an denen niemand zu
Hause war, zaehlen nicht ins normale Profil, sondern in ein eigenes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import median

# So viele Tage braucht eine Stunde, bevor ihr Median gilt
MIN_DAYS_PER_HOUR = 3
# Nachtstunden, aus denen der Verbrauch bei Abwesenheit geschaetzt wird,
# solange es noch keine Abwesenheitstage im Verlauf gibt
NIGHT_HOURS = (1, 2, 3, 4)
# Ab so vielen Messtagen gilt allein das Profil des Wochentags
FULL_WEEKDAY_DAYS = 6
SUNDAY = 6
# Auto-Ladeleistung darunter ist Rauschen
CAR_MIN_WATTS = 50.0
# Das Laden gilt als "zu Hause", wenn die Hausmessung mindestens diesen Anteil davon zeigt
CAR_VISIBLE_SHARE = 0.8


def day_index(day: date, holiday: bool = False) -> int:
    """0 = Montag ... 6 = Sonntag; Feiertage sind Sonntage."""
    return SUNDAY if holiday else day.weekday()


@dataclass
class Profile:
    # [Werktag, Wochenende] x 24 Stunden, W; None = zu wenig Werte
    normal: list[list[float | None]] = field(default_factory=lambda: [[None] * 24, [None] * 24])
    absent: list[float | None] = field(default_factory=lambda: [None] * 24)
    days: int = 0
    absent_days: int = 0
    # [Montag ... Sonntag] x 24 Stunden: Median und Zahl der Messtage dahinter
    weekday: list[list[float | None]] = field(default_factory=lambda: [[None] * 24 for _ in range(7)])
    weekday_days: list[list[int]] = field(default_factory=lambda: [[0] * 24 for _ in range(7)])

    def _coarse(self, index: int, hour: int) -> float | None:
        weekend = index >= 5
        value = self.normal[weekend][hour]
        return value if value is not None else self.normal[not weekend][hour]

    def value(self, index: int, hour: int) -> float | None:
        """Wert fuer Wochentag `index`: stufenlos zwischen grobem Profil und
        dem des Wochentags, je nachdem wie viele Messtage der schon hat."""
        coarse = self._coarse(index, hour)
        own = self.weekday[index][hour]
        if own is None:
            return coarse
        if coarse is None:
            return own
        share = min(1.0, self.weekday_days[index][hour] / FULL_WEEKDAY_DAYS)
        return share * own + (1 - share) * coarse

    def load(self, when: datetime, absent: bool = False, holiday: bool = False) -> float | None:
        """Erwarteter Verbrauch in W zur Ortszeit `when`."""
        if absent:
            return self.absent[when.hour] if self.absent[when.hour] is not None else self.night()
        return self.value(day_index(when.date(), holiday), when.hour)

    def night(self) -> float | None:
        """Kleinster Nachtwert des normalen Profils - Schaetzung fuer ein leeres Haus."""
        values = [row[hour] for row in self.normal for hour in NIGHT_HOURS if row[hour] is not None]
        return min(values) if values else None

    def base_load(self, absent: bool = False) -> float | None:
        """Ein Wert fuers ganze Profil: Median der 24 Stundenwerte, Werktage
        fuenffach und Wochenende zweifach gewichtet."""
        if absent:
            values = [value for value in self.absent if value is not None]
            return median(values) if len(values) >= 12 else self.night()
        values = [value for weekend, weight in ((0, 5), (1, 2))
                  for value in self.normal[weekend] if value is not None for _ in range(weight)]
        return median(values) if len(values) >= 12 * 5 else None

    def day_load(self, index: int, hours: Iterable[int], absent: bool = False) -> float | None:
        """Ein Wert fuer einen Tag: Median der Stundenwerte des Wochentags
        `index` (6 auch fuer Feiertage) ueber `hours`."""
        if absent:
            values = [self.absent[hour] for hour in hours if self.absent[hour] is not None]
            return median(values) if len(values) >= 3 else self.night()
        wanted = list(hours)
        values = [value for value in (self.value(index, hour) for hour in wanted) if value is not None]
        return median(values) if values and len(values) * 2 >= len(wanted) else None

    def as_dict(self) -> dict:
        def rounded(row: list[float | None]) -> list[int | None]:
            return [None if value is None else round(value) for value in row]
        return {"workday": rounded(self.normal[0]), "weekend": rounded(self.normal[1]),
                "weekdays": [rounded([self.value(index, hour) for hour in range(24)]) for index in range(7)],
                "absent": rounded(self.absent), "days": self.days, "absent_days": self.absent_days}


def build(samples: Iterable[tuple[datetime, float]], absent_days: Iterable[date] = (),
          holidays: Iterable[date] = ()) -> Profile:
    """samples: (Beginn der Stunde in Ortszeit, mittlere Leistung in W)."""
    away = set(absent_days)
    free = set(holidays)
    normal: list[list[list[float]]] = [[[] for _ in range(24)] for _ in range(2)]
    weekday: list[list[list[float]]] = [[[] for _ in range(24)] for _ in range(7)]
    absent: list[list[float]] = [[] for _ in range(24)]
    days: set[date] = set()
    gone: set[date] = set()
    for start, watts in samples:
        if watts is None or watts != watts:
            continue
        value = max(0.0, float(watts))
        day = start.date()
        if day in away:
            absent[start.hour].append(value)
            gone.add(day)
        else:
            index = day_index(day, day in free)
            normal[index >= 5][start.hour].append(value)
            weekday[index][start.hour].append(value)
            days.add(day)

    def med(values: list[float], minimum: int = MIN_DAYS_PER_HOUR) -> float | None:
        return median(values) if len(values) >= minimum else None

    return Profile(
        normal=[[med(hour) for hour in row] for row in normal],
        absent=[med(hour) for hour in absent],
        days=len(days), absent_days=len(gone),
        weekday=[[med(hour, 2) for hour in row] for row in weekday],
        weekday_days=[[len(hour) for hour in row] for row in weekday])


def house_watts(total: float, car_watts: float = 0.0, car_loss_pct: float = 0.0) -> float:
    """Hausverbrauch einer Stunde ohne das Laden eines Autos, das nur seine
    eigene Ladeleistung meldet (Wallbox ohne Zaehler).

    Aus dem Netz kommt mehr, als im Auto ankommt: Ladeleistung / (1 - Verlust).
    Abgezogen wird nur, wenn diese Leistung in der Hausmessung auch zu sehen ist
    - sonst hat das Auto woanders geladen."""
    if car_watts <= CAR_MIN_WATTS:
        return total
    drawn = car_watts / (1 - min(max(car_loss_pct, 0.0), 90.0) / 100)
    return total - drawn if total >= drawn * CAR_VISIBLE_SHARE else total


def step_towards(current: float, target: float, max_share: float = 0.10, min_step: float = 10.0,
                 lowest: float = 50.0, highest: float = 3000.0, grid: float = 10.0) -> float:
    """Den Wert in kleinen Schritten nachfuehren: je Lauf hoechstens `max_share`
    des aktuellen Werts (mindestens `min_step`), innerhalb fester Grenzen, auf
    `grid` gerundet."""
    limit = max(min_step, abs(current) * max_share)
    moved = current + max(-limit, min(limit, target - current))
    return max(lowest, min(highest, round(moved / grid) * grid))
