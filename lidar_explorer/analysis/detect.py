"""Detección automática de anomalías candidatas en el relieve y en imágenes.

Heurísticas transparentes (no "caja negra"): cada candidato lleva sus métricas
para que el usuario pueda filtrar y validar en campo.
"""
from __future__ import annotations

import numpy as np
from pyproj import Transformer
from scipy import ndimage
from skimage import feature, measure, morphology, transform

from ..geo import Grid


def robust_sigma(a: np.ndarray) -> float:
    v = a[np.isfinite(a)]
    med = np.median(v)
    return float(1.4826 * np.median(np.abs(v - med))) or float(np.std(v)) or 1e-6


def _polygon_lonlat(mask: np.ndarray, offset: tuple[int, int], grid: Grid,
                    tr: Transformer, tol_px: float = 0.8) -> list[list[float]] | None:
    padded = np.pad(mask.astype(np.uint8), 1)
    contours = measure.find_contours(padded, 0.5)
    if not contours:
        return None
    c = max(contours, key=len)
    c = measure.approximate_polygon(c, tolerance=tol_px)
    if len(c) < 4:
        return None
    rows = c[:, 0] - 1 + offset[0] + 0.5
    cols = c[:, 1] - 1 + offset[1] + 0.5
    xs = grid.transform.c + cols * grid.res
    ys = grid.transform.f - rows * grid.res
    lon, lat = tr.transform(xs, ys)
    ring = [[round(float(a), 7), round(float(b), 7)] for a, b in zip(lon, lat)]
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def _feature(ring, props) -> dict:
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": props}


def classify_shape(area_px: float, perimeter_px: float, major: float, minor: float,
                   extent: float, positive: bool) -> tuple[str, float, float]:
    circ = min(1.0, float(4 * np.pi * area_px / max(perimeter_px, 1) ** 2))
    elong = float(major / max(minor, 1e-6))
    if elong >= 3.0:
        kind = "lineal: muro/terraplén/camino elevado" if positive else "lineal: zanja/foso/camino hundido"
    elif circ >= 0.65 and elong < 1.6:
        kind = "circular: túmulo/montículo" if positive else "circular: hoyo/fosa/pozo/cata"
    elif extent >= 0.8 and elong < 3:
        kind = "rectangular: posible estructura" if positive else "rectangular: posible recinto excavado"
    else:
        kind = "irregular: montículo" if positive else "irregular: depresión"
    return kind, circ, elong


def relief_anomalies(lrm: np.ndarray, grid: Grid, *, k_sigma: float = 2.5,
                     min_area_m2: float = 20.0, max_area_m2: float = 20000.0,
                     slope_deg: np.ndarray | None = None, max_slope: float = 35.0,
                     min_amp_m: float = 0.15, border_m: float = 15.0) -> list[dict]:
    """Segmenta zonas sobre/bajo-elevadas del LRM y las caracteriza.

    ``border_m``: franja del borde (≈ radio del LRM) donde el filtro no tiene vecinos a
    un lado y fabrica falsos muros/zanjas; lo que la toque se ignora."""
    res = grid.res
    sig = robust_sigma(lrm)
    min_px = max(3, int(min_area_m2 / res ** 2))
    max_px = int(max_area_m2 / res ** 2)
    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    feats = []
    smooth = ndimage.gaussian_filter(lrm, 0.7)
    for positive in (True, False):
        m = smooth > k_sigma * sig if positive else smooth < -k_sigma * sig
        if slope_deg is not None:
            m &= slope_deg < max_slope  # evitar taludes / escarpes naturales
        m = ndimage.binary_opening(m, structure=morphology.disk(1))
        lab = measure.label(m, connectivity=2)
        b = int(np.ceil(border_m / res))
        H, W = lrm.shape
        for rp in measure.regionprops(lab, intensity_image=lrm):
            if rp.area < min_px or rp.area > max_px:
                continue
            r0, c0, r1, c1 = rp.bbox
            if b and (r0 < b or c0 < b or r1 > H - b or c1 > W - b):
                continue
            r0, c0, r1, c1 = rp.bbox
            vals = lrm[r0:r1, c0:c1][rp.image]
            amp = float(np.max(vals) if positive else -np.min(vals))
            if amp < min_amp_m:  # por debajo del ruido vertical del LiDAR (~10–15 cm)
                continue
            kind, circ, elong = classify_shape(
                rp.area, rp.perimeter, rp.axis_major_length, rp.axis_minor_length,
                rp.extent, positive)
            ring = _polygon_lonlat(rp.image, (r0, c0), grid, tr)
            if ring is None:
                continue
            regularity = max(circ, min(elong / 6, 1.0), rp.extent if rp.extent > 0.8 else 0)
            score = float(np.clip((amp / sig) / 6, 0, 1) * 0.6 + regularity * 0.4)
            length_m = rp.axis_major_length * res
            if elong >= 3.0 and length_m > 150:
                # terraplenes de vía/carretera, linderos y acequias: largos y rectos
                kind += " (largo: probable infraestructura o linde)"
                score *= 0.4
            feats.append(_feature(ring, {
                "origen": "LiDAR",
                "tipo": kind,
                "signo": "positivo" if positive else "negativo",
                "area_m2": round(rp.area * res ** 2, 1),
                "amplitud_m": round(amp, 2),
                "circularidad": round(circ, 2),
                "elongacion": round(elong, 2),
                "orientacion_deg": round(float(np.degrees(rp.orientation)) % 180, 0),
                "score": round(score, 3),
            }))
    return feats


def ring_structures(lrm: np.ndarray, grid: Grid, *, radii_m=(6, 60), max_rings: int = 15,
                    threshold: float = 0.55) -> list[dict]:
    """Recintos/círculos (fosos anulares, castros, túmulos con foso) por transformada de Hough."""
    res = grid.res
    rmin = max(3, int(radii_m[0] / res))
    rmax = int(radii_m[1] / res)
    if rmax <= rmin + 2:
        return []
    scale = 1.0
    work = lrm
    # Para rejillas grandes reducimos para que Hough sea viable
    if max(lrm.shape) > 800:
        scale = 800 / max(lrm.shape)
        work = transform.rescale(lrm, scale, anti_aliasing=True, preserve_range=True)
        rmin, rmax = max(3, int(rmin * scale)), max(int(rmin * scale) + 3, int(rmax * scale))
    sig = robust_sigma(work)
    edges = feature.canny(np.clip(work / (3 * sig), -1, 1), sigma=1.5)
    radii = np.arange(rmin, rmax + 1, max(1, (rmax - rmin) // 15))
    acc = transform.hough_circle(edges, radii)
    accums, cx, cy, rr = transform.hough_circle_peaks(
        acc, radii, total_num_peaks=max_rings * 3, threshold=threshold,
        min_xdistance=rmin, min_ydistance=rmin)
    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    out = []
    for a, x, y, r in zip(accums, cx, cy, rr):
        if len(out) >= max_rings:
            break
        x, y, r = x / scale, y / scale, r / scale
        ang = np.linspace(0, 2 * np.pi, 33)
        xs = grid.transform.c + (x + 0.5 + r * np.cos(ang)) * res
        ys = grid.transform.f - (y + 0.5 + r * np.sin(ang)) * res
        lon, lat = tr.transform(xs, ys)
        ring = [[round(float(p), 7), round(float(q), 7)] for p, q in zip(lon, lat)]
        out.append(_feature(ring, {
            "origen": "LiDAR",
            "tipo": "anillo: recinto/foso circular",
            "radio_m": round(float(r * res), 1),
            "area_m2": round(float(np.pi * (r * res) ** 2), 1),
            "score": round(float(a), 3),
        }))
    return out


def regions_from_map(score_map: np.ndarray, grid: Grid, *, threshold: float, origin: str,
                     kind: str, min_area_m2: float = 50.0, extra: dict | None = None,
                     max_regions: int = 40) -> list[dict]:
    """Convierte un mapa continuo (p. ej. de cambio) en polígonos candidatos."""
    res = grid.res
    m = score_map > threshold
    m = ndimage.binary_opening(m, structure=morphology.disk(1))
    lab = measure.label(m)
    sizes = np.bincount(lab.ravel())
    small = sizes < max(3, int(min_area_m2 / res ** 2))
    small[0] = True
    m = ~small[lab]
    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    feats = []
    for rp in sorted(measure.regionprops(measure.label(m), intensity_image=score_map),
                     key=lambda r: -r.intensity_mean * r.area)[:max_regions]:
        ring = _polygon_lonlat(rp.image, rp.bbox[:2], grid, tr, tol_px=1.5)
        if ring is None:
            continue
        props = {"origen": origin, "tipo": kind, "area_m2": round(rp.area * res ** 2, 1),
                 "score": round(float(rp.intensity_mean), 3)}
        props.update(extra or {})
        feats.append(_feature(ring, props))
    return feats


def mask_fraction(feats: list[dict], mask: np.ndarray, grid: Grid) -> list[float]:
    """Fracción de cada polígono (lon/lat) que cae dentro de ``mask`` (rejilla ``grid``)."""
    from affine import Affine
    from rasterio.features import geometry_mask
    from rasterio.windows import from_bounds
    from shapely.geometry import shape
    from shapely.ops import transform as stransform

    tr = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
    H, W = mask.shape
    out = []
    for f in feats:
        geom = stransform(tr, shape(f["geometry"]))
        win = from_bounds(*geom.bounds, transform=grid.transform)
        r0 = max(0, int(np.floor(win.row_off)))
        c0 = max(0, int(np.floor(win.col_off)))
        r1 = min(H, int(np.ceil(win.row_off + win.height)) + 1)
        c1 = min(W, int(np.ceil(win.col_off + win.width)) + 1)
        if r1 <= r0 or c1 <= c0:
            out.append(0.0)
            continue
        try:
            inside = ~geometry_mask([geom], (r1 - r0, c1 - c0),
                                    grid.transform @ Affine.translation(c0, r0), all_touched=True)
        except ValueError:
            out.append(0.0)
            continue
        out.append(float(mask[r0:r1, c0:c1][inside].mean()) if inside.any() else 0.0)
    return out
