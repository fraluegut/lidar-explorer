"""Rasterización de nubes de puntos LiDAR (LAS/LAZ) a MDT y MDS."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import laspy
import numpy as np
from pyproj import CRS as PCRS, Transformer
from rasterio.crs import CRS

from ..geo import Grid, Raster, fill_gaps_smooth, fill_nodata

GROUND = 2
NOISE = (7, 18)
VEGETATION = (3, 4, 5)


def laz_crs(path: str | Path) -> CRS | None:
    """CRS declarado en la cabecera. Si no hay, None (PNOA usa EPSG:25829/30/31)."""
    try:
        with laspy.open(path) as f:
            c = f.header.parse_crs()
        if c is not None:
            epsg = c.to_epsg() or (c.sub_crs_list[0].to_epsg() if c.is_compound else None)
            if epsg:
                return CRS.from_epsg(epsg)
            return CRS.from_wkt(c.to_wkt())
    except Exception:
        pass
    return None


def _guess_crs_from_name(path: str | Path) -> CRS | None:
    # Ficheros PNOA: PNOA_2016_CLM_..._HU30.laz / ..._H29_...
    import re

    m = re.search(r"H(?:U)?(29|30|31)", Path(path).name.upper())
    return CRS.from_epsg(25800 + int(m.group(1))) if m else None


def load_laz_dtm(files: list[str | Path], grid: Grid,
                 progress: Callable[[str], None] = lambda m: None) -> Raster:
    if not files:
        raise ValueError("No se han indicado ficheros LAZ/LAS")
    H, W = grid.height, grid.width
    n_cells = H * W
    g_sum = np.zeros(n_cells, np.float64)
    g_cnt = np.zeros(n_cells, np.int64)
    a_min = np.full(n_cells, np.inf)
    a_max = np.full(n_cells, -np.inf)
    v_max = np.full(n_cells, -np.inf)   # copa más alta de vegetación (sin edificios)
    total = 0
    left, _, _, top = grid.bounds
    res = grid.res
    for p in files:
        src_crs = laz_crs(p) or _guess_crs_from_name(p) or grid.crs
        tr = None
        if PCRS.from_user_input(src_crs.to_wkt()) != PCRS.from_user_input(grid.crs.to_wkt()):
            tr = Transformer.from_crs(src_crs.to_wkt(), grid.crs.to_wkt(), always_xy=True)
        with laspy.open(p) as f:
            n_pts = f.header.point_count
            done = 0
            for chunk in f.chunk_iterator(2_000_000):
                done += len(chunk)
                progress(f"{Path(p).name}: {done / max(n_pts, 1):.0%}")
                x = np.asarray(chunk.x, dtype=np.float64)
                y = np.asarray(chunk.y, dtype=np.float64)
                z = np.asarray(chunk.z, dtype=np.float64)
                if tr is not None:
                    x, y = tr.transform(x, y)
                cls = np.asarray(chunk.classification)
                col = np.floor((x - left) / res).astype(np.int64)
                row = np.floor((top - y) / res).astype(np.int64)
                ok = (col >= 0) & (col < W) & (row >= 0) & (row < H) & ~np.isin(cls, NOISE)
                if not ok.any():
                    continue
                idx = row[ok] * W + col[ok]
                zz, cc = z[ok], cls[ok]
                total += idx.size
                np.minimum.at(a_min, idx, zz)
                np.maximum.at(a_max, idx, zz)
                vm = np.isin(cc, VEGETATION)
                if vm.any():
                    np.maximum.at(v_max, idx[vm], zz[vm])
                gm = cc == GROUND
                if gm.any():
                    g_sum += np.bincount(idx[gm], weights=zz[gm], minlength=n_cells)
                    g_cnt += np.bincount(idx[gm], minlength=n_cells)
    if total == 0:
        raise RuntimeError("Ningún punto LiDAR cae dentro de la zona seleccionada")
    progress(f"{total:,} puntos en la zona; interpolando huecos")
    if g_cnt.sum() > 0:
        dtm = np.where(g_cnt > 0, g_sum / np.maximum(g_cnt, 1), np.nan)
    else:  # nube sin clasificar: aproximación por mínimos
        dtm = np.where(np.isfinite(a_min), a_min, np.nan)
    dsm = np.where(np.isfinite(a_max), a_max, np.nan)
    dtm = dtm.reshape(H, W).astype(np.float32)
    empty = float(np.mean(~np.isfinite(dtm)))
    if empty > 0.15:
        progress(f"⚠ {empty:.0%} de celdas sin puntos de suelo a {res:g} m: "
                 "usa una resolución mayor para no inventar relieve")
    dtm = fill_gaps_smooth(dtm)
    dsm = fill_nodata(dsm.reshape(H, W).astype(np.float32))
    density = (g_cnt.reshape(H, W) / (res * res)).astype(np.float32)
    has_veg = np.isfinite(v_max)
    veg = None
    if has_veg.any():
        # altura de la vegetación sobre el suelo; 0 donde no hay puntos de vegetación
        veg = np.where(has_veg, v_max, -np.inf).reshape(H, W)
        veg = np.clip(veg - dtm, 0, None).astype(np.float32)
    return Raster(dtm, grid, meta={
        "source": f"LiDAR local ({len(files)} ficheros, {total:,} puntos)",
        "dsm": dsm, "ground_density": density, "empty_fraction": empty, "veg_height": veg,
    })
