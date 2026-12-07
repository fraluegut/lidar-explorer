"""Obtención del Modelo Digital del Terreno (MDT) para una zona."""
from __future__ import annotations

import io
import math
import re
from pathlib import Path
from typing import Callable

import numpy as np
import rasterio
import requests
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import Resampling, transform_bounds

from .. import config
from ..geo import BBox, Grid, Raster, fill_nodata, warp_into
from .http import session

Progress = Callable[[str], None]


def _noop(_msg: str) -> None:
    pass


# --------------------------------------------------------------------------- IGN
def parse_ascii_grid(text: str) -> tuple[np.ndarray, dict]:
    """Parsea un ESRI ASCII Grid (posible envoltorio multipart de MapServer)."""
    start = text.find("ncols")
    if start < 0:
        raise RuntimeError("Respuesta WCS sin ASCII Grid: " + text[:300])
    body = text[start:]
    end = body.find("\n--")
    if end > 0:
        body = body[:end]
    lines = body.splitlines()
    header: dict = {}
    i = 0
    while i < len(lines) and re.match(r"^\s*[A-Za-z_]+\s", lines[i]):
        k, v = lines[i].split()[:2]
        header[k.lower()] = float(v)
        i += 1
    ncols, nrows = int(header["ncols"]), int(header["nrows"])
    vals = np.array(" ".join(lines[i:]).split(), dtype=np.float32)
    if vals.size != ncols * nrows:
        raise RuntimeError(f"ASCII Grid incompleto: {vals.size} != {ncols}x{nrows}")
    arr = vals.reshape(nrows, ncols)
    nd = header.get("nodata_value")
    if nd is not None:
        arr[arr == nd] = np.nan
    return arr, header


def _ascii_transform(h: dict):
    dx = h.get("cellsize", h.get("dx"))
    dy = h.get("cellsize", h.get("dy"))
    x0 = h.get("xllcorner", h.get("xllcenter", 0) - dx / 2)
    y0 = h.get("yllcorner", h.get("yllcenter", 0) - dy / 2)
    top = y0 + dy * h["nrows"]
    return from_origin(x0, top, dx, dy)


def fetch_ign_mdt05(grid: Grid, progress: Progress = _noop, chunk_m: float = 4000) -> Raster:
    """MDT05 del IGN (derivado de LiDAR PNOA) vía WCS en ArcGrid (decimales en mm).

    Usa la cobertura EPSG:25830 si la rejilla está en UTM30; si no, la de ETRS89
    geográficas (EPSG:4258) y reproyecta.
    """
    s = session()
    out = np.full((grid.height, grid.width), np.nan, dtype=np.float32)
    native = grid.crs.to_epsg() == 25830
    cov_crs = CRS.from_epsg(25830 if native else 4258)
    cov_id = "Elevacion25830_5" if native else "Elevacion4258_5"
    l, b, r, t = transform_bounds(grid.crs, cov_crs, *grid.bounds, densify_pts=21)
    pad = 20 if native else 0.0003
    l, b, r, t = l - pad, b - pad, r + pad, t + pad
    step = chunk_m if native else chunk_m / 90000.0
    xs = np.arange(l, r, step)
    ys = np.arange(b, t, step)
    n, k = len(xs) * len(ys), 0
    for x0 in xs:
        for y0 in ys:
            k += 1
            x1, y1 = min(x0 + step, r), min(y0 + step, t)
            progress(f"MDT05 IGN: bloque {k}/{n}")
            lx, ly = ("x", "y") if native else ("Long", "Lat")
            params = {
                "SERVICE": "WCS", "VERSION": "2.0.1", "REQUEST": "GetCoverage",
                "CoverageId": cov_id, "FORMAT": "application/asc",
            }
            url = (
                f"{config.IGN_MDT_WCS}?" + "&".join(f"{a}={v}" for a, v in params.items())
                + f"&SUBSET={lx}({x0:.6f},{x1:.6f})&SUBSET={ly}({y0:.6f},{y1:.6f})"
            )
            resp = s.get(url, timeout=120)
            resp.raise_for_status()
            arr, hdr = parse_ascii_grid(resp.text)
            warp_into(arr, _ascii_transform(hdr), cov_crs, grid, src_nodata=np.nan, dst=out)
    if np.isnan(out).all():
        raise RuntimeError("El IGN no devolvió datos para esta zona (¿fuera de España?)")
    return Raster(fill_nodata(out), grid, meta={"source": "IGN MDT05 (WCS)"})


# ---------------------------------------------------------------------- Terrarium
def _lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def fetch_terrarium(grid: Grid, progress: Progress = _noop, zoom: int = 15) -> Raster:
    """MDT global (AWS Terrain Tiles, codificación Terrarium)."""
    s = session()
    w, so, e, n = transform_bounds(grid.crs, "EPSG:4326", *grid.bounds, densify_pts=21)
    x0, y0 = _lonlat_to_tile(w, n, zoom)
    x1, y1 = _lonlat_to_tile(e, so, zoom)
    tx = range(int(x0), int(x1) + 1)
    ty = range(int(y0), int(y1) + 1)
    if len(tx) * len(ty) > 400:
        zoom -= 1
        return fetch_terrarium(grid, progress, zoom)
    mosaic = np.zeros((len(ty) * 256, len(tx) * 256), dtype=np.float32)
    for j, y in enumerate(ty):
        for i, x in enumerate(tx):
            progress(f"Terrarium z{zoom}: tesela {j * len(tx) + i + 1}/{len(tx) * len(ty)}")
            r = s.get(config.TERRARIUM.format(z=zoom, x=x, y=y), timeout=60)
            r.raise_for_status()
            rgb = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"), dtype=np.float32)
            elev = rgb[..., 0] * 256 + rgb[..., 1] + rgb[..., 2] / 256 - 32768
            mosaic[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256] = elev
    world = 2 * math.pi * 6378137
    size = world / 2 ** zoom
    left = -world / 2 + tx.start * size
    top = world / 2 - ty.start * size
    tr = from_origin(left, top, size / 256, size / 256)
    out = warp_into(mosaic, tr, CRS.from_epsg(3857), grid, resampling=Resampling.cubic)
    return Raster(fill_nodata(out), grid, meta={"source": f"AWS Terrarium z{zoom}"})


# ------------------------------------------------------------------ GeoTIFF local
def load_local_tif(paths: list[str | Path], grid: Grid, progress: Progress = _noop) -> Raster:
    out = np.full((grid.height, grid.width), np.nan, dtype=np.float32)
    for p in paths:
        progress(f"Leyendo {Path(p).name}")
        with rasterio.open(p) as ds:
            l, b, r, t = transform_bounds(grid.crs, ds.crs, *grid.bounds)
            win = rasterio.windows.from_bounds(l, b, r, t, ds.transform).round_offsets().round_lengths()
            win = win.intersection(rasterio.windows.Window(0, 0, ds.width, ds.height))
            arr = ds.read(1, window=win, masked=True).astype(np.float32).filled(np.nan)
            warp_into(arr, ds.window_transform(win), ds.crs, grid, src_nodata=np.nan, dst=out)
    if np.isnan(out).all():
        raise RuntimeError("Los GeoTIFF no cubren la zona seleccionada")
    return Raster(fill_nodata(out), grid, meta={"source": "GeoTIFF local"})


def native_res_of(paths: list[str | Path]) -> float | None:
    try:
        with rasterio.open(paths[0]) as ds:
            if ds.crs and ds.crs.is_projected:
                return float(abs(ds.transform.a))
    except Exception:
        pass
    return None


# ------------------------------------------------------------------- dispatcher
def get_dem(source: str, bbox: BBox, res: float, files: list[str] | None = None,
            progress: Progress = _noop, epsg: int | None = None) -> Raster:
    from .pointcloud import laz_crs, load_laz_dtm

    files = files or []
    if source == "local_laz" and epsg is None and files:
        crs = laz_crs(files[0])
        epsg = crs.to_epsg() if crs else None
    if source == "local_tif" and res <= 0:
        res = native_res_of(files) or 1.0
    if res <= 0:
        res = {"ign_mdt05": 5.0, "local_laz": 1.0, "terrarium": 10.0}.get(source, 5.0)
    grid = Grid.from_bbox(bbox, res, epsg)
    if source == "ign_mdt05":
        return fetch_ign_mdt05(grid, progress)
    if source == "terrarium":
        return fetch_terrarium(grid, progress)
    if source == "local_tif":
        return load_local_tif(files, grid, progress)
    if source == "local_laz":
        return load_laz_dtm(files, grid, progress)
    raise ValueError(f"Fuente MDT desconocida: {source}")
