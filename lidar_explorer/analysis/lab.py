"""Pila de datos para el «Estudio de relieve» del visor.

El visor recalcula en la GPU (WebGL) sombreados, pendiente y mezclas en vivo, así que
necesita los valores reales (no PNG ya coloreados). Aquí se reproyectan a Web Mercator
el MDT y los productos caros de calcular (LRM a varios radios, SVF, aperturas) y las
fotos aéreas, todos con la misma extensión.

Cada capa escalar se guarda como PNG RGBA de 8 bits con el valor cuantizado a 16 bits:
R = byte alto, G = byte bajo, B = 255 si hay dato / 0 si no, A = 255. El visor lo
decodifica con ``lo + (R·256 + G) / 65535 · (hi - lo)``. Así se carga como una imagen
normal (sin XHR a file://) y sin pérdidas.

Se construye a partir de ``raster/*.tif`` de un resultado, de modo que también sirve
para resultados generados antes de existir el estudio.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds

from .. import config
from ..geo import Raster
from . import terrain

LAB_VERSION = 1
MAX_PX = 4096
LRM_RADII_M = (5, 10, 15, 25, 50)
MERC = CRS.from_epsg(3857)


def _merc_frame(grid, max_px: int = MAX_PX):
    """Extensión Web Mercator de la rejilla y tamaño en píxeles (≈ resolución nativa)."""
    l, b, r, t = grid.bounds
    tr, w, h = calculate_default_transform(grid.crs, MERC, grid.width, grid.height, l, b, r, t)
    ext = (tr.c, tr.f + h * tr.e, tr.c + w * tr.a, tr.f)
    if max(w, h) > max_px:
        f = max(w, h) / max_px
        w, h = max(1, int(w / f)), max(1, int(h / f))
    return ext, w, h


def _warp(arr: np.ndarray, grid, ext, w: int, h: int, resampling=Resampling.bilinear,
          nodata=np.nan) -> np.ndarray:
    dst = np.full((h, w), nodata, np.float32)
    reproject(arr.astype(np.float32), dst, src_transform=grid.transform, src_crs=grid.crs,
              src_nodata=nodata, dst_transform=from_bounds(*ext, w, h), dst_crs=MERC,
              dst_nodata=nodata, resampling=resampling)
    return dst


def _encode(a: np.ndarray, path: Path) -> dict:
    valid = np.isfinite(a)
    v = a[valid]
    if v.size == 0:
        lo, hi = 0.0, 1.0
    else:
        lo, hi = float(v.min()), float(v.max())
        if hi - lo < 1e-6:
            hi = lo + 1e-3
    q = np.zeros(a.shape, np.uint16)
    q[valid] = np.round((a[valid] - lo) / (hi - lo) * 65535).astype(np.uint16)
    rgba = np.zeros(a.shape + (4,), np.uint8)
    rgba[..., 0] = q >> 8
    rgba[..., 1] = q & 255
    rgba[..., 2] = np.where(valid, 255, 0)
    rgba[..., 3] = 255
    Image.fromarray(rgba, "RGBA").save(path, optimize=False, compress_level=6)
    stats = {"lo": lo, "hi": hi}
    if v.size:
        p = np.percentile(v, [1, 2, 50, 98, 99])
        stats.update(p1=float(p[0]), p2=float(p[1]), p50=float(p[2]), p98=float(p[3]),
                     p99=float(p[4]), a98=float(np.percentile(np.abs(v - p[2]), 98)))
    return stats


def build_lab(folder: str | Path, progress=print, force: bool = False) -> dict | None:
    """Genera ``web/lab/`` y ``web/lab/lab.json`` desde ``raster/``. Devuelve el JSON."""
    folder = Path(folder)
    rdir = folder / "raster"
    ldir = folder / "web" / "lab"
    meta_p = ldir / "lab.json"
    if meta_p.exists() and not force:
        meta = json.loads(meta_p.read_text())
        if meta.get("version") == LAB_VERSION:
            return meta
    if not (rdir / "dem.tif").exists():
        return None
    ldir.mkdir(parents=True, exist_ok=True)
    progress("Estudio de relieve: preparando datos")

    dem_r = Raster.load(rdir / "dem.tif")
    grid = dem_r.grid
    res = grid.res
    dem = dem_r.data.astype(np.float32)
    if dem_r.nodata is not None and not np.isnan(dem_r.nodata):
        dem[dem == dem_r.nodata] = np.nan
    if terrain.quantization(dem) > 0.08:
        dem = terrain.dequantize(dem, res)

    ext, w, h = _merc_frame(grid)
    ml, mb, mr, mt = ext
    west, south, east, north = transform_bounds(MERC, "EPSG:4326", ml, mb, mr, mt)
    lat_c = (south + north) / 2
    cell_m = (mr - ml) / w * math.cos(math.radians(lat_c))  # metros reales por píxel

    layers: dict[str, dict] = {}

    def put(lid: str, arr: np.ndarray, src_grid=grid, **extra):
        m = _warp(arr, src_grid, ext, w, h)
        st = _encode(m, ldir / f"{lid}.png")
        layers[lid] = {"file": f"{lid}.png", **st, **extra}

    put("dem", dem)
    filled = np.where(np.isfinite(dem), dem, np.nanmedian(dem))
    radii = [r for r in LRM_RADII_M if r / res >= 1.5]
    for r in radii:
        progress(f"Estudio de relieve: LRM r={r} m")
        lrm = terrain.local_relief_model(filled, res, r)
        lrm[~np.isfinite(dem)] = np.nan
        put(f"lrm{r}", lrm, radius=r)
    for lid in ("svf", "openpos", "openneg", "chm"):
        p = rdir / f"{lid}.tif"
        if p.exists():
            rr = Raster.load(p)
            put(lid, rr.data.astype(np.float32), rr.grid)

    photos = []
    for pid in [config.REFERENCE_ORTHO] + [o["id"] for o in config.OVERLAYS
                                         if o["kind"] == "ortho" and o["id"] != config.REFERENCE_ORTHO]:
        p = rdir / f"{pid}.tif"
        if not p.exists():
            continue
        progress(f"Estudio de relieve: foto {pid}")
        rr = Raster.load(p)
        data = rr.data if rr.data.ndim == 3 else rr.data[None]
        scale = res / rr.grid.res  # la foto suele ser más fina que el MDT
        pw, ph = int(round(w * scale)), int(round(h * scale))
        if max(pw, ph) > MAX_PX:
            k = MAX_PX / max(pw, ph)
            pw, ph = int(pw * k), int(ph * k)
        bands = []
        for b in range(min(3, data.shape[0])):
            bands.append(_warp(data[b].astype(np.float32), rr.grid, ext, pw, ph, nodata=-1))
        rgb = np.stack(bands + [bands[-1]] * (3 - len(bands)), -1)
        valid = (rgb >= 0).all(-1) & (rgb.sum(-1) > 0)
        rgba = np.dstack([np.clip(rgb, 0, 255).astype(np.uint8),
                          np.where(valid, 255, 0).astype(np.uint8)])
        Image.fromarray(rgba, "RGBA").save(ldir / f"foto_{pid}.png", compress_level=6)
        name = config.OVERLAY_BY_ID.get(pid, {}).get("name", pid)
        photos.append({"id": pid, "name": name, "file": f"foto_{pid}.png", "width": pw, "height": ph})

    meta = {
        "version": LAB_VERSION,
        "width": w, "height": h,
        "bounds": [[south, west], [north, east]],
        "merc": [ml, mb, mr, mt],
        "cell_m": cell_m,
        "res_m": res,
        "lrm_radii": radii,
        "layers": layers,
        "photos": photos,
    }
    meta_p.write_text(json.dumps(meta, indent=1))
    progress(f"Estudio de relieve listo: {w}x{h} px, {cell_m:.2f} m/px")
    return meta


def decode_png(path: str | Path, lo: float, hi: float) -> np.ndarray:
    """Inverso de _encode (para pruebas)."""
    a = np.asarray(Image.open(path).convert("RGBA")).astype(np.float64)
    v = lo + (a[..., 0] * 256 + a[..., 1]) / 65535 * (hi - lo)
    v[a[..., 2] < 128] = np.nan
    return v.astype(np.float32)


def save_export(folder: str | Path, name: str, png: bytes) -> Path:
    """Guarda una captura del estudio (PNG de toda la extensión) con world file y .prj
    (EPSG:3857), lista para abrir en QGIS."""
    folder = Path(folder)
    meta = json.loads((folder / "web" / "lab" / "lab.json").read_text())
    out = folder / "exportados"
    out.mkdir(exist_ok=True)
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:60] or "estudio"
    p = out / f"{slug}.png"
    i = 2
    while p.exists():
        p = out / f"{slug}_{i}.png"
        i += 1
    p.write_bytes(png)
    w, h = Image.open(p).size
    ml, mb, mr, mt = meta["merc"]
    sx, sy = (mr - ml) / w, (mt - mb) / h
    p.with_suffix(".pgw").write_text(
        f"{sx:.10f}\n0\n0\n{-sy:.10f}\n{ml + sx / 2:.6f}\n{mt - sy / 2:.6f}\n")
    p.with_suffix(".prj").write_text(MERC.to_wkt())
    return p
