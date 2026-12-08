"""Utilidades geoespaciales: bbox, rejillas, rásteres georreferenciados."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds
from pyproj import Transformer


@dataclass(frozen=True)
class BBox:
    """Rectángulo en grados WGS84 (lon/lat)."""

    west: float
    south: float
    east: float
    north: float

    def __post_init__(self):
        if self.west >= self.east or self.south >= self.north:
            raise ValueError(f"BBox inválido: {self}")

    @property
    def center(self) -> tuple[float, float]:
        return (self.west + self.east) / 2, (self.south + self.north) / 2

    def area_km2(self) -> float:
        lon, lat = self.center
        epsg = utm_epsg(lon, lat)
        l, b, r, t = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *self.as_tuple())
        return (r - l) * (t - b) / 1e6

    def as_tuple(self) -> tuple[float, float, float, float]:
        return self.west, self.south, self.east, self.north


def utm_epsg(lon: float, lat: float) -> int:
    """EPSG UTM adecuado. En Europa usa ETRS89 (258xx), fuera WGS84 (326xx/327xx)."""
    zone = int(math.floor((lon + 180) / 6)) + 1
    zone = min(max(zone, 1), 60)
    if 34 <= lat <= 72 and -16 <= lon <= 45 and 28 <= zone <= 38:
        return 25800 + zone
    return (32600 if lat >= 0 else 32700) + zone


@dataclass
class Grid:
    """Rejilla regular de destino (CRS métrico)."""

    crs: CRS
    transform: Affine
    width: int
    height: int

    @property
    def res(self) -> float:
        return self.transform.a

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        left, top = self.transform.c, self.transform.f
        return left, top - self.height * self.res, left + self.width * self.res, top

    @classmethod
    def from_bbox(cls, bbox: BBox, res: float, epsg: int | None = None) -> "Grid":
        if epsg is None:
            epsg = utm_epsg(*bbox.center)
        crs = CRS.from_epsg(epsg)
        l, b, r, t = transform_bounds("EPSG:4326", crs, *bbox.as_tuple(), densify_pts=21)
        l = math.floor(l / res) * res
        b = math.floor(b / res) * res
        r = math.ceil(r / res) * res
        t = math.ceil(t / res) * res
        w = int(round((r - l) / res))
        h = int(round((t - b) / res))
        return cls(crs, from_origin(l, t, res, res), w, h)

    def with_res(self, res: float) -> "Grid":
        l, b, r, t = self.bounds
        w = max(1, int(round((r - l) / res)))
        h = max(1, int(round((t - b) / res)))
        return Grid(self.crs, from_origin(l, t, res, res), w, h)

    def pixel_to_lonlat(self, cols, rows):
        xs, ys = rasterio.transform.xy(self.transform, rows, cols, offset="center")
        tr = Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True)
        return tr.transform(np.asarray(xs), np.asarray(ys))


@dataclass
class Raster:
    """Array georreferenciado. data: (H, W) o (bandas, H, W)."""

    data: np.ndarray
    grid: Grid
    nodata: float | None = None
    meta: dict = field(default_factory=dict)

    def save(self, path: str | Path, dtype: str | None = None) -> Path:
        path = Path(path)
        arr = self.data if self.data.ndim == 3 else self.data[None]
        dtype = dtype or str(arr.dtype)
        nodata = self.nodata
        if nodata is None and np.issubdtype(arr.dtype, np.floating):
            nodata = np.nan
        with rasterio.open(
            path, "w", driver="GTiff", width=self.grid.width, height=self.grid.height,
            count=arr.shape[0], dtype=dtype, crs=self.grid.crs, transform=self.grid.transform,
            nodata=nodata, compress="deflate", tiled=True,
        ) as dst:
            dst.write(arr.astype(dtype))
        return path

    @classmethod
    def load(cls, path: str | Path) -> "Raster":
        with rasterio.open(path) as ds:
            data = ds.read()
            if data.shape[0] == 1:
                data = data[0]
            g = Grid(ds.crs, ds.transform, ds.width, ds.height)
            return cls(data, g, ds.nodata)


def warp_into(
    src: np.ndarray, src_transform, src_crs, grid: Grid, *,
    resampling=Resampling.bilinear, src_nodata=None, dst: np.ndarray | None = None,
) -> np.ndarray:
    """Reproyecta un array 2D en la rejilla. Si dst existe, solo rellena huecos NaN."""
    out = np.full((grid.height, grid.width), np.nan, dtype=np.float32)
    reproject(
        source=src.astype(np.float32), destination=out,
        src_transform=src_transform, src_crs=src_crs, src_nodata=src_nodata,
        dst_transform=grid.transform, dst_crs=grid.crs, dst_nodata=np.nan,
        resampling=resampling,
    )
    if dst is None:
        return out
    fill = np.isnan(dst) & ~np.isnan(out)
    dst[fill] = out[fill]
    return dst


def fill_nodata(a: np.ndarray, max_dist_px: int | None = None) -> np.ndarray:
    """Rellena NaN con el vecino válido más cercano."""
    from scipy import ndimage

    mask = ~np.isfinite(a)
    if not mask.any():
        return a
    if mask.all():
        raise ValueError("El ráster no contiene datos válidos")
    dist, (ri, ci) = ndimage.distance_transform_edt(mask, return_indices=True)
    out = a[ri, ci]
    if max_dist_px is not None:
        out[dist > max_dist_px] = np.nan
    return out


def fill_gaps_smooth(a: np.ndarray, sigmas=(1, 2, 4, 8, 16)) -> np.ndarray:
    """Rellena NaN por convolución normalizada a escalas crecientes.

    A diferencia del vecino más cercano, no crea facetas planas con escalones (que en
    un sombreado parecen estructuras y disparan falsos candidatos): los huecos se
    cubren con una superficie suave interpolada de los puntos de alrededor."""
    from scipy import ndimage

    out = a.astype(np.float32).copy()
    hole = ~np.isfinite(out)
    if not hole.any():
        return out
    for sg in sigmas:
        valid = np.isfinite(out)
        w = ndimage.gaussian_filter(valid.astype(np.float32), sg)
        num = ndimage.gaussian_filter(np.where(valid, out, 0).astype(np.float32), sg)
        fill = ~valid & (w > 0.05)
        out[fill] = num[fill] / w[fill]
        if np.isfinite(out).all():
            return out
    return fill_nodata(out)
