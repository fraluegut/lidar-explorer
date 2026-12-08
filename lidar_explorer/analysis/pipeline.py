"""Orquestación del análisis completo de una zona."""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
from shapely.geometry import shape

from .. import config
from ..geo import BBox, Raster
from ..render import colorize, write_web_overlay
from ..sources.dem import get_dem
from ..sources.imagery import fetch_wms
from . import change, detect, paths, terrain, trees


def ndimage_closing(m: np.ndarray) -> np.ndarray:
    from scipy import ndimage
    return ndimage.binary_closing(m, iterations=2)


class Cancelled(Exception):
    pass


@dataclass
class AnalysisParams:
    dem_source: str = "ign_mdt05"
    dem_files: list[str] = field(default_factory=list)
    dem_res: float = 0.0              # 0 = automática según fuente
    lrm_radius_m: float = 15.0
    svf_radius_m: float = 20.0
    svf_dirs: int = 16
    sensitivity_sigma: float = 2.5
    min_amplitude_m: float = 0.15
    exclude_drainage: bool = True     # descarta cauces, arroyos y vaguadas (y sus orillas)
    drainage_area_m2: float = 20_000  # área drenada a partir de la cual hay cauce
    max_candidates: int = 150         # solo los mejores; el resto va a descartados.geojson
    exclude_infrastructure: bool = True  # carreteras, vías, canales y edificios de OSM
    old_year: int = 1960              # lo visible en fotos anteriores pesa más
    recent_after: int = 2005          # ignora obras posteriores a este año (0 = no)
    detect_paths: bool = True         # caminos del relieve: actuales frente a antiguos
    detect_trees: bool = True         # árboles viejos/desaparecidos, plantaciones y filas
    min_area_m2: float = 20.0
    max_area_m2: float = 20000.0
    detect_rings: bool = True
    detect_enclosures: bool = True    # recintos de lados rectos (campamentos, recintos)
    historic_layers: list[str] = field(default_factory=lambda: list(config.DEFAULT_HISTORIC))
    reference_layer: str = config.REFERENCE_ORTHO
    ortho_res: float = 1.0
    change_threshold: float = 0.5
    dequantize: bool = True
    name: str = ""


@dataclass
class Overlay:
    id: str
    name: str
    group: str
    file: str
    bounds: list
    opacity: float = 1.0
    visible: bool = False
    blend: str = "normal"
    tif: str = ""


class Pipeline:
    def __init__(self, bbox: BBox, params: AnalysisParams, out_root: str | Path,
                 progress: Callable[[str, float], None] | None = None,
                 cancel: Callable[[], bool] | None = None):
        self.bbox = bbox
        self.p = params
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        slug = "".join(c if c.isalnum() else "_" for c in params.name)[:40] or "zona"
        self.out = Path(out_root) / f"{stamp}_{slug}"
        (self.out / "web").mkdir(parents=True, exist_ok=True)
        (self.out / "raster").mkdir(exist_ok=True)
        self._progress = progress or (lambda m, f: print(f"[{f:4.0%}] {m}"))
        self._cancel = cancel or (lambda: False)
        self.overlays: list[Overlay] = []
        self.features: list[dict] = []
        self.vectors: list[dict] = []
        self.log: list[str] = []
        self._frac = 0.0

    # ------------------------------------------------------------------ helpers
    def msg(self, m: str, frac: float | None = None):
        if self._cancel():
            raise Cancelled()
        if frac is not None:
            self._frac = frac
        self.log.append(m)
        self._progress(m, self._frac)

    def add_overlay(self, oid: str, name: str, group: str, rgba: np.ndarray, grid,
                    raster: Raster | None = None, **kw):
        png = self.out / "web" / f"{oid}.png"
        bounds = write_web_overlay(rgba, grid, png)
        tif = ""
        if raster is not None:
            tif = str(raster.save(self.out / "raster" / f"{oid}.tif"))
        self.overlays.append(Overlay(oid, name, group, str(png), bounds, tif=tif, **kw))

    # --------------------------------------------------------------------- run
    def run(self) -> dict:
        t0 = time.time()
        p = self.p
        area = self.bbox.area_km2()
        if area > config.MAX_AREA_KM2:
            raise ValueError(f"Zona de {area:.1f} km² demasiado grande (máx {config.MAX_AREA_KM2})")
        self.msg(f"Zona {area:.2f} km². Obteniendo MDT ({config.DEM_SOURCES[p.dem_source]})", 0.02)
        dem_r = get_dem(p.dem_source, self.bbox, p.dem_res, p.dem_files,
                        progress=lambda m: self.msg(m))
        grid = dem_r.grid
        dem = dem_r.data.astype(np.float32)
        res = grid.res
        q = terrain.quantization(dem)
        if q > 0.08:
            self.msg(f"⚠ MDT con {q:.0%} de valores enteros (escalonado). Las estructuras "
                     "sutiles pueden perderse: usa LAZ PNOA-LiDAR o MDT02 del CNIG.")
            if p.dequantize:
                dem = terrain.dequantize(dem, res)
                self.msg("  Aplicado suavizado anti-escalones")
        self.msg(f"MDT {grid.width}x{grid.height} px a {res:g} m ({dem_r.meta.get('source')})", 0.25)
        self.add_overlay("dem", "MDT (elevación)", "LiDAR / relieve",
                         colorize(dem, "terrain"), grid, dem_r)

        # ---------------------------------------------------- relieve
        self.msg("Sombreados", 0.3)
        hs = terrain.hillshade(dem, res, 315, 35)
        self.add_overlay("hillshade", "Sombreado 315°", "LiDAR / relieve",
                         colorize(hs, "gray", 0, 1), grid, Raster(hs, grid))
        mhs = terrain.multi_hillshade(dem, res)
        self.add_overlay("multihs", "Sombreado multidireccional", "LiDAR / relieve",
                         colorize(mhs, "gray"), grid, Raster(mhs, grid), visible=True)
        slp = terrain.slope(dem, res)
        self.add_overlay("slope", "Pendiente", "LiDAR / relieve",
                         colorize(slp, "gray", 0, np.percentile(slp, 99)),
                         grid, Raster(slp, grid))

        self.msg("Modelo de relieve local (LRM)", 0.38)
        lrm = terrain.local_relief_model(dem, res, p.lrm_radius_m)
        self.add_overlay("lrm", f"Relieve local LRM r={p.lrm_radius_m:g} m", "LiDAR / relieve",
                         colorize(lrm, "diverging", symmetric=True), grid, Raster(lrm, grid))
        msr = terrain.multiscale_relief(dem, res)
        self.add_overlay("msrm", "Relieve multiescala", "LiDAR / relieve",
                         colorize(msr, "diverging", symmetric=True), grid, Raster(msr, grid))

        self.msg("Sky-View Factor y apertura (puede tardar)", 0.45)
        hp = terrain.horizon_products(dem, res, p.svf_radius_m, p.svf_dirs)
        self.add_overlay("svf", "Sky-View Factor", "LiDAR / relieve",
                         colorize(hp["svf"], "gray"), grid, Raster(hp["svf"], grid))
        self.add_overlay("openpos", "Apertura positiva", "LiDAR / relieve",
                         colorize(hp["openness_pos"], "gray"), grid, Raster(hp["openness_pos"], grid))
        self.add_overlay("openneg", "Apertura negativa", "LiDAR / relieve",
                         colorize(-hp["openness_neg"], "gray"), grid, Raster(hp["openness_neg"], grid))
        vat = terrain.vat_composite(hs, slp, hp["svf"], hp["openness_pos"])
        self.add_overlay("vat", "VAT (composición arqueológica)", "LiDAR / relieve",
                         colorize(vat, "gray", 0, 1), grid, Raster(vat, grid), blend="multiply")

        if "dsm" in dem_r.meta:
            chm = np.clip(dem_r.meta["dsm"] - dem, 0, None)
            self.add_overlay("chm", "Altura vegetación/edificios (MDS-MDT)", "LiDAR / relieve",
                             colorize(chm, "viridis", 0, max(2, np.percentile(chm, 99))),
                             grid, Raster(chm, grid))

        drain = None
        if p.exclude_drainage:
            self.msg("Red de drenaje (cauces y vaguadas que no deben contar como estructuras)", 0.52)
            drain, acc = terrain.drainage_mask(dem, res, p.drainage_area_m2,
                                               max(8.0, p.lrm_radius_m + 4.0))
            rgba = np.zeros(drain.shape + (4,), np.uint8)
            rgba[drain] = (30, 144, 255, 110)
            # LiDAR: sin puntos de suelo en zonas amplias = agua (no devuelve el láser),
            # edificios o vegetación cerrada. Ahí el MDT es interpolado: no hay nada que ver.
            dens = dem_r.meta.get("ground_density")
            if dens is not None and dens.shape == drain.shape:
                from scipy import ndimage
                void = ndimage.binary_closing(dens == 0, iterations=2)
                lab, nlab = ndimage.label(void)
                if nlab:
                    sizes = np.bincount(lab.ravel()) * res * res
                    big = sizes >= 150
                    big[0] = False
                    void = ndimage.binary_dilation(big[lab], iterations=max(1, int(round(6 / res))))
                    rgba[void & ~drain] = (160, 160, 160, 110)
                    self.msg(f"  {void.mean():.0%} de la zona sin suelo LiDAR (agua, edificios…)")
                    drain = drain | void
            self.add_overlay("drenaje", "Cauces, agua y huecos (excluidos)", "LiDAR / relieve",
                             rgba, grid, Raster(np.log10(acc + 1), grid))
            self.msg(f"  {drain.mean():.0%} de la zona queda excluida")

        infra = None
        osm_paths: list[dict] = []
        if p.exclude_infrastructure or p.detect_paths:
            self.msg("Infraestructura moderna de OpenStreetMap (carreteras, vías, canales, edificios)", 0.53)
            try:
                from ..sources import osm
                els = osm.fetch(self.bbox, self.out / "raster" / "osm.json")
                osm_paths = osm.paths_geojson(els)
                infra, counts = osm.infrastructure_mask(els, grid)
                if not p.exclude_infrastructure:
                    infra, counts = None, {}
            except Exception as e:  # sin red u Overpass saturado: seguir sin este filtro
                self.msg(f"  ⚠ OpenStreetMap no disponible ({type(e).__name__}): "
                         "carreteras y vías no se filtran")
                infra = None
            if infra is not None:
                if infra.any():
                    rgba = np.zeros(infra.shape + (4,), np.uint8)
                    rgba[infra] = (255, 140, 0, 110)
                    self.add_overlay("infra", "Infraestructura moderna OSM (excluida)", "LiDAR / relieve",
                                     rgba, grid, Raster(infra.astype(np.float32), grid))
                desc = ", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
                self.msg(f"  {infra.mean():.0%} de la zona ocupada ({desc or 'nada'})")

        # ---------------------------------------------------- detecciones relieve
        self.msg("Detectando anomalías del relieve", 0.55)
        feats = detect.relief_anomalies(lrm, grid, k_sigma=p.sensitivity_sigma,
                                        min_area_m2=p.min_area_m2, max_area_m2=p.max_area_m2,
                                        slope_deg=slp, min_amp_m=p.min_amplitude_m,
                                        border_m=p.lrm_radius_m)
        self.msg(f"{len(feats)} anomalías de relieve")
        if p.detect_enclosures:
            self.msg("Buscando recintos rectilíneos (lados rectos en ángulo recto)")
            excl = drain if drain is not None else None
            if infra is not None:
                excl = infra if excl is None else (excl | infra)
            encl = detect.rectilinear_enclosures(lrm, grid, exclude=excl)
            self.msg(f"{len(encl)} recintos rectilíneos "
                     f"({sum(1 for f in encl if f['properties'].get('sigue_parcelario') == 'no')} "
                     "con orientación distinta del parcelario)")
            feats += encl
        lidar_paths: list[dict] = []
        if p.detect_paths:
            self.msg("Buscando caminos en el relieve (hundidos o elevados)")
            lidar_paths = detect.linear_paths(lrm, grid, exclude=drain)
            self.msg(f"{len(lidar_paths)} tramos de camino, "
                     f"{sum(f['properties']['longitud_m'] for f in lidar_paths) / 1000:.1f} km")
        if p.detect_rings:
            self.msg("Buscando estructuras circulares (Hough)")
            rings = detect.ring_structures(lrm, grid)
            self.msg(f"{len(rings)} estructuras anulares")
            feats += rings

        # ---------------------------------------------------- imágenes históricas
        change_maps: dict[str, np.ndarray] = {}
        mark_maps: dict[str, np.ndarray] = {}
        old_marks: dict[str, tuple[np.ndarray, int]] = {}
        photo_pts: dict[int, dict] = {}     # año → copas vistas en esa foto
        crown_masks: dict[str, np.ndarray] = {}
        recent = None
        ogrid = None
        layers = [l for l in p.historic_layers if l in config.OVERLAY_BY_ID]
        cut_id = (paths.pick_cutoff_layer(p.recent_after, config.OVERLAYS)
                  if p.recent_after else None)
        if layers or cut_id:
            ogrid = grid.with_res(p.ortho_res)
            # evita imágenes gigantes
            while ogrid.width * ogrid.height > 4500 ** 2:
                ogrid = ogrid.with_res(ogrid.res * 1.5)
            self.msg(f"Descargando ortofoto de referencia a {ogrid.res:g} m", 0.62)
            ref = fetch_wms(config.OVERLAY_BY_ID[p.reference_layer], ogrid, lambda m: self.msg(m))
            ref.save(self.out / "raster" / f"{p.reference_layer}.tif")
            ref_name = "actual"
            if cut_id:
                # Corte temporal: lo construido después de la foto de corte no cuenta.
                # Las fotos antiguas se comparan con la de corte (no con la actual) y lo
                # que cambió desde entonces se enmascara.
                cut = config.OVERLAY_BY_ID[cut_id]
                self.msg(f"Ignorando obras posteriores a {p.recent_after}: "
                         f"foto de corte {cut['name']}")
                try:
                    base = fetch_wms(cut, ogrid, lambda m: self.msg(m))
                    v2 = base.meta["valid"] & ref.meta["valid"]
                    if v2.mean() < 0.5:
                        raise ValueError("sin cobertura suficiente")
                    base.save(self.out / "raster" / f"{cut_id}.tif")
                    recent = paths.recent_works_mask(base.data, ref.data, v2, ogrid.res)
                    rgba = np.zeros(recent.shape + (4,), np.uint8)
                    rgba[recent] = (220, 0, 80, 110)
                    self.add_overlay("recientes", f"Obras posteriores a {cut['year']} (excluidas)",
                                     "Cambios", rgba, ogrid, Raster(recent.astype(np.float32), ogrid))
                    self.msg(f"  {recent.mean():.0%} de la zona cambió después de {cut['year']}")
                    ref, ref_name = base, str(cut["year"])
                except Exception as e:
                    self.msg(f"  ⚠ {cut['name']}: {e}; se compara con la actual")
                    recent = None
            n = len(layers)
            for i, lid in enumerate(layers):
                lay = config.OVERLAY_BY_ID[lid]
                self.msg(f"Descargando {lay['name']}", 0.65 + 0.25 * i / n)
                try:
                    old = fetch_wms(lay, ogrid, lambda m: self.msg(m))
                except Exception as e:  # una capa caída no aborta el análisis
                    self.msg(f"  ⚠ {lay['name']}: {e}")
                    continue
                old.save(self.out / "raster" / f"{lid}.tif")
                valid = old.meta["valid"] & ref.meta["valid"]
                if valid.mean() < 0.05:
                    self.msg(f"  {lay['name']}: sin cobertura en la zona")
                    continue
                if lay["kind"] != "ortho" or lid == cut_id:
                    continue
                self.msg(f"  Comparando {lay['name']} con {ref_name}")
                res_c = change.compare(old.data, ref.data, valid, ogrid.res)
                ch = res_c["change"]
                dy, dx = res_c["shift_px"]
                self.msg(f"  desplazamiento corregido: {dx * ogrid.res:.1f} m E, {-dy * ogrid.res:.1f} m N")
                self.add_overlay(f"change_{lid}", f"Cambios {lay['name']} → {ref_name}", "Cambios",
                                 colorize(ch, "hot", 0, 1, alpha_from_value=True), ogrid,
                                 Raster(ch, ogrid), opacity=0.8)
                marks = change.soil_crop_marks(change.to_gray(old.data), valid, ogrid.res)
                self.add_overlay(f"marks_{lid}", f"Realce marcas {lay['name']}", "Fotos históricas",
                                 colorize(marks, "gray", symmetric=True), ogrid, Raster(marks, ogrid))
                change_maps[lid] = ch
                mark_maps[lid] = marks
                if p.detect_trees:
                    # copas en la foto (alineada): para la historia de cada árbol y para que
                    # una copa no cuente como «marca» de yacimiento
                    ev = trees.photo_evidence(res_c["old_aligned"], valid, ogrid)
                    photo_pts[self._year(lid)] = ev
                    crown_masks[lid] = trees.crown_mask(ev, ogrid)
                    self.msg(f"  {len(ev['x'])} copas de árbol en {lay['name']}")
                if self._is_old(lid):
                    old_marks[lid] = (marks, self._year(lid))
                feats += detect.regions_from_map(
                    ch, ogrid, threshold=p.change_threshold, origin=f"Cambio {lay['name']}",
                    kind="cambio: elemento desaparecido/alterado", min_area_m2=100,
                    extra={"capa": lid})

        if p.detect_paths:
            self._paths(lidar_paths, osm_paths, grid, old_marks, ogrid, recent)
        veg = dem_r.meta.get("veg_height")
        if p.detect_trees and (veg is not None or photo_pts):
            self._trees(veg, grid, photo_pts, osm_paths)
        if veg is not None and feats:
            # bajo arbolado llegan pocos puntos al suelo: el relieve es en parte interpolado
            canopy = ndimage_closing(veg > 2.0)
            rgba = np.zeros(canopy.shape + (4,), np.uint8)
            rgba[canopy] = (46, 125, 50, 90)
            self.add_overlay("arbolado", "Arbolado (relieve menos fiable)", "LiDAR / relieve",
                             rgba, grid, Raster(veg, grid))
            fr = detect.mask_fraction(feats, canopy, grid)
            n_c = 0
            for f, v in zip(feats, fr):
                if v > 0.5 and not f["properties"].get("origen", "").startswith("Cambio"):
                    f["properties"]["bajo_arbolado"] = f"{v:.0%}"
                    f["properties"]["score"] = round(f["properties"].get("score", 0) * 0.7, 3)
                    n_c += 1
            self.msg(f"  {n_c} candidatos bajo arbolado (puntúan menos)")

        discarded: list[dict] = []
        for mask, mgrid, why, thr in ((drain, grid, "cauce/agua/sin suelo", 0.35),
                                      (infra, grid, "infraestructura moderna (OSM)", 0.3),
                                      (recent, ogrid, f"obra posterior a {p.recent_after}", 0.3)):
            if mask is None or not feats:
                continue
            fr = detect.mask_fraction(feats, mask, mgrid)
            keep, n0 = [], len(discarded)
            for f, v in zip(feats, fr):
                # un recinto es un polígono grande que puede contener un arroyo o un camino;
                # sus lados ya se buscaron fuera de esas máscaras
                if v > thr and not f["properties"]["tipo"].startswith("recinto rectilíneo"):
                    f["properties"]["descartado"] = f"{why} ({v:.0%})"
                    discarded.append(f)
                else:
                    keep.append(f)
            self.msg(f"Descartados {len(discarded) - n0} candidatos: {why}")
            feats = keep

        # ---------------------------------------------------- fusión de evidencias
        self.msg("Cruzando evidencias LiDAR + fotos históricas", 0.92)
        self._fuse(feats, grid, change_maps, mark_maps, crown_masks)
        feats.sort(key=lambda f: -f["properties"].get("score_total", 0))
        if p.max_candidates and len(feats) > p.max_candidates:
            # los recintos rectilíneos son pocos y lo más buscado: no se recortan
            is_encl = [f["properties"]["tipo"].startswith("recinto rectilíneo") for f in feats]
            rest = [f for f, e in zip(feats, is_encl) if not e]
            encl = [f for f, e in zip(feats, is_encl) if e]
            cut = max(0, p.max_candidates - len(encl))
            for f in rest[cut:]:
                f["properties"]["descartado"] = "fuera de los mejores"
            self.msg(f"Se muestran los {p.max_candidates} mejores de {len(feats)}")
            discarded += rest[cut:]
            feats = sorted(encl + rest[:cut], key=lambda f: -f["properties"].get("score_total", 0))
        for i, f in enumerate(feats, 1):
            f["properties"]["id"] = i
        self.features = feats
        (self.out / "descartados.geojson").write_text(json.dumps(
            {"type": "FeatureCollection", "features": discarded}, ensure_ascii=False))

        # ---------------------------------------------------- salida
        gj = {"type": "FeatureCollection", "features": feats}
        (self.out / "candidatos.geojson").write_text(json.dumps(gj, ensure_ascii=False))
        manifest = self.manifest(time.time() - t0)
        (self.out / "proyecto.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
        from .report import write_report
        write_report(self.out, manifest, feats)
        self.msg("Preparando estudio de relieve interactivo", 0.97)
        from .lab import build_lab
        build_lab(self.out, progress=lambda m: self.msg(m))
        self.msg(f"Terminado en {time.time() - t0:.0f} s: {len(feats)} candidatos", 1.0)
        return manifest

    def _fuse(self, feats, grid, change_maps, mark_maps, crown_masks=None):
        """Añade a cada candidato el apoyo de otras fuentes y un score_total."""
        from affine import Affine
        from pyproj import Transformer
        from rasterio.features import geometry_mask
        from rasterio.windows import from_bounds
        from shapely.ops import transform as stransform

        if not change_maps:
            for f in feats:
                f["properties"]["score_total"] = f["properties"].get("score", 0)
            return
        any_map = next(iter(change_maps.values()))
        ogrid = grid.with_res(self.p.ortho_res)
        while ogrid.width * ogrid.height > 4500 ** 2:
            ogrid = ogrid.with_res(ogrid.res * 1.5)
        if any_map.shape != (ogrid.height, ogrid.width):
            return
        tr = Transformer.from_crs("EPSG:4326", ogrid.crs, always_xy=True).transform
        # la variabilidad de cada mapa de marcas se calcula una vez, no por candidato
        sigmas = {lid: max(detect.robust_sigma(mk), 1e-6) for lid, mk in mark_maps.items()}
        H, W = any_map.shape
        n = len(feats)
        for i, f in enumerate(feats):
            if i % 200 == 0:
                self.msg(f"Cruzando evidencias: {i}/{n} candidatos")
            props = f["properties"]
            core = stransform(tr, shape(f["geometry"]))
            geom = core.buffer(ogrid.res * 2)
            outer = core.buffer(10 + ogrid.res * 2)   # anillo de comparación 3–10 m alrededor
            hole = core.buffer(3)
            # solo el recuadro del candidato, no la imagen entera
            win = from_bounds(*outer.bounds, transform=ogrid.transform)
            r0 = max(0, int(np.floor(win.row_off)))
            c0 = max(0, int(np.floor(win.col_off)))
            r1 = min(H, int(np.ceil(win.row_off + win.height)) + 1)
            c1 = min(W, int(np.ceil(win.col_off + win.width)) + 1)
            support = []
            bonus = 0.0
            old_hits = []
            if r1 > r0 and c1 > c0:
                sh = (r1 - r0, c1 - c0)
                t = ogrid.transform @ Affine.translation(c0, r0)
                try:
                    m = ~geometry_mask([geom], sh, t)
                    ring = ~geometry_mask([outer], sh, t) & geometry_mask([hole], sh, t)
                except ValueError:
                    m = ring = np.zeros(sh, bool)
                if m.any():
                    for lid, ch in change_maps.items():
                        v = float(np.mean(ch[r0:r1, c0:c1][m]))
                        if v > 0.35 and not props["origen"].startswith("Cambio"):
                            # ambiguo: puede ser algo antiguo alterado… o una obra moderna
                            support.append(f"cambio {lid} ({v:.2f})")
                            bonus += 0.1
                if m.sum() >= 3 and ring.sum() >= 3:
                    for lid, mk in mark_maps.items():
                        cm = (crown_masks or {}).get(lid)
                        if cm is not None and cm[r0:r1, c0:c1][m].mean() > 0.4:
                            continue   # es la copa de un árbol en esa foto, no una marca
                        sub = mk[r0:r1, c0:c1]
                        # marca = el candidato se distingue de su entorno inmediato en la foto
                        # (no basta con que la foto tenga textura, eso pasa en cualquier campo)
                        v = abs(float(sub[m].mean() - sub[ring].mean())) / sigmas[lid]
                        w = float(np.clip((v - 1.5) / 1.5, 0, 1))
                        if v >= 2.0:
                            support.append(f"marcas {lid} ({v:.1f}σ)")
                        if self._is_old(lid):  # ya se veía antes de la mecanización
                            bonus += 0.8 * w
                            if v >= 2.0:
                                old_hits.append(f"marcas en {self._year(lid)} ({v:.1f}σ)")
                        else:
                            bonus += 0.2 * w
            if props["origen"].startswith("Cambio") and self._is_old(props.get("capa", "")):
                # existía en la foto antigua y hoy ya no: lo más interesante de la comparación
                bonus += 0.5
                old_hits.append(f"existía en {self._year(props['capa'])}, hoy no")
            props["apoyos"] = ", ".join(support)
            props["n_fuentes"] = 1 + len(support)
            props["antes_1960"] = "; ".join(old_hits)
            props["score_total"] = round(props.get("score", 0) * (1 + bonus), 3)

    def _paths(self, lidar_paths, osm_paths, grid, old_marks, ogrid, recent):
        """Clasifica los caminos del relieve y guarda las capas vectoriales."""
        if recent is not None and lidar_paths:
            fr = detect.mask_fraction(lidar_paths, recent, ogrid)
            n0 = len(lidar_paths)
            lidar_paths = [f for f, v in zip(lidar_paths, fr) if v <= 0.4]
            if n0 > len(lidar_paths):
                self.msg(f"  {n0 - len(lidar_paths)} tramos de camino descartados: "
                         f"obra posterior a {self.p.recent_after}")
        paths.classify(lidar_paths, osm_paths, grid, old_marks, ogrid)
        for cls, (color, _) in paths.CLASSES.items():
            fs = [f for f in lidar_paths if f["properties"]["clase"] == cls]
            km = sum(f["properties"]["longitud_m"] for f in fs) / 1000
            self.msg(f"  Caminos {cls}: {len(fs)} tramos, {km:.1f} km")
            slug = "caminos_" + "".join(c for c in cls.split()[0] if c.isalnum())
            if cls.startswith("antiguo /"):
                slug = "caminos_perdidos"
            self._vector(slug, f"Caminos LiDAR: {cls}", color, fs, visible=not cls.startswith("actual"))
        self._vector("osm_caminos", "Caminos y carreteras actuales (OSM)", "#29b6f6", osm_paths)

    def _trees(self, veg, grid, photo_pts, osm_paths):
        self.msg("Árboles: copas LiDAR, historia en las fotos, plantaciones y filas", 0.91)
        layers = trees.analyze(veg, grid, photo_pts, osm_paths, self.p.old_year)
        names = {
            "viejo": (f"Árboles viejos (ya en fotos antes de {self.p.old_year})", True),
            "desaparecido": ("Árboles desaparecidos (en foto antigua, hoy no)", True),
            "reciente": ("Árboles recientes / sin foto antigua", False),
            "plantación": ("Plantaciones regulares (hoy y antiguas)", True),
            "alineación antigua": ("Filas de árboles antiguas: lindes o caminos", True),
            "alineación junto a camino actual": ("Filas de árboles junto a camino actual", False),
            "alineación sin datar": ("Filas de árboles sin datar", False),
        }
        for k, fs in layers.items():
            name, vis = names[k]
            self.msg(f"  {name}: {len(fs)}")
            vid = "arb_" + "".join(c if c.isalnum() else "_" for c in k)
            self._vector(vid, f"Árboles: {name}", trees.COLORS[k], fs, visible=vis, group="Árboles")

    def _vector(self, vid: str, name: str, color: str, feats: list[dict], visible=False,
                group: str = "Caminos"):
        if not feats:
            return
        fn = f"{vid}.geojson"
        (self.out / fn).write_text(json.dumps(
            {"type": "FeatureCollection", "features": feats}, ensure_ascii=False))
        self.vectors.append({"id": vid, "name": name, "group": group, "file": fn,
                             "color": color, "visible": visible})

    def _year(self, lid: str) -> int:
        return int(config.OVERLAY_BY_ID.get(lid, {}).get("year") or 9999)

    def _is_old(self, lid: str) -> bool:
        return self._year(lid) < self.p.old_year

    def manifest(self, seconds: float = 0) -> dict:
        return {
            "version": 1,
            "nombre": self.p.name,
            "creado": dt.datetime.now().isoformat(timespec="seconds"),
            "bbox": list(self.bbox.as_tuple()),
            "params": asdict(self.p),
            "overlays": [asdict(o) for o in self.overlays],
            "candidatos": "candidatos.geojson",
            "vectors": self.vectors,
            "n_candidatos": len(self.features),
            "segundos": round(seconds, 1),
            "log": self.log,
        }


def load_project(folder: str | Path) -> dict:
    folder = Path(folder)
    man = json.loads((folder / "proyecto.json").read_text())
    man["folder"] = str(folder)
    # Las rutas se guardan tal como se generaron (relativas al directorio de trabajo
    # de entonces); si la carpeta se ha movido o se abre desde otro sitio, se
    # rebasan a <carpeta>/<web|raster>/<fichero>.
    for o in man.get("overlays", []):
        for k in ("file", "tif"):
            p = o.get(k)
            if p and not Path(p).exists():
                cand = folder / Path(p).parent.name / Path(p).name
                if cand.exists():
                    o[k] = str(cand)
    from .lab import build_lab
    try:
        man["lab"] = build_lab(folder, progress=lambda m: None)
    except Exception as e:  # el estudio es opcional: no impide abrir el resultado
        man["lab"] = None
        man.setdefault("log", []).append(f"⚠ Estudio de relieve: {e}")
    for v in man.get("vectors", []):
        fp = folder / v["file"]
        v["features"] = json.loads(fp.read_text())["features"] if fp.exists() else []
    gj = folder / man.get("candidatos", "candidatos.geojson")
    man["features"] = json.loads(gj.read_text())["features"] if gj.exists() else []
    return man
