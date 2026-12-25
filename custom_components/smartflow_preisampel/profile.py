"""Verbrauchsprofil des Hauses je Tageszeit aus Stundenmitteln.

Reine Rechenlogik ohne Home-Assistant-Abhaengigkeit. Je Stunde der Median
ueber die letzten Wochen, Werktag und Wochenende getrennt. Tage, an denen
niemand zu Hause war, zaehlen nicht ins normale Profil, sondern in ein eigenes.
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


@dataclass
class Profile:
    # [Werktag, Wochenende] x 24 Stunden, W; None = zu wenig Werte
    normal: list[list[float | None]] = field(default_factory=lambda: [[None] * 24, [None] * 24])
    absent: list[float | None] = field(default_factory=lambda: [None] * 24)
    days: int = 0
    absent_days: int = 0

    def load(self, when: datetime, absent: bool = False) -> float | None:
        """Erwarteter Verbrauch in W zur Ortszeit `when`."""
        if absent:
            return self.absent[when.hour] if self.absent[when.hour] is not None else self.night()
        weekend = when.weekday() >= 5
        value = self.normal[weekend][when.hour]
        return value if value is not None else self.normal[not weekend][when.hour]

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

    def as_dict(self) -> dict:
        def rounded(row: list[float | None]) -> list[int | None]:
            return [None if value is None else round(value) for value in row]
        return {"workday": rounded(self.normal[0]), "weekend": rounded(self.normal[1]),
                "absent": rounded(self.absent), "days": self.days, "absent_days": self.absent_days}


def build(samples: Iterable[tuple[datetime, float]], absent_days: Iterable[date] = ()) -> Profile:
    """samples: (Beginn der Stunde in Ortszeit, mittlere Leistung in W)."""
    away = set(absent_days)
    normal: list[list[list[float]]] = [[[] for _ in range(24)] for _ in range(2)]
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
            normal[start.weekday() >= 5][start.hour].append(value)
            days.add(day)

    def med(values: list[float]) -> float | None:
        return median(values) if len(values) >= MIN_DAYS_PER_HOUR else None

    return Profile(
        normal=[[med(hour) for hour in row] for row in normal],
        absent=[med(hour) for hour in absent],
        days=len(days), absent_days=len(gone))


def step_towards(current: float, target: float, max_share: float = 0.10, min_step: float = 10.0,
                 lowest: float = 50.0, highest: float = 3000.0, grid: float = 10.0) -> float:
    """Den Wert in kleinen Schritten nachfuehren: je Lauf hoechstens `max_share`
    des aktuellen Werts (mindestens `min_step`), innerhalb fester Grenzen, auf
    `grid` gerundet."""
    limit = max(min_step, abs(current) * max_share)
    moved = current + max(-limit, min(limit, target - current))
    return max(lowest, min(highest, round(moved / grid) * grid))
