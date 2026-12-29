"""Temperaturabhaengiger Verbrauch: Waermepumpe und Klimaanlage.

Reine Rechenlogik ohne Home-Assistant-Abhaengigkeit. Aus dem Verlauf entsteht
je Temperaturstufe (2 K breit) der uebliche Verbrauch der Geraete als Median.
Dazwischen wird linear verbunden. So ergibt sich von selbst, ab welcher
Aussentemperatur geheizt und ab welcher gekuehlt wird - ohne feste Heiz- oder
Kuehlgrenze, die bei jedem Haus woanders liegt.

Nur mit kuenstlichen Daten geprueft, nicht an einer echten Anlage.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from statistics import median

BIN_K = 2.0
# So viele Stunden braucht eine Temperaturstufe, bevor ihr Median gilt
MIN_HOURS_PER_BIN = 3
# Ohne so viele Stunden und Stufen gibt es kein Modell - dann bleibt alles beim Profil
MIN_HOURS = 72
MIN_BINS = 3
# Ausserhalb der gesehenen Temperaturen hoechstens so weit ueber den groessten gelernten Wert
EXTRAPOLATION_CAP = 1.5


@dataclass(frozen=True)
class Model:
    # (Mitte der Temperaturstufe in Grad, ueblicher Verbrauch in W), aufsteigend
    bins: tuple[tuple[float, float], ...]
    hours: int
    typical: float

    def predict(self, temperature: float | None) -> float:
        """Erwarteter Verbrauch der Geraete in W bei dieser Aussentemperatur."""
        if temperature is None:
            return self.typical
        points = self.bins
        if temperature <= points[0][0]:
            return self._beyond(points[0], points[1], temperature)
        if temperature >= points[-1][0]:
            return self._beyond(points[-1], points[-2], temperature)
        for (t0, w0), (t1, w1) in zip(points, points[1:]):
            if t0 <= temperature <= t1:
                return w0 + (w1 - w0) * (temperature - t0) / (t1 - t0)
        return self.typical

    def _beyond(self, edge: tuple[float, float], inner: tuple[float, float], temperature: float) -> float:
        """Kaelter oder waermer als je gemessen: die Steigung am Rand fortsetzen,
        aber nur, wenn der Verbrauch dabei steigt, und nicht unbegrenzt."""
        slope = (edge[1] - inner[1]) / (edge[0] - inner[0])
        value = edge[1] + slope * (temperature - edge[0])
        if value <= edge[1]:
            return edge[1]
        return min(value, EXTRAPOLATION_CAP * max(watts for _, watts in self.bins))

    def as_dict(self) -> dict:
        return {"hours": self.hours, "bins": [[center, round(watts)] for center, watts in self.bins]}


def learn(samples: Iterable[tuple[float, float]]) -> Model | None:
    """samples: (Aussentemperatur in Grad, Leistung der Geraete in W) je Stunde."""
    by_bin: dict[int, list[float]] = {}
    values: list[float] = []
    for temperature, watts in samples:
        if temperature is None or watts is None or temperature != temperature or watts != watts:
            continue
        value = max(0.0, float(watts))
        by_bin.setdefault(int(temperature // BIN_K), []).append(value)
        values.append(value)
    bins = tuple(sorted(
        ((index + 0.5) * BIN_K, median(hours)) for index, hours in by_bin.items() if len(hours) >= MIN_HOURS_PER_BIN))
    if len(values) < MIN_HOURS or len(bins) < MIN_BINS:
        return None
    return Model(bins=bins, hours=len(values), typical=median(values))
