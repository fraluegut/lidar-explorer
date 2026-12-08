"""Visualizaciones de relieve para prospección (estilo RVT / arqueología del paisaje).

Todas las funciones reciben un MDT (H, W) float en metros y la resolución en m.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage


def _gradients(dem: np.ndarray, res: float):
    dzdy, dzdx = np.gradient(dem, res)
    return dzdx, -dzdy  # eje y del ráster crece hacia el sur


def slope(dem: np.ndarray, res: float) -> np.ndarray:
    dx, dy = _gradients(dem, res)
    return np.degrees(np.arctan(np.hypot(dx, dy))).astype(np.float32)


def hillshade(dem: np.ndarray, res: float, azimuth: float = 315, altitude: float = 35,
              z_factor: float = 1.0) -> np.ndarray:
    """Sombreado analítico 0..1."""
    dx, dy = _gradients(dem * z_factor, res)
    slp = np.arctan(np.hypot(dx, dy))
    asp = np.arctan2(-dx, -dy)  # orientación de la pendiente descendente
    az = np.radians(azimuth)
    alt = np.radians(altitude)
    hs = np.sin(alt) * np.cos(slp) + np.cos(alt) * np.sin(slp) * np.cos(az - asp)
    return np.clip(hs, 0, 1).astype(np.float32)


def multi_hillshade(dem: np.ndarray, res: float, n: int = 16, altitude: float = 35,
                    z_factor: float = 1.0) -> np.ndarray:
    """Sombreado multidireccional (media de n azimuts): no oculta estructuras alineadas con la luz."""
    acc = np.zeros(dem.shape, np.float32)
    for az in np.linspace(0, 360, n, endpoint=False):
        acc += hillshade(dem, res, az, altitude, z_factor)
    return acc / n


def local_relief_model(dem: np.ndarray, res: float, radius_m: float = 15.0) -> np.ndarray:
    """LRM: MDT menos su versión suavizada. Positivo = sobreelevado (túmulos, muros),
    negativo = rehundido (fosos, hoyos, caminos hundidos)."""
    size = max(3, int(round(2 * radius_m / res)) | 1)
    smooth = ndimage.uniform_filter(dem.astype(np.float64), size=size, mode="nearest")
    return (dem - smooth).astype(np.float32)


def multiscale_relief(dem: np.ndarray, res: float, radii_m=(5, 10, 20, 40)) -> np.ndarray:
    """Relieve local multiescala (media de LRM normalizados): equilibra estructuras
    pequeñas y grandes."""
    acc = np.zeros(dem.shape, np.float32)
    for r in radii_m:
        if r / res < 1.5:
            continue
        l = local_relief_model(dem, res, r)
        acc += l / (np.nanstd(l) + 1e-6)
    return acc


def horizon_products(dem: np.ndarray, res: float, radius_m: float = 20.0,
                     n_dirs: int = 16) -> dict[str, np.ndarray]:
    """Sky-View Factor y apertura positiva/negativa por barrido de horizontes.

    SVF   = 1 - media_dir(sen(max(ángulo horizonte, 0)))
    Openness+ = media_dir(90 - ángulo horizonte máximo)
    Openness- = media_dir(90 + ángulo horizonte mínimo)
    """
    r_px = max(2, int(round(radius_m / res)))
    pad = r_px + 1
    zp = np.pad(dem.astype(np.float32), pad, mode="edge")
    H, W = dem.shape
    z0 = zp[pad:pad + H, pad:pad + W]
    svf = np.zeros((H, W), np.float32)
    pos = np.zeros((H, W), np.float32)
    neg = np.zeros((H, W), np.float32)
    for theta in np.linspace(0, 2 * np.pi, n_dirs, endpoint=False):
        max_ang = np.full((H, W), -np.pi / 2, np.float32)
        min_ang = np.full((H, W), np.pi / 2, np.float32)
        seen = set()
        for s in range(1, r_px + 1):
            dx = int(round(s * np.cos(theta)))
            dy = int(round(-s * np.sin(theta)))
            if (dx, dy) in seen or (dx, dy) == (0, 0):
                continue
            seen.add((dx, dy))
            dist = np.hypot(dx, dy) * res
            zs = zp[pad + dy:pad + dy + H, pad + dx:pad + dx + W]
            ang = np.arctan((zs - z0) / dist)
            np.maximum(max_ang, ang, out=max_ang)
            np.minimum(min_ang, ang, out=min_ang)
        svf += 1 - np.sin(np.clip(max_ang, 0, None))
        pos += np.pi / 2 - max_ang
        neg += np.pi / 2 + min_ang
    return {
        "svf": svf / n_dirs,
        "openness_pos": np.degrees(pos / n_dirs).astype(np.float32),
        "openness_neg": np.degrees(neg / n_dirs).astype(np.float32),
    }


def normalize(a: np.ndarray, lo: float = 2, hi: float = 98) -> np.ndarray:
    """Estira a 0..1 entre percentiles."""
    v = a[np.isfinite(a)]
    if v.size == 0:
        return np.zeros_like(a, dtype=np.float32)
    p0, p1 = np.percentile(v, [lo, hi])
    if p1 - p0 < 1e-9:
        return np.zeros_like(a, dtype=np.float32)
    return np.clip((a - p0) / (p1 - p0), 0, 1).astype(np.float32)


def vat_composite(hs: np.ndarray, slp: np.ndarray, svf: np.ndarray, opn: np.ndarray) -> np.ndarray:
    """Composición tipo VAT (Visualisation for Archaeological Topography):
    mezcla sombreado, pendiente invertida, SVF y apertura positiva."""
    a = normalize(hs)
    b = 1 - normalize(slp, 0, 99)
    c = normalize(svf)
    d = normalize(opn)
    # multiply + overlay suave
    base = 0.5 * c + 0.5 * d
    mixed = base * (0.55 + 0.45 * a) * (0.7 + 0.3 * b)
    return normalize(mixed, 0.5, 99.5)


def quantization(dem: np.ndarray) -> float:
    """Exceso de celdas cerca de un entero (indicador de MDT escalonado), 0..1.

    El MDT05 que sirve el IGN viene redondeado al metro y, tras reproyectarlo, los
    valores quedan *cerca* de enteros (292,999…) sin serlo: se mira ±0,05 m. Con alturas
    reales esa franja recoge el 10 % de las celdas; se devuelve el exceso sobre eso."""
    v = dem[np.isfinite(dem)]
    if not v.size:
        return 0.0
    near = float(np.mean(np.abs(v - np.round(v)) < 0.05))
    return max(0.0, (near - 0.10) / 0.90)


def dequantize(dem: np.ndarray, res: float, sigma_m: float = 7.5) -> np.ndarray:
    """Suaviza escalones de cuantización conservando las formas mayores."""
    return ndimage.gaussian_filter(dem, max(1.0, sigma_m / res)).astype(np.float32)


def flow_accumulation(dem: np.ndarray, res: float, max_cells: int = 400_000) -> tuple[np.ndarray, int]:
    """Área drenada (m²) por celda en una rejilla reducida, con encaminamiento D8 sobre el
    MDT rellenado por *priority-flood* (sin sumideros). Devuelve (acumulación, factor).

    Sirve para reconocer cauces, arroyos y vaguadas: en el relieve local aparecen como
    «zanjas» alargadas y sus orillas como «muros», que no son lo que buscamos."""
    import heapq

    H, W = dem.shape
    f = max(1, int(np.ceil(np.sqrt(H * W / max_cells))))
    f = max(f, int(round(3.0 / res)))  # ~3 m o más: los cauces no necesitan más detalle
    h, w = H // f, W // f
    if h < 3 or w < 3:
        return np.zeros((0, 0), np.float32), f
    small = dem[:h * f, :w * f].reshape(h, f, w, f).mean(axis=(1, 3))
    small = ndimage.gaussian_filter(small, 1.0).ravel()
    n = h * w
    closed = np.zeros(n, bool)
    recv = np.full(n, -1, np.int64)
    heap = []
    for i in range(n):
        r, c = divmod(i, w)
        if r in (0, h - 1) or c in (0, w - 1):
            closed[i] = True
            heap.append((float(small[i]), i))
    heapq.heapify(heap)
    order = []
    nbrs = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    zl = small.tolist()
    cl = closed.tolist()
    rl = recv.tolist()
    eps = 1e-4
    push, pop = heapq.heappush, heapq.heappop
    while heap:
        z, i = pop(heap)
        order.append(i)
        r, c = divmod(i, w)
        for dr, dc in nbrs:
            rr, cc = r + dr, c + dc
            if 0 <= rr < h and 0 <= cc < w:
                j = rr * w + cc
                if not cl[j]:
                    cl[j] = True
                    rl[j] = i
                    zj = zl[j]
                    push(heap, (zj if zj > z else z + eps, j))
    acc = [float((f * res) ** 2)] * n
    for i in reversed(order):
        r = rl[i]
        if r >= 0:
            acc[r] += acc[i]
    acc = np.asarray(acc, np.float32).reshape(h, w)
    # En llano el encaminamiento es arbitrario (rectas diagonales): un cauce de verdad
    # además está encajado respecto a su entorno (~30 m).
    zs = small.reshape(h, w)
    concave = zs - ndimage.gaussian_filter(zs, max(2.0, 30.0 / (f * res))) < -0.15
    concave = ndimage.binary_dilation(concave, iterations=1)
    acc[~concave] = np.minimum(acc[~concave], float((f * res) ** 2))
    return acc, f


def drainage_mask(dem: np.ndarray, res: float, min_area_m2: float = 20_000,
                  half_width_m: float = 12.0) -> tuple[np.ndarray, np.ndarray]:
    """Máscara (forma del MDT) de cauces y vaguadas con su franja de orillas, y la
    acumulación (m²) a tamaño completo. La franja crece con el área drenada: un arroyo
    de 2 ha ocupa ±``half_width_m`` (conviene ≈ radio del LRM, que es lo que el valle
    «mancha» en el relieve local); un río de varios km², el triple."""
    acc, f = flow_accumulation(dem, res)
    H, W = dem.shape
    mask = np.zeros((H, W), bool)
    if acc.size == 0:
        return mask, np.zeros((H, W), np.float32)
    cell = f * res
    small = np.zeros(acc.shape, bool)
    for area, half_w in ((min_area_m2, half_width_m), (min_area_m2 * 10, 1.8 * half_width_m),
                         (min_area_m2 * 100, 3 * half_width_m)):
        ch = acc >= area
        if not ch.any():
            break
        small |= ndimage.distance_transform_edt(~ch) * cell <= half_w
    big = np.repeat(np.repeat(small, f, 0), f, 1)
    mask[:big.shape[0], :big.shape[1]] = big
    acc_full = np.zeros((H, W), np.float32)
    a = np.repeat(np.repeat(acc, f, 0), f, 1)
    acc_full[:a.shape[0], :a.shape[1]] = a
    return mask, acc_full
