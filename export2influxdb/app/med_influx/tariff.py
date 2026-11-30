"""Heures creuses et pas des relevés

Fonctions reprises de MyElectricalData v2 (apps/api/src/services/exporters/tariff.py,
licence Apache-2.0) pour lire les heures creuses et le pas des relevés exactement comme le client.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

# "22:00-06:00", "22H00-6H00", "2h30 - 6h30", "22H-6H" : une plage par correspondance
_RANGE_RE = re.compile(r"(\d{1,2})\s*[hH:]\s*(\d{2})?\s*-\s*(\d{1,2})\s*[hH:]\s*(\d{2})?")
_INTERVAL_RE = re.compile(r"PT(\d+)([MH])")
DEFAULT_INTERVAL_MINUTES = 30

# Options dont le samedi et le dimanche sont entièrement en heures creuses
WEEKEND_OFFPEAK_OPTIONS = frozenset({"HC_NUIT_WEEKEND"})


def _minutes(hours: str, minutes: str | None) -> int | None:
    h, m = int(hours), int(minutes or 0)
    if h > 24 or m > 59 or (h == 24 and m != 0):
        return None
    return h * 60 + m


def _ranges_from_text(text: str) -> list[tuple[int, int]]:
    result = []
    for match in _RANGE_RE.finditer(text):
        start = _minutes(match.group(1), match.group(2))
        end = _minutes(match.group(3), match.group(4))
        if start is not None and end is not None:
            result.append((start, end))
    return result


def parse_offpeak_ranges(raw: Any) -> list[tuple[int, int]]:
    """offpeak_hours (tout format stocké par le client) en plages (début, fin) en minutes depuis minuit"""
    if not raw:
        return []
    if isinstance(raw, str):
        return _ranges_from_text(raw)
    if isinstance(raw, dict):
        if "start" in raw and "end" in raw:
            return _ranges_from_text(f"{raw['start']}-{raw['end']}")
        ranges = parse_offpeak_ranges(raw.get("ranges"))
        if ranges:
            return ranges
        return parse_offpeak_ranges([v for k, v in raw.items() if k != "ranges"])
    if isinstance(raw, list):
        result: list[tuple[int, int]] = []
        for item in raw:
            for r in parse_offpeak_ranges(item):
                if r not in result:
                    result.append(r)
        return result
    return []


Ranges = list[tuple[int, int]]
# Plages communes à tous les jours, ou par jour de la semaine (0 = lundi), comme offpeak_hours_0..6 de la v1
Offpeak = Ranges | dict[int, Ranges]


def ranges_for_day(offpeak: Offpeak, day: date) -> Ranges:
    return offpeak.get(day.weekday(), []) if isinstance(offpeak, dict) else offpeak


def format_ranges(ranges: Ranges) -> str:
    return ";".join(f"{s // 60:02d}:{s % 60:02d}-{e // 60:02d}:{e % 60:02d}" for s, e in ranges) or "aucune"


def is_offpeak(day: date, hour: int, minute: int, ranges: Offpeak, weekend_offpeak: bool = False) -> bool:
    """Début de plage inclus, fin exclue (comme is_between de la v1)"""
    if weekend_offpeak and day.weekday() >= 5:
        return True
    ranges = ranges_for_day(ranges, day)
    t = hour * 60 + minute
    for start, end in ranges:
        if start > end:
            if t >= start or t < end:
                return True
        elif start <= t < end:
            return True
    return False


def interval_minutes(raw_data: Any) -> int:
    """Pas du relevé en minutes : raw_data["p"] (Data Connect 2026) ou raw_data["interval_length"] (v5), 30 sinon"""
    if isinstance(raw_data, dict):
        match = _INTERVAL_RE.fullmatch(str(raw_data.get("p") or raw_data.get("interval_length") or ""))
        if match and int(match.group(1)) > 0:
            return int(match.group(1)) * (60 if match.group(2) == "H" else 1)
    return DEFAULT_INTERVAL_MINUTES
