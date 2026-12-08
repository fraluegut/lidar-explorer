"""Análisis sin interfaz gráfica.

Ejemplo:
  python -m lidar_explorer.cli --bbox -2.450 41.805 -2.437 41.815 --name numancia
"""
from __future__ import annotations

import argparse

from . import config
from .analysis.pipeline import AnalysisParams, Pipeline
from .geo import BBox


def main(argv=None):
    ap = argparse.ArgumentParser(description="Análisis LiDAR + fotos históricas de una zona")
    ap.add_argument("--bbox", nargs=4, type=float, required=True,
                    metavar=("OESTE", "SUR", "ESTE", "NORTE"), help="grados WGS84")
    ap.add_argument("--name", default="zona")
    ap.add_argument("--out", default="resultados")
    ap.add_argument("--dem", default="ign_mdt05", choices=list(config.DEM_SOURCES))
    ap.add_argument("--files", nargs="*", default=[], help="LAZ/LAS o GeoTIFF locales")
    ap.add_argument("--res", type=float, default=0.0, help="resolución MDT (m); 0=auto")
    ap.add_argument("--lrm", type=float, default=15.0, help="radio LRM (m)")
    ap.add_argument("--svf", type=float, default=20.0, help="radio SVF (m)")
    ap.add_argument("--sigma", type=float, default=2.5, help="sensibilidad (σ)")
    ap.add_argument("--historic", nargs="*", default=config.DEFAULT_HISTORIC,
                    help="ids de capas históricas: " + ", ".join(
                        o["id"] for o in config.OVERLAYS if o["kind"] == "ortho"))
    ap.add_argument("--ortho-res", type=float, default=1.0)
    ap.add_argument("--no-rings", action="store_true")
    ap.add_argument("--recent-after", type=int, default=2005,
                    help="ignora obras posteriores a este año (0 = no)")
    ap.add_argument("--no-paths", action="store_true", help="no buscar caminos")
    ap.add_argument("--no-trees", action="store_true", help="no analizar árboles")
    a = ap.parse_args(argv)
    params = AnalysisParams(
        dem_source=a.dem, dem_files=a.files, dem_res=a.res, lrm_radius_m=a.lrm,
        svf_radius_m=a.svf, sensitivity_sigma=a.sigma, historic_layers=a.historic,
        ortho_res=a.ortho_res, detect_rings=not a.no_rings, name=a.name,
        recent_after=a.recent_after, detect_paths=not a.no_paths,
        detect_trees=not a.no_trees)
    pl = Pipeline(BBox(*a.bbox), params, a.out)
    man = pl.run()
    print(f"\nResultados en: {pl.out}\nInforme: {pl.out / 'informe.html'}")
    return man


if __name__ == "__main__":
    main()
