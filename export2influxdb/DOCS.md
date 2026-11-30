# export2influxdb

Cet add-on lit les données de l'add-on **MyElectricalData new** (client MyElectricalData v2) et les envoie dans
**InfluxDB v2** dans le même format que l'export InfluxDB de MyElectricalData v1. Les tableaux de bord Grafana de la v1
continuent donc de fonctionner.

Il ne modifie pas l'add-on MyElectricalData : il lit sa base PostgreSQL en lecture seule et son API locale.

## Prérequis

1. L'add-on **MyElectricalData new** installé et synchronisé.
2. Dans sa configuration, l'option **`grafana_password`** renseignée (un mot de passe de votre choix), puis
   l'add-on redémarré. Elle ouvre sa base PostgreSQL en lecture seule (utilisateur `grafana_ro`). Il n'est pas
   nécessaire d'exposer le port 5432 dans la section Réseau : les add-ons communiquent par le réseau interne.
3. Un serveur **InfluxDB v2** avec une organisation, un bucket et un token ayant les droits de lecture et d'écriture sur
   ce bucket.

## Configuration

| Option | Description |
|--------|-------------|
| `influxdb_scheme`, `influxdb_hostname`, `influxdb_port` | Adresse d'InfluxDB v2 |
| `influxdb_org`, `influxdb_bucket` | Organisation et bucket |
| `influxdb_token` | Token API (lecture et écriture sur le bucket) |
| `postgres_password` | La valeur de `grafana_password` de l'add-on MyElectricalData new |
| `med_hostname` | Vide : l'add-on MyElectricalData est trouvé automatiquement. Sinon, son nom d'hôte (affiché sur sa page d'information) ou l'adresse IP de Home Assistant |
| `timezone` | `UTC` (défaut) : horodatages identiques à la v1. `Europe/Paris` : heures exactes |
| `interval_minutes` | Intervalle entre deux exports (60 par défaut) |
| `export_*` | Données à envoyer : consommation, production, courbe de charge, Tempo, EcoWatt |
| `consumption_price_*`, `production_price` | Prix en €/kWh pour le champ `price`. Vides : prix de l'offre choisie dans MyElectricalData |
| `offpeak_hours` | Vide : heures creuses du contrat. Sinon, forçage, ex. `22H00-6H00` |
| `full_export` | `false` (défaut) : l'add-on mémorise le dernier jour envoyé et ne relit ensuite que depuis ce jour, moins `margin_days`. `true` : tout l'historique est relu à chaque passage. Le premier passage est toujours complet |
| `margin_days` | Jours relus avant le dernier jour envoyé, pour rattraper les données Enedis en retard (3 par défaut) |
| `batch_size` | Points par requête d'écriture (1000, comme le mode « batching » de la v1). En cas d'échec, 5 nouvelles tentatives (5 s à 80 s), puis le lot est coupé en deux |

## Données envoyées

| Measurement | Tags | Champs |
|-------------|------|--------|
| `consumption`, `production` | `usage_point_id`, `year`, `month` | `Wh`, `kWh`, `price` |
| `consumption_detail`, `production_detail` | `usage_point_id`, `year`, `month`, `internal`, `measure_type` | `W`, `kW`, `Wh`, `kWh`, `price` |
| `tempo` | `usage_point_id` | `color` |
| `ecowatt_daily` | `usage_point_id` | `value`, `message` |
| `ecowatt_detail` | `usage_point_id` | `value` |

Comme en v1, un measurement n'est réécrit que si InfluxDB n'a pas le même nombre de points que MyElectricalData, et les
points plus anciens que la rétention du bucket ne sont pas envoyés.

## Dépannage

- **« Add-on MyElectricalData introuvable »** : renseignez `med_hostname`.
- **Erreur PostgreSQL d'authentification** : vérifiez que `postgres_password` est identique à `grafana_password` et
  que l'add-on MyElectricalData a été redémarré après l'avoir défini.
- **« bucket introuvable » ou « token refusé »** : vérifiez l'organisation, le bucket et les droits du token.
