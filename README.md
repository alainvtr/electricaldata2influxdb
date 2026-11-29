# export2influxdb

Exportateur **InfluxDB v2** pour le client local de [MyElectricalData v2](https://github.com/MyElectricalData/myelectricaldata_new).

La v1 de MyElectricalData ([myelectricaldata_import](https://github.com/MyElectricalData/myelectricaldata_import))
envoyait nativement ses données dans InfluxDB. La v2 ne le fait plus (elle propose VictoriaMetrics, avec d'autres
noms de mesures). Cet exportateur renvoie dans InfluxDB v2 **exactement les mêmes measurements, tags et champs que
la v1**, pour que les tableaux de bord Grafana existants continuent de fonctionner.

Il suit le modèle des [intégrations personnalisées de la v2](https://myelectricaldata.github.io/myelectricaldata_new/local-client/integrations/autres/) :
une classe qui hérite de `BaseExporter` dans `apps/api/src/services/exporters/`, enregistrée auprès de l'API,
du planificateur et de l'interface.

![Page InfluxDB v2 du client](docs/capture-page.png)

## Contenu du dépôt

| Fichier | Rôle |
|---------|------|
| `patches/0001-export-influxdb-v2.patch` | Le patch à appliquer sur `myelectricaldata_new` (code, migration, interface, tests, doc) |
| `install.sh` | Applique le patch et, en option, construit l'image Docker du client |
| `docker-compose.example.yml`, `.env.example` | Exemple de déploiement client + InfluxDB v2 |

Le patch ajoute ou modifie dans `myelectricaldata_new` :

- `apps/api/src/services/exporters/influxdb.py` : l'exportateur (`InfluxDBExporter`)
- `ExportType.INFLUXDB` et une migration Alembic (valeur `influxdb` de l'enum PostgreSQL `exporttype`)
- les routes `test`, `metrics` et `run` de `/export/configs`, et le planificateur
- la page **InfluxDB v2** de l'interface (menu Exporter)
- `docs/local-client/integrations/influxdb.md` et des tests unitaires

## Installation

Le client v2 est distribué en image Docker : pour ajouter l'exportateur il faut construire sa propre image à partir
des sources patchées.

```bash
git clone https://github.com/alainvtr/export2influxdb
cd export2influxdb
BUILD_IMAGE=1 ./install.sh            # clone myelectricaldata_new, applique le patch, construit l'image
cp .env.example .env                  # renseigner MED_CLIENT_ID, MED_CLIENT_SECRET, INFLUXDB_*
docker compose -f docker-compose.example.yml up -d
```

Pour un client existant, remplacer l'image `ghcr.io/myelectricaldata/myelectricaldata_new/client:latest` par
`myelectricaldata-client:influxdb` dans son `docker-compose`. La migration de base se fait au démarrage.

Le patch a été écrit et testé sur `myelectricaldata_new` 2.15.7 (commit `679e56f`). Si `install.sh` signale qu'il ne
s'applique plus sur une version plus récente, il faut le mettre à jour.

## Configuration

Dans l'interface : **Exporter > InfluxDB v2**.

![Formulaire de configuration](docs/capture-configuration.png)

| Paramètre | Obligatoire | Défaut | Description |
|-----------|-------------|--------|-------------|
| `hostname` | oui | | Hôte InfluxDB |
| `port` | | `8086` | Port |
| `scheme` | | `http` | `http` ou `https` |
| `org` | oui | | Organisation InfluxDB |
| `bucket` | oui | | Bucket |
| `token` | oui | | Token API (écriture et lecture sur le bucket) |
| `verify_ssl` | | `true` | Vérification du certificat en https |
| `timezone` | | `UTC` | Fuseau des dates locales (voir plus bas) |
| `consumption_price_base` | | offre du PDL | Prix kWh Base (€) |
| `consumption_price_hc` / `consumption_price_hp` | | offre du PDL | Prix kWh HC / HP (€) |
| `production_price` | | `0` | Prix de rachat (€) |
| `export_tempo` / `export_ecowatt` | | `true` | Envoi des couleurs Tempo / d'EcoWatt |

Les cases **Consommation**, **Production** et **Données détaillées** de l'export choisissent les measurements envoyés,
comme les options `consumption`, `production`, `consumption_detail` et `production_detail` d'un PDL en v1.

La configuration peut aussi être créée par l'API :

```bash
curl -X POST http://localhost:8100/api/export/configs -H 'Content-Type: application/json' -d '{
  "name": "InfluxDB", "export_type": "influxdb", "export_detailed": true,
  "config": {"hostname": "influxdb", "port": 8086, "org": "myelectricaldata",
             "bucket": "myelectricaldata", "token": "..."}
}'
```

## Données envoyées (identiques à la v1)

| Measurement | Tags | Champs |
|-------------|------|--------|
| `consumption`, `production` | `usage_point_id`, `year`, `month` | `Wh`, `kWh`, `price` |
| `consumption_detail`, `production_detail` | `usage_point_id`, `year`, `month`, `internal`, `measure_type` | `W`, `kW`, `Wh`, `kWh`, `price` |
| `tempo` | `usage_point_id` | `color` (`BLUE`, `WHITE`, `RED`) |
| `ecowatt_daily` | `usage_point_id` | `value` (entier), `message` |
| `ecowatt_detail` | `usage_point_id` | `value` (entier, un point par heure) |

Mêmes calculs qu'en v1 (`src/models/export_influxdb.py`) :

- journalier : `Wh` = valeur, `kWh` = Wh / 1000, `price` = kWh × prix Base (consommation) ou prix de rachat (production) ;
- détaillé : `W` = puissance moyenne du relevé, `Wh` = W / (60 / pas), `price` = kWh × prix HC ou HP selon `measure_type` ;
- `kWh`, `kW` et `price` tronqués à 5 décimales (`forceRound`), tous les champs numériques en float ;
- le tag `internal` (pas du relevé en minutes) garde le nom, mal orthographié, de la v1 ;
- un measurement n'est réécrit que si InfluxDB n'a pas le même nombre de points que le cache local ;
- les points plus anciens que la rétention du bucket ne sont pas envoyés.

## Choix et écarts à valider

- **Fuseau horaire** : la v1 interprétait les dates locales en UTC sauf réglage `timezone`. Le défaut reste `UTC` pour
  des horodatages identiques à la v1 ; `Europe/Paris` donne les heures exactes mais décale les points d'une ou deux heures
  par rapport aux données v1 déjà présentes dans le bucket.
- **Prix** : la v1 les lisait dans sa configuration. Ici ils se règlent dans l'export ; laissés vides, ils viennent de
  l'offre choisie pour le PDL dans la v2 (prix Base, HC, HP simples, sans Tempo ni saisons).
- **Heures creuses** : prises dans le contrat Enedis du PDL (ou l'offre Zen Flex choisie), et non plus saisies jour par
  jour comme en v1.
- **`production_detail`** : en v1 ce measurement plantait (variable `measure_type` non définie) et interrompait la suite de
  l'export. Ici il est envoyé, avec `measure_type` calculé comme pour la consommation.
- **Contrôle de synchronisation** : la v1 comptait les points sans filtrer par PDL ; ici le comptage est fait par PDL.
- **Tempo et EcoWatt** sont réécrits à chaque export (peu de points), comme en v1.

## Tests

Dans `myelectricaldata_new/apps/api` après application du patch :

```bash
uv sync --extra dev
uv run pytest tests/unit/test_exporter_influxdb.py
```

Le patch a aussi été vérifié contre un vrai InfluxDB 2.7 (export complet, deuxième export ignoré car synchronisé,
lecture des séries), sur SQLite et PostgreSQL 16 (migration montante et descendante), et l'interface compile
(`tsc`, `vite build`).

## Licence

MIT, voir [LICENSE](LICENSE). Le patch s'applique sur MyElectricalData, distribué sous licence Apache-2.0.
