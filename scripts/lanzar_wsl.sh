#!/usr/bin/env bash
# Lanza LiDAR Explorer en WSL2/WSLg, donde la GPU virtual hace abortar a QtWebEngine:
# fuerza X11 (xcb), OpenGL por software y WebGL con SwiftShader.
# Uso: scripts/lanzar_wsl.sh [carpeta_de_resultado]
set -euo pipefail
cd "$(dirname "$0")/.."
export QTWEBENGINE_FORCE_USE_GBM=0
export QT_QPA_PLATFORM=xcb
export LIBGL_ALWAYS_SOFTWARE=1
FLAGS="--use-angle=swiftshader --enable-unsafe-swiftshader"
if [ "$(id -u)" = "0" ] && [[ "${QTWEBENGINE_CHROMIUM_FLAGS:-}" != *--no-sandbox* ]]; then
  echo "Ejecutas como root: Chromium (el visor) no arranca como root con su sandbox activo." >&2
  echo "Mejor: lánzalo con un usuario normal. O, aceptando el riesgo, añade tú --no-sandbox:" >&2
  echo "  QTWEBENGINE_CHROMIUM_FLAGS=--no-sandbox $0 $*" >&2
  exit 1
fi
export QTWEBENGINE_CHROMIUM_FLAGS="${QTWEBENGINE_CHROMIUM_FLAGS:-} $FLAGS"
exec "${PY:-.venv/bin/python}" run.py "$@"
