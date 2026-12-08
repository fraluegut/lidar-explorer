"""Catálogo local de hojas LiDAR (LAZ/LAS).

El usuario descarga las hojas PNOA-LiDAR a una carpeta (a mano o con el asistente del
programa); aquí se leen sus cabeceras (no los puntos) para saber qué zona cubre cada una,
y se eligen solas las que intersectan la zona de análisis.

El índice se guarda en ``<carpeta>/.indice_lidar.json`` y solo se relee una hoja si
cambia su tamaño o fecha.
"""
from __future__ import annotations

import json
import math
import re
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path

import laspy
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import unary_union

from ..geo import BBox
from .pointcloud import _guess_crs_from_name, laz_crs

INDEX_NAME = ".indice_lidar.json"
EXTS = {".laz", ".las"}


def default_folder() -> Path:
    return Path.home() / "LidarExplorer" / "lidar"


@dataclass
class Tile:
    path: str
    size: int
    mtime: float
    epsg: int | None
    minx: float
    miny: float
    maxx: float
    maxy: float
    points: int

    @property
    def area_m2(self) -> float:
        return max((self.maxx - self.minx) * (self.maxy - self.miny), 1.0)

    @property
    def density(self) -> float:
        """Puntos por m² (todas las clases)."""
        return self.points / self.area_m2


def _read_tile(p: Path) -> Tile | None:
    try:
        with laspy.open(p) as f:
            h = f.header
            crs = laz_crs(p) or _guess_crs_from_name(p)
            st = p.stat()
            return Tile(str(p), st.st_size, st.st_mtime, crs.to_epsg() if crs else None,
                        float(h.mins[0]), float(h.mins[1]), float(h.maxs[0]), float(h.maxs[1]),
                        int(h.point_count))
    except Exception:
        return None


def extract_zips(folder: Path) -> list[Path]:
    """Algunas descargas llegan comprimidas en ZIP: extrae los LAZ/LAS que contengan."""
    out = []
    for z in folder.glob("*.zip"):
        try:
            with zipfile.ZipFile(z) as zf:
                names = [n for n in zf.namelist() if Path(n).suffix.lower() in EXTS]
                for n in names:
                    dst = folder / Path(n).name
                    if not dst.exists():
                        with zf.open(n) as src, open(dst, "wb") as fh:
                            while chunk := src.read(1 << 22):
                                fh.write(chunk)
                    out.append(dst)
            if names:
                z.unlink()
        except zipfile.BadZipFile:
            continue
    return out


def scan(folder: str | Path, extra: list[str] | None = None) -> list[Tile]:
    """Índice de las hojas de la carpeta (y de los ficheros sueltos de ``extra``)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    extract_zips(folder)
    idx_p = folder / INDEX_NAME
    try:
        cached = {t["path"]: Tile(**t) for t in json.loads(idx_p.read_text())}
    except Exception:
        cached = {}
    paths = [p for p in folder.iterdir() if p.suffix.lower() in EXTS]
    paths += [Path(e) for e in (extra or []) if Path(e).exists()]
    tiles = []
    for p in sorted(set(paths)):
        st = p.stat()
        t = cached.get(str(p))
        if t is None or t.size != st.st_size or abs(t.mtime - st.st_mtime) > 1:
            t = _read_tile(p)
        if t is not None:
            tiles.append(t)
    try:
        idx_p.write_text(json.dumps([asdict(t) for t in tiles]))
    except OSError:
        pass
    return tiles


def _bbox_in(bbox: BBox, epsg: int):
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    w, s, e, n = bbox.as_tuple()
    xs, ys = tr.transform([w, e, e, w], [s, s, n, n])
    return box(min(xs), min(ys), max(xs), max(ys))


@dataclass
class Coverage:
    tiles: list[Tile]
    fraction: float          # 0..1 de la zona cubierta
    density: float           # puntos/m² medios de las hojas usadas
    suggested_res: float     # m
    missing_hint: str        # descripción de lo que falta (UTM km)

    @property
    def files(self) -> list[str]:
        return [t.path for t in self.tiles]

    def summary(self) -> str:
        if not self.tiles:
            return "Ninguna hoja LiDAR de la carpeta cubre esta zona."
        s = (f"{len(self.tiles)} hoja(s) cubren el {self.fraction:.0%} de la zona · "
             f"{self.density:.1f} pt/m² · MDT a {self.suggested_res:g} m")
        if self.fraction < 0.98 and self.missing_hint:
            s += f"\nFalta: {self.missing_hint}"
        return s


def suggested_resolution(density: float) -> float:
    """Resolución del MDT según densidad total de la nube.

    Solo ~40 % de los puntos PNOA son suelo y además hay solape entre pasadas (clase 12),
    así que 10 pt/m² totales dan ~4 pt/m² de suelo: a 0,5 m un cuarto de las celdas
    quedaría vacío y el relleno inventaría facetas que tapan el microrrelieve real.
    Se exige ~2 puntos de suelo por celda."""
    if density >= 20:
        return 0.5
    if density >= 2:
        return 1.0
    return 2.0


_VERSION = re.compile(r"[_-]NPC(\d+)", re.IGNORECASE)


def dedupe(tiles: list[Tile]) -> list[Tile]:
    """El PNOA publica a veces la misma hoja en varias versiones de clasificación
    (…_NPC01.laz, …_NPC02.laz: mismos puntos). Se queda la de versión más alta."""
    best: dict[tuple, tuple[tuple, Tile]] = {}
    for t in tiles:
        m = _VERSION.search(Path(t.path).name)
        rank = (int(m.group(1)) if m else 0, t.points)
        # misma hoja = misma extensión (los duplicados del navegador, «… (1).laz», también)
        key = (t.epsg, round(t.minx, -1), round(t.miny, -1), round(t.maxx, -1), round(t.maxy, -1))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, t)
    return [t for _, t in best.values()]


def coverage(bbox: BBox, tiles: list[Tile], default_epsg: int) -> Coverage:
    tiles = dedupe(tiles)
    used, polys, pts, area = [], [], 0, 0.0
    zone = _bbox_in(bbox, default_epsg)
    for t in tiles:
        epsg = t.epsg or default_epsg
        z = zone if epsg == default_epsg else _bbox_in(bbox, epsg)
        tb = box(t.minx, t.miny, t.maxx, t.maxy)
        if not tb.intersects(z) or tb.intersection(z).area < 1:
            continue
        used.append(t)
        pts += t.points
        area += t.area_m2
        if epsg != default_epsg:
            tr = Transformer.from_crs(f"EPSG:{epsg}", f"EPSG:{default_epsg}", always_xy=True)
            xs, ys = tr.transform([t.minx, t.maxx, t.maxx, t.minx], [t.miny, t.miny, t.maxy, t.maxy])
            tb = box(min(xs), min(ys), max(xs), max(ys))
        polys.append(tb)
    cov = unary_union(polys).intersection(zone) if polys else None
    frac = (cov.area / zone.area) if cov is not None and zone.area > 0 else 0.0
    dens = pts / area if area else 0.0
    hint = ""
    if frac < 0.98:
        miss = zone.difference(cov) if cov is not None else zone
        cells = []
        x0, y0, x1, y1 = miss.bounds
        for xk in range(math.floor(x0 / 1000), math.ceil(x1 / 1000)):
            for yk in range(math.floor(y0 / 1000), math.ceil(y1 / 1000)):
                c = box(xk * 1000, yk * 1000, (xk + 1) * 1000, (yk + 1) * 1000)
                if c.intersection(miss).area > 2000:
                    cells.append((xk, yk))
        if cells:
            # clave como en los nombres PNOA: X = km izquierdo, Y = km superior
            keys = [f"{x}-{y + 1}" for x, y in sorted(cells, key=lambda c: (-c[1], c[0]))]
            hint = (f"{len(keys)} hoja(s) de 1×1 km, huso {str(default_epsg)[-2:]}: "
                    + " · ".join(keys))
    return Coverage(used, frac, dens, suggested_resolution(dens) if used else 1.0, hint)


def sheet_status(bbox: BBox, tiles: list[Tile], epsg: int) -> list[dict]:
    """Hojas PNOA de 1×1 km que tocan la zona y si ya están en la carpeta.

    Cada hoja: clave «X-Y» (como en los nombres PNOA: X = km izquierdo, Y = km superior),
    su contorno en lon/lat y ``have`` = la parte de la hoja que cae en la zona está cubierta
    por hojas locales (≥ 98 %)."""
    zone = _bbox_in(bbox, epsg)
    polys = []
    for t in dedupe(tiles):
        te = t.epsg or epsg
        if te == epsg:
            polys.append(box(t.minx, t.miny, t.maxx, t.maxy))
        else:
            tr = Transformer.from_crs(f"EPSG:{te}", f"EPSG:{epsg}", always_xy=True)
            xs, ys = tr.transform([t.minx, t.maxx, t.maxx, t.minx], [t.miny, t.miny, t.maxy, t.maxy])
            polys.append(box(min(xs), min(ys), max(xs), max(ys)))
    have_u = unary_union(polys) if polys else None
    back = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    x0, y0, x1, y1 = zone.bounds
    out = []
    for yk in range(math.ceil(y1 / 1000) - 1, math.floor(y0 / 1000) - 1, -1):
        for xk in range(math.floor(x0 / 1000), math.ceil(x1 / 1000)):
            c = box(xk * 1000, yk * 1000, (xk + 1) * 1000, (yk + 1) * 1000)
            need = c.intersection(zone)
            if need.area < 1:
                continue
            got = have_u.intersection(need).area / need.area if have_u is not None else 0.0
            xs = [xk * 1000, (xk + 1) * 1000, (xk + 1) * 1000, xk * 1000]
            ys = [yk * 1000, yk * 1000, (yk + 1) * 1000, (yk + 1) * 1000]
            lon, lat = back.transform(xs, ys)
            out.append({"key": f"{xk}-{yk + 1}", "have": got >= 0.98, "frac": round(got, 3),
                        "ring": [[round(a, 7), round(b, 7)] for a, b in zip(lon, lat)]})
    return out


def key_2c(key: str) -> str:
    """Hoja de la 2ª cobertura PNOA (2×2 km, km pares) que contiene la hoja de 1×1 km ``key``.

    Las claves son «X-Y» con X = km izquierdo e Y = km superior; en la 2ª cobertura los dos
    son pares (p. ej. 765-4083 está dentro de 764-4084)."""
    x, y = (int(v) for v in key.split("-"))
    return f"{x - x % 2}-{y + y % 2}"


def cnig_queries(key: str, huso: int, series: str) -> list[str]:
    """Textos para el buscador de la web del CNIG, del más preciso al más general."""
    if series == "2C":
        return [key_2c(key)]
    return [f"{key}-H{huso}", key]


def best_cnig_row(names: list[str], key: str, huso: int, series: str) -> int:
    """Índice de la fila que hay que descargar entre los resultados (-1 si ninguna).

    3ª cobertura: la hoja de nuestro huso, y de sus versiones la NPC02 (la más reciente;
    la NPC01 es la misma nube). 2ª cobertura: la versión RGB (la IRC es la misma nube con
    color infrarrojo)."""
    k = key_2c(key) if series == "2C" else key
    best, score = -1, -1
    for i, n in enumerate(names):
        u = (n or "").upper().replace("_", "-")
        if f"-{k}-" not in u:
            continue
        s = 1
        if series == "3C":
            s += 4 * (f"-H{huso}" in u) + 2 * ("NPC02" in u)
        else:
            s += 2 * ("RGB" in u)
        if s > score:
            best, score = i, s
    return best
