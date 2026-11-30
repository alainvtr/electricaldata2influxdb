"""Lecture des données de l'add-on MyElectricalData v2

- Données (relevés, Tempo, EcoWatt, offres) : base PostgreSQL de l'add-on, en lecture seule
  (rôle grafana_ro, activé par l'option grafana_password de l'add-on).
- Points de livraison (heures creuses, option tarifaire, offre choisie) : API locale du client
  (sans authentification en mode client), car la table des PDL n'est pas lisible par grafana_ro.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
from psycopg.rows import namedtuple_row

logger = logging.getLogger(__name__)

MED_ADDON_SUFFIX = "myelectricaldata_new"


@dataclass
class UsagePoint:
    usage_point_id: str
    offpeak_hours: Any = None
    pricing_option: str | None = None
    selected_offer_id: str | None = None
    has_consumption: bool = True
    has_production: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def discover_med_hostname() -> str | None:
    """Nom d'hôte interne de l'add-on MyElectricalData, via l'API Supervisor"""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        response = httpx.get(
            "http://supervisor/addons", headers={"Authorization": f"Bearer {token}"}, timeout=10.0
        )
        response.raise_for_status()
        for addon in response.json().get("data", {}).get("addons", []):
            slug = addon.get("slug", "")
            if slug == MED_ADDON_SUFFIX or slug.endswith(f"_{MED_ADDON_SUFFIX}"):
                return slug.replace("_", "-")
    except Exception as e:  # noqa: BLE001
        logger.warning("Découverte de l'add-on MyElectricalData impossible : %s", e)
    return None


class Source:
    def __init__(self, api_url: str, pg_dsn: str) -> None:
        self.api_url = api_url.rstrip("/")
        self.pg_dsn = pg_dsn
        self.conn: psycopg.Connection | None = None

    def __enter__(self) -> "Source":
        self.conn = psycopg.connect(self.pg_dsn, row_factory=namedtuple_row, autocommit=True, connect_timeout=15)
        return self

    def __exit__(self, *exc: object) -> None:
        if self.conn:
            self.conn.close()

    def _query(self, sql: str, params: tuple = ()) -> list[Any]:
        assert self.conn is not None
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    # --- Points de livraison ---

    def usage_points(self) -> list[UsagePoint]:
        """PDL actifs, d'après l'API du client ; à défaut, PDL présents dans les relevés"""
        try:
            response = httpx.get(f"{self.api_url}/pdl", timeout=30.0)
            response.raise_for_status()
            body = response.json()
            if body.get("success") is False:
                raise RuntimeError(body.get("error"))
            return [
                UsagePoint(
                    usage_point_id=item["usage_point_id"],
                    offpeak_hours=item.get("offpeak_hours"),
                    pricing_option=item.get("pricing_option"),
                    selected_offer_id=item.get("selected_offer_id"),
                    has_consumption=item.get("has_consumption", True),
                    has_production=item.get("has_production", False),
                )
                for item in body.get("data") or []
                if item.get("is_active", True)
            ]
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "API du client injoignable (%s) : PDL lus dans les relevés, sans heures creuses ni offre", e
            )
        rows = self._query(
            "SELECT usage_point_id FROM consumption_data UNION SELECT usage_point_id FROM production_data"
        )
        return [UsagePoint(usage_point_id=row.usage_point_id, has_production=True) for row in rows]

    def offer_prices(self, offer_id: str | None) -> SimpleNamespace | None:
        if not offer_id:
            return None
        rows = self._query("SELECT base_price, hc_price, hp_price FROM energy_offers WHERE id = %s", (offer_id,))
        return rows[0] if rows else None

    # --- Relevés ---

    def readings(self, direction: str, pdl: str, detailed: bool, since: date | None = None) -> list[Any]:
        """Relevés d'un PDL, triés ; à partir de since (inclus) si donné, sinon tout l'historique"""
        table = "consumption_data" if direction == "consumption" else "production_data"
        granularity = "detailed" if detailed else "daily"
        columns = "date, interval_start, value, raw_data" if detailed else "date, value"
        sql = (
            f"SELECT {columns} FROM {table} WHERE usage_point_id = %s AND granularity::text = %s"
            + (" AND interval_start IS NOT NULL" if detailed else "")
            + (" AND date >= %s" if since else "")
            + (" ORDER BY date, interval_start" if detailed else " ORDER BY date")
        )
        params: tuple = (pdl, granularity, since) if since else (pdl, granularity)
        return self._query(sql, params)

    def tempo_days(self) -> list[Any]:
        return self._query("SELECT id, color::text AS color FROM tempo_days ORDER BY id")

    def ecowatt(self) -> list[Any]:
        return self._query('SELECT periode, dvalue, message, "values" FROM ecowatt ORDER BY periode')
