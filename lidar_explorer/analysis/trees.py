"""Árboles: uno a uno en el LiDAR, como copas oscuras en las fotos antiguas, su historia
(viejo / desaparecido / reciente), plantaciones regulares y alineaciones (lindes y caminos
que sobreviven como filas de árboles)."""
from __future__ import annotations

import numpy as np
from pyproj import Transformer
from scipy import ndimage
from scipy.spatial import cKDTree
from skimage import feature, measure, segmentation

from ..geo import Grid
from . import detect

COLORS = {
    "viejo": "#1b5e20",
    "desaparecido": "#ff6d00",
    "reciente": "#aed581",
    "plantación": "#cddc39",
    "alineación antigua": "#00e5ff",
    "alineación junto a camino actual": "#80deea",
    "alineación sin datar": "#b0bec5",
}


def _xy(grid: Grid, rows, cols):
    rows = np.asarray(rows, float)
    cols = np.asarray(cols, float)
    return (grid.transform.c + (cols + 0.5) * grid.res,
            grid.transform.f - (rows + 0.5) * grid.res)


def lidar_trees(veg_h: np.ndarray, grid: Grid, min_h: float = 2.0,
                min_crown_m: float = 1.5) -> dict:
    """Copas individuales: máximos locales de la altura de vegetación y su copa por
    cuenca (watershed). Devuelve arrays x, y (UTM), h (m), d (diámetro de copa, m)."""
    res = grid.res
    sm = ndimage.gaussian_filter(veg_h, max(0.5, 0.7 / res))
    pk = feature.peak_local_max(sm, min_distance=max(1, int(round(1.5 / res))),
                                threshold_abs=min_h, exclude_border=False)
    empty = {k: np.zeros(0) for k in ("x", "y", "h", "d")}
    if not len(pk):
        return empty
    markers = np.zeros(sm.shape, np.int32)
    markers[pk[:, 0], pk[:, 1]] = np.arange(1, len(pk) + 1)
    crowns = segmentation.watershed(-sm, markers, mask=sm > 1.0)
    area = np.bincount(crowns.ravel(), minlength=len(pk) + 1)[1:] * res * res
    d = 2 * np.sqrt(area / np.pi)
    keep = d >= min_crown_m
    x, y = _xy(grid, pk[keep, 0], pk[keep, 1])
    return {"x": x, "y": y, "h": sm[pk[keep, 0], pk[keep, 1]].astype(float), "d": d[keep]}


def photo_trees(gray: np.ndarray, valid: np.ndarray, grid: Grid,
                radii_m=(1.5, 2.5, 4.0, 6.0), z_min: float = 4.0) -> dict:
    """Copas en una foto: manchas oscuras, compactas y redondeadas de 3–12 m (diferencia
    de gaussianas a varias escalas, en z robusto). Devuelve x, y, r (radio, m), z."""
    res = grid.res
    g = np.where(valid, gray, np.median(gray[valid]) if valid.any() else 0).astype(np.float32)
    best = np.zeros_like(g)
    best_r = np.zeros_like(g)
    for r in radii_m:
        s = max(0.6, r / res / np.sqrt(2))
        dog = ndimage.gaussian_filter(g, 3 * s) - ndimage.gaussian_filter(g, s)  # >0: mancha oscura
        sig = detect.robust_sigma(dog[valid]) if valid.any() else 1.0
        z = dog / max(sig, 1e-6)
        upd = z > best
        best[upd] = z[upd]
        best_r[upd] = r
    best[~valid] = 0
    pk = feature.peak_local_max(best, min_distance=max(1, int(round(2.5 / res))),
                                threshold_abs=z_min, exclude_border=False)
    if not len(pk):
        return {k: np.zeros(0) for k in ("x", "y", "r", "z")}
    # además más oscura que su entorno en valor absoluto (no solo textura del campo)
    bg = ndimage.gaussian_filter(g, 8 / res)
    dark = (bg - g)[pk[:, 0], pk[:, 1]] > 0.08
    pk = pk[dark]
    x, y = _xy(grid, pk[:, 0], pk[:, 1])
    return {"x": x, "y": y, "r": best_r[pk[:, 0], pk[:, 1]].astype(float),
            "z": best[pk[:, 0], pk[:, 1]].astype(float)}


def crown_mask(pts: dict, grid: Grid, grow_m: float = 1.0) -> np.ndarray:
    """Máscara de las copas detectadas en una foto (para no tomarlas por marcas)."""
    m = np.zeros((grid.height, grid.width), bool)
    if not len(pts["x"]):
        return m
    cols = ((pts["x"] - grid.transform.c) / grid.res).astype(int)
    rows = ((grid.transform.f - pts["y"]) / grid.res).astype(int)
    rr, cc = np.mgrid[-8:9, -8:9]
    for r0, c0, rad in zip(rows, cols, pts["r"]):
        rp = (rad + grow_m) / grid.res
        sel = rr ** 2 + cc ** 2 <= rp ** 2
        R, C = r0 + rr[sel], c0 + cc[sel]
        ok = (R >= 0) & (R < m.shape[0]) & (C >= 0) & (C < m.shape[1])
        m[R[ok], C[ok]] = True
    return m


def canopy_darkness(gray: np.ndarray, valid: np.ndarray, res: float) -> np.ndarray:
    """Masa arbolada en una foto en B/N: zonas oscuras a escala de copas (≈ 6 m), en z
    robusto respecto a la zona. En el vuelo de 1956 el bosque cerrado no deja ver copas
    sueltas, pero sí una mancha oscura continua."""
    g = np.where(valid, gray, np.median(gray[valid]) if valid.any() else 0)
    sm = ndimage.gaussian_filter(g, 3 / res)
    med = np.median(sm[valid])
    sig = detect.robust_sigma(sm[valid])
    z = (med - sm) / max(sig, 1e-6)
    z[~valid] = 0
    return z.astype(np.float32)


def photo_evidence(gray: np.ndarray, valid: np.ndarray, grid: Grid,
                   mass_z: float = 1.0) -> dict:
    """Copas sueltas de una foto y, para los árboles de hoy, si caen en masa arbolada."""
    pts = photo_trees(gray, valid, grid)
    z = canopy_darkness(gray, valid, grid.res)

    def mass(x, y):
        c = ((np.asarray(x) - grid.transform.c) / grid.res).astype(int)
        r = ((grid.transform.f - np.asarray(y)) / grid.res).astype(int)
        ok = (r >= 0) & (r < z.shape[0]) & (c >= 0) & (c < z.shape[1])
        out = np.zeros(len(c), bool)
        out[ok] = z[r[ok], c[ok]] > mass_z
        return out

    pts["mass"] = mass
    return pts


def history(now: dict, photos: dict[int, dict], old_year: int = 1960,
            match_m: float = 5.0) -> tuple[list[str], list[str], dict]:
    """Cruza los árboles de hoy (LiDAR) con los de cada foto (año → puntos).

    Devuelve la clase de cada árbol de hoy («viejo» si ya estaba antes de ``old_year``,
    si no «reciente»), los años en que se ve, y los árboles de fotos antiguas que ya no
    están («desaparecido»): x, y, r, año."""
    n = len(now["x"])
    seen = [[] for _ in range(n)]
    gone = {"x": [], "y": [], "r": [], "year": []}
    tree_now = cKDTree(np.c_[now["x"], now["y"]]) if n else None
    for year, pts in sorted(photos.items()):
        if not len(pts["x"]):
            continue
        P = np.c_[pts["x"], pts["y"]]
        if n:
            tp = cKDTree(P)
            dist, _ = tp.query(np.c_[now["x"], now["y"]], distance_upper_bound=match_m)
            hit = np.isfinite(dist)
            mass = pts.get("mass")   # en masa oscura de esa foto aunque no se vea la copa suelta
            if mass is not None:
                hit |= mass(now["x"], now["y"])
            for i in np.nonzero(hit)[0]:
                seen[i].append(year)
        if year < old_year:
            if n:
                dn, _ = tree_now.query(P, distance_upper_bound=match_m + 2)
                lost = ~np.isfinite(dn)
            else:
                lost = np.ones(len(P), bool)
            gone["x"] += pts["x"][lost].tolist()
            gone["y"] += pts["y"][lost].tolist()
            gone["r"] += pts["r"][lost].tolist()
            gone["year"] += [year] * int(lost.sum())
    cls = ["viejo" if any(y < old_year for y in s) else "reciente" for s in seen]
    years = [", ".join(str(y) for y in s) for s in seen]
    return cls, years, {k: np.asarray(v) for k, v in gone.items()}


def plantations(x: np.ndarray, y: np.ndarray, min_trees: int = 40,
                max_cv: float = 0.22) -> tuple[np.ndarray, list]:
    """Plantaciones regulares (olivar, frutal, chopera): los vecinos más cercanos están
    a distancias casi iguales. Devuelve (máscara por árbol, polígonos UTM)."""
    n = len(x)
    if n < min_trees:
        return np.zeros(n, bool), []
    P = np.c_[x, y]
    kd = cKDTree(P)
    d, nb = kd.query(P, k=5)
    d, nb = d[:, 1:], nb[:, 1:]
    cv = d.std(1) / np.maximum(d.mean(1), 1e-6)
    # rejilla: los vecinos están en dos direcciones perpendiculares (ángulo × 4 coincide);
    # en un bosque natural las distancias pueden ser parecidas, las direcciones no
    v = P[nb] - P[:, None, :]
    ang = np.arctan2(v[..., 1], v[..., 0]) * 4
    ca, sa = np.cos(ang).mean(1), np.sin(ang).mean(1)
    # coherencia con los vecinos: misma orientación de rejilla en el entorno
    _, nb15 = kd.query(P, k=min(16, n))
    R = np.hypot(ca[nb15].mean(1), sa[nb15].mean(1))
    cvm = cv[nb15].mean(1)
    reg = (R > 0.6) & (cvm < max_cv + 0.08) & (d.mean(1) < 15)
    # zonas: celdas de 10 m con árboles regulares, unidas
    cell = 10.0
    x0, y0 = x.min(), y.min()
    ci = ((x - x0) // cell).astype(int)
    ri = ((y - y0) // cell).astype(int)
    g = np.zeros((ri.max() + 3, ci.max() + 3), int)
    np.add.at(g, (ri[reg] + 1, ci[reg] + 1), 1)
    zone = ndimage.binary_closing(g > 0, iterations=2)
    lab, nl = ndimage.label(zone)
    tlab = lab[ri + 1, ci + 1]
    counts = np.bincount(tlab[reg], minlength=nl + 1)
    from shapely.geometry import MultiPoint
    in_pl = np.zeros(n, bool)
    polys = []
    for k in range(1, nl + 1):
        if counts[k] < min_trees:
            continue
        sel = (tlab == k) & reg
        in_pl |= tlab == k
        # contorno ceñido a los árboles (no la envolvente: abarcaría campos enteros)
        sp = float(np.median(d[sel, 0]))
        polys.append(MultiPoint(P[sel]).buffer(sp * 1.2).buffer(-sp * 0.6).simplify(2))
    return in_pl, polys


def alignments(x: np.ndarray, y: np.ndarray, *, min_n: int = 5, min_len: float = 60.0,
               tol: float = 2.5, max_gap: float = 20.0, max_lines: int = 300,
               context: tuple[np.ndarray, np.ndarray] | None = None) -> list[dict]:
    """Filas de árboles (Hough sobre los puntos, voraz): ≥ ``min_n`` árboles a ±``tol`` m de
    una recta, sin huecos de más de ``max_gap`` m. Devuelve índices y extremos (UTM)."""
    n = len(x)
    if n < min_n:
        return []
    cx, cy = x.mean(), y.mean()
    X, Y = x - cx, y - cy
    th = np.deg2rad(np.arange(0, 180, 2.0))
    rho = X[:, None] * np.cos(th)[None] + Y[:, None] * np.sin(th)[None]
    rb = np.floor(rho / (2 * tol)).astype(np.int64)
    cands = []
    for j in range(len(th)):
        u, c = np.unique(rb[:, j], return_counts=True)
        for b, k in zip(u[c >= min_n], c[c >= min_n]):
            cands.append((int(k), j, int(b)))
    cands.sort(reverse=True)
    used = np.zeros(n, bool)
    out = []
    # las bandas laterales se cuentan con todos los árboles (también bosque y plantaciones)
    CX, CY = (context[0] - cx, context[1] - cy) if context is not None else (X, Y)
    kd = cKDTree(np.c_[CX, CY])
    for _, j, b in cands[:5000]:
        rc = (b + 0.5) * 2 * tol
        idx = np.nonzero(~used & (np.abs(rho[:, j] - rc) <= tol * 1.5))[0]
        if len(idx) < min_n:
            continue
        t = -X[idx] * np.sin(th[j]) + Y[idx] * np.cos(th[j])
        o = np.argsort(t)
        idx, t = idx[o], t[o]
        breaks = np.nonzero(np.diff(t) > max_gap)[0] + 1
        for run in np.split(np.arange(len(idx)), breaks):
            if len(run) < min_n or t[run[-1]] - t[run[0]] < min_len:
                continue
            ii = idx[run]
            P = np.c_[X[ii], Y[ii]]
            c0 = P.mean(0)
            _, _, vt = np.linalg.svd(P - c0, full_matrices=False)
            dirv = vt[0]
            resid = (P - c0) @ vt[1]
            if np.std(resid) > tol:
                continue
            # una fila, no un trozo de masa: en bandas paralelas a ±7 m y ±14 m (mismo
            # largo) tiene que haber bastantes menos árboles que en la propia fila
            proj = (P - c0) @ dirv
            L = float(np.ptp(proj))
            near = np.asarray(kd.query_ball_point(c0, L / 2 + 20))
            Q = np.c_[CX[near], CY[near]] - c0
            along = Q @ dirv
            perp = Q @ vt[1]
            inside = (along >= proj.min()) & (along <= proj.max())
            band = lambda o: int(np.sum(inside & (np.abs(perp - o) <= tol)))  # noqa: E731
            side = max(band(o) for o in (-14, -7, 7, 14))
            if band(0) < 2 * side + 3:
                continue
            a = c0 + dirv * proj.min()
            e = c0 + dirv * proj.max()
            used[ii] = True
            out.append({"idx": ii, "p0": (a[0] + cx, a[1] + cy), "p1": (e[0] + cx, e[1] + cy),
                        "length": float(proj.max() - proj.min())})
            if len(out) >= max_lines:
                return out
    return out


def analyze(veg_h: np.ndarray | None, grid: Grid, photo_pts: dict[int, dict],
            osm_paths: list[dict], old_year: int = 1960) -> dict[str, list[dict]]:
    """Todo junto. Devuelve capas GeoJSON (lon/lat) por clase."""
    from shapely.geometry import LineString, mapping, shape
    from shapely.ops import transform as stransform, unary_union

    to_ll = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)
    to_utm = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
    now = lidar_trees(veg_h, grid) if veg_h is not None else {k: np.zeros(0) for k in "xyhd"}
    cls, years, gone = history(now, photo_pts, old_year)
    in_pl, polys = plantations(now["x"], now["y"])
    # olivares y frutales de las fotos antiguas que ya no están: tampoco son lindes
    gone_pl, gone_polys = (plantations(gone["x"], gone["y"], max_cv=0.3)
                           if len(gone["x"]) else (np.zeros(0, bool), []))

    def pt(x, y, props):
        lon, lat = to_ll.transform(x, y)
        return {"type": "Feature", "geometry": {"type": "Point",
                "coordinates": [round(lon, 7), round(lat, 7)]}, "properties": props}

    layers: dict[str, list[dict]] = {k: [] for k in COLORS}
    for i in range(len(now["x"])):
        c = "plantación" if in_pl[i] and cls[i] != "viejo" else cls[i]
        if c == "plantación":
            continue   # se dibuja la plantación entera, no cada árbol
        layers[c].append(pt(now["x"][i], now["y"][i], {
            "clase": c, "altura_m": round(float(now["h"][i]), 1),
            "copa_m": round(float(now["d"][i]), 1), "visto_en": years[i] or "solo hoy (LiDAR)",
            "color": COLORS[c], "radio_m": round(float(now["d"][i]) / 2, 1)}))
    for i in range(len(gone["x"])):
        layers["desaparecido"].append(pt(gone["x"][i], gone["y"][i], {
            "clase": "desaparecido", "visto_en": str(int(gone["year"][i])),
            "copa_m": round(2 * float(gone["r"][i]), 1), "color": COLORS["desaparecido"],
            "radio_m": round(float(gone["r"][i]), 1)}))
    for poly, what in [(q, "plantación regular (hoy)") for q in polys] + \
                      [(q, "plantación en foto antigua, hoy no") for q in gone_polys]:
        if poly.is_empty:
            continue
        g = stransform(lambda a, b: to_ll.transform(a, b), poly)
        layers["plantación"].append({"type": "Feature", "geometry": mapping(g), "properties": {
            "clase": what, "area_ha": round(poly.area / 1e4, 2),
            "color": COLORS["plantación"] if "hoy)" in what else COLORS["desaparecido"]}})

    # alineaciones: árboles de hoy fuera de plantaciones y fuera de bosque cerrado, más los
    # desaparecidos (una fila de árboles de 1956 que ya no está también es una linde)
    gk = ~gone_pl if len(gone["x"]) else np.zeros(0, bool)
    xs = np.r_[now["x"][~in_pl], gone["x"][gk]] if len(gone["x"]) else now["x"][~in_pl]
    ys = np.r_[now["y"][~in_pl], gone["y"][gk]] if len(gone["y"]) else now["y"][~in_pl]
    kind = np.r_[np.array(cls, object)[~in_pl] if len(cls) else np.zeros(0, object),
                 np.array(["desaparecido"] * int(gk.sum()), object)]
    if len(xs) > 5:
        cnt = cKDTree(np.c_[xs, ys]).query_ball_point(np.c_[xs, ys], 10.0, return_length=True)
        open_ = cnt <= 6        # en bosque cerrado cualquier recta encuentra árboles
        xs, ys, kind = xs[open_], ys[open_], kind[open_]
    osm_buf = None
    if osm_paths:
        osm_buf = unary_union([stransform(to_utm, shape(f["geometry"])) for f in osm_paths]).buffer(12)
    ctx = (np.r_[now["x"], gone["x"]], np.r_[now["y"], gone["y"]])
    for al in alignments(xs, ys, context=ctx):
        k = kind[al["idx"]]
        old_f = float(np.mean([v in ("viejo", "desaparecido") for v in k]))
        line = LineString([al["p0"], al["p1"]])
        on_road = osm_buf is not None and line.intersection(osm_buf).length / max(line.length, 1) >= 0.6
        if on_road:
            c = "alineación junto a camino actual"
        elif old_f >= 0.4:
            c = "alineación antigua"
        else:
            c = "alineación sin datar"
        g = stransform(lambda a, b: to_ll.transform(a, b), line)
        layers[c].append({"type": "Feature", "geometry": mapping(g), "properties": {
            "clase": c, "arboles": int(len(al["idx"])), "longitud_m": round(al["length"]),
            "antiguos": f"{old_f:.0%}", "color": COLORS[c],
            "weight": 4 if c == "alineación antigua" else 2}})
    return layers
