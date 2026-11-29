"""Client InfluxDB v2 minimal (API HTTP) : santé, rétention du bucket, comptage, écriture"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import httpx

from .points import Point

logger = logging.getLogger(__name__)


class InfluxDB:
    def __init__(
        self,
        scheme: str,
        hostname: str,
        port: int,
        org: str,
        bucket: str,
        token: str,
        verify_ssl: bool = True,
        batch_size: int = 5000,
    ) -> None:
        self.url = f"{scheme}://{hostname}:{port}"
        self.org = org
        self.bucket = bucket
        self.batch_size = batch_size
        self.retention_seconds = 0
        self.client = httpx.Client(
            base_url=self.url,
            timeout=600.0,
            verify=verify_ssl,
            headers={"Authorization": f"Token {token}"},
        )

    def close(self) -> None:
        self.client.close()

    def check(self) -> None:
        """Santé, token et bucket ; lit la rétention du bucket (comme la v1)"""
        health = self.client.get("/health")
        health.raise_for_status()
        if health.json().get("status") != "pass":
            raise ConnectionError(f"InfluxDB n'est pas prêt : {health.text}")
        response = self.client.get("/api/v2/buckets", params={"name": self.bucket, "org": self.org})
        if response.status_code in (401, 403):
            raise PermissionError("InfluxDB : token refusé (invalide ou droits insuffisants)")
        response.raise_for_status()
        buckets = response.json().get("buckets") or []
        if not buckets:
            raise ValueError(f"InfluxDB : bucket {self.bucket!r} introuvable dans l'organisation {self.org!r}")
        rules = buckets[0].get("retentionRules") or []
        self.retention_seconds = int(rules[0].get("everySeconds") or 0) if rules else 0
        if self.retention_seconds:
            logger.warning(
                "Rétention du bucket : %s jours, les données plus anciennes ne seront pas envoyées",
                self.retention_seconds // 86400,
            )

    def within_retention(self, ts: datetime) -> bool:
        return not self.retention_seconds or ts > datetime.now(UTC) - timedelta(seconds=self.retention_seconds)

    def write(self, lines: list[str]) -> int:
        for i in range(0, len(lines), self.batch_size):
            response = self.client.post(
                "/api/v2/write",
                params={"org": self.org, "bucket": self.bucket, "precision": "s"},
                content="\n".join(lines[i : i + self.batch_size]).encode(),
                headers={"Content-Type": "text/plain; charset=utf-8"},
            )
            if response.status_code >= 400:
                raise RuntimeError(f"InfluxDB write HTTP {response.status_code} : {response.text[:300]}")
        return len(lines)

    def count(self, measurement: str, pdl: str, start: datetime, stop: datetime) -> int:
        """Nombre de points du champ Wh d'un measurement pour un PDL (contrôle de synchro de la v1)"""
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        flux = (
            f'from(bucket: "{self.bucket}")\n'
            f"  |> range(start: {start.astimezone(UTC).strftime(fmt)}, stop: {stop.astimezone(UTC).strftime(fmt)})\n"
            f'  |> filter(fn: (r) => r._measurement == "{measurement}" and r._field == "Wh" '
            f'and r.usage_point_id == "{pdl}")\n'
            "  |> group()\n  |> count()"
        )
        response = self.client.post(
            "/api/v2/query",
            params={"org": self.org},
            json={"query": flux, "type": "flux", "dialect": {"annotations": [], "header": True}},
            headers={"Accept": "application/csv"},
        )
        response.raise_for_status()
        rows = [row for row in response.text.splitlines() if row.strip()]
        if len(rows) < 2 or "_value" not in rows[0].split(","):
            return 0
        index = rows[0].split(",").index("_value")
        total = 0
        for row in rows[1:]:
            cells = row.split(",")
            if len(cells) > index and cells[index].strip().isdigit():
                total += int(cells[index])
        return total

    def sync(self, measurement: str, pdl: str, points: list[Point], check_count: bool = True) -> int:
        """Envoie les points si InfluxDB n'a pas déjà le même nombre de points (v1) ; rend le nombre envoyé"""
        points = [(ts, line) for ts, line in points if self.within_retention(ts)]
        if not points:
            logger.info("%s %s : aucune donnée", pdl, measurement)
            return 0
        if check_count:
            start = min(ts for ts, _ in points)
            stop = max(ts for ts, _ in points) + timedelta(seconds=1)
            existing = self.count(measurement, pdl, start, stop)
            if existing == len(points):
                logger.info("%s %s : données synchronisées (%s valeurs)", pdl, measurement, existing)
                return 0
            logger.info("%s %s : cache %s / InfluxDB %s", pdl, measurement, len(points), existing)
        sent = self.write([line for _, line in points])
        logger.info("%s %s : %s points envoyés", pdl, measurement, sent)
        return sent
