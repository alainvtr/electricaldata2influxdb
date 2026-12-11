"""Boucle de l'add-on : lit les options, exporte, attend l'intervalle, recommence"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import points as pts
from .influx import InfluxDB, SyncResult
from .source import Source, UsagePoint, discover_med_hostname
from .state import State
from .tariff import WEEKEND_OFFPEAK_OPTIONS, Offpeak, format_ranges, parse_offpeak_ranges

logger = logging.getLogger("electricaldata2influxdb")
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
    usage_points: list[dict[str, Any]]
    start_date: str


DEFAULTS: dict[str, Any] = {
    "influxdb_scheme": "http",
    "influxdb_port": 8086,
    "influxdb_verify_ssl": True,
    "med_hostname": "",
    "med_api_port": 8100,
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
    "usage_points": [],
    "start_date": "2026-11-26",
}


def load_options(path: str = OPTIONS_PATH) -> Options:
    with open(path, encoding="utf-8") as f:
        raw = {**DEFAULTS, **{k: v for k, v in json.load(f).items() if v is not None}}
    missing = [k for k in ("influxdb_hostname", "influxdb_org", "influxdb_bucket", "influxdb_token") if not raw.get(k)]
    if missing:
        raise ValueError(f"Options obligatoires manquantes : {', '.join(missing)}")
    opts = Options(**{k: raw.get(k) for k in Options.__dataclass_fields__})
    first_day(opts)  # date invalide : erreur de configuration dès le démarrage
    return opts


def first_day(opts: Options) -> date | None:
    """Option start_date : rien n'est lu, compté ni écrit avant ce jour (historique v1 laissé intact)"""
    value = (opts.start_date or "").strip()
    try:
        return date.fromisoformat(value) if value else None
    except ValueError as e:
        raise ValueError(f"start_date invalide ({value!r}) : format attendu AAAA-MM-JJ") from e


def pdl_options(opts: Options, pdl: str) -> dict[str, Any]:
    """Réglages propres à un PDL (option usage_points), comme la section du PDL dans la configuration v1"""
    for item in opts.usage_points or []:
        if str(item.get("usage_point_id", "")).strip() == pdl:
            return {k: v for k, v in item.items() if v not in (None, "")}
    return {}


PRICE_KEYS = ("consumption_price_base", "consumption_price_hc", "consumption_price_hp", "production_price")


def resolve_prices(opts: Options, offer: Any, pdl_opts: dict[str, Any] | None = None) -> pts.Prices:
    """Prix du PDL (usage_points), sinon des options globales, sinon de l'offre choisie pour le PDL, sinon 0"""
    pdl_opts = pdl_opts or {}

    def pick(key: str, attr: str | None) -> float:
        for value in (pdl_opts.get(key), getattr(opts, key)):
            if value is not None:
                return float(value)
        if offer is not None and attr and getattr(offer, attr, None) is not None:
            return float(getattr(offer, attr))
        return 0.0

    base = pick("consumption_price_base", "base_price")
    return pts.Prices(
        base=base,
        hc=pick("consumption_price_hc", "hc_price") or base,
        hp=pick("consumption_price_hp", "hp_price") or base,
        production=pick("production_price", None),
    )


def price_source(opts: Options, offer: Any, pdl_opts: dict[str, Any]) -> str:
    if any(k in pdl_opts for k in PRICE_KEYS):
        return "réglages du PDL (usage_points)"
    if any(getattr(opts, k) is not None for k in PRICE_KEYS):
        return "options de l'add-on"
    return "offre choisie dans MyElectricalData" if offer is not None else "aucune offre choisie : prix à 0"


def resolve_offpeak(opts: Options, up: UsagePoint, pdl_opts: dict[str, Any]) -> tuple[Offpeak, str]:
    """Heures creuses : par jour (offpeak_hours_0..6 du PDL, comme la v1), sinon option offpeak_hours,
    sinon plages du contrat lues dans MyElectricalData"""
    days = {i: pdl_opts.get(f"offpeak_hours_{i}") for i in range(7)}
    if any(days.values()):
        return {i: parse_offpeak_ranges(v) for i, v in days.items()}, "réglages du PDL (offpeak_hours_0 à 6)"
    if opts.offpeak_hours:
        return parse_offpeak_ranges(opts.offpeak_hours), "option offpeak_hours"
    return parse_offpeak_ranges(up.offpeak_hours), f"contrat dans MyElectricalData ({up.offpeak_hours!r})"


def describe_offpeak(offpeak: Offpeak) -> str:
    if not isinstance(offpeak, dict):
        return format_ranges(offpeak)
    names = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")
    return ", ".join(f"{names[i]} {format_ranges(offpeak[i])}" for i in range(7))


def since_day(opts: Options, state: State, pdl: str, measurement: str):
    """Premier jour à relire : None (tout l'historique) en export total ou sans mémoire, sinon le dernier
    jour envoyé moins margin_days (Enedis livre parfois des jours en retard ou corrigés)"""
    start = first_day(opts)
    last = None if opts.full_export else state.last_day(pdl, measurement)
    since = last - timedelta(days=opts.margin_days) if last else None
    if start and (since is None or since < start):
        return start
    return since


def describe_mode(opts: Options, state: State, pdl: str, measurement: str) -> str:
    """Mode de lecture d'un measurement, pour le journal"""
    mode = _describe_mode(opts, state, pdl, measurement)
    start = first_day(opts)
    if start and since_day(opts, state, pdl, measurement) == start:
        mode += f", limité au {start.isoformat()} et après (start_date)"
    return mode


def _describe_mode(opts: Options, state: State, pdl: str, measurement: str) -> str:
    if opts.full_export:
        return "total (option full_export)"
    last = state.last_day(pdl, measurement)
    if not last:
        return "total (premier passage, aucun jour mémorisé)"
    since = last - timedelta(days=opts.margin_days)
    return (f"incrémental depuis le {since.isoformat()} "
            f"(dernier jour envoyé {last.isoformat()} moins {opts.margin_days} j)")


def describe_result(result: SyncResult, check_count: bool = True) -> str:
    """Bilan d'un measurement, pour le journal : lus, déjà présents, envoyés"""
    parts = [f"{result.read} points lus"]
    if result.kept < result.read:
        parts.append(f"{result.read - result.kept} hors rétention du bucket")
    if result.kept == 0:
        return ", ".join(parts) + " : rien à envoyer"
    if not check_count:
        return ", ".join(parts) + f", {result.sent} réécrits"
    parts.append(f"{result.existing} déjà dans InfluxDB")
    if result.sent == 0:
        return ", ".join(parts) + " : déjà à jour, rien envoyé"
    return ", ".join(parts) + f" : {result.sent} envoyés"


def export_once(opts: Options, source: Source, influx: InfluxDB, state: State | None = None) -> dict[str, Any]:
    state = state if state is not None else State()
    tz = ZoneInfo(opts.timezone or "UTC")
    results: dict[str, Any] = {"measurements": 0, "read": 0, "existing": 0, "sent": 0, "errors": []}
    influx.check()

    usage_points: list[UsagePoint] = source.usage_points()
    if not usage_points:
        logger.warning("Aucun point de livraison trouvé dans l'add-on MyElectricalData")
    else:
        logger.info("Points de livraison : %s", ", ".join(up.usage_point_id for up in usage_points))
    tempo = source.tempo_days() if opts.export_tempo else []
    ecowatt = source.ecowatt() if opts.export_ecowatt else []
    for label, enabled, rows in (("Tempo", opts.export_tempo, tempo), ("EcoWatt", opts.export_ecowatt, ecowatt)):
        if enabled and not rows:
            logger.warning("%s : aucune donnée dans MyElectricalData, rien à envoyer", label)

    def record(pdl: str, measurement: str, result: SyncResult, check_count: bool = True) -> None:
        results["measurements"] += 1
        results["read"] += result.read
        results["existing"] += result.existing or 0
        results["sent"] += result.sent
        logger.info("%s %s : %s", pdl, measurement, describe_result(result, check_count))

    def sync(measurement: str, pdl: str, build) -> None:
        """Tempo, EcoWatt : réécrits à chaque passage ; une erreur n'empêche pas d'envoyer les suivants"""
        try:
            start = first_day(opts)
            points = build()
            if start:
                limit = pts.localize(datetime.combine(start, datetime.min.time()), tz)
                points = [(ts, line) for ts, line in points if ts >= limit]
            record(pdl, measurement, influx.sync_stats(measurement, pdl, points, check_count=False), False)
        except Exception as e:  # noqa: BLE001
            logger.error("%s %s : export échoué : %s", pdl, measurement, e)
            results["errors"].append(f"{pdl} {measurement}: {e}")

    def sync_readings(direction: str, measurement: str, pdl: str, detailed: bool, to_points) -> None:
        """Relevés depuis le dernier jour mémorisé (ou tout l'historique), puis mémorise le dernier jour envoyé"""
        since = since_day(opts, state, pdl, measurement)
        logger.info("%s %s : mode %s", pdl, measurement, describe_mode(opts, state, pdl, measurement))
        try:
            rows = source.readings(direction, pdl, detailed, since)
            if rows:
                logger.info("%s %s : %s relevés dans MyElectricalData, du %s au %s", pdl, measurement, len(rows),
                            min(r.date for r in rows).isoformat(), max(r.date for r in rows).isoformat())
            else:
                logger.info("%s %s : aucun relevé dans MyElectricalData sur cette période", pdl, measurement)
            record(pdl, measurement, influx.sync_stats(measurement, pdl, to_points(rows)))
        except Exception as e:  # noqa: BLE001
            logger.error("%s %s : export échoué : %s", pdl, measurement, e)
            results["errors"].append(f"{pdl} {measurement}: {e}")
            return
        if rows:
            state.set_last_day(pdl, measurement, max(row.date for row in rows))
            state.save()

    for up in usage_points:
        pdl = up.usage_point_id
        pdl_opts = pdl_options(opts, pdl)
        try:
            offer = source.offer_prices(up.selected_offer_id)
        except Exception as e:  # noqa: BLE001
            logger.error("%s : prix de l'offre illisibles (%s)", pdl, e)
            offer = None
        prices = resolve_prices(opts, offer, pdl_opts)
        ranges, offpeak_from = resolve_offpeak(opts, up, pdl_opts)
        weekend_offpeak = not isinstance(ranges, dict) and (
            (up.pricing_option or "").strip().upper() in WEEKEND_OFFPEAK_OPTIONS)
        logger.info("%s : prix base %s, HC %s, HP %s, production %s €/kWh (source : %s)", pdl, prices.base,
                    prices.hc, prices.hp, prices.production, price_source(opts, offer, pdl_opts))
        logger.info("%s : heures creuses %s%s (source : %s)", pdl, describe_offpeak(ranges),
                    ", samedi et dimanche entiers" if weekend_offpeak else "", offpeak_from)
        if opts.export_detail and opts.export_consumption and not ranges:
            logger.warning("%s : aucune plage d'heures creuses, toute la courbe de charge sera en HP", pdl)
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
            sync("tempo", pdl, lambda: pts.tempo_points(pdl, tempo, tz))
        if ecowatt:
            sync("ecowatt", pdl, lambda: pts.ecowatt_points(pdl, ecowatt, tz))
    return results


VERSION = os.environ.get("ADDON_VERSION") or "inconnue"
INTERNAL_API_PORT = 8100


def enabled_list(opts: Options) -> str:
    names = [("consommation", opts.export_consumption), ("production", opts.export_production),
             ("courbe de charge", opts.export_detail), ("Tempo", opts.export_tempo), ("EcoWatt", opts.export_ecowatt)]
    on = [n for n, e in names if e]
    off = [n for n, e in names if not e]
    return ", ".join(on or ["rien"]) + (f" (désactivés : {', '.join(off)})" if off else "")


def log_options(opts: Options) -> None:
    def price(v: float | None) -> str:
        return "offre MyElectricalData" if v is None else f"{v} €/kWh"

    logger.info(
        "Mode : %s", "total, tout l'historique à chaque passage (full_export)" if opts.full_export
        else f"incrémental, relecture depuis le dernier jour envoyé moins {opts.margin_days} jours "
             "(premier passage complet tant qu'aucun jour n'est mémorisé)",
    )
    if first_day(opts):
        logger.info("Période : à partir du %s (start_date), rien n'est lu ni écrit avant", first_day(opts).isoformat())
    logger.info("Données : %s", enabled_list(opts))
    logger.info("Intervalle : %s minutes, fuseau %s, lots de %s points",
                opts.interval_minutes, opts.timezone or "UTC", opts.batch_size)
    prices = (opts.consumption_price_base, opts.consumption_price_hc, opts.consumption_price_hp, opts.production_price)
    logger.info("Prix : %s ; heures creuses : %s",
                "ceux de l'offre choisie dans MyElectricalData" if all(v is None for v in prices)
                else "base {}, HC {}, HP {}, production {}".format(*(price(v) for v in prices)),
                opts.offpeak_hours or "celles du contrat du PDL")


def api_urls(opts: Options) -> list[str]:
    """Adresses de l'API à essayer, dans l'ordre : med_hostname si renseigné, puis l'add-on détecté sur le réseau
    interne (port 8100 du conteneur, ouvert même si le port n'est pas publié sur l'hôte)"""
    urls = []
    if opts.med_hostname.strip():
        urls.append(f"http://{opts.med_hostname.strip()}:{opts.med_api_port}/api")
    discovered = discover_med_hostname()
    if discovered:
        url = f"http://{discovered}:{INTERNAL_API_PORT}/api"
        if url not in urls:
            urls.append(url)
    return urls


def open_source(urls: list[str]) -> Source:
    """Première adresse de l'API qui répond"""
    errors = []
    for url in urls:
        source = Source(url).__enter__()
        try:
            source.check()
        except Exception as e:  # noqa: BLE001
            source.__exit__()
            errors.append(str(e))
            continue
        if url != urls[0]:
            logger.warning("%s ; API trouvée sur le réseau interne : %s (videz med_hostname pour l'utiliser "
                           "directement)", errors[0], url)
        return source
    raise RuntimeError(" ; ".join(errors) + (
        ". Si med_hostname est l'adresse IP de Home Assistant, le port 8100 doit être publié dans l'onglet Réseau de "
        "l'add-on MyElectricalData ; sinon videz med_hostname" if urls and len(urls) == 1 else ""))


def run(opts: Options) -> None:
    urls = api_urls(opts)
    if not urls:
        raise RuntimeError(
            "Add-on MyElectricalData introuvable : renseignez l'option med_hostname "
            "(nom d'hôte affiché sur la page de l'add-on, par exemple db21ed7f-enedisgateway2mqtt)"
        )
    log_options(opts)
    logger.info("Source : API de MyElectricalData %s", " puis ".join(urls))
    logger.info(
        "Destination : %s://%s:%s, org %s, bucket %s",
        opts.influxdb_scheme, opts.influxdb_hostname, opts.influxdb_port, opts.influxdb_org, opts.influxdb_bucket,
    )

    number = 0
    while not stop_event.is_set():
        number += 1
        started = time.monotonic()
        logger.info("----- Export n°%s : début -----", number)
        influx = InfluxDB(
            opts.influxdb_scheme, opts.influxdb_hostname, opts.influxdb_port, opts.influxdb_org,
            opts.influxdb_bucket, opts.influxdb_token, opts.influxdb_verify_ssl, opts.batch_size,
        )
        try:
            with open_source(urls) as source:
                r = export_once(opts, source, influx)
            errors = len(r["errors"])
            logger.log(
                logging.WARNING if errors else logging.INFO,
                "----- Export n°%s terminé en %s s : %s measurements, %s points lus, %s déjà dans InfluxDB, "
                "%s envoyés, %s -----",
                number, round(time.monotonic() - started), r["measurements"], r["read"], r["existing"], r["sent"],
                f"{errors} erreur(s)" if errors else "aucune erreur",
            )
        except Exception as e:  # noqa: BLE001
            logger.error("----- Export n°%s impossible : %s -----", number, e)
        finally:
            influx.close()
        if stop_event.is_set():
            break
        next_run = datetime.now() + timedelta(minutes=opts.interval_minutes)
        logger.info("Prochain export à %s (dans %s minutes)", next_run.strftime("%H:%M"), opts.interval_minutes)
        stop_event.wait(opts.interval_minutes * 60)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    def on_signal(signum: int, _frame: Any) -> None:
        logger.info("Arrêt demandé (%s)", signal.Signals(signum).name)
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, on_signal)
    logger.info("===== electricaldata2influxdb %s : démarrage =====", VERSION)
    code = 0
    try:
        opts = load_options()
        ZoneInfo(opts.timezone or "UTC")
    except Exception as e:  # noqa: BLE001
        logger.error("Configuration invalide : %s", e)
        code = 1
    else:
        try:
            run(opts)
        except Exception as e:  # noqa: BLE001
            logger.error("%s", e)
            code = 1
    logger.info("===== electricaldata2influxdb %s : arrêté =====", VERSION)
    sys.exit(code)


if __name__ == "__main__":
    main()
