#!/usr/bin/env bash
# Applique l'exportateur InfluxDB v2 sur une copie de MyElectricalData v2 (myelectricaldata_new)
# puis, en option, construit l'image Docker du client local.
#
# Usage :
#   ./install.sh                      # clone myelectricaldata_new dans ./myelectricaldata_new
#   ./install.sh /chemin/vers/myelectricaldata_new
#   BUILD_IMAGE=1 ./install.sh        # construit aussi l'image myelectricaldata-client:influxdb
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PATCH="$HERE/patches/0001-export-influxdb-v2.patch"
TARGET="${1:-$HERE/myelectricaldata_new}"
UPSTREAM="https://github.com/MyElectricalData/myelectricaldata_new.git"
# Version de myelectricaldata_new sur laquelle le patch a été écrit et testé (2.15.7)
TESTED_COMMIT="679e56feaa45b02161debbd4fef198fc77b5d7dc"

if [ ! -d "$TARGET/.git" ]; then
  echo "Clonage de $UPSTREAM dans $TARGET"
  git clone "$UPSTREAM" "$TARGET"
fi

cd "$TARGET"
if git apply --reverse --check "$PATCH" 2>/dev/null; then
  echo "Le patch InfluxDB est déjà appliqué dans $TARGET"
else
  echo "Application du patch InfluxDB v2"
  if ! git apply --3way "$PATCH"; then
    echo "Le patch ne s'applique pas sur cette version. Il a été testé sur le commit $TESTED_COMMIT :" >&2
    echo "  git -C \"$TARGET\" checkout $TESTED_COMMIT && $0 \"$TARGET\"" >&2
    exit 1
  fi
fi

if [ "${BUILD_IMAGE:-0}" = "1" ]; then
  echo "Construction de l'image myelectricaldata-client:influxdb"
  docker buildx build --load -t myelectricaldata-client:influxdb \
    -f apps/client/Dockerfile \
    --build-context web=apps/web --build-context api=apps/api \
    apps/client
fi

echo "Terminé. Voir README.md pour la configuration."
