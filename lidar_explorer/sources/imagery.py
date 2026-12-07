"""Descarga de ortofotos / cartografía WMS recortadas a la rejilla de análisis."""
from __future__ import annotations

import io
from typing import Callable

import numpy as np
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, reproject, transform_bounds

from ..geo import Grid, Raster
from .http import session

MAX_PX = 2048


def fetch_wms(layer: dict, grid: Grid, progress: Callable[[str], None] = lambda m: None) -> Raster:
    """Devuelve Raster RGB uint8 (3, H, W) en la rejilla dada; píxeles sin dato = 0."""
    s = session()
    merc = CRS.from_epsg(3857)
    l, b, r, t = transform_bounds(grid.crs, merc, *grid.bounds, densify_pts=21)
    # resolución en Mercator equivalente a la de la rejilla (factor de escala ~1/cos(lat))
    scale = (r - l) / (grid.bounds[2] - grid.bounds[0])
    mres = grid.res * scale
    nx = max(1, int(np.ceil((r - l) / mres / MAX_PX)))
    ny = max(1, int(np.ceil((t - b) / mres / MAX_PX)))
    out = np.zeros((3, grid.height, grid.width), np.uint8)
    valid = np.zeros((grid.height, grid.width), bool)
    xs = np.linspace(l, r, nx + 1)
    ys = np.linspace(b, t, ny + 1)
    k = 0
    for i in range(nx):
        for j in range(ny):
            k += 1
            progress(f"{layer['name']}: bloque {k}/{nx * ny}")
            bx = (xs[i], ys[j], xs[i + 1], ys[j + 1])
            w = int(round((bx[2] - bx[0]) / mres))
            h = int(round((bx[3] - bx[1]) / mres))
            params = {
                "SERVICE": "WMS", "VERSION": "1.1.1", "REQUEST": "GetMap",
                "LAYERS": layer["layer"], "STYLES": "", "SRS": "EPSG:3857",
                "BBOX": ",".join(f"{v:.3f}" for v in bx), "WIDTH": w, "HEIGHT": h,
                "FORMAT": layer.get("format", "image/jpeg"),
                "TRANSPARENT": "TRUE" if layer.get("transparent") else "FALSE",
            }
            resp = s.get(layer["url"], params=params, timeout=120)
            resp.raise_for_status()
            if "image" not in resp.headers.get("Content-Type", ""):
                raise RuntimeError(f"WMS {layer['name']} devolvió error: {resp.text[:300]}")
            img = Image.open(io.BytesIO(resp.content)).convert("RGBA")
            arr = np.asarray(img).transpose(2, 0, 1).astype(np.float32)
            tr = from_bounds(*bx, img.width, img.height)
            for band in range(4):
                dst = np.full((grid.height, grid.width), np.nan, np.float32)
                reproject(arr[band], dst, src_transform=tr, src_crs=merc,
                          dst_transform=grid.transform, dst_crs=grid.crs,
                          dst_nodata=np.nan, resampling=Resampling.bilinear)
                if band == 3:
                    ok = np.isfinite(dst) & (dst > 127)
                    valid |= ok
                else:
                    m = np.isfinite(dst)
                    out[band][m] = np.clip(dst[m], 0, 255).astype(np.uint8)
    # Píxeles completamente negros/blancos en ortos = fuera de cobertura
    rgbsum = out.astype(np.int32).sum(0)
    valid &= (rgbsum > 6) & (rgbsum < 759)
    out[:, ~valid] = 0
    return Raster(out, grid, nodata=0, meta={"source": layer["name"], "valid": valid})
