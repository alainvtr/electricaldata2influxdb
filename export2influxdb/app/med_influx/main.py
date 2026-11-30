"""Boucle de l'add-on : lit les options, exporte, attend l'intervalle, recommence"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.conninfo import make_conninfo

from . import points as pts
from .influx import InfluxDB
from .source import Source, UsagePoint, discover_med_hostname
from .state import State
from .tariff import WEEKEND_OFFPEAK_OPTIONS, parse_offpeak_ranges

logger = logging.getLogger("export2influxdb")
OPTIONS_PATH = os.environ.get("OPTIONS_PATH", "/data/options.json")
stop_event = threading.Event()


@dataclass
class Options:
    influxdb_scheme: str
    influxdb_hostname: str
    influxdb_port: int
    influxdb_org: str
    influxdb_bucket: str
    influxdb_token: str
    influxdb_verify_ssl: bool
    med_hostname: str
    med_api_port: int
    postgres_port: int
    postgres_password: str
    timezone: str
    interval_minutes: int
    export_consumption: bool
    export_production: bool
    export_detail: bool
    export_tempo: bool
    export_ecowatt: bool
    consumption_price_base: float | None
    consumption_price_hc: float | None
    consumption_price_hp: float | None
    production_price: float | None
    offpeak_hours: str
    batch_size: int
    full_export: bool
    margin_days: int


DEFAULTS: dict[str, Any] = {
    "influxdb_scheme": "http",
    "influxdb_port": 8086,
    "influxdb_verify_ssl": True,
    "med_hostname": "",
    "med_api_port": 8100,
    "postgres_port": 5432,
    "timezone": "UTC",
    "interval_minutes": 60,
    "export_consumption": True,
    "export_production": True,
    "export_detail": True,
    "export_tempo": True,
    "export_ecowatt": True,
    "consumption_price_base": None,
    "consumption_price_hc": None,
    "consumption_price_hp": None,
    "production_price": None,
    "offpeak_hours": "",
    "batch_size": 1000,
    "full_export": False,
    "margin_days": 3,
}


def load_options(path: str = OPTIONS_PATH) -> Options:
    with open(path, encoding="utf-8") as f:
        raw = {**DEFAULTS, **{k: v for k, v in json.load(f).items() if v is not None}}
    missing = [k for k in ("influxdb_hostname", "influxdb_org", "influxdb_bucket", "influxdb_token", "postgres_password")
               if not raw.get(k)]
    if missing:
        raise ValueError(f"Options obligatoires manquantes : {', '.join(missing)}")
    return Options(**{k: raw.get(k) for k in Options.__dataclass_fields__})


def resolve_prices(opts: Options, offer: Any) -> pts.Prices:
    """Prix des options de l'add-on, sinon de l'offre choisie pour le PDL, sinon 0"""

    def pick(value: float | None, attr: str | None) -> float:
        if value is not None:
            return float(value)
        if offer is not None and attr and getattr(offer, attr, None) is not None:
            return float(getattr(offer, attr))
        return 0.0

    base = pick(opts.consumption_price_base, "base_price")
    return pts.Prices(
        base=base,
        hc=pick(opts.consumption_price_hc, "hc_price") or base,
        hp=pick(opts.consumption_price_hp, "hp_price") or base,
        production=pick(opts.production_price, None),
    )


def since_day(opts: Options, state: State, pdl: str, measurement: str):
    """Premier jour à relire : None (tout l'historique) en export total ou sans mémoire, sinon le dernier
    jour envoyé moins margin_days (Enedis livre parfois des jours en retard ou corrigés)"""
    if opts.full_export:
        return None
    last = state.last_day(pdl, measurement)
    return last - timedelta(days=opts.margin_days) if last else None


def export_once(opts: Options, source: Source, influx: InfluxDB, state: State | None = None) -> dict[str, Any]:
    state = state if state is not None else State()
    tz = ZoneInfo(opts.timezone or "UTC")
    results: dict[str, Any] = {"consumption": 0, "production": 0, "tempo": 0, "ecowatt": 0, "errors": []}
    influx.check()

    usage_points: list[UsagePoint] = source.usage_points()
    if not usage_points:
        logger.warning("Aucun point de livraison trouvé dans l'add-on MyElectricalData")
    tempo = source.tempo_days() if opts.export_tempo else []
    ecowatt = source.ecowatt() if opts.export_ecowatt else []
    for label, enabled, rows in (("Tempo", opts.export_tempo, tempo), ("EcoWatt", opts.export_ecowatt, ecowatt)):
        if not enabled:
            logger.info("%s : désactivé dans les options", label)
        elif not rows:
            logger.warning("%s : aucune donnée dans MyElectricalData, rien à envoyer", label)
        else:
            logger.info("%s : %s jours dans MyElectricalData", label, len(rows))
    for label, enabled in (("Production", opts.export_production), ("Consommation", opts.export_consumption)):
        if not enabled:
            logger.info("%s : désactivée dans les options", label)

    def sync(key: str, measurement: str, pdl: str, build, check_count: bool = True) -> None:
        """Un measurement : une erreur n'empêche pas d'envoyer les suivants"""
        try:
            results[key] += influx.sync(measurement, pdl, build(), check_count=check_count)
        except Exception as e:  # noqa: BLE001
            logger.error("%s %s : export échoué : %s", pdl, measurement, e)
            results["errors"].append(f"{pdl} {measurement}: {e}")

    def sync_readings(direction: str, measurement: str, pdl: str, detailed: bool, to_points) -> None:
        """Relevés depuis le dernier jour mémorisé (ou tout l'historique), puis mémorise le dernier jour envoyé"""
        since = since_day(opts, state, pdl, measurement)
        try:
            rows = source.readings(direction, pdl, detailed, since)
            logger.info("%s %s : %s relevés %s", pdl, measurement, len(rows),
                        f"depuis le {since.isoformat()}" if since else "(tout l'historique)")
            results[direction] += influx.sync(measurement, pdl, to_points(rows))
        except Exception as e:  # noqa: BLE001
            logger.error("%s %s : export échoué : %s", pdl, measurement, e)
            results["errors"].append(f"{pdl} {measurement}: {e}")
            return
        if rows:
            state.set_last_day(pdl, measurement, max(row.date for row in rows))
            state.save()

    for up in usage_points:
        pdl = up.usage_point_id
        try:
            prices = resolve_prices(opts, source.offer_prices(up.selected_offer_id))
        except Exception as e:  # noqa: BLE001
            logger.error("%s : prix de l'offre illisibles (%s), prix des options ou 0", pdl, e)
            prices = resolve_prices(opts, None)
        ranges = parse_offpeak_ranges(opts.offpeak_hours or up.offpeak_hours)
        weekend_offpeak = (up.pricing_option or "").strip().upper() in WEEKEND_OFFPEAK_OPTIONS
        for direction, enabled in (("consumption", opts.export_consumption), ("production", opts.export_production)):
            if not enabled:
                continue
            price = prices.base if direction == "consumption" else prices.production
            sync_readings(direction, direction, pdl, False,
                          lambda rows, d=direction, p=price: pts.daily_points(pdl, d, rows, p, tz))
            if opts.export_detail:
                sync_readings(direction, f"{direction}_detail", pdl, True,
                              lambda rows, d=direction: pts.detail_points(
                                  pdl, d, rows, prices, ranges, tz, weekend_offpeak))
        if tempo:
            sync("tempo", "tempo", pdl, lambda: pts.tempo_points(pdl, tempo, tz), check_count=False)
        if ecowatt:
            sync("ecowatt", "ecowatt", pdl, lambda: pts.ecowatt_points(pdl, ecowatt, tz), check_count=False)
    return results


def run(opts: Options) -> None:
    host = opts.med_hostname.strip() or discover_med_hostname()
    if not host:
        raise RuntimeError(
            "Add-on MyElectricalData introuvable : renseignez l'option med_hostname "
            "(nom d'hôte affiché sur la page de l'add-on, ou adresse IP de Home Assistant)"
        )
    api_url = f"http://{host}:{opts.med_api_port}/api"
    dsn = make_conninfo(
        host=host, port=opts.postgres_port, dbname="myelectricaldata_client", user="grafana_ro",
        password=opts.postgres_password,
    )
    logger.info(
        "Mode : %s", "export total à chaque passage" if opts.full_export
        else f"incrémental (depuis le dernier jour envoyé, moins {opts.margin_days} jours)",
    )
    logger.info("Source : %s (API %s, PostgreSQL %s:%s)", host, api_url, host, opts.postgres_port)
    logger.info(
        "Destination : %s://%s:%s, org %s, bucket %s",
        opts.influxdb_scheme, opts.influxdb_hostname, opts.influxdb_port, opts.influxdb_org, opts.influxdb_bucket,
    )

    while not stop_event.is_set():
        influx = InfluxDB(
            opts.influxdb_scheme, opts.influxdb_hostname, opts.influxdb_port, opts.influxdb_org,
            opts.influxdb_bucket, opts.influxdb_token, opts.influxdb_verify_ssl, opts.batch_size,
        )
        try:
            with Source(api_url, dsn) as source:
                results = export_once(opts, source, influx)
            logger.info("Export terminé : %s", results)
        except Exception as e:  # noqa: BLE001
            logger.error("Export impossible : %s", e)
        finally:
            influx.close()
        logger.info("Prochain export dans %s minutes", opts.interval_minutes)
        stop_event.wait(opts.interval_minutes * 60)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop_event.set())
    try:
        opts = load_options()
        ZoneInfo(opts.timezone or "UTC")
    except Exception as e:  # noqa: BLE001
        logger.error("Configuration invalide : %s", e)
        sys.exit(1)
    run(opts)


if __name__ == "__main__":
    main()
