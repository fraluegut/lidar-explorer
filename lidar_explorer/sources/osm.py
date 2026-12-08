"""Infraestructura moderna de OpenStreetMap (carreteras, vías, canales, edificios).

Sus terraplenes, cunetas y desmontes son el falso positivo más común tras los cauces:
en el relieve parecen muros y zanjas y, como se construyeron después de los vuelos
antiguos, además «cambian» respecto a la foto histórica. Se descargan con Overpass
(solo se envía el rectángulo de la zona) y se convierten en una máscara con una franja
de anchura según el tipo.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from ..geo import BBox, Grid
from .http import session

OVERPASS = "https://overpass-api.de/api/interpreter"
# réplicas públicas: el servidor principal se satura a menudo (502/504)
MIRRORS = [OVERPASS, "https://overpass.kumi.systems/api/interpreter",
           "https://overpass.private.coffee/api/interpreter",
           "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]

# media anchura de la franja excluida (m): plataforma + taludes + cunetas
HALF_WIDTH = {
    "motorway": 35, "trunk": 30, "primary": 20, "secondary": 16, "tertiary": 13,
    "motorway_link": 20, "trunk_link": 18, "primary_link": 14, "secondary_link": 12,
    "tertiary_link": 10, "unclassified": 9, "residential": 9, "living_street": 8, "service": 7,
    "rail": 25, "light_rail": 15, "narrow_gauge": 15, "tram": 10,
    "canal": 14, "ditch": 7, "drain": 7,
    "building": 4,
    "water": 15, "wetland": 10,   # franja de orilla (el interior ya es hueco sin suelo)
}
# Los caminos rurales (track/path) y las vías abandonadas NO se excluyen: pueden ser antiguos.
_HW = "|".join(k for k in HALF_WIDTH if k not in ("rail", "light_rail", "narrow_gauge", "tram",
                                                   "canal", "ditch", "drain", "building",
                                                   "water", "wetland"))


def _query(bbox: BBox) -> str:
    w, s, e, n = bbox.as_tuple()
    b = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:90];('
            f'way["highway"~"^({_HW})$"]{b};'
            f'way["railway"~"^(rail|light_rail|narrow_gauge|tram)$"]{b};'
            f'way["waterway"~"^(canal|ditch|drain)$"]{b};'
            f'way["building"]{b};'
            f'way["natural"~"^(water|wetland)$"]{b};'
            f'relation["natural"~"^(water|wetland)$"]{b};'
            f');out geom;')


def fetch(bbox: BBox, cache: Path | None = None) -> list[dict]:
    """Elementos OSM con geometría ({tags, geometry:[{lat,lon}]})."""
    if cache is not None and cache.exists():
        return json.loads(cache.read_text())["elements"]
    import requests

    errors = []
    data = None
    import time

    for url in [*MIRRORS, *MIRRORS]:  # segunda ronda tras una pausa: suelen ser cortes breves
        if data is None and len(errors) == len(MIRRORS):
            time.sleep(8)
        try:
            r = requests.post(url, data={"data": _query(bbox)}, timeout=90,
                              headers=session().headers)
            r.raise_for_status()
            data = r.json()
            break
        except (requests.RequestException, ValueError) as e:
            errors.append(f"{url.split('/')[2]}: {e.__class__.__name__}")
    if data is None:
        raise RuntimeError("; ".join(errors))
    if cache is not None:
        cache.write_text(json.dumps(data))
    return data.get("elements", [])


def kind_of(tags: dict) -> str | None:
    for k in ("railway", "highway", "waterway"):
        if tags.get(k) in HALF_WIDTH:
            return tags[k]
    if "building" in tags:
        return "building"
    if tags.get("natural") in ("water", "wetland"):
        return tags["natural"]
    return None


def infrastructure_mask(elements: list[dict], grid: Grid) -> tuple[np.ndarray, dict[str, int]]:
    """Máscara (forma de la rejilla) de la franja ocupada por la infraestructura."""
    from pyproj import Transformer
    from rasterio.features import rasterize
    from shapely.geometry import LineString, Polygon

    tr = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True)
    shapes = []
    counts: dict[str, int] = {}
    for el in elements:
        k = kind_of(el.get("tags", {}))
        if k is None:
            continue
        # una relación (lago multipolígono) trae la geometría en sus miembros
        parts = ([m.get("geometry") or [] for m in el.get("members", [])]
                 if el.get("type") == "relation" else [el.get("geometry") or []])
        added = False
        for pts in parts:
            if len(pts) < 2:
                continue
            xs, ys = tr.transform([p["lon"] for p in pts], [p["lat"] for p in pts])
            coords = list(zip(xs, ys))
            if k == "building" and len(coords) >= 4:
                g = Polygon(coords).buffer(HALF_WIDTH[k])
            else:  # agua: solo la orilla (borde) con su franja
                g = LineString(coords).buffer(HALF_WIDTH[k])
            if not g.is_empty:
                shapes.append((g, 1))
                added = True
        if added:
            counts[k] = counts.get(k, 0) + 1
    if not shapes:
        return np.zeros((grid.height, grid.width), bool), counts
    m = rasterize(shapes, out_shape=(grid.height, grid.width), transform=grid.transform,
                  fill=0, dtype="uint8", all_touched=True)
    return m.astype(bool), counts
