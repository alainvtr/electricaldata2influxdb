# electricaldata2influxdb

Cet add-on lit les données de l'add-on **MyElectricalData** (client MyElectricalData v2, add-on d'Alexbelgium `enedisgateway2mqtt` ou ancien add-on « MyElectricalData new ») et les envoie dans
**InfluxDB v2** dans le même format que l'export InfluxDB de MyElectricalData v1. Les tableaux de bord Grafana de la v1
continuent donc de fonctionner.

Il ne modifie pas l'add-on MyElectricalData : il lit tout par son API locale (port 8100 sur le réseau interne de Home
Assistant). Il n'a besoin d'aucun accès à sa base de données : l'add-on d'Alexbelgium garde une base SQLite dans
son dossier privé, que les autres add-ons ne peuvent pas lire.

## Prérequis

1. L'add-on **MyElectricalData** (v2) installé, démarré et synchronisé. Rien à régler de son côté : il n'est pas
   nécessaire d'exposer son port 8100 dans la section Réseau, les add-ons communiquent par le réseau interne.
2. Un serveur **InfluxDB v2** avec une organisation, un bucket et un token ayant les droits de lecture et d'écriture sur
   ce bucket.

## Configuration

| Option | Description |
|--------|-------------|
| `influxdb_scheme`, `influxdb_hostname`, `influxdb_port` | Adresse d'InfluxDB v2 |
| `influxdb_org`, `influxdb_bucket` | Organisation et bucket |
| `influxdb_token` | Token API (lecture et écriture sur le bucket) |
| `med_hostname` | Vide (recommandé) : l'add-on MyElectricalData est trouvé automatiquement sur le réseau interne (slug `enedisgateway2mqtt` ou `myelectricaldata_new`, celui qui est démarré en priorité). Sinon, son nom d'hôte (affiché sur sa page d'information, ex. `db21ed7f-enedisgateway2mqtt`). L'adresse IP de Home Assistant ne marche que si le port 8100 est publié dans l'onglet Réseau de l'add-on MyElectricalData |
| `timezone` | `UTC` (défaut) : horodatages identiques à la v1. `Europe/Paris` : heures exactes |
| `interval_minutes` | Intervalle entre deux exports (60 par défaut) |
| `export_*` | Données à envoyer : consommation, production, courbe de charge, Tempo, EcoWatt |
| `consumption_price_*`, `production_price` | Prix en €/kWh pour le champ `price`. Vides : prix de l'offre choisie dans MyElectricalData |
| `offpeak_hours` | Vide : heures creuses du contrat. Sinon, forçage, ex. `22H00-6H00` |
| `full_export` | `false` (défaut) : l'add-on mémorise le dernier jour envoyé et ne relit ensuite que depuis ce jour, moins `margin_days`. `true` : tout l'historique est relu à chaque passage. Le premier passage est toujours complet |
| `margin_days` | Jours relus avant le dernier jour envoyé, pour rattraper les données Enedis en retard (3 par défaut) |
| `start_date` | `2026-11-26` (défaut) : jour où l'export de la v1 s'est arrêté ; rien n'est lu, compté ni écrit avant ce jour (voir ci-dessous). Vide : tout l'historique |
| `usage_points` | Réglages par PDL, repris de la configuration v1 (voir ci-dessous). Ils priment sur les options précédentes |
| `batch_size` | Points par requête d'écriture (1000, comme le mode « batching » de la v1). En cas d'échec, 5 nouvelles tentatives (5 s à 80 s), puis le lot est coupé en deux |

## Reproduire exactement la v1

La v1 prenait les prix et les heures creuses dans sa propre configuration, PDL par PDL et jour par jour. Sans ces
réglages, l'add-on utilise l'offre et les heures creuses connues de MyElectricalData v2, qui peuvent différer : le
tag `measure_type` et le champ `price` ne sont alors pas identiques à la v1. Pour les retrouver, recopiez les valeurs
de la section de chaque PDL du `config.yaml` de la v1 dans `usage_points` (onglet Configuration, mode YAML) :

```yaml
usage_points:
  - usage_point_id: "12345678901234"
    consumption_price_base: 0.1952
    consumption_price_hc: 0.1635
    consumption_price_hp: 0.2081
    offpeak_hours_0: "1H00-7H00;15H00-17H00"   # lundi
    offpeak_hours_1: "1H00-7H00;15H00-17H00"
    offpeak_hours_2: "1H00-7H00;15H00-17H00"
    offpeak_hours_3: "1H00-7H00;15H00-17H00"
    offpeak_hours_4: "1H00-7H00;15H00-17H00"
    offpeak_hours_5: "1H00-7H00;15H00-17H00"
    offpeak_hours_6: "1H00-7H00;15H00-17H00"   # dimanche
```

Au début de chaque export, le journal affiche pour chaque PDL les prix et les heures creuses utilisés, et leur source.
Ces réglages s'appliquent aux données écrites à partir de `start_date`. Ne videz pas le bucket issu de la v1 pour
les appliquer à l'historique : la v1 y a déjà écrit les bonnes valeurs. Sur un bucket de test seulement, pour
réécrire l'historique, videz le bucket (ou supprimez les measurements concernés), puis passez `full_export` à
`true` le temps d'un export. Sinon l'historique ne change pas : comme en v1, un measurement qui a déjà le bon nombre
de points n'est pas réécrit, et un point dont le tag `measure_type` change s'ajoute à l'ancien au lieu de le remplacer.

## Garder l'historique écrit par la v1

MyElectricalData v2 ne garde ni l'historique des contrats ni le HC/HP de chaque relevé : son import des données v1
ne reprend que les valeurs. L'add-on applique donc les heures creuses actuelles à tout l'historique. Si vous avez
changé d'option tarifaire (par exemple de HP/HC à Base), les anciennes années perdraient leurs HC.

Par défaut, `start_date` vaut `2026-11-26`, le jour où l'export de la v1 s'est arrêté (dernier point à 01h00) :
l'add-on prend la suite de la v1 sans toucher à ce qu'elle a écrit. Si votre v1 s'est arrêtée plus tôt, mettez la date
de son dernier point. Videz l'option seulement si vous n'avez jamais utilisé l'export InfluxDB de la v1 (bucket vide), ou dans les cas
rares où un bucket doit être reconstruit (voir la section « Script de validation avant mise en production » du README).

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
- **« API de MyElectricalData injoignable »** : vérifiez que l'add-on MyElectricalData est démarré. Le journal
  affiche l'adresse utilisée ; si besoin, renseignez `med_hostname` (nom d'hôte de sa page d'information, par
  exemple `db21ed7f-enedisgateway2mqtt`) et laissez `med_api_port` à 8100.
- **Relevés et passerelle** : l'add-on demande les relevés entre les dates de la dernière synchronisation de
  MyElectricalData, qui les sert depuis sa base. Seuls les jours absents de sa base sont demandés à la passerelle,
  comme lorsqu'on ouvre les pages Consommation ou Production.
- **« bucket introuvable » ou « token refusé »** : vérifiez l'organisation, le bucket et les droits du token.
