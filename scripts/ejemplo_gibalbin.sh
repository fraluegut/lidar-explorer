#!/usr/bin/env bash
# Genera el ejemplo de la Sierra de Gibalbín (Jerez de la Frontera, entre El Cuervo y Jerez)
# en examples/gibalbin y lo abre en el visor.  Uso: scripts/ejemplo_gibalbin.sh [--no-gui]
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
if [ ! -f examples/gibalbin/proyecto.json ]; then
  "$PY" -m lidar_explorer.cli --bbox -5.968 36.824 -5.944 36.840 --name gibalbin --out examples
  mv examples/*_gibalbin examples/gibalbin
fi
[ "${1:-}" = "--no-gui" ] || exec "$PY" run.py examples/gibalbin
