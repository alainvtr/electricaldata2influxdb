"""Mémoire de l'add-on entre deux exports : dernier jour envoyé par PDL et par measurement

Stockée dans /data (conservé par Home Assistant entre les redémarrages et les mises à jour).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date

logger = logging.getLogger(__name__)
STATE_PATH = os.environ.get("STATE_PATH", "/data/export_state.json")


class State:
    def __init__(self, path: str = STATE_PATH) -> None:
        self.path = path
        self.data: dict[str, dict[str, str]] = {}
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            logger.warning("Mémoire illisible (%s) : export complet", e)

    def last_day(self, pdl: str, measurement: str) -> date | None:
        value = self.data.get(pdl, {}).get(measurement)
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    def set_last_day(self, pdl: str, measurement: str, day: date) -> None:
        self.data.setdefault(pdl, {})[measurement] = day.isoformat()

    def save(self) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, sort_keys=True)
        os.replace(tmp, self.path)
