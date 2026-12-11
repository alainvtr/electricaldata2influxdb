# electricaldata2influxdb

Envoie les données de **MyElectricalData v2** dans **InfluxDB v2**, au format de l'export InfluxDB natif de
MyElectricalData v1 ([myelectricaldata_import](https://github.com/MyElectricalData/myelectricaldata_import)) :
mêmes measurements, tags et champs, pour que les tableaux de bord Grafana de la v1 continuent de fonctionner.

Il s'utilise sous forme d'add-on Home Assistant, à côté de l'add-on **MyElectricalData** v2 (celui d'Alexbelgium, `enedisgateway2mqtt`, ou l'ancien « MyElectricalData new »).

## Add-on Home Assistant

L'add-on lit les données par l'API locale de l'add-on MyElectricalData (aucun accès à sa base), puis écrit dans
InfluxDB v2 à intervalle régulier. Il ne modifie pas l'add-on MyElectricalData.

### Installation

1. **Paramètres > Modules complémentaires > Boutique** > menu ⋮ > **Dépôts** : ajoutez
   `https://github.com/alainvtr/electricaldata2influxdb`.
2. Installez **electricaldata2influxdb**. Home Assistant construit l'image lui-même.
3. Onglet Configuration : InfluxDB (hostname, port, org, bucket, token).
4. Démarrez l'add-on et suivez l'onglet Journal.

Le détail des options est dans [electricaldata2influxdb/DOCS.md](electricaldata2influxdb/DOCS.md).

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
- un measurement n'est réécrit que si InfluxDB n'a pas le même nombre de points que MyElectricalData ;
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
  `usage_points` (voir [DOCS.md](electricaldata2influxdb/DOCS.md)).
- **`production_detail`** : en v1 ce measurement plantait (variable `measure_type` non définie) et interrompait la suite de
  l'export. Ici il est envoyé, avec `measure_type` calculé comme pour la consommation.
- **Contrôle de synchronisation** : la v1 comptait les points sans filtrer par PDL ; ici le comptage est fait par PDL.
- **Tempo et EcoWatt** sont réécrits à chaque export (peu de points), comme en v1.

## Script de validation avant mise en production

Si vous souhaitez vérifier l'add-on avant de le brancher sur le bucket de production (celui où la v1 écrivait), vous
pouvez lui faire écrire ses données dans un bucket de test, puis comparer ce bucket à celui de la v1 sur une période que
les deux couvrent. Cela permet de contrôler qu'il écrit bien les mêmes points que la v1.

Les valeurs (`Wh`, `kWh`, `W`, `kW`) doivent être identiques. Le tag `measure_type` et le champ `price` ne le sont que
si `usage_points` reprend les prix et les heures creuses de la configuration v1 (voir DOCS.md) : sinon, comparez avec
`--ignore-tags measure_type --ignore-fields price`.

Une fois l'add-on en production, il prend la suite de la v1 dans le bucket existant à partir de `start_date`, sans
toucher à l'historique de la v1 : ne videz pas ce bucket. Le script peut encore servir ensuite pour vérifier qu'il n'y
a pas de doublons autour de `start_date`, ou pour contrôler un bucket reconstruit de zéro (bucket v1 perdu ou abîmé,
passage de `timezone` à `Europe/Paris`).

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
`--ignore-tags measure_type` (pour ne comparer que les valeurs quand les heures creuses diffèrent de la v1),
`--tolerance`, `--limit`. Code de sortie 0 si tout est identique.

## Tests

```bash
pip install -r electricaldata2influxdb/app/requirements.txt pytest
pytest
```

## Licence

MIT, voir [LICENSE](LICENSE). Les fonctions de lecture des heures creuses (`tariff.py`) sont reprises de MyElectricalData, distribué sous licence Apache-2.0.
