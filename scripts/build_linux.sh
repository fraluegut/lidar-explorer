#!/usr/bin/env bash
# Genera un ejecutable autónomo en dist/LidarExplorer/
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pyinstaller --noconfirm --windowed --name LidarExplorer \
  --add-data "lidar_explorer/gui/web:lidar_explorer/gui/web" \
  --collect-all rasterio --collect-all pyproj --collect-submodules skimage \
  --collect-all laspy --collect-all lazrs \
  run.py
echo "Listo: dist/LidarExplorer/LidarExplorer"
