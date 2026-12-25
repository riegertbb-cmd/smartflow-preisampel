"""Optimieren in der Integration - Gegenstueck zu _estimate/_optimize der Karte.

Reine Rechenlogik ohne Home-Assistant-Abhaengigkeit. Die Karte rechnet dasselbe
im Browser, wenn man "Optimieren" drueckt; tests/test_parity.js vergleicht beide.
Wer hier etwas aendert, muss die Karte nachziehen (und umgekehrt).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

# BSFAI-Standard (const.py: DEFAULT_VALLEY_FACTOR 0.85, DEFAULT_PEAK_FACTOR 1.35)
DEFAULT_DISCOUNT = 15.0
DEFAULT_MARKUP = 35.0
# Bis zu diesem Betrag gelten zwei Einstellungen als gleich gut
TIE = 0.005
# BSFAI rechnet im Modus "Wirtschaftlich" beim Netzladen selbst mit Verlusten
ECONOMIC_ROUNDTRIP = 0.81
# Nur in diesen Modi gibt die Gewinnmarge allein das Netzladen frei
MARGIN_FLOOR_MODES = (None, "automatic", "winter")


@dataclass(frozen=True)
class Battery:
    capacity_kwh: float
    soc: float
    soc_min: float
    soc_max: float
    max_charge_w: float
    max_discharge_w: float
    base_load_w: float


@dataclass(frozen=True)
class Market:
    """Was beim Durchprobieren gleich bleibt."""

    prices: Sequence[float]
    now_index: int
    margin_pct: float
    very_cheap: float
    very_expensive: float
    expensive_threshold: float
    avg_charge_price: float | None
    feed_in: float | None
    efficiency: float | None
    cost_out: float
    mode: str | None = None
    # Erwarteter Hausverbrauch je Slot in W; ohne Profil gilt battery.base_load_w
    load_w: Sequence[float] | None = None


@dataclass(frozen=True)
class Result:
    discount: float
    markup: float
    save: float
    before: float
    top: float
    changed: bool
    improved: bool


def bases(p: Sequence[float]) -> tuple[list[float], list[float]]:
    """Je Slot: Mittel aller Slots ab diesem und Spanne zwischen ihrem
    hoechsten und niedrigsten Preis - haengt nicht von den Reglern ab."""
    n = len(p)
    total, low, high = [0.0] * n, [0.0] * n, [0.0] * n
    for i in range(n - 1, -1, -1):
        nxt = i + 1 < n
        total[i] = p[i] + (total[i + 1] if nxt else 0)
        low[i] = min(p[i], low[i + 1]) if nxt else p[i]
        high[i] = max(p[i], high[i + 1]) if nxt else p[i]
    return [total[i] / (n - i) for i in range(n)], [max(0, high[i] - low[i]) * 0.1 for i in range(n)]


def thresholds(m: Market, valley_factor: float, peak_factor: float,
               pre: tuple[Sequence[float], Sequence[float]] | None = None,
               start: int = 0) -> tuple[list[float], list[float]]:
    """Lade- und Entladeschwelle je Slot - wie paLadder() der Karte.
    Slots vor `start` bleiben 0, die Schaetzung braucht sie nicht."""
    n = len(m.prices)
    mean, spread = pre or bases(m.prices)
    margin = 1 + m.margin_pct / 100
    avg = m.avg_charge_price
    economic = avg * margin if avg is not None and avg >= 0 else None
    avg_missing = avg is None or avg <= 0.0001
    feed_floor = max(0, m.feed_in) * margin if m.feed_in is not None else None
    cfg = max(0, m.expensive_threshold or 0)
    delta = max(0, peak_factor - 1)
    valley, effective = [0.0] * n, [0.0] * n
    for i in range(start, n):
        base = mean[i]
        v = base * valley_factor
        pk = base + max(abs(base) * delta, spread[i])
        if economic is not None and not avg_missing:
            anchor = pk * 0.82
            vfloor = v + max(0, anchor - v) * 0.35
            x = max(anchor * 0.7 + economic * 0.3, economic)
            x = max(x, vfloor)
            e = max(vfloor, min(x, pk * 0.9))
        else:
            anchor = max(v, pk * 0.82)
            floor = max(0, v)
            if feed_floor is not None:
                floor = max(floor, feed_floor)
            mid = v + max(0, anchor - v) * 0.55
            dyn = max(mid, cfg * 0.65 + anchor * 0.35) if cfg > 0 else mid
            e = min(max(floor, dyn), pk * 0.9)
        valley[i] = v
        effective[i] = e
    return valley, effective


def later_max(p: Sequence[float]) -> list[float]:
    out = [-math.inf] * len(p)
    for j in range(len(p) - 2, -1, -1):
        out[j] = max(p[j + 1], out[j + 1])
    return out


def estimate(m: Market, b: Battery, valley: Sequence[float], effective: Sequence[float],
             later: Sequence[float]) -> float:
    """Geschaetzte Ersparnis bis zum Ende der Preisvorschau - wie _estimate() der Karte."""
    p = m.prices
    eff = m.efficiency or 1
    usable = (b.soc_max - b.soc_min) / 100 * b.capacity_kwh
    energy = max(0, min(usable, (b.soc - b.soc_min) / 100 * b.capacity_kwh))
    cost = m.cost_out
    in_kwh = b.max_charge_w / 1000 * 0.25
    need = 1 + m.margin_pct / 100
    factor = ECONOMIC_ROUNDTRIP if m.mode == "economic" else 1
    save = 0.0
    for j in range(max(0, m.now_index), len(p)):
        if p[j] >= effective[j] and energy > 1e-9:
            load = m.load_w[j] if m.load_w is not None and m.load_w[j] is not None else b.base_load_w
            d = min(energy, min(load, b.max_discharge_w) / 1000 * 0.25)
            energy -= d
            save += d * (p[j] - cost)
        elif p[j] <= valley[j] and energy < usable - 1e-9 and later[j] * factor >= p[j] * need:
            grid = min((usable - energy) / eff, in_kwh)
            stored = grid * eff
            cost = (cost * energy + p[j] * grid) / (energy + stored)
            energy += stored
    return save


def steps(minimum: float, maximum: float, step: float, limit: int = 200) -> list[float]:
    """Die Werte, die ein Schieber annehmen kann - hoechstens `limit` Schritte."""
    step = step or 1
    while (maximum - minimum) / step > limit:
        step *= 2
    out = []
    x = minimum
    while x <= maximum + 1e-9:
        out.append(_round3(x))
        x += step
    return out


def _round3(x: float) -> float:
    # wie Math.round(x * 1000) / 1000
    return math.floor(x * 1000 + 0.5) / 1000


def margin_floor(efficiency: float | None, mode: str | None, minimum: float, maximum: float, step: float) -> float | None:
    """Kleinste Gewinnmarge, die die Akkuverluste ausgleicht, auf die
    Schrittweite des Reglers aufgerundet. None, wo BSFAI anders rechnet."""
    if not efficiency or efficiency >= 1 or mode not in MARGIN_FLOOR_MODES:
        return None
    step = step or 1
    floor = minimum + math.ceil(((1 / efficiency - 1) * 100 - minimum) / step - 1e-9) * step
    return _round3(min(maximum, floor))


def optimize(m: Market, b: Battery, current: tuple[float, float],
             discounts: Sequence[float], markups: Sequence[float]) -> Result:
    """Alle Kombinationen durchrechnen; aus allen, die (bis auf einen halben
    Cent) die hoechste Ersparnis bringen, die gemaessigtste nehmen."""
    later = later_max(m.prices)
    pre = bases(m.prices)
    start = max(0, m.now_index)

    def score(discount: float, markup: float) -> float:
        valley, effective = thresholds(m, 1 - discount / 100, 1 + markup / 100, pre, start)
        return estimate(m, b, valley, effective, later)

    def dist(discount: float, markup: float) -> float:
        return abs(discount - DEFAULT_DISCOUNT) + abs(markup - DEFAULT_MARKUP)

    before = score(*current)
    top = before
    combos = []
    for discount in discounts:
        for markup in markups:
            save = score(discount, markup)
            combos.append((discount, markup, save))
            if save > top:
                top = save
    best = None
    for combo in combos:
        if combo[2] >= top - TIE and (best is None or dist(combo[0], combo[1]) < dist(best[0], best[1])):
            best = combo
    if best is None or (before >= top - TIE and dist(*current) <= dist(best[0], best[1])):
        best = (current[0], current[1], before)
    return Result(
        discount=best[0], markup=best[1], save=best[2], before=before, top=top,
        changed=best[0] != current[0] or best[1] != current[1],
        improved=best[2] > before + TIE,
    )
