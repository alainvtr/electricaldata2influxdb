# export2influxdb

Envoie les données de **MyElectricalData v2** dans **InfluxDB v2**, au format de l'export InfluxDB natif de
MyElectricalData v1 ([myelectricaldata_import](https://github.com/MyElectricalData/myelectricaldata_import)) :
mêmes measurements, tags et champs, pour que les tableaux de bord Grafana de la v1 continuent de fonctionner.

Deux façons de l'utiliser :

| Vous utilisez… | Utilisez |
|----------------|----------|
| l'add-on Home Assistant **MyElectricalData new** | l'**add-on Home Assistant export2influxdb** de ce dépôt (recommandé, rien à compiler) |
| le client v2 en Docker, construit vous-même | le **patch du client** (`patches/`), qui ajoute une page InfluxDB v2 dans l'interface |

## Add-on Home Assistant

L'add-on lit la base PostgreSQL de l'add-on MyElectricalData new en lecture seule et son API locale, puis écrit dans
InfluxDB v2 à intervalle régulier. Il ne modifie pas l'add-on MyElectricalData.

### Installation

1. Dans l'add-on **MyElectricalData new**, onglet Configuration : renseignez `grafana_password`, puis redémarrez-le.
2. **Paramètres > Modules complémentaires > Boutique** > menu ⋮ > **Dépôts** : ajoutez
   `https://github.com/alainvtr/export2influxdb`.
3. Installez **export2influxdb**. Home Assistant construit l'image lui-même.
4. Onglet Configuration : InfluxDB (hostname, port, org, bucket, token) et `postgres_password` (= `grafana_password`).
5. Démarrez l'add-on et suivez l'onglet Journal.

Le détail des options est dans [export2influxdb/DOCS.md](export2influxdb/DOCS.md).

## Patch du client (installation Docker)

Pour ceux qui construisent leur propre image du client v2 : `patches/0001-export-influxdb-v2.patch` ajoute
l'exportateur dans le client lui-même (page **Exporter > InfluxDB v2**), sur le modèle des
[intégrations personnalisées](https://myelectricaldata.github.io/myelectricaldata_new/local-client/integrations/autres/).

```bash
BUILD_IMAGE=1 ./install.sh            # clone myelectricaldata_new, applique le patch, construit l'image
cp .env.example .env
docker compose -f docker-compose.example.yml up -d
```

Le patch a été écrit et testé sur `myelectricaldata_new` 2.15.7 (commit `679e56f`).

![Page InfluxDB v2 du client patché](docs/capture-page.png)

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
- **Prix** : la v1 les lisait dans sa configuration. Ici ils se règlent dans les options ; laissés vides, ils viennent de
  l'offre choisie pour le PDL dans la v2 (prix Base, HC, HP simples, sans Tempo ni saisons).
- **Heures creuses** : prises dans le PDL de MyElectricalData (contrat Enedis), forçables par l'option `offpeak_hours`
  de l'add-on, ou jour par jour et PDL par PDL comme en v1 avec l'option `usage_points`.
- **Prix et heures creuses identiques à la v1** : recopier la section de chaque PDL du `config.yaml` v1 dans
  `usage_points` (voir [DOCS.md](export2influxdb/DOCS.md)).
- **`production_detail`** : en v1 ce measurement plantait (variable `measure_type` non définie) et interrompait la suite de
  l'export. Ici il est envoyé, avec `measure_type` calculé comme pour la consommation.
- **Contrôle de synchronisation** : la v1 comptait les points sans filtrer par PDL ; ici le comptage est fait par PDL.
- **Tempo et EcoWatt** sont réécrits à chaque export (peu de points), comme en v1.

## Vérifier avant de passer en production

`tools/compare_buckets.py` compare deux buckets InfluxDB v2, par exemple PROD (export v1) et TEST (add-on), en deux
passes : chaque point de PROD doit exister à l'identique en TEST, puis chaque point de TEST doit exister à l'identique en
PROD. Il signale les points absents, les écarts de tags ou de champs, et les doublons. Il ne nécessite que Python 3.

```bash
export PROD_TOKEN=... TEST_TOKEN=...
python3 tools/compare_buckets.py \
  --prod-url http://IP_PROD:8086 --prod-org home --prod-bucket myelectricaldata \
  --test-url http://IP_TEST:8086 --test-org home --test-bucket myelectricaldata \
  --start 2026-09-01 --stop 2026-11-01 --csv ecarts.csv
```

Options utiles : `--measurements` (défaut `consumption,consumption_detail`), `--pdl`, `--ignore-fields price`,
`--tolerance`, `--limit`. Code de sortie 0 si tout est identique.

## Tests

Add-on :

```bash
pip install -r export2influxdb/app/requirements.txt pytest
pytest
```

Patch du client, dans `myelectricaldata_new/apps/api` après application :

```bash
uv sync --extra dev
uv run pytest tests/unit/test_exporter_influxdb.py
```

Les deux ont été vérifiés contre un vrai InfluxDB 2.7 et produisent des données identiques sur le même jeu de test.

## Licence

MIT, voir [LICENSE](LICENSE). Le patch s'applique sur MyElectricalData, distribué sous licence Apache-2.0.
