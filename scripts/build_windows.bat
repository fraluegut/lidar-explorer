@echo off
REM Genera un ejecutable autónomo en dist\LidarExplorer\LidarExplorer.exe
cd /d %~dp0\..
py -3 -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\pyinstaller --noconfirm --windowed --name LidarExplorer ^
  --add-data "lidar_explorer/gui/web;lidar_explorer/gui/web" ^
  --collect-all rasterio --collect-all pyproj --collect-submodules skimage ^
  --collect-all laspy --collect-all lazrs ^
  run.py
echo Listo: dist\LidarExplorer\LidarExplorer.exe
