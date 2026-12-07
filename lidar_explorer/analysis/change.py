"""Comparación de fotografías aéreas históricas con la ortofoto actual."""
from __future__ import annotations

import numpy as np
from scipy import ndimage
from skimage import exposure, registration
from skimage.metrics import structural_similarity


def to_gray(rgb: np.ndarray) -> np.ndarray:
    """(3,H,W) uint8 -> (H,W) float 0..1."""
    r, g, b = (rgb[i].astype(np.float32) / 255 for i in range(3))
    return 0.299 * r + 0.587 * g + 0.114 * b


def _equalize(g: np.ndarray, valid: np.ndarray) -> np.ndarray:
    out = np.zeros_like(g)
    if valid.sum() < 100:
        return out
    filled = np.where(valid, g, np.median(g[valid]))
    out = exposure.equalize_adapthist(np.clip(filled, 0, 1), clip_limit=0.01)
    return out.astype(np.float32)


def coregister(ref: np.ndarray, mov: np.ndarray, valid: np.ndarray, res: float,
               max_shift_m: float = 30.0) -> tuple[np.ndarray, tuple[float, float]]:
    """Corrige desplazamientos residuales (las ortos históricas suelen tener metros
    de error) por correlación de fase sobre bordes."""
    a = ndimage.gaussian_gradient_magnitude(np.where(valid, ref, 0), 1.5)
    b = ndimage.gaussian_gradient_magnitude(np.where(valid, mov, 0), 1.5)
    try:
        shift, _err, _ = registration.phase_cross_correlation(a, b, upsample_factor=4,
                                                              normalization=None)
    except Exception:
        return mov, (0.0, 0.0)
    if np.hypot(*shift) * res > max_shift_m:
        return mov, (0.0, 0.0)
    return ndimage.shift(mov, shift, order=1, mode="nearest"), (float(shift[0]), float(shift[1]))


def compare(old_rgb: np.ndarray, new_rgb: np.ndarray, valid: np.ndarray, res: float,
            window_m: float = 12.0) -> dict:
    """Devuelve mapa de cambio 0..1 (1 = máxima disimilitud estructural) y productos."""
    old = to_gray(old_rgb)
    new = to_gray(new_rgb)
    old_e = _equalize(old, valid)
    new_e = _equalize(new, valid)
    # igualar histograma de la antigua (B/N) a la actual
    if valid.sum() > 100:
        old_e[valid] = exposure.match_histograms(old_e[valid], new_e[valid])
    old_r, shift = coregister(new_e, old_e, valid, res)
    win = max(7, int(round(window_m / res)) | 1)
    win = min(win, (min(old.shape) // 2) * 2 - 1) if min(old.shape) > 8 else 3
    _, ssim_map = structural_similarity(new_e, old_r, data_range=1.0, win_size=win, full=True)
    change = np.clip(1 - ssim_map, 0, 2) / 2
    change = ndimage.gaussian_filter(change, max(1.0, 2.0 / res))
    # z-score robusto: el paisaje agrícola cambia en todas partes; interesa lo
    # anómalamente distinto. 1.0 = 6σ sobre la mediana, 0.5 = 3σ.
    if valid.any():
        v = change[valid]
        med = np.median(v)
        sig = 1.4826 * np.median(np.abs(v - med)) or (np.std(v) + 1e-6)
        change = np.clip((change - med) / (6 * sig), 0, 1)
    change[~valid] = 0
    change = change.astype(np.float32)
    return {"change": change, "old_aligned": old_r, "new_eq": new_e,
            "shift_px": shift, "diff": (old_r - new_e).astype(np.float32)}


def soil_crop_marks(gray: np.ndarray, valid: np.ndarray, res: float,
                    fine_m: float = 1.5, coarse_m: float = 12.0) -> np.ndarray:
    """Realce de marcas de cultivo/suelo: diferencia de gaussianas (pasa-banda).
    Resalta estructuras lineales y manchas de 2-20 m típicas de yacimientos."""
    g = np.where(valid, gray, np.median(gray[valid]) if valid.any() else 0)
    dog = ndimage.gaussian_filter(g, fine_m / res) - ndimage.gaussian_filter(g, coarse_m / res)
    dog[~valid] = 0
    return dog.astype(np.float32)
