# Changelog

## 0.1.1

- Écriture InfluxDB par lots de 500 points (option `batch_size`), avec nouvelles tentatives et découpage
  automatique du lot quand InfluxDB répond « timeout » (premier envoi de tout l'historique).
- Une erreur sur un measurement n'empêche plus d'envoyer les suivants du même PDL.

## 0.1.0

- Première version : export vers InfluxDB v2 au format de l'export InfluxDB de MyElectricalData v1
  (consumption, production, consumption_detail, production_detail, tempo, ecowatt_daily, ecowatt_detail).
