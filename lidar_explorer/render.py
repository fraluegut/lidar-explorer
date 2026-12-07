"""Renderizado de productos a PNG RGBA reproyectados a Web Mercator para el visor."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image
from rasterio.crs import CRS
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds

from .geo import Grid

_CMAPS = {
    "gray": [(0, (0, 0, 0)), (1, (255, 255, 255))],
    "diverging": [(0, (33, 102, 172)), (0.5, (247, 247, 247)), (1, (178, 24, 43))],
    "terrain": [(0, (40, 90, 60)), (0.3, (120, 170, 90)), (0.55, (230, 215, 140)),
                (0.8, (160, 110, 70)), (1, (250, 250, 250))],
    "magma": [(0, (0, 0, 4)), (0.25, (80, 18, 123)), (0.5, (183, 55, 121)),
              (0.75, (252, 137, 97)), (1, (252, 253, 191))],
    "viridis": [(0, (68, 1, 84)), (0.25, (59, 82, 139)), (0.5, (33, 145, 140)),
                (0.75, (94, 201, 98)), (1, (253, 231, 37))],
    "hot": [(0, (0, 0, 0)), (0.4, (200, 30, 0)), (0.75, (255, 200, 0)), (1, (255, 255, 220))],
}


def lut(name: str) -> np.ndarray:
    stops = _CMAPS[name]
    xs = np.array([s[0] for s in stops])
    cols = np.array([s[1] for s in stops], dtype=np.float32)
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, xs, cols[:, i]) for i in range(3)], 1).astype(np.uint8)


def colorize(a: np.ndarray, cmap: str = "gray", vmin: float | None = None,
             vmax: float | None = None, symmetric: bool = False,
             alpha_from_value: bool = False) -> np.ndarray:
    """Array 2D -> RGBA (H, W, 4)."""
    finite = np.isfinite(a)
    v = a[finite]
    if v.size == 0:
        return np.zeros(a.shape + (4,), np.uint8)
    if symmetric:
        m = np.percentile(np.abs(v), 98) if vmax is None else vmax
        vmin, vmax = -m, m
    else:
        vmin = np.percentile(v, 2) if vmin is None else vmin
        vmax = np.percentile(v, 98) if vmax is None else vmax
    t = np.clip((np.where(finite, a, vmin) - vmin) / max(vmax - vmin, 1e-9), 0, 1)
    idx = (t * 255).astype(np.uint8)
    rgb = lut(cmap)[idx]
    alpha = np.where(finite, 255, 0).astype(np.uint8)
    if alpha_from_value:
        alpha = (np.clip(t * 1.6, 0, 1) * 255).astype(np.uint8) * finite
    return np.dstack([rgb, alpha]).astype(np.uint8)


def write_web_overlay(rgba: np.ndarray, grid: Grid, path: str | Path,
                      max_px: int = 4096) -> list[list[float]]:
    """Reproyecta RGBA a EPSG:3857, guarda PNG y devuelve bounds Leaflet [[s,w],[n,e]]."""
    merc = CRS.from_epsg(3857)
    l, b, r, t = grid.bounds
    dst_tr, w, h = calculate_default_transform(grid.crs, merc, grid.width, grid.height, l, b, r, t)
    if max(w, h) > max_px:
        f = max(w, h) / max_px
        dst_tr, w, h = calculate_default_transform(
            grid.crs, merc, grid.width, grid.height, l, b, r, t,
            dst_width=int(w / f), dst_height=int(h / f))
    out = np.zeros((4, h, w), np.uint8)
    for i in range(4):
        reproject(rgba[..., i], out[i], src_transform=grid.transform, src_crs=grid.crs,
                  dst_transform=dst_tr, dst_crs=merc,
                  resampling=Resampling.nearest if i == 3 else Resampling.bilinear)
    Image.fromarray(out.transpose(1, 2, 0), "RGBA").save(path, optimize=True)
    ml, mt = dst_tr.c, dst_tr.f
    mr, mb = ml + w * dst_tr.a, mt + h * dst_tr.e
    west, south, east, north = transform_bounds(merc, "EPSG:4326", ml, mb, mr, mt)
    return [[south, west], [north, east]]
