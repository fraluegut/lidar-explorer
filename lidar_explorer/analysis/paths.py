"""Caminos: los que marca el relieve LiDAR, clasificados frente a los actuales (OSM)
y a las fotos antiguas; y la máscara de obras recientes."""
from __future__ import annotations

import numpy as np
from pyproj import Transformer
from scipy import ndimage
from shapely.geometry import shape
from shapely.ops import transform as stransform, unary_union

from ..geo import Grid
from . import detect

# clase -> color, grosor (Leaflet)
CLASSES = {
    "actual": ("#ffd54f", 3),
    "antiguo (visible en foto antigua)": ("#ff7043", 4),
    "antiguo / perdido (solo en el relieve)": ("#d500f9", 4),
}


def _window(geom, grid: Grid, shape_hw):
    from rasterio.windows import from_bounds
    H, W = shape_hw
    win = from_bounds(*geom.bounds, transform=grid.transform)
    r0 = max(0, int(np.floor(win.row_off)))
    c0 = max(0, int(np.floor(win.col_off)))
    r1 = min(H, int(np.ceil(win.row_off + win.height)) + 1)
    c1 = min(W, int(np.ceil(win.col_off + win.width)) + 1)
    return r0, c0, r1, c1


def line_contrast(geom_utm, arr: np.ndarray, grid: Grid, sigma: float,
                  inner_m: float = 2.0, ring_m: tuple[float, float] = (6.0, 14.0)) -> float:
    """|media sobre la línea − media en bandas paralelas| / σ en ``arr``."""
    from affine import Affine
    from rasterio.features import geometry_mask

    core = geom_utm.buffer(max(inner_m, grid.res))
    outer = geom_utm.buffer(ring_m[1])
    hole = geom_utm.buffer(ring_m[0])
    r0, c0, r1, c1 = _window(outer, grid, arr.shape)
    if r1 <= r0 or c1 <= c0:
        return 0.0
    sh = (r1 - r0, c1 - c0)
    t = grid.transform @ Affine.translation(c0, r0)
    try:
        m = ~geometry_mask([core], sh, t)
        ring = ~geometry_mask([outer], sh, t) & geometry_mask([hole], sh, t)
    except ValueError:
        return 0.0
    if m.sum() < 3 or ring.sum() < 3:
        return 0.0
    sub = arr[r0:r1, c0:c1]
    return abs(float(sub[m].mean() - sub[ring].mean())) / max(sigma, 1e-6)


def classify(paths: list[dict], osm_paths: list[dict], grid: Grid,
             old_marks: dict[str, tuple[np.ndarray, int]], ogrid: Grid | None,
             near_m: float = 12.0, match_frac: float = 0.6, min_contrast: float = 1.2) -> None:
    """Pone ``clase``, ``color`` y ``weight`` a cada camino LiDAR (in situ).

    - actual: coincide con un camino/carretera de OSM en ≥ ``match_frac`` de su longitud.
    - antiguo visible: no está en OSM pero se distingue en una foto anterior a 1960.
    - antiguo / perdido: solo lo ve el relieve.
    ``old_marks``: capa → (mapa de marcas, año), en la rejilla ``ogrid``."""
    to_utm = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
    osm_buf = None
    if osm_paths:
        osm_buf = unary_union([stransform(to_utm, shape(f["geometry"])) for f in osm_paths]).buffer(near_m)
    sig = {lid: max(detect.robust_sigma(mk), 1e-6) for lid, (mk, _) in old_marks.items()}
    for f in paths:
        p = f["properties"]
        g = stransform(to_utm, shape(f["geometry"]))
        frac = g.intersection(osm_buf).length / g.length if osm_buf is not None and g.length else 0.0
        p["en_osm"] = f"{frac:.0%}"
        if frac >= match_frac:
            cls = "actual"
        else:
            best = (0.0, None)
            if ogrid is not None:
                for lid, (mk, year) in old_marks.items():
                    v = line_contrast(g, mk, ogrid, sig[lid])
                    if v > best[0]:
                        best = (v, year)
            if best[0] >= min_contrast:
                cls = "antiguo (visible en foto antigua)"
                p["visible_en"] = f"{best[1]} ({best[0]:.1f}σ)"
            else:
                cls = "antiguo / perdido (solo en el relieve)"
        p["clase"] = cls
        p["color"], p["weight"] = CLASSES[cls]


def recent_works_mask(old_rgb: np.ndarray, new_rgb: np.ndarray, valid: np.ndarray, res: float,
                      z_thr: float = 4.0, scale_m: float = 8.0, min_area_m2: float = 1000.0,
                      grow_m: float = 5.0) -> np.ndarray:
    """Zonas que cambiaron mucho entre la foto de corte y la actual (canteras, naves,
    balsas, desmontes): lo que el LiDAR vea ahí es posterior y no cuenta.

    Cambio de color (Lab) y de textura a escala de ``scale_m``, en z robusto sobre toda la
    zona (el campo cambia algo en todas partes con las cosechas); se quitan las franjas
    finas (lindes, orillas, sombras) y las manchas pequeñas. RGB en (bandas, filas, cols)."""
    from skimage import color, exposure

    A = np.moveaxis(old_rgb[:3], 0, -1).astype(np.float32) / 255.0
    B = np.moveaxis(new_rgb[:3], 0, -1).astype(np.float32) / 255.0
    if valid.sum() < 100:
        return np.zeros(valid.shape, bool)
    A[valid] = exposure.match_histograms(A[valid], B[valid], channel_axis=-1)
    la, lb = color.rgb2lab(A), color.rgb2lab(B)
    s = scale_m / res
    d = np.sqrt(sum((ndimage.gaussian_filter(la[..., i], s) - ndimage.gaussian_filter(lb[..., i], s)) ** 2
                    for i in range(3)))

    def tex(g):
        m = ndimage.gaussian_filter(g, s)
        return np.sqrt(np.clip(ndimage.gaussian_filter(g * g, s) - m * m, 0, None))

    t = np.abs(tex(la[..., 0]) - tex(lb[..., 0]))

    def z(x):
        med = np.median(x[valid])
        sg = 1.4826 * np.median(np.abs(x[valid] - med)) or (np.std(x[valid]) + 1e-6)
        return (x - med) / sg

    m = (np.maximum(z(d), z(t)) > z_thr) & valid
    m = ndimage.binary_opening(m, iterations=max(1, int(round(4 / res))))
    lab, n = ndimage.label(m)
    if not n:
        return m
    sizes = np.bincount(lab.ravel()) * res * res
    big = sizes >= min_area_m2
    big[0] = False
    return ndimage.binary_dilation(big[lab], iterations=max(1, int(round(grow_m / res))))


def pick_cutoff_layer(year: int, overlays: list[dict]) -> str | None:
    """La ortofoto más reciente que sea anterior o igual a ``year``."""
    cands = [o for o in overlays if o.get("kind") == "ortho" and o.get("year")
             and o["year"] <= year]
    return max(cands, key=lambda o: o["year"])["id"] if cands else None
