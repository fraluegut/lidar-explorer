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
from . import change, detect, terrain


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
    sensitivity_sigma: float = 2.0
    min_area_m2: float = 20.0
    max_area_m2: float = 20000.0
    detect_rings: bool = True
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

        # ---------------------------------------------------- detecciones relieve
        self.msg("Detectando anomalías del relieve", 0.55)
        feats = detect.relief_anomalies(lrm, grid, k_sigma=p.sensitivity_sigma,
                                        min_area_m2=p.min_area_m2, max_area_m2=p.max_area_m2,
                                        slope_deg=slp)
        self.msg(f"{len(feats)} anomalías de relieve")
        if p.detect_rings:
            self.msg("Buscando estructuras circulares (Hough)")
            rings = detect.ring_structures(lrm, grid)
            self.msg(f"{len(rings)} estructuras anulares")
            feats += rings

        # ---------------------------------------------------- imágenes históricas
        change_maps: dict[str, np.ndarray] = {}
        mark_maps: dict[str, np.ndarray] = {}
        layers = [l for l in p.historic_layers if l in config.OVERLAY_BY_ID]
        if layers:
            ogrid = grid.with_res(p.ortho_res)
            # evita imágenes gigantes
            while ogrid.width * ogrid.height > 4500 ** 2:
                ogrid = ogrid.with_res(ogrid.res * 1.5)
            self.msg(f"Descargando ortofoto de referencia a {ogrid.res:g} m", 0.62)
            ref = fetch_wms(config.OVERLAY_BY_ID[p.reference_layer], ogrid, lambda m: self.msg(m))
            ref.save(self.out / "raster" / f"{p.reference_layer}.tif")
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
                if lay["kind"] != "ortho":
                    continue
                self.msg(f"  Comparando {lay['name']} con actual")
                res_c = change.compare(old.data, ref.data, valid, ogrid.res)
                ch = res_c["change"]
                dy, dx = res_c["shift_px"]
                self.msg(f"  desplazamiento corregido: {dx * ogrid.res:.1f} m E, {-dy * ogrid.res:.1f} m N")
                self.add_overlay(f"change_{lid}", f"Cambios {lay['name']} → actual", "Cambios",
                                 colorize(ch, "hot", 0, 1, alpha_from_value=True), ogrid,
                                 Raster(ch, ogrid), opacity=0.8)
                marks = change.soil_crop_marks(change.to_gray(old.data), valid, ogrid.res)
                self.add_overlay(f"marks_{lid}", f"Realce marcas {lay['name']}", "Fotos históricas",
                                 colorize(marks, "gray", symmetric=True), ogrid, Raster(marks, ogrid))
                change_maps[lid] = ch
                mark_maps[lid] = marks
                feats += detect.regions_from_map(
                    ch, ogrid, threshold=p.change_threshold, origin=f"Cambio {lay['name']}",
                    kind="cambio: elemento desaparecido/alterado", min_area_m2=100,
                    extra={"capa": lid})

        # ---------------------------------------------------- fusión de evidencias
        self.msg("Cruzando evidencias LiDAR + fotos históricas", 0.92)
        self._fuse(feats, grid, change_maps, mark_maps)
        feats.sort(key=lambda f: -f["properties"].get("score_total", 0))
        for i, f in enumerate(feats, 1):
            f["properties"]["id"] = i
        self.features = feats

        # ---------------------------------------------------- salida
        gj = {"type": "FeatureCollection", "features": feats}
        (self.out / "candidatos.geojson").write_text(json.dumps(gj, ensure_ascii=False))
        manifest = self.manifest(time.time() - t0)
        (self.out / "proyecto.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
        from .report import write_report
        write_report(self.out, manifest, feats)
        self.msg(f"Terminado en {time.time() - t0:.0f} s: {len(feats)} candidatos", 1.0)
        return manifest

    def _fuse(self, feats, grid, change_maps, mark_maps):
        """Añade a cada candidato el apoyo de otras fuentes y un score_total."""
        from rasterio.features import geometry_mask
        from pyproj import Transformer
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
        for f in feats:
            props = f["properties"]
            geom = stransform(tr, shape(f["geometry"])).buffer(ogrid.res * 2)
            try:
                m = ~geometry_mask([geom], (ogrid.height, ogrid.width), ogrid.transform)
            except ValueError:
                m = np.zeros(any_map.shape, bool)
            support = []
            if m.any():
                for lid, ch in change_maps.items():
                    v = float(np.mean(ch[m]))
                    if v > 0.35 and not props["origen"].startswith("Cambio"):
                        support.append(f"cambio {lid} ({v:.2f})")
                for lid, mk in mark_maps.items():
                    sig = detect.robust_sigma(mk)
                    v = float(np.mean(np.abs(mk[m]))) / max(sig, 1e-6)
                    if v > 1.5:
                        support.append(f"marcas {lid} ({v:.1f}σ)")
            props["apoyos"] = ", ".join(support)
            props["n_fuentes"] = 1 + len(support)
            props["score_total"] = round(props.get("score", 0) * (1 + 0.25 * len(support)), 3)

    def manifest(self, seconds: float = 0) -> dict:
        return {
            "version": 1,
            "nombre": self.p.name,
            "creado": dt.datetime.now().isoformat(timespec="seconds"),
            "bbox": list(self.bbox.as_tuple()),
            "params": asdict(self.p),
            "overlays": [asdict(o) for o in self.overlays],
            "candidatos": "candidatos.geojson",
            "n_candidatos": len(self.features),
            "segundos": round(seconds, 1),
            "log": self.log,
        }


def load_project(folder: str | Path) -> dict:
    folder = Path(folder)
    man = json.loads((folder / "proyecto.json").read_text())
    man["folder"] = str(folder)
    gj = folder / man.get("candidatos", "candidatos.geojson")
    man["features"] = json.loads(gj.read_text())["features"] if gj.exists() else []
    return man
