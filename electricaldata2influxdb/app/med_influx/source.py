"""Lecture des données de l'add-on MyElectricalData v2, par son API locale uniquement

L'API du client (sans authentification en mode client) sert tout ce dont l'export a besoin : PDL, relevés,
offres, Tempo et EcoWatt. Elle fonctionne quelle que soit la base de l'add-on : SQLite (add-on d'Alexbelgium,
base privée dans /data) ou PostgreSQL (ancien add-on de Marlboro62).

Les relevés sont demandés entre les dates connues de la synchronisation (GET /sync/status) : l'API les sert
alors depuis sa base locale. Elle ne demande à la passerelle que les jours absents de sa base, comme lorsque
l'on ouvre les pages Consommation ou Production.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx

logger = logging.getLogger(__name__)

# Slugs connus de l'add-on MyElectricalData v2, préfixés par Home Assistant (ex. db21ed7f_enedisgateway2mqtt)
MED_ADDON_SLUGS = ("enedisgateway2mqtt", "myelectricaldata_new", "myelectricaldata")

# Historique que la v2 peut demander à Enedis, en l'absence de dates de synchronisation
DAILY_HISTORY_DAYS = 3 * 365
DETAIL_HISTORY_DAYS = 2 * 365
DETAIL_CHUNK_DAYS = 31
ECOWATT_FIRST_DAY = date(2022, 1, 1)
ECOWATT_CHUNK_DAYS = 365


@dataclass
class UsagePoint:
    usage_point_id: str
    offpeak_hours: Any = None
    pricing_option: str | None = None
    selected_offer_id: str | None = None
    has_consumption: bool = True
    has_production: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _matches(slug: str) -> bool:
    return any(slug == name or slug.endswith(f"_{name}") for name in MED_ADDON_SLUGS)


def discover_med_hostname() -> str | None:
    """Nom d'hôte interne de l'add-on MyElectricalData, via l'API Supervisor (démarré de préférence)

    /supervisor/info liste les add-ons installés et reste permis au rôle par défaut d'un add-on ;
    /addons demande le rôle manager (403 sinon) et ne sert que de second essai.
    """
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        logger.warning("Pas de jeton Supervisor : détection de l'add-on MyElectricalData impossible")
        return None
    errors = []
    for path in ("/supervisor/info", "/addons"):
        try:
            response = httpx.get(
                f"http://supervisor{path}", headers={"Authorization": f"Bearer {token}"}, timeout=10.0
            )
            response.raise_for_status()
            addons = (response.json().get("data") or {}).get("addons") or []
        except Exception as e:  # noqa: BLE001
            errors.append(f"{path} : {e}")
            continue
        found = [a for a in addons if _matches(a.get("slug", ""))]
        found.sort(key=lambda a: a.get("state") != "started")
        if not found:
            logger.warning("Aucun add-on MyElectricalData (%s) parmi les add-ons installés", ", ".join(MED_ADDON_SLUGS))
            return None
        if len(found) > 1:
            logger.info("Add-ons MyElectricalData trouvés : %s ; utilisé : %s",
                        ", ".join(a["slug"] for a in found), found[0]["slug"])
        return found[0]["slug"].replace("_", "-")
    logger.warning("Découverte de l'add-on MyElectricalData impossible : %s", " ; ".join(errors))
    return None


def parse_reading(point: dict[str, Any], detailed: bool) -> SimpleNamespace | None:
    """Point {v, d, p?} de l'API en relevé (date, interval_start, value, raw_data), comme la base de la v2

    Même lecture que la synchro de la v2 (parse_energy_points) : jour et heure locale de "d".
    """
    date_str = str(point.get("d") or "")
    value = point.get("v")
    if not date_str or value is None:
        return None
    try:
        if "T" in date_str or " " in date_str:
            if "T" in date_str:
                dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            else:
                dt = datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S")
            day, start = dt.date(), (dt.strftime("%H:%M") if detailed else None)
        else:
            day, start = date.fromisoformat(date_str[:10]), None
        number = int(float(value))
    except (TypeError, ValueError):
        logger.warning("Relevé illisible ignoré : %s", point)
        return None
    return SimpleNamespace(date=day, interval_start=start, value=number, raw_data=point)


def _points(body: Any) -> list[dict[str, Any]]:
    """Points de la réponse de mesure (Data Connect 2026, ou v5 convertie)"""
    if not isinstance(body, dict):
        return []
    if body.get("grandeur"):
        return list(body["grandeur"][0].get("points") or [])
    readings = (body.get("meter_reading") or {}).get("interval_reading") or body.get("interval_reading") or []
    return [{"v": r.get("value"), "d": r.get("date"), "p": r.get("interval_length")} for r in readings]


class Source:
    def __init__(self, api_url: str) -> None:
        self.api_url = api_url.rstrip("/")
        self.client: httpx.Client | None = None
        self._sync_status: dict[str, dict[str, Any]] | None = None

    def __enter__(self) -> "Source":
        if self.client is None:
            self.client = httpx.Client(base_url=self.api_url, timeout=httpx.Timeout(180.0, connect=15.0))
        return self

    def __exit__(self, *exc: object) -> None:
        if self.client:
            self.client.close()
            self.client = None

    def _get(self, path: str, **params: Any) -> Any:
        """GET sur l'API ; renvoie data d'une réponse {success, data}, ou le corps tel quel"""
        assert self.client is not None
        response = self.client.get(path, params={k: v for k, v in params.items() if v is not None})
        response.raise_for_status()
        body = response.json()
        if isinstance(body, dict) and "success" in body:
            if body.get("success") is False:
                error = body.get("error") or {}
                raise RuntimeError(f"{path} : {error.get('message') or error}")
            return body.get("data")
        return body

    def check(self) -> None:
        """L'API répond-elle ? Erreur claire sinon (nom d'hôte, port, add-on arrêté)"""
        try:
            self._get("/pdl")
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"API de MyElectricalData injoignable ({self.api_url}) : {e}") from e

    # --- Points de livraison ---

    def usage_points(self) -> list[UsagePoint]:
        """PDL actifs"""
        return [
            UsagePoint(
                usage_point_id=item["usage_point_id"],
                offpeak_hours=item.get("offpeak_hours"),
                pricing_option=item.get("pricing_option"),
                selected_offer_id=item.get("selected_offer_id"),
                has_consumption=item.get("has_consumption", True),
                has_production=item.get("has_production", False),
            )
            for item in self._get("/pdl") or []
            if item.get("is_active", True)
        ]

    def offer_prices(self, offer_id: str | None) -> SimpleNamespace | None:
        if not offer_id:
            return None
        for offer in self._get("/energy/offers", include_history="true") or []:
            if str(offer.get("id")) == str(offer_id):
                return SimpleNamespace(**{k: offer.get(k) for k in ("base_price", "hc_price", "hp_price")})
        return None

    # --- Relevés ---

    def sync_range(self, direction: str, pdl: str, detailed: bool) -> tuple[date | None, date | None]:
        """Premier et dernier jour synchronisés par MyElectricalData pour ce PDL (None s'il ne le dit pas)"""
        if self._sync_status is None:
            self._sync_status = {}
            try:
                for item in (self._get("/sync/status") or {}).get("pdls") or []:
                    self._sync_status[item.get("usage_point_id")] = item.get("sync_types") or {}
            except Exception as e:  # noqa: BLE001
                logger.warning("État de la synchronisation illisible (%s) : dates par défaut", e)
        status = self._sync_status.get(pdl, {}).get(f"{direction}_{'detailed' if detailed else 'daily'}") or {}

        def day(key: str) -> date | None:
            value = status.get(key)
            try:
                return date.fromisoformat(str(value)[:10]) if value else None
            except ValueError:
                return None

        return day("oldest_data_date"), day("newest_data_date")

    def readings(self, direction: str, pdl: str, detailed: bool, since: date | None = None) -> list[Any]:
        """Relevés d'un PDL, triés ; à partir de since (inclus) si donné, sinon tout l'historique"""
        oldest, newest = self.sync_range(direction, pdl, detailed)
        today = date.today()
        last = newest or today - timedelta(days=1)
        first = since or oldest or today - timedelta(days=DETAIL_HISTORY_DAYS if detailed else DAILY_HISTORY_DAYS)
        if first > last:
            return []
        kind = "detail" if detailed else "daily"
        path = f"/enedis/{direction}/{kind}/{'batch/' if detailed else ''}{pdl}"
        step = timedelta(days=DETAIL_CHUNK_DAYS if detailed else DAILY_HISTORY_DAYS + 1)
        rows: dict[tuple[date, str | None], Any] = {}
        start = first
        while start <= last:
            end = min(start + step, last + timedelta(days=1))  # fin exclue
            body = self._get(path, start=start.isoformat(), end=end.isoformat())
            for point in _points(body):
                row = parse_reading(point, detailed)
                if row and first <= row.date <= last and (not detailed or row.interval_start):
                    rows[(row.date, row.interval_start)] = row
            start = end
        return [rows[k] for k in sorted(rows, key=lambda k: (k[0], k[1] or ""))]

    # --- Tempo, EcoWatt ---

    def tempo_days(self) -> list[Any]:
        return [
            SimpleNamespace(id=str(item.get("date"))[:10], color=item.get("color"))
            for item in self._get("/tempo") or []
            if item.get("date") and item.get("color")
        ]

    def ecowatt(self) -> list[Any]:
        """Signaux EcoWatt, par fenêtres de 365 jours (limite de l'API)"""
        rows: dict[date, Any] = {}
        start, last = ECOWATT_FIRST_DAY, date.today() + timedelta(days=7)
        while start <= last:
            end = min(start + timedelta(days=ECOWATT_CHUNK_DAYS - 1), last)
            for item in self._get("/ecowatt/history", start_date=start.isoformat(), end_date=end.isoformat()) or []:
                day = date.fromisoformat(str(item.get("periode"))[:10])
                rows[day] = SimpleNamespace(periode=day, dvalue=item.get("dvalue"), message=item.get("message"),
                                            values=item.get("values") or [])
            start = end + timedelta(days=1)
        return [rows[d] for d in sorted(rows)]
