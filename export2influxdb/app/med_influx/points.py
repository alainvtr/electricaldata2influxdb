"""Construction des points InfluxDB au format de l'export InfluxDB de MyElectricalData v1

Référence : myelectricaldata_import, src/models/export_influxdb.py. Mêmes measurements, tags,
champs, types et arrondis, pour garder les tableaux de bord Grafana de la v1.
"""

from __future__ import annotations

import decimal
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .tariff import interval_minutes, is_offpeak

Point = tuple[datetime, str]


@dataclass
class Prices:
    base: float = 0.0
    hc: float = 0.0
    hp: float = 0.0
    production: float = 0.0


def force_round(x: float, n: int) -> float:
    """Troncature à n décimales (forceRound de la v1)"""
    d = decimal.Decimal(repr(x))
    return float(d.quantize(decimal.Decimal(f"1e{-n}"), decimal.ROUND_DOWN))


def _escape_key(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


def _escape_measurement(value: str) -> str:
    return value.replace("\\", "\\\\").replace(",", "\\,").replace(" ", "\\ ")


def _format_field(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"{value}i"
    if isinstance(value, float):
        return repr(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def to_line_protocol(measurement: str, tags: dict[str, Any], fields: dict[str, Any], timestamp: datetime) -> str | None:
    """Point au format line protocol, horodatage en secondes ; None si aucun champ"""
    parts = [f"{_escape_key(k)}={f}" for k, v in fields.items() if (f := _format_field(v)) is not None]
    if not parts:
        return None
    tag_str = "".join(f",{_escape_key(k)}={_escape_key(v)}" for k, v in sorted(tags.items()) if v not in (None, ""))
    return f"{_escape_measurement(measurement)}{tag_str} {','.join(parts)} {int(timestamp.timestamp())}"


def localize(naive: datetime, tz: ZoneInfo) -> datetime:
    """pytz.localize(is_dst=False) de la v1 : à un changement d'heure, l'heure d'hiver est retenue"""
    first = naive.replace(tzinfo=tz, fold=0)
    second = naive.replace(tzinfo=tz, fold=1)
    return second if first.dst() and not second.dst() else first


def _midnight(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time())


def detail_datetime(day: date, interval_start: str | None) -> datetime:
    """Date + "HH:MM" du relevé détaillé (horodatage Enedis, comme detail.date en v1)"""
    if not interval_start:
        return _midnight(day)
    hour, minute = (int(p) for p in interval_start.split(":")[:2])
    return _midnight(day).replace(hour=hour, minute=minute)


def daily_points(pdl: str, direction: str, rows: Iterable[Any], price: float, tz: ZoneInfo) -> list[Point]:
    """consumption / production (v1 : ExportInfluxDB.daily). rows : objets avec date et value (Wh)"""
    points = []
    for row in rows:
        ts = localize(_midnight(row.date), tz)
        watt = row.value
        kwatt = watt / 1000
        line = to_line_protocol(
            direction,
            {"usage_point_id": pdl, "year": row.date.strftime("%Y"), "month": row.date.strftime("%m")},
            {
                "Wh": float(watt),
                "kWh": float(force_round(kwatt, 5)),
                "price": float(force_round(kwatt * price, 5)),
            },
            ts,
        )
        if line:
            points.append((ts, line))
    return points


def detail_points(
    pdl: str,
    direction: str,
    rows: Iterable[Any],
    prices: Prices,
    offpeak_ranges: list[tuple[int, int]],
    tz: ZoneInfo,
    weekend_offpeak: bool = False,
) -> list[Point]:
    """consumption_detail / production_detail (v1 : ExportInfluxDB.detail)

    rows : objets avec date, interval_start ("HH:MM"), value (puissance moyenne en W, comme en v1)
    et raw_data (pas du relevé).
    """
    points = []
    for row in rows:
        local = detail_datetime(row.date, row.interval_start)
        ts = localize(local, tz)
        interval = interval_minutes(getattr(row, "raw_data", None))
        watt = row.value
        kwatt = watt / 1000
        watth = watt / (60 / interval)
        kwatth = watth / 1000
        measure_type = "HC" if is_offpeak(row.date, local.hour, local.minute, offpeak_ranges, weekend_offpeak) else "HP"
        if direction == "consumption":
            price = prices.hc if measure_type == "HC" else prices.hp
        else:
            price = prices.production
        line = to_line_protocol(
            f"{direction}_detail",
            {
                "usage_point_id": pdl,
                "year": local.strftime("%Y"),
                "month": local.strftime("%m"),
                "internal": interval,
                "measure_type": measure_type,
            },
            {
                "W": float(watt),
                "kW": float(force_round(kwatt, 5)),
                "Wh": float(watth),
                "kWh": float(force_round(kwatth, 5)),
                "price": float(force_round(kwatth * price, 5)),
            },
            ts,
        )
        if line:
            points.append((ts, line))
    return points


def tempo_points(pdl: str, rows: Iterable[Any], tz: ZoneInfo) -> list[Point]:
    """tempo (v1 : ExportInfluxDB.tempo). rows : objets avec id ("YYYY-MM-DD") et color"""
    points = []
    for row in rows:
        ts = localize(_midnight(date.fromisoformat(str(row.id)[:10])), tz)
        color = getattr(row.color, "value", row.color)
        line = to_line_protocol("tempo", {"usage_point_id": pdl}, {"color": str(color)}, ts)
        if line:
            points.append((ts, line))
    return points


def ecowatt_points(pdl: str, rows: Iterable[Any], tz: ZoneInfo) -> list[Point]:
    """ecowatt_daily et ecowatt_detail (v1 : ExportInfluxDB.ecowatt)

    rows : objets avec periode (date du signal), dvalue, message et values (24 valeurs horaires).
    """
    points = []
    for row in rows:
        day = row.periode.date() if isinstance(row.periode, datetime) else row.periode
        midnight = _midnight(day)
        ts = localize(midnight, tz)
        line = to_line_protocol(
            "ecowatt_daily", {"usage_point_id": pdl}, {"value": int(row.dvalue), "message": row.message or ""}, ts
        )
        if line:
            points.append((ts, line))
        for hour, value in enumerate(row.values or []):
            if value is None:
                continue
            hour_ts = localize(midnight + timedelta(hours=hour), tz)
            line = to_line_protocol("ecowatt_detail", {"usage_point_id": pdl}, {"value": int(value)}, hour_ts)
            if line:
                points.append((hour_ts, line))
    return points
