"""Catálogo de capas y fuentes de datos.

Una sola fuente de verdad: el visor (JS) recibe este catálogo serializado y el
motor de análisis lo usa para descargar imágenes de las mismas capas.
"""
from __future__ import annotations

IGN_PNOA_HIST = "https://www.ign.es/wms/pnoa-historico"
IGN_PNOA_MA = "https://www.ign.es/wms-inspire/pnoa-ma"
IGN_MTN_1ED = "https://www.ign.es/wms/primera-edicion-mtn"
IGN_MINUTAS = "https://www.ign.es/wms/minutas-cartograficas"
CATASTRO = "https://ovc.catastro.meh.es/Cartografia/WMS/ServidorWMS.aspx"
IGN_MDT_WCS = "https://servicios.idee.es/wcs-inspire/mdt"
TERRARIUM = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"

# Mapas base (teselas XYZ). Solo uno visible a la vez.
BASEMAPS = [
    {
        "id": "pnoa",
        "name": "PNOA máxima actualidad (IGN)",
        "url": "https://www.ign.es/wmts/pnoa-ma?request=GetTile&service=WMTS&VERSION=1.0.0"
               "&Layer=OI.OrthoimageCoverage&Style=default&Format=image/jpeg"
               "&TileMatrixSet=GoogleMapsCompatible&TileMatrix={z}&TileRow={y}&TileCol={x}",
        "attribution": "PNOA © IGN España",
        "maxZoom": 20,
    },
    {
        "id": "esri",
        "name": "Esri World Imagery (global)",
        "url": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "attribution": "Esri, Maxar, Earthstar Geographics",
        "maxZoom": 19,
    },
    {
        "id": "osm",
        "name": "OpenStreetMap",
        "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "attribution": "© OpenStreetMap contributors",
        "maxZoom": 19,
    },
    {
        "id": "opentopo",
        "name": "OpenTopoMap",
        "url": "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
        "attribution": "© OpenTopoMap (CC-BY-SA)",
        "maxZoom": 17,
    },
]

# Capas superpuestas en vivo (WMS / WMTS). kind=ortho -> apta para comparación
# de cambios; kind=map -> cartografía histórica; kind=relief -> relieve.
OVERLAYS = [
    {"id": "ign_relieve", "name": "Sombreado relieve IGN (MDT25)", "kind": "relief", "type": "xyz",
     "url": "https://servicios.idee.es/wmts/mdt?request=GetTile&service=WMTS&VERSION=1.0.0"
            "&Layer=Relieve&Style=default&Format=image/jpeg&TileMatrixSet=GoogleMapsCompatible"
            "&TileMatrix={z}&TileRow={y}&TileCol={x}",
     "attribution": "MDT © IGN"},
    {"id": "ams1956", "name": "Vuelo Americano Serie B (1956-57)", "kind": "ortho", "type": "wms",
     "year": 1956, "url": IGN_PNOA_HIST, "layer": "AMS_1956-1957", "format": "image/jpeg"},
    {"id": "inter1973", "name": "Interministerial (1973-86)", "kind": "ortho", "type": "wms",
     "year": 1977, "url": IGN_PNOA_HIST, "layer": "Interministerial_1973-1986", "format": "image/jpeg"},
    {"id": "nacional1981", "name": "Nacional (1981-86)", "kind": "ortho", "type": "wms",
     "year": 1984, "url": IGN_PNOA_HIST, "layer": "Nacional_1981-1986", "format": "image/jpeg"},
    {"id": "olistat", "name": "OLISTAT (1997-98)", "kind": "ortho", "type": "wms",
     "year": 1997, "url": IGN_PNOA_HIST, "layer": "OLISTAT", "format": "image/jpeg"},
    {"id": "sigpac", "name": "SIGPAC (1997-2003)", "kind": "ortho", "type": "wms",
     "year": 2000, "url": IGN_PNOA_HIST, "layer": "SIGPAC", "format": "image/jpeg"},
    *[
        {"id": f"pnoa{y}", "name": f"PNOA {y}", "kind": "ortho", "type": "wms", "year": y,
         "url": IGN_PNOA_HIST, "layer": f"PNOA{y}", "format": "image/jpeg"}
        for y in (2004, 2008, 2012, 2016, 2020, 2024)
    ],
    {"id": "pnoa_actual", "name": "PNOA máxima actualidad", "kind": "ortho", "type": "wms",
     "year": 2099, "url": IGN_PNOA_MA, "layer": "OI.OrthoimageCoverage", "format": "image/jpeg"},
    {"id": "minutas", "name": "Minutas cartográficas IGN (1870-1950)", "kind": "map", "type": "wms",
     "url": IGN_MINUTAS, "layer": "Minutas", "format": "image/png", "transparent": True},
    {"id": "mtn50_1ed", "name": "MTN50 1ª edición", "kind": "map", "type": "wms",
     "url": IGN_MTN_1ED, "layer": "MTN50", "format": "image/png", "transparent": True},
    {"id": "mtn25_1ed", "name": "MTN25 1ª edición", "kind": "map", "type": "wms",
     "url": IGN_MTN_1ED, "layer": "MTN25", "format": "image/png", "transparent": True},
    {"id": "catastro", "name": "Catastro", "kind": "map", "type": "wms",
     "url": CATASTRO, "layer": "Catastro", "format": "image/png", "transparent": True},
]

OVERLAY_BY_ID = {o["id"]: o for o in OVERLAYS}

# Ortofoto usada como "actual" en la comparación de cambios.
REFERENCE_ORTHO = "pnoa_actual"

# Ortofotos históricas seleccionadas por defecto para el análisis.
DEFAULT_HISTORIC = ["ams1956", "inter1973", "nacional1981"]

# Fuentes de MDT disponibles para el análisis.
DEM_SOURCES = {
    "ign_mdt05": "IGN MDT05 (LiDAR PNOA, 5 m, España, en línea)",
    "local_laz": "Nube de puntos LAZ/LAS local (CNIG PNOA-LiDAR)",
    "local_tif": "MDT GeoTIFF local (p. ej. MDT02 CNIG)",
    "terrarium": "Global AWS Terrain Tiles (~10-30 m, cualquier país)",
}

MAX_AREA_KM2 = 40.0
USER_AGENT = "lidar-explorer/0.1 (desktop GIS tool)"
