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
    """Fracción de celdas con valor entero exacto (indicador de MDT escalonado)."""
    v = dem[np.isfinite(dem)]
    return float(np.mean(np.abs(v - np.round(v)) < 1e-3)) if v.size else 0.0


def dequantize(dem: np.ndarray, res: float, sigma_m: float = 7.5) -> np.ndarray:
    """Suaviza escalones de cuantización conservando las formas mayores."""
    return ndimage.gaussian_filter(dem, max(1.0, sigma_m / res)).astype(np.float32)
