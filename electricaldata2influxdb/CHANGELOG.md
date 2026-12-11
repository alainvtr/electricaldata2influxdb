# Changelog

## 0.4.2

- Détection automatique de l'add-on MyElectricalData réparée : la liste des add-ons est lue dans
  `/supervisor/info`, permis à tout add-on (`/addons` répondait 403 Forbidden).

## 0.4.1

- Si `med_hostname` ne répond pas (par exemple l'adresse IP de Home Assistant alors que le port 8100 de
  MyElectricalData n'est pas publié), l'add-on se rabat sur l'add-on MyElectricalData détecté sur le réseau interne.

## 0.4.0

- Compatible avec l'add-on MyElectricalData v2 d'Alexbelgium (`enedisgateway2mqtt`), qui garde ses données dans une
  base SQLite privée : l'add-on lit désormais tout par l'API locale de MyElectricalData (relevés, offres, Tempo,
  EcoWatt), sans PostgreSQL. Il fonctionne aussi avec l'ancien add-on « MyElectricalData new ».
- Options `postgres_password` et `postgres_port` retirées (`grafana_password` n'est plus nécessaire).
- Détection automatique des slugs `enedisgateway2mqtt` et `myelectricaldata_new`, add-on démarré en priorité.

## 0.3.0

- L'add-on et le dépôt s'appellent désormais electricaldata2influxdb (anciennement export2influxdb).
  Nouvelle URL du dépôt : https://github.com/alainvtr/electricaldata2influxdb. Un add-on installé sous
  l'ancien nom doit être désinstallé puis réinstallé depuis ce dépôt.

## 0.2.4

- `start_date` vaut par défaut `2026-11-26`, jour où l'export de la v1 s'est arrêté : l'add-on prend la suite
  de la v1 sans réécrire son historique. Vider l'option pour exporter tout l'historique.

## 0.2.3

- Nouvelle option `start_date` (« Exporter à partir du ») : rien n'est lu, compté ni écrit avant ce jour.
  Les données déjà écrites par la v1 avant cette date (par exemple les heures creuses d'un ancien
  contrat HP/HC, que MyElectricalData v2 ne conserve pas) restent intactes.

## 0.2.2

- Nouvelle option `usage_points` : prix et heures creuses par PDL, et heures creuses jour par jour
  (`offpeak_hours_0` à `offpeak_hours_6`), comme la configuration de la v1, pour obtenir exactement
  les mêmes `measure_type` et `price` que la v1.
- Le journal affiche, pour chaque PDL, les prix et les heures creuses utilisés et leur source, et
  avertit quand aucune plage d'heures creuses n'est connue (toute la courbe de charge passe alors en HP).

## 0.2.1

- Journal plus lisible : lignes de démarrage (version et options, sans les secrets) et d'arrêt, début et fin
  de chaque export numérotés, avec durée et totaux.
- Pour chaque measurement : mode utilisé (incrémental depuis tel jour, ou total au premier passage ou avec
  `full_export`), période relue, puis points lus, déjà présents dans InfluxDB et envoyés.
- Heure du prochain export affichée.

## 0.2.0

- Mode incrémental par défaut : l'add-on mémorise, pour chaque PDL et chaque measurement, le dernier jour
  envoyé (/data/export_state.json) et ne relit ensuite que depuis ce jour, moins `margin_days` jours
  (3 par défaut) pour rattraper les données Enedis arrivées en retard.
- Nouvelle option `full_export` : relire tout l'historique à chaque passage (comportement précédent).
  Le premier passage, sans mémoire, est toujours un export total.

## 0.1.3

- Le journal indique si Tempo, EcoWatt, la consommation ou la production sont désactivés, ou si
  MyElectricalData n'a aucune donnée Tempo / EcoWatt.

## 0.1.2

- Écritures alignées sur le mode « batching » de l'export InfluxDB de la v1 : lots de 1000 points,
  5 nouvelles tentatives espacées de 5 s, 10 s, 20 s, 40 s et 80 s. Si InfluxDB échoue encore,
  le lot est coupé en deux (absent de la v1, qui perdait alors le lot).

## 0.1.1

- Écriture InfluxDB par lots de 500 points (option `batch_size`), avec nouvelles tentatives et découpage
  automatique du lot quand InfluxDB répond « timeout » (premier envoi de tout l'historique).
- Une erreur sur un measurement n'empêche plus d'envoyer les suivants du même PDL.

## 0.1.0

- Première version : export vers InfluxDB v2 au format de l'export InfluxDB de MyElectricalData v1
  (consumption, production, consumption_detail, production_detail, tempo, ecowatt_daily, ecowatt_detail).
