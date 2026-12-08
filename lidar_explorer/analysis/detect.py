"""Detección automática de anomalías candidatas en el relieve y en imágenes.

Heurísticas transparentes (no "caja negra"): cada candidato lleva sus métricas
para que el usuario pueda filtrar y validar en campo.
"""
from __future__ import annotations

import numpy as np
from pyproj import Transformer
from scipy import ndimage
from shapely.geometry import MultiPoint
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


# ------------------------------------------------------------ recintos rectilíneos
def _merge_collinear(segs: list[dict], ang_tol: float, off_tol: float, gap_tol: float) -> list[dict]:
    """Une tramos casi colineales (mismo ángulo, sobre la misma recta, huecos cortos)."""
    segs = [dict(s) for s in segs]
    changed = True
    while changed:
        changed = False
        out: list[dict] = []
        while segs:
            a = segs.pop()
            i = 0
            while i < len(segs):
                b = segs[i]
                d_ang = abs((a["ang"] - b["ang"] + 90) % 180 - 90)
                if d_ang > ang_tol or a["sign"] != b["sign"]:
                    i += 1
                    continue
                u = np.array([np.cos(np.radians(a["ang"])), np.sin(np.radians(a["ang"]))])
                nrm = np.array([-u[1], u[0]])
                p0 = a["p0"]
                offs = [abs(float(np.dot(q - p0, nrm))) for q in (b["p0"], b["p1"])]
                if max(offs) > off_tol:
                    i += 1
                    continue
                ta = sorted([0.0, float(np.dot(a["p1"] - p0, u))])
                tb = sorted(float(np.dot(q - p0, u)) for q in (b["p0"], b["p1"]))
                gap = max(tb[0] - ta[1], ta[0] - tb[1], 0.0)
                if gap > gap_tol:
                    i += 1
                    continue
                t0, t1 = min(ta[0], tb[0]), max(ta[1], tb[1])
                la, lb = a["len"], b["len"]
                a = {"p0": p0 + u * t0, "p1": p0 + u * t1, "ang": a["ang"], "len": t1 - t0,
                     "width": (a["width"] * la + b["width"] * lb) / (la + lb), "sign": a["sign"]}
                segs.pop(i)
                changed = True
            out.append(a)
        segs = out
    return segs


def _line_intersection(a: dict, b: dict):
    d1, d2 = a["p1"] - a["p0"], b["p1"] - b["p0"]
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-9:
        return None
    t = ((b["p0"][0] - a["p0"][0]) * d2[1] - (b["p0"][1] - a["p0"][1]) * d2[0]) / den
    return a["p0"] + t * d1


def rectilinear_enclosures(lrm: np.ndarray, grid: Grid, *, min_side_m: float = 60.0,
                           max_side_m: float = 900.0, agger_width_m: float = 4.0,
                           k_sigma: float = 0.8, corner_gap_m: float = 45.0,
                           exclude: np.ndarray | None = None, halo_m: float = 15.0) -> list[dict]:
    """Recintos de lados rectos con esquinas en ángulo recto (campamentos, recintos).

    Estrategia de la detección visual de campamentos romanos con LiDAR (p. ej. El
    Barrito, Paniego 2021: cuadrado de 460 m, esquinas redondeadas, taludes de 8–10 m
    de ancho y pocos decímetros de alto, orientación ajena al parcelario):
      1. crestas (talud/agger) y surcos (foso) del LRM suavizado, umbral bajo porque son tenues;
      2. esqueleto + Hough probabilística → tramos rectos; se unen los colineales;
      3. esquinas: pares de tramos casi perpendiculares cuyos extremos se acercan
         (tolerancia amplia: esquinas redondeadas);
      4. la ANCHURA separa un talud (≥ ~4 m) de una linde o pared de parcela (1–2 m);
      5. las lindes estrechas dan la orientación del parcelario: el recinto que la sigue
         puntúa menos (lo más probable es que sea una parcela).
    """
    res = grid.res
    sm = ndimage.gaussian_filter(lrm, max(1.0, 2.0 / res))
    sig = robust_sigma(sm)
    fine = ndimage.gaussian_filter(lrm, 0.7)  # para medir anchuras sin ensancharlas
    fsig = robust_sigma(fine)
    # el LRM pone a cada lado de una cresta un «surco» falso (y al revés), más débil que
    # ella: se quita lo que no llega a la mitad de la estructura de signo contrario vecina
    size = 2 * max(1, int(halo_m / res)) + 1
    peak = {sg: ndimage.maximum_filter(np.clip(sm * sg, 0, None), size=size) for sg in (1, -1)}
    segs: list[dict] = []
    for sign in (1, -1):
        m = (sm * sign > k_sigma * sig) & (sm * sign > 0.5 * peak[-sign])
        if exclude is not None:
            m &= ~exclude
        m = ndimage.binary_opening(m, structure=morphology.disk(1))
        if not m.any():
            continue
        half = ndimage.distance_transform_edt(fine * sign > k_sigma * fsig) * res
        sk = morphology.skeletonize(m)
        lines = transform.probabilistic_hough_line(
            sk, threshold=10, line_length=max(5, int(min_side_m * 0.4 / res)),
            line_gap=max(2, int(12 / res)), rng=0)
        for (x0, y0), (x1, y1) in lines:
            n = max(2, int(np.hypot(x1 - x0, y1 - y0)))
            cc = np.clip(np.round(np.linspace(x0, x1, n)).astype(int), 0, m.shape[1] - 1)
            rr = np.clip(np.round(np.linspace(y0, y1, n)).astype(int), 0, m.shape[0] - 1)
            p0 = np.array([x0, y0], float) * res
            p1 = np.array([x1, y1], float) * res
            segs.append({"p0": p0, "p1": p1, "len": float(np.hypot(*(p1 - p0))),
                         "ang": float(np.degrees(np.arctan2(y1 - y0, x1 - x0)) % 180),
                         "width": float(2 * np.median(half[rr, cc])), "sign": sign})
    if not segs:
        return []
    segs = _merge_collinear(segs, ang_tol=4.0, off_tol=6.0, gap_tol=40.0)
    # orientación del parcelario: tramos estrechos (lindes, paredes), ángulo módulo 90
    narrow = [s for s in segs if s["width"] < agger_width_m * 0.6 and s["len"] >= 30]
    parcel_ang = None
    if sum(s["len"] for s in narrow) > 200:
        hist = np.zeros(90)
        for s in narrow:
            hist[int(s["ang"]) % 90] += s["len"]
        hist = ndimage.convolve1d(hist, np.ones(5), mode="wrap")
        parcel_ang = float(np.argmax(hist))
    # solo los tramos anchos (taludes, fosos) forman recintos; las lindes estrechas no
    long_ = [s for s in segs if min_side_m <= s["len"] <= max_side_m * 1.2
             and s["width"] >= agger_width_m * 0.75]
    # esquinas
    n = len(long_)
    adj: dict[int, set[int]] = {i: set() for i in range(n)}
    corners: dict[tuple[int, int], np.ndarray] = {}
    for i in range(n):
        for j in range(i + 1, n):
            a, b = long_[i], long_[j]
            if a["sign"] != b["sign"] or abs(abs(a["ang"] - b["ang"]) - 90) > 10:
                continue
            x = _line_intersection(a, b)
            if x is None:
                continue
            da = min(np.hypot(*(x - a["p0"])), np.hypot(*(x - a["p1"])))
            db = min(np.hypot(*(x - b["p0"])), np.hypot(*(x - b["p1"])))
            if da <= corner_gap_m and db <= corner_gap_m:
                adj[i].add(j)
                adj[j].add(i)
                corners[(i, j)] = x
    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    seen: set[int] = set()
    feats = []
    for i in range(n):
        if i in seen or not adj[i]:
            continue
        comp, stack = set(), [i]
        while stack:
            k = stack.pop()
            if k in comp:
                continue
            comp.add(k)
            stack.extend(adj[k] - comp)
        seen |= comp
        # un recinto tiene una sola orientación (módulo 90°): fuera lo que no encaja
        a90 = np.array([long_[k]["ang"] % 90 for k in comp])
        ref = float(np.degrees(np.angle(np.mean(np.exp(1j * np.radians(a90) * 4)))) / 4) % 90
        comp = {k for k in comp
                if abs((long_[k]["ang"] - ref + 45) % 90 - 45) <= 8}
        if len(comp) < 2:
            continue
        members = [long_[k] for k in comp]
        pts = [p for s in members for p in (s["p0"], s["p1"])]
        pts += [x for (a, b), x in corners.items() if a in comp and b in comp]
        pts = np.array(pts)
        ext = pts.max(0) - pts.min(0)
        if ext.max() > max_side_m * 1.5:
            continue
        hull = MultiPoint([tuple(p) for p in pts]).convex_hull
        if hull.geom_type != "Polygon" or hull.area < min_side_m ** 2 * 0.5:
            continue
        n_sides = min(len(members), 4)
        width = float(np.average([s["width"] for s in members], weights=[s["len"] for s in members]))
        width_f = float(np.clip((width - 2.0) / max(agger_width_m - 2.0, 0.5), 0, 1))
        ang = ref
        follows = None
        orient_f = 1.0
        if parcel_ang is not None:
            d = abs((ang - parcel_ang + 45) % 90 - 45)
            follows = d < 6
            orient_f = 0.5 if follows else 1.0
        # una «L» (2 lados) suele ser la esquina de una parcela; 3–4 lados ya es un recinto
        score = (0.15 + 0.85 * (n_sides - 1) / 3) * (0.35 + 0.65 * width_f) * orient_f
        hx, hy = np.asarray(hull.exterior.coords).T
        xs = grid.transform.c + hx
        ys = grid.transform.f - hy
        lon, lat = tr.transform(xs, ys)
        ring = [[round(float(a), 7), round(float(b), 7)] for a, b in zip(lon, lat)]
        props = {
            "origen": "LiDAR",
            "tipo": "recinto rectilíneo: posible campamento/recinto",
            "signo": "positivo" if sum(s["sign"] * s["len"] for s in members) > 0 else "negativo",
            "lados": len(members),
            "lado_max_m": round(max(s["len"] for s in members), 0),
            "anchura_talud_m": round(width, 1),
            "orientacion_deg": round(ang, 0),
            "area_m2": round(hull.area, 0),
            "score": round(score, 3),
        }
        if follows is not None:
            props["sigue_parcelario"] = "sí" if follows else "no"
        feats.append((hull, _feature(ring, props)))
    # sin duplicados: si dos recintos se solapan mucho, queda el de más puntuación
    feats.sort(key=lambda hf: (-hf[1]["properties"]["score"], -hf[0].area))
    kept: list = []
    for hull, f in feats:
        if all(hull.intersection(h).area < 0.5 * min(hull.area, h.area) for h, _ in kept):
            kept.append((hull, f))
    return [f for _, f in kept]


# ------------------------------------------------------------------- caminos
def _skeleton_lines(sk: np.ndarray):
    """Esqueleto (bool) → MultiLineString en coordenadas de píxel (x=col, y=fila)."""
    from shapely.geometry import MultiLineString
    from shapely.ops import linemerge

    rr, cc = np.nonzero(sk)
    idx = {(r, c) for r, c in zip(rr.tolist(), cc.tolist())}
    segs = []
    for r, c in idx:
        for dr, dc in ((0, 1), (1, 0), (1, 1), (1, -1)):
            if (r + dr, c + dc) in idx:
                # diagonal solo si no hay ya un camino en L (evita triángulos)
                if dr and dc and ((r + dr, c) in idx or (r, c + dc) in idx):
                    continue
                segs.append(((c, r), (c + dc, r + dr)))
    if not segs:
        return None
    return linemerge(MultiLineString(segs))


def linear_paths(lrm: np.ndarray, grid: Grid, *, min_len_m: float = 60.0,
                 width_m: tuple[float, float] = (1.5, 12.0), k_sigma: float = 1.5,
                 exclude: np.ndarray | None = None, halo_m: float = 15.0,
                 min_amp_m: float = 0.15) -> list[dict]:
    """Caminos en el relieve: franjas largas y estrechas, hundidas (camino hondo, cañada
    encajada) o elevadas (calzada, terraplén), que pueden curvarse.

    Devuelve líneas (eje del camino) con su longitud, anchura y si es hundido o elevado.
    La clase (actual / antiguo) la pone el análisis comparando con OSM y fotos antiguas."""
    res = grid.res
    sm = ndimage.gaussian_filter(lrm, max(1.0, 1.0 / res))
    sig = robust_sigma(sm)
    size = 2 * max(1, int(halo_m / res)) + 1
    peak = {sg: ndimage.maximum_filter(np.clip(sm * sg, 0, None), size=size) for sg in (1, -1)}
    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    feats = []
    for sign in (-1, 1):
        m = (sm * sign > k_sigma * sig) & (sm * sign > 0.5 * peak[-sign])
        if exclude is not None:
            m &= ~exclude
        m = ndimage.binary_opening(m, structure=morphology.disk(1))
        half = ndimage.distance_transform_edt(m) * res
        lab = measure.label(m, connectivity=2)
        for rp in measure.regionprops(lab):
            if rp.area * res * res < min_len_m * width_m[0]:
                continue
            r0, c0, r1, c1 = rp.bbox
            sub = rp.image
            sk = morphology.skeletonize(sub)
            n_sk = int(sk.sum())
            length = n_sk * res
            if length < min_len_m:
                continue
            width = float(2 * np.median(half[r0:r1, c0:c1][sk]))
            if not (width_m[0] <= width <= width_m[1]):
                continue
            # alargado: mucho más largo que ancho (no una mancha con esqueleto ramificado)
            if length < 6 * width or rp.area * res * res > 1.6 * length * width:
                continue
            ml = _skeleton_lines(sk)
            if ml is None:
                continue
            ml = ml.simplify(1.5)
            lines = list(getattr(ml, "geoms", [ml]))
            # un camino es una línea con pocas ramas; el ruido conectado es una red
            if len(lines) > 1 + length / 80:
                continue
            if float(np.median(np.abs(sm[r0:r1, c0:c1][sk]))) < max(2.5 * sig, min_amp_m * 0.5):
                continue
            coords = []
            for ln in lines:
                if ln.length * res < 10:
                    continue
                xs = grid.transform.c + (np.asarray(ln.coords)[:, 0] + c0 + 0.5) * res
                ys = grid.transform.f - (np.asarray(ln.coords)[:, 1] + r0 + 0.5) * res
                lon, lat = tr.transform(xs, ys)
                coords.append([[round(float(a), 7), round(float(b), 7)] for a, b in zip(lon, lat)])
            if not coords:
                continue
            amp = float(np.max(np.abs(lrm[r0:r1, c0:c1][sub])))
            feats.append({"type": "Feature",
                          "geometry": {"type": "MultiLineString", "coordinates": coords},
                          "properties": {"origen": "LiDAR",
                                         "perfil": "hundido" if sign < 0 else "elevado",
                                         "longitud_m": round(length, 0),
                                         "anchura_m": round(width, 1),
                                         "amplitud_m": round(amp, 2)}})
    return feats
