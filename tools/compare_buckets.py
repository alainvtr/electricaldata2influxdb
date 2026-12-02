#!/usr/bin/env python3
"""Comparaison croisée de deux buckets InfluxDB v2 (PROD et TEST)

Vérifie que les measurements écrits par l'add-on electricaldata2influxdb (TEST) sont identiques à ceux de
l'export InfluxDB de MyElectricalData v1 (PROD), sur une période donnée :

- passe 1, PROD -> TEST : chaque point de PROD doit exister en TEST avec les mêmes tags et champs ;
- passe 2, TEST -> PROD : chaque point de TEST doit exister en PROD avec les mêmes tags et champs.

Un point est identifié par (measurement, horodatage UTC, usage_point_id). Pour chaque point présent des
deux côtés, les autres tags (year, month, internal, measure_type) et les champs (Wh, kWh, price…) sont
comparés. Les points en double (même horodatage et même PDL avec des tags différents) sont signalés.

Aucune dépendance : Python 3.9+ seul.

Exemple :
    python3 compare_buckets.py \\
        --prod-url http://192.168.1.10:8086 --prod-org home --prod-bucket myelectricaldata --prod-token XXX \\
        --test-url http://192.168.1.11:8086 --test-org home --test-bucket myelectricaldata --test-token YYY \\
        --start 2026-09-01 --stop 2026-11-01

Les tokens peuvent aussi venir des variables d'environnement PROD_TOKEN et TEST_TOKEN.
Code de sortie : 0 si les deux buckets sont identiques sur la période, 1 sinon, 2 en cas d'erreur.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

IGNORED_COLUMNS = {"", "result", "table", "_start", "_stop", "_measurement"}
KEY_TAG = "usage_point_id"


@dataclass
class Bucket:
    name: str
    url: str
    org: str
    bucket: str
    token: str


@dataclass
class Point:
    tags: dict[str, str]
    fields: dict[str, str]


@dataclass
class Report:
    missing: list[tuple] = field(default_factory=list)
    different: list[tuple] = field(default_factory=list)
    checked: int = 0


def to_rfc3339(value: str) -> str:
    """AAAA-MM-JJ (minuit UTC) ou date RFC 3339 complète"""
    if len(value) == 10:
        return f"{value}T00:00:00Z"
    return value


def query(src: Bucket, flux: str) -> list[dict[str, str]]:
    body = json.dumps({"query": flux, "type": "flux", "dialect": {"annotations": [], "header": True}}).encode()
    request = urllib.request.Request(
        f"{src.url.rstrip('/')}/api/v2/query?{urllib.parse.urlencode({'org': src.org})}",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Token {src.token}",
            "Content-Type": "application/json",
            "Accept": "application/csv",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{src.name} : HTTP {e.code} {e.read().decode('utf-8', 'replace')[:300]}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"{src.name} : connexion impossible à {src.url} ({e.reason})") from e

    rows: list[dict[str, str]] = []
    # Plusieurs tables possibles, séparées par une ligne vide, chacune avec son en-tête
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if block.strip():
            rows.extend(csv.DictReader(io.StringIO(block)))
    return rows


def load(src: Bucket, measurement: str, start: str, stop: str, pdls: list[str]) -> tuple[dict, list]:
    """Points d'un measurement, indexés par (horodatage, PDL) ; rend aussi les doublons"""
    pdl_filter = ""
    if pdls:
        pdl_filter = " and (" + " or ".join(f'r.{KEY_TAG} == "{p}"' for p in pdls) + ")"
    flux = (
        f'from(bucket: "{src.bucket}")\n'
        f"  |> range(start: {to_rfc3339(start)}, stop: {to_rfc3339(stop)})\n"
        f'  |> filter(fn: (r) => r._measurement == "{measurement}"{pdl_filter})\n'
        '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
        "  |> group()\n"
        '  |> sort(columns: ["_time"])'
    )
    points: dict[tuple[str, str], Point] = {}
    duplicates: list[tuple] = []
    rows = query(src, flux)
    # Après pivot, les colonnes de champs sont celles qui ne sont pas des tags connus du measurement :
    # on les déduit des colonnes non vides qui ne commencent pas par "_" et ne sont pas des tags.
    for row in rows:
        time = row.get("_time", "")
        pdl = row.get(KEY_TAG, "")
        tags, fields = {}, {}
        for column, value in row.items():
            if column in IGNORED_COLUMNS or column in ("_time", KEY_TAG) or column is None:
                continue
            if value == "":
                continue
            (tags if column in TAG_COLUMNS else fields)[column] = value
        key = (time, pdl)
        if key in points:
            duplicates.append((measurement, time, pdl, points[key].tags, tags))
            continue
        points[key] = Point(tags, fields)
    return points, duplicates


# Tags écrits par la v1 (et par l'add-on) : tout le reste est un champ
TAG_COLUMNS = {"year", "month", "internal", "measure_type"}


def same_value(a: str, b: str, tolerance: float) -> bool:
    if a == b:
        return True
    try:
        fa, fb = float(a), float(b)
    except ValueError:
        return False
    return math.isclose(fa, fb, rel_tol=tolerance, abs_tol=tolerance)


def compare(
    measurement: str, ref: dict, other: dict, tolerance: float, ignore_fields: set[str],
    ignore_tags: frozenset[str] = frozenset(),
) -> Report:
    """Chaque point de ref doit exister dans other, avec les mêmes tags et champs"""
    report = Report()
    for key, point in ref.items():
        report.checked += 1
        target = other.get(key)
        if target is None:
            report.missing.append((measurement, *key))
            continue
        diffs = []
        for name in sorted((set(point.tags) | set(target.tags)) - ignore_tags):
            if point.tags.get(name) != target.tags.get(name):
                diffs.append(f"tag {name}: {point.tags.get(name)} != {target.tags.get(name)}")
        for name in sorted((set(point.fields) | set(target.fields)) - ignore_fields):
            a, b = point.fields.get(name), target.fields.get(name)
            if a is None or b is None or not same_value(a, b, tolerance):
                diffs.append(f"{name}: {a} != {b}")
        if diffs:
            report.different.append((measurement, *key, "; ".join(diffs)))
    return report


def print_pass(title: str, ref_name: str, other_name: str, reports: list[Report], limit: int) -> int:
    missing = [m for r in reports for m in r.missing]
    different = [d for r in reports for d in r.different]
    checked = sum(r.checked for r in reports)
    print(f"\n=== {title} : points de {ref_name} présents dans {other_name} ===")
    print(f"Points vérifiés : {checked}")
    print(f"Absents de {other_name} : {len(missing)}")
    for measurement, time, pdl in missing[:limit]:
        print(f"  - {measurement} {time} PDL {pdl}")
    if len(missing) > limit:
        print(f"  … et {len(missing) - limit} autres")
    print(f"Différents ({ref_name} != {other_name}) : {len(different)}")
    for measurement, time, pdl, detail in different[:limit]:
        print(f"  - {measurement} {time} PDL {pdl} : {detail}")
    if len(different) > limit:
        print(f"  … et {len(different) - limit} autres")
    return len(missing) + len(different)


def write_csv(path: str, rows: list[tuple]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["passe", "type", "measurement", "time", "usage_point_id", "detail"])
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for side in ("prod", "test"):
        parser.add_argument(f"--{side}-url", required=True, help=f"URL InfluxDB {side.upper()}, ex. http://ip:8086")
        parser.add_argument(f"--{side}-org", required=True)
        parser.add_argument(f"--{side}-bucket", required=True)
        parser.add_argument(f"--{side}-token", default=os.environ.get(f"{side.upper()}_TOKEN"),
                            help=f"token API (sinon variable {side.upper()}_TOKEN)")
    parser.add_argument("--start", default="2026-09-01", help="début inclus, AAAA-MM-JJ (UTC) ; défaut 2026-09-01")
    parser.add_argument("--stop", default="2026-11-01", help="fin exclue, AAAA-MM-JJ (UTC) ; défaut 2026-11-01")
    parser.add_argument("--measurements", default="consumption,consumption_detail")
    parser.add_argument("--pdl", default="", help="limiter à ces PDL (séparés par des virgules)")
    parser.add_argument("--tolerance", type=float, default=1e-9, help="écart toléré sur les nombres (défaut 1e-9)")
    parser.add_argument("--ignore-fields", default="", help="champs à ne pas comparer, ex. price")
    parser.add_argument("--ignore-tags", default="",
                        help="tags à ne pas comparer, ex. measure_type (les doublons restent signalés)")
    parser.add_argument("--limit", type=int, default=50, help="lignes affichées par catégorie (défaut 50)")
    parser.add_argument("--csv", default="", help="écrire aussi tous les écarts dans ce fichier CSV")
    args = parser.parse_args()

    prod = Bucket("PROD", args.prod_url, args.prod_org, args.prod_bucket, args.prod_token or "")
    test = Bucket("TEST", args.test_url, args.test_org, args.test_bucket, args.test_token or "")
    for b in (prod, test):
        if not b.token:
            print(f"Token {b.name} manquant (--{b.name.lower()}-token ou {b.name}_TOKEN)", file=sys.stderr)
            return 2
    measurements = [m.strip() for m in args.measurements.split(",") if m.strip()]
    pdls = [p.strip() for p in args.pdl.split(",") if p.strip()]
    ignore = {f.strip() for f in args.ignore_fields.split(",") if f.strip()}
    ignore_tags = frozenset(t.strip() for t in args.ignore_tags.split(",") if t.strip())

    print(f"Période : {to_rfc3339(args.start)} -> {to_rfc3339(args.stop)} (fin exclue)")
    print(f"PROD : {prod.url} org {prod.org} bucket {prod.bucket}")
    print(f"TEST : {test.url} org {test.org} bucket {test.bucket}")
    if ignore:
        print(f"Champs ignorés : {', '.join(sorted(ignore))}")
    if ignore_tags:
        print(f"Tags ignorés : {', '.join(sorted(ignore_tags))}")

    pass1, pass2, csv_rows, duplicates = [], [], [], []
    try:
        for measurement in measurements:
            prod_points, prod_dups = load(prod, measurement, args.start, args.stop, pdls)
            test_points, test_dups = load(test, measurement, args.start, args.stop, pdls)
            duplicates += [("PROD", *d) for d in prod_dups] + [("TEST", *d) for d in test_dups]
            print(f"{measurement} : {len(prod_points)} points en PROD, {len(test_points)} en TEST")
            r1 = compare(measurement, prod_points, test_points, args.tolerance, ignore, ignore_tags)
            r2 = compare(measurement, test_points, prod_points, args.tolerance, ignore, ignore_tags)
            pass1.append(r1)
            pass2.append(r2)
            csv_rows += [("PROD->TEST", "absent en TEST", *m, "") for m in r1.missing]
            csv_rows += [("PROD->TEST", "différent", *d) for d in r1.different]
            csv_rows += [("TEST->PROD", "absent en PROD", *m, "") for m in r2.missing]
            csv_rows += [("TEST->PROD", "différent", *d) for d in r2.different]
    except RuntimeError as e:
        print(f"Erreur : {e}", file=sys.stderr)
        return 2

    errors = print_pass("Passe 1", "PROD", "TEST", pass1, args.limit)
    errors += print_pass("Passe 2", "TEST", "PROD", pass2, args.limit)

    if duplicates:
        print(f"\n=== Doublons (même horodatage et même PDL, tags différents) : {len(duplicates)} ===")
        for side, measurement, time, pdl, tags_a, tags_b in duplicates[: args.limit]:
            print(f"  - {side} {measurement} {time} PDL {pdl} : {tags_a} / {tags_b}")
        csv_rows += [(side, "doublon", m, t, p, f"{a} / {b}") for side, m, t, p, a, b in duplicates]
        errors += len(duplicates)

    if args.csv:
        write_csv(args.csv, csv_rows)
        print(f"\nDétail complet : {args.csv}")

    print("\nRÉSULTAT : " + ("identiques" if errors == 0 else f"{errors} écart(s)"))
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
